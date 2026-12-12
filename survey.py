"""Local Codex-controlled Pan-STARRS survey console."""

import argparse
import json
import os
import re
import socket
import sqlite3
import subprocess
import sys
import webbrowser
from datetime import date, datetime, timezone
from functools import partial
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Lock, Thread
from urllib.parse import parse_qs, urlsplit
from urllib.request import urlopen

import review
import screening
import store
import transfers
import sol_traffic

CROSS_NIGHT_VERSION = 6


def options(args):
    if not (0 <= args.ra < 360 and -90 <= args.dec <= 90):
        raise ValueError("Coordinates must be decimal degrees in the ICRS range")
    if not re.fullmatch(r"[grizy]{1,5}", args.filters) or len(set(args.filters)) != len(args.filters):
        raise ValueError("filters must be distinct PS1 grizy bands")
    if not 3 <= args.frames <= 8 or not 64 <= args.size <= 1024 or not 0 < args.hours <= 8:
        raise ValueError("Use 3–8 frames, 64–1024 pixels, and a window up to 8 hours")
    for value in (args.start, args.end):
        if value and date.fromisoformat(value).isoformat() != value:
            raise ValueError("Use YYYY-MM-DD dates")
    if args.start and args.end and args.start > args.end:
        raise ValueError("End date precedes start date")
    return {k: getattr(args, k) for k in ("filters", "frames", "size", "hours", "start", "end")}


def discover(ra, dec, opt):
    from archive import discover as query
    items = query(ra, dec, filters=opt["filters"], min_frames=3,
                  max_frames=opt["frames"], max_hours=opt["hours"])
    return [s for s in items if (not opt["start"] or s["night"] >= opt["start"])
            and (not opt["end"] or s["night"] <= opt["end"])]


def compact(g):
    return {k: g.get(k) for k in ("id", "label", "ra", "dec", "night", "field_role", "reviewed",
                                    "released")} | {"exposures": len(g["frames"]),
                                                    "candidates": len(g["candidates"])}


def plan_file(name):
    return store.DATA / "plans" / (store.identifier(name) + ".json")


def create_plan(a):
    opt = options(a)
    step = a.step if a.step is not None else a.size * 0.25 / 60 * 0.9
    tiles = store.sky_grid(a.ra, a.dec, a.rows, a.cols, step)
    path = plan_file(a.name)
    with store.lock("plan-" + a.name):
        if path.exists():
            raise ValueError("Plan already exists, use next or choose another name")
        state = {"name": a.name, "options": opt, "tiles": tiles, "cursor": 0, "queue": [],
                 "completed": [], "skipped": [], "step_arcmin": step}
        store.atomic_json(path, state)
    return {"plan": a.name, "tiles": len(tiles), "step_arcmin": step, "options": opt}


def advance(name, max_tiles):
    from archive import EmptyFrameError

    if not 1 <= max_tiles <= 50:
        raise ValueError("Use a tile scan budget from 1 to 50")
    path = plan_file(name)
    with store.lock("plan-" + name):
        state = store.read_json(path)
        scanned = 0
        while True:
            if not state["queue"]:
                if state["cursor"] == len(state["tiles"]) or scanned >= max_tiles:
                    return {"plan": name, "finished": state["cursor"] == len(state["tiles"]),
                            "tiles_scanned_total": state["cursor"],
                            "groups_downloaded": len(state["completed"]), "skipped": len(state["skipped"])}
                ra, dec = state["tiles"][state["cursor"]]
                found = discover(ra, dec, state["options"])
                state["queue"] = found
                state["cursor"] += 1
                scanned += 1
                if not found:
                    state["skipped"].append({"ra": ra, "dec": dec, "reason": "no qualifying sequences"})
                store.atomic_json(path, state)
                continue
            sequence = state["queue"][0]
            try:
                import tracking
                if (store.DATA / "search-ledger.sqlite3").exists():
                    item = tracking.acquire(sequence, state["options"]["size"], "manual-plan-" + name)
                else:
                    item = store.acquire(sequence, state["options"]["size"])
            except (EmptyFrameError, tracking.AlreadySearched) as error:
                state["skipped"].append({"sequence": sequence["id"], "ra": sequence["ra"],
                                         "dec": sequence["dec"], "reason": str(error)})
                state["queue"].pop(0)
                store.atomic_json(path, state)
                continue
            state["completed"].append(item["id"])
            state["queue"].pop(0)
            store.atomic_json(path, state)
            return {"plan": name, "group": compact(item), "queued_here": len(state["queue"])}


class ViewerServer(ThreadingHTTPServer):
    allow_reuse_address = os.name != "nt"

    def server_bind(self):
        if os.name == "nt":
            # SO_REUSEADDR on Windows can hand requests to an older workbench on the same port.
            self.socket.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
        super().server_bind()

    def __init__(self, address):
        from link_preload import LinkagePreload
        self.linkage_preload = LinkagePreload()
        super().__init__(address, Viewer)
        self.launch_lock = Lock()
        self.launches = {}
        self.verify_lock = Lock()
        self.verifying = set()

    def server_close(self):
        super().server_close()
        self.linkage_preload.close()

    def _run_candidate_check(self, group, candidate, operation):
        gid = store.identifier(group)
        cid = store.identifier(candidate)
        key = (gid, cid)
        with self.verify_lock:
            if key in self.verifying:
                raise ValueError("__busy__")
            self.verifying.add(key)
        try:
            result = operation(gid, cid)[0]
            return {"group": gid, "candidate": cid, "result": result}
        finally:
            with self.verify_lock:
                self.verifying.discard(key)

    def recheck_candidate(self, group, candidate):
        return self._run_candidate_check(group, candidate, review.verify)

    def deep_verify_candidate(self, group, candidate):
        return self._run_candidate_check(group, candidate, review.deep_verify)

    def batch_state(self, batch, task="campaign"):
        import campaign

        with self.launch_lock:
            if task in self.launches:
                process, pending, log = self.launches[task]
                actual = campaign.progress(pending["name"], task)
                if actual and campaign.current_name(task) == actual["name"] and (
                    campaign.generation_of(actual) != campaign.generation_of(pending)
                ):
                    del self.launches[task]
                    actual["concurrency_requested"] = campaign.live_concurrency(actual, task)
                    batch = actual
                elif process.poll() is None:
                    return pending
                else:
                    problem = f"任务未能启动。日志 {log.name}"
                    return dict(batch or {"status": "idle", "target": pending["target"]}, detail=problem)
        if batch and batch["status"] in campaign.ACTIVE_STATUSES and not campaign.runner_active(task):
            return dict(batch, status="interrupted", concurrency_requested=None,
                        detail=batch.get("detail") or "任务进程已退出，可从台账继续。")
        return batch

    def _spawn(self, task, pending, arguments):
        import campaign
        root = campaign.folder(pending["name"], task)
        root.mkdir(parents=True, exist_ok=True)
        stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        log = root / f"run-{stamp}.log"
        args = [sys.executable, "-X", "utf8", str(store.ROOT / "survey.py"), *arguments]
        with log.open("xb") as output:
            process = subprocess.Popen(args, cwd=store.ROOT, stdin=subprocess.DEVNULL, stdout=output,
                                       stderr=subprocess.STDOUT, start_new_session=os.name != "nt",
                                       creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
        Thread(target=process.wait, daemon=True).start()
        self.launches[task] = (process, pending, log)
        return {"batch": pending}

    def _check_idle(self, task):
        import campaign
        launch = self.launches.get(task)
        if (launch and launch[0].poll() is None) or campaign.runner_active(task):
            raise campaign.ConcurrencyUnavailable("该任务已启动。")

    def start_campaign(self, target, name, generation, changes):
        import campaign

        if type(target) is not int or not 1 <= target <= campaign.MAX_TARGET:
            raise ValueError(f"目标组数须为 1–{campaign.MAX_TARGET} 的整数。")
        settings = campaign.validate_concurrency(changes)
        if {"tile_slots", "download_slots", "screen_slots"} - settings.keys():
            raise ValueError("请填写取图天区、共享下载和 FITS 初筛并发。")
        with self.launch_lock, store.lock("campaign-launch", timeout=0):
            self._check_idle("campaign")
            previous = campaign.progress()
            settings.setdefault("sol_slots", (previous or {}).get("sol_slots", sol_traffic.DEFAULT_CONCURRENCY))
            completed = 0
            size = (previous or {}).get("size", 320)
            if name is None:
                if previous and previous["status"] not in {"complete", "stopped"}:
                    raise campaign.ConcurrencyUnavailable("Resume or stop the existing campaign first")
                base = name = f"blind-{target}"
                suffix = 2
                while campaign.folder(name).exists():
                    name = f"{base}-{suffix}"
                    suffix += 1
            else:
                if (not previous or previous["name"] != name or previous.get("download_generation") != generation
                        or previous["status"] not in campaign.RESUMABLE_STATUSES | campaign.ACTIVE_STATUSES
                        or previous["target"] != target):
                    raise campaign.ConcurrencyUnavailable("The campaign to resume changed")
                completed = previous["completed"]
            args = ["campaign", name, "--target", str(target), "--size", str(size), "--workers", str(settings["tile_slots"]),
                    "--downloads", str(settings["download_slots"]), "--screen-workers", str(settings["screen_slots"]),
                    "--sol-concurrency", str(settings["sol_slots"])]
            pending = {"name": name, "status": "starting", "target": target, "size": size, "completed": completed,
                       "download_generation": generation, "mode": "screen", "model": None, **settings}
            return self._spawn("campaign", pending, args)

    def start_review(self, target, name, generation, changes):
        import campaign
        import review_task
        if name is None and target is not None and (type(target) is not int or not 1 <= target <= campaign.MAX_TARGET):
            raise ValueError("请填写有效的复核组数，或留空处理当前队列。")
        if not isinstance(changes, dict) or set(changes) != {"sol_slots"}:
            raise ValueError("请填写 Sol 并发。")
        slots = sol_traffic.concurrency(changes["sol_slots"])
        with self.launch_lock, store.lock("review-launch", timeout=0):
            self._check_idle("review")
            previous = campaign.progress(task="review") or {}
            completed = 0
            if name is None:
                if previous.get("status") in campaign.RESUMABLE_STATUSES | campaign.ACTIVE_STATUSES:
                    raise campaign.ConcurrencyUnavailable("请继续或终止已有复核任务。")
                available = campaign.queue_summary()["groups"]
                if not available:
                    raise ValueError("队列里还没有待复核或待查证的图组。")
                name = review_task.new_name()
                count = min(target or available, available)
                args = ["review-queue", "--name", name]
                if target is not None:
                    args += ["--limit", str(target)]
            else:
                if (previous.get("name") != name or previous.get("generation") != generation or
                        previous.get("status") not in campaign.RESUMABLE_STATUSES | campaign.ACTIVE_STATUSES):
                    raise campaign.ConcurrencyUnavailable("复核任务已变化。")
                count, completed = previous["target"], previous["completed"]
                args = ["review-queue", "--name", name, "--resume"]
            pending = {"name": name, "status": "starting", "target": count, "completed": completed, "generation": generation,
                       "mode": "review", "model": review.MODEL, "effort": review.REASONING_EFFORT, "sol_slots": slots}
            return self._spawn("review", pending, args + ["--sol-concurrency", str(slots)])


class Viewer(BaseHTTPRequestHandler):
    def do_GET(self):
        url = urlsplit(self.path)
        path = url.path
        if path == "/api/version":
            return self.respond_json({"app":"panstarrs-workbench","cross_night":CROSS_NIGHT_VERSION,"candidate_credit":1,"historical_review":1})
        if path == "/api/linkages/preload":
            return self.respond_json(self.server.linkage_preload.progress())
        if path == "/api/linkages/log-download":
            import link_activity
            category = parse_qs(url.query).get("category",["all"])[0]
            try:
                with link_activity.full_logs(category) as parts:
                    self.send_response(200)
                    self.send_header("Content-Type","text/plain; charset=utf-8")
                    self.send_header("Content-Disposition",f'attachment; filename="{category}-task.log"')
                    self.send_header("Content-Length",str(sum(len(title)+size for title,_,size in parts)))
                    self.send_header("Cache-Control","no-store")
                    self.end_headers()
                    for title,stream,size in parts:
                        self.wfile.write(title)
                        while size:
                            chunk = stream.read(min(size,65536))
                            if not chunk:
                                break
                            self.wfile.write(chunk)
                            size -= len(chunk)
            except ValueError as exc:
                return self.respond_json({"error":str(exc)},400)
            except FileNotFoundError as exc:
                return self.respond_json({"error":str(exc)},404)
            except (BrokenPipeError,ConnectionResetError):
                pass
            return
        if path in ("/api/linkages","/api/linkages/logs","/api/linkage","/api/credit"):
            import link_workspace
            params = parse_qs(url.query)
            try:
                if path=="/api/credit":
                    import candidate_credit
                    data = candidate_credit.read(params.get("id",[None])[0],params.get("group",[None])[0],
                                                 params.get("candidate",[None])[0])
                elif path=="/api/linkage":
                    data = link_workspace.detail(params.get("id",[""])[0],preload=self.server.linkage_preload)
                elif path=="/api/linkages/logs":
                    data = link_workspace.tail_logs(params.get("category",["all"])[0],int(params.get("tail",["80"])[0]))
                else:
                    data = link_workspace.page(params.get("run",[None])[0],int(params.get("offset",["0"])[0]),
                                               params.get("credit_role",["all"])[0],params.get("credit_status",["all"])[0],
                                               params.get("status",["all"])[0],params.get("sort",["priority"])[0],
                                               include_usage=params.get("usage") != ["0"],search=params.get("q",[""])[0],
                                               preload=self.server.linkage_preload)
            except (ValueError,TypeError) as exc:
                return self.respond_json({"error":str(exc)},400)
            except FileNotFoundError:
                return self.respond_json({"error":"找不到跨夜轨链"},404)
            return self.respond_json(data)
        if path in ("/api/state", "/api/history", "/api/matrix", "/api/usage"):
            import catalog_view
            params = parse_qs(url.query)
            try:
                if path == "/api/state":
                    gid = params.get("group", [None])[0]
                    prefer = params.get("prefer", [None])[0]
                    offset = params.get("offset",[None])[0]
                    data = catalog_view.state(store.identifier(gid) if gid else None,
                                              kind=params.get("kind",["all"])[0], images=params.get("images",["all"])[0],
                                              collection=params.get("collection", ["all"])[0],
                                              role=params.get("role",["all"])[0],credit_status=params.get("credit_status",["all"])[0],
                                              offset=max(0,int(offset)) if offset is not None else None,
                                              include_usage=params.get("usage") != ["0"],
                                              prefer=store.identifier(prefer) if prefer else None)
                    data["batch"] = self.server.batch_state(data["batch"])
                    data["review_task"] = self.server.batch_state(data["review_task"], "review")
                elif path == "/api/usage":
                    count, byte_count = catalog_view.usage()
                    data = {"used": count, "bytes": byte_count, "limit_bytes": store.LIMIT_BYTES}
                elif path=="/api/matrix":
                    call_id=params.get("call",[""])[0]
                    if not re.fullmatch("[0-9a-f]{32}",call_id):
                        return self.send_error(400)
                    data=catalog_view.matrix(call_id,params.get("validation",[None])[0])
                else:
                    offset = max(0, int(params.get("offset", ["0"])[0]))
                    limit = max(1, min(100, int(params.get("limit", ["50"])[0])))
                    data = catalog_view.page(offset, limit,kind=params.get("kind",["all"])[0],images=params.get("images",["all"])[0],
                                             collection=params.get("collection", ["all"])[0],role=params.get("role",["all"])[0],
                                             credit_status=params.get("credit_status",["all"])[0])
            except ValueError:
                return self.send_error(400)
            except (FileNotFoundError, sqlite3.OperationalError):
                return self.send_error(404)
            body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
            mime = "application/json; charset=utf-8"
        else:
            public = {"/": "index.html", "/matrix":"matrix.html","/web/matrix.js":"matrix.js",
                      "/credit":"credit.html","/web/credit.js":"credit.js",
                      "/linkages":"linkages.html","/web/linkages.js":"linkages.js","/web/linkages.css":"linkages.css",
                      "/web/link-inspector.js":"link-inspector.js",
                      "/web/app.js": "app.js", "/web/style.css": "style.css"}
            if path in public:
                file = store.ROOT / "web" / public[path]
            elif match := re.fullmatch(r"/linkage-matrix/([0-9a-f]{32})/sheet-1\.png",path):
                file = store.DATA/"linkages"/".matrices"/match[1]/"sheet-1.png"
            elif match := re.fullmatch(r"/linkage-image/(lnk-[0-9a-f]{20}|control-shindo)/(e-[0-9a-f]{24})/(warp|stack|diff|mask)\.png",path):
                file = store.DATA/"linkages"/match[1]/match[2]/(match[3]+".png")
            elif match := re.fullmatch(r"/linkage-package/(lnk-[0-9a-f]{20})/([a-zA-Z0-9_.-]+\.zip)",path):
                file = store.DATA/"deliverables"/match[1]/match[2]
                if match[2].startswith(".") or file.is_symlink() or not file.is_file():
                    return self.send_error(404)
                from contextlib import closing
                import link_db
                import mpc_export
                try:
                    with closing(link_db.connect()) as db:
                        mpc_export.require_exportable(link_db.read_fit(db,match[1]))
                except FileNotFoundError:
                    return self.send_error(404)
                except ValueError as exc:
                    return self.respond_json({"error":str(exc)},409)
                import shutil
                with file.open("rb") as stream:
                    self.send_response(200)
                    self.send_header("Content-Type","application/zip")
                    self.send_header("Content-Disposition",f'attachment; filename="{match[1]}.zip"')
                    self.send_header("Content-Length",str(os.fstat(stream.fileno()).st_size))
                    self.end_headers()
                    shutil.copyfileobj(stream,self.wfile)
                return
            else:
                match = re.fullmatch(r"/image/(ps1-[0-9a-f]{16})/(f[0-9]{2}\.png)", path)
                if not match:
                    return self.send_error(404)
                file = store.directory(match[1]) / match[2]
            try:
                body = file.read_bytes()
            except FileNotFoundError:
                return self.send_error(404)
            mime = {".html": "text/html", ".css": "text/css", ".js": "text/javascript",
                    ".png": "image/png"}[file.suffix]
            if mime.startswith("text/"):
                mime += "; charset=utf-8"
        self.respond(body, mime)

    def do_POST(self):
        from campaign import ConcurrencyUnavailable, request_action, set_concurrency
        import link_workspace
        import link_pipeline
        import candidate_credit

        routes = {
            "/api/credit/lookup": (candidate_credit.lookup, {"gid","group","candidate"}),
            "/api/credit/save": (candidate_credit.save, {"gid","group","candidate","revision","records"}),
            "/api/linkages/start": (link_workspace.launch, {"kind","settings"}),
            "/api/linkages/pause": (link_pipeline.pause, {"name"}),
            "/api/linkages/review-pause": (link_workspace.pause_review, {"name"}),
            "/api/linkages/review-retry": (link_workspace.retry_failed, {"name"}),
            "/api/linkages/review-one": (link_workspace.review_one, {"name","gid","action"}),
            "/api/linkages/export": (link_workspace.export_package, {"gid"}),
            "/api/campaign/concurrency": (set_concurrency, {"name", "generation", "changes"}),
            "/api/campaign/start": (self.server.start_campaign, {"target", "name", "generation", "changes"}),
            "/api/campaign/action": (request_action, {"name", "generation", "action"}),
            "/api/review/start": (self.server.start_review, {"target", "name", "generation", "changes"}),
            "/api/review/concurrency": (partial(set_concurrency, task="review"), {"name", "generation", "changes"}),
            "/api/review/action": (partial(request_action, task="review"), {"name", "generation", "action"}),
            "/api/candidate/recheck": (self.server.recheck_candidate, {"group", "candidate"}),
            "/api/candidate/deep-verify": (self.server.deep_verify_candidate, {"group", "candidate"}),
            "/api/collections/create": (review.create_collection, {"name"}),
            "/api/candidate/move": (review.move_candidate, {"group", "candidate", "collection", "expected", "review_id"}),
        }
        if self.path not in routes:
            return self.send_error(404)
        operation, fields = routes[self.path]

        port = self.server.server_port
        hosts = {f"127.0.0.1:{port}", f"localhost:{port}"}
        if port == 80:
            hosts.update(("127.0.0.1", "localhost"))
        origin = self.headers.get("Origin")
        if self.headers.get("Host") not in hosts or (origin and origin not in {f"http://{h}" for h in hosts}):
            return self.respond_json({"error": "请从本地工作台提交设置。"}, 403)
        try:
            length = int(self.headers.get("Content-Length", "0"))
            max_length = 1<<20 if self.path=="/api/credit/save" else 2048
            if self.headers.get_content_type() != "application/json" or not 1 <= length <= max_length:
                return self.respond_json({"error": "无效的设置请求。"}, 400)
            payload = json.loads(self.rfile.read(length))
            if self.path == "/api/linkages/review-retry" and isinstance(payload,dict) and "settings" in payload:
                fields = fields | {"settings"}
            if not isinstance(payload, dict) or set(payload) != fields:
                return self.respond_json({"error": "无效的设置内容。"}, 400)
            result = operation(**payload)
            if self.path.endswith("/concurrency"):
                result = {"settings": result}
        except (ConcurrencyUnavailable, TimeoutError):
            return self.respond_json({"error": "批次状态已变化或正在处理另一项操作，请刷新后再试。"}, 409)
        except FileNotFoundError:
            return self.respond_json({"error": "找不到指定的观测图组。"}, 404)
        except (review.CandidateChanged,candidate_credit.StaleCredit) as error:
            return self.respond_json({"error": str(error)}, 409)
        except (ValueError,TypeError) as error:
            if str(error) == "__busy__":
                return self.respond_json({"error": "该候选正在检测中，请稍候。"}, 409)
            return self.respond_json({"error": str(error)}, 400)
        except OSError:
            return self.respond_json({"error": "暂时无法保存设置，请重试。"}, 503)
        self.respond_json(result)

    def respond_json(self, data, status=200):
        body = json.dumps(data, ensure_ascii=False, allow_nan=False).encode("utf-8")
        self.respond(body, "application/json; charset=utf-8", status)

    def respond(self, body, mime, status=200):
        self.send_response(status)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, fmt, *args):
        if str(args[1]) != "200":
            super().log_message(fmt, *args)


def serve(port, open_browser):
    try:
        listener = ViewerServer(("127.0.0.1", port))
    except OSError as error:
        if open_browser:
            url = f"http://127.0.0.1:{port}/"
            from urllib.error import HTTPError
            try:
                try:
                    with urlopen(url + "api/version", timeout=4) as response:
                        version = json.load(response)
                    is_workbench = version.get("app") == "panstarrs-workbench"
                    upgraded = version.get("cross_night",0) >= CROSS_NIGHT_VERSION
                except HTTPError as exc:
                    if exc.code != 404:
                        raise
                    with urlopen(url + "api/state?usage=0", timeout=4) as response:
                        is_workbench = json.load(response).get("app") == "panstarrs-workbench"
                    upgraded = False
                if is_workbench:
                    if upgraded:
                        webbrowser.open(url + "linkages")
                        return
                    if 8765 <= port < 8770:
                        return serve(port+1, open_browser=True)
            except (OSError, ValueError):
                pass
        raise error
    with listener as server:
        import campaign
        campaign.restore_saved_queue()
        url = f"http://127.0.0.1:{server.server_port}/"
        print(f"Pan-STARRS viewer  {url}", flush=True)
        if open_browser:
            webbrowser.open(url + "linkages")
        server.serve_forever()


def survey_options(p):
    p.add_argument("--ra", type=float, required=True, help="ICRS degrees (0–360)")
    p.add_argument("--dec", type=float, required=True)
    p.add_argument("--filters", default="grizy")
    p.add_argument("--start", help="first UTC date YYYY-MM-DD")
    p.add_argument("--end", help="last UTC date YYYY-MM-DD")
    p.add_argument("--hours", type=float, default=3.0)
    p.add_argument("--frames", type=int, default=5, help="maximum exposures per group, 3–8")
    p.add_argument("--size", type=int, default=320, help="square cutout in native PS1 pixels")


def screen_option(parser, *, resume=False):
    default = screening.DEFAULT_WORKERS
    fallback = f"resume the previous setting, or {default}" if resume else f"default {default}"
    parser.add_argument("--screen-workers", type=int, metavar="N",
                        choices=range(1, screening.MAX_WORKERS + 1), default=None if resume else default,
                        help=f"parallel local FITS screening processes (1–{screening.MAX_WORKERS}; {fallback})")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    sub = p.add_subparsers(dest="cmd", required=True)
    import catalog_sources
    import link_pipeline
    catalog_sources.register_cli(sub)
    link_pipeline.register_cli(sub)
    s = sub.add_parser("export-mpc",help="export a locally reviewed linkage for human inspection")
    s.add_argument("gid")
    s.add_argument("--format",default="ades,mpc80")
    c = sub.add_parser("candidate-credit",help="inspect or record local contribution evidence")
    target = c.add_mutually_exclusive_group(required=True)
    target.add_argument("--id",dest="gid",help="cross-night linkage ID")
    target.add_argument("--group",help="legacy image group")
    c.add_argument("--candidate",help="legacy candidate ID")
    c.add_argument("--file",type=Path,help="updated local evidence JSON")
    c.add_argument("--revision",help="revision returned by the read operation")
    c.add_argument("--lookup-mpc",action="store_true",help="retrieve the matched numbered object's official discovery credit")
    s = sub.add_parser("credit-sync",help="fill official discovery attributions for known numbered identities")
    s.add_argument("--limit",type=int,help="maximum new official lookups")
    job = sub.add_parser("link-job",help="execute a queued local workbench job")
    job.add_argument("category")
    job.add_argument("token")
    sub.add_parser("clean-hold-locks",help="remove unused legacy Windows image lock files")
    s = sub.add_parser("restore-evidence",help="restore the missing legacy frames and corresponding masks")
    s.add_argument("group")
    s.add_argument("--candidate",default="C01")
    s.add_argument("--deep",action="store_true")
    s = sub.add_parser("serve", help="serve the local viewer")
    s.add_argument("--port", default=8765, type=int)
    s.add_argument("--open", action="store_true")
    sub.add_parser("status")
    c = sub.add_parser("campaign", help="run or resume a globally deduplicated blind search")
    c.add_argument("--mode", choices=("screen", "combined"), default="screen",
                   help="screen (default) queues FITS proposals for a separate review task")
    screen_option(c, resume=True)
    c.add_argument("--sol-concurrency", type=int,
                   help="simultaneous Sol matrix requests (1–20); resume the previous setting, or 2 for a new campaign")
    c.add_argument("name", nargs="?", default="blind-1000")
    c.add_argument("--target", type=int, default=1000)
    c.add_argument("--workers", type=int,
                   help="simultaneous sky fields (1–10); resume the previous setting, or 6 for a new campaign")
    c.add_argument("--downloads", type=int,
                   help="shared archive request limit (1–16); resume the previous setting, or 6 for a new campaign")
    c.add_argument("--size", type=int, default=320)
    prog = sub.add_parser("progress", help="show the latest or a named campaign")
    prog.add_argument("name", nargs="?")
    prog.add_argument("--review", action="store_true", help="show the independent Sol task and proposal backlog")
    queue = sub.add_parser("review-queue", help="review saved FITS proposals, then check retained candidates with SkyBoT")
    queue.add_argument("--name", help="review task identifier")
    queue.add_argument("--limit", type=int, help="maximum queued groups to select; default selects all currently waiting")
    queue.add_argument("--resume", action="store_true", help="resume the same saved group selection")
    queue.add_argument("--sol-concurrency", type=int, help="simultaneous Sol requests (1–20)")
    tuning = sub.add_parser("downloads", help="set live PS1 request concurrency without restarting")
    tuning.add_argument("slots", type=int, choices=range(1, transfers.MAX_DOWNLOADS+1))
    tuning.add_argument("--campaign")
    m = sub.add_parser("model", help="read or change the model for future visual reviews")
    m.add_argument("name", nargs="?", choices=(review.MODEL,))
    checker = sub.add_parser("audit", help="check saved blind reviews, sky footprints and capacity")
    checker.add_argument("name", nargs="?")
    checker.add_argument("--details", action="store_true")
    sub.add_parser("prune-reviewed", help="delete finished noncandidate frames, retaining measurements and history")
    for cmd in ("discover", "fetch", "plan"):
        s = sub.add_parser(cmd)
        survey_options(s)
        if cmd == "plan":
            s.add_argument("name")
            s.add_argument("--rows", type=int, default=1)
            s.add_argument("--cols", type=int, default=1)
            s.add_argument("--step", type=float, help="grid spacing in arcmin (default 10% overlap)")
        if cmd == "fetch":
            s.add_argument("--sequence", help="sequence ID returned by discover")
            s.add_argument("--role", choices=("control", "search"), default="search")
            s.add_argument("--label")
    s = sub.add_parser("next")
    s.add_argument("name")
    s.add_argument("--tiles", type=int, default=1, help="max new tiles to query this call")
    for cmd in ("packet", "review", "record", "verify", "release"):
        s = sub.add_parser(cmd)
        if cmd == "review":
            screen_option(s)
            s.add_argument("--sol-concurrency", type=int, default=sol_traffic.DEFAULT_CONCURRENCY,
                           help="simultaneous Sol matrix requests (1–20)")
        s.add_argument("group", nargs="+" if cmd=="review" else None)
        if cmd in ("review", "record"):
            s.add_argument("--model", choices=review.ALLOWED_MODELS if cmd=="record" else (review.MODEL,))
        if cmd == "record":
            s.add_argument("report", help="review JSON file or - for stdin")
        if cmd == "verify":
            s.add_argument("--candidate")
            s.add_argument("--deep", action="store_true",
                           help="run multi-source verification (SkyBoT + MPC MPChecker + JPL SB-Ident/Horizons)")
    a = p.parse_args()
    if hasattr(a,"link_action"):
        return a.link_action(a)
    if a.cmd=="export-mpc":
        from mpc_export import export
        return export(a.gid,a.format)
    if a.cmd=="candidate-credit":
        import candidate_credit
        if a.lookup_mpc:
            if a.file:
                raise ValueError("请分别查询官方归属及登记本地证据")
            return candidate_credit.lookup(a.gid,a.group,a.candidate)
        if a.file is None:
            return candidate_credit.read(a.gid,a.group,a.candidate)
        if not a.revision:
            raise ValueError("保存证据时请传入读取时返回的 --revision")
        return candidate_credit.save(a.gid,a.group,a.candidate,a.revision,store.read_json(a.file))
    if a.cmd=="credit-sync":
        import candidate_credit
        return candidate_credit.sync_known(a.limit)
    if a.cmd=="clean-hold-locks":
        return store.clean_hold_locks()
    if a.cmd=="restore-evidence":
        from linkage_evidence import restore_legacy_evidence
        return restore_legacy_evidence(a.group,a.candidate,deep=a.deep)
    if a.cmd=="link-job":
        from link_workspace import execute
        return execute(a.category,a.token)
    if a.cmd in ("next", "fetch", "record", "review"):
        import tracking
        tracking.initialize()
    if a.cmd == "campaign":
        from campaign import execute
        return execute(a.name, a.target, a.size, a.workers, a.downloads, a.sol_concurrency,
                       screen_workers=a.screen_workers, mode=a.mode)
    if a.cmd == "model":
        return review.set_model(a.name) if a.name else {"model": review.active_model()}
    if a.cmd == "review-queue":
        import review_task
        return review_task.execute(a.name, a.limit, a.sol_concurrency, resume=a.resume)
    if a.cmd == "prune-reviewed":
        return store.prune_reviewed()
    if a.cmd == "progress":
        from campaign import progress, queue_summary
        if a.review:
            return {**(progress(a.name, "review") or {"status": "not_started"}), "queue": queue_summary()}
        return progress(a.name) or {"status": "not_started"}
    if a.cmd == "downloads":
        from campaign import current_name, set_downloads
        return set_downloads(a.campaign or current_name(), a.slots)
    if a.cmd == "audit":
        from audit_search import audit
        from campaign import current_name
        return audit(a.name or current_name(), details=a.details)
    if a.cmd == "serve":
        return serve(a.port, a.open)
    if a.cmd == "status":
        used, size = store.inventory()
        plans = []
        for path in (store.DATA / "plans").glob("*.json"):
            plan = store.read_json(path)
            plans.append({"name": plan["name"], "tiles": len(plan["tiles"]), "scanned": plan["cursor"],
                          "queued": len(plan["queue"]), "completed": len(plan["completed"]),
                          "skipped": len(plan["skipped"])})
        return {"used": used, "limit_bytes": store.LIMIT_BYTES, "bytes": size,
                "groups": [compact(g) for g in store.groups(True)], "plans": plans}
    if a.cmd in ("discover", "fetch"):
        found = discover(a.ra, a.dec, options(a))
        if a.cmd == "discover":
            return [{k: v for k, v in s.items() if k != "frames"} | {"exposures": len(s["frames"])}
                    for s in found]
        choice = next((s for s in found if not a.sequence or s["id"] == a.sequence), None)
        if not choice:
            raise ValueError("No matching group; try discover with different dates, filters or coordinates")
        with transfers.session():
            return compact(tracking.acquire(choice, a.size, "manual-fetch", a.label, a.role, restore=True))
    if a.cmd == "plan":
        return create_plan(a)
    if a.cmd == "next":
        with transfers.session():
            return advance(a.name, a.tiles)
    if a.cmd == "packet":
        return review.packet(a.group)
    if a.cmd == "review":
        if len(a.group) == 1:
            outcome = review.run(a.group[0], a.model, sol_concurrency=a.sol_concurrency,
                                 screen_workers=a.screen_workers)
            tracking.finish_review(a.group[0])
            return outcome
        import matrix_review
        return {"completed": matrix_review.review_groups(
            a.group, concurrency=a.sol_concurrency, screen_workers=a.screen_workers,
            on_finished=tracking.finish_review)}
    if a.cmd == "record":
        data = json.load(sys.stdin) if a.report == "-" else store.read_json(Path(a.report))
        outcome = review.record(a.group, data, a.model or review.active_model(), "Codex chat visual review")
        tracking.finish_review(a.group)
        return outcome
    if a.cmd == "verify":
        return review.deep_verify(a.group, a.candidate) if a.deep else review.verify(a.group, a.candidate)
    return store.release(a.group)


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(encoding="utf-8", errors="replace")
    try:
        output = main()
        if output is not None:
            print(json.dumps(output, ensure_ascii=False, allow_nan=False, indent=2))
    except (ValueError, OSError, RuntimeError, KeyError, TimeoutError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        sys.exit(1)
