"""Measure real Sol concurrency on an identical, preassembled set of archived candidate matrices."""

import argparse
from collections import Counter, defaultdict
from concurrent.futures import FIRST_COMPLETED, wait
from contextlib import closing
import csv
import hashlib
import io
import json
import random
import sqlite3
import statistics
import time

from PIL import Image

import archive
import matrix_review as matrix
import review
import store
import transfers


LEVELS = (2, 8, 20)
COUNT = 20
REFERENCE = "blind-1000-ps1-point-track-v1"


def load_workload(root):
    with closing(
        sqlite3.connect((root / "work" / "search-ledger.sqlite3").as_uri() + "?mode=ro", uri=True)
    ) as db:
        keys = list(db.execute("SELECT gid,track_id FROM matrix_votes ORDER BY gid,track_id"))
    if len(keys) != 31:
        raise ValueError("Expected the frozen 31-proposal validation corpus")
    groups = {}
    source_tracks = {}
    for gid, track_id in keys:
        if gid not in groups:
            full = store.read_json(root / "work" / "groups" / gid / "group.json")
            groups[gid] = {k: full[k] for k in ("id", "ra", "dec", "size", "frames")}
            source_tracks[gid] = {t["id"]: t for t in full["screening"]["tracks"]}
    items = {(gid, f["id"]): (g, f) for gid, g in groups.items() for f in g["frames"]}

    def load(key):
        g, f = items[key]
        path = store.directory(g["id"]) / (f["id"] + ".png")
        if path.is_file():
            with Image.open(path) as im:
                return key, im.convert("L"), False
        raw, meta = archive.fetch_frame(g, f, g["size"])
        if (
            meta["utc"] != f["utc"]
            or meta["wcs"] != f["wcs"]
            or meta["source_url"] != f["source_url"]
        ):
            raise ValueError(f"Original exposure no longer matches {key}")
        with Image.open(io.BytesIO(archive.preview_png(raw))) as im:
            return key, im.convert("L"), True

    frames = {}
    downloaded = 0
    with transfers.session():
        for key, image, fetched in transfers.ordered(load, items):
            frames[key] = image
            downloaded += fetched

    def read_crop(g, f, box):
        return frames[g["id"], f["id"]].crop(box)

    rng = random.Random(93271)
    rng.shuffle(keys)
    matrices = []
    digest = hashlib.sha256()
    for index in range(COUNT):
        sample = [keys[(16 * index + i) % len(keys)] for i in range(16)]
        rng.shuffle(sample)
        entries = []
        for gid, tid in sample:
            # Independent benchmark occurrences; the scientific ledger and its vote keys are untouched.
            g = {**groups[gid], "screening": {"id": f"load-test-{index:02d}"}}
            entries.append((g, source_tracks[gid][tid]))
        images, meta = matrix.render(entries, read_crop=read_crop)
        digest.update(json.dumps([sample, meta], sort_keys=True).encode())
        for png in images:
            digest.update(png)
        matrices.append((entries, (images, meta)))
    digest.update(matrix.PROMPT.encode())
    digest.update((store.ROOT / "matrix-schema.json").read_bytes())
    return (
        matrices,
        digest.hexdigest(),
        {
            "unique_tracks": len(keys),
            "source_fields": len(groups),
            "exposures": len(frames),
            "refetched_to_memory": downloaded,
        },
    )


def summarize(dbfile, root):
    ref = store.read_json(root / "validation.json")
    known = {}
    for finding in ref["findings"]:
        if finding["status"] == "known_match":
            g = store.read_json(root / "work" / "groups" / finding["gid"] / "group.json")
            c = next(c for c in g["candidates"] if c["id"] == finding["candidate"])
            known[g["id"], c["proposal"]] = finding["object"]
    with closing(sqlite3.connect(dbfile.as_uri()+"?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        batches = list(db.execute("SELECT * FROM sol_batches ORDER BY submitted"))
        attempts = list(db.execute("SELECT * FROM sol_attempts ORDER BY started"))
        votes = list(db.execute("SELECT * FROM matrix_votes"))
    complete = [b for b in batches if b["status"] == "complete"]
    if not complete:
        return {"completed": 0}
    wall = max(b["finished"] for b in complete) - min(b["submitted"] for b in batches)
    durations = [b["finished"] - b["submitted"] for b in complete]
    first_wave = {b["call_id"] for b in batches[:batches[0]["concurrency"]]}
    first_launches = [a["started"] for a in attempts if a["call_id"] in first_wave and a["attempt"] == 1]
    edges = [(a["started"], 1) for a in attempts] + [(a["ended"], -1) for a in attempts]
    peak = active = 0
    for _, delta in sorted(edges):
        active += delta
        peak = max(active, peak)
    quality = defaultdict(Counter)
    other = Counter()
    kept = {"moving", "suspect"}
    rosters = {b["call_id"]: json.loads(b["roster"]) for b in complete}
    for row in votes:
        expected = rosters[row["call_id"]][row["cell"] - 1]
        if expected != [row["gid"], row["screen_id"], row["track_id"]]:
            raise RuntimeError("Cell identity differs from submitted matrix")
        if (
            row["model"] != review.MODEL
            or json.loads(row["result"])["reasoning_effort"] != review.REASONING_EFFORT
        ):
            raise RuntimeError("Unexpected model or reasoning effort in receipt")
        verdict = json.loads(row["result"])["verdict"]
        obj = known.get((row["gid"], row["track_id"]))
        if obj:
            quality[obj][verdict] += 1
        else:
            other[verdict] += 1
    known_shown = sum(sum(v.values()) for v in quality.values())
    known_kept = sum(v[k] for v in quality.values() for k in kept)
    weak = quality["(209591) 2004 XB128"]
    return {
        "completed": len(complete),
        "cells": len(votes),
        "wall_seconds": wall,
        "batches_per_minute": 60 * len(complete) / wall,
        "slowest_seconds": max(durations),
        "median_seconds": statistics.median(durations),
        "peak_client_requests": peak,
        "attempts": len(attempts),
        "retries": sum(a["attempt"] > 1 for a in attempts),
        "rate_limited_attempts": sum(a["status"] == "rate_limited" for a in attempts),
        "cli_rate_limit_signals": sum(a["cli_limit_signals"] for a in attempts),
        "max_ready_queue_seconds": max(b["submitted"] - b["batch_ready"] for b in complete),
        "first_wave_launch_span_seconds": max(first_launches)-min(first_launches) if first_launches else None,
        "known_shown": known_shown,
        "known_kept": known_kept,
        "weak_shown": sum(weak.values()),
        "weak_kept": sum(weak[k] for k in kept),
        "other_kept": sum(other[k] for k in kept),
        "known_decisions": dict(quality),
        "previously_rejected_decisions": dict(other),
    }


def publish_results(out, source, result):
    if sorted(a["requested_slots"] for a in result["arms"]) != list(LEVELS):
        raise ValueError("Missing concurrency arm")
    plan = None
    batch_table = []
    object_table = []
    cells = {}
    for arm in result["arms"]:
        if arm["digest"] != result["input_sha256"]:
            raise ValueError("Benchmark image digests do not match")
        level = arm["requested_slots"]
        path = out / f"slots-{level:02d}" / "receipts.sqlite3"
        arm.update(summarize(path, source))
        if arm["completed"] != COUNT or arm["cells"] != COUNT * matrix.CAPACITY:
            raise ValueError(f"Missing completed receipts at {level} slots")
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
            db.row_factory = sqlite3.Row
            batches = list(
                db.execute("SELECT * FROM sol_batches WHERE status='complete' ORDER BY submitted")
            )
            memberships = {}
            for b in batches:
                roster = json.loads(b["roster"])
                groups = {screen for _, screen, _ in roster}
                if (
                    len(groups) != 1
                    or len(roster) != 16
                    or len({(gid, tid) for gid, _, tid in roster}) != 16
                ):
                    raise ValueError("Invalid full-matrix benchmark roster")
                batch_id = groups.pop()
                memberships[batch_id] = roster
                batch_table.append(
                    [
                        level,
                        batch_id,
                        b["call_id"],
                        round(b["submitted"] - batches[0]["submitted"], 3),
                        round(b["finished"] - batches[0]["submitted"], 3),
                        round(b["finished"] - b["submitted"], 3),
                    ]
                )
            if plan is not None and memberships != plan:
                raise ValueError("Different cell membership across concurrency settings")
            plan = memberships
            for v in db.execute("SELECT screen_id,cell,gid,track_id,result FROM matrix_votes"):
                key = (v["screen_id"], v["cell"], v["gid"], v["track_id"])
                cells.setdefault(key, {})[level] = json.loads(v["result"])
        for name, counts in arm["known_decisions"].items():
            object_table.append(
                [
                    level,
                    name,
                    sum(counts.values()),
                    counts.get("moving", 0),
                    counts.get("suspect", 0),
                    counts.get("reject", 0),
                ]
            )
    if len(cells) != COUNT * matrix.CAPACITY or any(set(v) != set(LEVELS) for v in cells.values()):
        raise ValueError("Missing paired decisions across arms")
    for a in result["arms"]:
        n = a["requested_slots"]
        a["retention_disagreements_vs_2"] = sum(
            (v[n]["verdict"] == "reject") != (v[2]["verdict"] == "reject") for v in cells.values()
        )
    store.atomic_json(out / "comparison.json", result)
    keys = [
        "requested_slots",
        "completed",
        "cells",
        "wall_seconds",
        "batches_per_minute",
        "slowest_seconds",
        "peak_client_requests",
        "attempts",
        "retries",
        "rate_limited_attempts",
        "cli_rate_limit_signals",
        "known_kept",
        "known_shown",
        "weak_kept",
        "weak_shown",
        "other_kept",
        "retention_disagreements_vs_2",
        "spans_restart",
    ]
    with (out / "timings.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.DictWriter(f, keys, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(result["arms"])
    for filename, headers, rows in [
        (
            "batch-timeline.csv",
            ["slots", "batch", "call_id", "submit_offset_s", "finish_offset_s", "duration_s"],
            batch_table,
        ),
        (
            "known-targets.csv",
            ["slots", "object", "appearances", "moving", "suspect", "reject"],
            object_table,
        ),
        (
            "cell-decisions.csv",
            ["batch", "cell", "group", "proposal", *(f"verdict_{n}" for n in LEVELS)],
            [[*k, *(cells[k][n]["verdict"] for n in LEVELS)] for k in sorted(cells)],
        ),
    ]:
        with (out / filename).open("w", encoding="utf-8-sig", newline="") as f:
            w = csv.writer(f)
            w.writerow(headers)
            w.writerows(rows)


def run_arm(out, level, matrices, digest, source):
    folder = out / f"slots-{level:02d}"
    path = folder / "receipts.sqlite3"
    statusfile = folder / "progress.json"
    previous = store.read_json(statusfile) if statusfile.exists() else {}
    if previous and previous.get("digest") != digest:
        raise ValueError("Matrix pixels differ from this arm's existing receipts")
    if previous.get("status") == "complete":
        return previous
    with closing(matrix.database(path)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        done = {r[0] for r in db.execute("SELECT call_id FROM sol_batches WHERE status='complete'")}
    traffic = matrix.BatchPool(level)
    now = time.time()
    pending = []
    for i, (entries, prepared) in enumerate(matrices):
        call_id = hashlib.sha256(f"{digest}/{level}/{i}".encode()).hexdigest()[:32]
        if call_id not in done:
            pending.append((call_id, entries, prepared))
    state = {
        "status": "running",
        "requested_slots": level,
        "digest": digest,
        "matrices": COUNT,
        "model": review.MODEL,
        "reasoning_effort": review.REASONING_EFFORT,
        "assembly_wait_seconds": 0,
        "spans_restart": bool(previous),
        "completed": len(done),
        "started_at": previous.get("started_at", store.now()),
    }

    def publish():
        state.update(traffic.traffic.snapshot(), updated=store.now())
        store.atomic_json(statusfile, state)

    publish()
    failure = None
    try:
        while traffic.jobs or (pending and failure is None):
            while pending and traffic.free and failure is None:
                cid, entries, images = pending.pop(0)
                traffic.submit(
                    entries,
                    first_ready=now,
                    batch_ready=now,
                    prepared=images,
                    call_id=cid,
                    record_file=path,
                )
            ready, _ = wait(traffic.jobs, timeout=20, return_when=FIRST_COMPLETED)
            for job in ready:
                try:
                    traffic.collect(job)
                    state["completed"] += 1
                except Exception as exc:
                    failure = failure or exc
            if failure:
                state.update(status="draining", detail=str(failure)[:750])
            publish()
        if failure:
            raise failure
        state.update(summarize(path, source))
        if state["completed"] != COUNT or state["cells"] != COUNT * matrix.CAPACITY:
            raise RuntimeError("Incomplete benchmark receipts")
        state["status"] = "complete"
        publish()
        print(
            f"{level} slots: {state['wall_seconds']:.1f}s, peak {state['peak_client_requests']}, "
            f"{state['batches_per_minute']:.2f} batches/min",
            flush=True,
        )
        return state
    except BaseException as exc:
        state.update(status="interrupted", detail=str(exc)[:750])
        publish()
        raise
    finally:
        traffic.close()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", default="sol-concurrency-v1")
    a = parser.parse_args()
    source = store.DATA / "validation" / REFERENCE
    out = store.DATA / "validation" / store.identifier(a.run)
    if (out / "comparison.json").exists():
        publish_results(out, source, store.read_json(out / "comparison.json"))
        print(out / "comparison.json")
        return
    with store.lock("sol-concurrency-benchmark", timeout=1):
        for p in (store.DATA / "groups").glob(".solbench-*"):
            matrix._clear_temp(p)
        matrices, digest, inputs = load_workload(source)
        print(
            f"Prepared {len(matrices)} full native matrices; {inputs}; digest {digest[:16]}",
            flush=True,
        )
        arms = [run_arm(out, n, matrices, digest, source) for n in LEVELS]
        result = {
            "scope": "20 preassembled real-image matrices, independent Sol calls; candidate samples repeat",
            "input_sha256": digest,
            "inputs": inputs,
            "at": store.now(),
            "arms": arms,
        }
        publish_results(out, source, result)
        print(out / "comparison.json", flush=True)


if __name__ == "__main__":
    main()
