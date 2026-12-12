import tempfile
import unittest
from contextlib import closing
from pathlib import Path
from unittest.mock import patch

import catalog_view as view
import candidate_credit
import ledger
import store


class CatalogFilterTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(tempfile.TemporaryDirectory())
        self.enterContext(patch.object(store, "DATA", Path(temp)))
        self.db = self.enterContext(closing(ledger.Ledger()))

    def add(self, n, candidates=(), supplemental=(), retained=(), reviewed=True):
        gid = f"ps1-{n:016x}"
        frames = [{"id": f"f0{i}", "filename": f"/ps1/{n}-{i}.fits", "filter": "r", "mjd": 55000+i/24}
                  for i in (1, 2, 3)]
        group = dict(id=gid, label=f"group {n}", size=64, created=store.now(), ra=n, dec=1.,
                     skycell="1000.001", night="2010-01-01", reviewed=reviewed, released=not retained,
                     field_role="search", frames=frames, candidates=list(candidates),
                     supplemental_candidates=list(supplemental), review={"id":gid,"at":store.now()})
        store.save_group(group)
        for fid in retained:
            (store.directory(gid)/(fid+".png")).write_bytes(b"fixture")
        self.db.import_groups([group])
        return gid

    def candidate(self, cid, status, frame="f02", rejected=False):
        return {"id":cid,"label":"候选 "+cid,"status":status,
                "verification":{"status":status,"matched_object":"(1) Ceres" if status=="known_match" else None},
                "follow_up":{"status":"rejected_artifact"} if rejected else None,
                "observations":[{"frame_id":frame}]}

    def test_classification_and_retention_before_pagination(self):
        for i in range(60):
            self.add(i)
        replay=self.candidate("R01","known_match")
        replay["observations"].insert(0, {"frame_id":"f01"})
        replay["supported_frames"]=["f02"]
        new=self.add(61, supplemental=[replay], retained=["f01","f02"])
        mixed=self.add(62,[self.candidate("C01","known_match"),self.candidate("C02","unmatched","f03")],
                       retained=["f02","f03"])
        rejected=self.add(63,[self.candidate("C01","unmatched",rejected=True)])
        missing=self.add(64,[self.candidate("C01","known_match")],retained=["f02"])
        (store.directory(missing)/"f02.png").unlink()
        self.add(65,retained=["f01"],reviewed=False)
        first=view.page(0,1,kind="known",images="retained")
        self.assertEqual((first["total"],first["overall"]),(2,64))
        both=[*first["items"],*view.page(1,1,kind="known",images="retained")["items"]]
        self.assertEqual({r["id"] for r in both},{new,mixed})
        target = next(r for r in both if r["id"]==new)["targets"][0]
        self.assertEqual({k:v for k,v in target.items() if k!="credit"},
                         {"id":"R01","kind":"known","name":"(1) Ceres","frame":"f02"})
        self.assertEqual(target["credit"]["roles"]["discovery"]["status"],"not_applicable")
        self.assertEqual([r["id"] for r in view.page(0,50,kind="candidate")["items"]],[mixed])
        self.assertEqual(view.page(0,50,kind="empty")["total"],60)
        self.assertEqual(view.page(0,50,kind="rejected")["items"][0]["id"],rejected)
        self.assertEqual(view.page(0,50,kind="known",images="released")["items"][0]["id"],missing)
        self.assertEqual(view.page(0,50,kind="candidate",images="released")["total"],0)

    def test_sequence_pages_and_deep_link_to_older_filtered_group(self):
        for i in range(24):
            self.add(i,[self.candidate("C01","known_match")],retained=["f02"])
        self.add(25)
        p=view.page(0,50,kind="known")
        last=p["items"][-1]["id"]
        first=view.state(kind="known",images="retained",offset=0)
        self.assertEqual((first["nav_limit"],len(first["recent"])),(16,16))
        state=view.state(last,kind="known",images="retained")
        self.assertEqual((state["nav_offset"],state["total_groups"],state["overall_groups"]),(16,24,24))
        self.assertEqual(len(state["recent"]),8)
        self.assertEqual(state["groups"][0]["id"],last)
        self.assertIn(last,[r["id"] for r in state["recent"]])
        self.assertEqual(view.state(kind="candidate")["groups"],[])
        with self.assertRaises(ValueError):
            view.page(0,50,kind="invalid")

    def test_in_memory_summary_refreshes_on_followup_and_release(self):
        gid=self.add(1,[self.candidate("C01","unmatched")],retained=["f02"])
        self.assertEqual(view.page(0,50,kind="candidate",images="retained")["total"],1)
        g=store.group(gid)
        g["candidates"][0]["follow_up"]={"status":"rejected_artifact"}
        store.save_group(g)
        (store.directory(gid)/"f02.png").unlink()
        view.invalidate()
        self.assertEqual(view.page(0,50,kind="candidate")["total"],0)
        found=view.page(0,50,kind="rejected",images="released")["items"]
        self.assertEqual([r["id"] for r in found],[gid])

    def test_credit_role_and_status_match_same_candidate_before_paging(self):
        def supported(candidate):
            frame = candidate["observations"][0]["frame_id"]
            midpoint = 2455000.5 + int(frame[1:]) / 24
            candidate["observations"][0]["jd_utc"] = midpoint
            candidate["credit_records"] = {"measurements":{frame:{
                "name":"Lin", "image":"test-warp", "method":"PSF", "astCat":"Gaia3",
                "ra":20., "dec":1., "jd_utc":midpoint,
                "itf":{"status":"clear","evidence":"ITF comparison"},
                "published":{"status":"clear","evidence":"published comparison"}}}}
            return candidate
        mixed = self.add(1,[self.candidate("C01","known_match"),supported(self.candidate("C02","unmatched"))])
        replay = self.add(2,supplemental=[supported(self.candidate("R01","known_match"))])
        match = self.add(3,[supported(self.candidate("C01","known_match")),self.candidate("C02","unmatched")])
        self.add(4)
        pages = [view.page(i,1,kind="known",role="measurement",credit_status="supported") for i in range(2)]
        self.assertEqual([p["total"] for p in pages],[2,2])
        self.assertEqual({p["items"][0]["id"] for p in pages},{replay,match})
        self.assertEqual([t["id"] for t in view.state(match,kind="known",role="measurement",
            credit_status="supported",include_usage=False)["groups"][0]["candidates"]],["C01"])
        replay_credit = view.detail(replay)["candidates"][0]["credit"]
        self.assertEqual(replay_credit["epochs"][0]["obs_code"],"F51")
        self.assertEqual(replay_credit["roles"]["measurement"]["name"],"Lin")
        self.assertEqual(replay_credit["submitter"]["status"],"pending")
        self.assertEqual(view.page(0,10,kind="known",role="measurement",credit_status="all")["total"],3)
        self.assertEqual(view.page(0,10,role="measurement",credit_status="all")["total"],4)
        self.assertEqual(view.page(0,10,role="discovery",credit_status="supported")["total"],0)
        self.assertEqual(view.page(0,10,role="all",credit_status="supported")["total"],3)
        self.assertNotIn(mixed,{p["items"][0]["id"] for p in pages})
        with self.assertRaises(ValueError):
            view.page(0,10,role="invented")

    def test_registered_official_event_invalidates_role_filter(self):
        gid = self.add(1,[self.candidate("C01","unmatched")])
        kw = dict(role="discovery",credit_status="confirmed")
        self.assertEqual(view.page(0,5,**kw)["total"],0)
        initial = candidate_credit.read(group=gid,candidate="C01")
        event = dict(kind="discovery_credit",date="2026-01-01",reference="MPEC 2026-A01 (test fixture)",
                     name="Lee",party="team",designation="2022 AA")
        candidate_credit.save(None,gid,"C01",initial["revision"],{"events":[event]})
        self.assertEqual([r["id"] for r in view.page(0,5,**kw)["items"]],[gid])

    def test_official_source_revision_refreshes_cached_candidate_without_group_write(self):
        gid=self.add(3,[self.candidate("C01","known_match")])
        self.assertEqual(view.page(0,5)["items"][0]["id"],gid)
        with patch.object(candidate_credit,"legacy",wraps=candidate_credit.legacy) as assess:
            view.page(0,5)
            assess.assert_not_called()
            marker=store.DATA/"credit-sources"/".revision"
            marker.parent.mkdir(exist_ok=True)
            marker.touch()
            view.page(0,5)
            assess.assert_called_once()

    def test_sequence_skips_empty_manifests_but_deduplicates_their_footprints_and_exposures(self):
        empty = self.add(1)
        sequence = store.group(empty)
        replay = self.add(2, supplemental=[self.candidate("R01", "known_match")])
        # Simulate a supplemental-only record from before the display index existed.
        (store.DATA / "observation-index" / replay).unlink()
        self.assertEqual(store.observation_ids(), [replay])
        pending = self.add(3, reviewed=False, retained=["f02"])
        group = store.group(pending)
        group["screening"] = {"id":"screen", "version":"v1", "tracks":[{"id":"T01","observations":[]}]}
        store.save_group(group)
        self.db.enqueue_screen(group)
        with patch.object(store, "group", wraps=store.group) as load, \
             patch.object(store, "inventory", side_effect=AssertionError("blocking inventory")):
            state = view.state(include_usage=False, prefer=pending)
            self.assertEqual(state["groups"][0]["id"], pending)
            self.assertEqual({r["id"] for r in state["recent"]}, {replay, pending})
            self.assertNotIn(empty, [call.args[0] for call in load.call_args_list])
        self.assertTrue(self.db.occupied(sequence["ra"], sequence["dec"], sequence["size"]))
        self.assertTrue(self.db.seen_sequence(sequence, sequence["size"]))
        self.assertIsNone(self.db.claim("new-batch", 0, sequence, sequence["size"]))
        self.assertEqual([r["id"] for r in view.page(0, 50, kind="empty")["items"]], [empty])
        group["reviewed"] = True
        store.save_group(group)
        view.invalidate()
        state = view.state(include_usage=False, prefer=pending)
        self.assertEqual([r["id"] for r in state["recent"]], [replay])
        self.assertEqual(state["groups"][0]["id"], replay)
