"""Paginated read-only views over the persistent search ledger."""

import json
import os
import sqlite3
import time
from contextlib import closing
from threading import Lock, Thread

import campaign
import candidate_credit
import credit
import review
import store


_usage_lock = Lock()
_usage_background = Lock()
_usage = (None, 0.0, (0, 0))
_index_lock = Lock()
_indexes = {}

KINDS = {"all", "active", "candidate", "known", "empty", "rejected", "proposed"}
STORAGE = {"all", "retained", "released"}


def usage(*, background=False):
    global _usage
    # A large legacy image tree can take seconds to enumerate. Live job polls reuse
    # the last real inventory while one reader refreshes it away from the HTTP path.
    previous = _usage
    if background and previous[0] == store.DATA:
        if time.monotonic() >= previous[1] and _usage_background.acquire(blocking=False):
            def update():
                try:
                    usage()
                finally:
                    _usage_background.release()
            Thread(target=update, daemon=True).start()
        return previous[2]
    with _usage_lock:
        if _usage[0] != store.DATA or time.monotonic() >= _usage[1]:
            _usage = (store.DATA, time.monotonic() + 5, store.inventory())
        return _usage[2]


def dbpath():
    return store.DATA / "search-ledger.sqlite3"


def open_db():
    return sqlite3.connect(dbpath().as_uri() + "?mode=ro", uri=True, timeout=5)


def from_record(row):
    return {"id": row["gid"], "ra": row["ra"], "dec": row["dec"], "night": row["night"],
            "size": row["size"], "skycell": row["skycell"], "field_role": row["role"],
            "reviewed": row["status"] == "reviewed", "status": row["status"],
            "label": f'{row["night"]} · {row["skycell"]}',
            "exposures": len(json.loads(row["actual_frames"])),
            "candidates": row["candidate_count"] or 0}


def invalidate(*, images=False):
    global _usage
    with _index_lock:
        _indexes.clear()
    if images:
        with _usage_lock:
            _usage = (None, 0.0, (0, 0))


def _summarize(g):
    folder = store.directory(g["id"])
    available = {f["id"] for f in g["frames"] if not g.get("released")
                 and f.get("image_retained", True) and (folder / (f["id"] + ".png")).is_file()}
    targets = []
    for c in [*g.get("candidates", []), *g.get("supplemental_candidates", [])]:
        check = c.get("verification") or {}
        deep = c.get("deep_verification") or {}
        if (c.get("follow_up") or {}).get("status") == "rejected_artifact":
            kind = "rejected"
        elif c.get("status") == "known_match" or check.get("status") == "known_match":
            kind = "known"
        else:
            kind = "candidate"
        measured = {p["frame_id"] for p in c.get("observations", [])}
        visible = available & measured
        preferred = visible.intersection(c.get("supported_frames") or []) or visible
        first = next((f["id"] for f in g["frames"] if f["id"] in preferred), None)
        name = check.get("matched_object") or deep.get("matched_object") or c.get("label") or c["id"]
        target = {"id": c["id"], "kind": kind, "name": name, "frame": first}
        assessment = candidate_credit.legacy(g,c)
        target["credit"] = {"roles": {k: {"status": v["status"],"attribution":v["attribution"]}
                                     for k,v in assessment["roles"].items()},
                            "submitter": {"status":assessment["submitter"]["status"],
                                          "attribution":assessment["submitter"]["attribution"]}}
        if "collection" in c:
            target["collection"] = c["collection"]
        targets.append(target)
    proposals = [] if g.get("reviewed") else (g.get("screening") or {}).get("tracks", [])
    return {k:g.get(k) for k in ("id","label","night","ra","dec","size","skycell","field_role","reviewed")} | {
        "status":"reviewed" if g.get("reviewed") else "ready",
        "stage":"awaiting_sol" if proposals else (g.get("review") or {}).get("stage"), "proposals":len(proposals),
        "exposures":len(g["frames"]), "released":bool(g.get("released")), "has_images":bool(available),
        "candidates":sum(t.get("collection") != "none" for t in targets), "targets":targets}


def _index(observations_only=False, include_dismissed=False):
    """Keep only display summaries in memory. A manifest change or image unlink invalidates its row."""
    with _index_lock:
        key = (observations_only, include_dismissed)
        try:
            credit_revision = (store.DATA/"credit-sources"/".revision").stat().st_mtime_ns
        except FileNotFoundError:
            credit_revision = 0
        root, revision, until, previous, cached = _indexes.get(key, (None, 0, 0, {}, []))
        if root == store.DATA and revision == credit_revision and time.monotonic() < until:
            return cached
        if root != store.DATA:
            previous = {}
        records, ordered = {}, []
        ids = store.observation_ids() if observations_only else []
        dismissed = set()
        if observations_only:
            dismissed = {p.name for p in (store.DATA / "observation-index" / "dismissed").glob("ps1-*")}
            if include_dismissed:
                ids = sorted(set(ids) | dismissed)
        if not dbpath().is_file():
            if observations_only:
                groups = []
                for gid in ids:
                    try:
                        group = store.group(gid)
                    except FileNotFoundError:
                        continue
                    if store.has_observations(group) or include_dismissed and (group.get("candidates") or group.get("supplemental_candidates")):
                        groups.append(group)
                groups.sort(key=lambda g: (g["created"], g["id"]), reverse=True)
            else:
                groups = store.groups(True)
            ordered = [_summarize(g) for g in groups]
        else:
            with closing(open_db()) as con:
                con.row_factory = sqlite3.Row
                source = "searches WHERE status IN ('ready','reviewed')"
                args = ()
                if observations_only:
                    # Ledger positives also cover missing manifests and workers started before the display index.
                    wanted = """SELECT value AS gid FROM json_each(?)
                        UNION SELECT gid FROM searches WHERE status='reviewed' AND candidate_count>0"""
                    if con.execute("SELECT 1 FROM sqlite_master WHERE name='review_queue'").fetchone():
                        wanted += " UNION SELECT gid FROM review_queue WHERE finished_at IS NULL"
                    source = f"({wanted}) LEFT JOIN searches USING(gid) WHERE status IN ('ready','reviewed') OR status IS NULL"
                    args = (json.dumps(ids),)
                rows = list(con.execute(f"""SELECT gid,ra,dec,size,night,skycell,role,status,updated,candidate_count,
                    json_array_length(actual_frames) AS exposures FROM {source} ORDER BY updated DESC,gid""", args))
            dirs = {}
            group_root = store.DATA/"groups"
            if not observations_only and group_root.is_dir():
                with os.scandir(group_root) as entries:
                    for entry in entries:
                        if entry.name.startswith("ps1-") and entry.is_dir(follow_symlinks=False):
                            try:
                                dirs[entry.name] = entry.stat(follow_symlinks=False).st_mtime_ns
                            except FileNotFoundError:
                                continue
            for row in rows:
                gid = row["gid"]
                if gid in dismissed and not include_dismissed:
                    continue
                try:
                    folder = store.directory(gid)
                    stat = (folder/"group.json").stat()
                    folder_time = folder.stat().st_mtime_ns if observations_only else dirs.get(gid)
                    stamp = (folder_time,stat.st_mtime_ns,stat.st_size,row["updated"],row["status"],row["candidate_count"])
                except FileNotFoundError:
                    stamp = (None,row["updated"],row["status"])
                if (gid in previous and previous[gid][0] == stamp
                        and (revision == credit_revision or not previous[gid][1]["targets"])):
                    brief = previous[gid][1]
                else:
                    try:
                        brief = _summarize(store.group(gid))
                    except FileNotFoundError:
                        if row["status"] is None:
                            continue
                        brief = {"id":gid,"label":f'{row["night"]} · {row["skycell"]}',
                                 **{k:row[k] for k in ("night","skycell","ra","dec","size","exposures","status")},
                                 "field_role":row["role"],"reviewed":row["status"]=="reviewed","metadata_only":True,
                                 "released":False,"has_images":False,"targets":[],"candidates":row["candidate_count"] or 0}
                records[gid] = (stamp,brief)
                if not observations_only or brief["candidates"] or brief.get("proposals") or (include_dismissed and brief["targets"]):
                    ordered.append(brief)
        _indexes[key] = (store.DATA, credit_revision, time.monotonic()+4, records, ordered)
        return ordered


def filtered(recent, kind, images, collection="all", role="all", credit_status="all"):
    if kind not in KINDS or images not in STORAGE:
        raise ValueError("Unknown observation filter")
    if collection != "all" and collection not in review.collections():
        raise ValueError("找不到候选分组。")
    if role not in ("all", *credit.ROLES) or credit_status not in ("all", *credit.STATUSES):
        raise ValueError("无效的署名角色或状态")
    by_credit = credit_status != "all"
    base = [r for r in _index(recent, recent and collection == "none") if recent or r["reviewed"] or r.get("stage") == "awaiting_sol"]
    result = []
    for r in base:
        if images != "all" and r["has_images"] != (images == "retained"):
            continue
        if collection == "all":
            targets = [t for t in r["targets"] if t.get("collection") != "none"]
        else:
            targets = [t for t in r["targets"] if t.get("collection", "unfiled") == collection]
            if not targets:
                continue
        if kind == "proposed" and r.get("stage") != "awaiting_sol":
            continue
        if kind == "empty" and (not r["reviewed"] or r["candidates"]):
            continue
        if kind in {"active","candidate","known","rejected"}:
            types = {"candidate","known"} if kind == "active" else {kind}
            targets = [t for t in targets if t["kind"] in types]
            if not targets:
                continue
        if by_credit:
            targets = [t for t in targets if credit.filter_match(t["credit"],role,credit_status)]
            if not targets:
                continue
            # Only expose the candidates which individually satisfy all active constraints.
            r = {**r,"targets":targets}
        result.append(r)
    return len(base), result


def page(offset, limit, recent=False, *, kind="all", images="all", collection="all", role="all", credit_status="all"):
    overall, rows = filtered(recent,kind,images,collection,role,credit_status)
    offset = min(offset, max(0,(len(rows)-1)//limit*limit))
    return {"total":len(rows),"overall":overall,"offset":offset,"limit":limit,"items":rows[offset:offset+limit]}


def detail(gid):
    try:
        g = store.group(gid)
    except FileNotFoundError:
        if not dbpath().exists():
            return None
        with closing(open_db()) as con:
            con.row_factory = sqlite3.Row
            row = con.execute("SELECT * FROM searches WHERE gid=? AND status='reviewed'", (gid,)).fetchone()
            if not row:
                return None
            g = {**from_record(row), "frames": json.loads(row["actual_frames"]), "released": True,
                 "review": json.loads(row["review"]), "candidates": [],
                 "note": "本地图组清单已移除。此处显示永久台账保存的搜索位置和曝光。"}
    if not g["released"]:
        for f in g["frames"]:
            f["image_retained"] = (f.get("image_retained",True) and
                                   (store.directory(gid)/(f["id"] + ".png")).is_file())
        g["released"] = not any(f["image_retained"] for f in g["frames"])
    for candidate in [*g.get("candidates", []), *g.get("supplemental_candidates", [])]:
        candidate["credit"] = candidate_credit.legacy(g,candidate)
    if g.get("supplemental_candidates"):
        g["candidates"] = [*g["candidates"],*g.pop("supplemental_candidates")]
    g.pop("history", None)
    proof = g.get("review") or {}
    if proof.get("matrix_calls") and dbpath().is_file():
        with closing(open_db()) as db:
            if db.execute("SELECT 1 FROM sqlite_master WHERE name='matrix_votes'").fetchone():
                g["matrix_seconds"] = dict(db.execute("""SELECT call_id,max(seconds) FROM matrix_votes
                    WHERE gid=? AND screen_id=? GROUP BY call_id""", (gid, proof.get("screening_id"))))
    if g.get("screening"):
        g["screening_summary"] = {"proposals":len(g["screening"]["tracks"]),"version":g["screening"]["version"],
                                  "elapsed_seconds":g["screening"].get("elapsed_seconds")}
        if not g["reviewed"]:
            g["proposals"] = [{"id": t["id"], "label": "FITS 轨迹 " + t["id"], "status": "awaiting_sol",
                               "observations": t["observations"]} for t in g["screening"]["tracks"]]
        g.pop("screening")
    for c in g["candidates"]:
        c.pop("previous_checks", None)
        c.pop("previous_deep_checks", None)
        c.pop("credit_history", None)
    for f in g["frames"]:
        f.pop("wcs", None)
    return g


def state(gid=None, *, kind="all", images="all", collection="all", role="all", credit_status="all",
          offset=None, include_usage=True, prefer=None):
    overall, rows = filtered(True,kind,images,collection,role,credit_status)
    by_credit = credit_status != "all"
    if gid and by_credit and not any(r["id"] == gid for r in rows):
        gid = None
    size = 16
    if gid is None and prefer and any(r["id"] == prefer for r in rows):
        gid = prefer
    if offset is None:
        preferred = next((i for i,r in enumerate(rows) if r["id"]==gid),None) if gid else None
        if preferred is None:
            preferred = next((i for i,r in enumerate(rows) if r["has_images"] and
                              any(t["kind"]!="rejected" for t in r["targets"])),0)
        offset = preferred//size*size
        selected = gid or (rows[preferred]["id"] if rows else None)
    else:
        offset = min(offset//size*size,max(0,(len(rows)-1)//size*size))
        selected = gid or (rows[offset]["id"] if rows else None)
    group = detail(selected) if selected else None
    if group and by_credit:
        brief = next(r for r in rows if r["id"] == selected)
        eligible_ids = {t["id"] for t in brief["targets"]}
        group["candidates"] = [c for c in group["candidates"] if c["id"] in eligible_ids]
    batch = campaign.progress()
    if batch is not None:
        batch["concurrency_requested"] = campaign.live_concurrency(batch)
    review_job = campaign.progress(task="review")
    if review_job:
        review_job["concurrency_requested"] = campaign.live_concurrency(review_job, "review")
    state = {"app": "panstarrs-workbench", "limit_bytes": store.LIMIT_BYTES, "collections": review.collections(),
            "groups":[group] if group else [], "recent":rows[offset:offset+size], "total_groups":len(rows),
            "overall_groups":overall, "nav_offset":offset, "nav_limit":size,
            "batch": batch, "review_task": review_job, "review_queue": campaign.queue_summary()}
    if include_usage:
        state["used"], state["bytes"] = usage()
    return state


def matrix(call_id, validation=None):
    """Reconstruct persisted cell assignments. Released pixels stay released."""
    import matrix_review
    base = store.DATA / "validation" / store.identifier(validation) / "work" if validation else store.DATA
    path = base / "search-ledger.sqlite3"
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = list(db.execute("SELECT * FROM matrix_votes WHERE call_id=? ORDER BY cell",(call_id,)))
    if not rows:
        raise FileNotFoundError(call_id)
    cells = []
    for r in rows:
        gid = store.identifier(r["gid"])
        g = store.read_json(base/"groups"/gid/"group.json")
        tr = next(t for t in g["screening"]["tracks"] if t["id"]==r["track_id"])
        points = {p["frame_id"]:p for p in tr["observations"]}
        frames = [{"id":f["id"],"utc":f["utc"],"point":points.get(f["id"]),
                   "image":f["image_url"] if (store.directory(gid)/(f["id"]+".png")).is_file() else None}
                  for f in g["frames"]]
        cells.append({"cell":r["cell"],"group":gid,"crop":matrix_review.bounds(g,tr),
                      "frames":frames,**json.loads(r["result"])})
    return {"call_id":call_id,"model":rows[0]["model"],"at":rows[0]["at"],"cells":cells}
