import json
import tempfile
import threading
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from pathlib import Path
from queue import Queue
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import campaign
import screening
import store
import survey


class WorkbenchControlsTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "DATA", Path(temporary)))
        server = self.enterContext(survey.ViewerServer(("127.0.0.1", 0)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.client = build_opener(ProxyHandler({}))

    def post(self, route, data, expected=200):
        request = Request(self.url + "/api/campaign/" + route, json.dumps(data).encode(),
                          {"Content-Type": "application/json", "Origin": self.url})
        if expected != 200:
            with self.assertRaises(HTTPError) as error:
                self.client.open(request, timeout=5)
            self.assertEqual(error.exception.code, expected)
            error.exception.close()
            return None
        with self.client.open(request, timeout=5) as response:
            return json.load(response)

    def test_start_dispatches_selected_target_and_limits_once(self):
        settings = {"tile_slots": 8, "download_slots": 16, "screen_slots": 4, "sol_slots": 20}
        request = {"target": 12, "name": None, "generation": None, "changes": settings}
        with patch.object(survey.subprocess, "Popen") as launch:
            launch.return_value.poll.return_value = None
            pending = self.post("start", request)["batch"]
            self.assertEqual((pending["name"], pending["status"], pending["target"]), ("blind-12", "starting", 12))
            args = launch.call_args.args[0]
            self.assertEqual(args[args.index("campaign"):], ["campaign", "blind-12", "--target", "12", "--size", "320",
                "--workers", "8", "--downloads", "16", "--screen-workers", "4", "--sol-concurrency", "20"])
            self.post("start", request, expected=409)
            launch.assert_called_once()

    def test_apply_settings_pause_resume_and_stop_same_campaign(self):
        entered = Queue()
        gate = threading.Event()
        exits = 0
        counter_lock = threading.Lock()

        def tile(*_):
            entered.put(None)
            if not gate.wait(8):
                raise RuntimeError("Timed out waiting for the test to release this field")
            nonlocal exits
            with counter_lock:
                exits += 1
                if exits > 4:
                    raise RuntimeError("New fields were dispatched while winding down")

        tuned = {"tile_slots": 2, "download_slots": 3, "screen_slots": 2, "sol_slots": 5}
        with patch.object(campaign, "run_tile", side_effect=tile), ThreadPoolExecutor(1) as pool:
            try:
                running = pool.submit(campaign.execute, "test", 8, 320, 1, 1, 1, 1)
                entered.get(timeout=5)
                prior = campaign.progress("test")
                selection = {"name": "test", "generation": prior["download_generation"]}
                self.post("concurrency", {**selection, "generation": "stale", "changes": tuned}, expected=409)
                self.assertEqual(self.post("concurrency", {**selection, "changes": tuned})["settings"], tuned)
                entered.get(timeout=5)
                self.post("action", {**selection, "action": "pause"})
                gate.set()
                paused = running.result(8)
                self.assertEqual((paused["status"], paused["target"], paused["completed"]), ("paused", 8, 0))
                self.assertTrue(all(paused[field] == value for field, value in tuned.items()))
                self.assertEqual(exits, 2)

                gate.clear()
                resumed = pool.submit(campaign.execute, "test", 8, 320)
                entered.get(timeout=5)
                entered.get(timeout=5)
                selection["generation"] = campaign.progress("test")["download_generation"]
                self.assertNotEqual(selection["generation"], prior["download_generation"])
                self.post("action", {**selection, "action": "stop"})
                gate.set()
                stopped = resumed.result(8)
                self.assertEqual((stopped["status"], stopped["target"], exits), ("stopped", 8, 4))
            finally:
                gate.set()

    def test_fits_lower_limit_keeps_running_tasks_and_holds_pending_group(self):
        with patch.object(screening, "ProcessPoolExecutor") as executor, patch.object(store, "group", side_effect=str):
            executor.return_value.submit.side_effect = lambda *_: Future()
            pool = screening.ScreenPool(2)
            self.addCleanup(pool.close)
            for group in ("a", "b", "c", "d"):
                pool.submit(group)
            first, second = pool.jobs
            self.assertEqual(pool.pending, 4)
            pool.resize(1)
            first.set_result(None)
            self.assertEqual(pool.collect(first), "a")
            self.assertEqual(list(pool.jobs.values()), ["b"])
            second.set_result(None)
            self.assertEqual(pool.collect(second), "b")
            self.assertEqual(list(pool.jobs.values()), ["c"])
            pool.resize(2)
            self.assertEqual(list(pool.jobs.values()), ["c", "d"])
