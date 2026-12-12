"""Local workbench operations for the cross-night catalog, search and review."""

import argparse
import os
import re
import subprocess
import sys
import uuid
from contextlib import closing
from pathlib import Path
from datetime import datetime, timezone

import link_db
import link_activity
import link_pipeline
import link_review
import store
from link_activity import tail_logs
from link_review import pause as pause_review


def _arguments(kind, settings):
    if not isinstance(settings, dict):
        raise ValueError("参数须为对象")
    def fields(required, optional=()):
        if set(required) - settings.keys() or settings.keys() - set(required) - set(optional):
            raise ValueError("任务参数缺失或含未知字段")

    def number(key, low, high, default=None):
        value = settings.get(key, default)
        if type(value) != int or not low <= value <= high:
            raise ValueError(f"{key} 应为 {low}–{high} 的整数")
        return str(value)

    def flag(key, default=False):
        val = settings.get(key, default)
        if type(val) != bool:
            raise ValueError(f"{key} 应为布尔值")
        return val

    def local_file():
        value = settings.get("file")
        if value in (None, ""):
            return []
        if not isinstance(value, str) or not Path(value).is_file():
            raise ValueError("本地星表文件不存在")
        return ["--file", str(Path(value).resolve())]

    if kind == "ingest-itf":
        fields(("start","end","stations"), ("file",))
        link_pipeline.configuration(settings["start"],settings["end"],"main-belt")
        if not re.fullmatch(r"[A-Z0-9]{3}(,[A-Z0-9]{3})*",settings["stations"]):
            raise ValueError("台站格式应为 F51 或 F51,F52")
        return [kind,"--start",settings["start"],"--end",settings["end"],"--stations",settings["stations"],*local_file()]
    if kind == "ingest-ps1":
        from catalog_sources import _bounds
        mode = settings.get("mode", "cone")
        if mode == "csv":
            fields(("file",), ("mode","workers"))
            path = local_file()
            if not path:
                raise ValueError("请选择 CasJobs CSV 文件")
            return [kind,*path,"--workers",number("workers",1,16,1)]
        if mode not in ("cone","grid"):
            raise ValueError("未知的 PS1 摄取模式")
        keys = ("ra","dec") if mode == "cone" else ("ecl_lon","ecl_lat")
        fields((*keys,"radius"), ("mode","workers"))
        radius = float(settings["radius"])
        if not 0 < radius <= .5:
            raise ValueError("锥半径应在 0–0.5 度之间")
        args = [kind,"--radius",str(radius),"--workers",number("workers",1,16,1)]
        if mode == "cone":
            ra, dec = float(settings["ra"]), float(settings["dec"])
            if not (0 <= ra < 360 and -90 <= dec <= 90):
                raise ValueError("天区坐标无效")
            return [*args,"--ra",str(ra),"--dec",str(dec)]
        for key, lo, hi in (("ecl_lon",0,360),("ecl_lat",-90,90)):
            if not isinstance(settings[key], str):
                raise ValueError("黄道范围应为 起点:终点")
            _bounds(settings[key], lo, hi)
            args.append("--" + key.replace("_","-") + "=" + settings[key])
        return args
    if kind == "sync-mpcorb":
        fields((), ("file","epoch_date"))
        args = [kind,*local_file()]
        if settings.get("epoch_date"):
            from datetime import date
            if not settings.get("file"):
                raise ValueError("历史历元需要对应日期的 MPCORB 文件")
            args.extend(("--epoch-date",date.fromisoformat(settings["epoch_date"]).isoformat()))
        return args
    if kind == "import-known-observations":
        fields(("file",))
        path = local_file()
        if not path:
            raise ValueError("请选择已发表 MPC80 天测文件")
        return [kind,*path]
    if kind=="recover-holds":
        fields(("source","name","workers"),("year_precovery",))
        return [kind,store.identifier(settings["source"]),store.identifier(settings["name"]),
                "--workers",number("workers",1,16),*(["--year-precovery"] if flag("year_precovery") else [])]
    if kind == "link-run":
        fields(("name","start","end","regime","workers"), ("min_nights","year_precovery","wide_pairs","ps1_pair_budget"))
        name = store.identifier(settings["name"])
        link_pipeline.configuration(settings["start"],settings["end"],settings["regime"])
        return [kind,name,"--start",settings["start"],"--end",settings["end"],"--regime",
                settings["regime"],"--workers",number("workers",1,16),
                *(["--min-nights",number("min_nights",2,3)] if "min_nights" in settings else []),
                *(["--ps1-pair-budget",number("ps1_pair_budget",0,2**31-1)] if "ps1_pair_budget" in settings else []),
                *(["--year-precovery"] if flag("year_precovery") else []),
                *(["--wide-pairs"] if flag("wide_pairs") else [])]
    if kind == "review-linkages":
        fields(("name","images_only","limit","sol_concurrency","downloads"),
               ("precheck_known","retry_only","gid","verify_only","resume","require_sb_ident"))
        name = store.identifier(settings["name"])
        args = [kind,name,"--limit",number("limit",1,100000),"--downloads",number("downloads",1,16),
                "--sol-concurrency",number("sol_concurrency",1,20),
                "--precheck-known" if flag("precheck_known",True) else "--no-precheck-known"]
        for key in ("images_only","retry_only","verify_only","resume","require_sb_ident"):
            if flag(key):
                args.append("--" + key.replace("_","-"))
        if "gid" in settings:
            args.extend(("--gid",store.identifier(settings["gid"])))
        elif settings.get("verify_only"):
            raise ValueError("请选择要重查的轨链")
        return args
    raise ValueError("无效的跨夜任务")


def jobs_dir():
    return store.DATA / "link-jobs"


def _category(kind):
    if kind=="recover-holds":
        return "link-run"
    return "catalog" if kind.startswith(("ingest-","sync-","import-")) else kind


def _alive(category):
    try:
        with store.lock("link-job-"+category,timeout=0):
            return False
    except TimeoutError:
        return True


def jobs():
    rows = []
    for category in link_activity.CATEGORIES:
        path = jobs_dir() / (category + ".json")
        if not path.is_file():
            continue
        job = store.read_json(path)
        if job["status"] in ("running","queued"):
            age = datetime.now(timezone.utc) - datetime.fromisoformat(job["updated"])
            if (job["status"]=="running" or age.total_seconds()>30) and not _alive(path.stem):
                job.update(status="interrupted",error="任务进程已退出，可以重试")
        rows.append(job)
    return sorted(rows,key=lambda r:r["updated"],reverse=True)


def launch(kind,settings):
    args = _arguments(kind,settings)
    category = _category(kind)
    folder = jobs_dir()
    with store.lock("link-launch"):
        if any(_category(j["kind"])==category and j["status"] in ("queued","running") for j in jobs()):
            raise ValueError("同类任务正在运行")
        native_lock = {"link-run":"crossnight-runner", "review-linkages":"crossnight-review"}.get(category)
        if native_lock and _locked(native_lock):
            raise ValueError("同类命令行任务正在运行")
        folder.mkdir(exist_ok=True)
        token = uuid.uuid4().hex
        link_activity.begin(category,token)
        path = folder/(category+".json")
        job = {"token":token,"kind":kind,"args":args,"status":"queued","updated":store.now()}
        store.atomic_json(path,job)
        cmd = [sys.executable,"-u","-X","utf8",str(store.ROOT/"survey.py"),"link-job",category,token]
        try:
            link_activity.event(category, f"{kind} 已加入任务队列",task=token)
            with (folder/f"{category}-{token}.log").open("xb") as log:
                proc = subprocess.Popen(cmd,stdin=subprocess.DEVNULL,stdout=log,stderr=subprocess.STDOUT,
                                   cwd=store.ROOT,env=dict(os.environ,PANSTARRS_LOG_TASK=token),
                                   creationflags=subprocess.CREATE_NO_WINDOW if os.name=="nt" else 0)
            from threading import Thread
            Thread(target=proc.wait,daemon=True).start()
        except OSError as exc:
            store.atomic_json(path,dict(job,status="failed",error=str(exc)))
            raise
    return {"job":token,"status":"queued"}


def execute(category,token):
    import catalog_sources
    path = jobs_dir()/(store.identifier(category)+".json")
    with store.lock("link-job-"+category,timeout=0):
        job = store.read_json(path)
        if job["token"]!=token or job["status"]!="queued":
            raise ValueError("启动请求已过期")
        store.atomic_json(path,dict(job,status="running",updated=store.now()))
        try:
            parser = argparse.ArgumentParser()
            sub = parser.add_subparsers(required=True)
            catalog_sources.register_cli(sub)
            link_pipeline.register_cli(sub)
            args = parser.parse_args(job["args"])
            result = args.link_action(args)
        except BaseException as exc:
            store.atomic_json(path,dict(job,status="failed",error=str(exc)[:1000],updated=store.now()))
            link_activity.event(category, f"{job['kind']} · {exc}", "error",task=token)
            raise
        store.atomic_json(path,dict(job,status="complete",result=result,updated=store.now()))
        return result


def _locked(name):
    try:
        with store.lock(name,timeout=0):
            return False
    except TimeoutError:
        return True


def page(run=None,offset=0,credit_role="all",credit_status="all",status="all",sort="priority",
         *, include_usage=True, search="", preload=None):
    from known_filter import cache_path
    data = link_pipeline.status(run,offset,credit_role,credit_status,status,sort,search=search,preload=preload)
    data["has_control"] = (store.DATA/"linkages/control-shindo/control.json").is_file()
    cache = cache_path()
    data["has_mpcorb"] = cache.is_file()
    if data["has_mpcorb"]:
        from known_filter import cache_info
        from zipfile import BadZipFile
        try:
            meta = cache.stat()
            data["mpcorb"] = cache_info(cache, meta.st_size, meta.st_mtime_ns)
        except (OSError,BadZipFile,ValueError,EOFError,KeyError):
            data["mpcorb"] = {"error":"缓存无法读取，请重新同步 MPCORB"}
    data["jobs"] = jobs()
    if include_usage:
        import catalog_view
        count, size = catalog_view.usage(background=True)
        data["storage"] = dict(used=count, bytes=size, limit_bytes=store.LIMIT_BYTES)
    workers = [j for j in data["jobs"] if j["status"] in ("running","queued")]
    catalogs = [j for j in data["catalog_jobs"] if j["status"] == "running"]
    data["active_catalog_job"] = next(iter(catalogs), None)
    lp = jobs_dir()/"link-progress.json"
    current = store.read_json(lp) if lp.is_file() else {}
    linking = _locked("crossnight-runner")
    data["link_progress"] = current if linking or current.get("status") == "interrupted" else None
    for r in data["runs"]:
        if r["status"] == "running":
            if not linking or current and current["name"] != r["name"]:
                r.update(status="interrupted", error="可用原参数继续", active_windows=[])
                for w in r["window_states"]:
                    if w["state"] == "running":
                        w.update(state="pending", started_at=None)
            elif r["pause"]:
                r["status"] = "pausing"
        if r["session_start"]:
            finish = datetime.now(timezone.utc) if r["status"] in ("running","pausing") else datetime.fromisoformat(r["updated"])
            elapsed = (finish-datetime.fromisoformat(r["session_start"])).total_seconds()
            n = r["completed"]-r["session_baseline"]
            r["rate_per_min"] = n * 60 / elapsed if elapsed > 0 and n > 0 else None
            r["eta_seconds"] = (r["total"]-r["completed"])*elapsed/n if n and r["status"]=="running" else None
    data["active_windows"] = [dict(w,run=r["name"]) for r in data["runs"] for w in r["active_windows"]]
    progress = link_review.snapshot()
    reviewing = _locked("crossnight-review")
    if progress and progress["status"] in link_review.ACTIVE and not reviewing:
        progress.update(status="interrupted", inflight=[], eta_seconds=None)
        progress.setdefault("slots",{}).update(download_active=0,sol_active=0,verify_active=0)
    data["review_progress"] = progress
    categories = {_category(j["kind"]) for j in workers}
    data["active_job_count"] = (max(len(catalogs),int("catalog" in categories)) +
        int(linking or "link-run" in categories) + int(reviewing or "review-linkages" in categories))
    data["has_active_jobs"] = bool(data["active_job_count"])
    return data


def retry_failed(name, settings=None):
    options = dict(downloads=4, sol_concurrency=2, limit=100000, images_only=False, precheck_known=True, require_sb_ident=False)
    if settings is not None:
        if not isinstance(settings,dict) or settings.keys()-options.keys():
            raise ValueError("未知重试参数")
        options.update(settings)
    return launch("review-linkages", dict(options, name=name, retry_only=True))


def review_one(name, gid, action):
    if action not in ("review","verify","verify-strict"):
        raise ValueError("未知复核操作")
    with closing(link_db.connect()) as db:
        if not db.execute("SELECT 1 FROM run_links WHERE run=? AND linkage_id=?",
                          (store.identifier(name),store.identifier(gid))).fetchone():
            raise ValueError("该轨链不属于指定批次")
    return launch("review-linkages", dict(name=name,gid=gid,limit=1,downloads=4,sol_concurrency=1,
        images_only=False,precheck_known=False,verify_only=action!="review",require_sb_ident=action=="verify-strict"))


def detail(gid, *, preload=None):
    if gid == "control-shindo":
        import candidate_credit
        data = store.read_json(store.DATA/"linkages/control-shindo/control.json")
        return dict(data, credit=candidate_credit.legacy(None,data))
    with closing(link_db.connect()) as db:
        db.execute("BEGIN")
        item = link_db.linkage(db,gid,preload=preload)
        item["runs"] = [r[0] for r in db.execute("SELECT run FROM run_links WHERE linkage_id=? ORDER BY run", (gid,))]
        return item


def export_package(gid):
    from mpc_export import export
    result = export(store.identifier(gid))
    return {"download":"/linkage-package/"+gid+"/"+Path(result["path"]).name}
