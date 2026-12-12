import io
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import archive
from astropy.io import fits
from astropy.wcs import WCS
import numpy as np
from PIL import Image
import linkage_evidence as evidence
import linkage_pixels as pixels
import store
import verification


def header():
    wcs=WCS(naxis=2)
    wcs.wcs.crval=[180.,-1.]
    wcs.wcs.crpix=[48.,48.]
    wcs.wcs.cdelt=[-0.25/3600,0.25/3600]
    wcs.wcs.ctype=['RA---TAN','DEC--TAN']
    h=wcs.to_header()
    h['EXPTIME']=40.
    h['MJD-OBS']=56800.
    h['TIMESYS']='TAI'
    return h


def report(key):
    entry=dict(key=key,designation=key,all_within_tolerance=True,status='ok')
    return dict(skybot={'frames':[dict(status='ok',jd_utc=2456800.5,objects=[])]},
        mpc_mpchecker=dict(status='ok',objects=[]),jpl_sb_ident=dict(status='ok',objects=[]),
        jpl_horizons=[entry] if key else [])


class EvidenceTests(unittest.TestCase):
    def test_w_band_review_caches_only_a_static_reference_at_the_measured_position(self):
        points=[dict(det_id=f'd{i}',source='itf',obs_code='F51',night=f'2014-05-0{i}',
                     jd_utc=2456800.+i,ra_deg=180.,dec_deg=-1.,band='w') for i in (1,2,3)]
        h=header()
        h['CRPIX1'],h['CRPIX2']=129.,127.
        stream=io.BytesIO()
        fits.PrimaryHDU(np.ones((256,256),dtype='f4'),h).writeto(stream)
        def archive_response(endpoint,params,limit):
            if endpoint=='ps1filenames.py':
                self.assertEqual(params['type'],'stack')
                return b'projcell subcell mjd filename filter type\n1234 001 0 g.fits g stack\n1234 001 0 r.fits r stack','list'
            self.assertEqual((params['red'],params['size'],params['format']),('r.fits',256,'fits'))
            return stream.getvalue(),'stack-url'
        with tempfile.TemporaryDirectory() as tmp, patch.object(store,'DATA',Path(tmp)), \
             patch.object(archive,'_request',side_effect=archive_response) as remote, \
             patch.object(evidence.review,'invoke_images',side_effect=AssertionError('static chart sent to Sol')):
            fit=dict(linkage_id='w-test',orbit={},epochs=points)
            for _ in range(2):
                result=evidence.process(fit,images_only=True)
                self.assertEqual(result['status'],'needs_images')
                self.assertEqual((result['image_summary']['ready_nights'],result['image_summary']['reference_charts']),([],3))
                for e in result['epochs']:
                    self.assertEqual((e['status'],e['images'],e['fits']),('unsupported_archive',{},{}))
                    chart=e['reference_chart']
                    self.assertEqual((chart['band'],chart['position_px']),('r',[128.,129.]))
                    with Image.open(Path(tmp)/'linkages'/'w-test'/chart['image']) as img:
                        self.assertEqual(img.size,(256,256))
            self.assertEqual(remote.call_count,2)

    def test_denied_night_receipts_fall_back_to_real_queries_and_keep_service_errors(self):
        points=[dict(det_id=f'd{i}',obs_code='F51',jd_utc=2456800.5+i,ra_deg=180.,dec_deg=0.) for i in (0,1)]
        failed=report(None)
        failed['mpc_mpchecker']['status']='error'
        with tempfile.TemporaryDirectory() as tmp, \
             patch.object(store,'read_json',side_effect=PermissionError('locked receipt')), \
             patch.object(store,'atomic_json',side_effect=PermissionError('locked receipt')), \
             patch.object(verification,'deep_verify_track',side_effect=[report(None),failed]) as query:
            result=verification.deep_verify_linkage(points,cache_dir=Path(tmp))
        self.assertEqual(query.call_count,2)
        self.assertEqual([r['status'] for r in result['nights']],['unmatched','query_error'])
        self.assertEqual(result['status'],'query_error')
        self.assertEqual(result['pending_sources'][0]['sources'],['MPChecker'])
        self.assertTrue(all(r['cache_warning']=='locked receipt' for r in result['nights']))

    def test_same_night_missing_exposure_gets_its_own_predicted_position(self):
        jd=2456800.6
        night=archive.Time(jd,format='jd').utc.isot[:10]
        detected=dict(det_id='a',source='itf',obs_code='F51',night=night,jd_utc=jd,
                      ra_deg=180.,dec_deg=-1.,band='r')
        rows=[dict(warp=f'data{i}',mjd=jd-2400000.5+dt,band='r') for i,dt in enumerate((0,0.012))]
        def cut(folder,orbit,epoch,row):
            return dict(epoch,archive_warp=row['warp'],exposure_jd_utc=row['mjd']+2400000.5,
                        status='ready',images={},fits={})
        with tempfile.TemporaryDirectory() as temp, patch.object(store,'DATA',Path(temp)), \
             patch.object(pixels,'products',return_value=rows), patch.object(evidence,'_collect_one',side_effect=cut), \
             patch.object(evidence,'_predict',return_value=(179.9,-0.98)):
            epochs=evidence.collect({'linkage_id':'test','orbit':{},'epochs':[detected]})
        self.assertEqual(len(epochs),2)
        self.assertIsNone(epochs[1]['det_id'])
        self.assertTrue(epochs[1]['is_missing_pred'])
        self.assertEqual(epochs[1]['ra_deg'],179.9)

    def test_native_mask_bits_and_wcs_registered_difference(self):
        h=header()
        h['FPA.ZP']=24.
        shape=(96,96)
        science=np.random.default_rng(192).normal(size=shape).astype(np.float32)
        full=np.zeros(shape,dtype=np.uint16)
        full[47,47]=0x2100
        fp=io.BytesIO()
        fits.HDUList([fits.PrimaryHDU(),fits.CompImageHDU(full,header=h)]).writeto(fp)
        aligned=pixels._native_mask_crop(fp.getvalue(),h,shape)
        np.testing.assert_equal(aligned,full)
        cuts={k:(b'',h,plane,'') for k,plane in [('mask',aligned),('warp',science),('stack',science/2)]}
        images,d,pos=pixels.derive(cuts,180.,-1.)
        self.assertEqual(set(images),{'warp','stack','diff','mask'})
        self.assertEqual(d['mask_flags_int'],0x2100)
        self.assertTrue(d['hard_mask'])
        self.assertEqual(d['mask_counts_3']['CR'],1)
        self.assertLess(abs(pos[0]-47.),0.05)
        self.assertLess(abs(pos[1]-48.),0.05)
        with Image.open(io.BytesIO(images['mask'])) as im:
            self.assertEqual(im.getpixel((47,48)),255)

    def test_cross_station_classification_and_missing_epoch_excluded(self):
        epochs=[dict(det_id='d1',obs_code='F51',ra_deg=180,dec_deg=0,jd_utc=2456800.5),
                dict(det_id=None,obs_code='F51',ra_deg=180,dec_deg=0,jd_utc=2456801.5,is_missing_pred=True),
                dict(det_id='d2',obs_code='G96',ra_deg=181,dec_deg=0,jd_utc=2456802.5)]
        with patch.object(verification,'deep_verify_track',side_effect=[report('(123) E'),report('(456) H')]) as calls:
            self.assertEqual(verification.deep_verify_linkage(epochs)['status'],'mixed_known')
            self.assertEqual([c.args[0][0]['obs_code'] for c in calls.call_args_list],['F51','G96'])
        fail=report(None)
        fail['jpl_sb_ident']['status']='timeout'
        with patch.object(verification,'deep_verify_track',side_effect=[report(None),fail]):
            standard = verification.deep_verify_linkage(epochs)
        self.assertEqual(standard['status'],'unmatched')
        self.assertEqual(standard['pending_sources'],[])
        self.assertEqual([(s['obs_code'],s['source'],s['status']) for s in standard['deferred_sources']],
                         [('G96','SB-Ident','timeout')])
        with patch.object(verification,'deep_verify_track',side_effect=[report(None),fail]):
            strict = verification.deep_verify_linkage(epochs,require_sb_ident=True)
        self.assertEqual(strict['status'],'query_error')
        self.assertEqual(strict['pending_sources'][0]['sources'],['SB-Ident'])

    def test_timeout_never_clears_conflicts_failed_sources_or_partial_hits(self):
        r=report(None)
        r['jpl_sb_ident'].update(status='partial',full_query_status='timeout',objects=[])
        self.assertEqual(verification._linkage_night_status(r,3)[0],'unmatched')
        r['jpl_sb_ident']['objects']=[dict(key='num:1',designation='(1) Ceres',separation_arcsec=1)]
        self.assertEqual(verification._linkage_night_status(r,3)[0],'inconclusive')
        self.assertEqual(verification._collect_horizons_candidates(None,None,r['jpl_sb_ident'],(0,0),3)[0]['key'],'num:1')
        for provider, change in [('jpl_sb_ident',{'status':'error'}),('mpc_mpchecker',{'status':'error'}),
                ('jpl_sb_ident',{'status':'partial','full_query_status':'timeout','partition_errors':True})]:
            with self.subTest(provider=provider,change=change):
                bad=report(None)
                bad['jpl_sb_ident']['status']='timeout'
                bad[provider].update(change)
                self.assertEqual(verification._linkage_night_status(bad,3)[0],'query_error')
        r=report(None)
        r['jpl_sb_ident']['status']='timeout'
        r['jpl_horizons']=[{'status':'error'}]
        self.assertEqual(verification._linkage_night_status(r,3)[0],'query_error')
        r['jpl_horizons']=[]
        r['skybot']['frames'][0]['jd_utc']=2500000.5
        self.assertEqual(verification._linkage_night_status(r,3)[0],'query_error')

    def test_sparse_stack_flux_scale_uses_header_precedence_and_exposure(self):
        warp,stack=header(),header()
        warp['FPA.ZP']=24.
        stack['EXPTIME']=200.
        plane=np.zeros((96,96),dtype=np.float32)
        plane[22:30,22:30]=30  # One bright source covers more than twenty pixels.
        cuts={'warp':(b'',warp,plane,''),'stack':(b'',stack,plane,'')}
        for headers,key,expected in [({'ZPT':26.},'ZPT',26.),({'FPA.ZP':25.5,'ZPT':26.},'FPA.ZP',25.5),
                ({'ZPT':'NaN'},'PS1_stack_default',25.)]:
            with self.subTest(key=key):
                stack.pop('FPA.ZP',None)
                stack.update(headers)
                images,d,_=pixels.derive(cuts,180.,-1.)
                self.assertIn('diff',images)
                self.assertEqual(d['diff_matched_sources'],1)
                self.assertEqual(d['diff_calibration']['stack_keyword'],key)
                self.assertAlmostEqual(d['diff_scale'],40/200*10**(.4*(24-expected)))
        stack['EXPTIME']=0
        images,d,_=pixels.derive(cuts,180.,-1.)
        self.assertNotIn('diff',images)
        self.assertEqual(d['diff_scale_method'],'insufficient_calibration')
        stack['EXPTIME']=200
        del warp['FPA.ZP']
        self.assertIsNone(pixels._header_scale(warp,stack)[0])

    def test_local_photometry_counts_independent_common_sources(self):
        image=np.zeros((96,96))
        image[10:90:12,10:90:12]=100
        warp=image*2
        warp[:20]=0
        ratios=pixels._source_ratios(warp,image,np.isfinite(image))
        self.assertEqual(len(ratios),42)
        np.testing.assert_allclose(ratios,2)

    def test_prediction_does_not_supply_second_confirming_night(self):
        events=[dict(night='2014-01-01',is_missing_pred=False,diagnostics={'hard_mask':False},det_id='1',utc='X'),
                dict(night='2014-01-02',is_missing_pred=True,diagnostics={'hard_mask':False},det_id=None,utc='Y')]
        answer={'epoch_verdicts':[dict(epoch=i,verdict='real_point_source') for i in (1,2)],
                'linkage_verdict':'confirmed_linkage'}
        self.assertEqual(evidence._validate(answer,events)['linkage_verdict'],'suspect_linkage')
        answer['epoch_verdicts'].append(dict(epoch=2,verdict='real_point_source'))
        with self.assertRaises(ValueError):
            evidence._validate(answer,events)

    def test_auxiliary_timeout_preserves_independently_corroborated_identity(self):
        r=report(None)
        r['skybot']['frames']=[dict(status='ok',objects=[dict(name='Shindo',number='21390',separation_arcsec=.15)])]
        r['jpl_horizons']=[dict(key='num:21390',designation='(21390) Shindo',
                                status='ok',all_within_tolerance=True)]
        r['jpl_sb_ident']['status']='timeout'
        self.assertEqual(verification._linkage_night_status(r,3),('known_match','(21390) Shindo'))
        r['skybot']['frames'][0]['status']='error'
        self.assertEqual(verification._linkage_night_status(r,3)[0],'query_error')

    def test_end_to_end_review_reuses_cached_sol_receipt(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(store,'DATA',Path(tmp)):
            folder=Path(tmp)/'linkages'/'lnk-test'
            folder.mkdir(parents=True)
            Image.new('L',(96,96)).save(folder/'test.png')
            events=[dict(det_id=str(i),jd_utc=2456800.5+i,night='2014-05-0'+str(i),obs_code='F51',
                status='ready',is_missing_pred=False,band='r',utc=str(i),diagnostics={'hard_mask':False},
                position_px=[47,47],predicted_position_px=[47,47],images={k:'test.png' for k in evidence.COLUMNS})
                for i in (1,2)]
            answer=dict(epoch_verdicts=[dict(epoch=i,verdict='real_point_source') for i in (1,2)],
                    linkage_verdict='confirmed_linkage',reason='test')
            with patch.object(evidence,'collect',return_value=events),patch.object(evidence.review,'invoke_images',
                    return_value=answer) as inv,patch.object(verification,'deep_verify_linkage',
                    return_value={'status':'unmatched'}):
                for _ in range(2):
                    res=evidence.process({'linkage_id':'lnk-test'})
                    self.assertEqual(res['status'],'confirmed_unmatched')
                    self.assertEqual(len(res['sol']['supported_nights']),2)
                inv.assert_called_once()
                with Image.open(folder/'sheet-1.png') as page:
                    self.assertEqual(page.size,(1152,384))
