"""Replay frozen search fields in an isolated store; never add them to survey progress."""

import argparse
import csv
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import json
import math
import os
from pathlib import Path
import random
import sqlite3
import tempfile
import time

import motion
import store


def read_ids(root, name):
    uri = (root / "search-ledger.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as db:
        return [
            r[0]
            for r in db.execute(
                "SELECT gid FROM searches WHERE campaign=? AND status='reviewed' ORDER BY tile_index",
                (name,),
            )
        ]


def screen(name, out, workers):
    ids = read_ids(store.DATA, name)

    def process(gid):
        g = store.group(gid)
        # Whitelist inputs. The detector cannot see the reference labels or previous measurements.
        inputs = {k: g[k] for k in ("id", "size", "frames")}
        return gid, motion.detect(inputs)

    start = time.perf_counter()
    with ThreadPoolExecutor(max_workers=workers) as pool:
        results = dict(pool.map(process, ids))
    data = {
        "campaign": name,
        "version": motion.VERSION,
        "workers": workers,
        "seconds": time.perf_counter() - start,
        "results": results,
    }
    store.atomic_json(out / "screening.json", data)
    print(
        json.dumps(
            {
                "groups": len(ids),
                "seconds": data["seconds"],
                "positive_groups": sum(bool(s["tracks"]) for s in results.values()),
                "proposals": sum(len(s["tracks"]) for s in results.values()),
            }
        )
    )


def prepare_review(source, work, results):
    for gid, result in results.items():
        if not result["tracks"]:
            continue
        original = store.read_json(source / "groups" / gid / "group.json")
        folder = work / "groups" / gid
        folder.mkdir(parents=True, exist_ok=True)
        if not (folder / "group.json").exists():
            g = {
                k: original[k]
                for k in ("id", "size", "frames", "created", "ra", "dec", "night", "skycell")
            }
            for frame in g["frames"]:
                frame.pop("image_retained", None)
            g.update(
                reviewed=False,
                released=False,
                field_role="search",
                candidates=[],
                note="",
                label=gid,
                screening=result,
            )
            store.atomic_json(folder / "group.json", g)
        if not store.read_json(folder / "group.json")["reviewed"]:
            for frame in original["frames"]:
                for ext in (".fits", ".png"):
                    dest = folder / (frame["id"] + ext)
                    if not dest.exists():
                        os.link(source / "groups" / gid / dest.name, dest)


def compare(points, actual):
    ref = {p["frame_id"]: p for p in actual}
    return (
        sum(
            p["frame_id"] in ref
            and math.hypot(p["x"] - ref[p["frame_id"]]["x"], p["y"] - ref[p["frame_id"]]["y"]) <= 5
            for p in points
        )
        >= 3
    )


def run_review(source, out):
    import matrix_review
    from verification import verify_track

    if (out / "validation.json").is_file():
        print(f"Completed replay: {out / 'validation.json'}")
        return
    config = store.read_json(out / "screening.json")
    if config["version"] != motion.VERSION:
        raise ValueError("Replay screening version mismatch")
    results = config["results"]
    store.DATA = out / "work"
    prepare_review(source, store.DATA, results)
    positive = [gid for gid, s in results.items() if s["tracks"]]
    start = time.perf_counter()
    matrix_review.review_groups(positive, concurrency=2)
    elapsed = time.perf_counter() - start
    visual_timing = out / "visual-timing.json"
    if not visual_timing.exists():
        store.atomic_json(visual_timing, {"seconds":elapsed})
    check_start = time.perf_counter()
    # Open historical labels only after all matrix decisions have been committed.
    actual, findings, false_before = [], [], []
    for gid, screening in results.items():
        old = store.read_json(source / "groups" / gid / "group.json")
        new = store.group(gid)["candidates"] if screening["tracks"] else []
        for c in old["candidates"]:
            row = {
                "gid": gid,
                "id": c["id"],
                "object": (c.get("verification") or {}).get("matched_object"),
                "program": any(
                    compare(t["observations"], c["observations"]) for t in screening["tracks"]
                ),
                "matrix": any(compare(t["observations"], c["observations"]) for t in new),
            }
            (actual if c["status"] == "known_match" else false_before).append(row)
        for c in new:
            check_path = out / "checks" / (gid + "-" + c["id"] + ".json")
            check = store.read_json(check_path) if check_path.exists() else None
            if not check or check["status"] == "query_error":
                check = verify_track(c["observations"])
                store.atomic_json(check_path, check)
            findings.append(
                {
                    "gid": gid,
                    "candidate": c["id"],
                    "verdict": c.get("verdict"),
                    "status": check["status"],
                    "object": check["matched_object"],
                    "max_residual_arcsec": check.get("max_residual_arcsec"),
                    "observations": c["observations"],
                }
            )
    with closing(matrix_review.database()) as db:
        batches = [
            dict(r)
            for r in db.execute(
                "SELECT call_id,count(*) AS occupied FROM matrix_votes GROUP BY call_id ORDER BY call_id"
            )
        ]
    report = {
        "campaign": config["campaign"],
        "version": config["version"],
        "groups": len(results),
        "exposures": sum(len(r["sources"]) for r in results.values()),
        "screen_seconds": config["seconds"],
        "visual_seconds_this_invocation": store.read_json(visual_timing)["seconds"],
        "positive_groups": len(positive),
        "checks_and_comparison_seconds": time.perf_counter() - check_start,
        "proposals": sum(len(s["tracks"]) for s in results.values()),
        "model": "gpt-6.2-sol",
        "batches": batches,
        "prior_known": actual,
        "prior_false": false_before,
        "findings": findings,
        "verdict_counts": dict(Counter(c["verdict"] for c in findings)),
    }
    store.atomic_json(out / "validation.json", report)
    # Only remove the isolated workspace's hardlinks, after saving measurements and evidence.
    for gid in positive:
        group = store.group(gid)
        store._release_files(group, "isolated replay complete")
    print(
        json.dumps(
            {k: v for k, v in report.items() if k not in ("batches", "findings")}, ensure_ascii=True
        )
    )


def paired(source, out, name, workers):
    """A bounded same-cache A/B timing, including a known-positive field in the sample."""
    import matrix_review
    import review

    if (out / "paired-timing.json").is_file():
        print(f"Completed timing comparison: {out / 'paired-timing.json'}")
        return
    selected = read_ids(source, name)
    positive = next(
        g
        for g in selected
        if any(c["status"] == "known_match" for c in store.group(g)["candidates"])
    )
    ids = [positive, *random.Random(53).sample([g for g in selected if g != positive], 31)]
    with tempfile.TemporaryDirectory(dir=out, prefix="paired-") as temp:
        store.DATA = Path(temp)
        for gid in ids:
            old = store.read_json(source / "groups" / gid / "group.json")
            g = {
                k: old[k]
                for k in ("id", "size", "frames", "created", "ra", "dec", "night", "skycell")
            }
            g.update(reviewed=False, candidates=[], released=False, note="", field_role="search")
            store.save_group(g)
            for path in store._image_paths(g):
                os.link(source / "groups" / gid / path.name, path)

        def legacy(gid):
            frames = review.packet(gid)
            prompt = (
                "Independently inspect the attached astronomical exposures in order. "
                "Use only the pixels; no tools, files or catalogs. Report point sources moving relative to "
                "fixed stars on at least three independent exposures, using the actual time intervals. "
                "Reject noise, fixed stars and artifacts. Return original zero-based pixel centers with "
                "frame IDs; give note and evidence in Chinese. An empty candidates array is valid. "
                + json.dumps([{k: v for k, v in f.items() if k != "image"} for f in frames])
            )
            answer = review.invoke_images(
                [f["image"] for f in frames], prompt, store.ROOT / "review-schema.json"
            )
            return len(answer["candidates"])

        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            old_counts = list(pool.map(legacy, ids))
        old_seconds = time.perf_counter() - start
        start = time.perf_counter()
        with ThreadPoolExecutor(max_workers=workers) as pool:
            list(pool.map(motion.prepare, ids))
        matrix_review.review_groups(ids, concurrency=workers)
        fast_seconds = time.perf_counter() - start
        with closing(matrix_review.database()) as db:
            calls = db.execute("SELECT count(DISTINCT call_id) FROM matrix_votes").fetchone()[0]
        result = {
            "groups": ids,
            "model": review.MODEL,
            "max_concurrent_calls": workers,
            "legacy_seconds": old_seconds,
            "legacy_calls": len(ids),
            "matrix_path_seconds": fast_seconds,
            "matrix_calls": calls,
            "legacy_candidates": sum(old_counts),
            "matrix_candidates": sum(len(store.group(i)["candidates"]) for i in ids),
            "scope": "same cached crops through decision, excluding archive download and ephemeris queries",
        }
        store.atomic_json(out / "paired-timing.json", result)
        print(json.dumps({k: v for k, v in result.items() if k != "groups"}))
    store.DATA = source


def publish_findings(out):
    """Preserve newly found candidate evidence before applying retention to historical files."""
    report = store.read_json(out / "validation.json")
    screens = store.read_json(out / "screening.json")["results"]
    by_group = {}
    for item in report["findings"]:
        by_group.setdefault(item["gid"], []).append(item)
    for old in report["prior_known"]:
        old["same_known_identity"] = (
            any(
                c["object"] == old["object"] and c["status"] == "known_match"
                for c in by_group.get(old["gid"], [])
            )
            and old["matrix"]
        )
    supplemental = []
    records = []
    for gid, s in screens.items():
        original = store.group(gid)
        found = by_group.get(gid, [])
        if s["tracks"]:
            ref_group = store.read_json(out / "work" / "groups" / gid / "group.json")
            with store.lock():
                group = store.group(gid)
                links = group.setdefault("matrix_replays", {})
                calls = ref_group["review"]["matrix_calls"]
                if links.get(out.name) != calls:
                    links[out.name] = calls
                    store.save_group(group)
        for item in found:
            if any(
                compare(item["observations"], c["observations"])
                and (c.get("follow_up") or {}).get("status") != "rejected_artifact"
                for c in original["candidates"]
            ):
                continue
            ref_group = store.read_json(out / "work" / "groups" / gid / "group.json")
            proposed = next(c for c in ref_group["candidates"] if c["id"] == item["candidate"])
            check = store.read_json(out / "checks" / (gid + "-" + item["candidate"] + ".json"))
            key = (out.name, item["candidate"])
            with store.lock():
                group = store.group(gid)
                saved = group.setdefault("supplemental_candidates", [])
                if not any((c["validation_run"], c["validation_candidate"]) == key for c in saved):
                    saved.append(
                        {
                            **proposed,
                            "id": f"R{len(saved) + 1:02d}",
                            "label": f"回放候选 {len(saved) + 1:02d}",
                            "validation_run": out.name,
                            "validation_candidate": item["candidate"],
                            "review": ref_group["review"],
                            "status": check["status"],
                            "verification": check,
                        }
                    )
                    store.save_group(group)
            supplemental.append(gid)
        records.append(
            [
                gid,
                original["night"],
                len(original["frames"]),
                len(s["tracks"]),
                len(original["candidates"]),
                len(found),
                "|".join(c["object"] or c["status"] for c in found),
            ]
        )
    report["additional_groups"] = supplemental
    report["catalog_confirmed"] = sum(c["status"] == "known_match" for c in report["findings"])
    report["processing_seconds_cached"] = sum(report[k] for k in (
        "screen_seconds", "visual_seconds_this_invocation", "checks_and_comparison_seconds"))
    for filename,key in (("paired-timing.json","paired_benchmark"),("download-timing.json","archive_benchmark")):
        if (out/filename).is_file():
            report[key] = store.read_json(out/filename)
    store.atomic_json(out / "validation.json", report)
    with (out / "comparison.csv").open("w", encoding="utf-8-sig", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(
            [
                "group",
                "night",
                "exposures",
                "program_proposals",
                "old_candidates",
                "new_candidates",
                "catalog_results",
            ]
        )
        writer.writerows(records)
    print(
        json.dumps(
            {
                "groups": len(records),
                "additional_groups": supplemental,
                "matches": report["catalog_confirmed"],
            }
        )
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("phase", choices=("screen", "review", "paired", "publish"))
    parser.add_argument("campaign")
    parser.add_argument("--workers", type=int, default=4)
    a = parser.parse_args()
    root = store.DATA
    output = root / "validation" / (store.identifier(a.campaign) + "-" + motion.VERSION)
    if a.phase == "screen":
        if (output / "work").exists():
            raise SystemExit(
                "Existing matrix decisions: choose a new detector version to repeat screening."
            )
        screen(a.campaign, output, a.workers)
    elif a.phase == "review":
        run_review(root, output)
    elif a.phase == "paired":
        paired(root, output, a.campaign, a.workers)
    else:
        publish_findings(output)
