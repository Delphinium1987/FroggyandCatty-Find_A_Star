"""A frozen, resumable review queue and its live snapshot."""

import json
import os
import time
from collections import Counter
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from threading import Lock
from uuid import uuid4

import link_activity
import link_db
import sol_traffic
import store
import transfers


ACTIVE = ("running", "pausing")
STEPS = {"starting":"准备复核", "fetching_cutouts":"取图", "mask_check":"检查掩膜",
         "sol_review":"等待 Sol 判读", "precheck_known":"首尾夜快查", "deep_verify":"逐夜多源星历核查"}


def snapshot():
    path = link_activity.directory() / "review-progress.json"
    return store.read_json(path) if path.is_file() else None


def _control():
    return link_activity.directory() / "review-control.json"


def pause(name):
    name = store.identifier(name)
    with store.lock("link-review-control"):
        progress = snapshot()
        if not progress or progress["run"] != name or progress["status"] not in ACTIVE:
            raise ValueError("指定批次当前无复核任务可暂停")
        try:
            with store.lock("crossnight-review", timeout=0):
                raise ValueError("复核进程已退出")
        except TimeoutError:
            pass
        store.atomic_json(_control(), {"review":progress["id"], "pause":True})
    link_activity.event("review-linkages", f"{name} · 已请求暂停，等待在途轨链结束",task=progress.get("log_task"))
    return {"run":name, "status":"pausing"}


def _session(db, name, options, resume):
    if resume:
        row = db.execute("""SELECT id,settings FROM link_reviews WHERE run=?
            AND status IN ('running','paused','pausing','interrupted') ORDER BY rowid DESC LIMIT 1""", (name,)).fetchone()
        if not row:
            raise ValueError("此批次没有可继续的复核任务")
        return row["id"], json.loads(row["settings"])
    sql = "SELECT linkage_id FROM run_links JOIN linkages USING(linkage_id) WHERE run=?"
    args = [name]
    if options["gid"]:
        sql += " AND linkage_id=?"
        args.append(store.identifier(options["gid"]))
    else:
        states = [*link_db.STATUS_GROUPS["error"],"verification_partial"]
        if not options["retry_only"]:
            states.extend(("linked", "precovered"))
            if not options["images_only"]:
                states.append("awaiting_sol")
                if options["deep"]:
                    states.append("sol_reviewed")
        eligible = "status IN (" + ",".join("?" for _ in states) + ")"
        if options["deep"] and not options["images_only"]:
            eligible += " OR "+link_db.ITF_IMAGE_WAIT
            if options.get("require_sb_ident"):
                eligible += """ OR (status IN ('confirmed_itf_unmatched','confirmed_unmatched','needs_images','inconclusive')
                    AND json_array_length(evidence,'$.verification.deferred_sources')>0)"""
        sql += " AND ("+eligible+")"
        args.extend(states)
        if not options["retry_only"]:
            # Historical review failures remain explicitly retryable, including two-night fits.
            sql += " AND n_nights >= (SELECT coalesce(json_extract(config,'$.min_nights'),3) FROM link_runs WHERE name=?)"
            args.append(name)
    rows = db.execute(sql + " ORDER BY n_nights DESC,rms,linkage_id LIMIT ?", (*args, options["limit"] or -1)).fetchall()
    if options["gid"] and not rows:
        raise ValueError("该轨链不属于指定批次")
    rid = uuid4().hex
    with db:
        db.execute("INSERT INTO link_reviews VALUES(?,?,?,'running',?)", (rid,name,link_db.encode(options),store.now()))
        db.executemany("INSERT INTO link_review_items(review,seq,linkage_id) VALUES(?,?,?)",
                       ((rid,i,r[0]) for i,r in enumerate(rows)))
    return rid, options


def batch(name, downloads=4, sol_concurrency=2, images_only=False, deep=True, limit=None,
          precheck_known=True, retry_only=False, gid=None, verify_only=False, resume=False, require_sb_ident=False):
    from linkage_evidence import process
    name = store.identifier(name)
    if limit is not None and (type(limit) is not int or limit < 1):
        raise ValueError("复核上限必须为正整数")
    options = dict(downloads=transfers.limit(downloads), sol_concurrency=sol_traffic.concurrency(sol_concurrency),
                   images_only=images_only, deep=deep, limit=limit, precheck_known=precheck_known,
                   retry_only=retry_only, gid=gid, verify_only=verify_only, require_sb_ident=require_sb_ident)
    with store.lock("crossnight-review", timeout=0), closing(link_db.connect()) as db:
        if not db.execute("SELECT 1 FROM link_runs WHERE name=?", (name,)).fetchone():
            raise FileNotFoundError(name)
        rid, options = _session(db, name, options, resume)
        log_task = link_activity.begin("review-linkages")
        with db:
            db.execute("UPDATE link_reviews SET status='running' WHERE id=?", (rid,))
        rows = db.execute("""SELECT i.linkage_id,l.n_nights,l.n_obs,i.outcome FROM link_review_items i
            JOIN linkages l USING(linkage_id) WHERE review=? ORDER BY seq""",(rid,)).fetchall()
        pending = iter(dict(row) for row in rows if row["outcome"] is None)
        verdicts = Counter(row["outcome"] for row in rows if row["outcome"] is not None)
        baseline = sum(verdicts.values())
        inflight = {}
        guard = Lock()
        started, clock = store.now(), time.monotonic()
        state = "running"
        traffic = sol_traffic.Traffic(options["sol_concurrency"])
        from linkage_batches import VisualBatcher
        batcher = VisualBatcher(traffic)
        with transfers.session(options["downloads"]) as downloads_window:
            def publish():
                elapsed = time.monotonic() - clock
                completed = sum(verdicts.values())
                rate = (completed-baseline)*60/elapsed if elapsed > 0 and completed > baseline else None
                with guard:
                    active = [dict(item) for item in inflight.values()]
                download = downloads_window.snapshot()
                sol = traffic.snapshot()
                slots = dict(download_active=download["download_active"], download_limit=download["download_slots"],
                             sol_active=sol["sol_active"], sol_limit=sol["sol_slots"],
                             verify_active=sum(i["step"] == "deep_verify" for i in active))
                store.atomic_json(link_activity.directory()/"review-progress.json", dict(
                    id=rid, run=name, log_task=log_task, pid=os.getpid(), status=state, started_at=started, updated_at=store.now(),
                    total=len(rows), completed=completed, rate_per_min=rate,
                    eta_seconds=round((len(rows)-completed)*60/rate) if rate and state in ACTIVE else None,
                    slots=slots, inflight=active, verdicts=dict(verdicts), settings=options,
                    archive_bytes=download["archive_bytes"],archive_requests=download["archive_requests_finished"],
                    sol_attempts=sol["sol_attempts"]))

            def check(item):
                key = item["linkage_id"]
                def stage(step):
                    with guard:
                        inflight[key]["step"] = step
                    link_activity.event("review-linkages", f"{key} · {STEPS.get(step,step)}",task=log_task)
                with closing(link_db.connect()) as worker:
                    fit = link_db.read_fit(worker,key)
                    try:
                        prior = (fit.get("evidence") or {}).get("verification") or {}
                        retry_catalog = (not options["gid"] and options["deep"] and not options["images_only"] and prior
                            and (fit["status"] in ("query_error","verification_partial","needs_images")
                                 or options.get("require_sb_ident") and prior.get("deferred_sources")))
                        evidence = process(fit, deep=options["deep"], images_only=options["images_only"],
                            traffic=traffic, stage=stage, precheck_known=options["precheck_known"],
                            verify_only=options["verify_only"] or retry_catalog, rerun=bool(options["gid"]),
                            batcher=batcher, require_sb_ident=options.get("require_sb_ident",False),
                            on_images=lambda partial: fit.update(evidence=partial))
                    except Exception as exc:
                        with guard:
                            failed_step = inflight[key]["step"]
                        evidence = dict(fit.get("evidence") or {}, status="review_error",
                                        error_stage=failed_step, error=str(exc)[:1000])
                        try:
                            store.atomic_json(store.DATA/"linkages"/key/"review.json",evidence)
                        except OSError as file_error:
                            evidence["review_file_error"] = str(file_error)
                        link_activity.event("review-linkages", f"{key} · {exc}", "error",task=log_task)
                    outcome = evidence["status"]
                    with worker:
                        worker.execute("UPDATE linkages SET evidence=?,status=?,updated=? WHERE linkage_id=?",
                                       (link_db.encode(evidence),outcome,store.now(),key))
                        worker.execute("UPDATE link_review_items SET outcome=? WHERE review=? AND linkage_id=?",
                                       (outcome,rid,key))
                    link_activity.event("review-linkages", f"{key} · 复核完成 · {outcome}",task=log_task)
                    return outcome

            # The generation token makes an earlier pause harmless on resume.
            with store.lock("link-review-control"):
                store.atomic_json(_control(), {"review":rid, "pause":False})
                publish()
            link_activity.event("review-linkages", f"{name} · 开始复核 · {baseline}/{len(rows)}",task=log_task)
            max_active = max(options["downloads"], options["sol_concurrency"])
            futures = {}
            try:
                with ThreadPoolExecutor(max_workers=max_active) as pool:
                    while True:
                        control = store.read_json(_control())
                        if control.get("review") == rid and control.get("pause"):
                            state = "pausing"
                        while state == "running" and len(futures) < max_active:
                            item = next(pending, None)
                            if item is None:
                                break
                            key = item["linkage_id"]
                            with guard:
                                inflight[key] = dict(linkage_id=key, n_nights=item["n_nights"],
                                                     n_obs=item["n_obs"], step="starting")
                            futures[pool.submit(check, item)] = key
                        if not futures:
                            break
                        publish()
                        finished, _ = wait(futures, timeout=1, return_when=FIRST_COMPLETED)
                        for future in finished:
                            key = futures.pop(future)
                            verdicts[future.result()] += 1
                            with guard:
                                inflight.pop(key)
                state = "complete" if sum(verdicts.values()) == len(rows) else "paused"
            except BaseException:
                state = "interrupted"
                raise
            finally:
                with db:
                    db.execute("UPDATE link_reviews SET status=? WHERE id=?", (state,rid))
                with guard:
                    inflight.clear()
                publish()
                link_activity.event("review-linkages", f"{name} · {state} · {sum(verdicts.values())}/{len(rows)}",task=log_task)
        return {"run":name, "status":state, "processed":sum(verdicts.values()), "statuses":dict(verdicts)}
