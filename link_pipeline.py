"""Bounded cross-night searches over a frozen catalog selection, with resumable windows."""

import json
import os
from concurrent.futures import FIRST_COMPLETED, ProcessPoolExecutor, ThreadPoolExecutor, wait
from contextlib import closing
from datetime import date, timedelta
from itertools import islice

import link_activity
import link_db
import store
from link_review import batch as review_batch


REGIMES = ("main-belt", "near-earth", "outer")


def configuration(start, end, regime, year_precovery=False, min_nights=3):
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if first > last or first.isoformat() != start or last.isoformat() != end or regime not in REGIMES:
        raise ValueError("请填写有效的起止日期和轨道范围")
    if type(min_nights) != int or min_nights not in (2, 3):
        raise ValueError("入审门槛为 2 或 3 个独立夜晚")
    return dict(start=start, end=end, regime=regime, year_precovery=bool(year_precovery), min_nights=min_nights)


def windows(config):
    first, last = (date.fromisoformat(config[k]) for k in ("start", "end"))
    width, step = (90, 30) if config["regime"] == "outer" else (21, 7)
    while first <= last:
        finish = min(last, first + timedelta(days=width-1))
        yield first.isoformat(), finish.isoformat()
        if finish == last:
            break
        first += timedelta(days=step)


def _initialize(db, name, config, known=None):
    from orbit_fit import SITES
    row = db.execute("SELECT config FROM link_runs WHERE name=?", (name,)).fetchone()
    if row:
        previous = json.loads(row[0])
        previous.setdefault("min_nights", 2)
        previous.setdefault("wide_pairs", True)
        previous.setdefault("ps1_pair_budget", 0)
        if previous != config:
            raise ValueError("此批次已绑定其他参数，请沿用原参数或使用新批次名")
        return
    pad = timedelta(days=425 if config["year_precovery"] else 60)
    lo = (date.fromisoformat(config["start"]) - pad).isoformat()
    hi = (date.fromisoformat(config["end"]) + pad).isoformat()
    with db:
        db.execute("INSERT INTO link_runs(name,config,status,updated) VALUES(?,?,?,?)",
                   (name, link_db.encode(config), "starting", store.now()))
        sites = ",".join("?" for _ in SITES)
        db.execute(f"""INSERT INTO run_inputs(run,night,det_id,initial_status)
            SELECT ?,night,det_id,known_status FROM catalog_detections WHERE night BETWEEN ? AND ?
            AND obs_code IN ({sites}) AND known_status NOT IN ('known','local_known','observed_known','retired_itf')""",
            (name,lo,hi,*SITES))
        dates = (config["start"],config["end"])
        seed_count = db.execute("SELECT count(*) FROM run_inputs WHERE run=? AND night BETWEEN ? AND ?",
                                (name,*dates)).fetchone()[0]
        imported = db.execute("SELECT count(*) FROM catalog_detections WHERE night BETWEEN ? AND ? AND known_status!='retired_itf'",
                              dates).fetchone()[0]
        if not imported:
            raise ValueError("所选日期内没有可链接的星表观测，请先导入或调整日期")
        unsupported = dict(db.execute(f"""SELECT obs_code,count(*) FROM catalog_detections WHERE night BETWEEN ? AND ?
            AND obs_code NOT IN ({sites}) GROUP BY obs_code""", (*dates,*SITES)))
        db.execute("UPDATE link_runs SET selection=? WHERE name=?",
                   (link_db.encode(dict(imported_points=imported,seed_points=seed_count,unsupported=unsupported,known_filter=known)),name))
        db.executemany("INSERT INTO link_windows(run,first,last) VALUES(?,?,?)",
                       ((name, first, last) for first,last in windows(config)))
        if config.get("seed_run"):
            db.execute("""CREATE TABLE IF NOT EXISTS link_seed_inputs(
                run TEXT NOT NULL REFERENCES link_runs(name), first_night TEXT NOT NULL,
                linkage_id TEXT NOT NULL REFERENCES linkages(linkage_id), PRIMARY KEY(run,first_night,linkage_id))""")
            db.execute("""INSERT INTO link_seed_inputs SELECT ?,json_extract(l.orbit_result,'$.epochs[0].night'),l.linkage_id
                FROM linkages l JOIN run_links m USING(linkage_id) WHERE m.run=? AND l.n_nights=2
                AND l.status NOT IN ('known_match','rejected','mixed_known','pixel_vetoed')
                AND NOT EXISTS (SELECT 1 FROM json_each(l.orbit_result,'$.epochs') e WHERE NOT EXISTS
                    (SELECT 1 FROM run_inputs i WHERE i.run=? AND i.night=json_extract(e.value,'$.night')
                     AND i.det_id=json_extract(e.value,'$.det_id')))""",(name,config['seed_run'],name))
            if not db.execute("SELECT 1 FROM link_seed_inputs WHERE run=? LIMIT 1",(name,)).fetchone():
                raise ValueError("源批次没有可由当前星表继续补点的两晚种子")


def _recovery_nights(db, name, first, last, annual, *, inside=False):
    from orbit_fit import SITES
    start, end = date.fromisoformat(first), date.fromisoformat(last)
    nights = {}
    for shift in ([0,-365,365] if annual else [0]):
        lo, hi = start + timedelta(days=shift-60), end + timedelta(days=shift+60)
        sql = """SELECT i.night,d.obs_code,min(d.jd_utc),max(d.jd_utc)
                FROM run_inputs i JOIN catalog_detections d ON i.det_id=d.det_id
                WHERE i.run=? AND i.night BETWEEN ? AND ?"""
        args = [name,lo.isoformat(),hi.isoformat()]
        if not inside:
            sql += " AND i.night NOT BETWEEN ? AND ?"
            args.extend((first,last))
        for r in db.execute(sql+" GROUP BY i.night,d.obs_code",args):
            night, station, t0, t1 = r
            if station in SITES:
                nights[night,station] = (t0,t1)
    return nights


def _extensions(db, name, fit, nights, warnings):
    """Use a spherical cap around the sampled topocentric path, including RA wrap and poles."""
    import orbit_fit as orbit
    import numpy as np
    if not nights:
        return
    dates = [t for t0,t1 in nights.values() for t in (t0,(t0+t1)/2,t1)]
    stations = [s for _,s in nights for _ in range(3)]
    try:
        times, sites, _ = orbit.geometry(dates,stations)
        model = fit["orbit"]
        rays = orbit.sightlines(model["state_vec"],model["epoch_jd_tdb"],times,sites).reshape(-1,3,3)
    except (ValueError,OverflowError,FloatingPointError) as error:
        if len(nights)==1:
            night,station=next(iter(nights))
            warnings.append({"night":night,"station":station,"reason":str(error)})
        else:
            entries = list(nights.items())
            mid = len(entries)//2
            for half in (entries[:mid],entries[mid:]):
                yield from _extensions(db,name,fit,dict(half),warnings)
        return
    for (night,station), path in zip(nights,rays):
        if not np.isfinite(path).all():
            warnings.append({"night":night,"station":station,"reason":"orbit_propagation_failed"})
            continue
        center = path[1]
        ra = float(np.degrees(np.arctan2(center[1],center[0])) % 360)
        dec = float(np.degrees(np.arcsin(np.clip(center[2],-1,1))))
        arcs = 2*np.arcsin(np.clip(np.linalg.norm(np.diff(path,axis=0),axis=1)/2,0,1))
        radius = 0.1 + float(np.degrees(arcs.sum()))
        sql = """SELECT d.*,i.initial_status FROM catalog_detections d JOIN run_inputs i
                 ON i.run=? AND i.night=d.night AND i.det_id=d.det_id
                 WHERE d.night=? AND d.obs_code=? AND d.dec_deg BETWEEN ? AND ?"""
        args = [name,night,station,dec-radius,dec+radius]
        if abs(dec)+radius < 90:
            dra = float(np.degrees(np.arcsin(np.clip(np.sin(np.radians(radius))/np.cos(np.radians(dec)),0,1))))
            lo, hi = (ra-dra)%360,(ra+dra)%360
            sql += " AND d.ra_deg BETWEEN ? AND ?" if lo<=hi else " AND (d.ra_deg>=? OR d.ra_deg<=?)"
            args.extend((lo,hi))
        for point in db.execute(sql,args):
            yield dict(point,known_status=point["initial_status"])


def _search_window(name, interval, config, log_task=None):
    from time import monotonic
    from link_engine import precover, search
    started = monotonic()
    first, last = interval
    with closing(link_db.connect()) as db:
        with db:
            db.execute("UPDATE link_windows SET state='running',started_at=? WHERE run=? AND first=?",
                       (store.now(), name, first))
        link_activity.event("link-run", f"{name} · 正在计算窗口 {first} 至 {last}",task=log_task)
        def log_tracks(tracks):
            with db:
                db.executemany("INSERT OR IGNORE INTO run_tracklets VALUES(?,?)",
                               ((name,link_db.encode(sorted(ids))) for ids in tracks))
                db.executemany("INSERT OR IGNORE INTO run_tracklet_points VALUES(?,?)",
                               ((name,k) for ids in tracks for k in ids))
        seed_run = config.get("seed_run")
        stats = {"ps1_pair_fits":0,"ps1_pairs_skipped":0}
        if seed_run:
            step = 30 if config["regime"]=="outer" else 7
            boundary = last if last==config["end"] else (date.fromisoformat(first)+timedelta(days=step-1)).isoformat()
            seeds = db.execute("""SELECT s.linkage_id,l.orbit_result FROM link_seed_inputs s JOIN linkages l
                    USING(linkage_id) WHERE s.run=? AND s.first_night BETWEEN ? AND ?""",(name,first,boundary))
            fits = ((row[0],json.loads(row[1])) for row in seeds)
        else:
            rows = db.execute("""SELECT d.*,i.initial_status FROM run_inputs i JOIN catalog_detections d USING(det_id)
                WHERE i.run=? AND i.night BETWEEN ? AND ? ORDER BY d.jd_utc,d.det_id""", (name,first,last))
            measured = [dict(p,known_status=p["initial_status"]) for p in rows]
            fits = ((None,fit) for fit in search(measured,config["regime"],on_tracklets=log_tracks,
                    wide_pairs=config["wide_pairs"],ps1_pair_budget=config["ps1_pair_budget"],stats=stats))
        nights = None
        for seed_id,fit in fits:
            if nights is None:
                nights = _recovery_nights(db,name,first,last,config["year_precovery"],inside=bool(seed_run))
            warnings = []
            extra = list(_extensions(db,name,fit,nights,warnings))
            result = precover(fit, extra) if extra else fit
            if warnings:
                result["recovery_warnings"] = warnings
            if seed_id:
                result["seed_linkage"] = seed_id
            with db:
                link_db.save_fit(db,name,result,min_nights=config["min_nights"])
        with db:
            db.execute("""UPDATE link_windows SET done=1,state='done',elapsed_s=?,ps1_pair_fits=?,ps1_pairs_skipped=?
                          WHERE run=? AND first=?""",
                       (monotonic()-started,stats["ps1_pair_fits"],stats["ps1_pairs_skipped"],name,first))
            db.execute("UPDATE link_runs SET updated=? WHERE name=?", (store.now(),name))
        note = (f" · PS1 两夜定轨 {stats['ps1_pair_fits']}，预算跳过 {stats['ps1_pairs_skipped']}"
                if stats["ps1_pair_fits"] else "")
        link_activity.event("link-run", f"{name} · 窗口 {first} 至 {last} 完成 · {monotonic()-started:.1f} 秒"+note,task=log_task)


def _worker_data(directory):
    store.DATA = directory
    for key in ("OPENBLAS_NUM_THREADS","MKL_NUM_THREADS","OMP_NUM_THREADS"):
        os.environ.setdefault(key,"1")


def run(name, start, end, regime="main-belt", workers=1, year_precovery=False, min_nights=None,
        *, wide_pairs=None, seed_run=None, ps1_pair_budget=None):
    from link_engine import DEFAULT_PS1_PAIR_BUDGET
    from known_filter import apply
    name = store.identifier(name)
    if type(workers) != int or not 1 <= workers <= 16:
        raise ValueError("链接并发范围为 1–16")
    with store.lock("crossnight-runner", timeout=0), closing(link_db.connect()) as db:
        old = db.execute("SELECT config FROM link_runs WHERE name=?", (name,)).fetchone()
        if min_nights is None:
            min_nights = json.loads(old[0]).get("min_nights", 2) if old else 3
        config = configuration(start,end,regime,year_precovery,min_nights)
        saved = json.loads(old[0]) if old else {}
        if ps1_pair_budget is None:
            ps1_pair_budget = saved.get("ps1_pair_budget",0) if old else DEFAULT_PS1_PAIR_BUDGET
        if type(ps1_pair_budget) is not int or ps1_pair_budget < 0:
            raise ValueError("PS1 两夜种子定轨上限应为非负整数，0 表示不限")
        config["ps1_pair_budget"] = ps1_pair_budget
        config["wide_pairs"] = saved.get("wide_pairs",bool(old)) if wide_pairs is None else bool(wide_pairs)
        if seed_run or saved.get("seed_run"):
            config["seed_run"] = store.identifier(seed_run or saved["seed_run"])
        with db:
            db.execute("UPDATE link_windows SET state='pending',started_at=NULL WHERE done=0 AND state='running'")
            db.execute("UPDATE link_runs SET status='interrupted' WHERE status='running'")
        progress = link_activity.directory() / "link-progress.json"
        session = dict(name=name, pid=os.getpid(), started_at=store.now())
        store.atomic_json(progress, dict(session, status="preparing"))
        log_task = link_activity.begin("link-run")
        link_activity.event("link-run", f"{name} · 准备星表快筛与窗口",task=log_task)
        from time import monotonic
        last_report = 0
        def filter_progress(night, completed, total, screened):
            nonlocal last_report
            stamp = monotonic()
            if stamp-last_report >= 1.5:
                last_report = stamp
                store.atomic_json(progress,dict(session,status="preparing",phase="known_filter",night=night,
                                                current=completed,total=total,screened=screened))
        try:
            known = apply(db,start,end,on_progress=filter_progress) if not old else None
            _initialize(db,name,config,known)
            with db:
                db.execute("""UPDATE link_runs SET pause=0,status='running',error=NULL,updated=?,session_start=?,
                    session_baseline=(SELECT count(*) FROM link_windows WHERE run=? AND done=1) WHERE name=?""",
                    (store.now(), store.now(), name, name))
            store.atomic_json(progress, dict(session, status="running"))
            remaining = iter(tuple(r) for r in db.execute(
                "SELECT first,last FROM link_windows WHERE run=? AND done=0 ORDER BY first", (name,)).fetchall())
            state = "complete"
            executor = (ThreadPoolExecutor(1) if workers == 1 else
                        ProcessPoolExecutor(workers, initializer=_worker_data, initargs=(store.DATA,)))
            with executor as pool:
                active = set()
                while True:
                    paused = db.execute("SELECT pause FROM link_runs WHERE name=?", (name,)).fetchone()[0]
                    if not paused:
                        for interval in islice(remaining, workers-len(active)):
                            active.add(pool.submit(_search_window, name, interval, config, log_task))
                    if not active:
                        if paused and next(remaining, None) is not None:
                            state = "paused"
                        break
                    finished, active = wait(active, return_when=FIRST_COMPLETED)
                    for future in finished:
                        future.result()
        except BaseException as exc:
            with db:
                db.execute("UPDATE link_windows SET state='pending',started_at=NULL WHERE run=? AND done=0", (name,))
                db.execute("UPDATE link_runs SET status='interrupted',error=?,updated=? WHERE name=? AND status='running'",
                           (str(exc)[:1000],store.now(),name))
            store.atomic_json(progress, dict(session, status="interrupted", error=str(exc)[:1000]))
            link_activity.event("link-run", f"{name} · {exc}", "error",task=log_task)
            raise
        with db:
            db.execute("UPDATE link_runs SET status=?,updated=? WHERE name=?", (state,store.now(),name))
        store.atomic_json(progress, dict(session, status=state))
        link_activity.event("link-run", f"{name} · " + ("已暂停" if state == "paused" else "窗口处理完成"),task=log_task)
        counts = db.execute("""SELECT count(*),coalesce(sum(l.n_nights<?),0) FROM run_links m
                               JOIN linkages l USING(linkage_id) WHERE m.run=?""",(min_nights,name)).fetchone()
        return dict(name=name,status=state,linkages=counts[0]-counts[1],held=counts[1])


def pause(name):
    with closing(link_db.connect()) as db, db:
        if not db.execute("UPDATE link_runs SET pause=1 WHERE name=? AND status='running'",
                          (store.identifier(name),)).rowcount:
            raise ValueError("指定的跨夜任务未在运行")
    return {"name":name,"status":"pausing"}


def recover_holds(source,name,workers=1,annual=False):
    source,name = store.identifier(source),store.identifier(name)
    if source==name:
        raise ValueError("补点任务需要新的批次名，以保留原有冻结清单")
    with closing(link_db.connect()) as db:
        row = db.execute("SELECT config,status FROM link_runs WHERE name=?",(source,)).fetchone()
    if not row:
        raise ValueError("找不到源批次")
    config = json.loads(row["config"])
    return run(name,config["start"],config["end"],config["regime"],workers,annual,3,seed_run=source)


def register_cli(sub):
    p = sub.add_parser("link-run",help="search or resume a cross-night catalog run")
    p.add_argument("name")
    p.add_argument("--start",required=True)
    p.add_argument("--end",required=True)
    p.add_argument("--regime", choices=REGIMES,default="main-belt")
    p.add_argument("--workers",type=int,default=1)
    p.add_argument("--year-precovery",action="store_true",help="also search near +/-1 year")
    p.add_argument("--min-nights",type=int,choices=(2,3),help="minimum measured nights after precovery (new runs: 3)")
    p.add_argument("--wide-pairs",action="store_true",default=None,help="use the full 6 h / 300 arcsec per hour anonymous search")
    p.add_argument("--ps1-pair-budget",type=int,help="per-window PS1 two-night seed fit limit (new runs: 1000, 0: unlimited)")
    p.set_defaults(link_action=lambda a:run(a.name,a.start,a.end,a.regime,a.workers,a.year_precovery,a.min_nights,
                                           wide_pairs=a.wide_pairs,ps1_pair_budget=a.ps1_pair_budget))
    p = sub.add_parser("recover-holds",help="retry the saved two-night seeds against a fresh catalog snapshot")
    p.add_argument("source")
    p.add_argument("name")
    p.add_argument("--workers",type=int,default=1)
    p.add_argument("--year-precovery",action="store_true")
    p.set_defaults(link_action=lambda a:recover_holds(a.source,a.name,a.workers,a.year_precovery))
    p = sub.add_parser("link-pause",help="pause after in-flight windows")
    p.add_argument("name")
    p.set_defaults(link_action=lambda a:pause(a.name))
    p = sub.add_parser("link-status",help="catalog counts, runs and linkage page")
    p.add_argument("--run")
    p.add_argument("--offset",type=int,default=0)
    p.set_defaults(link_action=lambda a:status(a.run,a.offset))
    p = sub.add_parser("review-linkages",help="fetch images, review and verify multi-night linkages")
    p.add_argument("name")
    p.add_argument("--downloads",type=int,default=4)
    p.add_argument("--sol-concurrency",type=int,default=2)
    p.add_argument("--limit",type=int)
    p.add_argument("--images-only",action="store_true")
    p.add_argument("--auto-deep-verify",action="store_true",default=True)
    p.add_argument("--no-deep-verify",action="store_false",dest="auto_deep_verify")
    p.add_argument("--precheck-known", action="store_true", default=True)
    p.add_argument("--no-precheck-known", action="store_false", dest="precheck_known")
    p.add_argument("--retry-only", action="store_true")
    p.add_argument("--gid", help="review a single member of this run")
    p.add_argument("--verify-only", action="store_true", help="refresh ephemerides for a single linkage")
    p.add_argument("--require-sb-ident", action="store_true", help="require complete SB-Ident coverage and continue saved partitions")
    p.add_argument("--resume", action="store_true", help="continue this run's frozen review selection")
    p.set_defaults(link_action=lambda a:review_batch(a.name,a.downloads,a.sol_concurrency,
        a.images_only,a.auto_deep_verify,a.limit,a.precheck_known,a.retry_only,a.gid,a.verify_only,a.resume,a.require_sb_ident))


def status(run=None, offset=0, credit_role="all", credit_status="all", status="all", sort="priority",
           *, search="", preload=None):
    from catalog_sources import recent_jobs
    with closing(link_db.connect()) as db:
        # Only the short-lived viewer connection sorts deep pages in memory.
        db.execute("PRAGMA temp_store=MEMORY")
        result = link_db.overview(db,run=run,offset=offset,credit_role=credit_role,credit_status=credit_status,
                                  status=status,sort=sort,search=search,preload=preload)
        result["catalog_jobs"] = recent_jobs(db)
        return result
