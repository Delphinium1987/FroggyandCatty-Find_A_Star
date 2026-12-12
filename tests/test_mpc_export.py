from contextlib import closing
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
from zipfile import ZipFile

import catalog_sources
import link_db
import mpc_export
import store
import verification
import linkage_evidence


def sample_epochs():
    e = dict(det_id="ps1-12",jd_utc=2456800.123456,ra_deg=359.999999,dec_deg=-.0001,
             night="2014-05-21",obs_code="F51",source="ps1",mag=20.11,band="r",flags_json="{}")
    itf = dict(e,det_id="itf-test",jd_utc=e["jd_utc"]+5.2,ra_deg=3.,dec_deg=-4.5,night="2014-05-26")
    record = list(mpc_export._obs80(itf,"Q123456"))
    record[71] = "V"
    itf.update(source="itf",flags_json=json.dumps({"mpc80":"".join(record)}))
    predicted = dict(e,det_id=None,is_missing_pred=True)
    return [e,itf,predicted]


def clear_receipt(epochs):
    reports=[]
    for (night,code),points in verification._station_nights(epochs).items():
        evidence=dict(skybot={'frames':[dict(p,status='ok',objects=[]) for p in points]},
            mpc_mpchecker={'status':'ok','objects':[]},jpl_sb_ident={'status':'timeout','objects':[]},jpl_horizons=[])
        reports.append(dict(night=night,obs_code=code,status='unmatched',evidence=evidence))
    return dict(status='unmatched',nights=reports,pending_sources=[],deferred_sources=[
        dict(night=r['night'],obs_code=r['obs_code'],source='SB-Ident',status='timeout') for r in reports])


class ExportTests(unittest.TestCase):
    def test_measured_only_date_rollover_provenance_and_unknown_metadata(self):
        records = sample_epochs()
        data,_ = mpc_export._observation_files(records,"lnk-test",{"ades","mpc80"})
        lines = data["observations.mpc80"].decode().splitlines()
        self.assertEqual([len(x) for x in lines],[80,80])
        self.assertEqual(lines[0][32:44].strip(),"00 00 00.00")
        row = catalog_sources.itf_point(lines[0])
        self.assertEqual(row[3],"F51")
        self.assertAlmostEqual(row[5],records[0]["jd_utc"],places=5)
        self.assertLess(abs(row[7]-records[0]["dec_deg"])*3600,.051)
        psv = data["observations.psv"].decode().splitlines()
        self.assertEqual(len(psv),4)
        self.assertIn("|UNK|20.110|Pr|UNK",psv[2])
        self.assertIn("|Gaia2|",psv[3])
        self.assertEqual(data["original-itf.mpc80"].decode().rstrip("\n"),json.loads(records[1]["flags_json"])["mpc80"])

    def test_gated_atomic_export_collects_declared_evidence_and_obeys_quota(self):
        with TemporaryDirectory() as tmp, patch.object(store,"DATA",Path(tmp)):
            gid = "lnk-unit"
            with closing(link_db.connect()) as db:
                records = sample_epochs()
                nights=[r["night"] for r in records if r["det_id"]]
                images = [dict(r,status="ready",fits={"warp":f"e-{i}/warp.fits"},images={"warp":f"e-{i}/warp.png"})
                          for i,r in enumerate(records) if r["det_id"]]
                for row in images:
                    for name in [row["fits"]["warp"],row["images"]["warp"]]:
                        path=Path(tmp)/"linkages"/gid/name
                        path.parent.mkdir(parents=True,exist_ok=True)
                        path.write_bytes(b"sample frame")
                images[0]["fits"]["mask"]="e-123/mask.fits"
                evidence = {"epochs":images,
                    "sol":{"linkage_verdict":"confirmed_linkage","supported_nights":nights},
                    "verification":clear_receipt(records),"image_summary":{"ready_nights":nights}}
                db.execute("INSERT INTO linkages VALUES(?,?,?,?,?,?,?,?,?)",(
                    gid,"linked",2,2,5.2,.25,json.dumps({"epochs":records}),json.dumps(evidence),store.now()))
                db.commit()
                with self.assertRaises(ValueError):
                    mpc_export.export(gid)
                db.execute("UPDATE linkages SET status='confirmed_unmatched' WHERE linkage_id=?",(gid,))
                submitted={"kind":"submitted","date":"2024-06-18","reference":"Reference A",
                           "name":"Original Observer","party":"external"}
                official={"kind":"linkage_credit","date":"2025-07-21","reference":"MPEC 2025-A12",
                          "name":"Linker Team","party":"team","designation":"2025 AA"}
                db.execute("INSERT INTO linkage_credit_updates(linkage_id,at,records) VALUES(?,?,?)",
                           (gid,store.now(),json.dumps({"events":[submitted,official]})))
                db.commit()
                expected=link_db.linkage(db,gid)["credit"]
            mask = Path(tmp)/"linkages"/gid/"e-123"/"mask.fits"
            mask.parent.mkdir(parents=True)
            with self.assertRaises(FileNotFoundError):
                mpc_export.export(gid)
            mask.write_bytes(b"sample")
            with patch.object(store,"LIMIT_BYTES",42), self.assertRaises(store.StorageLimitError):
                mpc_export.export(gid)
            out = mpc_export.export(gid)
            with ZipFile(out["path"]) as z:
                self.assertIsNone(z.testzip())
                self.assertEqual(z.read("evidence/e-123/mask.fits"),b"sample")
                self.assertEqual(json.loads(z.read("linkage.json"))["credit"],expected)
                receipt=json.loads(z.read("credit.json"))
                self.assertEqual(receipt["credit"],expected)
                self.assertEqual(receipt["credit"]["submitter"]["name"],"Original Observer")
                self.assertEqual(len(receipt["observation_epochs"]),2)
                self.assertIn("2025-07-21",z.read("report.md").decode())
                before,_=mpc_export._observation_files(records,gid,{"ades","mpc80"})
                for filename,b in before.items():
                    self.assertEqual(z.read(filename),b)

    def test_itf_catalog_export_requires_three_nights_and_exact_receipts(self):
        records=[]
        for i in range(3):
            e=dict(sample_epochs()[1],det_id=f"itf-{i}",jd_utc=2456815.6+i*4,band="w",obs_code="F51")
            e['night']=verification._jd_to_datetime(e['jd_utc']).date().isoformat()
            e['flags_json']={'mpc80':mpc_export._obs80(e,'TRACK0'+str(i))}
            records.append(e)
        check=clear_receipt(records)
        with TemporaryDirectory() as tmp, patch.object(store,"DATA",Path(tmp)), closing(link_db.connect()) as db:
            gid='lnk-itf-test'
            with patch.object(verification,'deep_verify_linkage',return_value=check), \
                 patch.object(linkage_evidence.pixels,'products',side_effect=AssertionError('w-band cutout')), \
                 patch.object(linkage_evidence.review,'invoke_images',side_effect=AssertionError('no images')):
                reviewed=linkage_evidence.process(dict(linkage_id=gid,epochs=records,orbit={},status='linked'))
            self.assertEqual(reviewed['status'],'confirmed_itf_unmatched')
            self.assertEqual(reviewed['image_summary']['ready_nights'],[])
            # An ordinary review still works when optional public imaging is unavailable.
            with patch.object(linkage_evidence,'collect',side_effect=AssertionError('unexpected image request')), \
                 patch.object(verification,'deep_verify_linkage',return_value=check):
                visible_bands=[dict(e,band='r') for e in records]
                other=linkage_evidence.process(dict(linkage_id='itf-visible',epochs=visible_bands,orbit={},
                    evidence={'status':'review_error','error':'prior receipt unreadable'}))
                self.assertEqual(other['status'],'confirmed_itf_unmatched')
                self.assertNotIn('error',other)
                self.assertTrue(all(e['status']=='not_queried' for e in other['epochs']))
            fit=dict(epochs=records)
            db.execute("INSERT INTO linkages VALUES(?,?,?,?,?,?,?,?,?)",(
                gid,reviewed['status'],3,3,8,.2,json.dumps(fit),json.dumps(reviewed),store.now()))
            db.commit()
            with ZipFile(mpc_export.export(gid)['path']) as package:
                self.assertEqual(package.read('original-itf.mpc80').decode().splitlines(),[e['flags_json']['mpc80'] for e in records])
                self.assertEqual(len(package.read('observations.psv').splitlines()),5)
                self.assertIn(b'|Pw|',package.read('observations.psv'))
                self.assertIn('纯 MPC ITF 天测链接',package.read('report.md').decode())
                self.assertIn('历史历元超时',package.read('report.md').decode())
            denied=[records[:2], [dict(records[0],source='ps1'),*records[1:]], [*records[:2],dict(records[2],is_missing_pred=True)],
                    [dict(records[0],ra_deg=1.25),*records[1:]]]
            for points in denied:
                db.execute("UPDATE linkages SET orbit_result=? WHERE linkage_id=?",(json.dumps(dict(epochs=points)),gid))
                db.commit()
                with self.assertRaises(ValueError):
                    mpc_export.export(gid)
            self.assertFalse(verification.verified_unmatched(records,dict(status='unmatched'),itf_only=True))
            self.assertFalse(verification.verified_unmatched(records,dict(check,nights=check['nights'][:-1]),itf_only=True))
            blocked=dict(check,nights=[dict(check['nights'][0],status='inconclusive'),*check['nights'][1:]])
            self.assertFalse(verification.verified_unmatched(records,blocked,itf_only=True))
            self.assertFalse(linkage_evidence.visual_confirmed(dict(sol={'linkage_verdict':'confirmed_linkage',
                'supported_nights':['a','b']},image_summary={'ready_nights':['a']})))
