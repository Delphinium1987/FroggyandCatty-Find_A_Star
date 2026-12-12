"""Integration of catalog snapshot, overlapping windows, resume, and local HTTP entry points."""
import json
import sqlite3
import time
from concurrent.futures import ThreadPoolExecutor
from argparse import Namespace
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event, Thread
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

import catalog_sources
import link_db
import link_activity
import link_review
import link_pipeline
import link_preload
import link_workspace
import store
import survey


class LinkWorkbenchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        mount = patch.object(store, "DATA", Path(self.tmp.name))
        mount.start()
        self.addCleanup(mount.stop)
        self.sample = json.loads((Path(__file__).parent/"fixtures/shindo-2014.json").read_text())

    def ingest(self):
        path = store.DATA/"control.obs"
        path.write_text("\n".join(self.sample["observations"]+self.sample["next_night"])+"\n")
        with closing(link_db.connect()) as db:
            catalog_sources.ingest_itf(db,path)

    def test_control_fit_recovery_snapshot_and_resume(self):
        self.ingest()
        dates = ("2014-06-07","2014-06-19")
        result = link_pipeline.run("control",*dates)
        self.assertGreaterEqual(result["linkages"],1)
        view = link_pipeline.status("control")
        item = link_workspace.detail(view["linkages"][0]["linkage_id"])
        self.assertEqual((item["n_obs"],item["n_nights"]), (15,4))
        self.assertLess(item["rms"],.4)
        self.assertTrue(view["runs"][0]["tracklets"])
        with closing(link_db.connect()) as db, db:
            db.execute("""INSERT INTO catalog_detections(det_id,source,obs_code,night,jd_utc,ra_deg,dec_deg)
                VALUES('later','ps1','F51','2014-06-15',2456823,180,0)""")
            self.assertFalse(db.execute("SELECT 1 FROM run_inputs WHERE det_id='later'").fetchone())
        with patch("link_pipeline._search_window",side_effect=AssertionError("recomputed completed window")):
            self.assertEqual(link_pipeline.run("control",*dates),result)
        with self.assertRaises(ValueError):
            link_pipeline.run("control",*dates,regime="outer")

    def test_failed_window_is_retried_and_no_empty_run_is_committed(self):
        with self.assertRaises(ValueError):
            link_pipeline.run("absent","2014-06-07","2014-06-19")
        self.assertFalse(link_pipeline.status()["runs"])
        self.ingest()
        with patch("link_pipeline._search_window", side_effect=RuntimeError("interrupted")),self.assertRaises(RuntimeError):
            link_pipeline.run("resumable","2014-06-07","2014-06-19")
        self.assertEqual(link_pipeline.status()["runs"][0]["status"],"interrupted")
        self.assertEqual(link_pipeline.run("resumable","2014-06-07","2014-06-19")["status"],"complete")

    def test_workspace_serves_separate_ledgers(self):
        with survey.ViewerServer(("127.0.0.1",0)) as server:
            th = Thread(target=server.serve_forever, daemon=True)
            th.start()
            try:
                base = "http://127.0.0.1:"+str(server.server_port)
                with urlopen(base+"/api/linkages") as r:
                    self.assertEqual(json.load(r)["total"],0)
                with urlopen(base+"/linkages") as r:
                    self.assertIn("跨夜搜索",r.read().decode())
                with urlopen(base+"/") as r:
                    self.assertIn('href="/linkages"',r.read().decode())
            finally:
                server.shutdown()
                th.join()
        self.assertFalse((store.DATA/"search-ledger.sqlite3").exists())

    def test_launcher_reuses_viewer_instead_of_binding_the_same_port_twice(self):
        with survey.ViewerServer(("127.0.0.1",0)) as server:
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            try:
                with self.assertRaises(OSError):
                    with survey.ViewerServer(server.server_address):
                        pass
                with patch.object(survey.webbrowser,"open") as opened:
                    survey.serve(server.server_port,True)
                    opened.assert_called_once_with(f"http://127.0.0.1:{server.server_port}/linkages")
            finally:
                server.shutdown()
                thread.join()

    def candidates(self, statuses):
        config = link_pipeline.configuration("2014-06-07","2014-06-19","main-belt")
        with closing(link_db.connect()) as db, db:
            db.execute("INSERT INTO link_runs(name,config,status,updated) VALUES('r',?,'complete',?)",
                       (json.dumps(config),store.now()))
            ids = []
            for i,state in enumerate(statuses):
                epochs = [dict(det_id=f"d-{i}-{n}",jd_utc=2456815.5+n+i/100,night=f"2014-06-{7+n:02}",
                               obs_code="F51",ra_deg=12.,dec_deg=2.,source="itf") for n in range(3)]
                gid = link_db.save_fit(db,"r",dict(epochs=epochs,orbit={},residuals=[.1]*3,rms=.1+i/10))
                db.execute("UPDATE linkages SET status=? WHERE linkage_id=?", (state,gid))
                ids.append(gid)
        return ids

    def test_v3_window_migration_preserves_finished_windows(self):
        with closing(sqlite3.connect(store.DATA/"linkages.sqlite3")) as db, db:
            db.executescript(link_db.SCHEMA)
            db.execute("ALTER TABLE link_windows ADD COLUMN elapsed_s REAL")
            db.execute("INSERT INTO link_runs(name,config,status,updated) VALUES('old','{}','paused','t')")
            db.executemany("INSERT INTO link_windows VALUES('old',?,?,?,?)",
                           [("2014-01-01","2014-01-21",1,3.2),("2014-01-08","2014-01-28",0,None)])
            db.execute("PRAGMA user_version=3")
        with closing(link_db.connect()) as db:
            self.assertGreaterEqual(db.execute("PRAGMA user_version").fetchone()[0],4)
            self.assertEqual([tuple(r) for r in db.execute("SELECT state,elapsed_s FROM link_windows ORDER BY first")],
                             [("done",3.2),("pending",None)])
            self.assertEqual(link_db.overview(db)["runs"][0]["completed"],1)

    def test_history_cache_tracks_shared_fits_and_keeps_the_run_threshold(self):
        points = [dict(det_id=f"p{i}",night=f"2014-06-{i+1:02}",jd_utc=2456815.5+i,
                       obs_code="F51",ra_deg=12.,dec_deg=2.,source=source)
                  for i,source in enumerate(("itf","ps1"))]
        with closing(link_db.connect()) as writer, writer:
            writer.executemany("INSERT INTO link_runs(name,config,status,updated) VALUES(?,?,'complete','t')",
                               [("legacy","{}"),("strict",'{"min_nights":3}')])
            fit = dict(epochs=points,orbit={},residuals=[.1,.1],rms=.1,precovered=["p1"])
            gid = link_db.save_fit(writer,"strict",fit,min_nights=3)
            link_db.save_fit(writer,"legacy",fit,min_nights=2)
        first = link_pipeline.status("strict")
        self.assertEqual(first["linkages"][0]["queue_stage"],"two_night_hold")
        self.assertEqual(first["runs"][0]["cross_source_precovered"],0)
        with patch.object(link_db,"_run_metrics",side_effect=AssertionError("recounted history")), \
             patch.object(link_db,"_run_verdicts",side_effect=AssertionError("recounted verdicts")):
            self.assertEqual(link_pipeline.status("legacy")["status_counts"]["awaiting_sol"],1)
            self.assertEqual(link_pipeline.status("strict",status="hold")["total"],1)
            self.assertEqual(link_pipeline.status()["total"],1)

        with closing(link_db.connect()) as writer, writer:
            writer.execute("UPDATE linkages SET status='query_error' WHERE linkage_id=?", (gid,))
        with patch.object(link_db,"_run_metrics",side_effect=AssertionError("recounted tracklets after review")):
            updated = link_pipeline.status(status="error")
        self.assertEqual(updated["total"],1)
        self.assertEqual([r["retryable"] for r in updated["runs"]],[1,1])
        with closing(link_db.connect()) as writer, writer:
            writer.execute("INSERT INTO run_tracklets VALUES('strict','[]')")
            writer.execute("INSERT INTO run_tracklet_points VALUES('strict','p0')")
            writer.execute("""INSERT INTO catalog_detections(det_id,source,obs_code,night,jd_utc,ra_deg,dec_deg)
                VALUES('p1','ps1','F51','2014-06-02',2456816.5,12.,2.)""")
        page = link_pipeline.status("strict")
        strict = next(r for r in page["runs"] if r["name"]=="strict")
        self.assertEqual(page["sources"],{"ps1":1})
        self.assertEqual((strict["tracklets"],strict["paired_points"],strict["cross_source_precovered"]),(1,1,1))
        self.assertEqual((strict["candidates"],strict["held"]),(0,1))

    def test_concurrent_commit_does_not_publish_stale_totals(self):
        gid, = self.candidates(["linked"])
        with closing(link_db.connect()) as db:
            link_db.overview(db)
            with db:
                db.execute("INSERT INTO run_tracklets VALUES('r','[]')")
            original = link_db._run_metrics
            def concurrent_change(reader, name):
                with closing(link_db.connect()) as writer, writer:
                    writer.execute("PRAGMA busy_timeout=200")
                    writer.execute("UPDATE linkages SET status='known_match' WHERE linkage_id=?", (gid,))
                return original(reader,name)
            with patch.object(link_db,"_run_metrics",side_effect=concurrent_change):
                before = link_db.overview(db)
            after = link_db.overview(db)
        self.assertEqual((before["status_counts"]["awaiting_sol"],before["linkages"][0]["status"]),(1,"linked"))
        self.assertEqual((after["status_counts"]["known_match"],after["linkages"][0]["status"]),(1,"known_match"))
        self.assertEqual(after["runs"][0]["tracklets"],1)

    def test_window_visible_while_worker_runs_and_pause_drains(self):
        self.ingest()
        entered, finish = Event(), Event()
        def slow_search(*args, **kwargs):
            entered.set()
            self.assertTrue(finish.wait(8))
            return []
        with patch("link_engine.search",side_effect=slow_search), ThreadPoolExecutor(1) as pool:
            work = pool.submit(link_pipeline.run,"slow","2014-06-01","2014-07-01")
            try:
                self.assertTrue(entered.wait(8))
                page = link_workspace.page()
                r = page["runs"][0]
                self.assertEqual(r["active_windows"][0]["first"],"2014-06-01")
                self.assertTrue(r["active_windows"][0]["started_at"])
                self.assertTrue(page["has_active_jobs"])
                self.assertIn("正在计算窗口",link_workspace.tail_logs("link-run")["entries"][-1]["message"])
                link_pipeline.pause("slow")
                self.assertEqual(link_workspace.page()["runs"][0]["status"],"pausing")
            finally:
                finish.set()
            self.assertEqual(work.result()["status"],"paused")
        windows = link_workspace.page()["runs"][0]["window_states"]
        self.assertEqual([w["state"] for w in windows],["done","pending","pending"])
        self.assertFalse(link_workspace.page()["has_active_jobs"])

    def test_retry_only_real_failures_can_pause_and_resume_frozen_selection(self):
        ids = self.candidates(["query_error","review_error","linked","confirmed_unmatched"])
        entered, finish = Event(), Event()
        seen = []
        def inspect(item, *, stage, **options):
            seen.append(item["linkage_id"])
            stage("sol_review")
            entered.set()
            self.assertTrue(finish.wait(8))
            return {"status":"known_match"}
        with patch("linkage_evidence.process",side_effect=inspect), ThreadPoolExecutor(1) as pool:
            work = pool.submit(link_review.batch,"r",downloads=1,sol_concurrency=1,retry_only=True)
            try:
                self.assertTrue(entered.wait(8))
                deadline = time.monotonic()+3
                while time.monotonic()<deadline:
                    progress = link_review.snapshot()
                    if any(i["step"]=="sol_review" for i in progress["inflight"]):
                        break
                    time.sleep(.03)
                self.assertEqual(progress["inflight"][0]["step"],"sol_review")
                self.assertEqual((progress["total"],progress["completed"],progress["slots"]["download_limit"]),(2,0,1))
                self.assertTrue(link_workspace.page()["has_active_jobs"])
                link_workspace.pause_review("r")
            finally:
                finish.set()
            self.assertEqual(work.result()["status"],"paused")
            self.assertEqual(link_review.snapshot()["completed"],1)
            with closing(link_db.connect()) as db, db:
                db.execute("UPDATE linkages SET status='review_error' WHERE linkage_id=?",(ids[2],))
            self.assertEqual(link_review.batch("r",resume=True)["processed"],2)
        self.assertEqual(seen,ids[:2])
        self.assertEqual(link_review.snapshot()["verdicts"],{"known_match":2})
        self.assertFalse(link_workspace.page()["has_active_jobs"])
        self.assertEqual(link_workspace.jobs(),[])

    def test_sol_failure_leaves_downloaded_exposures_in_the_inspector(self):
        gid, = self.candidates(['linked'])
        with closing(link_db.connect()) as db:
            originals=link_db.read_fit(db,gid)['epochs']
        images=[dict(e,status='ready',is_missing_pred=False,diagnostics={'hard_mask':False},
                     images={'warp':f'e-{i}/warp.png'}) for i,e in enumerate(originals)]
        with patch('linkage_evidence.collect',return_value=images), \
             patch('linkage_batches.VisualBatcher.submit',side_effect=RuntimeError('Sol unavailable')):
            link_review.batch('r',gid=gid,precheck_known=False)
        saved=link_workspace.detail(gid)['evidence']
        self.assertEqual((saved['status'],saved['error_stage'],saved['error']),('review_error','sol_review','Sol unavailable'))
        self.assertEqual(saved['epochs'],images)
        self.assertEqual(saved,store.read_json(store.DATA/'linkages'/gid/'review.json'))

    def test_linkage_search_precedes_pagination_and_respects_filters(self):
        ids = self.candidates(["linked"] * 54 + ["query_error"])
        target = ids[-1]
        result = link_pipeline.status("r", sort="rms", search="  " + target.upper() + "  ")
        self.assertEqual([r["linkage_id"] for r in result["linkages"]], [target])
        self.assertEqual((result["total"],result["status_counts"]["error"]),(1,1))
        self.assertEqual(result["runs"][0]["candidates"],len(ids))
        self.assertEqual(link_pipeline.status("r",search=target,status="hold")["total"],0)
        self.assertEqual(link_pipeline.status("other",search=target)["total"],0)
        self.assertEqual(link_pipeline.status(search="lnk-*")["total"],0)
        prefix = target[4:6]
        matches = [gid for gid in ids if gid.startswith("lnk-"+prefix)]
        partial = link_pipeline.status(search=prefix,sort="rms")
        self.assertEqual([row["linkage_id"] for row in partial["linkages"]],matches)
        self.assertEqual(link_pipeline.status("r",search="")["total"],len(ids))

    def test_preload_does_not_block_pages_and_sorts_all_points_before_paging(self):
        ids = self.candidates(["linked"] * 54)
        with closing(link_db.connect()) as db, db:
            db.executemany("UPDATE linkages SET n_obs=?,n_nights=? WHERE linkage_id=?",
                           [(12,3,ids[-3]),(12,4,ids[-2]),(15,3,ids[-1])])
        entered, release = Event(), Event()
        with closing(link_preload.LinkagePreload()) as reader:
            store_batch = reader._store
            def block_first_batch(rows, **kwargs):
                entered.set()
                if not release.wait(5):
                    raise TimeoutError("foreground page was blocked by preloading")
                store_batch(rows, **kwargs)
            with patch.object(reader,"_store",side_effect=block_first_batch):
                try:
                    first = link_pipeline.status("r",sort="points",preload=reader)
                    self.assertTrue(entered.wait(3))
                    self.assertEqual(first["preload"]["state"],"loading")
                    self.assertEqual([r["linkage_id"] for r in first["linkages"][:3]],ids[-3:][::-1])
                    second = link_pipeline.status("r",offset=50,sort="points",preload=reader)
                    self.assertEqual(len(second["linkages"]),4)
                    self.assertEqual(link_workspace.detail(ids[0],preload=reader)["linkage_id"],ids[0])
                finally:
                    release.set()
                reader._thread.join(5)
            self.assertEqual(reader.progress(),dict(state="ready",loaded=54,total=54))
            with closing(link_db.connect()) as db:
                sql = []
                db.set_trace_callback(sql.append)
                for cold in (first,second):
                    hot = link_db.overview(db,run="r",offset=cold["offset"],sort="points",preload=reader)
                    self.assertEqual(hot["linkages"],cold["linkages"])
                self.assertIsNotNone(reader.record(db,ids[0]))
                self.assertFalse(any("orbit_result" in query for query in sql))
            self.assertEqual(link_workspace.detail(ids[0],preload=reader),link_workspace.detail(ids[0]))

    def test_preload_replays_changes_during_scan_and_invalidates_same_second_edits(self):
        first,second = self.candidates(["linked","linked"])
        with closing(link_preload.LinkagePreload()) as reader:
            store_batch = reader._store
            def edit_during_read(rows, **kwargs):
                if not kwargs.get("changed"):
                    with closing(link_db.connect()) as writer, writer:
                        writer.execute("UPDATE linkages SET status='query_error' WHERE linkage_id=?", (first,))
                        writer.execute("DELETE FROM run_links WHERE linkage_id=?", (second,))
                store_batch(rows, **kwargs)
            with patch.object(reader,"_store",side_effect=edit_during_read):
                link_pipeline.status("r",preload=reader)
                reader._thread.join(5)
            self.assertEqual(reader.progress()["state"],"ready")
            self.assertEqual(link_workspace.detail(first,preload=reader)["status"],"query_error")
            with closing(link_db.connect()) as db:
                self.assertEqual(reader.ordered_ids(db,"r","points","all",50,0),[first])
                with db:
                    db.execute("UPDATE linkages SET evidence=? WHERE linkage_id=?", ('{"status":"updated"}',first))
                self.assertIsNone(reader.record(db,first))
                self.assertEqual(link_workspace.detail(first,preload=reader)["evidence"],{"status":"updated"})
                link_pipeline.status("r",preload=reader)
                reader._thread.join(5)
                self.assertEqual(json.loads(reader.record(db,first)["evidence"]),{"status":"updated"})
                for sort in link_db.SORTS:
                    cold = link_db.overview(db,run="r",sort=sort,status="error")
                    hot = link_db.overview(db,run="r",sort=sort,status="error",preload=reader)
                    self.assertEqual(hot["linkages"],cold["linkages"])

    def test_status_sort_counts_and_safe_log_http_routes(self):
        ids=self.candidates(["linked","review_error","confirmed_unmatched","query_error","pixel_vetoed"])
        log = link_activity.directory()
        log.mkdir(exist_ok=True)
        (log/"catalog.log").write_text("private-prefix"+"x"*70000+"\nlatest catalog line\n",encoding="utf8")
        link_activity.event("link-run","窗口已完成")
        with survey.ViewerServer(("127.0.0.1",0)) as server:
            thread=Thread(target=server.serve_forever,daemon=True)
            thread.start()
            base=f"http://127.0.0.1:{server.server_port}"
            try:
                def get(path):
                    with urlopen(base+path,timeout=5) as response:
                        return json.load(response)
                data=get("/api/linkages?run=r&status=error&sort=rms")
                self.assertEqual(data["preload"]["total"],len(ids))
                self.assertEqual(get("/api/linkages/preload")["total"],len(ids))
                self.assertEqual(get("/api/linkages?run=r&sort=points")["total"],len(ids))
                self.assertIn("storage",data)
                with patch("catalog_view.usage",side_effect=AssertionError("blocked on storage")):
                    quick=get("/api/linkages?run=r&status=error&sort=rms&usage=0")
                self.assertNotIn("storage",quick)
                self.assertEqual(quick["linkages"],data["linkages"])
                result=get("/api/linkages?run=r&usage=0&q="+ids[3])
                self.assertEqual([row["linkage_id"] for row in result["linkages"]],[ids[3]])
                self.assertEqual([r["linkage_id"] for r in data["linkages"]],[ids[1],ids[3]])
                self.assertEqual((data["total"],data["status_counts"]["all"],data["status_counts"]["rejected"]),(2,5,1))
                self.assertEqual(get("/api/linkages")["linkages"][0]["linkage_id"],ids[2])
                self.assertEqual(get("/api/linkages/logs?category=catalog&tail=2")["entries"][0]["message"],"latest catalog line")
                link_activity.event("catalog","ITF 开始摄取")
                link_activity.event("catalog","old ingest finished")
                link_activity.event("catalog","MPCORB 开始摄取")
                link_activity.event("catalog","current legacy ingest")
                with urlopen(base+"/api/linkages/log-download?category=catalog") as response:
                    legacy=response.read()
                    self.assertIn(b"current legacy ingest",legacy)
                    self.assertNotIn(b"old ingest finished",legacy)
                old=link_activity.begin("catalog")
                link_activity.event("catalog","previous job",task=old)
                task=link_activity.begin("catalog")
                link_activity.event("catalog","current input",task=task)
                body=b"start of worker output\n"+b"x"*75000+b"\nworker finished\n"
                (log/f"catalog-{task}.log").write_bytes(body)
                with urlopen(base+"/api/linkages/log-download?category=catalog") as response:
                    download=response.read()
                    self.assertEqual(len(download),int(response.headers['Content-Length']))
                    self.assertIn('attachment',response.headers['Content-Disposition'])
                    self.assertIn(body,download)
                    self.assertIn(b"current input",download)
                    self.assertNotIn(b"previous job",download)
                    self.assertNotIn(b"private-prefix",download)
                for path in ("/api/linkages/logs?category=..%2Fcatalog","/api/linkages/logs?tail=0",
                             "/api/linkages/log-download?category=unknown",
                             "/api/linkages?sort=bogus","/api/linkages?status=bogus"):
                    with self.assertRaises(HTTPError) as error:
                        get(path)
                    self.assertEqual(error.exception.code,400)
                for path in ("review-pause","review-retry","review-one"):
                    req=Request(base+"/api/linkages/"+path,data=b'{"name":"r"}',
                                headers={"Content-Type":"application/json","Origin":"https://invalid.example"})
                    with self.assertRaises(HTTPError) as error:
                        urlopen(req)
                    self.assertEqual(error.exception.code,403)
                with patch.object(link_workspace,"launch",return_value={"status":"queued"}) as launch:
                    req=Request(base+"/api/linkages/review-retry",data=b'{"name":"r"}',
                                headers={"Content-Type":"application/json","Origin":base})
                    with urlopen(req) as reply:
                        self.assertEqual(json.load(reply)["status"],"queued")
                    self.assertTrue(launch.call_args.args[1]["retry_only"])
                    req.data=json.dumps({"name":"r","settings":{"images_only":True,"downloads":2}}).encode()
                    with urlopen(req) as reply:
                        self.assertEqual(json.load(reply)["status"],"queued")
                    self.assertTrue(launch.call_args.args[1]["images_only"])
                    self.assertEqual(launch.call_args.args[1]["downloads"],2)
            finally:
                server.shutdown()
                thread.join()

    def test_catalog_bytes_and_real_cone_denominator(self):
        import gzip
        file=store.DATA/"mini.gz"
        with gzip.open(file,"wt",encoding="ascii") as stream:
            stream.write("\n".join(self.sample["observations"])+"\n")
        args=Namespace(file=file,stations="F51",start=None,end=None)
        catalog_sources.run_job("itf",catalog_sources._itf_cli,args)
        recent=link_workspace.page()["catalog_jobs"][0]["counts"]
        self.assertEqual((recent["unit"],recent["current"],recent["total"],recent["percent"]),
                         ("bytes",file.stat().st_size,file.stat().st_size,100))
        args=Namespace(ra=None,dec=None,radius=.5,ecl_lon="0:1",ecl_lat="0:1",workers=2,file=None)
        with patch.object(catalog_sources,"_query_tile",return_value=[]):
            catalog_sources.run_job("ps1",catalog_sources._ps1_cli,args)
            args.ecl_lon="0:2"
            catalog_sources.run_job("ps1",catalog_sources._ps1_cli,args)
        recent=link_workspace.page()["catalog_jobs"][0]["counts"]
        self.assertEqual(recent["unit"],"cones")
        self.assertEqual(recent["current"],recent["total"])
        self.assertEqual(recent["completed"]+recent["skipped"],len(list(catalog_sources.tile_centres(args))))
        cli=link_workspace._arguments("ingest-ps1",dict(mode="grid",ecl_lon="12:13",ecl_lat="-2:2",radius=.25,workers=3))
        self.assertIn("--ecl-lat=-2:2",cli)
        self.assertIn(str(file),link_workspace._arguments("ingest-ps1",dict(mode="csv",file=str(file))))
        self.assertEqual(link_workspace._arguments('import-known-observations',{'file':str(file)}),
                         ['import-known-observations','--file',str(file.resolve())])

    def test_published_import_allows_progress_writes_and_keeps_failed_input_atomic(self):
        import argparse
        import known_filter
        parser=argparse.ArgumentParser()
        known_filter.register_cli(parser.add_subparsers())
        file=store.DATA/'published.obs'
        rows=self.sample['observations'][:2]
        args=parser.parse_args(['import-known-observations','--file',str(file)])
        progress=catalog_sources.job_progress
        def heartbeat(counts,**kwargs):
            progress(counts,**dict(kwargs,force=True))
        with patch.object(catalog_sources,'job_progress',side_effect=heartbeat):
            file.write_text((rows[0]+'\n')*4096+rows[1]+'\n')
            self.assertEqual(args.link_action(args)['added'],2)
            self.assertEqual(args.link_action(args)['added'],0)
            file.write_text((self.sample['observations'][2]+'\n')*4096+rows[0][:32]+'bad coordinate'.ljust(12)[:12]+rows[0][44:]+'\n')
            with self.assertRaises(ValueError):
                args.link_action(args)
        with closing(link_db.connect()) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM historical_astrometry').fetchone()[0],2)
            self.assertEqual(catalog_sources.recent_jobs(db)[0]['status'],'error')
