"""Native-pixel candidate crops in fixed 4×4 time-series contact sheets."""

import io
import json
import math
import re
import sqlite3
import time
import uuid
from collections import deque
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from contextlib import ExitStack, closing

from PIL import Image, ImageDraw

import motion
import review
import screening
import store
import sol_traffic


CAPACITY = 16
HEADER = 15


def database(path=None):
    path = path or store.DATA / "search-ledger.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=60)
    db.row_factory = sqlite3.Row
    db.execute("""CREATE TABLE IF NOT EXISTS matrix_votes(
        gid TEXT NOT NULL, screen_id TEXT NOT NULL, track_id TEXT NOT NULL,
        call_id TEXT NOT NULL, cell INTEGER NOT NULL, model TEXT NOT NULL,
        at TEXT NOT NULL, seconds REAL NOT NULL, result TEXT NOT NULL,
        PRIMARY KEY(gid,screen_id,track_id))""")
    db.executescript("""
        CREATE TABLE IF NOT EXISTS sol_batches(
            call_id TEXT PRIMARY KEY, roster TEXT NOT NULL, model TEXT NOT NULL, effort TEXT NOT NULL,
            concurrency INTEGER NOT NULL, first_ready REAL NOT NULL, batch_ready REAL NOT NULL,
            submitted REAL NOT NULL, finished REAL, status TEXT NOT NULL);
        CREATE TABLE IF NOT EXISTS sol_attempts(
            call_id TEXT NOT NULL, attempt INTEGER NOT NULL, started REAL NOT NULL, ended REAL NOT NULL,
            status TEXT NOT NULL, retry_delay REAL NOT NULL, cli_limit_signals INTEGER NOT NULL,
            usage_json TEXT NOT NULL, PRIMARY KEY(call_id,attempt));
    """)
    return db


def _bounds(values, size):
    # Fixed window throughout the sequence. Do not follow the moving source with the crop.
    lo, hi = math.floor(min(values)) - 14, math.ceil(max(values)) + 15
    width = min(size, max(48, hi - lo))
    start = max(0, min(size - width, (lo + hi - width) // 2))
    return start, start + width


def bounds(g, track):
    p = track["observations"]
    x0, x1 = _bounds([o["x"] for o in p], g["frames"][0]["width"])
    y0, y1 = _bounds([o["y"] for o in p], g["frames"][0]["height"])
    return x0, y0, x1, y1


def render(entries, read_crop=None):
    if not 1 <= len(entries) <= CAPACITY:
        raise ValueError("A matrix needs 1–16 candidate tracks")
    boxes = [bounds(g, t) for g, t in entries]
    stride_x = max(x1 - x0 for x0, y0, x1, y1 in boxes) + 2
    stride_y = max(y1 - y0 for x0, y0, x1, y1 in boxes) + HEADER + 2
    metadata = []
    data = []
    n_epochs = max(len(g["frames"]) for g, _ in entries)
    for i, ((g, tr), box) in enumerate(zip(entries, boxes)):
        obs = {o["frame_id"]: o for o in tr["observations"]}
        epochs = []
        for f in g["frames"]:
            p = obs.get(f["id"])
            epochs.append(
                {
                    "utc": f["utc"],
                    "xy": None
                    if p is None
                    else [round(p["x"] - box[0], 1), round(p["y"] - box[1], 1)],
                }
            )
        metadata.append(
            {"cell": i + 1, "width": box[2] - box[0], "height": box[3] - box[1], "epochs": epochs}
        )
    for k in range(n_epochs):
        plate = Image.new("L", (stride_x * 4, stride_y * 4), 0)
        draw = ImageDraw.Draw(plate)
        for i, ((g, _), box) in enumerate(zip(entries, boxes)):
            x = (i % 4) * stride_x + 1
            y = (i // 4) * stride_y + 1
            draw.text(
                (x, y),
                f"{i + 1:02d} / {k + 1}" if k < len(g["frames"]) else f"{i + 1:02d} / --",
                fill=190,
            )
            if k < len(g["frames"]):
                f = g["frames"][k]
                if read_crop is None:
                    with Image.open(store.directory(g["id"]) / (f["id"] + ".png")) as im:
                        crop = im.crop(box)
                else:
                    crop = read_crop(g, f, box)
                plate.paste(crop, (x, y + HEADER))
        buf = io.BytesIO()
        plate.save(buf, format="PNG")
        data.append(buf.getvalue())
    return data, metadata


PROMPT = """Review only the attached astronomical pixels. No tools, catalogs or files. The
attachments are a sequence of 4x4 contact sheets in time order. Each numbered cell is an
independent proposed track and stays in its fixed slot. Cells may have different dates.
Stay within ONE cell across epochs; never connect neighboring cells. Empty slots contain
no proposal. Each cutout uses original pixels at a fixed window, with no drawn tracks.
Metadata gives the UTC and the proposed xy relative to the top-left of that cell's IMAGE
(below the label), pixel zero at top-left. xy=null means no program detection in that epoch.
Positions are hypotheses, not proof. Compare the same positions in the other epochs, inspect
stationary stars, correlated background, saturation and detector gaps. Report 'moving' only
if the source itself plausibly moves on at least three proposed epochs with consistent
direction and rate. Report 'reject' for noise, fixed sources, or image artifacts. Use 'suspect'
if the pixels remain ambiguous and worth retaining. For EVERY occupied cell return exactly
one decision with its integer cell number, unique supported_epochs (1-based attachment
numbers among the proposed detections), and a brief concrete visual reason in Chinese.
Never infer a missing detection by interpolation. Fields follow: """


def validate(entries, answer):
    votes = answer.get("decisions") if isinstance(answer, dict) else None
    if not isinstance(votes, list) or len(votes) != len(entries):
        raise ValueError("Incomplete matrix response; keeping all unclassified images")
    by_cell = {}
    for vote in votes:
        if not isinstance(vote, dict):
            raise ValueError("Missing matrix decision")
        cell = vote.get("cell")
        if type(cell) is not int or not 1 <= cell <= len(entries) or cell in by_cell:
            raise ValueError("Duplicate or invalid matrix cell")
        g, tr = entries[cell - 1]
        eligible = {p["frame_id"] for p in tr["observations"]}
        epochs, reason, v = vote.get("supported_epochs"), vote.get("reason"), vote.get("verdict")
        if (
            v not in {"moving", "reject", "suspect"}
            or not isinstance(reason, str)
            or not reason.strip()
            or not isinstance(epochs, list)
            or any(type(n) is not int or not 1 <= n <= len(g["frames"]) for n in epochs)
            or len(set(epochs)) != len(epochs)
        ):
            raise ValueError("Invalid matrix verdict")
        ids = [g["frames"][n - 1]["id"] for n in sorted(epochs)]
        if not set(ids) <= eligible or (v == "moving" and len(ids) < 3):
            raise ValueError("Unsupported epochs in matrix verdict")
        by_cell[cell] = {"verdict": v, "reason": reason.strip(), "supported_frames": ids}
    return by_cell


def _clear_temp(folder):
    if folder.parent != store.DATA / "groups" or not re.fullmatch(r"\.(?:matrix|solbench)-[0-9a-f]{32}", folder.name):
        raise ValueError("Invalid matrix staging path")
    if not folder.exists():
        return
    if folder.resolve().parent != (store.DATA / "groups").resolve() or folder.is_symlink():
        raise ValueError("Unexpected matrix staging directory")
    for f in folder.glob("epoch-*.png"):
        f.unlink()
    folder.rmdir()


def recover_inputs():
    with ExitStack() as lease:
        try:
            lease.enter_context(store.lock("matrix-review", timeout=0))
        except TimeoutError:
            return  # another live coordinator owns the staging files
        for path in (store.DATA / "groups").glob(".matrix-*"):
            if re.fullmatch(r"\.matrix-[0-9a-f]{32}", path.name):
                _clear_temp(path)


def _one_batch(
    entries, traffic=None, *, prepared=None, call_id=None, timing=None, record_file=None
):
    traffic = traffic or sol_traffic.Traffic(1)
    call_id = call_id or uuid.uuid4().hex
    now = time.time()
    first_ready, batch_ready, submitted = timing or (now, now, now)
    roster = json.dumps(
        [(g["id"], g["screening"]["id"], tr["id"]) for g, tr in entries], separators=(",", ":")
    )
    prefix = ".solbench-" if record_file is not None else ".matrix-"
    folder = store.DATA / "groups" / (prefix + call_id)
    start = time.monotonic()
    with closing(database(record_file)) as db, db:
        old = db.execute(
            "SELECT roster,status FROM sol_batches WHERE call_id=?", (call_id,)
        ).fetchone()
        if old and old["roster"] != roster:
            raise ValueError("Stored batch belongs to different candidates")
        if old and old["status"] == "complete":
            return call_id
        db.execute(
            "INSERT OR IGNORE INTO sol_batches VALUES(?,?,?,?,?,?,?,?,NULL,'running')",
            (
                call_id,
                roster,
                review.MODEL,
                review.REASONING_EFFORT,
                traffic.slots,
                first_ready,
                batch_ready,
                submitted,
            ),
        )
        db.execute(
            "UPDATE sol_batches SET status='running',finished=NULL WHERE call_id=?", (call_id,)
        )
        previous = db.execute(
            "SELECT count(*) FROM sol_attempts WHERE call_id=?", (call_id,)
        ).fetchone()[0]

    def save_attempt(a):
        with closing(database(record_file)) as db, db:
            db.execute(
                "INSERT INTO sol_attempts VALUES(?,?,?,?,?,?,?,?)",
                (
                    call_id,
                    previous + a["attempt"],
                    a["start"],
                    a["end"],
                    a["status"],
                    a["retry_delay_seconds"],
                    a.get("rate_limit_signals", 0),
                    json.dumps(a.get("usage", {})),
                ),
            )

    try:
        if prepared is None:
            with ExitStack() as leases:
                locks = {store.image_lock_name(g["id"]): g["id"] for g, _ in entries}
                for name in sorted(locks):
                    leases.enter_context(store.hold_images(locks[name]))
                images, metadata = render(entries)
        else:
            images, metadata = prepared
        with store.lock():
            store._ensure_capacity(store.inventory()[1], sum(map(len, images)), (), None)
            folder.mkdir()
            paths = []
            for i, png in enumerate(images):
                path = folder / f"epoch-{i + 1}.png"
                path.write_bytes(png)
                paths.append(path)
        prompt = PROMPT + json.dumps(metadata, separators=(",", ":"))

        def request(telemetry):
            answer = review.invoke_images(
                paths, prompt, store.ROOT / "matrix-schema.json", review.MODEL, telemetry=telemetry
            )
            return validate(entries, answer)

        by_cell = traffic.run(request, on_attempt=save_attempt)
        seconds = time.monotonic() - start
        with closing(database(record_file)) as db, db:
            for i, (g, tr) in enumerate(entries, 1):
                decision = {**by_cell[i], "reasoning_effort": review.REASONING_EFFORT}
                db.execute(
                    "INSERT INTO matrix_votes VALUES(?,?,?,?,?,?,?,?,?)",
                    (
                        g["id"],
                        g["screening"]["id"],
                        tr["id"],
                        call_id,
                        i,
                        review.MODEL,
                        store.now(),
                        seconds,
                        json.dumps(decision, ensure_ascii=False),
                    ),
                )
            db.execute(
                "UPDATE sol_batches SET finished=?,status='complete' WHERE call_id=?",
                (time.time(), call_id),
            )
        return call_id
    except BaseException:
        with closing(database(record_file)) as db, db:
            db.execute(
                "UPDATE sol_batches SET status='failed',finished=? WHERE call_id=? AND status!='complete'",
                (time.time(), call_id),
            )
        raise
    finally:
        _clear_temp(folder)


class BatchPool:
    """One future per matrix. The caller refills individual slots on completion."""

    def __init__(self, concurrency):
        self.traffic = sol_traffic.Traffic(concurrency)
        self.executor = ThreadPoolExecutor(max_workers=sol_traffic.MAX_CONCURRENCY,
                                           thread_name_prefix="sol-matrix")
        self.jobs = {}

    @property
    def free(self):
        return max(0, self.traffic.slots - len(self.jobs))

    def submit(self, entries, *, first_ready, batch_ready, **options):
        if self.free <= 0 or not 1 <= len(entries) <= CAPACITY:
            raise ValueError("No available slot or invalid matrix size")
        future = self.executor.submit(
            _one_batch,
            entries,
            self.traffic,
            timing=(first_ready, batch_ready, time.time()),
            **options,
        )
        self.jobs[future] = entries
        return future

    def collect(self, future):
        entries = self.jobs.pop(future)
        return future.result(), entries

    def close(self):
        self.executor.shutdown(wait=True)
        self.jobs.clear()


def finish_empty(g):
    return review.record(
        g["id"],
        {"note": "程序在本组有效曝光中未找到符合条件的三帧移动轨迹。", "candidates": []},
        None,
        motion.VERSION,
        stage="program_only",
        screen_id=g["screening"]["id"],
    )


def _finish_visual(db, g):
    screen = g["screening"]
    rows = {
        r["track_id"]: r
        for r in db.execute(
            "SELECT * FROM matrix_votes WHERE gid=? AND screen_id=?", (g["id"], screen["id"])
        )
    }
    tracks = []
    decisions = []
    for tr in screen["tracks"]:
        row = rows[tr["id"]]
        v = json.loads(row["result"])
        decisions.append(
            {"proposal": tr["id"], "call_id": row["call_id"], "cell": row["cell"], **v}
        )
        if v["verdict"] == "reject":
            continue
        obs = tr["observations"]
        if v["verdict"] == "moving":
            obs = [p for p in obs if p["frame_id"] in v["supported_frames"]]
        tracks.append({"evidence": v["reason"], "observations": obs, "proposal": tr["id"], **v})
    note = f"程序提出 {len(decisions)} 条轨迹，Sol 复核后保留 {len(tracks)} 条。"
    # Receipts include rejected cells as well, so a negative decision is auditable after cleanup.
    review.record(
        g["id"],
        {"note": note, "candidates": tracks},
        review.MODEL,
        "4×4 原像素候选复核",
        stage="matrix",
        screen_id=screen["id"],
        calls=sorted({r["call_id"] for r in rows.values()}),
    )


def outstanding(g, db):
    saved = {
        r[0]
        for r in db.execute(
            "SELECT track_id FROM matrix_votes WHERE gid=? AND screen_id=?",
            (g["id"], g["screening"]["id"]),
        )
    }
    return [t for t in g["screening"]["tracks"] if t["id"] not in saved]


class MatrixQueue:
    """Stream proposals through independent slots. Only the coordinator mutates this queue."""

    def __init__(self, concurrency, screen_workers=screening.DEFAULT_WORKERS, *, on_finished=None,
                 defer_proposals=None):
        self.defer_proposals = defer_proposals
        self.screens = screening.ScreenPool(screen_workers) if screen_workers is not None else None
        self.pool = BatchPool(concurrency) if defer_proposals is None else None
        self.db = database() if self.pool else None
        self.waiting = deque()
        self.groups = {}
        self.remaining = {}
        self.finished = []
        self.on_finished = on_finished
        self.lease = None
        self.tail_at = None

    @property
    def jobs(self):
        return (set(self.screens.jobs) if self.screens else set()) | (set(self.pool.jobs) if self.pool else set())

    @property
    def can_accept(self):
        # Leave room for archive requests already in flight when either stage fills.
        return ((not self.screens or self.screens.pending < 2 * self.screens.slots) and
                (not self.pool or len(self.waiting) < max(64, self.pool.traffic.slots * CAPACITY)))

    def offer(self, gid):
        group = store.group(gid)
        if group.get("screening") or group["reviewed"]:
            self.add(group)
        elif self.screens:
            self.screens.submit(gid)
        else:
            raise ValueError(f"No saved FITS screen for review group {gid}")

    def _finished(self, gid):
        if self.on_finished is not None:
            self.on_finished(gid)
        self.finished.append(gid)

    def add(self, g, arrived=None):
        gid = g["id"]
        if gid in self.groups:
            return
        if g["reviewed"]:
            self._finished(gid)
            return
        if not g["screening"]["tracks"]:
            finish_empty(g)
            self._finished(gid)
            return
        if self.defer_proposals:
            self.defer_proposals(g)
            self._finished(gid)
            return
        tracks = outstanding(g, self.db)
        if not tracks:
            _finish_visual(self.db, g)
            self._finished(gid)
            return
        arrived = time.time() if arrived is None else arrived
        self.groups[gid] = (g, arrived)
        self.remaining[gid] = len(tracks)
        self.waiting.extend((g, tr, arrived) for tr in tracks)

    def _release_if_idle(self):
        if self.lease is not None and not self.pool.jobs:
            self.lease.close()
            self.lease = None

    def pump(self, *, tail, block=True):
        if not self.pool:
            return True
        tail = tail and not (self.screens and self.screens.pending)
        self.tail_at = (self.tail_at or time.time()) if tail else None
        minimum = 1 if tail else CAPACITY
        if len(self.waiting) < minimum or not self.pool.free:
            return True
        if self.lease is None:
            # Keep the cross-process manual/campaign exclusion only while there is work to send.
            # Refresh receipts after acquiring the lease: another reviewer may have finished.
            lease = ExitStack()
            try:
                lease.enter_context(store.lock("matrix-review", timeout=1200 if block else 0))
            except TimeoutError:
                if block:
                    raise
                return False
            self.lease = lease
            for path in (store.DATA / "groups").glob(".matrix-*"):
                if re.fullmatch(r"\.matrix-[0-9a-f]{32}", path.name):
                    _clear_temp(path)
            existing = list(self.groups.items())
            self.waiting.clear()
            self.groups.clear()
            self.remaining.clear()
            for gid, (_, arrived) in existing:
                self.add(store.group(gid), arrived)
        while self.pool.free and len(self.waiting) >= minimum:
            batch = [self.waiting.popleft() for _ in range(min(CAPACITY, len(self.waiting)))]
            last_arrival = max(r[2] for r in batch)
            ready = last_arrival if len(batch) == CAPACITY else max(self.tail_at, last_arrival)
            self.pool.submit(
                [(g, t) for g, t, _ in batch],
                first_ready=min(r[2] for r in batch),
                batch_ready=ready,
            )
        self._release_if_idle()
        return True

    def collect(self, future):
        if self.screens and future in self.screens.jobs:
            self.add(self.screens.collect(future))
            return
        try:
            _, entries = self.pool.collect(future)
            for group, _ in entries:
                gid = group["id"]
                self.remaining[gid] -= 1
                if self.remaining[gid] == 0:
                    _finish_visual(self.db, group)
                    del self.remaining[gid], self.groups[gid]
                    self._finished(gid)
        finally:
            self._release_if_idle()

    def close(self):
        try:
            if self.screens:
                self.screens.close()
        finally:
            try:
                if self.pool:
                    self.pool.close()
            finally:
                if self.lease is not None:
                    self.lease.close()
                    self.lease = None
                if self.db:
                    self.db.close()


def review_groups(gids, concurrency=1, *, full_only=False,
                  screen_workers=screening.DEFAULT_WORKERS, on_finished=None):
    pending = deque(dict.fromkeys(gids))
    failure = None
    with closing(MatrixQueue(concurrency, screen_workers, on_finished=on_finished)) as queue:
        if len(pending) == 1:
            # A single group has nothing to screen in parallel; skip process startup.
            queue.add(motion.prepare(pending.popleft()))
        while True:
            blocked = False
            if not failure:
                try:
                    if pending and queue.can_accept:
                        queue.offer(pending.popleft())
                    blocked = not queue.pump(tail=not pending and not full_only, block=False)
                except Exception as exc:
                    failure = exc
            jobs = queue.jobs
            if pending and not failure and queue.can_accept:
                ready = [job for job in jobs if job.done()]
            elif jobs:
                ready, _ = wait(jobs, timeout=1 if blocked else None, return_when=FIRST_COMPLETED)
            elif blocked:
                time.sleep(0.5)
                continue
            else:
                break
            for job in ready:
                try:
                    queue.collect(job)
                except Exception as exc:
                    if failure is None:
                        failure = exc
        if failure:
            raise failure
        return queue.finished
