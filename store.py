"""Bounded, local storage for original Pan-STARRS cutouts and their model inputs."""

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import time
import uuid
import transfers
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data"
LIMIT_BYTES = 50_000_000_000
SAFE_ID = re.compile(r"[a-zA-Z0-9_-]{1,96}")


class StorageLimitError(ValueError):
    """The fetched images could not be committed within the storage budget."""


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def identifier(value):
    if not isinstance(value, str) or not SAFE_ID.fullmatch(value):
        raise ValueError("Invalid local identifier")
    return value


def _replace(source, destination):
    # Windows readers (including antivirus) can briefly deny rename sharing on files or directories.
    for attempt in range(24):
        try:
            os.replace(source, destination)
            return
        except PermissionError as exc:
            if os.name != "nt" or getattr(exc, "winerror", None) not in (5, 32, 33) or attempt == 23:
                raise
            time.sleep(min(0.025 * (attempt + 1), 0.25))


def atomic_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    scratch = path.with_name("." + path.name + "." + uuid.uuid4().hex + ".tmp")
    try:
        with scratch.open("w", encoding="utf-8") as file:
            json.dump(data, file, ensure_ascii=False, allow_nan=False, indent=2)
            file.flush()
            os.fsync(file.fileno())
        _replace(scratch, path)
    finally:
        scratch.unlink(missing_ok=True)


def read_json(path):
    for attempt in range(8):
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except PermissionError:
            # Windows can briefly deny opening a file as an atomic publisher replaces it.
            if os.name!="nt" or attempt==7:
                raise
            time.sleep(.01*(attempt+1))


def read_cached_json(path, *, max_age=None):
    """A service response can be fetched again when its local cache is unavailable."""
    try:
        if max_age is not None and time.time() - path.stat().st_mtime >= max_age:
            return None
        return read_json(path)
    except (FileNotFoundError, PermissionError, json.JSONDecodeError):
        return None


def write_cached_json(path, data):
    try:
        atomic_json(path, data)
    except PermissionError as exc:
        return str(exc)
    return None


@contextmanager
def lock(name="images", timeout=180):
    DATA.mkdir(exist_ok=True)
    with (DATA / (identifier(name) + ".lock")).open("a+b") as handle:
        if os.name == "nt":
            import msvcrt
            # Windows permits locking beyond EOF. Writing an initial byte here can race
            # a concurrent opener that has already locked the same range.
        else:
            import fcntl
        deadline = time.monotonic() + timeout
        while True:
            try:
                handle.seek(0)
                if os.name == "nt":
                    msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
                else:
                    fcntl.flock(handle, fcntl.LOCK_EX | fcntl.LOCK_NB)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError(f"Writer is busy ({name}); retry later")
                time.sleep(0.15)
        try:
            yield
        finally:
            handle.seek(0)
            if os.name == "nt":
                msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                fcntl.flock(handle, fcntl.LOCK_UN)


def directory(group_id):
    return DATA / "groups" / identifier(group_id)


def group(group_id):
    return read_json(directory(group_id) / "group.json")


def has_observations(item):
    return any(c.get("collection") != "none" for bucket in ("candidates", "supplemental_candidates")
               for c in item.get(bucket, [])) or bool(not item.get("reviewed") and (item.get("screening") or {}).get("tracks"))


def _mark_observation(gid):
    marker = DATA / "observation-index" / identifier(gid)
    if not marker.exists():
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.touch(exist_ok=True)


def observation_ids():
    """Backfill older manifests once. Only group IDs are stored in this display index."""
    root = DATA / "observation-index"
    complete = root / ".complete-v1"
    if not complete.exists():
        with lock():
            if not complete.exists():
                for path in (DATA / "groups").glob("ps1-*/group.json"):
                    item = read_json(path)
                    if has_observations(item):
                        _mark_observation(path.parent.name)
                    elif item.get("candidates") or item.get("supplemental_candidates"):
                        (root / "dismissed").mkdir(parents=True, exist_ok=True)
                        (root / "dismissed" / path.parent.name).touch()
                root.mkdir(parents=True, exist_ok=True)
                complete.touch()
    return [path.name for path in root.glob("ps1-*")]


def save_group(item):
    gid = item["id"]
    visible = has_observations(item)
    archived = DATA / "observation-index" / "dismissed" / identifier(gid)
    # Publish a positive hint before the manifest. A crash can leave an extra
    # hint, which the viewer rechecks, but cannot hide a committed candidate.
    if visible:
        archived.unlink(missing_ok=True)
        _mark_observation(gid)
    atomic_json(directory(gid) / "group.json", item)
    if not visible:
        if item.get("candidates") or item.get("supplemental_candidates"):
            archived.parent.mkdir(parents=True, exist_ok=True)
            archived.touch()
        else:
            archived.unlink(missing_ok=True)
        (DATA / "observation-index" / gid).unlink(missing_ok=True)


def inventory():
    """Count actual on-disk FITS/PNG bytes, including a writer's staging directory."""
    count = size = 0
    for path in (DATA / "deliverables").glob("*/*.zip"):
        try:
            size += path.stat().st_size
            count += 1
        except FileNotFoundError:
            continue
    for folder, _, files in os.walk(DATA / "linkages"):
        for name in files:
            if name.lower().endswith((".fits", ".png")):
                try:
                    size += (Path(folder) / name).stat().st_size
                    count += 1
                except FileNotFoundError:
                    continue
    root = DATA / "groups"
    if not root.is_dir():
        return count, size
    # Windows supplies file sizes in directory enumeration; avoid one extra stat per image.
    with os.scandir(root) as folders:
        for folder in folders:
            if not folder.is_dir(follow_symlinks=False):
                continue
            try:
                with os.scandir(folder.path) as entries:
                    for entry in entries:
                        if entry.name.lower().endswith((".fits", ".png")) and entry.is_file(follow_symlinks=False):
                            try:
                                size += entry.stat(follow_symlinks=False).st_size
                                count += 1
                            except FileNotFoundError:
                                continue
            except FileNotFoundError:
                continue
    return count, size


def groups(include_released=False):
    items = []
    for file in (DATA / "groups").glob("ps1-*/group.json"):
        item = read_json(file)
        if include_released or not item.get("released"):
            items.append(item)
    return sorted(items, key=lambda g: (g["created"], g["id"]), reverse=True)


def group_id(sequence, size):
    key = [sequence["ra"], sequence["dec"], size, [e["filename"] for e in sequence["frames"]]]
    return "ps1-" + hashlib.sha256(json.dumps(key).encode()).hexdigest()[:16]


def image_lock_name(gid):
    gid = identifier(gid)
    if os.name == "nt":
        # Keep interoperability with running installations of the original Windows worker.
        return "hold-" + gid
    return "hold-bucket-%02d" % (hashlib.sha256(gid.encode()).digest()[0] % 64)


@contextmanager
def hold_images(gid, timeout=180):
    name = image_lock_name(gid)
    deadline = time.monotonic() + timeout
    try:
        with ExitStack() as lease:
            while True:
                try:
                    lease.enter_context(lock(name,timeout=max(0,deadline-time.monotonic())))
                    break
                except PermissionError:
                    # Another Windows opener can observe a brief delete-pending handle.
                    if os.name != "nt" or time.monotonic() >= deadline:
                        raise TimeoutError(f"Writer is busy ({name}); retry later")
                    time.sleep(.025)
            yield
    finally:
        if os.name == "nt":
            # Windows disallows unlink while any holder or waiter has this file open.
            try:
                (DATA / (name + ".lock")).unlink(missing_ok=True)
            except PermissionError:
                pass


def clean_hold_locks():
    """Remove stale empty legacy Windows lock files; an open handle protects a live lock."""
    if os.name != "nt":
        raise ValueError("Legacy lock cleanup requires Windows file-sharing semantics")
    removed = busy = 0
    for path in DATA.glob("hold-ps1-*.lock"):
        if not re.fullmatch(r"hold-ps1-[0-9a-f]{16}\.lock", path.name) or path.is_symlink():
            continue
        try:
            if path.is_file() and path.stat().st_size == 0:
                path.unlink()
                removed += 1
        except FileNotFoundError:
            continue
        except PermissionError:
            busy += 1
    return {"removed_empty_locks": removed, "in_use": busy}


def _image_paths(item):
    folder = directory(item['id'])
    paths = []
    for frame in item["frames"]:
        fid = identifier(frame["id"])
        paths.extend((folder / (fid + ".png"), folder / (fid + ".fits")))
        mask = folder / (fid + ".mask.fits")
        if mask.exists():
            paths.append(mask)
    return paths


def _release_files(item, reason):
    if not item['released']:
        item['released'] = True
        item.setdefault('releases', []).append({'at': now(), 'reason': reason})
        if item.get("retention"):
            item["retention"].update(kept_frames=[],at=now(),reason=reason)
            for f in item["frames"]:
                f["image_retained"] = False
        save_group(item)
    for image in _image_paths(item):
        image.unlink(missing_ok=True)


def _ensure_capacity(used, needed, reclaim_from, exclude):
    free = shutil.disk_usage(DATA).free
    margin = 16 << 20
    shortage = max(used + needed - LIMIT_BYTES, needed + margin - free)
    if shortage <= 0:
        return
    error = StorageLimitError(f'Storage limit: {used:,}/{LIMIT_BYTES:,} image bytes, '
                              f'new group {needed:,} bytes, disk free {free:,} bytes.')
    if needed > LIMIT_BYTES or not reclaim_from:
        raise error
    eligible = []
    for gid in dict.fromkeys(reclaim_from):
        if gid == exclude:
            continue
        try:
            item = group(gid)
        except FileNotFoundError:
            continue
        if (item['id'] == gid and item.get('field_role') == 'search' and item.get('reviewed') is True
                and item.get('candidates') == [] and item.get('released') is False
                and not item.get('supplemental_candidates')
                and item.get('review') and not any(h.get('candidates') != [] for h in item.get('history', []))):
            eligible.append(item)
    # Reserve enough complete, inactive groups before touching any of them. Every cooperating
    # metadata writer holds the image-store lock, and the hold files also cover long-running reviews.
    with ExitStack() as leases:
        selected = []
        held = set()
        available = 0
        for item in sorted(eligible, key=lambda g: (g['created'], g['id'])):
            try:
                name = image_lock_name(item["id"])
                if name not in held:
                    leases.enter_context(hold_images(item["id"], timeout=0))
                    held.add(name)
            except TimeoutError:
                continue
            paths = _image_paths(item)
            if len(set(paths)) != len(paths) or len(paths) < 6 or not all(p.is_file() and not p.is_symlink() for p in paths):
                continue
            available += sum(p.stat().st_size for p in paths)
            selected.append(item)
            if available >= shortage:
                break
        if available < shortage:
            raise error
        for item in selected:
            _release_files(item, 'campaign storage quota')
    if inventory()[1] + needed > LIMIT_BYTES or shutil.disk_usage(DATA).free < needed + margin:
        raise error


def _existing(gid):
    if not directory(gid).is_dir():
        return None
    item = group(gid)
    kept = set(item.get("retention", {}).get("kept_frames", [f["id"] for f in item["frames"]]))
    if not item.get('released') and not all(path.is_file() for path in _image_paths(item) if path.stem in kept):
        raise ValueError('Group files are incomplete. Release this group and retry.')
    return item


def acquire(sequence, size, label=None, field_role="search", *, reclaim_from=()):
    from archive import EmptyFrameError, fetch_frame, preview_png

    if not 64 <= size <= 1024 or not 3 <= len(sequence["frames"]) <= 8:
        raise ValueError("Select 3–8 exposures and a cutout size of 64–1024 pixels")
    gid = group_id(sequence, size)
    destination = directory(gid)
    staging = destination.parent / ".pending"
    if destination.is_dir():
        with lock():
            old = _existing(gid)
            if old and not old.get('released'):
                return old

    # At most 8 native cutouts per worker. Fetch into RAM so independent groups can download
    # concurrently and the commit can reserve the exact FITS and PNG lengths before writing.
    frames, files, omitted = [], [], []
    def download(exposure):
        try:
            raw, meta = fetch_frame(sequence, exposure, size)
        except EmptyFrameError as error:
            return None, str(error)
        return (raw,meta,preview_png(raw)), None

    for index, (exposure, result) in enumerate(zip(sequence['frames'], transfers.ordered(download,sequence['frames'])), 1):
        payload, error = result
        if error is not None:
            omitted.append({'exposure': exposure['shortname'], 'reason': error})
            if len(sequence['frames']) - len(omitted) < 3:
                raise EmptyFrameError(f'Fewer than 3 usable exposures: {error}')
            continue
        raw, meta, png = payload
        fid = f'f{index:02d}'
        files.extend([(fid + '.fits', raw), (fid + '.png', png)])
        frames.append({**meta, 'id': fid, 'exposure': exposure['shortname'],
                       'image_url': f'/image/{gid}/{fid}.png'})
    needed = sum(len(content) for _, content in files)
    with lock():
        destination.parent.mkdir(parents=True, exist_ok=True)
        if staging.exists():
            # This exact directory belongs to the single locked download transaction.
            shutil.rmtree(staging)
        old = _existing(gid)
        if old and not old.get("released"):
            return old
        if old and [f['id'] for f in frames] != [f['id'] for f in old['frames']]:
            raise ValueError('Restored usable exposures differ from the archived measurements.')
        _ensure_capacity(inventory()[1], needed, reclaim_from, gid)
        staging.mkdir()
        try:
            for name, content in files:
                (staging / name).write_bytes(content)
            item = {"id": gid, "created": now(), "ra": sequence["ra"], "dec": sequence["dec"],
                    "night": sequence["night"], "size": size, "skycell": sequence["skycell"],
                    "label": label or f'{sequence["night"]} · {sequence["skycell"]}',
                    "field_role": field_role, "frames": frames, "candidates": [],
                    "reviewed": False, "note": "", "released": False, "omitted": omitted}
            if old:
                item = {**old, 'frames': frames, 'omitted': omitted, 'released': False}
                item.pop("retention", None)
            atomic_json(staging / "group.json", item)
            if old:
                # Keep the archived record readable until all restored files are in place.
                for frame in frames:
                    for ext in (".fits", ".png"):
                        name = frame["id"] + ext
                        _replace(staging / name, destination / name)
                save_group(item)
            else:
                _replace(staging, destination)
            return item
        finally:
            if staging.is_dir():
                shutil.rmtree(staging)


def release(gid):
    with hold_images(gid), lock():
        item = group(gid)
        _release_files(item, 'manual release')
        used, size = inventory()
        return {"released": gid, "used": used, "bytes": size, "limit_bytes": LIMIT_BYTES}


def retain_candidates(gid):
    """Commit the retention record before unlinking. A retry finishes interrupted deletions."""
    with hold_images(gid), lock():
        return retain_locked(gid, group(gid))


def retain_locked(gid, g, *, changed=False, dismissed=None):
    """Caller holds the group image lease and the store lock."""
    if not g.get("reviewed") or not g.get("review") or "candidates" not in g:
        return {"files":0,"bytes":0}
    home = directory(gid)
    if (g.get("id") != gid or home.resolve() != (DATA.resolve()/"groups"/gid)
            or home.is_symlink()):
        raise ValueError("Invalid managed group directory")
    valid = {identifier(f["id"]) for f in g["frames"]}
    keep = set()
    for c in [*g["candidates"],*g.get("supplemental_candidates",[])]:
        collection = c.get("collection", "unfiled")
        if collection == "none" or (collection == "unfiled" and
                                    (c.get("follow_up") or {}).get("status") == "rejected_artifact"):
            continue
        measured = {p["frame_id"] for p in c["observations"]}
        if len(measured)<3 or not measured<=valid:
            raise ValueError(f"Candidate measurement incomplete in {gid}; images retained")
        unresolved = c.get("status") in {"pending", "query_error", "unmatched", "inconclusive", "ambiguous"}
        keep.update(valid if unresolved else measured)
    prior = g.get("retention", {})
    if g.get("released") and keep and dismissed is None:
        return {"files":0,"bytes":0}  # previously released explicitly
    if keep and dismissed is not None:
        # A manual move in a mixed group only releases frames of the selected object.
        affected = {p["frame_id"] for p in dismissed["observations"]}
        keep.update(valid - affected)
    remove = [p for p in _image_paths(g) if p.name.split(".",1)[0] not in keep]
    if any(p.resolve().parent!=home.resolve() or p.is_symlink() for p in remove):
        raise ValueError("Image path outside its managed group")
    keep = {f["id"] for f in g["frames"] if not g.get("released") and f["id"] in keep and f.get("image_retained", True)}
    if prior.get("kept_frames") != sorted(keep):
        g.update(released=not bool(keep),
                 retention={"policy":"candidate-frames-v2","at":now(),"kept_frames":sorted(keep)})
        for f in g["frames"]:
            f["image_retained"] = f["id"] in keep
        changed = True
    if changed:
        save_group(g)
    count = size = 0
    for p in remove:
        if p.exists():
            n = p.stat().st_size
            p.unlink()
            count += 1
            size += n
    return {"files":count,"bytes":size}


def prune_reviewed():
    """Release only indexed final decisions; pending or unindexed downloads remain recoverable."""
    result = {"files":0,"bytes":0,"groups_changed":0}
    path = DATA/"search-ledger.sqlite3"
    with lock("campaign-runner",timeout=1), closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        for gid,status,reason in db.execute("SELECT gid,status,detail FROM searches WHERE status IN ('reviewed','unusable') ORDER BY gid"):
            if status=="reviewed":
                removed = retain_candidates(gid)
            else:
                if not (directory(gid)/"group.json").is_file():
                    continue
                with hold_images(gid), lock():
                    g = group(gid)
                    if g.get("reviewed") or g.get("candidates") or g.get("supplemental_candidates") or g.get("history"):
                        continue
                    home = directory(gid)
                    paths = [p for p in _image_paths(g) if p.is_file()]
                    if not paths:
                        continue
                    if (home.resolve()!=DATA.resolve()/"groups"/gid or home.is_symlink()
                            or any(p.resolve().parent!=home.resolve() or p.is_symlink() for p in paths)):
                        raise ValueError("Invalid managed image path")
                    removed = {"files":len(paths),"bytes":sum(p.stat().st_size for p in paths)}
                    _release_files(g,"unusable: "+reason)
            result["groups_changed"] += int(removed["files"]>0)
            result["files"] += removed["files"]
            result["bytes"] += removed["bytes"]
    return result


def sky_grid(ra, dec, rows, cols, step):
    if not (0 <= ra < 360 and -89 < dec < 89 and 1 <= rows <= 50 and 1 <= cols <= 50
            and 0 < step <= 60):
        raise ValueError("Invalid sky grid center, dimensions (1–50), or step (0–60 arcmin)")
    positions = []
    for row in range(rows):
        latitude = dec + (row - (rows - 1) / 2) * step / 60
        if abs(latitude) >= 89:
            raise ValueError("Grid crosses the polar limit (89 degrees)")
        for col in range(cols):
            offset = (col - (cols - 1) / 2) * step / 60 / math.cos(math.radians(latitude))
            positions.append([round((ra + offset) % 360, 8), round(latitude, 8)])
    return positions
