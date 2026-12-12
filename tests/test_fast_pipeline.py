import json
import sys
import tempfile
import threading
import time
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import numpy as np
from PIL import Image
from archive import fits, WCS
import ledger
import matrix_review
import motion
import store
import transfers
import campaign
import review_task


class FastPipelineTests(unittest.TestCase):
    def setUp(self):
        tmp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "DATA", Path(tmp)))
        self.db = self.enterContext(closing(ledger.Ledger()))

    def group(self, index, n=4, *, proposal=True, screened=True):
        size = 96
        ra, dec = 100 + index * 0.1, 2.0
        times = [0, 12, 33, 45][:n]
        wcs = WCS(naxis=2)
        wcs.wcs.ctype = ["RA---TAN", "DEC--TAN"]
        wcs.wcs.crval = [ra, dec]
        wcs.wcs.crpix = [48, 48]
        wcs.wcs.cdelt = [-0.25 / 3600, 0.25 / 3600]
        frames, points = [], []
        for k, minute in enumerate(times):
            fid = f"f{k + 1:02}"
            jd = 2455510.5 + minute / 1440
            frames.append(
                {
                    "id": fid,
                    "filename": f"/archive/{index}-{k}.fits",
                    "exposure": f"exp-{k}",
                    "shortname": f"exp-{k}",
                    "filter": "i",
                    "mjd": jd - 2400000.5,
                    "jd_utc": jd,
                    "utc": f"2010-11-10T00:{minute:02}:00Z",
                    "width": size,
                    "height": size,
                    "wcs": dict(wcs.to_header()),
                    "source_url": "https://example.invalid",
                }
            )
            points.append(
                {"frame_id": fid, "x": 18 + minute * 0.9, "y": 23 + minute * 0.25, "snr": 10.0}
            )
        sequence = {
            "ra": ra,
            "dec": dec,
            "frames": frames,
            "night": "2010-11-10",
            "skycell": "1200.012",
        }
        gid = self.db.claim("test", index, sequence, size)
        g = {
            **sequence,
            "id": gid,
            "size": size,
            "created": store.now(),
            "released": False,
            "field_role": "search",
            "reviewed": False,
            "candidates": [],
            "note": "",
        }
        if screened:
            tracks = (
                [{"id": "T001", "observations": points[:3], "rms_px": 0.05}] if proposal else []
            )
            g["screening"] = {
                "id": "screen-" + gid,
                "at": store.now(),
                "version": motion.VERSION,
                "tracks": tracks,
            }
        store.save_group(g)
        yy, xx = np.mgrid[:size, :size]
        for k, (frame, p) in enumerate(zip(frames, points)):
            rng = np.random.default_rng(index * 10 + k)
            data = rng.normal(0, 2, (size, size))
            for x, y, flux in [(65, 30, 60), (36, 80, 50)] + (
                [(p["x"], p["y"], 45)] if proposal else []
            ):
                data += flux * np.exp(-((xx - x) ** 2 + (yy - y) ** 2) / (2 * 1.5**2))
            folder = store.directory(gid)
            fits.PrimaryHDU(data[::-1].astype(np.float32), header=wcs.to_header()).writeto(
                folder / (frame["id"] + ".fits")
            )
            Image.fromarray(np.clip(data * 4 + 12, 0, 255).astype("uint8")).save(
                folder / (frame["id"] + ".png")
            )
        return gid

    def test_detector_finds_motion_on_irregular_epochs_removes_fixed_stars(self):
        gid = self.group(1, screened=False)
        tracks = motion.prepare(gid)["screening"]["tracks"]
        self.assertEqual(len(tracks), 1)
        self.assertLess(abs(tracks[0]["observations"][0]["x"] - 18), 1)
        self.assertLess(abs(tracks[0]["observations"][-1]["y"] - 34.25), 1)
        static = self.group(2, proposal=False, screened=False)
        with patch("review.invoke_images", side_effect=AssertionError("no model for empty fields")):
            matrix_review.review_groups([static])
        self.assertIsNone(store.group(static)["review"]["model"])
        campaign.finish_result(self.db, static)
        self.assertFalse(any(p.exists() for p in store._image_paths(store.group(static))))
        self.assertTrue(self.db.occupied(100.2, 2.0, 96))

    def test_split_search_counts_queued_fields_once_and_reviews_only_the_selected_groups(self):
        empty = self.group(1, proposal=False)
        positives = [self.group(2), self.group(3)]
        for gid in [empty, *positives]:
            self.db.update(gid, "ready", campaign.COVERAGE_DETAIL + "100%")
        with (patch("review.invoke_images", side_effect=AssertionError("FITS stage called Sol")),
              patch("review.verify", side_effect=AssertionError("FITS stage called SkyBoT")),
              patch("archive.discover", side_effect=AssertionError("target exceeded"))):
            state = campaign.execute("test", 3, 128, 1)
            self.assertEqual((state["completed"], state["reviewed"], state["awaiting_sol"], state["sol_attempts"]), (3, 1, 2, 0))
            self.assertEqual(campaign.execute("test", 3, 128, 1, mode="screen")["completed"], 3)
        store.prune_reviewed()
        self.assertFalse(any(p.exists() for p in store._image_paths(store.group(empty))))
        for gid in positives:
            self.assertTrue(all(p.exists() for p in store._image_paths(store.group(gid))))
        self.assertEqual(campaign.queue_summary(), {"groups": 2, "awaiting_sol": 2, "tracks": 2, "awaiting_check": 0})

        def ephemeris(point, radius):
            obj = {"ra": point["ra"], "dec": point["dec"], "number": "1", "name": "fixture",
                   "separation_arcsec": 0, "position_error_arcsec": 0}
            return dict(point, status="ok", objects=[obj])

        moving = {"decisions": [{"cell": 1, "verdict": "moving", "reason": "fixture", "supported_epochs": [1, 2, 3]}]}
        with (patch("motion.prepare", side_effect=AssertionError("review rescreened")),
              patch("screening.ScreenPool", side_effect=AssertionError("review allocated FITS workers")),
              patch("store.acquire", side_effect=AssertionError("review downloaded")),
              patch("review.invoke_images", return_value=moving) as sol,
              patch("verification._query", side_effect=ephemeris) as skybot):
            result = review_task.execute("sol-first", limit=1, slots=20)
            self.assertEqual((result["status"], result["completed"], result["reviewed"], result["known"]), ("complete", 1, 1, 1))
            self.assertEqual((sol.call_count, skybot.call_count, result["model"], result["effort"]), (1, 3, "gpt-6.2-sol", "max"))
        selected = store.read_json(campaign.folder("sol-first", "review") / "groups.json")[0]["gid"]
        self.assertEqual(store.group(selected)["retention"]["kept_frames"], ["f01","f02","f03"])
        self.assertEqual(campaign.queue_summary()["groups"], 1)
        with patch("review.invoke_images", side_effect=lambda paths, prompt, *args, **kw: self._reject(prompt)), patch("review.verify") as check:
            rejected = review_task.execute("sol-next", slots=1)
            self.assertEqual((rejected["target"], rejected["completed"], rejected["candidates"]), (1, 1, 0))
            check.assert_not_called()
        self.assertFalse(any(p.exists() for p in store._image_paths(store.group(next(g for g in positives if g != selected)))))
        progress = campaign.progress("test")
        self.assertEqual((progress["completed"], progress["reviewed"], progress["matrix_groups"], progress["known"]), (3, 3, 2, 1))
        self.assertEqual(campaign.queue_summary()["groups"], 0)

    def test_review_resume_retries_failed_skybot_without_another_model_call(self):
        gid = self.group(1)
        self.db.enqueue_screen(store.group(gid))
        moving = {"decisions":[{"cell":1, "verdict":"moving", "reason":"fixture", "supported_epochs":[1,2,3]}]}
        check = campaign.check_candidates
        with (patch("review.invoke_images", return_value=moving),
              patch("campaign.check_candidates", side_effect=lambda g: check(g, (0,))),
              patch("verification._query", side_effect=lambda point, radius: dict(point, status="error", objects=[]))):
            result = review_task.execute("sol-retry", slots=1)
        self.assertEqual((result["status"], result["reviewed"], result["completed"], result["query_errors"]), ("interrupted", 1, 0, 1))
        self.assertEqual(campaign.queue_summary()["awaiting_check"], 1)
        with (patch("review.invoke_images", side_effect=AssertionError("duplicate paid review")),
              patch("verification._query", side_effect=lambda point, radius: dict(point, status="ok", objects=[]))):
            result = review_task.execute("sol-retry", resume=True)
        self.assertEqual((result["status"], result["completed"], result["unmatched"], result["sol_attempts"]), ("complete", 1, 1, 0))
        self.assertEqual(campaign.queue_summary()["groups"], 0)

    def test_throughput_uses_only_completions_in_the_current_run(self):
        with patch("campaign.time.monotonic", return_value=140):
            speed = campaign.run_speed(100, 550, 560)
            self.assertEqual((speed["groups_per_second"], speed["seconds_per_group"]), (.25, 4))
            idle = campaign.run_speed(100, 560, 560)
            self.assertEqual((idle["groups_per_second"], idle["seconds_per_group"]), (0, None))

    def test_screen_workers_overlap_and_release_out_of_order_with_one_archive_worker(self):
        from concurrent.futures import ThreadPoolExecutor

        slow, fast, third = [self.group(i, proposal=False, screened=False) for i in range(3)]
        for gid in (slow, fast, third):
            self.db.update(gid, "ready", campaign.COVERAGE_DETAIL + "100.0%")

        def wait_for(run, predicate):
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline:
                if predicate():
                    return
                if run.done():
                    self.fail(f"Campaign stopped early: {run.result()}")
                time.sleep(.05)
            self.fail(f"Screening did not advance: {campaign.progress('test')}")

        with (patch("review.invoke_images", side_effect=AssertionError("empty group sent to Sol")),
              patch("archive.discover", side_effect=AssertionError("target overshot")),
              ThreadPoolExecutor(1) as runner):
            with store.hold_images(slow):
                with store.hold_images(fast):
                    run = runner.submit(campaign.execute, "test", 3, 128, 1, downloads=1,
                                        screen_workers=2, sol_concurrency=1)
                    wait_for(run, lambda: (campaign.progress("test") or {}).get("screen_active") == 2)
                wait_for(run, lambda: (campaign.progress("test") or {}).get("completed") == 2)
                self.assertEqual(self.db.counts("test")["reviewed"], 2)
                for gid in (fast, third):
                    self.assertFalse(any(p.exists() for p in store._image_paths(store.group(gid))))
                self.assertTrue(all(p.is_file() for p in store._image_paths(store.group(slow))))
            result = run.result(timeout=15)
            resumed = campaign.execute("test", 3, 128, 1)
        self.assertEqual((result["completed"], result["program_only"], result["sol_attempts"]), (3, 3, 0))
        self.assertEqual((result["screen_peak"], result["screen_active"], result["screen_waiting"]), (2, 0, 0))
        self.assertEqual((resumed["screen_slots"], resumed["screen_peak"]), (2, 0))

    def test_manual_cli_releases_empty_before_slow_sol_and_retains_real_track(self):
        import survey

        full = self._many_tracks(16)
        empty = self.group(2, proposal=False, screened=False)
        moving = self.group(3, screened=False)
        expected = motion.detect(store.group(moving))["tracks"]
        self.assertEqual(len(expected), 1)
        receipts = []

        def vote(paths, prompt, schema, model, *, telemetry):
            decisions = self._reject(prompt)
            count = len(decisions["decisions"])
            receipts.append(count)
            if count == 16:
                deadline = time.monotonic() + 30
                while any(p.exists() for p in store._image_paths(store.group(empty))):
                    if time.monotonic() >= deadline:
                        self.fail("Empty field waited for a Sol reply before releasing pixels")
                    time.sleep(.05)
                with closing(ledger.Ledger()) as db:
                    self.assertIn(empty, [r["gid"] for r in db.rows("test", "reviewed")])
            else:
                self.assertTrue(all(p.is_file() for p in store._image_paths(store.group(moving))))
                decisions["decisions"][0].update(verdict="moving", supported_epochs=[1, 2, 3])
            return decisions

        args = ["survey.py", "review", full, empty, moving, empty,
                "--screen-workers", "2", "--sol-concurrency", "1"]
        with patch.object(sys, "argv", args), patch("review.invoke_images", side_effect=vote):
            self.assertCountEqual(survey.main()["completed"], [full, empty, moving])
            self.assertCountEqual(survey.main()["completed"], [full, empty, moving])
        self.assertEqual(receipts, [16, 1])
        g = store.group(moving)
        self.assertEqual(g["screening"]["tracks"], expected)
        self.assertEqual(g["candidates"][0]["status"], "pending")
        self.assertEqual(g["retention"]["kept_frames"], ["f01", "f02", "f03", "f04"])
        self.assertEqual(self.db.counts("test")["reviewed"], 3)

    def test_failed_screen_keeps_inputs_and_resume_reuses_its_finished_neighbor(self):
        broken = self.group(1, proposal=False, screened=False)
        intact = self.group(2, proposal=False, screened=False)
        path = store.directory(broken) / "f01.fits"
        original = path.read_bytes()
        with fits.open(path, mode="update", memmap=False) as hdus:
            hdus[0].data[:] = 0
        with patch("review.invoke_images", side_effect=AssertionError("unexpected Sol call")):
            with self.assertRaisesRegex(RuntimeError, broken):
                campaign.execute("test", 2, 128, 1, screen_workers=2)
            interrupted = campaign.progress("test")
            self.assertEqual((interrupted["status"], interrupted["completed"]), ("interrupted", 1))
            self.assertTrue(all(p.is_file() for p in store._image_paths(store.group(broken))))
            self.assertNotIn("screening", store.group(broken))
            self.assertTrue(store.group(intact)["released"])
            proof = store.group(intact)["review"]["id"]
            path.write_bytes(original)
            result = campaign.execute("test", 2, 128, 1)
        self.assertEqual((result["program_only"], result["matrix_calls"]), (2, 0))
        self.assertEqual(proof, store.group(intact)["review"]["id"])

    def test_sixteen_cells_and_unequal_epochs_then_restore_without_another_call(self):
        ids = [self.group(i, 3 if i % 2 else 4) for i in range(17)]
        sizes = []

        def vote(paths, prompt, schema, model, *, telemetry):
            meta = json.loads(prompt.split("Fields follow: ")[-1])
            self.assertEqual(model, "gpt-6.2-sol")
            with Image.open(paths[0]) as image:
                self.assertEqual(image.width, 4 * (max(m["width"] for m in meta) + 2))
            sizes.append(len(meta))
            return {
                "decisions": [
                    {
                        "cell": m["cell"],
                        "verdict": "suspect" if m["cell"] == 1 else "reject",
                        "reason": "test evidence",
                        "supported_epochs": [1, 2],
                    }
                    for m in meta
                ]
            }

        with patch("review.invoke_images", side_effect=vote):
            finished = matrix_review.review_groups(ids, full_only=True)
            self.assertEqual(len(finished), 16)
            matrix_review.review_groups(ids)
            matrix_review.review_groups(ids)
        self.assertEqual(sizes, [16, 1])
        self.assertFalse(list((store.DATA / "groups").glob(".matrix-*")))
        with closing(matrix_review.database()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM matrix_votes").fetchone()[0], 17)
            for row in db.execute("SELECT result FROM matrix_votes"):
                self.assertEqual(json.loads(row["result"])["reasoning_effort"], "max")

    def test_invalid_reply_does_not_drop_a_cell_or_remove_images(self):
        ids = [self.group(1), self.group(2)]
        with patch("sol_traffic.time.sleep"), patch(
            "review.invoke_images", return_value={"decisions": [{"cell": 1, "verdict": "reject"}]}
        ):
            with self.assertRaisesRegex(ValueError, "Incomplete"):
                matrix_review.review_groups(ids)
        for gid in ids:
            self.assertFalse(store.group(gid)["reviewed"])
            self.assertTrue(all(p.is_file() for p in store._image_paths(store.group(gid))))

    def test_uniform_matrix_pastes_each_original_crop_at_native_scale(self):
        import io
        ids = [self.group(i) for i in range(6)]
        inputs = []
        for i, gid in enumerate(ids):
            g = store.group(gid)
            tr = g["screening"]["tracks"][0]
            tr["observations"][-1]["x"] = 35 + i * 7
            tr["observations"][-1]["y"] = 76 - i * 6
            inputs.append((g, tr))
        images, metadata = matrix_review.render(inputs)
        sx = max(m["width"] for m in metadata) + 2
        sy = max(m["height"] for m in metadata) + matrix_review.HEADER + 2
        for k, png in enumerate(images):
            with Image.open(io.BytesIO(png)) as plate:
                self.assertEqual(plate.size, (4 * sx, 4 * sy))
                for i, (g, tr) in enumerate(inputs):
                    m = metadata[i]
                    x, y = (i % 4)*sx + 1, (i // 4)*sy + 1 + matrix_review.HEADER
                    actual = plate.crop((x, y, x+m["width"], y+m["height"]))
                    with Image.open(store.directory(g["id"]) / (g["frames"][k]["id"] + ".png")) as im:
                        self.assertEqual(actual.tobytes(), im.crop(matrix_review.bounds(g,tr)).tobytes())

    def test_committed_matrix_receipts_survive_interrupted_group_finalization(self):
        gid = self.group(2)
        response = {"decisions":[{"cell":1,"verdict":"reject","reason":"fixed source","supported_epochs":[]}]}
        with patch("review.invoke_images", return_value=response), patch.object(
            matrix_review, "_finish_visual", side_effect=OSError("interrupted")
        ):
            with self.assertRaisesRegex(OSError, "interrupted"):
                matrix_review.review_groups([gid])
        self.assertFalse(store.group(gid)["reviewed"])
        with patch("review.invoke_images", side_effect=AssertionError("paid twice")):
            matrix_review.review_groups([gid])
        self.assertTrue(store.group(gid)["reviewed"])
        self.assertEqual(store.group(gid)["review"]["stage"],"matrix")

    def _many_tracks(self, count):
        gid = self.group(1)
        g = store.group(gid)
        sample = g["screening"]["tracks"][0]
        g["screening"]["tracks"] = [{**sample, "id": f"T{i:03d}"} for i in range(count)]
        store.save_group(g)
        return gid

    @staticmethod
    def _reject(prompt):
        cells = json.loads(prompt.split("Fields follow: ")[-1])
        return {
            "decisions": [
                {
                    "cell": c["cell"],
                    "verdict": "reject",
                    "reason": "fixture",
                    "supported_epochs": [],
                }
                for c in cells
            ]
        }

    def test_free_slot_gets_next_matrix_while_slow_first_matrix_is_still_running(self):
        gid = self._many_tracks(49)
        lock = threading.Lock()
        third = threading.Event()
        started = []

        def vote(paths, prompt, schema, model, *, telemetry):
            with lock:
                started.append(len(json.loads(prompt.split("Fields follow: ")[-1])))
                number = len(started)
            if number == 1:
                self.assertTrue(third.wait(8), "next batch waited for the slow request")
            if number == 3:
                third.set()
            return self._reject(prompt)

        with patch("review.invoke_images", side_effect=vote):
            self.assertEqual(matrix_review.review_groups([gid], concurrency=2), [gid])
        self.assertCountEqual(started, [16, 16, 16, 1])
        with closing(matrix_review.database()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM matrix_votes").fetchone()[0], 49)
            self.assertEqual(
                db.execute("SELECT count(*) FROM sol_batches WHERE status='complete'").fetchone()[
                    0
                ],
                4,
            )

    def test_failed_matrix_does_not_resubmit_its_successful_neighbor(self):
        gid = self._many_tracks(32)
        started = []
        lock = threading.Lock()
        both_dispatched = threading.Barrier(2, timeout=6)

        def some_fail(paths, prompt, schema, model, *, telemetry):
            with lock:
                started.append(1)
                first = len(started) == 1
            both_dispatched.wait()
            if first:
                raise RuntimeError("insufficient_quota")
            return self._reject(prompt)

        with (
            patch("review.invoke_images", side_effect=some_fail),
            self.assertRaisesRegex(RuntimeError, "quota"),
        ):
            matrix_review.review_groups([gid], concurrency=2)
        with closing(matrix_review.database()) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM matrix_votes").fetchone()[0], 16)
        with patch(
            "review.invoke_images", side_effect=lambda p, q, s, m, **kw: self._reject(q)
        ) as call:
            self.assertEqual(matrix_review.review_groups([gid], concurrency=2), [gid])
        self.assertEqual(call.call_count, 1)
        self.assertEqual(len(store.group(gid)["review"]["matrix_calls"]), 2)

    def test_competing_coordinator_keeps_active_images_and_reuses_receipts(self):
        from concurrent.futures import ThreadPoolExecutor

        gid = self.group(2)
        entered, release = threading.Event(), threading.Event()

        def pending(paths, prompt, schema, model, *, telemetry):
            entered.set()
            self.assertTrue(release.wait(8))
            self.assertTrue(all(p.is_file() for p in paths))
            return self._reject(prompt)

        with (
            patch("review.invoke_images", side_effect=pending) as invoke,
            ThreadPoolExecutor(1) as worker,
        ):
            first = worker.submit(matrix_review.review_groups, [gid])
            try:
                self.assertTrue(entered.wait(8))
                matrix_review.recover_inputs()
                with closing(matrix_review.MatrixQueue(2)) as other:
                    other.add(store.group(gid))
                    self.assertFalse(other.pump(tail=True, block=False))
                    release.set()
                    self.assertEqual(first.result(timeout=10), [gid])
                    self.assertTrue(other.pump(tail=True))
                    self.assertEqual(other.finished, [gid])
                    self.assertFalse(other.pool.jobs)
            finally:
                release.set()
            self.assertEqual(invoke.call_count, 1)

    def test_twenty_requests_independent_of_single_download_and_field_worker(self):
        gid = self._many_tracks(320)
        barrier = threading.Barrier(20, timeout=18)

        def vote(paths, prompt, schema, model, *, telemetry):
            barrier.wait()
            return self._reject(prompt)

        with (
            patch.object(campaign, "run_tile", return_value=gid),
            patch("review.invoke_images", side_effect=vote),
        ):
            result = campaign.execute("test", 1, 128, 1, downloads=1, sol_concurrency=20, mode="combined")
        self.assertEqual(
            (result["sol_slots"], result["sol_peak"], result["download_slots"]), (20, 20, 1)
        )
        self.assertEqual(
            (result["completed"], result["matrix_calls"], result["sol_attempts"]), (1, 20, 20)
        )
        self.assertTrue(store.group(gid)["released"])
        self.assertEqual(store.inventory(), (0, 0))

    def test_rate_limit_retry_is_recorded_and_committed_once(self):
        import sol_traffic
        gid = self.group(4)
        attempts = []
        def limited_once(paths, prompt, schema, model, *, telemetry):
            attempts.append(time.monotonic())
            if len(attempts) == 1:
                telemetry["rate_limit_signals"] = 1
                raise sol_traffic.RateLimited("HTTP 429", delay=.1)
            return self._reject(prompt)
        with patch("review.invoke_images", side_effect=limited_once), patch("sol_traffic.random.uniform", return_value=0):
            matrix_review.review_groups([gid], concurrency=8)
        with closing(matrix_review.database()) as db:
            statuses = list(db.execute("SELECT status,retry_delay,cli_limit_signals FROM sol_attempts ORDER BY attempt"))
            self.assertEqual([r["status"] for r in statuses], ["rate_limited","ok"])
            self.assertEqual(statuses[0]["cli_limit_signals"], 1)
            self.assertGreaterEqual(attempts[1] - attempts[0], statuses[0]["retry_delay"] - .02)
            self.assertEqual(db.execute("SELECT count(*) FROM matrix_votes").fetchone()[0], 1)

    def test_retention_prunes_only_non_candidate_frames_and_is_retryable(self):
        gid = self.group(3)
        g = store.group(gid)
        g.update(
            reviewed=True,
            review={"id": "checked", "at": store.now(), "model": "gpt-6.2-sol"},
            candidates=[{"observations": g["screening"]["tracks"][0]["observations"]}],
        )
        store.save_group(g)
        self.assertEqual(store.retain_candidates(gid)["files"], 2)
        self.assertTrue((store.directory(gid) / "f03.fits").is_file())
        self.assertFalse((store.directory(gid) / "f04.fits").exists())
        self.assertEqual(store.retain_candidates(gid)["files"], 0)
        self.assertEqual(len(store.group(gid)["frames"]), 4)
        g = store.group(gid)
        g["candidates"][0]["follow_up"] = {"status": "rejected_artifact"}
        store.save_group(g)
        self.assertEqual(store.retain_candidates(gid)["files"], 6)

    def test_transfer_pool_is_shared_and_preserves_exposure_order(self):
        from concurrent.futures import ThreadPoolExecutor

        lock = threading.Lock()
        count = peak = 0

        def transfer(value):
            nonlocal count, peak
            with transfers.http_slot():
                with lock:
                    count += 1
                    peak = max(peak, count)
                time.sleep(0.025 if value % 2 == 0 else 0.01)
                with lock:
                    count -= 1
            return value

        def fetch(ids):
            return list(transfers.ordered(transfer, ids))

        with transfers.session(3), ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(
                list(pool.map(fetch, ([3, 2, 1, 0], [7, 6, 5, 4]))), [[3, 2, 1, 0], [7, 6, 5, 4]]
            )
        self.assertEqual(peak, 3)

    def test_campaign_downloads_more_fields_while_sol_reviews_and_flushes_tail(self):
        # All inputs live in a temp store. Only discovery is exchanged for a prefetched fixture.
        ids = [self.group(i, proposal=i < 18) for i in range(24)]
        entered, prefetch = threading.Event(), threading.Event()
        calls = []

        def worker(name, size, row, reclaim):
            gid, index = row["gid"], row["tile_index"]
            if index >= 16:
                if not entered.wait(10):
                    raise AssertionError(
                        "Did not dispatch full matrix before reaching end of survey"
                    )
                prefetch.set()
            with closing(ledger.Ledger()) as db:
                db.update(gid, "ready")
                g = store.group(gid)
                if not g["screening"]["tracks"]:
                    matrix_review.finish_empty(g)
                    campaign.finish_result(db, gid)
            return gid

        def decide(paths, prompt, schema, model, *, telemetry):
            count = len(json.loads(prompt.split("Fields follow: ")[-1]))
            calls.append(count)
            entered.set()
            self.assertTrue(prefetch.wait(10))
            return {
                "decisions": [
                    {
                        "cell": i + 1,
                        "verdict": "reject",
                        "reason": "background",
                        "supported_epochs": [],
                    }
                    for i in range(count)
                ]
            }

        with (
            patch.object(campaign, "run_tile", side_effect=worker),
            patch("review.invoke_images", side_effect=decide),
        ):
            state = campaign.execute("test", 24, 128, 4, mode="combined")
        self.assertEqual(calls, [16, 2])
        self.assertEqual(
            (
                state["completed"],
                state["program_only"],
                state["matrix_groups"],
                state["matrix_calls"],
            ),
            (24, 6, 18, 2),
        )
        self.assertEqual(store.inventory(), (0, 0))
        self.assertTrue(all(store.group(gid)["released"] for gid in ids))
        with patch("review.invoke_images", side_effect=AssertionError("duplicate review")):
            self.assertEqual(campaign.execute("test", 24, 128, 4)["completed"], 24)
