"""Review a fixed selection of previously screened groups, then verify the retained candidates."""

import time
import uuid
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from datetime import datetime, timezone

import campaign
import ledger
import matrix_review
import review
import sol_traffic
import store


def new_name():
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    return f"sol-{stamp}-{uuid.uuid4().hex[:8]}"


def execute(name=None, limit=None, slots=None, *, resume=False):
    if limit is not None and (type(limit) is not int or not 1 <= limit <= campaign.MAX_TARGET):
        raise ValueError("复核组数须为 1–100000 的整数，留空可处理当前整个队列。")
    if slots is not None:
        sol_traffic.concurrency(slots)
    with store.lock("review-runner", timeout=1), closing(ledger.Ledger()) as db:
        previous = campaign.progress(task="review") or {}
        if name is None and (resume or previous.get("status") in campaign.RESUMABLE_STATUSES | campaign.ACTIVE_STATUSES):
            name, resume = previous.get("name"), True
        if resume and not name:
            raise ValueError("没有可继续的复核任务。")
        name = name or new_name()
        home = campaign.folder(name, "review")
        manifest_path = home / "groups.json"
        if resume:
            if not manifest_path.is_file():
                raise ValueError("找不到该复核任务保存的图组清单。")
            members = store.read_json(manifest_path)
        else:
            if manifest_path.exists():
                raise ValueError("该复核任务已存在。")
            if not db.pending_reviews(1):
                campaign.restore_saved_queue()
            members = db.pending_reviews(limit)
            store.atomic_json(manifest_path, members)
        if slots is None:
            settings = (campaign.progress(name, "review") if resume else previous) or {}
            slots = settings.get("sol_slots") or (campaign.progress() or {}).get("sol_slots", sol_traffic.DEFAULT_CONCURRENCY)
        slots = sol_traffic.concurrency(slots)
        by_gid = {row["gid"]: row for row in members}
        generation = uuid.uuid4().hex
        control = home / "review-control.json"
        with store.lock("review-control"):
            store.atomic_json(control, {"generation": generation, "sol_slots": slots})
        state = {"name": name, "generation": generation, "mode": "review", "target": len(members),
                 "tracks": sum(row["tracks"] for row in members), "model": review.MODEL,
                 "effort": review.REASONING_EFFORT, "last_run_started": store.now(),
                 "status": "starting", "sol_slots": slots, "completed": 0}
        done = {r[0] for r in db.conn.execute("SELECT gid FROM review_queue WHERE finished_at IS NOT NULL")
                if r[0] in by_gid}
        remaining = deque(row for row in members if row["gid"] not in done)
        reviewed = {}
        totals = Counter()
        calls = set()
        verified_sources = set()
        start_count = len(done)
        state["completed"] = start_count
        store.atomic_json(home / "progress.json", state)
        store.atomic_json(home.parent / "current.json", {"name": name})
        started = time.monotonic()
        checks = {}
        action = None
        failure = None

        def remember(group):
            gid = group["id"]
            counts = Counter(c["status"] for c in group["candidates"])
            totals.subtract(reviewed.get(gid, {}))
            totals.update(counts)
            reviewed[gid] = counts
            calls.update(group["review"].get("matrix_calls", []))

        with closing(matrix_review.MatrixQueue(slots, screen_workers=None)) as queue, ThreadPoolExecutor(3) as verifier:
            def publish(status, detail=""):
                state.update(status=status, updated=store.now(), detail=detail, completed=len(done),
                             reviewed=len(reviewed), matrix_calls=len(calls), verifying=len(checks),
                             sol_waiting_tracks=len(queue.waiting), sol_inflight_batches=len(queue.pool.jobs),
                             candidates=sum(totals.values()), known=totals["known_match"], unmatched=totals["unmatched"],
                             verification_pending=totals["pending"] + totals["query_error"], query_errors=totals["query_error"],
                             **queue.pool.traffic.snapshot(), **campaign.run_speed(started, start_count, len(done)))
                store.atomic_json(home / "progress.json", state)

            def settle(gid):
                group = store.group(gid)
                remember(group)
                if db.finish_queued_review(gid, by_gid[gid]["screen_id"]):
                    done.add(gid)
                verified_sources.add(by_gid[gid]["campaign"])

            def collect_groups():
                for gid in queue.finished:
                    group = campaign.finish_result(db, gid)
                    remember(group)
                    verified_sources.add(by_gid[gid]["campaign"])
                    if any(c["status"] in {"pending", "query_error"} for c in group["candidates"]):
                        if not action and not failure:
                            checks[verifier.submit(campaign.check_candidates, gid)] = gid
                    else:
                        settle(gid)
                queue.finished.clear()

            publish("running")
            try:
                for gid in done:
                    remember(store.group(gid))
                matrix_review.recover_inputs()
                while True:
                    requested = store.read_json(control)
                    action = requested.get("action")
                    if requested["sol_slots"] != queue.pool.traffic.slots:
                        queue.pool.traffic.resize(requested["sol_slots"])
                    blocked = False
                    if not action and not failure:
                        try:
                            for _ in range(32):
                                if not remaining or not queue.can_accept or len(checks) >= 6:
                                    break
                                row = remaining.popleft()
                                group = store.group(row["gid"])
                                screen = group.get("screening") or {}
                                if screen.get("id") != row["screen_id"] or len(screen.get("tracks", [])) != row["tracks"]:
                                    raise ValueError(f"{row['gid']} 的本地轨迹与待复核记录不一致。")
                                queue.add(group)
                                collect_groups()
                            blocked = not queue.pump(tail=not remaining, block=False)
                        except Exception as exc:
                            failure = exc
                    collect_groups()
                    jobs = queue.jobs | checks.keys()
                    status = {"pause": "pausing", "stop": "stopping"}.get(action)
                    publish(status or ("draining" if failure else "waiting" if blocked else "running"),
                            str(failure)[:1000] if failure else "")
                    if not jobs:
                        if action or failure:
                            break
                        if blocked:
                            time.sleep(.25)
                            continue
                        if remaining:
                            continue
                        if queue.groups:
                            raise RuntimeError("复核任务仍有未结算的本地轨迹。")
                        break
                    can_load = remaining and queue.can_accept and not blocked and len(checks) < 6 and not (action or failure)
                    ready = [job for job in jobs if job.done()] if can_load else wait(
                        jobs, timeout=1, return_when=FIRST_COMPLETED).done
                    for future in ready:
                        try:
                            if future in checks:
                                gid = checks.pop(future)
                                future.result()
                                settle(gid)
                            else:
                                queue.collect(future)
                        except Exception as exc:
                            failure = failure or exc
                    collect_groups()
                if failure and not action:
                    raise failure
                status = {"pause": "paused", "stop": "stopped"}.get(action, "complete")
                detail = ""
                if status == "complete" and len(done) != len(members):
                    status = "interrupted"
                    detail = "仍有候选待星历查证。继续任务会重试未完成的查询。"
                for source in verified_sources:
                    campaign.export_after_review(source)
                publish(status, detail)
            except BaseException as exc:
                publish("interrupted", str(exc)[:1000])
                raise
        return state
