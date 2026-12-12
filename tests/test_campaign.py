import csv
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import campaign
import ledger
import store


class CampaignTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = patch.object(store, "DATA", Path(tmp.name))
        root.start()
        self.addCleanup(root.stop)
        self.name = "blind-test"

    def make_group(self, db, index=None, reviewed=True, candidates=None):
        index = db.take_index(self.name) if index is None else index
        ra, dec = ledger.position(index)
        frames = [dict(filename=f"/field/{index}-{i}.fits", shortname=f"{index}-{i}.fits",
                       filter="i", mjd=55000 + i / 60) for i in range(3)]
        seq = dict(ra=ra, dec=dec, night="2009-07-01", skycell="1000.011", frames=frames)
        gid = db.claim(self.name, index, seq, 256)
        self.assertIsNotNone(gid)
        g = dict(id=gid, created=store.now(), reviewed=reviewed, released=False, candidates=candidates or [],
                 ra=ra, dec=dec, night=seq["night"], skycell=seq["skycell"], size=256, field_role="search",
                 frames=[dict(f, id=f"f{i}", exposure=f["shortname"], utc=f"2009-07-01T00:0{i}:00Z",
                              jd_utc=f["mjd"] + 2400000.5) for i, f in enumerate(frames)])
        if reviewed:
            g["review"] = dict(id=f"r-{index}", model="gpt-6.2-astra", method="test", at=store.now())
        store.save_group(g)
        return seq, g

    def complete_tile(self, *args):
        with closing(ledger.Ledger()) as db:
            _, g = self.make_group(db)
            db.finish(g["id"], g)
        return g["id"]

    def test_worker_count_cannot_overshoot_goal_or_rereview_on_resume(self):
        with patch.object(campaign, "run_tile", side_effect=self.complete_tile) as work:
            self.assertEqual(campaign.execute(self.name, 3, 256, 8)["completed"], 3)
            self.assertEqual(campaign.execute(self.name, 3, 256, 8)["completed"], 3)
            self.assertEqual(work.call_count, 3)
        with closing(ledger.Ledger()) as db:
            self.assertEqual(db.counts(self.name)["reviewed"], 3)

    def test_final_totals_include_a_concurrent_astrometric_followup(self):
        with closing(ledger.Ledger()) as db:
            _, g = self.make_group(db, candidates=[{"id":"C01","status":"inconclusive"}])
            db.finish(g["id"],g)
        def finish_with_followup(*args):
            g["candidates"][0].update(status="known_match",
                verification={"status":"known_match","matched_object":"reference"})
            store.save_group(g)
            return self.complete_tile(*args)
        with patch.object(campaign,"run_tile",side_effect=finish_with_followup):
            state=campaign.execute(self.name,2,256,1)
        self.assertEqual((state["candidates"],state["known"]),(1,1))

    def test_new_batch_continues_matching_grid_and_becomes_current(self):
        with patch.object(campaign, "run_tile", side_effect=self.complete_tile):
            campaign.execute(self.name, 2, 256, 1)
            previous = self.name
            self.name = "next-test"
            campaign.execute(self.name, 1, 256, 1)
        with closing(ledger.Ledger()) as db:
            self.assertEqual(db.rows(self.name, "reviewed")[0]["tile_index"], 2)
        self.assertEqual(campaign.progress()["name"], self.name)
        self.assertEqual(campaign.progress(previous)["completed"], 2)

    def test_drains_successes_after_error_and_resumes_from_ledger(self):
        calls = iter([False, True])
        mutex = threading.Lock()
        second = threading.Event()
        def worker(*args):
            with mutex:
                fail = next(calls)
            if fail:
                second.set()
                raise RuntimeError("model service exhausted")
            self.assertTrue(second.wait(5))
            return self.complete_tile(*args)
        with patch.object(campaign, "run_tile", side_effect=worker):
            with self.assertRaisesRegex(RuntimeError, "exhausted"):
                campaign.execute(self.name, 3, 256, 2)
        state = campaign.progress(self.name)
        self.assertEqual((state["status"], state["completed"]), ("interrupted", 1))
        with patch.object(campaign, "run_tile", side_effect=self.complete_tile) as work:
            self.assertEqual(campaign.execute(self.name, 3, 256, 2)["completed"], 3)
            self.assertEqual(work.call_count, 2)

    def test_resume_after_review_needs_no_download_or_paid_second_review(self):
        with closing(ledger.Ledger()) as db:
            seq, g = self.make_group(db)
            g["released"] = True
            store.save_group(g)
            db.update(g["id"], "ready")
            dbrow = db.rows(self.name, "ready")[0]
        with patch("store.acquire", side_effect=AssertionError("download repeated")), patch("review.run", side_effect=AssertionError("review repeated")):
            self.assertEqual(campaign.run_tile(self.name, 256, dbrow, ()), g["id"])
        with closing(ledger.Ledger()) as db:
            self.assertEqual(db.rows(self.name, "reviewed")[0]["sequence"], seq)

    def test_archive_outage_before_claim_resumes_same_tile(self):
        with patch.object(campaign, "retry", side_effect=lambda fn, *a, **kw: fn(*a, **kw)):
            with patch("archive.discover", side_effect=OSError("archive unavailable")) as first:
                with self.assertRaisesRegex(OSError, "unavailable"):
                    campaign.run_tile(self.name, 256, None, ())
            with closing(ledger.Ledger()) as db:
                marker, = campaign.recoveries(db, self.name)
            with patch("archive.discover", return_value=[]) as resumed:
                self.assertFalse(campaign.run_tile(self.name, 256, marker, ()))
            self.assertEqual(resumed.call_args, first.call_args)
        with closing(ledger.Ledger()) as db:
            self.assertFalse(campaign.recoveries(db, self.name))
            self.assertEqual(db.take_index(self.name), 1)

    def test_coverage_reject_releases_only_new_unreviewed_cutouts(self):
        with closing(ledger.Ledger()) as db:
            seq, g = self.make_group(db, reviewed=False)
            for image in store._image_paths(g):
                image.write_bytes(b"test")
            with patch("store.acquire", return_value=g), patch("campaign.usable_fraction", return_value=.25), patch("review.run") as visual:
                self.assertFalse(campaign.handle(db, seq, 256, g["id"], ()))
                visual.assert_not_called()
            self.assertTrue(store.group(g["id"])["released"])
            self.assertEqual(store.inventory(), (0, 0))
            self.assertEqual(db.counts(self.name)["unusable"], 1)

    def test_locked_csv_preserves_open_version_and_returns_readable_alternate(self):
        self.complete_tile()
        main = Path(campaign.export(self.name))
        main.write_text("open version", encoding="utf-8")
        original_replace = Path.replace
        def locked(path, dst):
            if dst == main:
                raise PermissionError("open in Excel")
            return original_replace(path, dst)
        with patch.object(Path, "replace", locked):
            alt = Path(campaign.export(self.name))
        self.assertEqual(alt.name, "searches-latest.csv")
        self.assertEqual(main.read_text(encoding="utf-8"), "open version")
        with alt.open(encoding="utf-8-sig", newline="") as fp:
            self.assertEqual(len(list(csv.DictReader(fp))), 1)

    def test_finished_campaign_retries_only_unresolved_identity_checks(self):
        candidates = [dict(id="C01", status="known_match"), dict(id="C02", status="query_error")]
        with closing(ledger.Ledger()) as db:
            _, g = self.make_group(db, candidates=candidates)
            db.finish(g["id"], g)
        def verify(gid, cid):
            group = store.group(gid)
            next(c for c in group["candidates"] if c["id"] == cid)["status"] = "unmatched"
            store.save_group(group)
            return [{"status": "unmatched"}]
        with patch("review.verify", side_effect=verify) as check, patch("campaign.run_tile") as work:
            state = campaign.execute(self.name, 1, 256, 4, mode="combined")
            check.assert_called_once_with(g["id"], "C02")
            work.assert_not_called()
            self.assertEqual((state["known"], state["unmatched"], state["verification_pending"]), (1, 1, 0))


if __name__ == "__main__":
    unittest.main()
