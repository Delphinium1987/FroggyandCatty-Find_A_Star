"""Pan-STARRS DR2 single-epoch cutouts and top-left-origin preview astrometry."""

from __future__ import annotations

import hashlib
import io
import math
import re
import sys
import time
import warnings
import transfers
from collections import defaultdict
from datetime import date, timedelta
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

# The desktop launcher can use the bundled Python with project-local astronomy wheels.
local_deps = Path(__file__).resolve().parent / ".deps"
if local_deps.is_dir():
    sys.path.append(str(local_deps))

import numpy as np
from PIL import Image
from astropy.io import fits
from astropy.time import Time, TimeDelta
from astropy.utils import iers
from astropy.wcs import FITSFixedWarning, WCS

iers.conf.auto_download = False  # Packaged leap seconds cover the entire PS1 DR2 release.
SERVICE = "https://ps1images.stsci.edu/cgi-bin/"
SOURCE_PATH = re.compile(r"/rings\.v3\.skycell/\d{4}/\d{3}/rings\.v3\.skycell\.\d{4}\.\d{3}\.wrp\.[grizy]\.\d{5}_\d+\.fits")


class EmptyFrameError(ValueError):
    """Archive footprint includes the tile, but almost none of it has usable pixels."""


def _request(endpoint, params, limit):
    url = SERVICE + endpoint + "?" + urlencode(params)
    req = Request(url, headers={"User-Agent": "PS1-Asteroid-Workbench/1.0"})
    for attempt in range(3):
        delay = 1.0 + 2.0 * attempt
        try:
            with transfers.http_slot(endpoint) as receipt, urlopen(req, timeout=40) as response:
                data = response.read(limit + 1)
                if receipt is not None:
                    receipt["bytes"] = len(data)
            if len(data) > limit:
                raise ValueError("STScI 响应超过本次裁图或曝光清单的大小上限")
            return data, url
        except HTTPError as exc:
            if exc.code not in (408, 429, 500, 502, 503, 504) or attempt == 2:
                raise
            retry_after = exc.headers.get("Retry-After","")
            if retry_after.isdecimal():
                delay = max(delay,int(retry_after))
        except (URLError, TimeoutError, ConnectionError):
            if attempt == 2:
                raise
        time.sleep(delay)


def _position(ra, dec):
    ra, dec = float(ra), float(dec)
    if not (0 <= ra < 360 and -90 <= dec <= 90):
        raise ValueError("赤经须为 [0, 360) 度，赤纬须为 [-90, 90] 度")
    return ra, dec


def discover(ra, dec, *, filters="grizy", min_frames=3, max_frames=5, max_hours=3.0):
    """List disjoint sets of time-ordered, independent, same-skycell exposures.

    The filename service gives approximate dates. Precise times for astrometry
    are calculated separately from the actual downloaded headers.
    """
    ra, dec = _position(ra, dec)
    if not re.fullmatch(r"[grizy]{1,5}", filters) or len(set(filters)) != len(filters):
        raise ValueError("滤镜须从 grizy 中选择，每种至多一次")
    if not (2 <= min_frames <= max_frames <= 24 and 0 < max_hours <= 12):
        raise ValueError("组内张数须为 2–24，跨度须大于 0 且不超过 12 小时")
    raw, _ = _request("ps1filenames.py", dict(ra=ra, dec=dec, filters=filters, type="warp"), 16 << 20)
    lines = raw.decode("utf-8").strip().splitlines()
    if not lines or not {"mjd", "projcell", "subcell", "type", "filename", "shortname", "filter"}.issubset(lines[0].split()):
        raise ValueError("STScI 返回的曝光清单缺少必要列")
    columns = lines[0].split()
    nights = defaultdict(dict)
    for line in lines[1:]:
        if not line.strip():
            continue
        row = dict(zip(columns, line.split(), strict=True))
        if row["type"] != "warp" or row.get("badflag", "0") != "0" or not SOURCE_PATH.fullmatch(row["filename"]):
            continue
        mjd = float(row["mjd"])
        if not math.isfinite(mjd) or row["filter"] not in filters:
            continue
        night = (date(1858, 11, 17) + timedelta(days=math.floor(mjd))).isoformat()
        cell = f"{int(row['projcell']):04}.{int(row['subcell']):03}"
        nights[night, cell][mjd] = {k: row[k] for k in ("filename", "shortname", "filter")} | {"mjd": mjd}

    results = []
    for (night, cell), epochs in nights.items():
        frames = [epochs[mjd] for mjd in sorted(epochs)]
        start = 0
        while start + min_frames <= len(frames):
            end = start + 1
            while end < len(frames) and (frames[end]["mjd"] - frames[start]["mjd"]) * 24 <= max_hours:
                end += 1
            available = end - start
            if available < min_frames:
                start += 1
                continue
            count = min(available, max_frames)
            # Avoid stranding a usable second group when splitting a dense window.
            if 0 < available - count < min_frames and available >= 2 * min_frames:
                count = available - min_frames
            group = frames[start:start + count]
            tag = f"{ra:.9f},{dec:.9f} " + " ".join(frame["filename"] for frame in group)
            key = hashlib.sha256(tag.encode()).hexdigest()[:16]
            results.append(dict(id=f"ps1-{night}-{key}", ra=ra, dec=dec, night=night, skycell=cell,
                                span_minutes=round((group[-1]["mjd"] - group[0]["mjd"]) * 1440, 3),
                                frames=group))
            start += count
    return sorted(results, key=lambda group: (group["night"], group["frames"][0]["mjd"], group["skycell"]))


def _image_hdu(data):
    if not data.startswith(b"SIMPLE  ="):
        raise ValueError("STScI 未返回 FITS 图像")
    with fits.open(io.BytesIO(data), memmap=False, lazy_load_hdus=False) as hdus:
        hdu = hdus[0]
        if hdu.header.get("NAXIS") != 2 or hdu.header["NAXIS1"] > 2048 or hdu.header["NAXIS2"] > 2048:
            raise ValueError("FITS 尺寸超出支持的二维裁图范围")
        return hdu.header.copy(), np.asarray(hdu.data, dtype=np.float32)


def _wcs(header):
    # The archive uses legacy PC001001 etc. The WCS library normalizes them.
    with warnings.catch_warnings():
        warnings.simplefilter("ignore", FITSFixedWarning)
        transform = WCS(header, naxis=2)
    if not transform.has_celestial:
        raise ValueError("FITS 文件缺少天球坐标变换")
    return transform.celestial


def fetch_frame(group, exposure, size):
    """Fetch and validate one archive FITS image, without writing a file."""
    ra, dec = _position(group["ra"], group["dec"])
    if isinstance(size, bool) or not isinstance(size, int) or not 32 <= size <= 2048:
        raise ValueError("裁图边长须为 32–2048 像素之间的整数")
    name = exposure["filename"]
    if not SOURCE_PATH.fullmatch(name):
        raise ValueError("无效的 PS1 warp 档案路径")
    data, url = _request("fitscut.cgi", dict(ra=ra, dec=dec, size=size, format="fits", red=name), size * size * 8 + (1 << 20))
    header, pixels = _image_hdu(data)
    if pixels.shape != (size, size):
        raise ValueError(f"FITS 裁图尺寸 {pixels.shape} 与请求不一致")
    valid = np.isfinite(pixels)
    coverage = float(valid.mean())
    if coverage < 0.05:
        raise EmptyFrameError(f"曝光 {exposure['shortname']} 有效像素仅为 {coverage:.1%}（最低 5%）")
    start_mjd = float(header["MJD-OBS"])
    duration = float(header["EXPTIME"])
    scale = str(header.get("TIMESYS", "TAI")).strip().lower()
    if scale not in ("utc", "tai") or not (math.isfinite(start_mjd) and 0 < duration < 3600):
        raise ValueError("FITS 曝光时间或时间标度无效")
    start = Time(start_mjd, format="mjd", scale=scale)
    mid = (start + TimeDelta(duration / 2, format="sec")).utc
    band = str(header.get("FPA.FILTERID", exposure["filter"])).strip().split(".")[0]
    # DR2 filenames mix rounded UTC with native header MJD (e.g. 56814_34676).
    # Use either only for this identity check. The exported midpoint always
    # comes from the actual header and TIMESYS.
    catalog_mjd = exposure["mjd"]
    seconds_off = min(abs(start.utc.mjd - catalog_mjd), abs(start_mjd - catalog_mjd)) * 86400
    if band != exposure["filter"] or seconds_off > 3:
        raise ValueError("FITS 曝光时刻或滤镜与档案清单不一致")
    transform = _wcs(header)
    meta = dict(exposure, width=size, height=size, utc=mid.isot + "Z", jd_utc=float(mid.jd),
                exptime=duration, mjd_obs=start_mjd, timesys=scale.upper(), source_url=url,
                valid_fraction=round(coverage, 5), wcs=dict(transform.to_header(relax=True)))
    return data, meta


def preview_png(fits_bytes):
    """Produce a noise-relative asinh display stretch; top left is display (0,0)."""
    _, pixels = _image_hdu(fits_bytes)
    valid = np.isfinite(pixels)
    sample = pixels[valid]
    if sample.size == 0:
        raise ValueError("裁图中没有可用像素")
    background = np.median(sample)
    sigma = max(float(np.median(np.abs(sample - background))) * 1.4826, 1e-6)
    lo = background - 1.3 * sigma
    hi = max(float(np.percentile(sample, 99.8)), background + 8 * sigma)
    soft = 2.5 * sigma
    result = np.zeros(pixels.shape, dtype=np.uint8)
    intensity = np.arcsinh(np.maximum((sample - lo) / soft, 0)) / np.arcsinh((hi - lo) / soft)
    result[valid] = np.rint(255 * np.clip(intensity, 0, 1)).astype(np.uint8)
    stream = io.BytesIO()
    Image.fromarray(np.flipud(result)).save(stream, format="PNG")
    return stream.getvalue()


def pixel_to_sky(metadata, x, y):
    """Return ICRS degrees for zero-based pixel centres in the native preview."""
    if not (0 <= x < metadata["width"] and 0 <= y < metadata["height"]):
        raise ValueError("标记超出原始像素边界")
    world = _wcs(fits.Header(metadata["wcs"])).pixel_to_world(float(x), metadata["height"] - 1 - float(y)).icrs
    return float(world.ra.deg), float(world.dec.deg)
