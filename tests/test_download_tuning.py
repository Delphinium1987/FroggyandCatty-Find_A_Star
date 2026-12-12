import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from queue import Empty, Queue
from unittest.mock import patch
from urllib.error import HTTPError

import campaign
import store
import transfers


class DownloadTuningTests(unittest.TestCase):
    def test_raise_and_lower_gate_without_cancelling_inflight_reads(self):
        window = transfers.DownloadWindow(1)
        entered = Queue()
        releases = [threading.Event() for _ in range(5)]

        def download(i):
            with window.slot("fitscut.cgi") as receipt:
                entered.put(i)
                self.assertTrue(releases[i].wait(4))
                receipt["bytes"] = 100

        with ThreadPoolExecutor(5) as pool:
            futures = [pool.submit(download, i) for i in range(5)]
            try:
                first = entered.get(timeout=2)
                with self.assertRaises(Empty):
                    entered.get(timeout=0.1)
                self.assertEqual(window.resize(3)["download_peak"], 1)
                second, third = entered.get(timeout=2), entered.get(timeout=2)
                self.assertEqual(window.snapshot()["download_active"], 3)
                self.assertEqual(window.resize(1)["download_peak"], 3)
                for i in (first, second):
                    releases[i].set()
                    futures[i].result(2)
                with self.assertRaises(Empty):
                    entered.get(timeout=0.1)
                releases[third].set()
                fourth = entered.get(timeout=2)
                releases[fourth].set()
                releases[entered.get(timeout=2)].set()
            finally:
                for event in releases:
                    event.set()
            for job in futures:
                job.result()
        s = window.snapshot()
        self.assertEqual(
            (s["archive_cutouts_received"], s["archive_bytes"], s["download_active"]), (5, 500, 0)
        )

    def test_archive_limit_signal_is_shared_and_reported(self):
        window = transfers.DownloadWindow(12)
        with self.assertRaises(HTTPError), window.slot("fitscut.cgi"):
            raise HTTPError("https://example.invalid", 429, "limited", {"Retry-After": "10"}, None)
        s = window.snapshot()
        self.assertEqual(
            (s["archive_429"], s["archive_errors"], s["archive_cutouts_received"]), (1, 1, 0)
        )
        self.assertGreater(s["archive_cooldown_seconds"], 9)

    def test_commands_only_update_the_matching_live_generation(self):
        with tempfile.TemporaryDirectory() as temp, patch.object(store, "DATA", Path(temp)):
            root = campaign.folder("trial")
            state = {"status": "running", "download_generation": "this-run"}
            store.atomic_json(root / "progress.json", state)
            store.atomic_json(root / "download-control.json", {"generation": "other", "slots": 6})
            with self.assertRaises(ValueError):
                campaign.set_downloads("trial", 12)
            store.atomic_json(
                root / "download-control.json", {"generation": "this-run", "slots": 6}
            )
            self.assertEqual(campaign.set_downloads("trial", 12)["slots"], 12)
            state["status"] = "paused"
            store.atomic_json(root / "progress.json", state)
            with self.assertRaises(ValueError):
                campaign.set_downloads("trial", 16)
            with self.assertRaises(ValueError):
                transfers.DownloadWindow(17)
