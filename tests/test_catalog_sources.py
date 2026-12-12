import csv
import gzip
import json
import sqlite3
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

import catalog_sources as cats
import known_filter
import link_db
import store


SHINDO = json.loads((Path(__file__).parent / "fixtures/shindo-2014.json").read_text(encoding="ascii"))


class CatalogIngest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.workspace = Path(tmp.name)
        self.db = sqlite3.connect(":memory:")
        self.addCleanup(self.db.close)
        self.db.executescript(link_db.SCHEMA)

    def test_real_itf_format_idempotence_and_station_filter(self):
        path = self.workspace / "tracklets.gz"
        with gzip.open(path, "wt", encoding="ascii") as out:
            out.write("\n".join(SHINDO["observations"]) + "\n")
        stats = cats.ingest_itf(self.db, path, {"F51"}, "2014-06-07", "2014-06-07")
        self.assertEqual(stats["added"], 3)
        self.assertEqual(stats["malformed"], 0)
        self.assertEqual(cats.ingest_itf(self.db, path, {"F51"}, "2014-06-07", "2014-06-07")["added"], 0)
        flags = json.loads(self.db.execute("SELECT flags_json FROM catalog_detections LIMIT 1").fetchone()[0])
        self.assertEqual((flags["astCat"], flags["mode"]), ("2MASS", "CCD"))
        self.assertIn(flags["mpc80"], SHINDO["observations"])
        raw = " "*12 + flags["mpc80"][12:]
        self.assertIsNone(cats.itf_point(raw)[2])  # ITF includes anonymous singletons

    def test_official_snapshot_retires_and_recovers_rows_inside_selected_scope(self):
        records = SHINDO["observations"]
        path = self.workspace / "itf.txt"
        path.write_text("\n".join(records)+"\n",encoding="ascii")
        cats.ingest_itf(self.db,path,official=True)
        # Withdrawing a F51 row and omitting a G96 row in the new snapshot only
        # affects the station actually requested. Original data remain addressable.
        reduced = [r for r in records if r != records[0] and r[77:80] != "G96"]
        path.write_text("\n".join(reduced)+"\n",encoding="ascii")
        result = cats.ingest_itf(self.db,path,{"F51"},official=True)
        self.assertEqual(result["retired"],1)
        self.assertEqual(self.db.execute("SELECT count(*) FROM catalog_detections").fetchone()[0],len(records))
        self.assertTrue(cats.ingest_itf(self.db,path,{"F51"},official=True)["unchanged"])
        path.write_text("\n".join(records)+"\n",encoding="ascii")
        restored = cats.ingest_itf(self.db,path,{"F51"},official=True)
        self.assertEqual(restored["restored"],1)

    def test_job_writes_terminal_receipt_for_both_success_and_failure(self):
        path = self.workspace / "itf.txt"
        path.write_text(SHINDO["observations"][0]+"\n",encoding="ascii")
        args = Namespace(file=path,stations="F51",start=None,end=None)
        with patch.object(store,"DATA",self.workspace):
            success = cats.run_job("itf",cats._itf_cli,args)
            args.stations = "wrong"
            with self.assertRaises(ValueError):
                cats.run_job("itf",cats._itf_cli,args)
            other = link_db.connect()
            try:
                failed, complete = cats.recent_jobs(other)
                self.assertEqual((failed["status"],complete["status"]),("error","complete"))
                self.assertEqual(complete["id"],success["job_id"])
                self.assertEqual(complete["counts"]["added"],1)
                self.assertEqual(failed["scope"]["stations"],"wrong")
            finally:
                other.close()

    def test_shindo_tai_and_quality(self):
        raw = SHINDO["detection"]
        p = cats.ps1_point(raw, SHINDO["mean"])
        self.assertEqual(p[0], "ps1-271432291410000500")
        self.assertEqual(p[4], "2014-06-07")
        # Independent UTC midpoint from PS1 warp f01 in ps1-cccd259dbc6e3e2c.
        self.assertLess(abs(p[5] - 2456815.822777518)*86400, 0.005)
        self.assertEqual(json.loads(p[-1])["qualityFlag"], 36)
        for bad in (dict(infoflag="8192"), dict(psffluxerr="0"), dict(psfqfperfect="nan")):
            self.assertIsNone(cats.ps1_point(dict(raw, **bad), SHINDO["mean"]))

    def test_joined_csv_uses_full_object_span_including_bad_detections(self):
        row = dict(SHINDO["mean"], **{k:v for k,v in SHINDO["detection"].items() if k != "objid"})
        data = [row, dict(row, objid="400", detectid="7", ndetections="2"),
                dict(row, objid="400", detectid="8", obstime="56845", ndetections="2", infoflag="8192")]
        path = self.workspace / "dr2.csv"
        with path.open("w",encoding="ascii",newline="") as out:
            writer = csv.DictWriter(out,fieldnames=list(row))
            writer.writeheader()
            writer.writerows(data)
        self.assertEqual(cats.ingest_ps1_csv(self.db,path), {"read":3, "selected":1, "added":1})
        self.assertEqual(cats.ingest_ps1_csv(self.db,path)["added"], 0)

    def test_mpcorb_reader_and_projector(self):
        from archive import np
        line = list(" " * 115)
        for i, value in ((0,"21390"),(20,"K1467"),(26,"  0.00000"),(37,"  0.00000"),
                         (48,"  0.00000"),(59,"  0.00000"),(70,"0.0000000"),
                         (80," 0.34847200"),(92,"  2.0000000"),(105,"0")):
            line[i:i+len(value)] = value
        path = self.workspace / "MPCORB.DAT"
        path.write_text("".join(line)+"\n",encoding="ascii")
        with patch.object(store,"DATA",self.workspace):
            self.assertEqual(known_filter.sync(path)["orbits"],1)
            with np.load(known_filter.cache_path(),allow_pickle=False) as catalog:
                elem = catalog["elements"]
                self.assertEqual(catalog["names"].tolist(),[b"21390"])
                self.assertEqual(elem[0,0],2456815.5)
                projected = known_filter._relative(elem,2456815.5,[0,0,0])[0]
                self.assertAlmostEqual(np.linalg.norm(projected),1)
                self.assertLess(np.linalg.norm(projected-[1,0,0]),0.0001)

    def test_approximate_orbits_require_multiple_precise_epochs_to_suppress(self):
        from archive import np
        from orbit_fit import station_state
        utc = np.array([2456815.8,2456815.81,2456815.82])
        tdb, positions, _ = station_state(utc,"500")
        elements = np.array([[tdb[0], 2.5, .02, .1, 2, 1, .5, .0043, 1]])
        names = np.array([b"21390"])
        rows = []
        for i, t in enumerate(tdb):
            sky = known_filter._relative(elements,t,positions[i])[0]
            ra = np.degrees(np.arctan2(sky[1],sky[0])) % 360
            dec = np.degrees(np.arcsin(sky[2]))
            rows.append((f"det{i}","T",utc[i],ra,dec))
        labels = known_filter._night(rows,names,elements,"500")
        self.assertEqual([r[0] for r in labels], ["local_known"]*3)
        single = known_filter._night(rows[:1],names,elements,"500")
        self.assertEqual(single[0][:2], ["near_known","21390"])
        # Identical propagated positions, but osculating elements 300 days older.
        elements[0,0] -= 300
        elements[0,6] -= 300*elements[0,7]
        older = known_filter._night(rows,names,elements,"500")
        self.assertEqual([r[0] for r in older], ["near_known"]*3)

    def test_batch_queries_all_object_ids_in_one_tap_request(self):
        from urllib.parse import parse_qs, urlparse
        with patch.object(cats,"_fetch_csv",return_value=[SHINDO["detection"]]) as get:
            rows = list(cats._batch_detections(["85852303443565542","9999"]))
        self.assertEqual(rows,[SHINDO["detection"]])
        url, _cols = get.call_args.args
        self.assertIn("IN (85852303443565542,9999)",parse_qs(urlparse(url).query)["QUERY"][0])

    def test_blind_two_night_link_and_independent_station_precovery(self):
        import link_engine
        import orbit_fit
        import numpy as np
        # Actual measured MPC rows. Remove the shared designation before parsing
        # and assign local tracklet identifiers independently on each night.
        def anonymous_point(raw):
            anonymous = raw[23:25].rjust(12) + raw[12:]
            return dict(zip(cats.COLUMNS.split(","), cats.itf_point(anonymous)))
        seeds, held_out = [], []
        for raw in SHINDO["observations"]:
            point = anonymous_point(raw)
            (held_out if point["obs_code"] == "G96" else seeds).append(point)
        fits = list(link_engine.search(seeds))
        self.assertEqual(len(fits),1)
        self.assertEqual(len(fits[0]["epochs"]),7)
        self.assertLess(fits[0]["rms"],0.3)
        extended = link_engine.precover(fits[0],held_out)
        self.assertEqual(set(extended["precovered"]),{r["det_id"] for r in held_out})
        self.assertEqual(len({r["night"] for r in extended["epochs"]}),3)
        self.assertLess(extended["rms"],0.3)
        # June 24 falls *after* both seed nights. Check predictions before refitting.
        last = [anonymous_point(raw) for raw in SHINDO["next_night"]]
        for p in last:
            predicted = orbit_fit.predict(extended["orbit"],p["jd_utc"],p["obs_code"])
            direction = orbit_fit.direction(p["ra_deg"],p["dec_deg"])
            separation = np.linalg.norm(orbit_fit.direction(*predicted)-direction)*orbit_fit.ARCSEC
            self.assertLess(separation, 2.0)
        final = link_engine.precover(extended,last)
        self.assertEqual(len(final["epochs"]),15)
        self.assertLess(final["rms"],0.4)
        # DR2 f01 is a different exposure from all 15 published MPC observations.
        dr2 = dict(zip(cats.COLUMNS.split(","),cats.ps1_point(SHINDO["detection"],SHINDO["mean"])))
        pool = held_out + last + [dr2]
        combined = link_engine.precover(fits[0],pool)
        self.assertEqual(set(combined["precovered"]),{r["det_id"] for r in pool})
        self.assertEqual(len(combined["epochs"]),16)
