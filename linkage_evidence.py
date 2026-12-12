"""Fetch and inspect PS1 cutouts only for fitted multi-night linkage candidates."""
import hashlib
import io
import json
import math
import uuid

import archive
import numpy as np
from PIL import Image
import linkage_pixels as pixels
import review
import sol_traffic
import store
import verification

VERSION = 1
PIXEL_VERSION = 2
COLUMNS = ('warp', 'stack', 'diff')
VOTES = {'real_point_source','weak_point_source','artifact','empty_non_detection','masked_gap'}


def _hash(obj):
    return hashlib.sha256(json.dumps(obj, sort_keys=True, allow_nan=False).encode()).hexdigest()[:24]


def _write(folder, files):
    # Writers share the image lock and quota with the legacy FITS downloader.
    with store.lock():
        folder.mkdir(exist_ok=True, parents=True)
        store._ensure_capacity(store.inventory()[1], sum(map(len, files.values())), (), None)
        for name, content in files.items():
            dest = folder / name
            scratch = folder / ('.' + name + '.tmp')
            try:
                scratch.write_bytes(content)
                store._replace(scratch, dest)
            finally:
                scratch.unlink(missing_ok=True)


def _predict(orbit, jd):
    from orbit_fit import predict
    ra, dec = predict(orbit, jd, 'F51')
    return float(ra),float(dec)


def _collect_one(folder, orbit, epoch, row):
    missing = bool(epoch.get('is_missing_pred'))
    legacy_key = 'e-' + _hash([1, row, epoch, orbit])
    key = 'e-' + _hash([PIXEL_VERSION, row, epoch, orbit])
    cache = folder / key / 'epoch.json'
    saved = store.read_cached_json(cache)
    if saved is not None:
        if saved['status'] == 'ready' and all((folder / name).is_file() for name in
                                             (*saved['images'].values(), *saved['fits'].values())):
            return saved
    else:
        saved = store.read_cached_json(folder/legacy_key/'epoch.json') or {}
    ra, dec = epoch['ra_deg'], epoch['dec_deg']
    fresh = set()
    def load_product(kind, ra, dec):
        rel = saved.get('fits',{}).get(kind)
        if (rel in (f'{key}/{kind}.fits',f'{legacy_key}/{kind}.fits')
                and kind not in saved.get('product_errors',{}) and (folder/rel).is_file()):
            path = folder/rel
            data = path.read_bytes()
            header, plane = archive._image_hdu(data)
            if not (kind=='mask' and saved.get('diagnostics',{}).get('mask_flags_int') is None
                    and header.get('MASKSRC')!='NATIVE'):
                return data,header,plane,saved['source_paths'][kind]
        fresh.add(kind)
        return pixels.fetch(row[kind],ra,dec)
    science = load_product('warp',ra,dec)
    jd = pixels.midpoint(science[1])
    if missing:
        header = science[1]
        start = archive.Time(float(header['MJD-OBS']),format='mjd',scale=header.get('TIMESYS','TAI').strip().lower())
        ref_mjd = epoch.get('reference_mjd',row['mjd'])
        if min(abs(start.utc.mjd-ref_mjd),abs(start.tai.mjd-ref_mjd))*86400>2.0:
            raise ValueError('Warp header does not correspond to the expected physical exposure')
    band = str(science[1].get('FPA.FILTERID',row['band'])).strip().split('.')[0]
    if band!=row['band']:
        raise ValueError('Warp header filter differs from archive listing')
    if not missing and abs(jd - epoch['jd_utc']) * 86400 > 3.0:
        raise ValueError('Warp header UTC midpoint differs from catalog measurement by more than 3 s')
    pra,pdec = _predict(orbit,jd)
    if missing:
        if 'warp' not in saved.get('fits',{}) and verification._separation(ra,dec,pra,pdec) > .25:
            science = pixels.fetch(row['warp'],pra,pdec)
        ra, dec = pra, pdec
    cuts = {'warp': science}
    errors = {}
    for kind in ('mask','stack'):
        if not row[kind]:
            errors[kind] = '归档清单中无对应产品'
            continue
        try:
            cuts[kind] = load_product(kind,ra,dec)
        except (OSError,ValueError) as exc:
            errors[kind] = str(exc)
    try:
        displays, diagnostics, position = pixels.derive(cuts,ra,dec)
    except (OSError,ValueError):
        # Preserve independently usable science and ancillary products on a bad auxiliary WCS/plane.
        displays,diagnostics,position = pixels.derive({'warp':science},ra,dec)
        for kind in ('stack','mask'):
            if kind not in cuts:
                continue
            try:
                images,diag,_ = pixels.derive({'warp':science,kind:cuts[kind]},ra,dec)
                displays.update(images)
                diagnostics.update(diag)
            except (OSError,ValueError) as exc:
                errors[kind] = str(exc)
    if 'stack' in cuts and 'diff' not in displays:
        errors['diff'] = diagnostics.get('diff_scale_method','insufficient_common_coverage')
    wcs = archive._wcs(science[1])
    from astropy.coordinates import SkyCoord
    px,py = SkyCoord(pra,pdec,unit='deg').to_pixel(wcs)
    files = {k+'.fits': cut[0] for k,cut in cuts.items() if k in fresh}
    files.update({k+'.png': data for k,data in displays.items()})
    _write(folder/key,files)
    complete = all(k in displays for k in (*COLUMNS,'mask')) and (
        diagnostics.get('mask_flags_int') is not None or not diagnostics['finite_center'])
    result = dict(epoch, status='ready' if complete else 'partial_products',
        exposure_jd_utc=jd, utc=archive.Time(jd,format='jd',scale='utc').isot+'Z',
        ra_deg=ra,dec_deg=dec,band=row['band'],source_paths={k: cut[3] for k,cut in cuts.items()},
        archive_warp=row['warp'], diagnostics=diagnostics,position_px=position, product_errors=errors,
        predicted_position_px=[float(px),float(pixels.SIZE-1-py)],
        images={k:f'{key}/{k}.png' for k in displays},
        fits={k:f'{key}/{k}.fits' if k in fresh else saved['fits'][k] for k in cuts})
    if missing:
        result.update(jd_utc=jd,night=result['utc'][:10])
    warning = store.write_cached_json(cache,result)
    if warning:
        result['cache_warning'] = warning
    return result


def _archive_gap(e):
    if e['obs_code'] != 'F51':
        return f"PS1 DR2 未收录 {e['obs_code']} 台站的原始曝光"
    if (e.get('band') or '').strip().lower() == 'w':
        return 'PS1 DR2 未收录 F51 的 w 波段单次曝光'
    if not '2009-06-01' <= e['night'] <= '2015-03-01':
        return '观测日期超出 PS1 DR2 单次曝光的覆盖时段'
    return None


def _unavailable(epoch, status, detail):
    return dict(epoch, status=status, detail=detail,images={},fits={})


def _reference_chart(folder, epoch):
    ra, dec, band = epoch['ra_deg'], epoch['dec_deg'], epoch.get('band')
    key = 'e-' + _hash(['reference-stack-v1', ra, dec, band])
    directory = folder/key
    receipt = directory/'reference.json'
    try:
        if (directory/'stack.png').is_file() and (directory/'stack.fits').is_file():
            cached = store.read_cached_json(receipt)
            if cached is not None:
                return cached
        stack = pixels.reference_stack(ra, dec, band)
        if stack is None:
            return dict(status='no_coverage', detail='PS1 DR2 在该坐标没有可用的叠加参考图')
        meta, files = stack
        _write(directory, files)
        chart = dict(meta, status='ready', image=f'{key}/stack.png', fits=f'{key}/stack.fits')
        warning = store.write_cached_json(receipt, chart)
        if warning:
            chart['cache_warning'] = warning
        return chart
    except (OSError, ValueError) as exc:
        return dict(status='fetch_error', detail=str(exc))


def collect(linkage):
    folder = store.DATA/'linkages'/store.identifier(linkage['linkage_id'])
    orbit = linkage['orbit']
    measured = sorted((dict(e,is_missing_pred=False) for e in linkage['epochs'] if e.get('det_id')),
                      key=lambda e:e['jd_utc'])
    result = []
    nights = {}
    matched = set()
    current_listings = {}
    def lookup(ra, dec, mjd):
        # DR2 is an archival release. Cache successful listings for retrying downstream stages.
        position = (ra,dec)
        if position in current_listings:
            return current_listings[position]
        receipt = folder/'listings'/(_hash([ra,dec])+'.json')
        rows = store.read_cached_json(receipt)
        if rows is not None:
            nearby = [r for r in rows if abs(r["mjd"]-mjd)*86400 <= 120]
            if all(r.get("mask") and r.get("stack") for r in nearby):
                return rows
        rows = pixels.products(ra,dec)
        current_listings[position] = rows
        if rows:
            store.write_cached_json(receipt,rows)
        return rows

    for e in measured:
        gap = _archive_gap(e)
        if gap:
            result.append(_unavailable(e,'unsupported_archive',gap))
            continue
        try:
            mjd = e['jd_utc'] - 2400000.5
            rows = lookup(e['ra_deg'],e['dec_deg'],mjd)
            midnight = math.floor(mjd)
            options = [r for r in rows if abs(mjd-r['mjd'])*86400 <= 120
                       and (e.get('band') not in list('grizy') or e['band']==r['band'])]
            # Filename times can be TAI or UTC exposure starts. Confirm using the header.
            for r in rows:
                if midnight-0.002 <= r['mjd'] < midnight+1.002:
                    nights.setdefault(e['night'],{})[r['warp']] = r
            if not options:
                result.append(_unavailable(e,'no_exposure','档案中未找到相符曝光'))
                continue
            problems = []
            for row in sorted(options,key=lambda r:abs(mjd-r['mjd'])):
                try:
                    receipt = _collect_one(folder,orbit,e,row)
                except store.StorageLimitError:
                    raise
                except (OSError,ValueError) as exc:
                    problems.append(str(exc))
                    continue
                result.append(receipt)
                matched.add(row['warp'])
                break
            else:
                result.append(_unavailable(e,'fetch_error',' / '.join(problems)))
        except store.StorageLimitError:
            raise
        except (OSError,ValueError) as exc:
            result.append(_unavailable(e,'fetch_error',str(exc)))

    for night, candidates in sorted(nights.items()):
        for row in sorted(candidates.values(), key=lambda r:r['mjd']):
            if row['warp'] in matched:
                continue
            jd = row['mjd']+2400000.5
            e = dict(det_id=None,source='prediction',obs_code='F51',is_missing_pred=True,
                     night=night,jd_utc=jd,band=row['band'],reference_mjd=row['mjd'])
            try:
                from ledger import _same_epoch
                ra,dec = _predict(orbit,jd)
                e.update(ra_deg=ra,dec_deg=dec)
                # The target may have crossed a skycell boundary since the measured exposure.
                options = [r for r in lookup(ra,dec,row['mjd']) if r['band']==row['band']
                           and _same_epoch(r['mjd'],row['mjd'])]
                if not options:
                    result.append(_unavailable(e,'no_coverage','回推位置无对应曝光覆盖'))
                    continue
                options.sort(key=lambda r:(r['warp']!=row['warp'],abs(r['mjd']-row['mjd'])))
                problems = []
                for option in options:
                    try:
                        receipt = _collect_one(folder,orbit,e,option)
                        break
                    except store.StorageLimitError:
                        raise
                    except (ValueError,OSError) as exc:
                        problems.append(str(exc))
                else:
                    result.append(_unavailable(e,'fetch_error',' / '.join(problems)))
                    continue
                if receipt['night']!=night:
                    continue
                if any(r.get('band') == receipt['band'] and r.get('exposure_jd_utc') and
                       abs(r['exposure_jd_utc']-receipt['exposure_jd_utc'])*86400<=2 for r in result):
                    continue
                result.append(receipt)
            except store.StorageLimitError:
                raise
            except (OSError,ValueError) as exc:
                result.append(_unavailable(e,'fetch_error',str(exc)))
    for e in result:
        if 'diagnostics' not in e:
            continue
        d = e['diagnostics']
        near = [r['diagnostics']['rotangle_deg'] for r in result if 'diagnostics' in r and
                r['night']==e['night'] and r['diagnostics']['rotangle_deg'] is not None]
        rot = d['rotangle_deg']
        d['rotation_span_deg'] = max((abs((v-rot+180)%360-180) for v in near),default=0) if rot is not None else None
        flagged = bool((d.get('mask_flags_int') or 0) & pixels.FLAGS['GHOST'])
        dark_companion = d.get('nearby_darkest_sigma',0) < -5
        d['ghost_warning'] = flagged or ((d['rotation_span_deg'] or 0) > 10 and dark_companion)
    return sorted(result,key=lambda r:(r['jd_utc'],str(r.get('det_id'))))


def render_triptych_sheet(folder, epochs, *, origins=None):
    """One native-scale triptych per cell, equally sized 4×4 pages without overlays."""
    files = {}
    metadata = []
    size = pixels.SIZE
    for start in range(0,len(epochs),16):
        page = Image.new('L',(12*size,4*size))
        for cell, e in enumerate(epochs[start:start+16]):
            source = folder if origins is None else origins[start+cell]
            for col, product in enumerate(COLUMNS):
                with Image.open(source/e['images'][product]) as frame:
                    if frame.size!=(size,size):
                        raise ValueError('Native-scale evidence image size changed')
                    page.paste(frame,((3*(cell%4)+col)*size,(cell//4)*size))
            metadata.append(dict(epoch=start+cell+1,page=start//16+1,cell=cell+1,
                **{k:e[k] for k in ('utc','night','band','obs_code','is_missing_pred','position_px',
                                     'predicted_position_px','diagnostics')}))
        fp = io.BytesIO()
        page.save(fp,format='PNG')
        files[f'sheet-{start//16+1}.png'] = fp.getvalue()
    _write(folder,files)
    return [folder/name for name in files],metadata


def _validate(v, epochs):
    votes=v.get('epoch_verdicts',[])
    by_epoch={r['epoch']:r for r in votes}
    if sorted(by_epoch)!=list(range(1,len(epochs)+1)) or len(votes)!=len(epochs):
        raise ValueError('Sol returned missing, duplicate or extra epoch votes')
    if any(r['verdict'] not in VOTES for r in votes):
        raise ValueError('Invalid epoch vote')
    nights={e['night'] for i,e in enumerate(epochs,1) if by_epoch[i]['verdict']=='real_point_source'
            and not e['is_missing_pred'] and e['diagnostics'].get('finite_center',True)
            and not e['diagnostics']['hard_mask']}
    verdict=v.get('linkage_verdict')
    if verdict not in ('confirmed_linkage','suspect_linkage','reject'):
        raise ValueError('Invalid linkage verdict')
    if verdict=='confirmed_linkage' and len(nights)<2:
        verdict='suspect_linkage'
    return dict(v,linkage_verdict=verdict,supported_nights=sorted(nights),
        epoch_verdicts=[dict(by_epoch[i],det_id=e['det_id'],utc=e['utc'],night=e['night'])
                        for i,e in enumerate(epochs,1)])


def visual_confirmed(result):
    sol = result.get('sol') or {}
    summary = result.get('image_summary')
    if summary is None:
        summary = image_summary(result.get('epochs',[]))
    ready = set(summary.get('ready_nights',[]))
    return (sol.get('linkage_verdict')=='confirmed_linkage'
            and len(ready.intersection(sol.get('supported_nights',[]))) >= 2)


def _apply_verification(result, check, measured=()):
    result['verification'] = check
    status = check['status']
    pending = {s for record in check.get('pending_sources',[]) for s in record['sources']}
    if status=='query_error' and pending=={'SB-Ident'} and all(
            verification._sb_timeout(r['evidence']['jpl_sb_ident']) for r in check.get('nights',[]) if r['status']=='query_error'):
        return 'verification_partial'
    if status == 'unmatched':
        sol = result.get('sol') or {}
        ready = set(result.get('image_summary',{}).get('ready_nights',[]))
        if sol.get('linkage_verdict')=='reject':
            return 'rejected'
        if visual_confirmed(result):
            return 'confirmed_unmatched'
        if verification.verified_unmatched(measured,check,itf_only=True):
            return 'confirmed_itf_unmatched'
        if len(ready)<2:
            return result.get('image_summary',{}).get('waiting_status','needs_images')
        return 'inconclusive'
    return status


def image_summary(epochs):
    measured = [e for e in epochs if not e.get('is_missing_pred') and e.get('det_id')]
    ready = {e['night'] for e in measured if e['status']=='ready'
             and e.get('diagnostics',{}).get('finite_center',True) and not e.get('diagnostics',{}).get('hard_mask')}
    missing = [{k:e.get(k) for k in ('night','jd_utc','obs_code','det_id','is_missing_pred','status','detail','product_errors')}
               for e in epochs if e['status']!='ready']
    transient = any(e['status'] in ('fetch_error','partial_products') for e in missing)
    charts = sum(e.get('reference_chart',{}).get('status')=='ready' for e in measured)
    return dict(measured_nights=sorted({e['night'] for e in measured}),ready_nights=sorted(ready),reference_charts=charts,
                unavailable=missing, epochs=len(epochs),waiting_status='evidence_incomplete' if transient else 'needs_images')


def process(linkage, *, deep=True, images_only=False, traffic=None, stage=None,
            precheck_known=False, verify_only=False, rerun=False, batcher=None, require_sb_ident=False,
            on_images=None):
    folder = store.DATA/'linkages'/store.identifier(linkage['linkage_id'])
    stage = stage or (lambda step: None)
    result = dict(linkage.get('evidence') or {})
    def finish(status):
        result.pop('error',None)
        result.pop('error_stage',None)
        result.pop('review_file_error',None)
        result.update(status=status)
        store.atomic_json(folder/'review.json',result)
        return result
    def verify(measurements, *, refresh=False, keep_rejection=False):
        stage('deep_verify')
        check = verification.deep_verify_linkage(measurements, cache_dir=folder/'verification',
            refresh=refresh, require_sb_ident=require_sb_ident)
        status = _apply_verification(result, check, measurements)
        if keep_rejection and linkage.get('status') in ('pixel_vetoed','rejected') and status!='known_match':
            status = linkage['status']
        return finish(status)
    if precheck_known and not images_only and not verify_only:
        stage('precheck_known')
        check = verification.positive_linkage(linkage['epochs'],folder/'verification',result.get('verification'))
        if check is not None:
            result.update(verification=check, precheck_known=True)
            return finish('known_match')
    originals = [e for e in linkage.get('epochs',[]) if not e.get('is_missing_pred')]
    catalog_arc = (len({e['night'] for e in originals})>=3
                   and all(e.get('det_id') and e.get('source')=='itf' for e in originals))
    # Public cutouts are optional for three-night ITF links. Honor an explicit visual
    # rerun or a completed images-only pass when two nights can actually be reviewed.
    catalog_first = (catalog_arc and deep and not images_only and not rerun and
                     len(result.get('image_summary',{}).get('ready_nights',[]))<2)
    if verify_only or catalog_first:
        if not result.get('epochs'):
            result['epochs'] = [_unavailable(e,'unsupported_archive',gap) if (gap:=_archive_gap(e)) else
                _unavailable(e,'not_queried','仅核查星历') for e in originals if e.get('det_id')]
        result['image_summary'] = image_summary(result['epochs'])
        return verify(linkage['epochs'], refresh=rerun and not require_sb_ident, keep_rejection=True)
    stage('fetching_cutouts')
    epochs = collect(linkage)
    if images_only or rerun:
        for e in epochs:
            if e.get('det_id') and not e.get('is_missing_pred') and e['status'] in ('unsupported_archive','no_exposure','no_coverage'):
                e['reference_chart'] = _reference_chart(folder,e)
    previous = result
    result = dict(epochs=epochs,sol=None,verification=previous.get('verification'),image_summary=image_summary(epochs))
    if on_images:
        on_images(result)
    stage('mask_check')
    usable = [e for e in epochs if e['status']=='ready']
    measured = [e for e in epochs if not e['is_missing_pred']]
    if sum(bool(e.get('diagnostics',{}).get('hard_mask')) for e in measured)>len(measured)/2:
        return finish('pixel_vetoed')
    enough_images = len(result['image_summary']['ready_nights'])>=2
    keep_rejection = catalog_arc and not enough_images and linkage.get('status') in ('pixel_vetoed','rejected')
    if keep_rejection:
        result['sol'] = previous.get('sol')
    if images_only:
        if keep_rejection:
            return finish(linkage['status'])
        if (catalog_arc and not enough_images and
                verification.verified_unmatched(originals,result['verification'],itf_only=True)):
            return finish('confirmed_itf_unmatched')
        return finish('awaiting_sol' if enough_images else result['image_summary']['waiting_status'])
    if usable and (enough_images or rerun and not catalog_arc):
        stage('sol_review')
        key = [VERSION,review.MODEL,review.REASONING_EFFORT,
               [(e['images'],e['diagnostics'],e['det_id']) for e in usable]]
        if result['image_summary']['unavailable']:
            key.append(result['image_summary']['unavailable'])
        signature=_hash(key)
        path=folder/('sol-'+signature+'.json')
        decision = None if rerun or not path.is_file() else store.read_json(path)
        if decision is None and not rerun:
            from linkage_batches import VisualBatcher
            decision = VisualBatcher.cached(folder.name,signature)
            if decision is not None:
                store.atomic_json(path,decision)
        def single():
            paths,meta=render_triptych_sheet(folder,usable)
            prompt=('Review this possible moving object independently. Each numbered page is a 4x4 '
                'grid, row major; each cell contains Warp, static Stack, and approximate Warp-Stack '
                'at native scale. Centers are recentered across nights. Assess morphology at the '
                'given zero-based top-left pixel coordinates, missing frames, mask and residuals. '
                'A predicted position is not a measurement. Rotation angle alone is not a ghost. '
                'Vote only on the cells with images. Missing archive data gives no vote. '
                'Return one vote per displayed epoch and a Chinese explanation. '+
                json.dumps(dict(cells=meta,unavailable=result['image_summary']['unavailable'])))
            def request(telemetry):
                raw=review.invoke_images(paths,prompt,store.ROOT/'linkage-review-schema.json',
                    review.MODEL,telemetry=telemetry)
                return _validate(raw,usable)
            decision=(traffic or sol_traffic.Traffic(1)).run(request)
            decision.update(model=review.MODEL,reasoning_effort=review.REASONING_EFFORT,
                            call_id=uuid.uuid4().hex,at=store.now())
            return decision
        if decision is None:
            decision = (batcher.submit(folder,usable,result['image_summary']['unavailable'],signature,single)
                        if batcher is not None else single())
            store.atomic_json(path,decision)
        result['sol']=decision
        if decision['linkage_verdict']=='reject':
            return finish('rejected')
    if not deep:
        return finish('sol_reviewed' if result.get('sol') else result['image_summary']['waiting_status'])
    return verify(linkage.get('epochs',measured), keep_rejection=keep_rejection)


def restore_legacy_evidence(gid, cid='C01', *, deep=False):
    """Restore the archival group footprint, including non-detections and same-exposure masks."""
    with store.hold_images(gid):
        group = store.group(gid)
        cand = review._find_candidate(group,cid)
        if (cand.get('status') not in {'unmatched','inconclusive','query_error','ambiguous','pending'}
                or cand.get('collection') == 'none'
                or (cand.get('follow_up') or {}).get('status') == 'rejected_artifact'):
            raise ValueError('Select an unresolved candidate for evidence restoration')
        folder = store.directory(gid)
        ra, dec, size = group['ra'], group['dec'], group['size']
        rows = {r['warp']:r for r in pixels.products(ra,dec)}
        files, masks, diagnostics = {}, {}, {}
        obs = sorted(cand['observations'],key=lambda o:o['jd_utc'])
        times = np.array([o['jd_utc']-obs[0]['jd_utc'] for o in obs])
        ra_offsets = np.unwrap(np.radians([o['ra'] for o in obs]))
        fit_ra = np.polyfit(times,ra_offsets,1)
        fit_dec = np.polyfit(times,[o['dec'] for o in obs],1)
        for frame in group['frames']:
            fid = store.identifier(frame['id'])
            warp = folder/(fid+'.fits')
            if warp.is_file():
                raw = warp.read_bytes()
            else:
                raw,meta = archive.fetch_frame(group,frame,size)
                if abs(meta['jd_utc']-frame['jd_utc'])*86400>0.1:
                    raise ValueError('Restored FITS UTC differs from saved exposure')
                files[warp.name] = raw
            if not (folder/(fid+'.png')).is_file():
                files[fid+'.png'] = archive.preview_png(raw)
            row = rows.get(frame['filename'])
            if not row or not row['mask']:
                raise ValueError('Missing archival warp.mask for '+fid)
            path = folder/(fid+'.mask.fits')
            if path.is_file():
                maskraw = path.read_bytes()
            else:
                maskraw,_ = archive._request('fitscut.cgi',dict(ra=ra,dec=dec,size=size,
                    format='fits',red=row['mask']),size**2*8+(1<<20))
                files[path.name] = maskraw
            mh,mask = archive._image_hdu(maskraw)
            if mh.get('MASKSRC')!='NATIVE' and not np.isfinite(mask).all():
                maskraw,mh,mask=pixels.recover_mask(row['mask'],maskraw,ra,dec)
                files[path.name]=maskraw
            wh,science = archive._image_hdu(raw)
            if mask.shape!=(size,size) or science.shape!=mask.shape:
                raise ValueError('Restored evidence dimensions disagree')
            point = next((o for o in obs if o['frame_id']==fid),None)
            dt = frame['jd_utc']-obs[0]['jd_utc']
            tra = point['ra'] if point else math.degrees(np.polyval(fit_ra,dt))%360
            tdec = point['dec'] if point else np.polyval(fit_dec,dt)
            from astropy.coordinates import SkyCoord
            coord = SkyCoord(tra,tdec,unit='deg')
            x,y = (float(v) for v in coord.to_pixel(archive._wcs(wh)))
            mx,my = (int(round(float(v))) for v in coord.to_pixel(archive._wcs(mh)))
            flag = mask[my,mx] if 0<=mx<size and 0<=my<size else np.nan
            diagnostics[fid]=dict(is_missing_pred=point is None,position_px=[x,size-1-y],
                mask_flags_int=int(flag)&65535 if np.isfinite(flag) else None,
                warp_contrast=pixels._contrast(science,x,y),rotangle_deg=pixels._finite(wh.get('FPA.ROTANGLE')))
            masks[fid]=row['mask']
        if files:
            _write(folder,files)
        with store.lock():
            current=store.group(gid)
            if current.get('review') != group.get('review'):
                raise ValueError('Legacy candidate changed while downloading evidence')
            target=review._find_candidate(current,cid)
            target['archive_audit']=dict(at=store.now(),epochs=diagnostics,mask_paths=masks)
            for frame in current['frames']:
                frame['image_retained']=True
            current['released']=False
            if 'retention' in current:
                current['retention'].update(kept_frames=list(masks),at=store.now())
            store.save_group(current)
    result=dict(gid=gid,candidate=cid,restored_files=sorted(files),epochs=diagnostics)
    if deep:
        result['verification']=review.deep_verify(gid,cid)
    return result
