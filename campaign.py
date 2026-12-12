"""Run and resume a fixed number of independent, image-only Codex blind reviews."""

import csv
import sqlite3
import tempfile
import threading
import time
import uuid
from collections import Counter, deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import closing
from pathlib import Path

import review
import screening
import store
import transfers
import sol_traffic


CURRENT = "blind-1000"
NETWORK_SLOTS = threading.BoundedSemaphore(3)
COVERAGE_DETAIL = "Three-exposure valid sky coverage "
DEFAULT_FIELD_WORKERS = 6
MAX_FIELD_WORKERS = 10
MAX_TARGET = 100_000
ACTIVE_STATUSES = {"starting", "running", "waiting", "draining", "pausing", "stopping", "verifying"}
RESUMABLE_STATUSES = {"paused", "interrupted"}
TASK_DIRECTORIES = {"campaign": "campaigns", "review": "review-tasks"}
CONTROL_NAMES = {"campaign": "download-control", "review": "review-control"}


def field_concurrency(value):
    if type(value) is not int or not 1 <= value <= MAX_FIELD_WORKERS:
        raise ValueError(f"Use 1–{MAX_FIELD_WORKERS} concurrent sky fields")
    return value


CONCURRENCY_OPTIONS = {
    "tile_slots": ("tile_slots", field_concurrency),
    "download_slots": ("slots", transfers.limit),
    "screen_slots": ("screen_slots", screening.worker_count),
    "sol_slots": ("sol_slots", sol_traffic.concurrency),
}


class ConcurrencyUnavailable(ValueError):
    """The selected run no longer accepts changes."""


def folder(name, task="campaign"):
    return store.DATA / TASK_DIRECTORIES[task] / store.identifier(name)


def current_name(task="campaign"):
    selection = store.DATA / TASK_DIRECTORIES[task] / "current.json"
    if selection.is_file():
        return store.identifier(store.read_json(selection)["name"])
    return CURRENT if task == "campaign" else None


def progress(name=None, task="campaign"):
    name = name or current_name(task)
    if name is None:
        return None
    path = folder(name, task) / "progress.json"
    if not path.exists():
        return None
    state = store.read_json(path)
    if state.get("mode") == "screen":
        totals = screen_totals(name)
        # The ledger commits a decision before the image store finishes retention.
        # Publish that extra group only after the live producer finishes the window.
        finishing = (state.get("status") in ACTIVE_STATUSES
                     and totals.get("completed", 0) > state.get("completed", 0)
                     and runner_active())
        if not finishing:
            state.update(totals)
    return state


def runner_active(task="campaign"):
    try:
        with store.lock(task + "-runner", timeout=0):
            return False
    except TimeoutError:
        return True


def generation_of(state):
    return state.get("generation") or state.get("download_generation")


def _running_control(name, state, statuses=("running", "waiting"), task="campaign"):
    if state.get("status") not in statuses or not generation_of(state):
        raise ConcurrencyUnavailable("No live-tunable runner for this campaign")
    try:
        config = store.read_json(folder(name, task) / (CONTROL_NAMES[task] + ".json"))
    except FileNotFoundError as exc:
        raise ConcurrencyUnavailable("The runner has no live settings") from exc
    if config.get("generation") != generation_of(state):
        raise ConcurrencyUnavailable("The runner is changing; retry when its new progress record is visible")
    return config


def _concurrency_settings(config, task="campaign"):
    if task == "review":
        return {"sol_slots": config["sol_slots"]}
    return {name: config[key] for name, (key, _) in CONCURRENCY_OPTIONS.items()}


def live_concurrency(state, task="campaign"):
    try:
        config = _running_control(state["name"], state, task=task)
        return None if config.get("action") else _concurrency_settings(config, task)
    except (ConcurrencyUnavailable, KeyError):
        return None


def _check_selection(name, state, generation, task):
    if name != current_name(task) or not state or generation != generation_of(state):
        raise ConcurrencyUnavailable("The active campaign changed")


def _update_control(name, changes, generation=None, task="campaign"):
    control = CONTROL_NAMES[task]
    with store.lock(control):
        state = progress(name, task) or {}
        config = _running_control(name, state, task=task)
        if generation is not None:
            _check_selection(name, state, generation, task)
            if config.get("action"):
                raise ConcurrencyUnavailable("The campaign is already winding down")
            try:
                _concurrency_settings(config, task)
            except KeyError as exc:
                raise ConcurrencyUnavailable("This runner supports download tuning only") from exc
            if not runner_active(task):
                raise ConcurrencyUnavailable("The campaign process is not running")
        config.update(changes, requested_at=store.now())
        store.atomic_json(folder(name, task) / (control + ".json"), config)
        return config


def set_downloads(name, count):
    """Request a live archive limit for the current runner only."""
    config = _update_control(name, {"slots": transfers.limit(count)})
    return {"campaign": name, "generation": config["generation"], "slots": config["slots"],
            "requested_at": config["requested_at"]}


def validate_concurrency(changes):
    if not isinstance(changes, dict) or not changes or changes.keys() - CONCURRENCY_OPTIONS.keys():
        raise ValueError("Specify at least one supported concurrency setting")
    return {field: CONCURRENCY_OPTIONS[field][1](value) for field, value in changes.items()}


def set_concurrency(name, generation, changes, *, task="campaign"):
    if not isinstance(generation, str) or not generation:
        raise ValueError("Missing campaign run identifier")
    settings = validate_concurrency(changes)
    if task == "review" and set(settings) != {"sol_slots"}:
        raise ValueError("复核任务只能调节 Sol 并发。")
    config = {CONCURRENCY_OPTIONS[field][0]: value for field, value in settings.items()}
    return _concurrency_settings(_update_control(name, config, generation, task), task)


def request_action(name, generation, action, *, task="campaign"):
    if action not in ("pause", "stop"):
        raise ValueError("Invalid campaign action")
    control = CONTROL_NAMES[task]
    with store.lock(control):
        state = progress(name, task)
        _check_selection(name, state, generation, task)
        if runner_active(task):
            config = _running_control(name, state, ACTIVE_STATUSES, task)
            if task == "campaign" and "tile_slots" not in config:
                raise ConcurrencyUnavailable("This runner does not support task controls")
            if config.get("action") != "stop":
                config.update(action=action, requested_at=store.now())
                store.atomic_json(folder(name, task) / (control + ".json"), config)
        elif action == "stop" and state["status"] in RESUMABLE_STATUSES | ACTIVE_STATUSES:
            with store.lock(task + "-runner", timeout=0):
                state.update(status="stopped", updated=store.now(), detail="")
                store.atomic_json(folder(name, task) / "progress.json", state)
        else:
            raise ConcurrencyUnavailable("This action is unavailable for the selected campaign")
    return {"action": action}


def choices(sequences):
    # Rank by cadence, band consistency and number of epochs only. No catalog information.
    eligible = [s for s in sequences if 12 <= s["span_minutes"] <= 120]
    return sorted(eligible, key=lambda s: (-len(s["frames"]), len(set(e["filter"] for e in s["frames"])),
                                          abs(s["span_minutes"] - 50), s["night"], s["id"]))


def usable_fraction(group):
    """Fraction of sky with valid FITS pixels in at least three distinct epochs."""
    from archive import np, fits
    hits = np.zeros((group["size"], group["size"]), dtype=np.uint8)
    for frame in group["frames"]:
        path = store.directory(group["id"]) / (frame["id"] + ".fits")
        with fits.open(path, memmap=False) as hdus:
            hits += np.isfinite(hdus[0].data)
    return float(np.mean(hits >= 3))


def check_candidates(gid, delays=(0, 5, 15)):
    for c in store.group(gid)["candidates"]:
        if c["status"] not in {"pending", "query_error"}:
            continue
        for delay in delays:
            if delay:
                time.sleep(delay)
            with NETWORK_SLOTS:
                checked = review.verify(gid, c["id"])[0]
            if checked["status"] != "query_error":
                break
    return gid


def handle(db, seq, size, gid, reclaim, *, ready=False):
    from archive import EmptyFrameError
    try:
        g = store.group(gid)
    except FileNotFoundError:
        g = None
    ready = ready and g is not None and not g["released"]
    # A crash after the paid review but before finish() may leave even a
    # released group here. Its saved measurements are sufficient to finish.
    if not g or not g["reviewed"]:
        try:
            g = store.acquire(seq, size, field_role="search", reclaim_from=reclaim)
        except EmptyFrameError as exc:
            db.update(gid, "unusable", str(exc))
            return False
    if not g["reviewed"]:
        if ready:
            # acquire() verified the files, and the ledger already records their coverage.
            return gid
        with store.hold_images(gid):
            fraction = usable_fraction(g)
            if fraction < 0.50:
                with store.lock():
                    current = store.group(gid)
                    if not current.get("reviewed") and not current.get("candidates") and not current.get("history"):
                        reason = f"{COVERAGE_DETAIL}{fraction:.1%} below 50%"
                        store._release_files(current, reason)
                        db.update(gid, "unusable", reason)
                        return False
        db.update(gid, "ready", f"{COVERAGE_DETAIL}{fraction:.1%}")
    else:
        db.finish(gid, g)  # reconcile a review saved before a previous runner stopped
    return gid


def finish_result(db, gid):
    group = store.group(gid)
    db.finish(gid, group)
    store.retain_candidates(gid)
    return group


def retry(operation, *args, **kwargs):
    for attempt in range(4):
        try:
            return operation(*args, **kwargs)
        except (OSError, RuntimeError, ValueError) as exc:
            message = str(exc).lower()
            if (attempt == 3 or isinstance(exc, store.StorageLimitError)
                    or any(s in message for s in ("insufficient_quota", "usage limit", "unauthorized"))):
                raise
            print(f"Retry {attempt + 1} after {type(exc).__name__}: {str(exc)[:400]}", flush=True)
            time.sleep(4 * (2 ** attempt))


def run_tile(name, size, recovery, reclaim):
    import archive
    import ledger
    with closing(ledger.Ledger()) as db:
        index = db.take_index(name) if recovery is None else recovery["tile_index"]
        marker = folder(name) / "discovery" / f"{index}.json"
        if recovery is not None:
            ra, dec = recovery["ra"], recovery["dec"]
        else:
            ra, dec = ledger.position(index, size=size)
        store.atomic_json(marker, {"tile_index": index, "ra": ra, "dec": dec, "size": size})
        if recovery and recovery.get("gid"):
            ready = recovery.get("status") == "ready" and recovery.get("detail", "").startswith(COVERAGE_DETAIL)
            result = retry(handle, db, recovery["sequence"], recovery["size"], recovery["gid"],
                           reclaim, ready=ready)
            if result:
                marker.unlink(missing_ok=True)
                return result
        result = False
        if not db.occupied(ra, dec, size):
            options = choices(retry(archive.discover, ra, dec, max_frames=4, max_hours=2))
            for sequence in options[:8]:
                gid = db.claim(name, index, sequence, size)
                if gid and retry(handle, db, sequence, size, gid, reclaim):
                    result = gid
                    break
        # On an exception leave the discovery marker for a later run, including
        # failures before the archive returned the first claimable sequence.
        marker.unlink(missing_ok=True)
        return result


def run_speed(started, initial_completed, completed):
    elapsed = max(0.0, time.monotonic() - started)
    count = max(0, completed - initial_completed)
    return {"run_elapsed_seconds": round(elapsed, 2), "run_completed_groups": count,
            "groups_per_second": count / elapsed if elapsed else 0.0,
            "seconds_per_group": elapsed / count if count else None}


def queue_summary():
    empty = {"groups": 0, "awaiting_sol": 0, "tracks": 0, "awaiting_check": 0}
    path = store.DATA / "search-ledger.sqlite3"
    if not path.is_file():
        return empty
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("BEGIN")
        tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
        if "review_queue" not in tables:
            return empty
        groups, waiting, tracks = db.execute("""SELECT count(*),coalesce(sum(s.status!='reviewed'),0),
            coalesce(sum(CASE WHEN s.status!='reviewed' THEN q.tracks ELSE 0 END),0)
            FROM review_queue q JOIN searches s USING(gid) WHERE q.finished_at IS NULL""").fetchone()
        if tracks and "matrix_votes" in tables:
            tracks -= db.execute("""SELECT count(*) FROM matrix_votes v JOIN review_queue q
                ON q.gid=v.gid AND q.screen_id=v.screen_id JOIN searches s ON s.gid=q.gid
                WHERE q.finished_at IS NULL AND s.status!='reviewed'""").fetchone()[0]
        return {"groups": groups, "awaiting_sol": waiting, "tracks": tracks, "awaiting_check": groups - waiting}


def restore_saved_queue():
    if not (store.DATA / "search-ledger.sqlite3").is_file() or runner_active():
        return
    import ledger
    with closing(ledger.Ledger()) as db:
        db.restore_pending_screens()


def screen_totals(name):
    """Include visual decisions and ephemeris checks committed after the producer's checkpoint."""
    path = store.DATA / "search-ledger.sqlite3"
    if not path.is_file():
        return {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=5)) as db:
        db.execute("BEGIN")
        stages = Counter(dict(db.execute("""SELECT coalesce(json_extract(review,'$.stage'),'legacy_visual'), count(*)
            FROM searches WHERE campaign=? AND status='reviewed' GROUP BY 1""", (name,))))
        queued, tracks = db.execute("""SELECT count(*),coalesce(sum(q.tracks),0) FROM review_queue q
            JOIN searches s USING(gid) WHERE s.campaign=? AND s.status!='reviewed'""", (name,)).fetchone()
        calls = db.execute("""SELECT count(DISTINCT j.value) FROM searches s,json_each(s.review,'$.matrix_calls') j
            WHERE s.campaign=? AND s.status='reviewed'""", (name,)).fetchone()[0]
        counts = candidate_totals(row[0] for row in db.execute(
            "SELECT gid FROM searches WHERE campaign=? AND status='reviewed' AND candidate_count>0", (name,)))
    reviewed = sum(stages.values())
    return {"completed": reviewed + queued, "reviewed": reviewed, "awaiting_sol": queued,
            "awaiting_sol_tracks": tracks, "program_only": stages["program_only"], "matrix_groups": stages["matrix"],
            "legacy_visual": stages["legacy_visual"], "matrix_calls": calls, "candidates": sum(counts.values()),
            "known": counts["known_match"], "unmatched": counts["unmatched"], "query_errors": counts["query_error"],
            "verification_pending": counts["pending"] + counts["query_error"]}


def export(name):
    with store.lock("campaign-export"):
        return _export(name)


def export_after_review(name):
    if not (folder(name) / "progress.json").is_file():
        return
    report = export(name)
    try:
        with store.lock("campaign-runner", timeout=0):
            state = progress(name)
            if state and state.get("mode") == "screen":
                state.update(csv=report, reconciled_at=store.now())
                store.atomic_json(folder(name) / "progress.json", state)
    except TimeoutError:
        pass  # The producer owns its checkpoint. Live readers already see the committed reviews.


def _export(name):
    import ledger
    path = folder(name) / "searches.csv"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(ledger.Ledger()) as db:
        rows = db.rows(name, "reviewed", include_queued=True)
    fields = ["group", "ra_deg", "dec_deg", "night", "skycell", "size_px", "exposures", "utc_midpoints",
              "reviewed_at", "model", "stage", "candidate_count", "candidate_status", "matched_objects", "follow_up",
              "screened_at", "proposed_tracks"]
    with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8-sig", newline="", suffix=".csv",
                                     prefix="searches-", dir=path.parent, delete=False) as f:
        temp = Path(f.name)
        try:
            writer = csv.DictWriter(f, fields)
            writer.writeheader()
            for row in rows:
                g = store.group(row["gid"])
                proof = row["review"]
                version = proof.get("id")
                screen = g.get("screening") or {}
                candidates = next((item["candidates"] for item in [g, *g.get("history", [])]
                                   if item.get("review", {}).get("id") == version), [])
                writer.writerow(dict(
                    group=row["gid"], ra_deg=row["ra"], dec_deg=row["dec"], night=row["night"],
                    skycell=row["skycell"], size_px=row["size"],
                    exposures="|".join(x["exposure"] for x in row["actual_frames"]),
                    utc_midpoints="|".join(x["utc"] for x in row["actual_frames"]),
                    reviewed_at=proof.get("at"), model=proof.get("model"),
                    stage=proof.get("stage","legacy_visual") if version else "awaiting_sol",
                    screened_at=screen.get("at"), proposed_tracks=len(screen["tracks"]) if screen else None,
                    candidate_count=row["candidate_count"],
                    candidate_status="|".join(c["status"] for c in candidates),
                    matched_objects="|".join((c.get("verification") or {}).get("matched_object") or ""
                                             for c in candidates),
                    follow_up="|".join((c.get("follow_up") or {}).get("label") or "" for c in candidates)))
        except BaseException:
            f.close()
            temp.unlink(missing_ok=True)
            raise
    for destination in (path, path.with_name("searches-latest.csv")):
        try:
            temp.replace(destination)
            return str(destination)
        except PermissionError:
            continue
    # Excel on Windows can hold both conventional report paths open.
    # The completely written alternate report remains accessible in progress.json.
    return str(temp)


def candidate_totals(gids):
    return Counter(c["status"] for gid in gids for c in store.group(gid)["candidates"])


def recoveries(db, name, done_ids=()):
    rows = db.rows(name, "reserved") + db.rows(name, "ready")
    claimed = {r["tile_index"] for r in rows}
    for path in sorted((folder(name) / "discovery").glob("*.json")):
        marker = store.read_json(path)
        if marker["tile_index"] not in claimed:
            rows.append(marker)
    return deque(r for r in rows if r.get("gid") not in done_ids)


def execute(name, target=1000, size=320, workers=None, downloads=None,
            sol_concurrency=None, screen_workers=None, *, mode=None):
    import ledger
    import matrix_review
    if not (1 <= target <= MAX_TARGET and 128 <= size <= 1024):
        raise ValueError("Invalid campaign target or cutout size")
    previous = progress(name) or {}
    mode = mode or previous.get("mode", "screen")
    if mode not in {"screen", "combined"}:
        raise ValueError("Invalid campaign mode")
    screen_only = mode == "screen"
    if workers is None:
        workers = previous.get("tile_slots", DEFAULT_FIELD_WORKERS)
    field_concurrency(workers)
    if downloads is None:
        downloads = previous.get("download_slots", transfers.DEFAULT)
    if screen_workers is None:
        screen_workers = previous.get("screen_slots", screening.DEFAULT_WORKERS)
    if sol_concurrency is None:
        sol_concurrency = previous.get("sol_slots", sol_traffic.DEFAULT_CONCURRENCY)
    sol_traffic.concurrency(sol_concurrency)
    with (store.lock("campaign-runner", timeout=1), closing(ledger.Ledger()) as db,
          transfers.session(downloads) as download_window,
          closing(matrix_review.MatrixQueue(sol_concurrency, screen_workers,
                  defer_proposals=db.enqueue_screen if screen_only else None)) as visual):
        if not screen_only:
            matrix_review.recover_inputs()
        state = progress(name)
        if state and (state["target"] != target or state["size"] != size):
            raise ValueError("This campaign already exists with different parameters")
        if state is None:
            db.continue_grid(name, size)
        state = state or {"name": name, "target": target, "size": size, "started": store.now()}
        state["mode"] = mode
        db.import_groups(store.groups(True))
        if screen_only:
            db.restore_pending_screens(name)
        done_ids = [r["gid"] for r in db.rows(name, "reviewed", include_queued=screen_only)]
        if len(done_ids) > target:
            raise ValueError("Ledger already contains more completed reviews than the requested target")
        totals = candidate_totals(done_ids)
        stages = Counter()
        calls = set()
        def count_method(g):
            if not g["reviewed"]:
                stages["awaiting_sol"] += 1
                stages["awaiting_sol_tracks"] += len(g["screening"]["tracks"])
                return
            proof = g["review"]
            stages[proof.get("stage","legacy_visual")] += 1
            calls.update(proof.get("matrix_calls",[]))
        for gid in done_ids:
            g = store.group(gid)
            count_method(g)
            if g.get("review", {}).get("stage") in ("program_only","matrix"):
                store.retain_candidates(gid)  # finish any interrupted cleanup before resuming
        # A lease on the whole campaign makes all remaining in-flight records ours after restart.
        recovery = recoveries(db, name, set(done_ids))
        generation = uuid.uuid4().hex
        control = folder(name)/"download-control.json"
        with store.lock("download-control"):
            store.atomic_json(control, {"generation": generation, "slots": downloads,
                                        "tile_slots": workers, "screen_slots": screen_workers,
                                        "sol_slots": sol_concurrency, "requested_at": store.now()})
        state.update(download_generation=generation, last_run_started=store.now(), run_start_completed=len(done_ids))
        state.pop("pending_groups",None)
        if "paused_at" in state:
            state["last_paused_at"] = state.pop("paused_at")
        start_count = len(done_ids)
        speed_started = time.monotonic()
        traffic = visual.pool.traffic if visual.pool else sol_traffic.Traffic(sol_concurrency)
        futures = {}
        action = None

        def apply_control():
            nonlocal action, start_count, workers
            requested = store.read_json(control)
            if requested["generation"] != generation:
                return
            action = requested.get("action")
            if action:
                visual.screens.draining = True
            workers = requested["tile_slots"]
            if requested["screen_slots"] != visual.screens.slots:
                visual.screens.resize(requested["screen_slots"])
            if requested["sol_slots"] != traffic.slots:
                traffic.resize(requested["sol_slots"])
            past = download_window.resize(requested["slots"])
            if past is not None:
                past.update(start_completed=start_count, end_completed=len(done_ids), ended_at=store.now())
                state.setdefault("download_windows", []).append(past)
                start_count = len(done_ids)

        def publish(status, detail=""):
            network = download_window.snapshot()
            network["archive_window_completed_groups"] = len(done_ids)-start_count
            state.update(status=status, model=None if screen_only else review.active_model(), completed=len(done_ids),
                         candidates=sum(totals.values()), reviewed=len(done_ids)-stages["awaiting_sol"],
                         awaiting_sol=stages["awaiting_sol"], awaiting_sol_tracks=stages["awaiting_sol_tracks"],
                         tile_slots=workers, tile_active=sum(kind == "tile" for kind in futures.values()),
                         sol_waiting_tracks=len(visual.waiting), sol_inflight_batches=len(visual.pool.jobs) if visual.pool else 0,
                         **traffic.snapshot(), **visual.screens.snapshot(),
                         **run_speed(speed_started, state["run_start_completed"], len(done_ids)),
                         known=totals["known_match"], unmatched=totals["unmatched"],
                         query_errors=totals["query_error"], verification_pending=totals["pending"] + totals["query_error"],
                         program_only=stages["program_only"], matrix_groups=stages["matrix"],
                         legacy_visual=stages["legacy_visual"], matrix_calls=len(calls), **network,
                         updated=store.now(), detail=detail)
            if screen_only and status in {"complete", "paused", "stopped", "interrupted"}:
                state.update(screen_totals(name))
            store.atomic_json(folder(name) / "progress.json", state)
        publish("running")
        store.atomic_json(folder(name).parent / "current.json", {"name": name})
        failure = None
        def completed(gid):
            if gid not in done_ids:
                done_ids.append(gid)
                count_method(store.group(gid))
                totals.update(candidate_totals([gid]))
                if len(done_ids) % 50 == 0:
                    state["csv"] = export(name)

        def finish_action():
            done_ids[:] = [r["gid"] for r in db.rows(name, "reviewed", include_queued=screen_only)]
            totals.clear()
            totals.update(candidate_totals(done_ids))
            stages.clear()
            calls.clear()
            for gid in done_ids:
                count_method(store.group(gid))
            state["csv"] = export(name)
            publish("paused" if action == "pause" else "stopped")
            return state

        def finish_groups(checks):
            for gid in visual.finished:
                if screen_only:
                    if store.group(gid)["reviewed"]:
                        retry(finish_result, db, gid)
                    completed(gid)
                    continue
                group = retry(finish_result, db, gid)
                if group["candidates"]:
                    futures[checks.submit(retry, check_candidates, gid)] = "verify"
                else:
                    completed(gid)
            visual.finished.clear()

        try:
            with ThreadPoolExecutor(max_workers=MAX_FIELD_WORKERS) as pool, ThreadPoolExecutor(max_workers=3) as checks:
                while futures or visual.jobs or (not failure and not action and len(done_ids) < target):
                    apply_control()
                    n_tiles = sum(kind == "tile" for kind in futures.values())
                    available = target - len(done_ids) - len(visual.groups) - visual.screens.pending - len(futures)
                    while not failure and not action and n_tiles < workers and available > 0 and visual.can_accept:
                        row = recovery.popleft() if recovery else None
                        future = pool.submit(run_tile, name, size, row, tuple(done_ids))
                        futures[future] = "tile"
                        n_tiles += 1
                        available -= 1
                    blocked = not failure and not action and not visual.pump(
                        tail=n_tiles == 0 and available == 0, block=False)
                    finish_groups(checks)
                    jobs = futures.keys() | visual.jobs
                    if not jobs:
                        if blocked:
                            if state.get("status") != "waiting":
                                publish("waiting", "等待另一项矩阵复核释放调度锁")
                            time.sleep(.5)
                            continue
                        if failure or action or len(done_ids) == target:
                            break
                        raise RuntimeError("Incomplete campaign with no runnable work; saved fields can be resumed")
                    ready, _ = wait(jobs, timeout=1 if blocked or visual.screens.jobs else 2, return_when=FIRST_COMPLETED)
                    for future in ready:
                        try:
                            if future not in futures:
                                visual.collect(future)
                                continue
                            kind = futures.pop(future)
                            gid = future.result()
                            if gid:
                                if kind == "verify":
                                    completed(gid)
                                elif not action:
                                    visual.offer(gid)
                        except Exception as exc:
                            # Keep successful receipts and finish groups that already got all
                            # their votes; outstanding unsent proposals remain ready on disk.
                            if failure is None:
                                failure = exc
                    finish_groups(checks)
                    status = {"pause": "pausing", "stop": "stopping"}.get(action)
                    publish(status or ("draining" if failure else "running"), str(failure)[:1000] if failure else "")
            apply_control()
            if action:
                return finish_action()
            if failure:
                raise failure
            # A follow-up can refine an identification while other fields are still running.
            totals = candidate_totals(done_ids)
            if not screen_only and (totals["pending"] or totals["query_error"]):
                # One additional pass per execution, also available by resuming a
                # finished campaign after the catalog service has recovered.
                publish("verifying")
                for gid in done_ids:
                    if any(c["status"] in {"pending", "query_error"} for c in store.group(gid)["candidates"]):
                        apply_control()
                        if action:
                            return finish_action()
                        check_candidates(gid, delays=(0,))
                totals = candidate_totals(done_ids)
                apply_control()
                if action:
                    return finish_action()
            state["csv"] = export(name)
            publish("complete")
        except BaseException as exc:
            # A failed progress/checkpoint write can bypass the ordinary drain loop.
            # Wait for submitted votes to commit before reconciling the interruption.
            visual.close()
            done_ids[:] = [r["gid"] for r in db.rows(name, "reviewed", include_queued=screen_only)]
            totals = candidate_totals(done_ids)
            stages.clear()
            calls.clear()
            for gid in done_ids:
                count_method(store.group(gid))
            publish("interrupted", str(exc)[:1000])
            raise
        return state
