"""The list, candidate view and review package share versioned attribution facts."""
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import candidate_credit
import link_db
import store


class CreditWorkbenchTests(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        mounted=patch.object(store,"DATA",Path(temp.name))
        mounted.start()
        self.addCleanup(mounted.stop)

    def test_role_filter_precedes_pagination_and_index_refreshes_after_review(self):
        with closing(link_db.connect()) as db,db:
            db.execute("INSERT INTO link_runs(name,config,status,updated) VALUES('r','{}','complete','t')")
            ids=[]
            for i in range(5):
                epochs=[dict(det_id=f"{i}-{n}",jd_utc=2456800+n*5,night=f"2014-06-{n+1:02}",
                             obs_code="F51",ra_deg=12.,dec_deg=2.,source="itf") for n in range(2)]
                ids.append(link_db.save_fit(db,"r",dict(epochs=epochs,orbit={},residuals=[.1,.1],max_res=.1,rms=.1)))
        gid=ids[-1]
        old=candidate_credit.read(gid)
        with closing(link_db.connect()) as db:
            self.assertEqual(link_db.overview(db,credit_status="supported")["total"],0)
        facts={"linkage":{"name":"Fixture Linker","evidence":"fit-1.json",
                         "prior":{"status":"clear","evidence":"archived prior-link query"}}}
        new=candidate_credit.save(gid,None,None,old["revision"],facts)
        self.assertEqual(new["assessment"]["roles"]["linkage"]["status"],"supported")
        with self.assertRaises(candidate_credit.StaleCredit):
            candidate_credit.save(gid,None,None,old["revision"],{})
        with closing(link_db.connect()) as db:
            row=link_db.overview(db,limit=1,credit_role="linkage",credit_status="supported")
            self.assertEqual([i["linkage_id"] for i in row["linkages"]],[gid])
            self.assertEqual(row["linkages"][0]["credit"]["roles"],link_db.linkage(db,gid)["credit"]["roles"])
            with db:
                db.execute("UPDATE linkages SET status='mixed_known' WHERE linkage_id=?",(gid,))
            self.assertEqual(link_db.overview(db,credit_role="linkage",credit_status="supported")["total"],0)

    def test_old_candidate_ids_cannot_inherit_another_reviews_evidence(self):
        gid="ps1-"+"a"*16
        candidate={"id":"C01","status":"unmatched","observations":[{"frame_id":"f01","jd_utc":2456800.}]}
        group={"id":gid,"candidates":[candidate],"frames":[{"id":"f01"}],"review":{"id":"first"}}
        store.save_group(group)
        old=candidate_credit.read(group=gid,candidate="C01")
        group["review"]={"id":"second"}
        store.save_group(group)
        with self.assertRaises(candidate_credit.StaleCredit):
            candidate_credit.save(None,gid,"C01",old["revision"],{})
        latest=candidate_credit.read(group=gid,candidate="C01")
        result=candidate_credit.save(None,gid,"C01",latest["revision"],{"events":[{
            "kind":"submitted","date":"2020-01-01","name":"Fixture Sender","party":"team",
            "reference":"outgoing record #1","epochs":["f01"]}]})
        self.assertEqual(result["assessment"]["submitter"]["name"],"Fixture Sender")
        self.assertNotEqual(result["assessment"]["roles"]["discovery"]["status"],"confirmed")
        self.assertEqual(store.group(gid)["candidates"][0]["observations"],candidate["observations"])
