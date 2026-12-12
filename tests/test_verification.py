import json
import tempfile
import threading
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

import catalog_view
import ledger
import review
import store
import survey
import verification


SAMPLE_OBS = [
    {"frame_id": "f01", "x": 10.4, "y": 247.2, "ra": 24.200649533, "dec": 10.067687639,
     "jd_utc": 2456989.879365915, "utc": "2014-11-28T09:06:17.215Z"},
    {"frame_id": "f02", "x": 26.8, "y": 256.9, "ra": 24.199493546, "dec": 10.067013579,
     "jd_utc": 2456989.890523311, "utc": "2014-11-28T09:22:21.214Z"},
    {"frame_id": "f03", "x": 43.1, "y": 266.3, "ra": 24.198343271, "dec": 10.066361947,
     "jd_utc": 2456989.901811728, "utc": "2014-11-28T09:38:36.533Z"},
    {"frame_id": "f04", "x": 59.2, "y": 276.0, "ra": 24.197208946, "dec": 10.065685593,
     "jd_utc": 2456989.913118559, "utc": "2014-11-28T09:54:53.444Z"},
]

SAMPLE_HORIZONS_CSV = """
Start time      : A.D. 2014-Nov-28 09:06:17.2150 UT
 Date__(UT)__HR:MN:SC.fff, , , R.A.___(ICRF), DEC____(ICRF),  dRA*cosD, d(DEC)/dt,    APmag,  S-brt,             delta,     deldot,     S-O-T,/r,     S-T-O,  RA_3sigma, DEC_3sigma,
$$SOE
 2014-Nov-28 09:06:17.215, ,m,  24.200730163,  10.067624609,  -15.1604,  -8.83405,   20.427,   n.a.,  1.98539669307999, 15.6931485,  140.2617,/T,   12.9405,      0.011,      0.004,
 2014-Nov-28 09:22:21.214, , ,  24.199586936,  10.066966494,  -15.1179,  -8.84213,   20.427,   n.a.,  1.98549792118437, 15.7243809,  140.2489,/T,   12.9440,      0.011,      0.004,
 2014-Nov-28 09:38:36.533, , ,  24.198433742,  10.066300058,  -15.0700,  -8.84985,   20.428,   n.a.,  1.98560053969809, 15.7549951,  140.2360,/T,   12.9476,      0.011,      0.004,
 2014-Nov-28 09:54:53.443, , ,  24.197282518,  10.065631973,  -15.0174,  -8.85708,   20.428,   n.a.,  1.98570352208686, 15.7845314,  140.2231,/T,   12.9511,      0.011,      0.004,
$$EOE
"""

SAMPLE_MPCHECKER_HTML = """
<html><body><pre>
 Object designation         R.A.      Decl.     V       Offsets     Motion/hr   Orbit  Further observations?
                           h  m  s     &#176;  '  "        R.A.   Decl.  R.A.  Decl.        Comment

(104984) 2000 JL77       01 36 48.2 +10 04 03  20.4   0.0W   0.0S    15-     8-   20o  None needed at this time.
         2016 FJ34       01 36 39.4 +10 04 01  23.1   2.2W   0.1S    16-     9-    4o  Desirable.
 (17954) Hopkins         01 36 01.0 +10 11 06  18.8  11.6W   7.0N    18-     3-   22o  None needed.
         C/2014 Q2       01 36 40.0 +10 05 00         2.0W   1.0N     5+     2+   1o   r = 2.1 AU
</pre><p>Number of objects checked = 1593280</body></html>
"""


class VerificationTests(unittest.TestCase):
    def test_skybot_default_radius_is_600_and_ignores_distant_lost_objects(self):
        seen_radii = []

        def fake_query(point, radius):
            seen_radii.append(radius)
            # Distant lost asteroid at 168.8" with huge 916.5" uncertainty inside 600" cone.
            return dict(
                point,
                status="ok",
                http_status=200,
                url="https://example.invalid/skybot",
                objects=[{
                    "name": "2004 VX125",
                    "number": None,
                    "ra": point["ra"] + 0.03,
                    "dec": point["dec"] - 0.04,
                    "class": "MB>Inner",
                    "magnitude": 23.8,
                    "position_error_arcsec": 916.51,
                    "separation_arcsec": 168.834,
                    "ra_rate_arcsec_h": -18.6,
                    "dec_rate_arcsec_h": -5.1,
                }],
            )

        with patch.object(verification, "_query", side_effect=fake_query):
            res = verification.verify_track(SAMPLE_OBS)
        self.assertEqual(seen_radii, [600.0, 600.0, 600.0, 600.0])
        self.assertEqual(res["radius_arcsec"], 600.0)
        self.assertEqual(res["status"], "unmatched")

    def test_skybot_flags_nearby_error_compatible_object_as_inconclusive(self):
        def fake_query(point, radius):
            return dict(
                point,
                status="ok",
                http_status=200,
                url="https://example.invalid/skybot",
                objects=[{
                    "name": "2020 AB1",
                    "number": None,
                    "ra": point["ra"] + 0.004,
                    "dec": point["dec"] + 0.002,
                    "class": "MB>Middle",
                    "magnitude": 21.0,
                    "position_error_arcsec": 25.0,
                    "separation_arcsec": 15.0,
                    "ra_rate_arcsec_h": -14.0,
                    "dec_rate_arcsec_h": -8.0,
                }],
            )

        with patch.object(verification, "_query", side_effect=fake_query):
            res = verification.verify_track(SAMPLE_OBS)
        self.assertEqual(res["status"], "inconclusive")
        self.assertEqual(res["alternatives"], ["2020 AB1"])

    def test_parsers_for_mpchecker_horizons_sb_ident_and_designation(self):
        self.assertEqual(verification._parse_designation("(104984) 2000 JL77")["key"], "num:104984")
        self.assertEqual(verification._parse_designation("104984 (2000 JL77)")["key"], "num:104984")
        self.assertEqual(verification._parse_designation("28 Bellona (A854 EA)")["designation"], "(28) Bellona")
        self.assertEqual(verification._parse_designation("2016 FJ34")["horizons_cmd"], "DES=2016 FJ34;")

        checked, objs = verification._parse_mpchecker_html(SAMPLE_MPCHECKER_HTML, SAMPLE_OBS[0])
        self.assertEqual(checked, 1593280)
        self.assertEqual(len(objs), 4)
        self.assertEqual(objs[0]["designation"], "(104984) 2000 JL77")
        self.assertLess(objs[0]["separation_arcsec"], 2.0)
        self.assertEqual((objs[0]["ra_rate_arcsec_h"], objs[0]["dec_rate_arcsec_h"]), (-15.0, -8.0))
        comet = next(o for o in objs if o["name"] == "C/2014 Q2")
        self.assertIsNone(comet["magnitude"])
        self.assertEqual((comet["ra_rate_arcsec_h"], comet["dec_rate_arcsec_h"]), (5.0, 2.0))

        empty_checked, empty_objs = verification._parse_mpchecker_html(
            "<html>No known minor planets found. Number of objects checked = 1593280</html>", SAMPLE_OBS[0]
        )
        self.assertEqual((empty_checked, empty_objs), (1593280, []))
        for body in ("<p>Number of objects checked = 1593280</p>",
                     SAMPLE_MPCHECKER_HTML.replace("01 36 48.2","invalid-position")):
            with self.assertRaises(ValueError):
                verification._parse_mpchecker_html(body,SAMPLE_OBS[0])

        rows = verification._parse_horizons_csv(SAMPLE_HORIZONS_CSV, SAMPLE_OBS)
        self.assertEqual(len(rows), 4)
        self.assertAlmostEqual(rows[0]["separation_arcsec"], 0.365, places=2)
        self.assertAlmostEqual(rows[0]["v_mag"], 20.427, places=3)

        pass_used, sb_objs = verification._parse_sb_ident_json({
            "fields_second": ["Object name", "Astrometric RA (hh:mm:ss)", "Astrometric Dec (dd mm'ss\")",
                              "Visual magnitude (V)", "dRA*cos(Dec)/dt (arcsec/h)", "dDec/dt (arcsec/h)"],
            "data_second_pass": [["104984 (2000 JL77)", "01:36:48.18", "+10 04'03.4\"", "20.4", "-15.1", "-8.8"]],
        }, SAMPLE_OBS[0])
        self.assertEqual(pass_used, "second_pass")
        self.assertEqual(sb_objs[0]["key"], "num:104984")
        self.assertLess(sb_objs[0]["separation_arcsec"], 1.0)

    def test_deep_verify_confirms_known_match_even_when_sb_ident_times_out(self):
        skybot_unmatched = {
            "provider": "SkyBoT", "observer": "F51", "source": verification.DOCUMENTATION,
            "checked_at": "2026-12-09T06:00:00+00:00", "radius_arcsec": 600.0, "tolerance_arcsec": 3.0,
            "frames": [dict(p, status="ok", http_status=204, objects=[], url="https://example.invalid/sb") for p in SAMPLE_OBS],
            "matched_object": None, "status": "unmatched", "label": "本次查询未匹配", "summary": "无匹配",
        }
        mpc_hit = {
            "provider": "MPC MPChecker", "observer": "F51", "status": "ok", "checked_count": 1593280,
            "total_in_cone": 1, "url": verification.MPCHECKER_WEB,
            "objects": [{
                "key": "num:104984", "number": "104984", "name": "2000 JL77",
                "designation": "(104984) 2000 JL77", "horizons_cmd": "104984;", "sbdb_id": "104984",
                "ra": 24.20073, "dec": 10.06762, "magnitude": 20.4, "separation_arcsec": 0.8,
                "ra_rate_arcsec_h": -15.0, "dec_rate_arcsec_h": -8.0, "orbit": "20o",
            }],
        }
        sb_timeout = {
            "provider": "JPL SB-Ident", "observer": "F51", "status": "timeout",
            "error": "JPL SB-Ident 超时", "objects": [], "url": "https://example.invalid/sb_ident",
        }
        horizons_rows = verification._parse_horizons_csv(SAMPLE_HORIZONS_CSV, SAMPLE_OBS)
        horizons_ok = {
            "key": "num:104984", "designation": "(104984) 2000 JL77", "number": "104984",
            "name": "2000 JL77", "sbdb_id": "104984", "sources": ["MPC MPChecker"],
            "observer": "F51@399", "url": "https://example.invalid/horizons", "status": "ok",
            "confirmed": True, "all_within_tolerance": True,
            "max_residual_arcsec": 0.39, "rms_residual_arcsec": 0.363,
            "mean_dra_cosd_arcsec": -0.30, "mean_ddec_arcsec": 0.20,
            "motion_diff_arcsec": 0.05, "same_direction": True,
            "v_mag": 20.427, "delta_au": 1.9854, "solar_elong_deg": 140.26, "phase_deg": 12.94,
            "sigma_ra_3_arcsec": 0.011, "sigma_dec_3_arcsec": 0.004, "frames": horizons_rows,
        }
        sbdb_ok = {
            "fullname": "104984 (2000 JL77)", "des": "104984", "orbit_class": "Main-belt Asteroid",
            "condition_code": "0", "n_obs_used": 1153, "first_obs": "2000-04-29", "last_obs": "2025-05-31",
            "a_au": 2.6, "e": 0.0856, "i_deg": 4.12, "H": 15.93, "rot_per_h": 3.09,
            "sbdb_url": "https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html#/?sstr=104984",
            "mpc_url": "https://minorplanetcenter.net/db_search/show_object?object_id=104984",
        }

        with patch.object(verification, "verify_track", return_value=skybot_unmatched), \
             patch.object(verification, "_query_mpchecker", return_value=mpc_hit), \
             patch.object(verification, "_query_sb_ident", return_value=sb_timeout), \
             patch.object(verification, "_query_horizons", return_value=horizons_ok), \
             patch.object(verification, "_query_sbdb", return_value=sbdb_ok):
            deep = verification.deep_verify_track(SAMPLE_OBS)

        self.assertEqual(deep["status"], "known_match")
        self.assertEqual(deep["matched_object"], "(104984) 2000 JL77")
        self.assertAlmostEqual(deep["max_residual_arcsec"], 0.39, places=2)
        self.assertLess(deep["kinematics"]["linear_rms_arcsec"], 0.06)
        self.assertEqual(len(deep["sources_summary"]), 4)
        self.assertEqual(deep["jpl_sbdb"]["des"], "104984")

    def test_deep_verify_unmatched_when_skybot_and_mpchecker_clear_and_sb_ident_timeouts(self):
        skybot_clear = {
            "provider": "SkyBoT", "observer": "F51", "source": verification.DOCUMENTATION,
            "checked_at": "2026-12-09T06:00:00+00:00", "radius_arcsec": 600.0, "tolerance_arcsec": 3.0,
            "frames": [dict(p, status="ok", http_status=204, objects=[], url="https://example.invalid/sb") for p in SAMPLE_OBS],
            "matched_object": None, "status": "unmatched", "label": "本次查询未匹配", "summary": "无匹配",
        }
        mpc_clear = {
            "provider": "MPC MPChecker", "observer": "F51", "status": "ok", "checked_count": 1593280,
            "total_in_cone": 0, "objects": [], "url": verification.MPCHECKER_WEB,
        }
        sb_timeout = {"provider": "JPL SB-Ident", "observer": "F51", "status": "timeout", "error": "timeout", "objects": []}

        with patch.object(verification, "verify_track", return_value=skybot_clear), \
             patch.object(verification, "_query_mpchecker", return_value=mpc_clear), \
             patch.object(verification, "_query_sb_ident", return_value=sb_timeout):
            deep = verification.deep_verify_track(SAMPLE_OBS)

        self.assertEqual(deep["status"], "unmatched")
        self.assertIsNone(deep["matched_object"])
        self.assertEqual(deep["jpl_horizons"], [])


class CandidateVerificationEndpointTests(unittest.TestCase):
    def setUp(self):
        temporary = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "DATA", Path(temporary)))
        self.db = self.enterContext(closing(ledger.Ledger()))
        self.gid = "ps1-f9f2c1d8daf54b61"
        group = {
            "id": self.gid, "label": "2014-11-28 · 1507.055", "size": 320,
            "created": store.now(), "ra": 24.19, "dec": 10.07, "skycell": "1507.055",
            "night": "2014-11-28", "reviewed": True, "released": False, "field_role": "search",
            "frames": [
                {"id": o["frame_id"], "filename": f"/rings/{o['frame_id']}.fits", "filter": "i",
                 "mjd": o["jd_utc"] - 2400000.5, "utc": o["utc"], "jd_utc": o["jd_utc"],
                 "width": 320, "height": 320, "image_retained": True, "image_url": f"/image/{self.gid}/{o['frame_id']}.png"}
                for o in SAMPLE_OBS
            ],
            "candidates": [{
                "id": "C01", "label": "候选 01", "evidence": "test", "observations": SAMPLE_OBS,
                "status": "unmatched",
                "verification": {"status": "unmatched", "label": "本次查询未匹配", "matched_object": None,
                                 "radius_arcsec": 60.0, "tolerance_arcsec": 3.0, "frames": []},
            }],
            "review": {"id": "rev-1", "at": store.now(), "model": "gpt-6.2-sol", "stage": "matrix"},
        }
        store.save_group(group)
        for o in SAMPLE_OBS:
            (store.directory(self.gid) / (o["frame_id"] + ".png")).write_bytes(b"png")
        self.db.import_groups([group])
        catalog_view.invalidate()

        server = self.enterContext(survey.ViewerServer(("127.0.0.1", 0)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_port}"
        self.client = build_opener(ProxyHandler({}))

    def post(self, path, data, expected=200, origin=None):
        headers = {"Content-Type": "application/json", "Origin": origin or self.url}
        request = Request(self.url + path, json.dumps(data).encode(), headers)
        if expected != 200:
            with self.assertRaises(HTTPError) as err:
                self.client.open(request, timeout=5)
            self.assertEqual(err.exception.code, expected)
            err.exception.close()
            return None
        with self.client.open(request, timeout=5) as resp:
            return json.load(resp)

    def test_move_candidates_individually_and_release_only_unshared_images(self):
        g = store.group(self.gid)
        g["supplemental_candidates"] = [dict(g["candidates"][0], id="R01",
            status="known_match", observations=SAMPLE_OBS[1:])]
        store.save_group(g)
        for f in g["frames"]:
            (store.directory(self.gid) / (f["id"] + ".fits")).write_bytes(b"fits")
        original = self.db.rows(ledger.LEGACY)[0]
        path = "/api/candidate/move"
        payload = {"group": self.gid, "candidate": "C01", "review_id": "rev-1", "expected": "unfiled"}
        self.post(path, dict(payload, collection="none"), expected=403, origin="http://elsewhere.invalid")
        self.post(path, dict(payload, review_id="older", collection="none"), expected=409)
        custom = self.post("/api/collections/create", {"name": "复查轨迹"})["id"]
        self.assertEqual(self.post("/api/collections/create", {"name": "复查轨迹"})["id"], custom)
        self.post(path, dict(payload, candidate="R01", collection=custom))
        self.post(path, dict(payload, collection="focus"))
        self.assertEqual(store.inventory()[0], 8)
        self.assertEqual(catalog_view.page(0, 10, kind="known", collection="focus")["total"], 0)
        self.assertEqual(catalog_view.page(0, 10, kind="known", collection=custom)["total"], 1)
        self.post(path, dict(payload, collection="none"), expected=409)
        revision = store.group(self.gid)["candidates"][0]["collection_revision"]
        removed = self.post(path, dict(payload, collection="none", expected=revision))
        self.assertEqual(removed["files"], 2)
        self.assertEqual({p.stem for p in store.directory(self.gid).glob("*.fits")}, {"f02","f03","f04"})
        self.assertEqual(store.inventory()[0], 6)
        self.assertEqual(catalog_view.state(include_usage=False)["recent"][0]["candidates"], 1)
        supplemental = store.group(self.gid)["supplemental_candidates"][0]
        last = dict(payload, candidate="R01", expected=supplemental["collection_revision"], collection="none")
        unlink = Path.unlink
        def interrupt(path, *args, **kwargs):
            if path.name == "f03.fits":
                raise PermissionError("file in use")
            return unlink(path, *args, **kwargs)
        with patch.object(Path, "unlink", interrupt):
            self.post(path, last, expected=503)
        self.assertTrue(store.group(self.gid)["released"])
        self.post(path, last)
        self.assertEqual(store.inventory(), (0, 0))
        self.assertEqual(self.post(path, last)["files"], 0)
        self.assertEqual(catalog_view.state(include_usage=False)["recent"], [])
        self.assertEqual(catalog_view.state(collection="none", include_usage=False)["total_groups"], 1)
        self.assertEqual(catalog_view.page(0, 10, kind="empty")["total"], 1)
        self.assertEqual(self.db.rows(ledger.LEGACY)[0], original)
        self.assertTrue(self.db.occupied(g["ra"], g["dec"], g["size"]))
        self.assertTrue(self.db.seen_sequence(original["sequence"], g["size"]))
        saved = store.group(self.gid)["candidates"][0]
        self.assertEqual(saved["observations"], SAMPLE_OBS)
        self.assertEqual(saved["verification"], g["candidates"][0]["verification"])
        self.post(path, dict(payload, collection="focus", expected=saved["collection_revision"]))
        self.assertEqual(catalog_view.page(0, 10, collection="focus", images="released")["total"], 1)
        self.assertEqual(store.inventory(), (0, 0))

    def test_recheck_and_deep_verify_endpoints_persist_and_invalidate_view(self):
        self.assertEqual(catalog_view.page(0, 10, kind="candidate")["total"], 1)
        self.assertEqual(catalog_view.page(0, 10, kind="known")["total"], 0)

        # Reject foreign Origin
        self.post("/api/candidate/recheck", {"group": self.gid, "candidate": "C01"},
                  expected=403, origin="http://evil.invalid")

        mock_skybot = {
            "provider": "SkyBoT", "observer": "F51", "source": verification.DOCUMENTATION,
            "checked_at": "2026-12-09T06:30:00+00:00", "radius_arcsec": 600.0, "tolerance_arcsec": 3.0,
            "frames": [dict(o, status="ok", http_status=200, url="https://example.invalid",
                            objects=[{"number": "104984", "name": "2000 JL77", "separation_arcsec": 0.35}])
                       for o in SAMPLE_OBS],
            "matched_object": "(104984) 2000 JL77", "max_residual_arcsec": 0.356,
            "status": "known_match", "label": "匹配已知天体", "summary": "4 个时刻均匹配 (104984) 2000 JL77。",
        }
        with patch.object(verification, "verify_track", return_value=mock_skybot):
            out = self.post("/api/candidate/recheck", {"group": self.gid, "candidate": "C01"})
        self.assertEqual(out["result"]["status"], "known_match")
        self.assertEqual(out["result"]["matched_object"], "(104984) 2000 JL77")
        # Cache invalidated immediately
        self.assertEqual(catalog_view.page(0, 10, kind="candidate")["total"], 0)
        self.assertEqual(catalog_view.page(0, 10, kind="known")["total"], 1)

        saved = store.group(self.gid)["candidates"][0]
        self.assertEqual(len(saved["previous_checks"]), 1)
        self.assertEqual(saved["previous_checks"][0]["radius_arcsec"], 60.0)

        mock_deep = {
            "provider": "DeepMultiSource", "observer": "F51", "checked_at": "2026-12-09T06:31:00+00:00",
            "tolerance_arcsec": 3.0, "status": "known_match", "label": "深度验证 · 匹配已知天体",
            "summary": "Horizons 确认匹配 (104984) 2000 JL77", "matched_object": "(104984) 2000 JL77",
            "max_residual_arcsec": 0.39, "rms_residual_arcsec": 0.36,
            "sources_summary": [{"id": "horizons", "name": "JPL Horizons (F51)", "status": "match", "detail": "0.39″"}],
            "kinematics": {"speed_arcsec_h": 17.47, "speed_deg_day": 0.1165, "pa_deg": 239.5,
                           "ecliptic_lon_deg": 26.09, "ecliptic_lat_deg": -0.01,
                           "linear_rms_arcsec": 0.04, "max_fit_residual_arcsec": 0.05},
            "skybot": mock_skybot, "mpc_mpchecker": {"status": "ok", "objects": []},
            "jpl_sb_ident": {"status": "timeout", "objects": []}, "jpl_horizons": [], "jpl_sbdb": None,
        }
        with patch.object(verification, "deep_verify_track", return_value=mock_deep):
            deep_out = self.post("/api/candidate/deep-verify", {"group": self.gid, "candidate": "C01"})
        self.assertEqual(deep_out["result"]["deep_verification"]["matched_object"], "(104984) 2000 JL77")
        detail = catalog_view.detail(self.gid)
        self.assertIn("deep_verification", detail["candidates"][0])
        self.assertNotIn("previous_deep_checks", detail["candidates"][0])

    def test_concurrent_recheck_returns_409(self):
        entered = threading.Event()
        release = threading.Event()

        def slow_verify(*_args, **_kwargs):
            entered.set()
            release.wait(5)
            return {
                "provider": "SkyBoT", "observer": "F51", "source": verification.DOCUMENTATION,
                "checked_at": "2026-12-09T06:30:00+00:00", "radius_arcsec": 600.0, "tolerance_arcsec": 3.0,
                "frames": [], "matched_object": None, "status": "unmatched", "label": "未匹配", "summary": "无",
            }

        with patch.object(verification, "verify_track", side_effect=slow_verify):
            t = threading.Thread(target=self.post, args=("/api/candidate/recheck", {"group": self.gid, "candidate": "C01"}))
            t.start()
            self.assertTrue(entered.wait(3))
            self.post("/api/candidate/recheck", {"group": self.gid, "candidate": "C01"}, expected=409)
            release.set()
            t.join(5)
