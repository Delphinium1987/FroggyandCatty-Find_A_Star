import unittest

import credit


def epoch(key,source,day):
    return {"det_id":key,"source":source,"night":f"2014-06-{day:02d}","obs_code":"F51",
            "jd_utc":2456809+day,"ra_deg":230,"dec_deg":-18}


def independent(jd=2456819):
    return dict(name="测量甲",image="DR2 warp / exposure 741",method="原图拟合 PSF；复核记录 17",
                astCat="Gaia3",ra=230.001,dec=-18.01,jd_utc=jd,
                itf={"status":"clear","evidence":"ITF 时间和位置查重 17"},
                published={"status":"clear","evidence":"MPC 已发表观测检索 32"})


def event(kind, **extra):
    base = {"kind":kind,"date":"2026-12-10","reference":"MPEC 2026-X123",
            "designation":"(21390) Shindo","name":"测量甲","party":"team"}
    return dict(base,**extra)


class Credit(unittest.TestCase):
    def setUp(self):
        self.item = {"linkage_id":"lnk-test","status":"confirmed_unmatched",
                     "epochs":[epoch("d1","itf",7),epoch("d2","ps1",10)]}

    def test_catalog_contribution_and_duplicate_history(self):
        r = credit.assess(self.item)
        self.assertEqual(r["roles"]["measurement"]["status"],"not_applicable")
        self.assertEqual(r["roles"]["discovery"]["status"],"not_applicable")
        self.assertEqual(r["roles"]["linkage"]["status"],"pending")
        self.assertEqual([p["already_reported"] for p in r["epochs"]],["yes","unknown"])
        with self.assertRaises(ValueError):
            credit.validate({"measurements":{"d1":independent()}},self.item)
        rec = independent()
        rec["published"] = {"status":"match","evidence":"MPC 行 R123"}
        r = credit.assess(self.item,{"measurements":{"d2":rec}})
        self.assertEqual(r["epochs"][1]["already_reported"],"yes")
        self.assertEqual(r["roles"]["measurement"]["status"],"pending")
        self.assertFalse(r["epochs"][1]["counts_as_new_observation"])

    def test_linker_and_new_measurement_have_separate_evidence(self):
        checks = {"status":"clear","evidence":"已查询既有关联并复核归档记录，记录 7"}
        linked = {"name":"链接乙","evidence":"带历元的轨道解 7","prior":checks}
        rec = {"measurements":{"d2":independent()},"linkage":linked}
        r = credit.assess(self.item,rec)
        self.assertEqual(r["roles"]["measurement"]["name"],"测量甲")
        self.assertEqual(r["roles"]["linkage"]["name"],"链接乙")
        self.assertEqual(r["roles"]["discovery"]["status"],"pending")
        claim = {"name":"候选提出者","evidence":"项目原图证据与候选发现报告 17","prior":checks}
        assessed = credit.assess(self.item,dict(rec,discovery=claim))
        self.assertEqual(assessed["roles"]["discovery"]["status"],"supported")
        self.assertTrue(credit.filter_match(r,"measurement","supported"))
        self.assertFalse(credit.filter_match(r,"linkage","confirmed"))
        # Forming a linkage, a receipt, or a designation does not award discoverer credit.
        rec["events"] = [event("submitted"),event("received"),event("accepted"),event("designation"),
                         event("new_designation",reference="MPEC 2026-X211",designation="2026 XA1")]
        r = credit.assess(self.item,rec)
        self.assertEqual(r["submitter"]["name"],"测量甲")
        self.assertEqual(r["roles"]["discovery"]["status"],"pending")
        self.assertFalse(r["official"])

    def test_legacy_pending_and_confirmed_measurement(self):
        candidate = {"id":"C01","status":"known_match","observations":[{"frame_id":"f02","jd_utc":2456816}]}
        group = {"night":"2014-06-07","frames":[{"id":"f02","filename":"abc.fits"}]}
        self.assertEqual(credit.assess(candidate,group=group)["roles"]["measurement"]["status"],"pending")
        rec = {"measurements":{"f02":independent(2456816)},"events":[event("measurement_credit",epochs=["f02"])]}
        r = credit.assess(candidate,rec,group=group)
        self.assertEqual(r["roles"]["measurement"]["status"],"confirmed")
        self.assertEqual(r["roles"]["discovery"]["status"],"not_applicable")
        self.assertEqual(r["epochs"][0]["exposure_id"],"abc.fits")
        self.assertEqual(r["epochs"][0]["submitter"],"")

    def test_recover_actual_control_provenance_without_guessing_submitter(self):
        orig = "21390         C2014 06 07.33420 15 21 22.110-18 27 12.97         18.5 rL~15OyF51"
        p = dict(epoch("x","itf",7),tracklet_id="07",flags_json={"mpc80":"07".rjust(12)+orig[12:]})
        item = dict(self.item,is_control=True,epochs=[p],control_provenance={
                    "source":"https://data.minorplanetcenter.net/api/get-obs","original_obs80":[orig]})
        ref = "https://minorplanetcenter.net/db_search/show_object?object_id=21390"
        rec = {"events":[event("discovery_credit",name="LINEAR",party="external",reference=ref,date="1998-03-20",
                               date_basis="discovery_observation",publication_date=None,obs_code="704")]}
        a = credit.assess(item,rec)
        self.assertEqual(a["roles"]["discovery"]["attribution"],"external")
        self.assertEqual(a["roles"]["discovery"]["status"],"not_applicable")
        self.assertEqual(a["roles"]["discovery"]["name"],"LINEAR")
        e = a["epochs"][0]
        self.assertEqual((e["source"],e["tracklet_id"],e["local_tracklet_id"]),("mpc_published","","07"))
        self.assertEqual((e["original_mpc80"],e["original_designation"]), (orig,"21390"))
        self.assertEqual(e["report_checks"]["itf"]["status"],"unknown")
        self.assertEqual(e["report_checks"]["published"]["status"],"match")
        self.assertEqual(e["original_submitter"],"")
        self.assertIsNone(a["official"][0]["publication_date"])

    def test_validation_and_filter_semantics(self):
        for reference in ("MPC","MPC 2026-12-10","https://minorplanetcenter.net/",
                          "MPC 收件通知 123456","https://minorplanetcenter.net/db_search/show_object?object_id=999"):
            with self.assertRaises(ValueError):
                credit.validate({"events":[event("discovery_credit",reference=reference)]},self.item)
        r = credit.assess(self.item,{"events":[event("received",date="2026-12-10T08:59:00+08:00")]})
        self.assertEqual(r["events"][0]["date"],"2026-12-10T08:59:00+08:00")
        self.assertTrue(credit.filter_match(r,"linkage","all"))
        self.assertFalse(credit.filter_match(r,"all","supported"))
        with self.assertRaises(ValueError):
            credit.validate({"measurements":{"non-detection":{"name":"x"}}},self.item)
        with self.assertRaises(ValueError):
            credit.validate({"events":[event("submitted",date="2026-12-10T02:00:00")]},self.item)
        with self.assertRaises(ValueError):
            credit.validate({"events":[event("new_designation",reference="内部初轨编号")]},self.item)

    def test_conflicting_manual_and_external_awards_require_reconciliation(self):
        events = [event("discovery_credit"),
                  event("discovery_credit",name="LINEAR",party="external",
                        reference="https://minorplanetcenter.net/db_search/show_object?object_id=21390")]
        a = credit.assess(self.item,{"events":events})
        self.assertEqual(a["roles"]["discovery"]["status"],"pending")
        self.assertEqual(len(a["official"]),2)

    def test_correction_preserves_original_and_requires_specific_named_mpc_decision(self):
        m = independent(2456816)
        m["itf"] = {"status":"match","evidence":"原 ITF 80 列行"}
        old = event("measurement_credit",party="external",name="原测量乙",epochs=["d1"])
        received = event("accepted",name="测量甲",epochs=["d1"])
        facts = {"measurements":{"d1":m},"events":[old,received]}
        a = credit.assess(self.item,facts)["epochs"][0]
        self.assertEqual(a["original_measurer"],"原测量乙")
        self.assertEqual((a["measurement_kind"],a["remeasurer"],a["measurement"]["status"]),
                         ("correction","测量甲","pending"))
        self.assertFalse(a["counts_as_new_observation"])
        wrong = event("correction_credit",epochs=["d1"],name="无关丙")
        facts["events"].append(wrong)
        self.assertEqual(credit.assess(self.item,facts)["epochs"][0]["measurement"]["status"],"pending")
        facts["events"].append(event("correction_credit",epochs=["d1"],reference="MPEC 2026-X314"))
        a = credit.assess(self.item,facts)
        e = a["epochs"][0]
        self.assertEqual((e["measurement"]["status"],e["measurement"]["name"]),("confirmed","测量甲"))
        self.assertEqual((e["original_measurer"],e["already_reported"]),("原测量乙","yes"))
        self.assertFalse(e["counts_as_new_observation"])
        self.assertEqual(a["roles"]["discovery"]["status"],"not_applicable")
        self.assertIn("MPEC 2026-X314",e["measurement"]["evidence"])
        published = dict(self.item,epochs=[dict(self.item["epochs"][0],source="mpc_published")])
        alternate = dict(m,itf={"status":"unknown"},published={"status":"match","evidence":"MPC 原始观测"})
        p = credit.assess(published,dict(facts,measurements={"d1":alternate}))["epochs"][0]
        self.assertEqual(p["measurement"]["status"],"confirmed")
        self.assertEqual(p["correction_receipts"][0]["reference"],"MPEC 2026-X314")
        self.assertFalse(p["counts_as_new_observation"])
        facts["measurements"]["d1"]["jd_utc"]+=1
        with self.assertRaisesRegex(ValueError,"中点"):
            credit.validate(facts,self.item)
        saved = credit.assess(self.item,facts)["epochs"][0]
        self.assertEqual(saved["measurement"]["status"],"pending")
        self.assertTrue(saved["time_warning"])
        self.assertFalse(saved["counts_as_new_observation"])
