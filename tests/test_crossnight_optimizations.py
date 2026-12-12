import io
import json
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import archive
import catalog_sources
import known_filter
import known_astrometry
import link_db
import link_engine
import link_pipeline
import linkage_evidence as evidence
import native_mask
import sb_partitions
import sol_traffic
import store
import verification
from linkage_batches import VisualBatcher
from PIL import Image


def epoch(day,i=0):
    return dict(det_id=f"d{day}-{i}",night=f"2014-06-{day:02}",jd_utc=2456815.6+day+i*.015,
                obs_code="F51",ra_deg=180.,dec_deg=0.,band="r",source="ps1",status="ready",
                is_missing_pred=False,utc=f"2014-06-{day:02}T12:00:00Z",position_px=[47.,47.],
                predicted_position_px=[47.,47.],diagnostics={"hard_mask":False},
                images={k:f"{k}.png" for k in evidence.COLUMNS})


def decision(points):
    return dict(linkage_verdict="confirmed_linkage",reason="fixture",epoch_verdicts=[
        dict(epoch=i+1,verdict="real_point_source",reason="fixture") for i in range(len(points))])


class CrossnightOptimizations(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(store,"DATA",self.root))

    def test_ranges_reused_and_server_full_response_supported(self):
        payload=bytes(range(256))*1600
        class Response(io.BytesIO):
            def __init__(self,raw,status,headers):
                super().__init__(raw)
                self.status,self.headers=status,headers
        def serve(request,timeout):
            lo,hi=map(int,request.get_header("Range")[6:].split("-"))
            hi=min(hi,len(payload)-1)
            return Response(payload[lo:hi+1],206,{"Content-Range":f"bytes {lo}-{hi}/{len(payload)}","ETag":'"one"'})
        with patch.object(native_mask,"urlopen",side_effect=serve) as fetch:
            for _ in range(2):
                with native_mask.MaskReader("https://fixture/m1") as f:
                    f.seek(70000);self.assertEqual(f.read(85000),payload[70000:155000])
                    f.seek(-5,2);self.assertEqual(f.read(),payload[-5:])
            self.assertEqual(fetch.call_count,4)
        with patch.object(native_mask,"urlopen",return_value=Response(payload,200,{})) as fetch:
            with native_mask.MaskReader("https://fixture/m2") as f:
                f.seek(130000);self.assertEqual(f.read(100),payload[130000:130100])
            fetch.assert_called_once()

    def test_timed_out_partitions_resume_and_must_cover_whole_catalog(self):
        calls=[]
        def remote(obs,width,mag,timeout,*,constraints):
            calls.append(tuple(constraints))
            return {"status":"ok","objects":[]}
        path=self.root/"shards.json"
        previous={"status":"timeout","objects":[]}
        with patch.object(sb_partitions,"REQUESTS_PER_PASS",3):
            partial=sb_partitions.resume(path,remote,{},.05,24,previous)
            self.assertEqual((partial["status"],partial["completed_partitions"]),("partial",3))
            self.assertEqual(partial["full_query_status"],"timeout")
            while partial['remaining_partitions']:
                partial=sb_partitions.resume(path,remote,{},.05,24,previous)
        self.assertEqual(partial["status"],"ok")
        self.assertEqual(len(set(calls)),37)
        self.assertEqual(len(calls),37)
        self.assertIn(("om|ND",),calls)
        self.assertIn(("om|LT|10",),calls)
        self.assertIn(("om|GE|350",),calls)

    def test_strict_recheck_reuses_primary_receipts_and_standard_keeps_partition_progress(self):
        points=[epoch(1),epoch(6)]
        def sky(obs,radius):
            return dict(obs,status='ok',objects=[])
        def sb(obs,width,mag,timeout,*,constraints=None):
            return dict(status='ok' if constraints else 'timeout',objects=[])
        with patch.object(verification,'_query',side_effect=sky) as skybot, \
             patch.object(verification,'_query_mpchecker',return_value={'status':'ok','objects':[]}) as mp, \
             patch.object(verification,'_query_sb_ident',side_effect=sb) as jpl, \
             patch.object(sb_partitions,'REQUESTS_PER_PASS',1):
            kwargs={'cache_dir':self.root/'checks'}
            loose=verification.deep_verify_linkage(points,**kwargs)
            self.assertEqual((loose['status'],len(loose['deferred_sources'])),('unmatched',2))
            strict=verification.deep_verify_linkage(points,require_sb_ident=True,**kwargs)
            self.assertEqual(strict['status'],'query_error')
            again=verification.deep_verify_linkage(points,**kwargs)
            self.assertEqual((again['status'],[d['completed_partitions'] for d in again['deferred_sources']]),
                             ('unmatched',[1,1]))
            self.assertEqual((skybot.call_count,mp.call_count,jpl.call_count),(2,2,4))

    def test_known_preflight_requires_all_epochs_and_horizons(self):
        epochs=[epoch(1,0),epoch(1,1),epoch(6,0),epoch(6,1)]
        for i,e in enumerate(epochs):
            e["ra_deg"] += i*.002
        def sky(p,radius):
            return dict(p,status="ok",objects=[dict(name="Shindo",number="21390",separation_arcsec=.2)])
        def exact(spec,points,tol):
            return dict(key=spec['key'],status='ok',all_within_tolerance=True,
                        frames=[{"ra_pred":p["ra"],"dec_pred":p["dec"]} for p in points])
        with patch.object(verification,'_query',side_effect=sky) as skybot,patch.object(verification,'_query_horizons',side_effect=exact) as horizons, \
                patch.object(evidence,'collect',side_effect=AssertionError("unnecessary cutout")):
            out=evidence.process(dict(linkage_id="ctrl",epochs=epochs),precheck_known=True)
            self.assertEqual((out['status'],skybot.call_count,horizons.call_count),('known_match',4,2))
        def mixed(p,radius):
            r=sky(p,radius)
            if p['frame_id']==epochs[1]['det_id']:
                r['objects'][0].update(name='Ceres',number='1')
            return r
        with patch.object(verification,'_query',side_effect=mixed),patch.object(verification,'_query_horizons') as horizons:
            self.assertIsNone(verification.positive_linkage(epochs,self.root/'mixed'))
            horizons.assert_not_called()

    def test_auxiliary_missing_cutout_does_not_block_two_measured_nights(self):
        pts=[epoch(1),epoch(6)]
        missing=dict(epoch(1,2),det_id=None,status="partial_products",is_missing_pred=True)
        with patch.object(evidence,"collect",return_value=[*pts,missing]),patch.object(evidence,"render_triptych_sheet",return_value=([],[])), \
                patch.object(evidence.review,"invoke_images",return_value=decision(pts)) as model, \
                patch.object(verification,"deep_verify_linkage",return_value={"status":"unmatched"}):
            result=evidence.process(dict(linkage_id="ready"))
        self.assertEqual(result['status'],'confirmed_unmatched')
        self.assertEqual(len(result['image_summary']['unavailable']),1)
        model.assert_called_once()
        partial=dict(status='query_error',pending_sources=[dict(sources=['SB-Ident'])])
        result={}
        self.assertEqual(evidence._apply_verification(result,partial),'verification_partial')
        self.assertEqual(result['verification']['status'],'query_error')
        self.assertEqual(evidence._apply_verification(result,dict(status='query_error',pending_sources=[dict(sources=['SkyBoT'])])),'query_error')
        self.assertEqual(evidence._apply_verification(result,dict(status='unmatched')),'needs_images')

    def test_anonymous_four_epochs_merge_across_ra_zero_and_fast_mode_is_selectable(self):
        points=[dict(epoch(1,i),tracklet_id=None,ra_deg=(359.999+i*.001)%360) for i in range(4)]
        tracks=list(link_engine._tracklets(points,"main-belt"))
        self.assertEqual([len(t[0]) for t in tracks],[4])
        points[1]['ra_deg']=(points[0]['ra_deg']+180*.015*24/3600)%360
        self.assertEqual(list(link_engine._tracklets(points[:2],"main-belt")),[])
        self.assertEqual(len(list(link_engine._tracklets(points[:2],"main-belt",wide=True))),1)

    def test_ps1_pair_budget_preserves_triples_pure_itf_and_ranking(self):
        import numpy as np
        points=[dict(epoch(day),source=source) for day,source in
                [(1,'itf'),(5,'itf'),(9,'ps1'),(13,'ps1')]]
        tracks=[([p],p['jd_utc'],None,None) for p in points]
        hypotheses={(0,1):(.8,None),(0,2):(.4,None),(1,2):(.3,None),(0,3):(.1,None)}
        with patch.object(link_engine,'_tracklets',return_value=tracks), \
             patch.object(link_engine.orbit,'geometry',return_value=(np.arange(4),None,None)), \
             patch.object(link_engine,'_hypotheses',return_value=hypotheses), \
             patch.object(link_engine,'RecoveryIndex'),patch.object(link_engine.orbit,'fit',return_value=None) as fit:
            stats={}
            list(link_engine.search(points,ps1_pair_budget=1,stats=stats))
            actual=[[p['det_id'] for p in c.args[0]] for c in fit.call_args_list]
            self.assertEqual(actual,[[points[i]['det_id'] for i in ids] for ids in ((0,1,2),(0,3),(0,1))])
            self.assertEqual(stats,dict(ps1_pair_fits=1,ps1_pairs_skipped=2))
            fit.reset_mock()
            list(link_engine.search(points,ps1_pair_budget=0,stats=stats))
            self.assertEqual((fit.call_count,stats['ps1_pairs_skipped']),(5,0))

    def test_old_run_resumes_uncapped_and_new_budget_is_frozen(self):
        rows=json.loads((Path(__file__).parent/'fixtures/shindo-2014.json').read_text())['observations']
        file=self.root/'known.obs'
        file.write_text('\n'.join(rows)+'\n')
        with closing(link_db.connect()) as db:
            catalog_sources.ingest_itf(db,file)
        dates=('2014-06-07','2014-06-19')
        link_pipeline.run('budget',*dates,ps1_pair_budget=17)
        with self.assertRaises(ValueError):
            link_pipeline.run('budget',*dates,ps1_pair_budget=2)
        with closing(link_db.connect()) as db,db:
            config=json.loads(db.execute("SELECT config FROM link_runs WHERE name='budget'").fetchone()[0])
            self.assertEqual(config.pop('ps1_pair_budget'),17)
            db.execute("UPDATE link_runs SET config=? WHERE name='budget'",(json.dumps(config),))
        self.assertEqual(link_pipeline.run('budget',*dates)['status'],'complete')
        self.assertEqual(link_pipeline.status('budget')['runs'][0]['config']['ps1_pair_budget'],0)

    def test_partial_epoch_refetches_only_the_missing_product(self):
        from tests.test_linkage_evidence import header
        import linkage_pixels as pixels
        import numpy as np
        from astropy.io import fits
        h=header()
        h["FPA.ZP"]=25.
        plane=np.random.default_rng(803).normal(size=(96,96)).astype("f4")
        def cut(kind,ra,dec):
            array=np.zeros_like(plane) if kind=="mask" else plane
            stream=io.BytesIO()
            fits.PrimaryHDU(array,header=h).writeto(stream)
            return stream.getvalue(),h,array,kind
        def first(kind,ra,dec):
            if kind=="mask":
                raise OSError("temporary archive outage")
            return cut(kind,ra,dec)
        point=dict(epoch(1),jd_utc=pixels.midpoint(h),dec_deg=-1.)
        row={k:k for k in ("warp","mask","stack")}
        row["band"]="r"
        folder=self.root/"linkages"/"test"
        with patch.object(evidence,"PIXEL_VERSION",1),patch.object(evidence,"_predict",return_value=(180.,-1.)),patch.object(pixels,"fetch",side_effect=first):
            bad=evidence._collect_one(folder,{},point,row)
        self.assertEqual(bad["status"],"partial_products")
        with patch.object(evidence,"PIXEL_VERSION",1),patch.object(evidence,"_predict",return_value=(180.,-1.)),patch.object(pixels,"fetch",side_effect=cut) as retry:
            good=evidence._collect_one(folder,{},point,row)
            again=evidence._collect_one(folder,{},point,row)
        self.assertEqual(good["status"],"ready")
        self.assertEqual(again,good)
        self.assertEqual([args.args[0] for args in retry.call_args_list],["mask"])
        old_diff=(folder/good['images']['diff']).read_bytes()
        with patch.object(evidence,"_predict",return_value=(180.,-1.)),patch.object(pixels,"fetch",side_effect=AssertionError('archived FITS should be reused')):
            updated=evidence._collect_one(folder,{},point,row)
            self.assertEqual(updated,evidence._collect_one(folder,{},point,row))
        self.assertEqual(updated['fits'],good['fits'])
        self.assertNotEqual(updated['images']['diff'],good['images']['diff'])
        self.assertEqual((folder/good['images']['diff']).read_bytes(),old_diff)

    def test_historical_snapshot_selection_skips_unusable_trees_and_shares_by_night(self):
        import numpy as np
        import orbit_fit
        from datetime import date
        day="2014-06-07"
        jd=date.fromisoformat(day).toordinal()+1721424.5
        elem=np.array([[jd,2.5,.02,.1,2.,1.,.5,.0043,1.]])
        modern=elem.copy();modern[0,0]+=4100
        target=known_filter.cache_path()
        target.parent.mkdir(parents=True)
        np.savez(target,names=np.array([b"21390"]),elements=modern)
        with closing(link_db.connect()) as db:
            for station in ("F51","G96"):
                dates=np.array([jd+.1,jd+.115,jd+.13])
                times,sites,_=orbit_fit.station_state(dates,station)
                for i,(utc,tdb,site) in enumerate(zip(dates,times,sites)):
                    vec=known_filter._relative(elem,tdb,site)[0]
                    ra=np.degrees(np.arctan2(vec[1],vec[0]))%360
                    dec=np.degrees(np.arcsin(vec[2]))
                    db.execute("""INSERT INTO catalog_detections(det_id,source,obs_code,night,jd_utc,ra_deg,dec_deg)
                                  VALUES(?,?,?,?,?,?,?)""",(station+str(i),"ps1",station,day,utc,ra,dec))
            db.commit()
            miss=known_filter.apply(db,day,day)
            self.assertEqual((miss["coarse_trees"],miss["deferred"]),(0,6))
            past=target.parent/"epochs"/(day+".npz")
            past.parent.mkdir()
            np.savez(past,names=np.array([b"21390"]),elements=elem)
            matched=known_filter.apply(db,day,day)
        self.assertEqual((matched["coarse_trees"],matched["local_known"]),(1,6))

    def test_published_historical_measurements_exclude_tracks_but_retain_singletons(self):
        sample=json.loads((Path(__file__).parent/"fixtures/shindo-2014.json").read_text())
        rows=[r for r in sample["observations"] if r[77:80]=="F51"]
        known=self.root/"published.obs"
        known.write_text("\n".join(rows)+"\n",encoding="ascii")
        path=self.root/"anonymous.obs"
        path.write_text("\n".join("     "+r[23:25].rjust(7)+r[12:] for r in rows[:4])+"\n",encoding="ascii")
        with closing(link_db.connect()) as db:
            catalog_sources.ingest_itf(db,path)
            self.assertEqual(known_astrometry.import_published(db,known)["added"],len(rows))
            self.assertEqual(known_astrometry.import_published(db,known)["added"],0)
            result=known_filter.apply(db,'2014-06-01','2014-06-30')
            self.assertEqual((result["observed_known"],result["observation_hints"]),(3,1))
            self.assertEqual(db.execute("SELECT count(*) FROM known_observation_matches").fetchone()[0],4)
            self.assertEqual(db.execute("SELECT count(*) FROM catalog_detections WHERE known_status='near_known'").fetchone()[0],1)

    def test_holds_survive_and_new_snapshot_can_promote_real_track(self):
        s=json.loads((Path(__file__).parent/"fixtures/shindo-2014.json").read_text())
        path=self.root/"input.obs"
        path.write_text("\n".join(r for r in s["observations"] if r[77:80]=='F51')+"\n")
        with closing(link_db.connect()) as db:
            catalog_sources.ingest_itf(db,path)
        first=link_pipeline.run("seeds","2014-06-07","2014-06-19")
        self.assertEqual((first["linkages"],first["held"]),(0,1))
        path.write_text("\n".join(s["observations"]+s["next_night"])+"\n")
        with closing(link_db.connect()) as db:
            catalog_sources.ingest_itf(db,path)
        second=link_pipeline.recover_holds("seeds","extended")
        self.assertEqual((second["linkages"],second["held"]),(1,0))
        with closing(link_db.connect()) as db:
            fit = db.execute("SELECT l.* FROM run_links JOIN linkages l USING(linkage_id) WHERE run='extended'").fetchone()
            self.assertEqual((fit["n_nights"],fit["n_obs"]),(4,15))
            source=json.loads(fit['orbit_result'])['seed_linkage']
            self.assertEqual(link_db.read_fit(db,source)['status'],'two_night_hold')

    def test_combined_sheet_keeps_per_linkage_votes_and_atomic_receipts(self):
        batch=VisualBatcher(sol_traffic.Traffic(1),dwell=1)
        def submit(gid):
            folder=self.root/'linkages'/gid
            folder.mkdir(parents=True)
            Image.new("L",(96,96),100).save(folder/'frame.png')
            rows=[dict(epoch(i),images={k:'frame.png' for k in evidence.COLUMNS}) for i in (1,6)]
            return batch.submit(folder,rows,[],gid,lambda:self.fail('expected a shared sheet'))
        answers={"results":[dict(decision([1,6]),group=i) for i in (2,1)]}
        with patch.object(evidence.review,"invoke_images",return_value=answers) as model, ThreadPoolExecutor(2) as pool:
            one,two=list(pool.map(submit,['alpha','beta']))
        model.assert_called_once()
        self.assertEqual(one['call_id'],two['call_id'])
        self.assertNotEqual(one['batch_group'],two['batch_group'])
        self.assertEqual(batch.cached('alpha','alpha'),one)
        self.assertEqual(batch.cached('beta','beta'),two)
        self.assertIsNone(batch.cached('alpha','beta'))

    def test_recovery_prefilter_wraps_ra_and_records_failed_nights(self):
        import orbit_fit
        import numpy as np
        with closing(link_db.connect()) as db,db:
            db.execute("INSERT INTO link_runs(name,config,status,updated) VALUES('r','{}','running','t')")
            for i,ra in enumerate((359.99,.01,180.)):
                det=str(i)
                db.execute("""INSERT INTO catalog_detections(det_id,source,obs_code,night,jd_utc,ra_deg,dec_deg)
                        VALUES(?,'ps1','F51','2014-06-07',2456815.8,?,0)""",(det,ra))
                db.execute("INSERT INTO run_inputs(run,night,det_id) VALUES('r','2014-06-07',?)",(det,))
            nights={('2014-06-07','F51'):(2456815.6,2456815.8),('2014-06-08','F51'):(2456816.6,2456816.8)}
            dirs=np.vstack((orbit_fit.direction([359.99,0,.01],[0,0,0]),np.full((3,3),np.nan)))
            warnings=[]
            with patch.object(orbit_fit,'sightlines',return_value=dirs):
                selected=list(link_pipeline._extensions(db,'r',{'orbit':{'state_vec':[],'epoch_jd_tdb':0}},nights,warnings))
            self.assertEqual({r['det_id'] for r in selected},{'0','1'})
            self.assertEqual(warnings,[{'night':'2014-06-08','station':'F51','reason':'orbit_propagation_failed'}])
