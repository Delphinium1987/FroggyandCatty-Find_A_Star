"""Blind survey history, geometry, recovery, and concurrent reservation checks."""

import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import ledger
import store


def sequence(ra=0, dec=0, epochs=(55000.1, 55000.11, 55000.12)):
    return {"ra": ra, "dec": dec, "skycell": "1200.012", "night": "2009-06-18",
            "frames": [{"filename": f"/images/g.{t}.fits", "filter": "g", "mjd": t} for t in epochs]}


def reviewed(seq, size):
    return {**seq, "id": store.group_id(seq, size), "size": size, "reviewed": True,
            "released": True, "field_role": "control", "candidates": [],
            "frames": [f | {"utc": "2009-06-18T00:00:00Z", "jd_utc": f["mjd"] + 2400000.5} for f in seq["frames"]],
            "review": {"id": "review-id", "model": "gpt-6.2-astra", "method": "codex exec --image"}}


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.path = Path(self.tmp.name) / "history.sqlite3"
        self.db = ledger.Ledger(self.path)

    def tearDown(self):
        self.db.close()
        self.tmp.cleanup()

    def test_legacy_release_and_ra_wrap(self):
        old = reviewed(sequence(359.995), 256)
        self.assertEqual(self.db.import_groups([old]), 1)
        self.assertEqual(self.db.import_groups([old]), 0)
        self.assertTrue(self.db.occupied(.005, 0, 256))
        self.assertTrue(self.db.seen_sequence(sequence(.005, epochs=(55000.12,)), 512))
        self.assertFalse(self.db.seen_sequence(sequence(.005, epochs=(55001.12,)), 512))
        self.assertIsNone(self.db.claim("fresh", 0, sequence(.005), 512))
        self.assertEqual(self.db.counts("fresh")["reviewed"], 0)
        self.assertEqual(self.db.rows(ledger.LEGACY)[0]["role"], "control")

    def test_recovery_finished_snapshot_and_unusable(self):
        seq = sequence()
        self.assertEqual(self.db.take_index("a"), 0)
        gid = self.db.claim("a", 0, seq, 256)
        self.db.update(gid, "unusable", "gap")
        self.assertFalse(self.db.occupied(0, 0, 256))
        self.assertIsNone(self.db.claim("a", 0, sequence(epochs=(55000.12, 55000.2, 55000.25)), 128))
        seq2 = sequence(epochs=(55001.1, 55001.11, 55001.12))
        gid2 = self.db.claim("a", 0, seq2, 128)
        self.db.close()
        self.db = ledger.Ledger(self.path)
        self.assertEqual(self.db.take_index("a"), 1)
        self.assertEqual(self.db.rows("a", "reserved")[0]["sequence"], seq2)
        group = reviewed(seq2, 128)
        self.db.import_groups([group])
        self.assertEqual(self.db.counts("a")["reserved"], 1)
        self.db.update(gid2, "ready")
        self.db.finish(gid2, group)
        self.db.finish(gid2, group)
        self.db.import_groups([group])
        row = self.db.rows("a", "reviewed")[0]
        self.assertEqual(row["candidate_count"], 0)
        self.assertEqual(row["review"]["id"], "review-id")
        self.assertEqual(len(row["actual_frames"]), 3)
        self.assertTrue(self.db.occupied(0, 0, 64))
        self.assertEqual(self.db.counts("a")["reviewed"], 1)

    def test_concurrent_overlapping_claims(self):
        def reserve(i):
            db = ledger.Ledger(self.path)
            try:
                return db.claim("race", i, sequence(i * .0001), 256)
            finally:
                db.close()
        with ThreadPoolExecutor(max_workers=4) as pool:
            ids = list(pool.map(reserve, range(8)))
        self.assertEqual(sum(bool(gid) for gid in ids), 1)

    def test_grid_has_separate_footprints(self):
        for size in (128, 256, 1024):
            points = [ledger.position(i, size) for i in range(1001)]
            self.assertEqual(len(set(points)), len(points))
            self.assertTrue(all(0 <= ra < 360 and -30 < dec < 90 for ra, dec in points))
            ordered = sorted(points)
            for a, b in zip(ordered, ordered[1:] + ordered[:1]):
                self.assertGreater(ledger._distance(*a, *b), 2 * ledger._radius(size))


if __name__ == "__main__":
    unittest.main()
