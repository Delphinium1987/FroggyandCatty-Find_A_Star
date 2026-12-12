"""Image-only visual review followed by independently measured sky coordinates."""

import json
import math
import shutil
import subprocess
import tomllib
import uuid
import os
import re
from functools import lru_cache
from pathlib import Path

import store
import sol_traffic
import screening


MODEL = "gpt-6.2-sol"
REASONING_EFFORT = "max"
ALLOWED_MODELS = ("gpt-6.2-sol", "gpt-6.2-astra")


def active_model():
    return MODEL


def set_model(model):
    if model != MODEL:
        raise ValueError("Automatic matrix review requires gpt-6.2-sol")
    setting = {"model": model, "changed_at": store.now()}
    store.atomic_json(store.DATA / "visual-model.json", setting)
    return setting


def packet(gid):
    g = store.group(gid)
    if g["released"]:
        raise ValueError("Reacquire this sequence before visual review")
    return [{"frame_id": f["id"], "utc": f["utc"], "width": f["width"], "height": f["height"],
             "image": str(store.directory(gid) / (f["id"] + ".png"))} for f in g["frames"]
            if f.get("image_retained", True)]


def record(gid, report, model, method, baseline=None, *, stage=None, screen_id=None, calls=()):
    from archive import pixel_to_sky

    local_only = stage == "program_only" and model is None and report.get("candidates") == []
    if not local_only and model not in ALLOWED_MODELS:
        raise ValueError("Select a Codex GPT-6.2 image-capable model")
    note = report.get("note")
    tracks = report.get("candidates")
    if not isinstance(note, str) or not note.strip() or not isinstance(tracks, list):
        raise ValueError("Report requires a nonempty note and candidates array")
    with store.lock():
        g = store.group(gid)
        if screen_id and g.get("screening", {}).get("id") != screen_id:
            raise ValueError("Screening changed during review")
        if screen_id and g["reviewed"]:
            return {"group":gid, "reused":True, "review":g["review"], "note":g["note"], "candidates":g["candidates"]}
        if g["released"] or (baseline is not None and baseline != g.get("review", {})):
            raise ValueError("Group was released or reviewed while this review ran. Retry.")
        frames = {f["id"]: f for f in g["frames"]}
        candidates = []
        for i, track in enumerate(tracks, 1):
            seen = set()
            positions = []
            evidence = track.get("evidence")
            if not isinstance(evidence, str) or not evidence.strip():
                raise ValueError("Every candidate needs visual evidence")
            for point in track["observations"]:
                fid = point["frame_id"]
                if fid not in frames or fid in seen:
                    raise ValueError("Invalid or duplicate frame in candidate")
                seen.add(fid)
                f = frames[fid]
                x, y = point["x"], point["y"]
                if (any(type(v) not in (float, int) or not math.isfinite(v) for v in (x, y))
                        or not (0 <= x < f["width"] and 0 <= y < f["height"])):
                    raise ValueError("Candidate pixel is outside the image")
                ra, dec = pixel_to_sky(f, x, y)
                positions.append({"frame_id": fid, "x": x, "y": y, "ra": float(ra), "dec": float(dec),
                                  "jd_utc": f["jd_utc"], "utc": f["utc"]})
            if len({p["jd_utc"] for p in positions}) < 3:
                raise ValueError("A track requires detections on at least 3 different exposures")
            candidate = {"id": f"C{i:02d}", "label": f"候选 {i:02d}", "evidence": evidence,
                         "observations": sorted(positions, key=lambda p: p["jd_utc"]),
                         "status": "pending", "verification": None}
            if stage == "matrix":
                candidate.update(proposal=track["proposal"], verdict=track["verdict"],
                                 supported_frames=track["supported_frames"])
            candidates.append(candidate)
        if g["reviewed"]:
            g.setdefault("history", []).append({k: g[k] for k in ("review", "note", "candidates")})
        g.update(reviewed=True, candidates=candidates, note=note,
                 review={"model": model, "method": method, "at": store.now(), "id": uuid.uuid4().hex})
        if stage:
            g["review"].update(stage=stage, screening_id=screen_id, matrix_calls=list(calls))
        store.save_group(g)
        return {"group": gid, "review": g["review"], "note": note, "candidates": candidates}


def run(gid, model=None, *, sol_concurrency=sol_traffic.DEFAULT_CONCURRENCY,
        screen_workers=screening.DEFAULT_WORKERS):
    from matrix_review import review_groups
    sol_traffic.concurrency(sol_concurrency)
    screening.worker_count(screen_workers)
    g = store.group(gid)
    if g["reviewed"]:
        return {"group":gid, "reused":True, "note":g["note"], "review":g["review"], "candidates":g["candidates"]}
    if model not in (None, MODEL):
        raise ValueError("Automatic matrix review requires gpt-6.2-sol")
    review_groups([gid], concurrency=sol_concurrency, screen_workers=screen_workers)
    g = store.group(gid)
    return {"group":gid, "note":g["note"], "review":g["review"], "candidates":g["candidates"]}


@lru_cache(maxsize=1)
def _image_only_overrides():
    # A matrix needs no external tools. Avoid starting a copy of each local stdio MCP
    # helper for each concurrent CLI. Scope the overrides to this subprocess only.
    home = Path(os.environ.get("CODEX_HOME") or Path.home() / ".codex")
    names = set()
    for path in (home / "config.toml", store.ROOT / ".codex" / "config.toml"):
        if path.is_file():
            try:
                config = tomllib.loads(path.read_text(encoding="utf-8-sig"))
            except (OSError, UnicodeError, tomllib.TOMLDecodeError):
                continue  # CLI owns configuration validation and provider routing.
            names.update(
                name
                for name, spec in config.get("mcp_servers", {}).items()
                if isinstance(spec, dict)
                and spec.get("command")
                and re.fullmatch(r"[a-zA-Z0-9_-]+", name)
            )
    return [arg for name in sorted(names) for arg in ("-c", f"mcp_servers.{name}.enabled=false")]


def invoke_images(image_paths, prompt, schema, model=MODEL, *, telemetry=None):
    exe = shutil.which("codex.exe") or shutil.which("codex")
    if not exe:
        raise ValueError("Codex CLI missing from PATH. Use packet and record from a Codex chat.")
    args = [
        exe,
        "exec",
        "--ephemeral",
        "--skip-git-repo-check",
        "-s",
        "read-only",
        "-m",
        model,
        "-c",
        f'model_reasoning_effort="{REASONING_EFFORT}"',
        "--output-schema",
        str(schema),
        "--json",
    ]
    args.extend(_image_only_overrides())
    for path in image_paths:
        args.extend(["-i", str(path)])
    args.append("-")
    try:
        result = subprocess.run(
            args,
            input=prompt,
            capture_output=True,
            encoding="utf-8",
            errors="replace",
            timeout=600,
            cwd=store.ROOT,
        )
    except subprocess.TimeoutExpired as error:
        raise RuntimeError(
            "Codex review timed out after 10 minutes. The previous review is intact."
        ) from error
    messages = []
    errors = []
    limits = []
    terminal = None
    failed = False
    for line in result.stdout.splitlines():
        try:
            event = json.loads(line)
        except ValueError:
            continue
        if not isinstance(event, dict):
            continue
        item = event.get("item") or {}
        if not isinstance(item, dict):
            item = {}
        if telemetry is not None and event.get("type") == "turn.completed":
            telemetry["usage"] = {
                k: v
                for k, v in (event.get("usage") or {}).items()
                if "token" in k and type(v) is int
            }
        if item.get("type") in {
            "command_execution",
            "mcp_tool_call",
            "web_search",
            "collab_tool_call",
        }:
            raise RuntimeError(
                "Visual review used an external tool; retry independent image review."
            )
        if event.get("type") == "item.completed" and item.get("type") == "agent_message":
            messages.append(item.get("text", ""))
        if event.get("type") in ("error", "turn.failed"):
            failed |= event["type"] == "turn.failed"
            detail = event.get("error") or {}
            detail = detail if isinstance(detail, dict) else {"message": str(detail)}
            err = event.get("message") or detail.get("message")
            code = detail.get("code") or event.get("code") or ""
            description = f"{code} {err or ''}".strip()
            if description:
                errors.append(description)
            if sol_traffic.hard_limit(description):
                terminal = description
            if sol_traffic.rate_limited(description):
                hint = sol_traffic.retry_after(description, detail)
                if hint is None and isinstance(detail.get("metadata"), dict):
                    hint = sol_traffic.retry_after(description, detail["metadata"])
                limits.append(
                    hint if hint is not None else sol_traffic.retry_after(description, event)
                )
    if telemetry is not None:
        telemetry["rate_limit_signals"] = len(limits)
    if result.returncode or failed or not messages:
        details = terminal or (errors[-1] if errors else result.stderr.strip()[-900:])
        if not sol_traffic.hard_limit(details) and (limits or sol_traffic.rate_limited(details)):
            hints = [n for n in limits if n is not None]
            raise sol_traffic.RateLimited(
                details, delay=max(hints, default=sol_traffic.retry_after(details))
            )
        raise RuntimeError(f"Codex visual review failed (exit {result.returncode}): {details}")
    return json.loads(messages[-1])


def _select_candidates(group_data, cid=None):
    pool = list(group_data.get("candidates") or [])
    if cid is not None:
        pool.extend(group_data.get("supplemental_candidates") or [])
    targets = [c for c in pool if cid is None or c["id"] == cid]
    if not targets:
        raise ValueError("No candidate selected")
    return targets


def _find_candidate(group_data, cid):
    for bucket in ("candidates", "supplemental_candidates"):
        for item in group_data.get(bucket) or []:
            if item["id"] == cid:
                return item
    raise ValueError("Candidate list was visually re-reviewed. Retry verification.")


def _invalidate_view_cache(*, images=False):
    try:
        import catalog_view
        catalog_view.invalidate(images=images)
    except Exception:
        pass


BUILTIN_COLLECTIONS = {"unfiled": "未分组", "focus": "重点关注", "none": "无候选"}


def collections():
    try:
        custom = store.read_json(store.DATA / "candidate-collections.json")
    except FileNotFoundError:
        custom = {}
    return {**BUILTIN_COLLECTIONS, **custom}


def create_collection(name):
    if not isinstance(name, str) or not 1 <= len(name.strip()) <= 48 or not name.strip().isprintable():
        raise ValueError("分组名称须为 1–48 个可显示字符。")
    name = name.strip()
    with store.lock("candidate-collections"):
        names = collections()
        if name in {*BUILTIN_COLLECTIONS.values(), "全部分组"}:
            raise ValueError("该名称已用于内置分组。")
        for key, label in names.items():
            if label.casefold() == name.casefold():
                return {"id": key, "collections": names}
        key = "custom-" + uuid.uuid4().hex
        names[key] = name
        store.atomic_json(store.DATA / "candidate-collections.json",
                          {k: v for k, v in names.items() if k not in BUILTIN_COLLECTIONS})
    return {"id": key, "collections": names}


class CandidateChanged(ValueError):
    pass


def move_candidate(group, candidate, collection, expected, review_id):
    gid, cid = store.identifier(group), store.identifier(candidate)
    if store.identifier(collection) not in collections():
        raise ValueError("找不到目标分组。")
    with store.hold_images(gid), store.lock():
        g = store.group(gid)
        if not g.get("reviewed") or not g.get("review") or g["review"].get("id") != review_id:
            raise CandidateChanged("图组判读已变化，请刷新后选择候选。")
        item = _find_candidate(g, cid)
        current = item.get("collection", "unfiled")
        if current != collection and expected != item.get("collection_revision", current):
            raise CandidateChanged("该候选已移至其他分组，请刷新后重试。")
        changed = current != collection
        if changed:
            item.update(collection=collection, collection_updated=store.now(), collection_revision=uuid.uuid4().hex)
        removed = {"files": 0, "bytes": 0}
        if collection == "none":
            removed = store.retain_locked(gid, g, changed=changed, dismissed=item)
        elif changed:
            store.save_group(g)
    _invalidate_view_cache(images=collection == "none")
    return {"group": gid, "candidate": cid, "collection": collection, **removed}


def verify(gid, cid=None, *, radius_arcsec=None, tolerance_arcsec=None):
    from verification import DEFAULT_RADIUS_ARCSEC, DEFAULT_TOLERANCE_ARCSEC, verify_track

    g = store.group(gid)
    targets = _select_candidates(g, cid)
    radius = DEFAULT_RADIUS_ARCSEC if radius_arcsec is None else radius_arcsec
    tolerance = DEFAULT_TOLERANCE_ARCSEC if tolerance_arcsec is None else tolerance_arcsec
    results = []
    for c in targets:
        check = verify_track(c["observations"], radius_arcsec=radius, tolerance_arcsec=tolerance)
        with store.lock():
            current = store.group(gid)
            if current.get("review") != g.get("review"):
                raise ValueError("Candidate list was visually re-reviewed. Retry verification.")
            target = _find_candidate(current, c["id"])
            if target.get("verification"):
                target.setdefault("previous_checks", []).append(target["verification"])
            target.update(status=check["status"], verification=check)
            store.save_group(current)
        _invalidate_view_cache()
        results.append({"candidate": c["id"], **check})
    if any(row["status"] == "known_match" for row in results):
        store.retain_candidates(gid)
    return results


def deep_verify(gid, cid=None, *, tolerance_arcsec=None):
    from verification import DEFAULT_TOLERANCE_ARCSEC, deep_verify_track

    g = store.group(gid)
    targets = _select_candidates(g, cid)
    tolerance = DEFAULT_TOLERANCE_ARCSEC if tolerance_arcsec is None else tolerance_arcsec
    results = []
    for c in targets:
        deep = deep_verify_track(c["observations"], tolerance_arcsec=tolerance)
        with store.lock():
            current = store.group(gid)
            if current.get("review") != g.get("review"):
                raise ValueError("Candidate list was visually re-reviewed. Retry verification.")
            target = _find_candidate(current, c["id"])
            if target.get("deep_verification"):
                target.setdefault("previous_deep_checks", []).append(target["deep_verification"])
            target["deep_verification"] = deep

            skybot = dict(deep.get("skybot") or {})
            if deep["status"] != "query_error":
                if target.get("verification"):
                    target.setdefault("previous_checks", []).append(target["verification"])
                if deep["status"] == "known_match" and deep.get("matched_object"):
                    if skybot.get("status") != "known_match" or skybot.get("matched_object") != deep["matched_object"]:
                        skybot.update(
                            status="known_match",
                            matched_object=deep["matched_object"],
                            label=deep["label"],
                            summary=deep["summary"],
                        )
                        if deep.get("max_residual_arcsec") is not None:
                            skybot["max_residual_arcsec"] = deep["max_residual_arcsec"]
                target.update(status=deep["status"], verification=skybot)
            elif target.get("status") in (None, "pending", "query_error"):
                target["status"] = "query_error"
            store.save_group(current)
        _invalidate_view_cache()
        results.append({"candidate": c["id"], "status": target["status"],
                        "verification": target.get("verification"), "deep_verification": deep})
    if any(row["status"] == "known_match" for row in results):
        store.retain_candidates(gid)
    return results
