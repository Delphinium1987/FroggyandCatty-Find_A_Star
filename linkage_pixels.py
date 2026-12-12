"""PS1 native-pixel cross-night evidence: exact exposure products, WCS and mask diagnostics."""
import io
import math

import archive
import native_mask
import numpy as np
from astropy.coordinates import SkyCoord
from astropy.io import fits
from astropy.time import Time, TimeDelta
from PIL import Image
from scipy.ndimage import label, map_coordinates


SIZE = 96
# STScI PS1 Pixel flags in Image Table Data. SUSPECT alone is not a hard defect.
FLAGS = {'DETECTOR': 1, 'FLAT': 2, 'DARK': 4, 'BLANK': 8, 'CTE': 16, 'SAT': 32,
         'LOW': 64, 'SUSPECT': 128, 'CR': 256, 'SPIKE': 512, 'GHOST': 1024,
         'STREAK': 2048, 'STARCORE': 4096, 'CONV.BAD': 8192, 'CONV.POOR': 16384}
HARD = 0x003f | FLAGS['CR'] | FLAGS['GHOST'] | FLAGS['CONV.BAD']


def _listing(ra, dec, types):
    raw, _ = archive._request('ps1filenames.py', dict(ra=ra, dec=dec, filters='grizy',
        type=types), 16 << 20)
    lines = raw.decode('utf-8').strip().splitlines()
    required = {'projcell', 'subcell', 'mjd', 'filename', 'filter', 'type'}
    if not lines or not required.issubset(lines[0].split()):
        raise ValueError('STScI exposure listing has no product columns')
    columns = lines[0].split()
    rows = (dict(zip(columns, row.split(), strict=True)) for row in lines[1:] if row.strip())
    return [row for row in rows if row.get('badflag', '0') == '0']


def products(ra, dec):
    rows = _listing(ra, dec, 'warp,warp.mask,stack')
    refs = {}
    masks = set()
    for row in rows:
        if row['type'] == 'warp.mask':
            masks.add(row['filename'])
        if row['type'] == 'stack':
            refs[row['projcell'], row['subcell'], row['filter']] = row['filename']
    results = []
    for row in rows:
        if row['type'] != 'warp' or not archive.SOURCE_PATH.fullmatch(row['filename']):
            continue
        name = row['filename']
        mask = name[:-5] + '.mask.fits'
        results.append(dict(warp=name, mask=mask if mask in masks else None,
            stack=refs.get((row['projcell'],row['subcell'],row['filter'])),
            mjd=float(row['mjd']), band=row['filter']))
    return results


def fetch(name, ra, dec, *, size=SIZE):
    raw, url = archive._request('fitscut.cgi', dict(red=name, ra=ra, dec=dec, size=size, format='fits'), 1<<20)
    header, pixels = archive._image_hdu(raw)
    if pixels.shape != (size, size):
        raise ValueError('STScI returned a cutout of unexpected dimensions')
    if name.endswith('.mask.fits'):
        raw, header, pixels = recover_mask(name, raw, ra, dec)
    return raw, header, pixels, url


def reference_stack(ra, dec, preferred_band):
    """Choose a static DR2 sky chart at this position, independently of the observing date."""
    bands = list(dict.fromkeys([preferred_band, *'rigzy']))
    rows = [r for r in _listing(ra, dec, 'stack') if r['type']=='stack' and r['filter'] in ('g','r','i','z','y')]
    target = SkyCoord(ra, dec, unit='deg')
    invalid = None
    for row in sorted(rows, key=lambda r: bands.index(r['filter'])):
        try:
            raw, header, plane, url = fetch(row['filename'], ra, dec, size=256)
            x, y = map(float, target.to_pixel(archive._wcs(header)))
            h, w = plane.shape
            if not (0 <= x < w and 0 <= y < h):
                continue
            if not np.isfinite(plane[min(round(y),h-1),min(round(x),w-1)]):
                continue
            meta = dict(band=row['filter'], source_url=url, position_px=[round(x,3),round(h-1-y,3)])
            return meta, {'stack.fits':raw, 'stack.png':_png(_stretch(plane))}
        except ValueError as exc:
            invalid = exc
    if invalid is not None:
        raise invalid
    return None


def _native_mask_crop(compressed, target_header, shape):
    """Read only the required tiles of the original integer mask, preserving bit flags."""
    source_file = io.BytesIO(compressed) if isinstance(compressed, bytes) else compressed
    with fits.open(source_file, memmap=False) as hdus:
        hdu = next((h for h in hdus if h.header.get('NAXIS')==2),None)
        if hdu is None or hdu.header['BITPIX'] not in (8,16,32):
            raise ValueError('Invalid native PS1 mask')
        header = hdu.header.copy()
        if 'RADESYS' not in header:
            header['RADESYS'],header['EQUINOX']='FK5',2000.
        source, target = archive._wcs(header),archive._wcs(target_header)
        yy,xx=np.indices(shape)
        x,y=source.world_to_pixel(target.pixel_to_world(xx,yy))
        x,y=np.rint(x).astype(int),np.rint(y).astype(int)
        inside=(x>=0)&(y>=0)&(x<header['NAXIS1'])&(y<header['NAXIS2'])
        out=np.full(shape,np.nan,dtype=np.float32)
        if inside.any():
            xmin,xmax=x[inside].min(),x[inside].max()
            ymin,ymax=y[inside].min(),y[inside].max()
            if xmax-xmin>shape[1]+8 or ymax-ymin>shape[0]+8:
                raise ValueError('Inconsistent native mask grid')
            tile=hdu.section[ymin:ymax+1,xmin:xmax+1]
            out[inside]=tile[y[inside]-ymin,x[inside]-xmin]
        return out


def recover_mask(name, raw, ra, dec):
    """fitscut can replace valid integer zero flags with NaN. Consult the unaltered mask."""
    header, data = archive._image_hdu(raw)
    x,y = SkyCoord(ra,dec,unit='deg').to_pixel(archive._wcs(header))
    ix,iy=round(float(x)),round(float(y))
    if (0<=ix<data.shape[1] and 0<=iy<data.shape[0] and np.isfinite(data[iy,ix])
            and np.isfinite(data).all()):
        return raw,header,data
    if not name.endswith('.mask.fits') or not archive.SOURCE_PATH.fullmatch(name[:-10]+'.fits'):
        raise ValueError('Invalid native warp mask archive name')
    url='https://ps1images.stsci.edu'+name
    for attempt in range(2):
        try:
            with native_mask.MaskReader(url) as reader:
                data=_native_mask_crop(reader,header,data.shape)
            break
        except native_mask.ChangedMask:
            native_mask.invalidate(url)
            if attempt:
                raise
    header['MASKSRC']=('NATIVE','Sampled from original integer mask')
    stream=io.BytesIO()
    fits.PrimaryHDU(data,header=header).writeto(stream)
    return stream.getvalue(),header,data


def midpoint(header):
    duration = float(header['EXPTIME'])
    scale = header.get('TIMESYS', 'TAI').strip().lower()
    if scale not in ('tai','utc') or not 0 < duration < 3600:
        raise ValueError('Invalid warp exposure time system or duration')
    return float((Time(float(header['MJD-OBS']), format='mjd', scale=scale)
        + TimeDelta(duration / 2, format='sec')).utc.jd)


def align(data, source_wcs, target_wcs, order):
    yy, xx = np.indices((SIZE, SIZE))
    x, y = source_wcs.world_to_pixel(target_wcs.pixel_to_world(xx, yy))
    return map_coordinates(data, [y,x], order=order, mode='constant', cval=np.nan)


def _png(array):
    stream = io.BytesIO()
    Image.fromarray(np.flipud(array)).save(stream, format='PNG')
    return stream.getvalue()


def _stretch(data):
    good = np.isfinite(data)
    result = np.zeros(data.shape, dtype=np.uint8)
    if good.any():
        values = data[good]
        mid = np.median(values)
        sigma = max(1.4826 * np.median(np.abs(values - mid)), 1e-6)
        signal = np.maximum((values-mid)/sigma + 1.3, 0) / 2.5
        hi = max(np.percentile(signal, 99.8), 3.7)
        result[good] = np.uint8(255 * np.clip(np.arcsinh(signal)/np.arcsinh(hi), 0, 1))
    return result


def _contrast(data, x, y):
    yy, xx = np.indices(data.shape)
    r2 = (xx-x)**2 + (yy-y)**2
    ring = data[(r2 >= 36) & (r2 <= 100) & np.isfinite(data)]
    samples = data[(r2 < 3) & np.isfinite(data)]
    if ring.size < 30 or not samples.size:
        return None
    med = np.median(ring)
    noise = np.median(np.abs(ring-med))*1.4826
    return float((samples.mean()-med)/noise) if noise > 0 else None


def _header_scale(warp, stack):
    we, se = _finite(warp.get('EXPTIME')), _finite(stack.get('EXPTIME'))
    # The warp is one exposure. Even a stack cannot exceed the full DR2 survey duration.
    if we is None or not 0 < we < 3600 or se is None or not 0 < se <= 6*365.25*86400:
        return None, {}
    def zero_point(header):
        for key in ('FPA.ZP','ZPT'):
            zp = _finite(header.get(key))
            if zp is not None and 0 < zp < 50:
                return zp, key
        return None, None
    wz, wk = zero_point(warp)
    if wz is None:
        return None, {}
    sz, sk = zero_point(stack)
    if sz is None:
        sz, sk = 25., 'PS1_stack_default'
    return (we/se)*10**(.4*(wz-sz)), dict(warp_keyword=wk,warp_zp=wz,warp_exptime=we,
                                           stack_keyword=sk,stack_zp=sz,stack_exptime=se)


def _source_ratios(warp, reference, valid):
    ref_noise = max(1.4826*np.median(np.abs(reference[valid])),1e-6)
    footprint = valid & (reference > 5*ref_noise)
    regions, count = label(footprint, structure=np.ones((3,3),dtype=bool))
    if not count:
        return np.empty(0)
    ids = regions[footprint]
    area = np.bincount(ids)[1:]
    ref_flux = np.bincount(ids,weights=reference[footprint])[1:]
    warp_flux = np.bincount(ids,weights=warp[footprint])[1:]
    warp_noise = max(1.4826*np.median(np.abs(warp[valid])),1e-6)
    matched = warp_flux > 5*warp_noise*np.sqrt(area)
    return warp_flux[matched]/ref_flux[matched]


def derive(cuts, ra, dec):
    _, wh, science, _ = cuts['warp']
    transform = archive._wcs(wh)
    x, y = (float(v) for v in SkyCoord(ra, dec, unit='deg').to_pixel(transform))
    if not (2 <= x < SIZE-2 and 2 <= y < SIZE-2):
        raise ValueError('Measured or predicted position falls outside the cutout')
    ix, iy = round(x), round(y)
    display = {'warp': _png(_stretch(science))}
    diag = dict(rotangle_deg=_finite(wh.get('FPA.ROTANGLE')), seeing_px=_finite(wh.get('CHIP.SEEING')),
                exptime=_finite(wh.get('EXPTIME')), warp_contrast=_contrast(science,x,y), hard_mask=False,
                finite_center=bool(np.isfinite(science[iy,ix])))
    yy, xx = np.indices(science.shape)
    radius2 = (xx - x)**2 + (yy - y)**2
    background = science[(radius2 >= 100) & (radius2 <= 400) & np.isfinite(science)]
    nearby = science[(radius2 >= 4) & (radius2 < 81) & np.isfinite(science)]
    if len(background) >= 50 and nearby.size:
        median = np.median(background)
        scatter = 1.4826*np.median(np.abs(background-median))
        if scatter > 0:
            diag['nearby_darkest_sigma'] = float((nearby.min()-median)/scatter)
    if 'mask' in cuts:
        _, mh, values, _ = cuts['mask']
        values = align(values, archive._wcs(mh), transform, order=0)
        good = np.isfinite(values)
        if np.any(values[good] != np.rint(values[good])):
            raise ValueError('Mask contains fractional bit values')
        mask = np.where(good,values,0).astype(np.int32) & 65535
        center = int(mask[iy,ix])
        diag['mask_flags_int'] = center if good[iy,ix] else None
        diag['mask_source'] = mh.get('MASKSRC','FITSCUT')
        for radius in (1,2):
            region = mask[iy-radius:iy+radius+1, ix-radius:ix+radius+1]
            diag[f'mask_counts_{radius*2+1}'] = {k:int(np.count_nonzero(region & bit))
                                                for k,bit in FLAGS.items() if (region & bit).any()}
        diag['hard_mask'] = bool(good[iy,ix] and center & HARD)
        display['mask'] = _png(np.uint8(np.where((mask & HARD)!=0,255,np.where(mask!=0,128,0))))
    if 'stack' in cuts:
        _, sh, values, _ = cuts['stack']
        if 'BSOFTEN' in sh and 'BOFFSET' in sh:
            values = float(sh['BOFFSET']) + 2*float(sh['BSOFTEN'])*np.sinh(values*.4*math.log(10))
        ref = align(values, archive._wcs(sh), transform, order=1)
        display['stack'] = _png(_stretch(ref))
        diag['stack_contrast'] = _contrast(ref, x, y)
        valid = np.isfinite(science) & np.isfinite(ref)
        if not np.isfinite(science).any():
            display['diff'] = _png(np.zeros(science.shape, dtype=np.uint8))
            diag['diff_scale_method'] = 'no_science_coverage'
        if valid.sum() >= 100:
            warp = science - np.median(science[valid])
            background = ref - np.median(ref[valid])
            ratios = _source_ratios(warp,background,valid)
            diag['diff_matched_sources'] = len(ratios)
            if len(ratios) >= 20:
                factor = float(np.median(ratios))
                method = 'local_sources'
            else:
                factor, cal = _header_scale(wh,sh)
                method = 'header_zero_points' if cal else 'insufficient_calibration'
                if cal:
                    diag['diff_calibration'] = cal
            diag['diff_scale_method'] = method
            if factor is not None and math.isfinite(factor) and factor > 0:
                diff = warp - factor*background
                diag['diff_scale'] = factor
                diag['diff_contrast'] = _contrast(diff,x,y)
                display['diff'] = _png(_stretch(diff))
    return display, diag, [round(x,3), round(SIZE-1-y,3)]


def _finite(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None
