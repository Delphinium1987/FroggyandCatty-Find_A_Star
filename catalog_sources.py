"""Stream MPC optical tracklets and PS1 DR2 single-epoch detections into the linkage ledger."""

import csv
import gzip
import hashlib
import io
import json
import math
import os
import re
import time
from collections import Counter, defaultdict
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing, contextmanager
from contextvars import ContextVar
from datetime import date
from functools import lru_cache, partial
from itertools import islice
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from uuid import uuid4

import store
import link_activity

ITF_URL = "https://minorplanetcenter.net/iau/ITF/itf.txt.gz"
MAST = "https://catalogs.mast.stsci.edu/api/v0.1/panstarrs/dr2/"
TAP = "https://mast.stsci.edu/vo-tap/api/v0.1/mast_catalogs/sync"
MEAN = "objID nDetections nStackDetections qualityFlag".split()
DETECTION = ("detectID objID imageID filterID obsTime ra dec psfFlux psfFluxErr "
             "psfQfPerfect infoFlag infoFlag2 infoFlag3").split()
COLUMNS = "det_id,source,tracklet_id,obs_code,night,jd_utc,ra_deg,dec_deg,mag,band,snr,flags_json"
HARD_FLAGS = 0x8 | 0x80 | 0x800 | 0x1000 | 0x2000
GROUND_MODES = {" ": "UNK", "C": "CCD", "c": "CCD", "D": "CCD", "P": "PHO", "Z": "PHO",
                "M": "MIC", "B": "CMO", "n": "VID", "e": "ENC"}
# Frequently used MPC1992 column 72 codes; always retain the original for later conversion.
STAR_CATALOG = {"V": "Gaia2", "W": "Gaia3", "X": "Gaia3E", "U": "Gaia1", "Z": "ATLAS2",
                "2": "PS1_DR2", "1": "PS1_DR1", "u": "UCAC3", "q": "UCAC4", "Y": "UCAC5",
                "r": "UCAC2", "o": "USNOB1", "c": "USNOA2", "L": "2MASS", "t": "PPMXL"}
_active_job = ContextVar("catalog_job", default=None)


def _pid_alive(pid):
    if pid == os.getpid():
        return True
    if os.name == "nt":
        import ctypes
        from ctypes import wintypes
        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
        kernel.OpenProcess.restype = wintypes.HANDLE
        kernel.CloseHandle.argtypes = [wintypes.HANDLE]
        kernel.GetExitCodeProcess.argtypes = [wintypes.HANDLE,ctypes.POINTER(wintypes.DWORD)]
        handle = kernel.OpenProcess(0x1000,False,pid)
        if not handle:
            return ctypes.get_last_error() != 87  # access denied is not evidence of an exit
        try:
            code = wintypes.DWORD()
            return not kernel.GetExitCodeProcess(handle,ctypes.byref(code)) or code.value == 259
        finally:
            kernel.CloseHandle(handle)
    try:
        os.kill(pid,0)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def recent_jobs(db, limit=20):
    if not 1 <= limit <= 100:
        raise ValueError("Use 1–100 catalog jobs")
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='catalog_jobs'").fetchone():
        return []
    result = []
    for row in db.execute("SELECT * FROM catalog_jobs ORDER BY started DESC,rowid DESC LIMIT ?", (limit,)):
        item = dict(row)
        item["counts"], item["scope"] = json.loads(item["counts"]), json.loads(item["scope"])
        if item["status"] == "running" and not _pid_alive(item["pid"]):
            item["status"] = "interrupted"
        result.append(item)
    return result


def job_progress(counts, *, phase="parsing", current=None, total=None, unit=None, force=False):
    job = _active_job.get()
    if job is None:
        return
    now = time.monotonic()
    changed = phase != job.get("phase")
    if not (force or changed) and now - job["last"] < 1.5:
        return
    if changed:
        job.update(phase=phase, phase_start=now)
    elapsed = max(0, now - job["phase_start"])
    speed = current / elapsed if current and elapsed >= .1 else None
    rows = counts.get("read")
    progress = dict(counts, phase=phase, current=current, total=total, unit=unit,
                    percent=round(min(100, current * 100 / total), 2) if total and current is not None else None,
                    rate_per_sec=(round(rows / elapsed, 2) if rows is not None and elapsed >= .1 else speed),
                    rate_unit="rows" if rows is not None else unit,
                    eta_seconds=round(max(0, total-current)/speed) if speed and total is not None else None)
    job.update(last=now, progress=progress)
    with job["db"]:
        job["db"].execute("UPDATE catalog_jobs SET counts=?,updated=? WHERE id=?",
                          (json.dumps(progress),store.now(),job["id"]))
    if changed or now - job.get("last_event", 0) >= 6:
        labels = {"parsing":"解析星表", "downloading":"下载星表", "validating":"校验压缩包",
                  "publishing":"写入星表", "querying":"查询天区", "preparing":"准备天区"}
        amount = f" · {current:,}/{total:,} {unit}" if current is not None and total is not None else ""
        link_activity.event("catalog", f"{job['source'].upper()} · {labels.get(phase, phase)}{amount}",task=job["log_task"])
        job["last_event"] = now


def run_job(source, operation, args):
    import link_db
    keys = ("stations","start","end","ra","dec","radius","ecl_lon","ecl_lat","workers","file")
    scope = {key:getattr(args,key) for key in keys if getattr(args,key,None) is not None}
    jid = uuid4().hex
    with closing(link_db.connect()) as db:
        with db:
            db.execute("""CREATE TABLE IF NOT EXISTS catalog_jobs(
                id TEXT PRIMARY KEY, source TEXT NOT NULL, scope TEXT NOT NULL, started TEXT NOT NULL,
                updated TEXT NOT NULL,status TEXT NOT NULL,counts TEXT NOT NULL,error TEXT,pid INTEGER NOT NULL)""")
            now = store.now()
            db.execute("INSERT INTO catalog_jobs VALUES(?,?,?,?,?,'running','{}',NULL,?)",
                       (jid,source,json.dumps(scope,default=str),now,now,os.getpid()))
        log_task = link_activity.begin("catalog")
        job = {"id":jid,"db":db,"last":0,"source":source,"log_task":log_task}
        token = _active_job.set(job)
        link_activity.event("catalog", f"{source.upper()} 开始摄取",task=log_task)
        try:
            result = operation(args)
        except BaseException as error:
            status = "interrupted" if isinstance(error,(KeyboardInterrupt,SystemExit)) else "error"
            with db:
                db.execute("UPDATE catalog_jobs SET status=?,error=?,updated=? WHERE id=?",
                           (status,str(error)[:1000],store.now(),jid))
            link_activity.event("catalog", f"{source.upper()} · {error}", "error",task=log_task)
            raise
        finally:
            _active_job.reset(token)
        with db:
            counts = dict(job.get("progress", {}), **result)
            counts.update(phase="complete", percent=100, eta_seconds=0)
            db.execute("UPDATE catalog_jobs SET status='complete',counts=?,updated=? WHERE id=?",
                       (json.dumps(counts,default=str),store.now(),jid))
        link_activity.event("catalog", f"{source.upper()} 完成 · 新增 {result.get('added', result.get('orbits', 0)):,}",task=log_task)
    return dict(result, job_id=jid)


def batched(items, count):
    iterator = iter(items)
    while batch := tuple(islice(iterator, count)):
        yield batch


def download_gzip(url, dest):
    """Conditional HTTP refresh. Validate CRC before atomically replacing a usable snapshot."""
    dest.parent.mkdir(parents=True, exist_ok=True)
    meta = dest.with_suffix(".http.json")
    with store.lock("catalog-download-" + dest.parent.name):
        headers = {"User-Agent": "PS1-Asteroid-Workbench/2"}
        if dest.exists() and meta.exists():
            headers.update(store.read_json(meta))
        request = Request(url, headers=headers)
        tmp = dest.with_name("." + uuid4().hex + ".part")
        try:
            try:
                response = urlopen(request, timeout=90)
            except HTTPError as exc:
                if exc.code == 304 and dest.is_file():
                    return dest
                raise
            with response, tmp.open("wb") as out:
                length = response.headers.get("Content-Length", "")
                total = int(length) if length.isdecimal() else None
                job_progress({}, phase="downloading", current=0, total=total, unit="bytes")
                while block := response.read(1 << 20):
                    out.write(block)
                    job_progress({}, phase="downloading", current=out.tell(), total=total, unit="bytes")
                validators = {key: response.headers[name] for key, name in
                              (("If-None-Match", "ETag"), ("If-Modified-Since", "Last-Modified"))
                              if response.headers.get(name)}
            job_progress({}, phase="validating")
            with gzip.open(tmp) as stream:
                if not stream.read(1):
                    raise ValueError("Empty compressed catalog")
                while stream.read(1 << 20):
                    pass
            store._replace(tmp, dest)
            store.atomic_json(meta, validators)
        finally:
            tmp.unlink(missing_ok=True)
    return dest


@contextmanager
def tracked_stream(path, *, binary=False):
    path = Path(path)
    total = path.stat().st_size
    with path.open("rb") as raw:
        content = gzip.GzipFile(fileobj=raw) if path.suffix.lower() == ".gz" else raw
        def progress(counts, phase="parsing"):
            job_progress(counts, phase=phase, current=raw.tell(), total=total, unit="bytes")
        progress({})
        with content if binary else io.TextIOWrapper(content, encoding="utf-8-sig", newline="") as stream:
            yield stream, progress


@lru_cache(maxsize=8192)
def _calendar(year, month, day):
    midnight = date(year, month, day)
    return midnight.isoformat(), midnight.toordinal() + 1721424.5


def itf_point(line, stations=None, start=None, end=None):
    """Parse MPC1992 ground-based optical records. Satellite/roving records need observer vectors."""
    line = line.rstrip("\r\n")
    if len(line) < 80:
        raise ValueError("Short MPC1992 record")
    station, mode = line[77:80], line[14]
    if mode not in GROUND_MODES or (stations is not None and station not in stations):
        return None
    trk = line[:12].strip()
    if not re.fullmatch(r"[A-Za-z0-9]{3}", station):
        raise ValueError("Invalid station")
    year, month, decimal_day = line[15:32].split()
    day = float(decimal_day)
    night, midnight = _calendar(int(year), int(month), math.floor(day))
    if (start and night < start) or (end and night > end):
        return None
    h, m, s = map(float, line[32:44].split())
    d, dm, ds = map(float, line[45:56].split())
    if (line[44] not in "+-" or not (0 <= h < 24 and 0 <= m < 60 and 0 <= s < 60)
            or not (0 <= d <= 90 and 0 <= dm < 60 and 0 <= ds < 60)):
        raise ValueError("Invalid MPC coordinates")
    ra = 15 * (h + (m + s / 60) / 60)
    dec = (1 if line[44] == "+" else -1) * (d + (dm + ds / 60) / 60)
    if abs(dec) > 90:
        raise ValueError("Invalid declination")
    magnitude = float(line[65:70]) if line[65:70].strip() else None
    if magnitude is not None and not math.isfinite(magnitude):
        raise ValueError("Invalid magnitude")
    key = "|".join((trk, station, line[15:56]))
    det_id = "itf-" + hashlib.sha256(key.encode("ascii")).hexdigest()[:32]
    evidence = {"mpc80": line[:80], "mpc_catalog_code": line[71].strip(),
                "astCat": STAR_CATALOG.get(line[71]), "mode": GROUND_MODES[mode], "catalog": "MPC ITF"}
    return (det_id, "itf", trk or None, station, night, midnight + (day % 1), ra, dec, magnitude,
            line[70].strip() or None, None, json.dumps(evidence))


def _stage(db):
    db.execute("DROP TABLE IF EXISTS temp.ingest_stage")
    db.execute(f"CREATE TEMP TABLE ingest_stage AS SELECT {COLUMNS} FROM catalog_detections LIMIT 0")
    db.execute("CREATE UNIQUE INDEX temp.idx_ingest_det ON ingest_stage(det_id)")


def _store_rows(db, rows):
    db.executemany("INSERT OR IGNORE INTO temp.ingest_stage VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", rows)


def _publish(db):
    db.execute(f"INSERT INTO catalog_detections({COLUMNS}) SELECT {COLUMNS} FROM ingest_stage "
               "WHERE true ON CONFLICT(det_id) DO NOTHING")
    return db.execute("SELECT changes()").fetchone()[0]


def ingest_itf(db, path, stations=None, start=None, end=None, *, official=False):
    counts = Counter(read=0, selected=0, malformed=0)
    scope = json.dumps([sorted(stations) if stations else None, start, end])
    if official:
        info = Path(path).stat()
        version = f"{info.st_size}-{info.st_mtime_ns}"
        db.execute("""CREATE TABLE IF NOT EXISTS itf_snapshots
                   (scope TEXT PRIMARY KEY, version TEXT NOT NULL, updated TEXT NOT NULL)""")
        if db.execute("SELECT 1 FROM itf_snapshots WHERE scope=? AND version=?", (scope, version)).fetchone():
            return {"unchanged": True, "added": 0}
    _stage(db)
    with tracked_stream(path) as (stream, progress):
        for lines in batched(stream, 4096):
            rows = []
            for line in lines:
                counts["read"] += 1
                try:
                    row = itf_point(line, stations, start, end)
                except (ValueError, OverflowError):
                    counts["malformed"] += 1
                    continue
                if row:
                    rows.append(row)
            counts["selected"] += len(rows)
            _store_rows(db, rows)
            progress(counts)
        progress(counts, "publishing")
    if not counts["read"] or counts["malformed"] == counts["read"]:
        raise ValueError("No readable MPC1992 records")
    with db:
        counts["added"] = _publish(db)
        if official:
            # Keep frozen runs and image evidence addressable. Only fresh searches
            # exclude a row withdrawn from a complete official snapshot.
            where = ["source='itf'", "known_status NOT IN ('known','retired_itf')"]
            params = []
            if stations:
                where.append("obs_code IN (" + ",".join("?" for _ in stations) + ")")
                params.extend(sorted(stations))
            if start:
                where.append("night>=?")
                params.append(start)
            if end:
                where.append("night<=?")
                params.append(end)
            where.append("NOT EXISTS (SELECT 1 FROM ingest_stage s WHERE s.det_id=catalog_detections.det_id)")
            counts["retired"] = db.execute("UPDATE catalog_detections SET known_status='retired_itf',"
                                           " known_object=NULL WHERE " + " AND ".join(where), params).rowcount
            counts["restored"] = db.execute("""UPDATE catalog_detections SET known_status='unchecked',
                      known_object=NULL WHERE known_status='retired_itf' AND det_id IN
                      (SELECT det_id FROM ingest_stage)""").rowcount
            db.execute("""INSERT INTO itf_snapshots VALUES (?,?,?) ON CONFLICT(scope) DO UPDATE SET
                       version=excluded.version,updated=excluded.updated""", (scope, version, store.now()))
    return dict(counts)


@lru_cache(maxsize=32768)
def _ps1_utc(mjd):
    from archive import Time
    t = Time(mjd, format="mjd", scale="tai").utc
    return t.isot[:10], float(t.jd)


def ps1_point(row, mean):
    # Column names are case-insensitive at MAST. Keep IDs as integers/strings throughout.
    flux, err, perfect = map(float, (row["psfflux"], row["psffluxerr"], row["psfqfperfect"]))
    flags = int(row["infoflag"])
    if (not all(math.isfinite(x) for x in (flux, err, perfect)) or err <= 0 or flux / err < 4
            or not 0.85 <= perfect <= 1 or flags & HARD_FLAGS):
        return None
    ra, dec, mjd = (float(row[k]) for k in ("ra", "dec", "obstime"))
    if not (0 <= ra < 360 and -90 <= dec <= 90 and 54000 < mjd < 58000):
        return None
    band = {"1": "g", "2": "r", "3": "i", "4": "z", "5": "y"}.get(row["filterid"])
    if not band:
        return None
    night, jd = _ps1_utc(mjd)
    evidence = {k: row[k] for k in ("objid", "imageid", "obstime", "infoflag", "infoflag2", "infoflag3", "psfqfperfect")}
    evidence.update(qualityFlag=int(mean["qualityflag"]), time_scale="TAI", catalog="PS1 DR2", mode="CCD")
    return ("ps1-" + str(int(row["detectid"])), "ps1", None, "F51", night, jd, ra, dec,
            -2.5 * math.log10(flux / 3631), band, flux / err, json.dumps(evidence))


def _rows(stream, columns):
    reader = csv.DictReader(stream)
    required = {c.lower() for c in columns}
    if not reader.fieldnames or not required <= {c.lower() for c in reader.fieldnames}:
        raise ValueError("Missing catalog columns: " + ", ".join(sorted(required - {c.lower() for c in reader.fieldnames or []})))
    for row in reader:
        yield {k.lower(): v for k, v in row.items() if k is not None}


def _fetch_csv(url, columns):
    req = Request(url, headers={"User-Agent": "PS1-Asteroid-Workbench/2"})
    for attempt in range(3):
        try:
            with urlopen(req, timeout=60) as resp:
                raw = resp.read((16 << 20) + 1)
            break
        except (URLError, TimeoutError) as err:
            if (isinstance(err, HTTPError) and err.code not in (429, 500, 502, 503, 504)) or attempt == 2:
                raise
            delay = err.headers.get("Retry-After") if isinstance(err, HTTPError) else None
            time.sleep(int(delay) if delay and delay.isdecimal() else 2 ** attempt)
    if len(raw) > 16 << 20:
        raise ValueError("Oversized catalog page")
    if not raw.strip():
        return []
    return list(_rows(io.StringIO(raw.decode("utf-8-sig")), columns))


def _pages(table, params, columns, key):
    previous = None
    for page in range(1, 1000000):
        query = dict(params, columns="[" + ",".join(columns) + "]", pagesize=2000, page=page, sort_by=key)
        rows = _fetch_csv(MAST + table + ".csv?" + urlencode(query), columns)
        if rows and previous is not None and int(rows[0][key.lower()]) <= previous:
            raise ValueError("MAST repeated a page; incomplete query")
        yield from rows
        if len(rows) < 2000:
            return
        previous = int(rows[-1][key.lower()])
    raise RuntimeError("MAST page limit exceeded")


def _eligible(mean):
    return int(mean["nstackdetections"]) == 0 and 1 <= int(mean["ndetections"]) <= 4


def _batch_detections(objects):
    if len(objects) == 1:
        yield from _pages("detection", {"objID":next(iter(objects))}, DETECTION, "detectID")
        return
    # REST's repeated objID parameters can silently return only the last object's detections.
    # TAP supports an explicit IN clause. Only decimal IDs verified locally enter it.
    ids = ",".join(str(int(key)) for key in objects)
    query = f"SELECT {','.join(DETECTION)} FROM ps1_dr2.detection WHERE objID IN ({ids})"
    params = {"REQUEST":"doQuery", "LANG":"ADQL", "FORMAT":"csv", "MAXREC":2000, "QUERY":query}
    url = TAP + "?" + urlencode(params)
    if len(url)>6000:
        keys=list(objects)
        middle=len(keys)//2
        yield from _batch_detections(keys[:middle])
        yield from _batch_detections(keys[middle:])
        return
    rows = _fetch_csv(url, DETECTION)
    if len(rows) >= 2000:
        raise ValueError("Unexpected truncated PS1 detection batch")
    yield from rows


def _query_tile(center, radius):
    ra, dec = center
    params = {"ra":ra, "dec":dec, "radius":radius, "nStackDetections":0, "nDetections.lte":4}
    means = _pages("mean", params, MEAN, "objID")
    for chunk in batched((m for m in means if _eligible(m)), 256):
        objects = {m["objid"]:m for m in chunk}
        per_object = defaultdict(list)
        for row in _batch_detections(objects):
            if row["objid"] not in objects:
                raise ValueError("MAST returned a different object")
            per_object[row["objid"]].append(row)
        for obj, mean in objects.items():
            records = per_object[obj]
            if len(records) < int(mean["ndetections"]):
                # A row can be absent from the migrated TAP schema. Try the original catalog.
                records = list(_pages("detection", {"objID":obj}, DETECTION, "detectID"))
            if len(records) < int(mean["ndetections"]):
                continue
            times = [float(row["obstime"]) for row in records]
            if max(times) - min(times) <= 0.35:
                for row in records:
                    point = ps1_point(row, objects[obj])
                    if point:
                        yield point


def ingest_ps1_csv(db, path):
    # A joined CasJobs export can be unsorted. Use temporary on-disk indices to check
    # the full object's time span before applying pixel/flux cuts to individual rows.
    _stage(db)
    db.execute("DROP TABLE IF EXISTS temp.ps1_owner")
    db.execute("CREATE TEMP TABLE ps1_owner(det TEXT PRIMARY KEY, obj TEXT, mjd REAL, expected INTEGER)")
    read = staged = 0
    with tracked_stream(path) as (stream, progress):
        for chunk in batched(_rows(stream, MEAN + DETECTION),4096):
            read += len(chunk)
            new_rows = {}
            for row in chunk:
                if _eligible(row):
                    new_rows.setdefault("ps1-"+str(int(row["detectid"])),row)
            existing = db.execute("""SELECT o.det FROM json_each(?) j JOIN ps1_owner o ON o.det=j.value""",
                                  (json.dumps(list(new_rows)),))
            for (det,) in existing:
                del new_rows[det]
            db.executemany("INSERT INTO ps1_owner VALUES(?,?,?,?)",
                           ((det,r["objid"],float(r["obstime"]),int(r["ndetections"])) for det,r in new_rows.items()))
            before = db.total_changes
            _store_rows(db, (point for r in new_rows.values() if (point:=ps1_point(r,r)) is not None))
            staged += db.total_changes-before
            progress({"read":read, "staged":staged})
        progress({"read":read, "staged":staged}, "publishing")
    db.execute("CREATE INDEX temp.ps1_owner_obj ON ps1_owner(obj)")
    db.execute("""DELETE FROM ingest_stage WHERE det_id IN (SELECT det FROM ps1_owner WHERE obj IN (
        SELECT obj FROM ps1_owner GROUP BY obj HAVING max(mjd)-min(mjd)>0.35 OR count(*)<max(expected)))""")
    selected = db.execute("SELECT count(*) FROM ingest_stage").fetchone()[0]
    added = _publish(db)
    db.commit()
    return {"read":read, "selected":selected, "added":added}


def _bounds(spec, lo, hi):
    a, b = map(float, spec.split(":"))
    if not lo <= a < b <= hi:
        raise ValueError(f"Expected a:b inside [{lo},{hi}]")
    return a, b


def _grid(args):
    if not args.ecl_lon or not args.ecl_lat:
        raise ValueError("Specify --ra and --dec, or --ecl-lon and --ecl-lat")
    if not 0 < args.radius <= 0.5:
        raise ValueError("MAST cone radius must be in (0,0.5] degrees")
    lon0, lon1 = _bounds(args.ecl_lon, 0, 360)
    lat0, lat1 = _bounds(args.ecl_lat, -90, 90)
    nlon, nlat = [math.ceil(w / (math.sqrt(2) * args.radius)) for w in (lon1-lon0, lat1-lat0)]
    return lon0, lon1, lat0, lat1, nlon, nlat


def tile_centres(args):
    from archive import _position
    if not 0 < args.radius <= 0.5:
        raise ValueError("MAST cone radius must be in (0,0.5] degrees")
    if args.ra is not None or args.dec is not None:
        if args.ecl_lon or args.ecl_lat or None in (args.ra, args.dec):
            raise ValueError("Choose --ra and --dec together, or an ecliptic grid")
        yield _position(args.ra, args.dec)
        return
    lon0, lon1, lat0, lat1, nlon, nlat = _grid(args)
    tilt = math.radians(23.439291111)
    for j in range(nlat):
        lat = math.radians(lat0 + (j+0.5)*(lat1-lat0)/nlat)
        for i in range(nlon):
            lon = math.radians(lon0 + (i+0.5)*(lon1-lon0)/nlon)
            x, y, z = math.cos(lat)*math.cos(lon), math.cos(lat)*math.sin(lon), math.sin(lat)
            yield (math.degrees(math.atan2(y*math.cos(tilt)-z*math.sin(tilt),x)) % 360,
                   math.degrees(math.asin(y*math.sin(tilt)+z*math.cos(tilt))))


def _ps1_cli(args):
    import link_db
    if not 1 <= args.workers <= 16:
        raise ValueError("Use 1–16 catalog workers")
    with closing(link_db.connect()) as db:
        if args.file:
            if any(v is not None for v in (args.ra, args.dec, args.ecl_lon, args.ecl_lat)):
                raise ValueError("Choose file import or sky selection")
            return ingest_ps1_csv(db, args.file)
        db.execute("CREATE TABLE IF NOT EXISTS ps1_completed_cones(cone TEXT PRIMARY KEY, completed TEXT NOT NULL)")
        done = {r[0] for r in db.execute("SELECT cone FROM ps1_completed_cones")}
        counts = Counter(completed=0, skipped=0, added=0)
        def cones():
            for center in tile_centres(args):
                yield json.dumps([*center,args.radius]), center
        planned = 1 if args.ra is not None or args.dec is not None else math.prod(_grid(args)[-2:])
        job_progress(counts, phase="preparing", current=0, total=planned, unit="cones")
        if done:
            for scanned, (key, _) in enumerate(cones(), 1):
                counts["skipped"] += int(key in done)
                if scanned % 4096 == 0:
                    job_progress(counts, phase="preparing", current=scanned, total=planned, unit="cones")
        total = planned - counts["skipped"]
        pending = ((key, center) for key,center in cones() if key not in done)
        job_progress(counts, phase="querying", current=0, total=total, unit="cones")
        with ThreadPoolExecutor(args.workers) as pool:
            for tiles in batched(pending, args.workers):
                futures = [(key, pool.submit(lambda c: list(_query_tile(c, args.radius)), center))
                           for key, center in tiles]
                for key, future in futures:
                    rows = future.result()
                    _stage(db)
                    _store_rows(db, rows)
                    db.execute("SAVEPOINT finish_cone")
                    try:
                        counts["added"] += _publish(db)
                        db.execute("INSERT OR IGNORE INTO ps1_completed_cones VALUES (?,?)", (key, store.now()))
                        db.execute("RELEASE finish_cone")
                    except BaseException:
                        db.execute("ROLLBACK TO finish_cone")
                        db.execute("RELEASE finish_cone")
                        raise
                    db.commit()
                    counts["completed"] += 1
                    job_progress(counts, phase="querying", current=counts["completed"], total=total, unit="cones",
                                 force=counts["completed"] == total)
        return dict(counts)


def _itf_cli(args):
    import link_db
    stations = {s.strip() for s in args.stations.split(",")} if args.stations and args.stations.lower() != "all" else None
    if stations and not all(re.fullmatch(r"[A-Za-z0-9]{3}", s) for s in stations):
        raise ValueError("Invalid MPC station code")
    start, end = [date.fromisoformat(v).isoformat() if v else None for v in (args.start,args.end)]
    if start and end and end < start:
        raise ValueError("End date precedes start")
    with store.lock("catalog-ingest-itf"), closing(link_db.connect()) as db:
        path = args.file or download_gzip(ITF_URL, store.DATA / "catalogs/itf/itf.txt.gz")
        return ingest_itf(db, path, stations, start, end, official=args.file is None)


def register_cli(subparsers):
    import known_filter
    p = subparsers.add_parser("ingest-itf", help="Import MPC optical tracklets")
    p.add_argument("--file", type=Path, help="Local MPC1992 file, plain or gzipped")
    p.add_argument("--stations", default="F51,F52,G96,I41,W84,T05,T08,703", help="Comma-separated MPC codes or all")
    p.add_argument("--start")
    p.add_argument("--end")
    p.set_defaults(link_action=partial(run_job,"itf",_itf_cli))
    p = subparsers.add_parser("ingest-ps1", help="Import DR2 isolated detections by cone, grid, or joined CSV")
    p.add_argument("--file", type=Path, help="Complete mean/detection joined CasJobs export")
    p.add_argument("--ra", type=float)
    p.add_argument("--dec", type=float)
    p.add_argument("--ecl-lon")
    p.add_argument("--ecl-lat", help="Use --ecl-lat=-10:10 for a signed range")
    p.add_argument("--radius", type=float, default=0.25)
    p.add_argument("--workers", type=int, default=1)
    p.set_defaults(link_action=partial(run_job,"ps1",_ps1_cli))
    known_filter.register_cli(subparsers)
