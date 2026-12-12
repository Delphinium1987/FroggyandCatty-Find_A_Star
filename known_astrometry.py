"""Match historical measurements at their recorded site and epoch, independently of orbit propagation."""

import hashlib
import json
import math
from pathlib import Path

import store


def _tables(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS historical_astrometry(
        source TEXT NOT NULL, record TEXT NOT NULL, object_key TEXT NOT NULL, designation TEXT NOT NULL,
        station TEXT NOT NULL,jd REAL NOT NULL,ra REAL NOT NULL,dec REAL NOT NULL,reference TEXT NOT NULL,
        PRIMARY KEY(source,record));
    CREATE INDEX IF NOT EXISTS historical_station_time ON historical_astrometry(station,jd);
    CREATE TABLE IF NOT EXISTS known_group_versions(gid TEXT PRIMARY KEY,mtime INTEGER,size INTEGER);
    CREATE TABLE IF NOT EXISTS known_observation_matches(det_id TEXT PRIMARY KEY,evidence TEXT NOT NULL);
    """)


def _permanent(packed):
    from credit_mpc import PACKED_DIGITS
    if packed.isdigit():
        return int(packed)
    if packed.startswith("~") and all(c in PACKED_DIGITS for c in packed[1:]):
        value=0
        for c in packed[1:]:
            value=value*62+PACKED_DIGITS.index(c)
        return 620000+value
    if packed[:1] in PACKED_DIGITS[10:] and packed[1:].isdigit():
        return PACKED_DIGITS.index(packed[0])*10000+int(packed[1:])
    return None


def import_published(db,path):
    """Only numbered published MPC80 observations have a usable identity in this importer."""
    import catalog_sources as cats
    path=Path(path)
    _tables(db)
    read=selected=0
    db.execute("DROP TABLE IF EXISTS temp.published_stage")
    db.execute("CREATE TEMP TABLE published_stage AS SELECT * FROM historical_astrometry LIMIT 0")
    with db, cats.tracked_stream(path) as (stream, progress):
        for chunk in cats.batched(stream,4096):
            inserts=[]
            for line in chunk:
                read+=1
                if len(line.rstrip("\r\n"))!=80:
                    continue
                number=_permanent(line[:5])
                if not number:
                    continue
                p=cats.itf_point(line)
                if p is None:
                    continue
                raw=line.rstrip("\r\n")
                inserts.append(("mpc80",hashlib.sha256(raw.encode("ascii")).hexdigest(),f"num:{number}",
                                str(number),p[3],p[5],p[6],p[7],raw))
            selected+=len(inserts)
            db.executemany("INSERT INTO temp.published_stage VALUES(?,?,?,?,?,?,?,?,?)",inserts)
            progress({"read":read,"selected":selected})
        if not selected:
            raise ValueError("文件中没有可识别永久编号的已发表地面光学 MPC80 观测")
        progress({"read":read,"selected":selected},"publishing")
        db.execute("INSERT OR IGNORE INTO historical_astrometry SELECT * FROM temp.published_stage")
        added=db.execute("SELECT changes()").fetchone()[0]
        db.execute("DROP TABLE temp.published_stage")
    return {"read":read,"selected":selected,"added":added,"origin":str(path)}


def _legacy_index(db):
    from verification import _parse_designation
    versions={r[0]:(r[1],r[2]) for r in db.execute("SELECT * FROM known_group_versions")}
    marked={p.name for p in (store.DATA/"observation-index").glob("ps1-*")}
    with db:
        for gid in versions.keys()-marked:
            db.execute("DELETE FROM historical_astrometry WHERE source=?",(gid,))
            db.execute("DELETE FROM known_group_versions WHERE gid=?",(gid,))
        for gid in marked:
            manifest=store.directory(gid)/"group.json"
            try:
                stat=manifest.stat()
                stamp=(stat.st_mtime_ns,stat.st_size)
                if versions.get(gid)==stamp:
                    continue
                g=store.read_json(manifest)
            except FileNotFoundError:
                continue
            db.execute("DELETE FROM historical_astrometry WHERE source=?",(gid,))
            inserts=[]
            for c in (*g.get("candidates",[]),*g.get("supplemental_candidates",[])):
                if (g.get("field_role")=="control" or c.get("status")!="known_match" or c.get("collection")=="none"
                        or (c.get("follow_up") or {}).get("status")=="rejected_artifact"):
                    continue
                matches={v["matched_object"] for k in ("verification","deep_verification")
                         if (v:=c.get(k)) and v.get("status")=="known_match" and v.get("matched_object")}
                objects={_parse_designation(m)["key"] for m in matches}
                if len(objects)!=1:
                    continue
                for p in c.get("observations",[]):
                    if not p.get("frame_id") or any(not isinstance(p.get(k),(float,int)) or not math.isfinite(p[k])
                                                    for k in ("jd_utc","ra","dec")):
                        continue
                    ref=f"{c['id']}/{p['frame_id']}"
                    inserts.append((gid,ref,next(iter(objects)),sorted(matches)[0],p.get('obs_code','F51'),
                                    p["jd_utc"],p["ra"],p["dec"],gid+'/'+ref))
            db.executemany("INSERT INTO historical_astrometry VALUES(?,?,?,?,?,?,?,?,?)",inserts)
            db.execute("INSERT OR REPLACE INTO known_group_versions VALUES(?,?,?)",(gid,*stamp))


def screen(db,start,end):
    from archive import np
    from orbit_fit import direction,ARCSEC
    from scipy.spatial import cKDTree
    _tables(db)
    _legacy_index(db)
    total_near=total_known=0
    # Keep memory proportional to a single station-night even for long files.
    scopes=db.execute("""SELECT night,obs_code,min(jd_utc),max(jd_utc) FROM catalog_detections
        WHERE night BETWEEN ? AND ? AND known_status NOT IN ('known','retired_itf') GROUP BY night,obs_code""",(start,end)).fetchall()
    with db:
        db.execute("""UPDATE catalog_detections SET known_status='unchecked',known_object=NULL WHERE night BETWEEN ? AND ?
                      AND known_status IN ('observed_known','near_known')
                      AND det_id IN (SELECT det_id FROM known_observation_matches)""",(start,end))
        db.execute("""DELETE FROM known_observation_matches WHERE det_id IN (SELECT det_id FROM catalog_detections
                      WHERE night BETWEEN ? AND ?)""",(start,end))
        for night,station,first,last in scopes:
            refs=db.execute("""SELECT source,record,object_key,designation,jd,ra,dec,reference FROM historical_astrometry
                            WHERE station=? AND jd BETWEEN ? AND ?""",(station,first-2/86400,last+2/86400)).fetchall()
            if not refs:
                continue
            def features(ra,dec,jd):
                return np.column_stack((direction(ra,dec)*ARCSEC,(np.asarray(jd)-first)*86400*1.5))
            ref_pos=features([r[5] for r in refs],[r[6] for r in refs],[r[4] for r in refs])
            tree=cKDTree(ref_pos)
            rows=db.execute("""SELECT det_id,jd_utc,ra_deg,dec_deg FROM catalog_detections WHERE night=? AND obs_code=?
                            AND known_status NOT IN ('known','retired_itf') ORDER BY jd_utc""",(night,station)).fetchall()
            if not rows:
                continue
            pos=features([r[2] for r in rows],[r[3] for r in rows],[r[1] for r in rows])
            groups={}
            for i,near in enumerate(tree.query_ball_point(pos,math.sqrt(18))):
                close=[]
                for ix in near:
                    sep=float(np.linalg.norm(pos[i,:3]-ref_pos[ix,:3]))
                    dt=abs(rows[i][1]-refs[ix][4])*86400
                    if sep<=3 and dt<=2:
                        close.append((sep,dt,ix))
                identities={refs[ix][2] for _,_,ix in close}
                if len(identities)!=1:
                    continue
                sep,dt,ix=min(close,key=lambda v:(refs[v[2]][0]!="mpc80",v[0],v[1]))
                ref=refs[ix]
                groups.setdefault(ref[2],[]).append((i,ix,dict(source=ref[0],reference=ref[7],designation=ref[3],
                                                               separation_arcsec=round(sep,4),time_error_s=round(dt,4))))
            for matched in groups.values():
                # Use one independent catalog epoch per measurement. Ambiguous same-exposure aliases stay hints.
                ids=[i for i,_,_ in matched]
                times=[rows[i][1] for i in ids]
                distinct=len(times)>=3 and min(np.diff(times))*86400>2 and (times[-1]-times[0])*1440>=10
                motion=pos[ids[-1],:3]-pos[ids[0],:3]
                reference_motion=ref_pos[matched[-1][1],:3]-ref_pos[matched[0][1],:3]
                track=(distinct and max(m["separation_arcsec"] for _,_,m in matched)<=1
                       and min(np.linalg.norm(motion),np.linalg.norm(reference_motion))>3
                       and motion@reference_motion>0 and np.linalg.norm(motion-reference_motion)<=2)
                for i,ix,receipt in matched:
                    det=rows[i][0]
                    # Even a very close single point stays available for linking and forced recovery.
                    state="observed_known" if track else "near_known"
                    db.execute("INSERT OR REPLACE INTO known_observation_matches VALUES(?,?)",
                               (det,json.dumps(receipt,ensure_ascii=False,allow_nan=False)))
                    db.execute("UPDATE catalog_detections SET known_status=?,known_object=? WHERE det_id=?",
                               (state,refs[ix][3],det))
                    total_known+=int(track)
                    total_near+=int(not track)
    return dict(observed_known=total_known,observation_hints=total_near,
                has_observation_index=bool(db.execute("SELECT 1 FROM historical_astrometry LIMIT 1").fetchone()))
