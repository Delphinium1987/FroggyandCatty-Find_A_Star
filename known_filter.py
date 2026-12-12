"""Approximate topocentric MPCORB matches. Historical two-body positions are hints only."""

from array import array
from collections import Counter, defaultdict
from contextlib import closing
from datetime import date, datetime, timezone
from functools import lru_cache, partial
import math
from pathlib import Path
from uuid import uuid4

import store

MPCORB = "https://www.minorplanetcenter.net/iau/MPCORB/MPCORB.DAT.gz"
LIGHT_AU_PER_DAY = 173.144632674
ARCSEC = math.pi / (180 * 3600)


def cache_path():
    return store.DATA / "catalogs/mpcorb/mpcorb.npz"


@lru_cache(maxsize=4)
def cache_info(path, size, mtime_ns):
    from archive import np
    from zipfile import ZipFile
    # Read only the array header, including for caches produced before telemetry existed.
    with ZipFile(path) as archive, archive.open("names.npy") as stream:
        version = np.lib.format.read_magic(stream)
        read = np.lib.format.read_array_header_1_0 if version == (1,0) else np.lib.format.read_array_header_2_0
        shape, _, _ = read(stream)
    return dict(orbits=shape[0], updated=datetime.fromtimestamp(mtime_ns/1e9, timezone.utc).isoformat())


@lru_cache(maxsize=8192)
def packed_epoch(value):
    # Packed centuries I/J/K/L, base-36 encoded month/day; osculation epoch is TT.
    if len(value) != 5 or value[0] not in "IJKL":
        raise ValueError("Invalid MPCORB epoch")
    year = (18 + "IJKL".index(value[0])) * 100 + int(value[1:3])
    stamp = date(year, int(value[3],36), int(value[4],36))
    return stamp.toordinal() + 1721424.5


def sync(path=None, epoch_date=None):
    from archive import np
    from catalog_sources import download_gzip, tracked_stream
    target = cache_path()
    reference = None
    if epoch_date is not None:
        if not path:
            raise ValueError("历史根数需要指定本地 MPCORB 文件")
        reference = date.fromisoformat(epoch_date)
        target = target.parent/"epochs"/(reference.isoformat()+".npz")
    target.parent.mkdir(parents=True, exist_ok=True)
    with store.lock("build-mpcorb"):
        if path is None:
            path = download_gzip(MPCORB, target.parent / "MPCORB.DAT.gz")
        names, elements = bytearray(), array("d")
        skipped = read = 0
        path = Path(path)
        with tracked_stream(path, binary=True) as (stream, progress):
            for read, raw in enumerate(stream, 1):
                if read % 4096 == 0:
                    progress({"read":read, "selected":len(names)//7, "skipped":skipped})
                # Non-ASCII names/comments follow the fixed-width scientific fields.
                line = raw[:106].decode("ascii", errors="replace")
                if len(line) < 103 or line[20] not in "IJKL":
                    continue
                try:
                    epoch = packed_epoch(line[20:25])
                    a,e = float(line[92:103]),float(line[70:79])
                    inc,node,peri,M,n = [math.radians(float(line[i:j])) for i,j in
                                         ((59,68),(48,57),(37,46),(26,35),(80,91))]
                    if not (0 < a and 0 <= e < 1 and 0 < n and
                            all(map(math.isfinite,(a,e,inc,node,peri,M,n)))):
                        raise ValueError("Unsupported elements")
                    unc = int(line[105]) if len(line)>105 and line[105].isdigit() else 99
                    desig = line[:7].strip().encode("ascii")
                    if not desig:
                        raise ValueError("Empty designation")
                except (ValueError,OverflowError):
                    skipped += 1
                    continue
                names.extend(desig.ljust(7,b"\0"))
                elements.extend((epoch,a,e,inc,node,peri,M,n,unc))
            progress({"read":read, "selected":len(names)//7, "skipped":skipped}, "publishing")
        if not names:
            raise ValueError("No supported elliptic MPCORB records in file")
        tmp = target.with_name("." + uuid4().hex + ".tmp")
        try:
            with tmp.open("wb") as out:
                matrix = np.asarray(elements).reshape(-1,9)
                if reference is not None and not np.any((np.abs(matrix[:,0]-(reference.toordinal()+1721424.5))<=15)
                                                        & (matrix[:,8]<=2)):
                    raise ValueError("该文件没有与指定历史日期相邻且 U≤2 的根数")
                np.savez(out, names=np.frombuffer(names,dtype="S7"), elements=matrix)
            store._replace(tmp, target)
        finally:
            tmp.unlink(missing_ok=True)
    return {"orbits":len(names)//7, "skipped":skipped, "cache":str(target)}


def _relative(elements, jd, observer, *, distances=False):
    """Two body osculating J2000 ecliptic elements -> topocentric equatorial line of sight."""
    from archive import np
    epoch,a,e,inc,node,peri,M,n,_ = elements.T
    obs = np.asarray(observer)
    t = jd
    sin_node,cos_node = np.sin(node),np.cos(node)
    sin_i,cos_i = np.sin(inc),np.cos(inc)
    sin_w,cos_w = np.sin(peri),np.cos(peri)
    for iteration in range(2):
        mean = (M + n*(t-epoch) + np.pi) % (2*np.pi) - np.pi
        E = mean + 0.85 * e * np.sign(mean)
        for _step in range(15):
            delta = (E - e*np.sin(E) - mean) / (1 - e*np.cos(E))
            E -= delta
            if np.max(abs(delta), initial=0) < 1e-12:
                break
        x,y = a*(np.cos(E)-e), a*np.sqrt(1-e*e)*np.sin(E)
        p,q = cos_w*x-sin_w*y, sin_w*x+cos_w*y
        xe,ye,ze = p*cos_node-q*cos_i*sin_node, p*sin_node+q*cos_i*cos_node, q*sin_i
        tilt = math.radians(23.439291111)
        rel = np.column_stack((xe,ye*math.cos(tilt)-ze*math.sin(tilt),
                               ye*math.sin(tilt)+ze*math.cos(tilt))) - obs
        distance = np.linalg.norm(rel, axis=1)
        if iteration == 0:
            t = jd - distance/LIGHT_AU_PER_DAY
    directions = rel / np.maximum(distance[:,None],1e-15)
    return (directions,distance) if distances else directions


def _coarse_tree(elements, first, last):
    from archive import np
    from scipy.spatial import cKDTree
    from orbit_fit import station_state
    tdb,sites,_ = station_state([(first+last)/2],"500")
    xyz = np.empty((len(elements),3))
    extra = []
    for i in range(0,len(elements),65536):
        chunk = elements[i:i+65536]
        xyz[i:i+len(chunk)],distance = _relative(chunk,tdb[0],sites[0],distances=True)
        # Bound angular travel using perihelion speed, Earth motion and topocentric parallax.
        # Test nearby/fast objects individually, even when outside the shared 2-degree cone.
        vmax = chunk[:,1]*chunk[:,7]*np.sqrt((1+chunk[:,2])/(1-chunk[:,2]))
        travel = (vmax+.019)*((last-first)/2+.001) + .000045
        travel /= np.maximum(.1,1-vmax/LIGHT_AU_PER_DAY)
        extra.extend(i+np.flatnonzero(travel > distance*math.sin(math.radians(1.97))))
    return cKDTree(xyz), np.asarray(extra,dtype=int)


def _night(rows, names, elements, station, coarse=None):
    from archive import np
    from orbit_fit import station_state
    times = np.array([r[2] for r in rows])
    epochs, inverse = np.unique(times,return_inverse=True)
    tdb, sites, _ = station_state(epochs,station)
    tree,fast = coarse if coarse is not None else _coarse_tree(elements,epochs[0],epochs[-1])
    ra,dec = np.deg2rad(np.array([(r[3],r[4]) for r in rows])).T
    dirs = np.column_stack((np.cos(ra)*np.cos(dec),np.sin(ra)*np.cos(dec),np.sin(dec)))
    # The wide retrieval cone is only a shortlist. Evaluate each individual UTC midpoint.
    # Extremely fast NEOs can escape the shortlist and remain in the blind search.
    matches = []
    predicted_dirs = {}
    confident = defaultdict(list)
    for k,row in enumerate(rows):
        det,trk,jd,*_ = row
        ix = tree.query_ball_point(dirs[k],2*math.sin(math.radians(2)/2))
        status, obj, strong = "checked", None, False
        if len(fast) or ix:
            idx = np.union1d(ix,fast).astype(int) if len(fast) else np.asarray(ix)
            j = inverse[k]
            predicted = _relative(elements[idx],tdb[j],sites[j])
            separation = np.linalg.norm(predicted - dirs[k],axis=1) / ARCSEC
            best = int(separation.argmin())
            if separation[best] <= 60:
                best_id = idx[best]
                obj = names[best_id].decode("ascii")
                status = "near_known"
                strong = (separation[best] <= 3 and np.count_nonzero(separation<=60) == 1
                          and abs(tdb[j]-elements[best_id,0])<=15 and elements[best_id,8]<=2)
                if strong:
                    predicted_dirs[k] = predicted[best]
        matches.append([status,obj,det])
        if trk:
            confident[("track",trk)].append((k,jd,strong))
        elif strong:
            confident[("orbit",obj)].append((k,jd,strong))
    for group in confident.values():
        ix = [i for i,_,_ in group]
        t = [jd for _,jd,_ in group]
        times = np.sort(t)
        if (len(times) >= 3 and np.min(np.diff(times))*86400 > 2 and (max(t)-min(t))*1440 >= 10 and all(ok for _,_,ok in group)
                and len({matches[i][1] for i in ix}) == 1):
            first,last = ix[int(np.argmin(t))],ix[int(np.argmax(t))]
            measured_shift = dirs[last]-dirs[first]
            orbit_shift = predicted_dirs[last]-predicted_dirs[first]
            if (min(np.linalg.norm(measured_shift),np.linalg.norm(orbit_shift))<=3*ARCSEC or
                    measured_shift@orbit_shift<=0 or np.linalg.norm(orbit_shift-measured_shift)>6*ARCSEC):
                continue
            for i in ix:
                matches[i][0] = "local_known"
    return matches


def apply(db, start, end, *, distant_hints=False, on_progress=None):
    """Screen one date range; never overwrite independently verified identifications."""
    from archive import np
    from orbit_fit import SITES
    from catalog_sources import job_progress
    import known_astrometry
    start, end = (date.fromisoformat(str(v)).isoformat() for v in (start,end))
    if start>end:
        raise ValueError("End date precedes start")
    measured = known_astrometry.screen(db,start,end)
    target = cache_path()
    bank = {}
    for path in (target.parent/"epochs").glob("????-??-??.npz"):
        bank[date.fromisoformat(path.stem)] = path
    if not target.is_file() and not bank:
        return {"available":measured["has_observation_index"],"screened":0,**measured}
    @lru_cache(maxsize=2)
    def load(path):
        with np.load(path,allow_pickle=False) as cache:
            el = cache["elements"]
            return cache["names"],el,np.unique(el[el[:,8]<=2,0])
    slots = db.execute("""SELECT DISTINCT night,obs_code FROM catalog_detections
                       WHERE night BETWEEN ? AND ? ORDER BY night,obs_code""",(start,end)).fetchall()
    counts = Counter(screened=0,local_known=0,near_known=0,unsupported_station=0,deferred=0,coarse_trees=0)
    nights = list(dict.fromkeys(row[0] for row in slots))
    for completed, night in enumerate(nights):
        job_progress(counts, phase="known_filter", current=completed, total=len(nights), unit="nights")
        if on_progress:
            on_progress(night, completed, len(nights), counts["screened"])
        groups = defaultdict(list)
        for det,trk,jd,ra,dec,station in db.execute("""SELECT det_id,tracklet_id,jd_utc,ra_deg,dec_deg,obs_code
                FROM catalog_detections WHERE night=? AND known_status NOT IN ('known','observed_known','retired_itf') ORDER BY jd_utc""",(night,)):
            if station in SITES:
                groups[station].append((det,trk,jd,ra,dec))
            else:
                counts["unsupported_station"] += 1
        if not groups:
            continue
        day = date.fromisoformat(night)
        options = [bank[d] for d in sorted(bank,key=lambda d:abs((d-day).days)) if abs((d-day).days)<=15]
        if target.is_file():
            options.append(target)
        for path in options:
            names,elements,epochs = load(path)
            if np.any(abs(epochs-(day.toordinal()+1721425.0))<=15.51) or distant_hints:
                break
        else:
            # An old two-body coincidence provides no current identity. Explicit recorded
            # same-exposure matches retain their own provenance and classification.
            with db:
                db.execute("""UPDATE catalog_detections SET known_status='epoch_deferred',known_object=NULL WHERE night=?
                              AND known_status IN ('unchecked','checked','near_known','local_known')
                              AND NOT EXISTS (SELECT 1 FROM known_observation_matches m
                                              WHERE m.det_id=catalog_detections.det_id)""",(night,))
            counts["deferred"] += sum(map(len,groups.values()))
            job_progress(counts)
            continue
        coarse = _coarse_tree(elements,min(v[0][2] for v in groups.values()),max(v[-1][2] for v in groups.values()))
        counts["coarse_trees"] += 1
        for station,rows in groups.items():
            matches = _night(rows,names,elements,station,coarse)
            with db:
                db.executemany("""UPDATE catalog_detections SET known_status=?,known_object=?
                               WHERE det_id=? AND known_status NOT IN ('known','observed_known','retired_itf')
                               AND NOT (?='checked' AND det_id IN (SELECT det_id FROM known_observation_matches))""",
                               ((s,obj,det,s) for s,obj,det in matches))
            counts["screened"] += len(matches)
            counts.update(status for status,_,_ in matches)
    job_progress(counts, phase="known_filter", current=len(nights), total=len(nights), unit="nights", force=True)
    return {"available":True,**counts,**measured}


def _import_known_observations(args):
    import known_astrometry
    import link_db
    with closing(link_db.connect()) as db:
        return known_astrometry.import_published(db,args.file)


def _filter_cli(args):
    import link_db
    with closing(link_db.connect()) as db:
        result = apply(db,args.start,args.end,distant_hints=args.distant_hints)
    if not result["available"]:
        raise ValueError("Run sync-mpcorb before filter-known")
    return result


def register_cli(parsers):
    from catalog_sources import run_job
    known = parsers.add_parser("import-known-observations",help="index a local file of published numbered MPC80 observations")
    known.add_argument("--file",type=Path,required=True)
    known.set_defaults(link_action=partial(run_job,"published",_import_known_observations))
    p = parsers.add_parser("sync-mpcorb", help="Cache elliptic MPCORB elements")
    p.add_argument("--file",type=Path,help="Local MPCORB.DAT or .gz")
    p.add_argument("--epoch-date",help="retain a separate epoch-matched historical snapshot (YYYY-MM-DD)")
    p.set_defaults(link_action=partial(run_job,"mpcorb",lambda args:sync(args.file,args.epoch_date)))
    p = parsers.add_parser("filter-known", help="Evaluate local two-body ephemeris hints")
    p.add_argument("--start",required=True)
    p.add_argument("--end",required=True)
    p.add_argument("--distant-hints",action="store_true",help="also calculate low-confidence two-body hints far from the elements' epoch")
    p.set_defaults(link_action=partial(run_job,"known_filter",_filter_cli))
