"""Identify a measured track against SkyBoT, MPC MPChecker, and JPL Horizons/SB-Ident."""

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
import hashlib
import html as html_lib
import json
import math
import re
from urllib.error import HTTPError, URLError
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen


ENDPOINT = 'https://ssp.imcce.fr/webservices/skybot/api/conesearch.php'
DOCUMENTATION = 'https://ssp.imcce.fr/webservices/skybot/api/conesearch/'
MPCHECKER_ENDPOINT = 'https://cgi.minorplanetcenter.net/cgi-bin/mpcheck.cgi'
MPCHECKER_WEB = 'https://minorplanetcenter.net/cgi-bin/checkmp.cgi'
MPC_OBJECT_WEB = 'https://minorplanetcenter.net/db_search/show_object'
HORIZONS_ENDPOINT = 'https://ssd.jpl.nasa.gov/api/horizons.api'
SB_IDENT_ENDPOINT = 'https://ssd-api.jpl.nasa.gov/sb_ident.api'
SBDB_ENDPOINT = 'https://ssd-api.jpl.nasa.gov/sbdb.api'
SBDB_WEB = 'https://ssd.jpl.nasa.gov/tools/sbdb_lookup.html#/?sstr='
OBSERVER = 'F51'
USER_AGENT = 'Pan-STARRS-track-review/1.1'

# IMCCE SkyBoT conesearch spatial index silently returns HTTP 204 for small radii (< ~185")
# even when a known asteroid sits < 1" from the query center. Query a 10' (600") cone and
# filter locally by tolerance_arcsec and motion consistency.
DEFAULT_RADIUS_ARCSEC = 600.0
DEFAULT_TOLERANCE_ARCSEC = 3.0
LOCAL_CONFLICT_CAP_ARCSEC = 60.0
DEFAULT_MPCHECKER_RADIUS_ARCMIN = 15.0
DEFAULT_LIMIT_MAG = 24.0
DEFAULT_SB_IDENT_HWIDTH_DEG = 0.05
DEFAULT_SB_IDENT_TIMEOUT = 18.0


def _number(value, minimum, maximum, field):
    value = float(value)
    if not minimum <= value <= maximum or not math.isfinite(value):
        raise ValueError(f'{field} 超出范围')
    return value


def _sexagesimal(text):
    major, minutes, seconds = text.split()
    sign = -1 if major.startswith('-') else 1
    return sign * (abs(int(major)) + float(minutes) / 60 + float(seconds) / 3600)


def _separation(ra1, dec1, ra2, dec2):
    dlat = math.radians(dec2 - dec1)
    dlon = math.radians(ra2 - ra1)
    a = math.sin(dlat / 2) ** 2 + (math.cos(math.radians(dec1)) *
        math.cos(math.radians(dec2)) * math.sin(dlon / 2) ** 2)
    return math.degrees(2 * math.asin(math.sqrt(max(0, min(a, 1))))) * 3600


def _optional_float(text):
    if text is None:
        return None
    try:
        value = float(str(text).strip())
    except ValueError:
        return None
    return value if math.isfinite(value) else None


def _round_opt(value, digits=4):
    if value is None or not math.isfinite(value):
        return None
    return round(float(value), digits)


def _jd_to_datetime(jd_utc):
    return datetime(1858, 11, 17, tzinfo=timezone.utc) + timedelta(days=float(jd_utc) - 2400000.5)


def _format_ra_hms(ra_deg, sep=' ', sec_digits=2):
    total_sec = (float(ra_deg) % 360.0) / 15.0 * 3600.0
    hours = int(total_sec // 3600)
    rem = total_sec - hours * 3600
    minutes = int(rem // 60)
    seconds = rem - minutes * 60
    width = 3 + sec_digits if sec_digits > 0 else 2
    if round(seconds, sec_digits) >= 60.0:
        seconds = 0.0
        minutes += 1
        if minutes >= 60:
            minutes = 0
            hours = (hours + 1) % 24
    return f'{hours:02d}{sep}{minutes:02d}{sep}{seconds:0{width}.{sec_digits}f}'


def _format_dec_dms(dec_deg, sep=' ', sec_digits=1):
    sign = '-' if float(dec_deg) < 0 else '+'
    total_sec = abs(float(dec_deg)) * 3600.0
    degrees = int(total_sec // 3600)
    rem = total_sec - degrees * 3600
    minutes = int(rem // 60)
    seconds = rem - minutes * 60
    width = 3 + sec_digits if sec_digits > 0 else 2
    if round(seconds, sec_digits) >= 60.0:
        seconds = 0.0
        minutes += 1
        if minutes >= 60:
            minutes = 0
            degrees = min(90, degrees + 1)
    return f'{sign}{degrees:02d}{sep}{minutes:02d}{sep}{seconds:0{width}.{sec_digits}f}'


def _designation(obj):
    return f"({obj['number']}) {obj['name']}" if obj.get('number') else obj['name']


def _parse_designation(text, number=None):
    raw = re.sub(r'\s+', ' ', str(text or '')).strip()
    num = str(number).strip() if number is not None and re.fullmatch(r'[0-9]+', str(number).strip()) else None
    name = raw
    if not num:
        # Formats: "(104984) 2000 JL77", "104984 (2000 JL77)", "28 Bellona (A854 EA)", "104984 2000 JL77"
        m = re.match(r'^\(([0-9]+)\)\s*(.+)$', raw)
        if m:
            num, name = m.group(1), m.group(2).strip()
        else:
            m = re.match(r'^([0-9]+)\s+\(([^)]+)\)$', raw)
            if m:
                num, name = m.group(1), m.group(2).strip()
            else:
                m = re.match(r'^([0-9]+)\s+(.+?)(?:\s+\([^)]+\))?$', raw)
                if m and not re.match(r'^(18|19|20)[0-9]{2}\s+[A-Z]', raw):
                    num, name = m.group(1), m.group(2).strip()
    if num:
        display = f'({num}) {name}' if name and name != num else f'({num})'
        return {
            'key': f'num:{num}',
            'number': num,
            'name': name or num,
            'designation': display,
            'horizons_cmd': f'{num};',
            'sbdb_id': num,
        }
    clean = name.strip()
    return {
        'key': f'des:{clean.upper()}',
        'number': None,
        'name': clean,
        'designation': clean,
        'horizons_cmd': f'DES={clean};',
        'sbdb_id': clean,
    }


def _observer(obs):
    value = obs.get('obs_code', OBSERVER)
    if not isinstance(value, str) or not re.fullmatch(r'[A-Za-z0-9]{3}', value):
        raise ValueError('Invalid MPC observatory code')
    return value


def _normalize_points(observations):
    points = []
    for obs in observations:
        point = {
            'frame_id': obs['frame_id'],
            'obs_code': _observer(obs),
            'ra': _number(obs['ra'], 0, 360, 'RA') % 360,
            'dec': _number(obs['dec'], -90, 90, 'Dec'),
            'jd_utc': _number(obs['jd_utc'], 2411320.0, 2473540.0, 'JD UTC'),
        }
        points.append(point)
    if not points or any(len(set(p[key] for p in points)) != len(points) for key in ('frame_id', 'jd_utc')):
        raise ValueError('每个测量必须来自独立帧和时刻')
    points.sort(key=lambda point: point['jd_utc'])
    return points


def _parse_result(body, obs):
    lines = [line.strip() for line in body.splitlines() if line.strip()]
    if '# Flag: 1' not in lines or not any(line.startswith('# Num | Name') for line in lines):
        raise ValueError('SkyBoT 未返回成功标志和星历表头')
    ticket = next((s.partition(':')[2].strip() for s in lines if s.startswith('# Ticket:')), None)
    objects = []
    for line in lines:
        if line.startswith('#'):
            continue
        fields = [value.strip() for value in line.split('|')]
        if len(fields) < 10 or not fields[1]:
            raise ValueError('SkyBoT 星历记录字段缺失')
        number, name, ra_text, dec_text, orbit_class = fields[:5]
        ra = _number(_sexagesimal(ra_text) * 15, 0, 360, 'SkyBoT RA')
        dec = _number(_sexagesimal(dec_text), -90, 90, 'SkyBoT Dec')
        obj = {
            'name': name, 'number': number if re.fullmatch(r'[0-9]+', number) else None,
            'ra': ra, 'dec': dec, 'class': orbit_class,
            'magnitude': _optional_float(fields[5]),
            'position_error_arcsec': _optional_float(fields[6]),
            'separation_arcsec': round(_separation(obs['ra'], obs['dec'], ra, dec), 4),
            'ra_rate_arcsec_h': _optional_float(fields[8]), 'dec_rate_arcsec_h': _optional_float(fields[9]),
        }
        objects.append(obj)
    objects.sort(key=lambda obj: obj['separation_arcsec'])
    return ticket, objects


def _query(obs, radius):
    params = {'-ep': f"{obs['jd_utc']:.9f}", '-ra': f"{obs['ra']:.9f}",
              '-dec': f"{obs['dec']:.9f}", '-rs': radius, '-observer': _observer(obs),
              '-filter': 0, '-mime': 'text', '-output': 'basic'}
    url = ENDPOINT + '?' + urlencode(params)
    frame = dict(obs, url=url, objects=[], status='ok')
    request = Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urlopen(request, timeout=30) as response:
            frame['http_status'] = response.status
            if response.status == 204:
                return frame
            if response.status != 200:
                raise ValueError(f'SkyBoT HTTP {response.status}')
            data = response.read(2_000_001)
            if len(data) > 2_000_000:
                raise ValueError('SkyBoT 结果过大，请缩小查询范围')
            frame['ticket'], frame['objects'] = _parse_result(data.decode('utf-8-sig'), obs)
    except (OSError, URLError, ValueError) as exc:
        frame.update(status='error', error=str(exc))
    return frame


def _offset(first, last):
    # Tangent-plane end-to-end displacement for the small PS1 field; unwrap RA at 0°.
    dra = (last['ra'] - first['ra'] + 180) % 360 - 180
    scale = math.cos(math.radians((first['dec'] + last['dec']) / 2))
    return dra * scale * 3600, (last['dec'] - first['dec']) * 3600


def _motion_compatible(measured, obj, tol):
    ra_rate = obj.get('ra_rate_arcsec_h')
    dec_rate = obj.get('dec_rate_arcsec_h')
    if ra_rate is None or dec_rate is None:
        return True
    if math.hypot(*measured) <= tol or math.hypot(ra_rate, dec_rate) <= 0.5:
        return True
    return measured[0] * ra_rate + measured[1] * dec_rate > 0


def _classify(result):
    frames, tol = result['frames'], result['tolerance_arcsec']
    failed = sum(frame['status'] == 'error' for frame in frames)
    if failed:
        return 'query_error', '查询未完成', f'{failed}/{len(frames)} 帧查询失败，请重试。'
    if len(frames) < 3:
        return 'inconclusive', '观测时刻不足', '需要至少三个独立曝光时刻核对连续运动。'
    near = [{_designation(obj): obj for obj in frame['objects'] if obj['separation_arcsec'] <= tol}
            for frame in frames]
    common = set(near[0]).intersection(*near[1:])
    if len(common) > 1:
        result['alternatives'] = sorted(common)
        return 'ambiguous', '存在多个匹配', '多个对象均符合各帧位置容差，需要独立观测区分。'
    if len(common) == 1:
        designation = next(iter(common))
        track = [matches[designation] for matches in near]
        measured, predicted = _offset(frames[0], frames[-1]), _offset(track[0], track[-1])
        residual = math.dist(measured, predicted)
        observed_arc, expected_arc = math.hypot(*measured), math.hypot(*predicted)
        duration_h = (frames[-1]['jd_utc'] - frames[0]['jd_utc']) * 24
        result['motion'] = {
            'span_hours': duration_h, 'observed_arcsec': observed_arc, 'predicted_arcsec': expected_arc,
            'observed_arcsec_h': [v / duration_h for v in measured],
            'predicted_arcsec_h': [v / duration_h for v in predicted], 'difference_arcsec': residual,
        }
        same_direction = sum(o * p for o, p in zip(measured, predicted)) > 0
        if min(observed_arc, expected_arc) <= tol or residual > 2 * tol or not same_direction:
            result['alternatives'] = [designation]
            return 'inconclusive', '运动待复核', f'各帧位置接近 {designation}，首末位移不足以确认运动一致。'
        result['matched_object'] = designation
        worst = max(obj['separation_arcsec'] for obj in track)
        result['max_residual_arcsec'] = worst
        return 'known_match', '匹配已知天体', f'{len(frames)} 个时刻均匹配 {designation}，最大位置残差 {worst:.2f}″。'

    # Cap error-compatible conflict detection to a local 60" envelope so widening the SkyBoT
    # query cone to 600" never allows distant lost asteroids (with 10^3-10^6" uncertainties)
    # to trigger spurious inconclusive verdicts.
    measured = _offset(frames[0], frames[-1])
    error_cap = min(result['radius_arcsec'], LOCAL_CONFLICT_CAP_ARCSEC)
    possible = []
    for frame in frames:
        matched = set()
        for obj in frame['objects']:
            sep = obj['separation_arcsec']
            err = obj.get('position_error_arcsec') or 0.0
            if sep <= tol or (sep <= error_cap and sep <= tol + err and _motion_compatible(measured, obj, tol)):
                matched.add(_designation(obj))
        possible.append(matched)
    if any(possible):
        result['alternatives'] = sorted(set.union(*possible))
        return 'inconclusive', '位置待复核', '部分位置与目录对象或其星历误差范围相容，整条轨迹仍待核实。'
    return 'unmatched', '本次查询未匹配', '当前搜索半径与容差内未匹配到已知轨迹。仍需核对影像伪迹、轨道误差和其他夜晚的曝光。'


def _sky_frame(obs, radius, directory=None):
    if directory is None:
        return _query(obs,radius)
    import store
    key = hashlib.sha256(json.dumps([obs,radius],sort_keys=True).encode()).hexdigest()
    path = directory/(key+".json")
    cached = store.read_cached_json(path, max_age=86400)
    if cached is not None:
        return cached
    frame = _query(obs,radius)
    if frame['status']=='ok':
        warning = store.write_cached_json(path,frame)
        if warning:
            frame['cache_warning'] = warning
    return frame


def positive_linkage(epochs, directory, previous=None):
    """Shortlist at the two ends, then require independent positive astrometry at every epoch."""
    if (previous or {}).get('status') in ('mixed_known','ambiguous'):
        return None
    points = sorted((dict(frame_id=e['det_id'],jd_utc=e['jd_utc'],ra=e['ra_deg'],dec=e['dec_deg'],
                          obs_code=_observer(e)) for e in epochs if e.get('det_id') and not e.get('is_missing_pred')),
                    key=lambda p:p['jd_utc'])
    if len(points)<3 or points[-1]['jd_utc']-points[0]['jd_utc'] < .75:
        return None
    groups = {}
    expected = None
    tol = DEFAULT_TOLERANCE_ARCSEC
    for point in (points[0],points[-1],*points[1:-1]):
        frame = _sky_frame(point,DEFAULT_RADIUS_ARCSEC,directory/'skybot')
        if frame['status']!='ok':
            return None
        near = [o for o in frame['objects'] if o['separation_arcsec']<=min(
            LOCAL_CONFLICT_CAP_ARCSEC,tol+(o.get('position_error_arcsec') or 0))]
        if len(near)!=1 or near[0]['separation_arcsec']>tol:
            return None
        identity = _parse_designation(near[0]['name'],near[0].get('number'))
        if expected and identity['key']!=expected['key']:
            return None
        expected = identity
        key = (_jd_to_datetime(point['jd_utc']).date().isoformat(),point['obs_code'])
        groups.setdefault(key,[]).append((point,frame))
    nights = []
    predicted = {}
    if len({night for night,_ in groups}) < 2:
        return None
    for (night,station), pairs in sorted(groups.items()):
        pairs.sort(key=lambda pair:pair[0]['jd_utc'])
        measurements,frames = zip(*pairs)
        exact = _query_horizons(expected,measurements,tol)
        if exact['status']!='ok' or not exact.get('all_within_tolerance') or len(exact['frames'])!=len(frames):
            return None
        for obs,row in zip(measurements,exact['frames']):
            predicted[obs['frame_id']] = {'ra':row['ra_pred'],'dec':row['dec_pred']}
        sources = {'skybot':{'status':'ok','frames':list(frames)},'jpl_horizons':[exact],
                   'jpl_sb_ident':{'status':'not_queried','objects':[]},'mpc_mpchecker':{'status':'not_queried','objects':[]}}
        for record in (previous or {}).get('nights',[]):
            if record['night']==night and record['obs_code']==station:
                if any(h.get('all_within_tolerance') and h.get('key')!=expected['key']
                       for h in record['evidence'].get('jpl_horizons',[])):
                    return None
                for provider in ('mpc_mpchecker','jpl_sb_ident'):
                    known = record['evidence'].get(provider) or {}
                    if known.get('status') in ('ok','partial') and any(o['key']!=expected['key'] and
                            o['separation_arcsec']<=tol for o in known['objects']):
                        return None
        nights.append(dict(night=night,obs_code=station,status='known_match',
                           matched_object=expected['designation'],evidence=sources))
    resolved = False
    for obs in points[1:]:
        shift = _offset(points[0],obs)
        ephemeris = _offset(predicted[points[0]['frame_id']],predicted[obs['frame_id']])
        if min(math.hypot(*shift),math.hypot(*ephemeris)) > tol:
            if sum(a*b for a,b in zip(shift,ephemeris)) <= 0 or math.dist(shift,ephemeris)>2*tol:
                return None
            resolved = True
    if not resolved:
        return None
    return dict(status='known_match',method='all_epochs_skybot_horizons',matched_object=expected['designation'],
                checked_at=datetime.now(timezone.utc).isoformat(),nights=nights,pending_sources=[])


def verify_track(observations, radius_arcsec=DEFAULT_RADIUS_ARCSEC, tolerance_arcsec=DEFAULT_TOLERANCE_ARCSEC,
                 *, frame_cache=None):
    """Query every observation at its own UTC midpoint, then compare candidate identity and motion."""
    radius = _number(radius_arcsec, 0.01, 36000.0, '搜索半径')
    tolerance = _number(tolerance_arcsec, 0.001, radius, '位置容差')
    points = _normalize_points(observations)
    frames = [_sky_frame(point, radius, frame_cache) for point in points]
    result = {'provider': 'SkyBoT', 'observer': ','.join(sorted({_observer(p) for p in points})), 'source': DOCUMENTATION,
              'checked_at': datetime.now(timezone.utc).isoformat(), 'radius_arcsec': radius,
              'tolerance_arcsec': tolerance, 'frames': frames, 'matched_object': None}
    result['status'], result['label'], result['summary'] = _classify(result)
    return result


# ---------------------------------------------------------------------------
# Multi-source deep verification (SkyBoT + MPC MPChecker + JPL SB-Ident +
# JPL Horizons exact topocentric ephemeris + JPL SBDB orbit metadata)
# ---------------------------------------------------------------------------

def _linfit(xs, ys):
    n = len(xs)
    mx = sum(xs) / n
    my = sum(ys) / n
    denom = sum((x - mx) ** 2 for x in xs)
    slope = sum((x - mx) * (y - my) for x, y in zip(xs, ys)) / denom if denom > 0 else 0.0
    intercept = my - slope * mx
    residuals = [y - (intercept + slope * x) for x, y in zip(xs, ys)]
    rms = math.sqrt(sum(r * r for r in residuals) / n)
    return slope, intercept, residuals, rms


def _track_kinematics(points):
    t0 = points[0]['jd_utc']
    ts_sec = [(p['jd_utc'] - t0) * 86400.0 for p in points]
    span_sec = ts_sec[-1]
    mean_dec = sum(p['dec'] for p in points) / len(points)
    cosd = math.cos(math.radians(mean_dec))
    ra0 = points[0]['ra']
    dec0 = points[0]['dec']
    ra_rel = [(((p['ra'] - ra0 + 180.0) % 360.0) - 180.0) * cosd * 3600.0 for p in points]
    dec_rel = [(p['dec'] - dec0) * 3600.0 for p in points]
    s_ra, _, res_ra, rms_ra = _linfit(ts_sec, ra_rel)
    s_dec, _, res_dec, rms_dec = _linfit(ts_sec, dec_rel)
    ra_rate = s_ra * 3600.0
    dec_rate = s_dec * 3600.0
    speed = math.hypot(ra_rate, dec_rate)
    pa = math.degrees(math.atan2(ra_rate, dec_rate)) % 360.0

    # Mean J2000 ecliptic coordinates
    eps = math.radians(23.439291111)
    # Unwrapped mean RA
    mean_ra = (ra0 + sum(((p['ra'] - ra0 + 180.0) % 360.0) - 180.0 for p in points) / len(points)) % 360.0
    ra_r, dec_r = math.radians(mean_ra), math.radians(mean_dec)
    ecl_lon = math.degrees(math.atan2(math.sin(ra_r) * math.cos(eps) + math.tan(dec_r) * math.sin(eps), math.cos(ra_r))) % 360.0
    ecl_lat = math.degrees(math.asin(max(-1.0, min(1.0, math.sin(dec_r) * math.cos(eps) - math.cos(dec_r) * math.sin(eps) * math.sin(ra_r)))))

    frame_residuals = []
    max_res = 0.0
    for p, rr, rd in zip(points, res_ra, res_dec):
        tot = math.hypot(rr, rd)
        max_res = max(max_res, tot)
        frame_residuals.append({
            'frame_id': p['frame_id'],
            'dra_cosd_arcsec': round(rr, 4),
            'ddec_arcsec': round(rd, 4),
            'total_arcsec': round(tot, 4),
        })
    return {
        'frame_count': len(points),
        'span_minutes': round(span_sec / 60.0, 2),
        'ra_rate_arcsec_h': round(ra_rate, 3),
        'dec_rate_arcsec_h': round(dec_rate, 3),
        'speed_arcsec_h': round(speed, 3),
        'speed_deg_day': round(speed * 24.0 / 3600.0, 5),
        'pa_deg': round(pa, 2),
        'ecliptic_lon_deg': round(ecl_lon, 3),
        'ecliptic_lat_deg': round(ecl_lat, 3),
        'linear_rms_arcsec': round(math.hypot(rms_ra, rms_dec), 4),
        'max_fit_residual_arcsec': round(max_res, 4),
        'frame_residuals': frame_residuals,
    }


_MPCHECKER_ROW = re.compile(
    r'^(?P<desig>.+?)\s+'
    r'(?P<ra>\d{2}\s+\d{2}\s+\d{2}(?:\.\d+)?)\s+'
    r'(?P<dec>[+-]\d{2}\s+\d{2}\s+\d{2}(?:\.\d+)?)\s+'
    r'(?:(?P<vmag>\d+\.\d)\s+)?'
    r'(?P<off_ra>\d+(?:\.\d+)?[EW])\s+'
    r'(?P<off_dec>\d+(?:\.\d+)?[NS])\s+'
    r'(?P<m_ra>\d+(?:\.\d+)?[+-])\s+'
    r'(?P<m_dec>\d+(?:\.\d+)?[+-])\s+'
    r'(?P<orbit>\S+)'
    r'(?:\s+(?P<comment>.*))?$'
)


def _signed_rate(token):
    token = token.strip()
    if not token or token[-1] not in '+-':
        return None
    val = _optional_float(token[:-1])
    if val is None:
        return None
    return -val if token[-1] == '-' else val


def _parse_mpchecker_html(body, obs):
    plain = html_lib.unescape(re.sub(r'<[^>]+>', '', body))
    checked_match = re.search(r'Number of objects checked\s*=\s*([0-9]+)', plain)
    checked_count = int(checked_match.group(1)) if checked_match else None
    pre_match = re.search(r'<pre[^>]*>(.*?)</pre>', body, flags=re.S | re.I)
    if not pre_match:
        if checked_count and 'No known minor planets' in plain:
            return checked_count, []
        raise ValueError('MPC MPChecker 未返回可解析的检索表')
    pre_text = html_lib.unescape(re.sub(r'<[^>]+>', '', pre_match.group(1)))
    objects = []
    for raw_line in pre_text.splitlines():
        line = raw_line.strip()
        if not line or line.startswith('Object designation') or line.startswith('h  m  s'):
            continue
        m = _MPCHECKER_ROW.match(line)
        if not m:
            raise ValueError('MPC MPChecker 返回了无法解析的天体记录')
        info = _parse_designation(m.group('desig'))
        ra = _number(_sexagesimal(m.group('ra')) * 15.0, 0, 360, 'MPChecker RA')
        dec = _number(_sexagesimal(m.group('dec')), -90, 90, 'MPChecker Dec')
        sep = round(_separation(obs['ra'], obs['dec'], ra, dec), 3)
        objects.append({
            'key': info['key'],
            'number': info['number'],
            'name': info['name'],
            'designation': info['designation'],
            'horizons_cmd': info['horizons_cmd'],
            'sbdb_id': info['sbdb_id'],
            'ra': ra,
            'dec': dec,
            'magnitude': _optional_float(m.group('vmag')),
            'separation_arcsec': sep,
            'ra_rate_arcsec_h': _signed_rate(m.group('m_ra')),
            'dec_rate_arcsec_h': _signed_rate(m.group('m_dec')),
            'orbit': m.group('orbit'),
        })
    if not objects and not (checked_count and 'No known minor planets' in plain):
        raise ValueError('MPC MPChecker 缺少可确认的检索结果')
    objects.sort(key=lambda o: o['separation_arcsec'])
    return checked_count, objects


def _query_mpchecker(obs, radius_arcmin=DEFAULT_MPCHECKER_RADIUS_ARCMIN, limit_mag=DEFAULT_LIMIT_MAG, timeout=30):
    dt = _jd_to_datetime(obs['jd_utc'])
    frac_day = dt.day + (dt.hour * 3600 + dt.minute * 60 + dt.second + dt.microsecond / 1e6) / 86400.0
    form = {
        'year': f'{dt.year:04d}',
        'month': f'{dt.month:02d}',
        'day': f'{frac_day:.5f}',
        'which': 'pos',
        'ra': _format_ra_hms(obs['ra'], sep=' ', sec_digits=1),
        'decl': _format_dec_dms(obs['dec'], sep=' ', sec_digits=0),
        'TextArea': '',
        'radius': str(int(round(radius_arcmin))),
        'limit': f'{float(limit_mag):.1f}',
        'oc': _observer(obs),
        'sort': 'd',
        'mot': 'h',
        'tmot': 's',
        'pdes': 'u',
        'needed': 'f',
        'ps': 'n',
        'type': 'p',
    }
    result = {
        'provider': 'MPC MPChecker',
        'observer': _observer(obs),
        'frame_id': obs['frame_id'],
        'epoch_utc': dt.isoformat().replace('+00:00', 'Z'),
        'radius_arcmin': float(radius_arcmin),
        'limit_mag': float(limit_mag),
        'url': MPCHECKER_WEB,
        'status': 'ok',
        'checked_count': None,
        'total_in_cone': 0,
        'objects': [],
    }
    req = Request(
        MPCHECKER_ENDPOINT,
        data=urlencode(form).encode('utf-8'),
        headers={'User-Agent': USER_AGENT, 'Content-Type': 'application/x-www-form-urlencoded'},
    )
    try:
        with urlopen(req, timeout=timeout) as resp:
            result['http_status'] = resp.status
            if resp.status != 200:
                raise ValueError(f'MPChecker HTTP {resp.status}')
            raw = resp.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError('MPChecker 返回过大')
            checked, objects = _parse_mpchecker_html(raw.decode('utf-8', errors='replace'), obs)
            result['checked_count'] = checked
            result['total_in_cone'] = len(objects)
            result['objects'] = objects
    except (OSError, URLError, ValueError) as exc:
        result.update(status='error', error=str(exc))
    return result


def _parse_sb_ident_coord(text, is_ra=False):
    raw = str(text or '').strip()
    val = _optional_float(raw)
    if val is not None:
        return val
    # Formats like "01:36:48.16" or "+10 04'03\"" or "+10-04-03"
    cleaned = re.sub(r"[:'\"°dhmms]+", ' ', raw).strip()
    parts = cleaned.split()
    if len(parts) == 3:
        angle = _sexagesimal(' '.join(parts))
        return angle * 15.0 if is_ra else angle
    raise ValueError(f'无法解析 SB-Ident 坐标: {raw}')


def _parse_sb_ident_json(payload, obs):
    if 'data_second_pass' in payload and payload['data_second_pass'] is not None:
        rows = payload['data_second_pass']
        fields = payload.get('fields_second') or []
        pass_used = 'second_pass'
    else:
        rows = payload.get('data_first_pass') or []
        fields = payload.get('fields_first') or []
        pass_used = 'first_pass'
    idx = {name: i for i, name in enumerate(fields)}
    objects = []
    for row in rows:
        if not isinstance(row, list) or not row:
            continue
        def col(*names):
            for name in names:
                if name in idx and idx[name] < len(row):
                    return row[idx[name]]
            return None
        name_raw = col('Object name', 'name', 'fullname') or row[0]
        ra_raw = col('Astrometric RA (hh:mm:ss)', 'RA (hh:mm:ss)', 'RA', 'ra')
        dec_raw = col("Astrometric Dec (dd mm'ss\")", "Dec (dd mm'ss\")", 'Dec', 'dec')
        if ra_raw is None or dec_raw is None:
            continue
        try:
            ra = _number(_parse_sb_ident_coord(ra_raw, is_ra=True), 0, 360, 'SB-Ident RA')
            dec = _number(_parse_sb_ident_coord(dec_raw, is_ra=False), -90, 90, 'SB-Ident Dec')
        except ValueError:
            continue
        sep = round(_separation(obs['ra'], obs['dec'], ra, dec), 3)
        info = _parse_designation(name_raw)
        objects.append({
            'key': info['key'],
            'number': info['number'],
            'name': info['name'],
            'designation': info['designation'],
            'horizons_cmd': info['horizons_cmd'],
            'sbdb_id': info['sbdb_id'],
            'ra': ra,
            'dec': dec,
            'magnitude': _optional_float(col('Visual magnitude (V)', 'Vmag', 'V')),
            'separation_arcsec': sep,
            'ra_rate_arcsec_h': _optional_float(col('dRA*cos(Dec)/dt (arcsec/h)', 'dRA*cos(Dec)/dt')),
            'dec_rate_arcsec_h': _optional_float(col('dDec/dt (arcsec/h)', 'dDec/dt')),
        })
    objects.sort(key=lambda o: o['separation_arcsec'])
    return pass_used, objects


def _query_sb_ident(obs, half_width_deg=DEFAULT_SB_IDENT_HWIDTH_DEG, vmag_lim=DEFAULT_LIMIT_MAG,
                    timeout=DEFAULT_SB_IDENT_TIMEOUT, *, constraints=None):
    dt = _jd_to_datetime(obs['jd_utc'])
    params = {
        'mpc-code': _observer(obs),
        'obs-time': dt.strftime('%Y-%m-%d_%H:%M:%S'),
        'fov-ra-center': _format_ra_hms(obs['ra'], sep='-', sec_digits=2),
        'fov-dec-center': _format_dec_dms(obs['dec'], sep='-', sec_digits=1),
        'fov-ra-hwidth': f'{float(half_width_deg):.4f}',
        'fov-dec-hwidth': f'{float(half_width_deg):.4f}',
        'vmag-lim': f'{float(vmag_lim):.1f}',
        'mag-required': 'false',
        'two-pass': 'true',
        'suppress-first-pass': 'true',
    }
    if constraints is not None:
        params['sb-cdata'] = json.dumps({'AND':constraints},separators=(',',':'))
    url = SB_IDENT_ENDPOINT + '?' + urlencode(params)
    result = {
        'provider': 'JPL SB-Ident',
        'observer': _observer(obs),
        'frame_id': obs['frame_id'],
        'epoch_utc': dt.isoformat().replace('+00:00', 'Z'),
        'half_width_arcmin': round(float(half_width_deg) * 60.0, 2),
        'url': url,
        'status': 'ok',
        'objects': [],
    }
    req = Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as resp:
            result['http_status'] = resp.status
            if resp.status != 200:
                raise ValueError(f'SB-Ident HTTP {resp.status}')
            raw = resp.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError('SB-Ident 返回过大')
            payload = json.loads(raw.decode('utf-8'))
            if constraints is not None and json.loads((payload.get('sb_constraints') or {}).get('sb-cdata','null')) != {'AND':constraints}:
                raise ValueError('JPL 未确认本次查询的星表分区')
            if not isinstance(payload,dict) or payload.get('signature',{}).get('version') != '1.1':
                raise ValueError('JPL SB-Ident 回执或版本无法识别')
            empty = (str(payload.get('nprocessed')) == '0' or
                     str(payload.get('warning','')).lower().strip() == 'no matching records' or
                     str(payload.get('n_second_pass')) == '0')
            warning = str(payload.get('warning','')).lower().strip()
            if payload.get('error') or warning not in ('','no matching records') or (not empty and not isinstance(payload.get('data_second_pass'),list)):
                raise ValueError('JPL 未返回完整的二次检索结果')
            pass_used, objects = _parse_sb_ident_json(payload, obs)
            if len(objects) != int(payload.get('n_second_pass',len(payload.get('data_second_pass') or []))):
                raise ValueError('JPL 检索行数与可解析的坐标数不符')
            result['pass'] = pass_used
            result['n_first_pass'] = payload.get('n_first_pass')
            result['n_second_pass'] = payload.get('n_second_pass')
            result['total_in_fov'] = len(objects)
            result['objects'] = objects
    except TimeoutError:
        result.update(status='timeout', error='JPL SB-Ident 历史历元全库积分超时（属历史日期常见现象）')
    except HTTPError as exc:
        if exc.code in (408, 504):
            result.update(status='timeout', http_status=exc.code, error=f'JPL SB-Ident 超时 (HTTP {exc.code})')
        else:
            result.update(status='error', http_status=exc.code, error=f'JPL SB-Ident HTTP {exc.code}')
    except URLError as exc:
        if isinstance(exc.reason, TimeoutError) or 'timed out' in str(exc.reason).lower():
            result.update(status='timeout', error='JPL SB-Ident 历史历元全库积分超时（属历史日期常见现象）')
        else:
            result.update(status='error', error=str(exc))
    except (OSError, ValueError) as exc:
        if 'timed out' in str(exc).lower():
            result.update(status='timeout', error='JPL SB-Ident 历史历元全库积分超时（属历史日期常见现象）')
        else:
            result.update(status='error', error=str(exc))
    return result


def _parse_horizons_csv(text, points):
    header_cols = None
    soe_lines = []
    in_soe = False
    for line in text.splitlines():
        if 'Date__(UT)' in line and ',' in line and header_cols is None:
            header_cols = [c.strip() for c in line.split(',')]
        elif '$$SOE' in line:
            in_soe = True
        elif '$$EOE' in line:
            in_soe = False
        elif in_soe and line.strip():
            soe_lines.append(line.strip())
    if not soe_lines:
        raise ValueError('JPL Horizons 未返回星历表（可能为无效编号或目标不存在）')
    if len(soe_lines) != len(points):
        raise ValueError(f'JPL Horizons 返回时刻数 ({len(soe_lines)}) 与观测帧数 ({len(points)}) 不一致')
    col_map = {name: i for i, name in enumerate(header_cols or [])}

    def pick(parts, *names, fallback=None):
        for name in names:
            if name in col_map and col_map[name] < len(parts):
                return parts[col_map[name]].strip()
        if fallback is not None and fallback < len(parts):
            return parts[fallback].strip()
        return ''

    rows = []
    for obs, line in zip(points, soe_lines):
        parts = [c.strip() for c in line.split(',')]
        ra_pred = _optional_float(pick(parts, 'R.A.___(ICRF)', 'R.A._(ICRF)', fallback=3))
        dec_pred = _optional_float(pick(parts, 'DEC____(ICRF)', 'DEC__(ICRF)', fallback=4))
        if ra_pred is None or dec_pred is None:
            raise ValueError('JPL Horizons 星历缺少 RA/Dec 字段')
        dra_cosd = (((obs['ra'] - ra_pred + 180.0) % 360.0) - 180.0) * math.cos(math.radians(obs['dec'])) * 3600.0
        ddec = (obs['dec'] - dec_pred) * 3600.0
        sep = math.hypot(dra_cosd, ddec)
        rows.append({
            'frame_id': obs['frame_id'],
            'jd_utc': obs['jd_utc'],
            'ra_pred': ra_pred,
            'dec_pred': dec_pred,
            'dra_cosd_arcsec': round(dra_cosd, 4),
            'ddec_arcsec': round(ddec, 4),
            'separation_arcsec': round(sep, 4),
            'ra_rate_arcsec_h': _optional_float(pick(parts, 'dRA*cosD', fallback=5)),
            'dec_rate_arcsec_h': _optional_float(pick(parts, 'd(DEC)/dt', fallback=6)),
            'v_mag': _optional_float(pick(parts, 'APmag', 'T-mag', fallback=7)),
            'delta_au': _round_opt(_optional_float(pick(parts, 'delta', fallback=9)), 6),
            'solar_elong_deg': _optional_float(pick(parts, 'S-O-T', fallback=11)),
            'phase_deg': _optional_float(pick(parts, 'S-T-O', fallback=13)),
            'sigma_ra_3_arcsec': _optional_float(pick(parts, 'RA_3sigma', fallback=14)),
            'sigma_dec_3_arcsec': _optional_float(pick(parts, 'DEC_3sigma', fallback=15)),
        })
    return rows


def _query_horizons(candidate_spec, points, tolerance_arcsec=DEFAULT_TOLERANCE_ARCSEC, timeout=25):
    station = _observer(points[0])
    if any(_observer(p) != station for p in points):
        raise ValueError('Group Horizons epochs by observatory')
    tlist = ','.join(f"{p['jd_utc']:.9f}" for p in points)
    params = {
        'format': 'json',
        'COMMAND': f"'{candidate_spec['horizons_cmd']}'",
        'OBJ_DATA': "'NO'",
        'MAKE_EPHEM': "'YES'",
        'EPHEM_TYPE': "'OBSERVER'",
        'CENTER': f"'{station}@399'",
        'TLIST': tlist,
        'TLIST_TYPE': "'JD'",
        'TIME_TYPE': "'UT'",
        'QUANTITIES': "'1,3,9,20,23,24,36'",
        'ANG_FORMAT': "'DEG'",
        'EXTRA_PREC': "'YES'",
        'CSV_FORMAT': "'YES'",
    }
    url = HORIZONS_ENDPOINT + '?' + urlencode(params)
    entry = {
        'key': candidate_spec['key'],
        'designation': candidate_spec['designation'],
        'number': candidate_spec['number'],
        'name': candidate_spec['name'],
        'sbdb_id': candidate_spec['sbdb_id'],
        'sources': list(candidate_spec.get('sources') or []),
        'observer': f'{station}@399',
        'url': url,
        'status': 'ok',
        'confirmed': False,
        'frames': [],
    }
    req = Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as resp:
            entry['http_status'] = resp.status
            if resp.status != 200:
                raise ValueError(f'Horizons HTTP {resp.status}')
            payload = json.loads(resp.read(1_000_000).decode('utf-8'))
            if payload.get('error'):
                raise ValueError(str(payload['error']))
            rows = _parse_horizons_csv(payload.get('result', ''), points)
            entry['frames'] = rows
            seps = [r['separation_arcsec'] for r in rows]
            max_res = max(seps)
            rms_res = math.sqrt(sum(s * s for s in seps) / len(seps))
            mean_dra = sum(r['dra_cosd_arcsec'] for r in rows) / len(rows)
            mean_ddec = sum(r['ddec_arcsec'] for r in rows) / len(rows)
            measured = _offset(points[0], points[-1])
            predicted = _offset(
                {'ra': rows[0]['ra_pred'], 'dec': rows[0]['dec_pred']},
                {'ra': rows[-1]['ra_pred'], 'dec': rows[-1]['dec_pred']},
            )
            motion_diff = math.dist(measured, predicted)
            obs_arc, pred_arc = math.hypot(*measured), math.hypot(*predicted)
            same_dir = sum(o * p for o, p in zip(measured, predicted)) > 0
            all_within_tol = max_res <= tolerance_arcsec
            confirmed = (
                len(rows) >= 3
                and all_within_tol
                and same_dir
                and motion_diff <= 2.0 * tolerance_arcsec
                and min(obs_arc, pred_arc) > tolerance_arcsec
            )
            entry.update({
                'confirmed': confirmed,
                'all_within_tolerance': all_within_tol,
                'max_residual_arcsec': round(max_res, 4),
                'rms_residual_arcsec': round(rms_res, 4),
                'mean_dra_cosd_arcsec': round(mean_dra, 4),
                'mean_ddec_arcsec': round(mean_ddec, 4),
                'motion_diff_arcsec': round(motion_diff, 4),
                'same_direction': same_dir,
                'v_mag': rows[0].get('v_mag'),
                'delta_au': rows[0].get('delta_au'),
                'solar_elong_deg': rows[0].get('solar_elong_deg'),
                'phase_deg': rows[0].get('phase_deg'),
                'sigma_ra_3_arcsec': rows[0].get('sigma_ra_3_arcsec'),
                'sigma_dec_3_arcsec': rows[0].get('sigma_dec_3_arcsec'),
            })
    except (OSError, URLError, ValueError) as exc:
        entry.update(status='error', error=str(exc))
    return entry


def _query_sbdb(sbdb_id, timeout=15):
    url = SBDB_ENDPOINT + '?' + urlencode({'sstr': sbdb_id, 'phys-par': '1'})
    req = Request(url, headers={'User-Agent': USER_AGENT})
    try:
        with urlopen(req, timeout=timeout) as resp:
            if resp.status != 200:
                return None
            payload = json.loads(resp.read(500_000).decode('utf-8'))
            obj = payload.get('object') or {}
            orb = payload.get('orbit') or {}
            elems = {e.get('name'): e.get('value') for e in orb.get('elements') or [] if e.get('name')}
            phys = {p.get('name'): p.get('value') for p in payload.get('phys_par') or [] if p.get('name')}
            des = str(obj.get('des') or sbdb_id)
            return {
                'fullname': obj.get('fullname'),
                'des': des,
                'orbit_class': (obj.get('orbit_class') or {}).get('name'),
                'orbit_code': (obj.get('orbit_class') or {}).get('code'),
                'neo': bool(obj.get('neo')),
                'pha': bool(obj.get('pha')),
                'condition_code': orb.get('condition_code'),
                'n_obs_used': orb.get('n_obs_used'),
                'data_arc_days': orb.get('data_arc'),
                'first_obs': orb.get('first_obs'),
                'last_obs': orb.get('last_obs'),
                'rms_arcsec': _optional_float(orb.get('rms')),
                'a_au': _optional_float(elems.get('a')),
                'e': _optional_float(elems.get('e')),
                'i_deg': _optional_float(elems.get('i')),
                'q_au': _optional_float(elems.get('q')),
                'H': _optional_float(phys.get('H')),
                'rot_per_h': _optional_float(phys.get('rot_per')),
                'sbdb_url': SBDB_WEB + quote(des, safe=''),
                'mpc_url': MPC_OBJECT_WEB + '?' + urlencode({'object_id': des}),
            }
    except (OSError, URLError, ValueError):
        return None


def _collect_horizons_candidates(skybot_result, mpchecker_result, sb_ident_result, measured, tol, limit=3):
    pool = {}

    def add(info, sep, source, ra_rate=None, dec_rate=None):
        if sep is None:
            return
        # Always test objects within 60", or up to 120" if motion direction is compatible.
        if sep > 120.0:
            return
        if sep > 60.0 and not _motion_compatible(measured, {'ra_rate_arcsec_h': ra_rate, 'dec_rate_arcsec_h': dec_rate}, tol):
            return
        key = info['key']
        existing = pool.get(key)
        if existing is None:
            pool[key] = {**info, 'min_sep_arcsec': sep, 'sources': [source]}
        else:
            if sep < existing['min_sep_arcsec']:
                existing['min_sep_arcsec'] = sep
            if source not in existing['sources']:
                existing['sources'].append(source)
            if not existing.get('number') and info.get('number'):
                existing.update({k: info[k] for k in ('number', 'name', 'designation', 'horizons_cmd', 'sbdb_id')})

    if skybot_result and skybot_result.get('frames'):
        for frame in skybot_result['frames']:
            for obj in frame.get('objects') or []:
                info = _parse_designation(obj['name'], number=obj.get('number'))
                add(info, obj.get('separation_arcsec'), 'SkyBoT', obj.get('ra_rate_arcsec_h'), obj.get('dec_rate_arcsec_h'))

    if mpchecker_result and mpchecker_result.get('status') == 'ok':
        for obj in mpchecker_result.get('objects') or []:
            info = _parse_designation(obj['designation'], number=obj.get('number'))
            add(info, obj.get('separation_arcsec'), 'MPC MPChecker', obj.get('ra_rate_arcsec_h'), obj.get('dec_rate_arcsec_h'))

    if sb_ident_result and sb_ident_result.get('status') in ('ok','partial'):
        for obj in sb_ident_result.get('objects') or []:
            info = _parse_designation(obj['designation'], number=obj.get('number'))
            add(info, obj.get('separation_arcsec'), 'JPL SB-Ident', obj.get('ra_rate_arcsec_h'), obj.get('dec_rate_arcsec_h'))

    ranked = sorted(pool.values(), key=lambda c: (c['min_sep_arcsec'], -len(c['sources']), c['designation']))
    return ranked[:limit]


def _sb_timeout(sb):
    return sb.get('status') == 'timeout' or (sb.get('status') == 'partial'
        and sb.get('full_query_status') == 'timeout' and not sb.get('partition_errors',
            bool(sb.get('last_partition_error') and '超时' not in sb['last_partition_error'])))


def _classify_deep(skybot, mpchecker, sb_ident, horizons_entries, tol):
    confirmed = [h for h in horizons_entries if h.get('status') == 'ok' and h.get('confirmed')]
    confirmed.sort(key=lambda h: (h.get('max_residual_arcsec', 9999.0), h.get('rms_residual_arcsec', 9999.0)))

    if len(confirmed) > 1:
        names = [h['designation'] for h in confirmed]
        return 'ambiguous', '深度验证 · 存在多个匹配', f'JPL Horizons 全帧星历同时匹配多个已知天体（{"、".join(names)}），需进一步复核。', None, None, None

    if len(confirmed) == 1:
        best = confirmed[0]
        desig = best['designation']
        max_res = best['max_residual_arcsec']
        rms_res = best['rms_residual_arcsec']
        corroborated = ['JPL Horizons (' + best.get('observer', OBSERVER) + ')']
        if skybot.get('matched_object') and _parse_designation(skybot['matched_object'])['key'] == best['key']:
            corroborated.append('SkyBoT')
        elif any(_parse_designation(o['name'], o.get('number'))['key'] == best['key']
                 and (o.get('separation_arcsec') or 999) <= max(tol, 10.0)
                 for f in skybot.get('frames') or [] for o in f.get('objects') or []):
            corroborated.append('SkyBoT')
        if any(o.get('key') == best['key'] and (o.get('separation_arcsec') or 999) <= max(tol * 3, 15.0)
               for o in mpchecker.get('objects') or []):
            corroborated.append('MPC MPChecker')
        if any(o.get('key') == best['key'] and (o.get('separation_arcsec') or 999) <= max(tol * 3, 15.0)
               for o in sb_ident.get('objects') or []):
            corroborated.append('JPL SB-Ident')
        summary = (
            f"已由 {'、'.join(corroborated)} 交叉确认为已知天体 {desig}，"
            f"Horizons 全帧最大位置残差 {max_res:.2f}″（RMS {rms_res:.2f}″）。"
        )
        return 'known_match', '深度验证 · 匹配已知天体', summary, desig, max_res, rms_res

    # Fallback: SkyBoT confirmed a known match while Horizons had a network/API error
    if skybot.get('status') == 'known_match' and skybot.get('matched_object'):
        desig = skybot['matched_object']
        max_res = skybot.get('max_residual_arcsec')
        best_h = next((h for h in horizons_entries if h.get('designation') == desig), None)
        if best_h and best_h.get('status') == 'ok' and not best_h.get('confirmed'):
            return (
                'inconclusive',
                '深度验证 · 存在星历分歧',
                f'SkyBoT 指向 {desig}，但 JPL Horizons 精确星历最大残差为 {best_h.get("max_residual_arcsec", 0):.2f}″，未满足全帧一致条件。',
                None,
                best_h.get('max_residual_arcsec'),
                best_h.get('rms_residual_arcsec'),
            )
        return (
            'known_match',
            '深度验证 · 匹配已知天体',
            f'SkyBoT 全帧匹配 {desig}（最大残差 {max_res:.2f}″），Horizons 复核暂不可用。',
            desig,
            max_res,
            None,
        )

    # Check if any Horizons entry was close (within 10" or within 3-sigma uncertainty + tol)
    near_h = [
        h for h in horizons_entries
        if h.get('status') == 'ok' and h.get('max_residual_arcsec') is not None
        and h['max_residual_arcsec'] <= max(10.0, tol + (h.get('sigma_ra_3_arcsec') or 0.0) + (h.get('sigma_dec_3_arcsec') or 0.0))
    ]
    if near_h:
        near_h.sort(key=lambda h: h['max_residual_arcsec'])
        top = near_h[0]
        return (
            'inconclusive',
            '深度验证 · 邻近已知轨道',
            f'最接近的已知天体为 {top["designation"]}，Horizons 全帧最大残差 {top["max_residual_arcsec"]:.2f}″（超出 {tol:.1f}″ 容差），建议核查轨道误差或图像定标。',
            None,
            top['max_residual_arcsec'],
            top.get('rms_residual_arcsec'),
        )

    skybot_ok = skybot.get('status') != 'query_error'
    mpc_ok = mpchecker.get('status') == 'ok'
    sb_ok = sb_ident.get('status') == 'ok'
    if not skybot_ok and not mpc_ok and not sb_ok:
        return 'query_error', '深度验证失败', 'SkyBoT、MPC MPChecker 与 JPL SB-Ident 均未完成查询，请稍后重试。', None, None, None

    if skybot.get('status') == 'inconclusive':
        return 'inconclusive', '深度验证 · 位置待复核', skybot.get('summary') or '存在邻近误差相容天体，需人工进一步复核。', None, None, None

    succeeded = []
    if skybot_ok:
        succeeded.append(f"SkyBoT ({int(round(skybot['radius_arcsec']))}″)")
    if mpc_ok:
        cnt = mpchecker.get('checked_count')
        succeeded.append(f"MPC MPChecker ({cnt:,} 个天体)" if cnt else 'MPC MPChecker')
    if sb_ok:
        succeeded.append('JPL SB-Ident')
    note = ''
    if sb_ident.get('status') == 'timeout':
        note = '（JPL SB-Ident 在历史历元超时已跳过）'
    elif sb_ident.get('status') == 'partial':
        note = '（JPL SB-Ident 仍有星表分区待补查）'
    elif sb_ident.get('status') == 'error':
        note = '（JPL SB-Ident 请求失败已跳过）'
    if not mpc_ok:
        note += '（MPC MPChecker 暂不可用）'
    if not skybot_ok:
        note += '（SkyBoT 暂不可用）'
    if skybot_ok and mpc_ok:
        label = '深度验证 · 未匹配已知天体'
        summary = f"已完成 {' + '.join(succeeded)} 多重查重，均未在 {tol:.1f}″ 容差内匹配到已知小行星{note}。"
        return 'unmatched', label, summary, None, None, None
    return (
        'inconclusive',
        '深度验证 · 部分源未完成',
        f"仅 {'、'.join(succeeded)} 完成查询且未匹配已知天体{note}，建议稍后重试完整交叉验证。",
        None,
        None,
        None,
    )


def deep_verify_track(
    observations,
    *,
    tolerance_arcsec=DEFAULT_TOLERANCE_ARCSEC,
    skybot_radius_arcsec=DEFAULT_RADIUS_ARCSEC,
    mpchecker_radius_arcmin=DEFAULT_MPCHECKER_RADIUS_ARCMIN,
    limit_mag=DEFAULT_LIMIT_MAG,
    sb_ident_timeout=DEFAULT_SB_IDENT_TIMEOUT,
    prior=None,
    partition_path=None,
    frame_cache=None,
    cross_night=False,
    reuse_sb_timeout=False,
):
    """Run multi-catalog verification (SkyBoT + MPC MPChecker + JPL SB-Ident + JPL Horizons + SBDB)."""
    tolerance = _number(tolerance_arcsec, 0.001, 3600.0, '位置容差')
    skybot_radius = _number(skybot_radius_arcsec, 0.01, 36000.0, '搜索半径')
    points = _normalize_points(observations)
    if len({_observer(p) for p in points}) != 1:
        raise ValueError('Use deep_verify_linkage for multiple observatories')
    kinematics = _track_kinematics(points)
    first_obs = points[0]
    measured = _offset(points[0], points[-1])

    prior = prior or {}
    skybot = prior.get('skybot')
    mpchecker = prior.get('mpc_mpchecker')
    sb_ident = prior.get('jpl_sb_ident')
    with ThreadPoolExecutor(max_workers=3) as pool:
        sky_ok = skybot and skybot.get('frames') and all(f['status']=='ok' for f in skybot['frames'])
        f_skybot = None if sky_ok else pool.submit(verify_track, points, skybot_radius, tolerance,frame_cache=frame_cache)
        f_mpc = None if mpchecker and mpchecker['status']=='ok' else pool.submit(
            _query_mpchecker, first_obs, mpchecker_radius_arcmin, limit_mag, **({'timeout':60} if mpchecker else {}))
        f_sb = None
        import sb_partitions
        if partition_path and sb_ident and sb_ident['status']!='ok' and (sb_ident['status']=='timeout' or sb_ident.get('partitioned')):
            f_sb = pool.submit(sb_partitions.resume,partition_path,_query_sb_ident,
                               first_obs,DEFAULT_SB_IDENT_HWIDTH_DEG,limit_mag,sb_ident)
        elif not sb_ident or (sb_ident['status']!='ok' and not (reuse_sb_timeout and _sb_timeout(sb_ident))):
            f_sb = pool.submit(sb_partitions.full_query,_query_sb_ident,first_obs,DEFAULT_SB_IDENT_HWIDTH_DEG,limit_mag,sb_ident_timeout)
        if f_skybot is not None:
            skybot = f_skybot.result()
        if f_mpc is not None:
            mpchecker = f_mpc.result()

        # Start Horizons immediately on SkyBoT + MPChecker candidates while SB-Ident finishes.
        limit = None if cross_night else 3
        initial_candidates = _collect_horizons_candidates(skybot, mpchecker, None, measured, tolerance, limit)
        previous_horizons = {h['key']:h for h in prior.get('jpl_horizons',[]) if h['status']=='ok'}
        horizons_futures = {
            c['key']: pool.submit(_query_horizons, c, points, tolerance)
            for c in initial_candidates if c['key'] not in previous_horizons
        }
        if f_sb is not None:
            sb_ident = f_sb.result()

        # Check if SB-Ident surfaced any new nearby candidate not already queried on Horizons.
        all_candidates = _collect_horizons_candidates(skybot, mpchecker, sb_ident, measured, tolerance, limit)
        for c in all_candidates:
            if c['key'] not in previous_horizons and c['key'] not in horizons_futures and (cross_night or len(horizons_futures) < 3):
                horizons_futures[c['key']] = pool.submit(_query_horizons, c, points, tolerance)

        horizons_entries = [h for c in all_candidates if (h:=previous_horizons.get(c['key'])) is not None]
        horizons_entries.extend(fut.result() for fut in horizons_futures.values())

    # Merge any newly discovered source provenance onto Horizons entries
    cand_by_key = {c['key']: c for c in all_candidates}
    for entry in horizons_entries:
        if entry['key'] in cand_by_key:
            entry['sources'] = cand_by_key[entry['key']]['sources']
    horizons_entries.sort(key=lambda h: (not h.get('confirmed'), h.get('max_residual_arcsec') if h.get('max_residual_arcsec') is not None else 99999.0))

    status, label, summary, matched_object, max_res, rms_res = _classify_deep(
        skybot, mpchecker, sb_ident, horizons_entries, tolerance
    )

    sbdb = None
    if matched_object:
        matched_spec = _parse_designation(matched_object)
        sbdb = _query_sbdb(matched_spec['sbdb_id'])
    elif horizons_entries and horizons_entries[0].get('status') == 'ok' and (horizons_entries[0].get('max_residual_arcsec') or 999) <= 10.0:
        sbdb = _query_sbdb(horizons_entries[0]['sbdb_id'])

    best_horizons = horizons_entries[0] if horizons_entries else None
    failed_horizons = [h for h in horizons_entries if h['status']!='ok']
    horizon_detail = '无近邻候选需星历精核'
    if failed_horizons and not best_horizons.get('confirmed'):
        horizon_detail = '待重查 '+'、'.join(h['designation'] for h in failed_horizons)
    elif best_horizons and best_horizons.get('max_residual_arcsec') is not None:
        horizon_detail = (f"{best_horizons['designation']} · 最大残差 {best_horizons['max_residual_arcsec']:.2f}″"
                          f" / RMS {best_horizons['rms_residual_arcsec']:.2f}″")
    sources_summary = [
        {
            'id': 'skybot',
            'name': 'IMCCE SkyBoT',
            'status': 'error' if skybot.get('status') == 'query_error' else ('match' if skybot.get('status') == 'known_match' else 'clear'),
            'detail': skybot.get('matched_object')
            or (f"未匹配（{int(round(skybot['radius_arcsec']))}″ 检索）" if skybot.get('status') == 'unmatched' else skybot.get('label')),
        },
        {
            'id': 'mpchecker',
            'name': 'MPC MPChecker',
            'status': 'error' if mpchecker.get('status') != 'ok' else (
                'match' if any((o.get('separation_arcsec') or 999) <= max(tolerance * 3, 15.0) for o in mpchecker.get('objects') or []) else 'clear'
            ),
            'detail': (
                mpchecker.get('error') if mpchecker.get('status') != 'ok' else (
                    f"{mpchecker['objects'][0]['designation']}（{mpchecker['objects'][0]['separation_arcsec']:.1f}″）"
                    if mpchecker.get('objects') and mpchecker['objects'][0]['separation_arcsec'] <= max(tolerance * 3, 15.0)
                    else f"未匹配（已检 {mpchecker['checked_count']:,} 个天体）" if mpchecker.get('checked_count') else '未匹配'
                )
            ),
        },
        {
            'id': 'sb_ident',
            'name': 'JPL SB-Ident',
            'status': sb_ident.get('status') if sb_ident.get('status') in ('timeout', 'error','partial') else (
                'match' if any((o.get('separation_arcsec') or 999) <= max(tolerance * 3, 15.0) for o in sb_ident.get('objects') or []) else 'clear'
            ),
            'detail': (
                '历史历元超时' if sb_ident.get('status') == 'timeout' else (
                    sb_ident.get('error') if sb_ident.get('status') != 'ok' else (
                        f"{sb_ident['objects'][0]['designation']}（{sb_ident['objects'][0]['separation_arcsec']:.1f}″）"
                        if sb_ident.get('objects') and sb_ident['objects'][0]['separation_arcsec'] <= max(tolerance * 3, 15.0)
                        else '未匹配'
                    )
                )
            ),
        },
        {
            'id': 'horizons',
            'name': f'JPL Horizons ({_observer(first_obs)})',
            'status': (
                'match' if best_horizons and best_horizons.get('confirmed') else
                'error' if failed_horizons else
                'clear' if horizons_entries else 'skipped'
            ),
            'detail': horizon_detail,
        },
    ]

    return {
        'provider': 'DeepMultiSource',
        'observer': _observer(first_obs),
        'checked_at': datetime.now(timezone.utc).isoformat(),
        'tolerance_arcsec': tolerance,
        'status': status,
        'label': label,
        'summary': summary,
        'matched_object': matched_object,
        'max_residual_arcsec': max_res,
        'rms_residual_arcsec': rms_res,
        'sources_summary': sources_summary,
        'kinematics': kinematics,
        'skybot': skybot,
        'mpc_mpchecker': mpchecker,
        'jpl_sb_ident': sb_ident,
        'jpl_horizons': horizons_entries,
        'jpl_sbdb': sbdb,
    }


def _linkage_night_status(report, tolerance, *, require_sb_ident=False):
    """Classify even a singleton by position. Identity requires agreement across nights."""
    sky = report['skybot']
    horizons = report['jpl_horizons']
    mp, sb = report['mpc_mpchecker'], report['jpl_sb_ident']
    if not sky['frames'] or any(f['status'] != 'ok' for f in sky['frames']):
        return 'query_error', None
    matches = {h['key']: h['designation'] for h in horizons if h.get('all_within_tolerance')}
    if len(matches) > 1:
        return 'inconclusive', None
    if len(matches) == 1 and sky['frames']:
        identity = next(iter(matches))
        nearby = [{_parse_designation(o['name'],o.get('number'))['key'] for o in frame['objects']
                   if o['separation_arcsec'] <= tolerance} for frame in sky['frames']]
        conflicting = any(objects - {identity} for objects in nearby) or any(
            o['separation_arcsec'] <= tolerance and o['key'] != identity
            for result in (mp,sb) if result['status'] in ('ok','partial') for o in result['objects'])
        if conflicting:
            return 'inconclusive', None
        corroborated = all(objects == {identity} for objects in nearby)
        # A positive identity measured independently at every epoch survives an auxiliary outage.
        # In contrast an absent response cannot support a negative catalog identification.
        if corroborated:
            return 'known_match', matches[identity]
    epoch = sky['frames'][0].get('jd_utc')
    historical = epoch is not None and _jd_to_datetime(epoch).date() < datetime.now(timezone.utc).date()
    allow_timeout = not require_sb_ident and not matches and historical and _sb_timeout(sb)
    if mp['status'] != 'ok' or (sb['status'] != 'ok' and not allow_timeout) or any(h['status'] != 'ok' for h in horizons):
        return 'query_error', None
    if len(matches) == 1:
        return 'known_match', next(iter(matches.values()))
    for frame in sky['frames']:
        for obj in frame['objects']:
            if obj['separation_arcsec'] <= min(LOCAL_CONFLICT_CAP_ARCSEC,
                    tolerance + (obj.get('position_error_arcsec') or 0)):
                return 'inconclusive', None
    for result in (mp, sb):
        if any(o['separation_arcsec'] <= tolerance for o in result['objects']):
            return 'inconclusive', None
    if any(h.get('max_residual_arcsec', float('inf')) <= max(10., tolerance +
            (h.get('sigma_ra_3_arcsec') or 0) + (h.get('sigma_dec_3_arcsec') or 0)) for h in horizons):
        return 'inconclusive', None
    return 'unmatched', None


def _station_nights(epochs):
    groups = {}
    for e in epochs:
        if e.get('is_missing_pred') or not e.get('det_id'):
            continue
        night = _jd_to_datetime(e['jd_utc']).date().isoformat()
        key = (night, _observer(e))
        groups.setdefault(key, []).append(dict(frame_id=e['det_id'], jd_utc=e['jd_utc'],
            ra=e['ra_deg'], dec=e['dec_deg'], obs_code=key[1]))
    return groups


def verified_unmatched(epochs, check, *, itf_only=False):
    """Bind a negative receipt to every original measurement and station-night."""
    measured = [e for e in epochs if not e.get('is_missing_pred')]
    if not check or check.get('status') != 'unmatched' or check.get('pending_sources'):
        return False
    if not measured or any(not e.get('det_id') or (itf_only and e.get('source')!='itf') for e in measured):
        return False
    groups = _station_nights(measured)
    records = check.get('nights', [])
    if len({night for night, _ in groups}) < (3 if itf_only else 2) or len(records) != len(groups):
        return False
    for record in records:
        points = groups.pop((record.get('night'),record.get('obs_code')), None)
        data = record.get('evidence') or {}
        if not points or record.get('status') != 'unmatched' or not all(
                k in data for k in ('skybot','mpc_mpchecker','jpl_sb_ident','jpl_horizons')):
            return False
        frames = data['skybot'].get('frames', [])
        keys = ('frame_id','jd_utc','ra','dec','obs_code')
        expected = {tuple(p[k] for k in keys) for p in points}
        actual = {tuple(f.get(k) for k in keys) for f in frames}
        if len(expected) != len(points) or len(frames) != len(points) or actual != expected:
            return False
        # A legacy receipt may predate the check of every local Horizons candidate.
        tol = data.get('tolerance_arcsec',DEFAULT_TOLERANCE_ARCSEC)
        measured_motion = _offset(frames[0],frames[-1])
        neighbors = _collect_horizons_candidates(data['skybot'],data['mpc_mpchecker'],
            data['jpl_sb_ident'],measured_motion,tol,limit=None)
        checked_keys = {h['key'] for h in data['jpl_horizons'] if h['status']=='ok'}
        if any(obj['key'] not in checked_keys for obj in neighbors):
            return False
        if _linkage_night_status(data, tol,
                require_sb_ident=check.get('require_sb_ident',False))[0] != 'unmatched':
            return False
    return True


def deep_verify_linkage(epochs, *, tolerance_arcsec=DEFAULT_TOLERANCE_ARCSEC, cache_dir=None, refresh=False,
                        require_sb_ident=False):
    """Check every measurement. An optional SB-Ident timeout stays visible in the receipt."""
    import sb_partitions
    groups = _station_nights(epochs)
    if len({key[0] for key in groups}) < 2:
        raise ValueError('Cross-night verification needs measured positions on two nights')
    reports = []
    for (night, station), observations in sorted(groups.items()):
        receipt = None
        retry = dict(cross_night=True,reuse_sb_timeout=not require_sb_ident)
        if cache_dir is not None:
            import store
            args = json.dumps([1,tolerance_arcsec,observations],sort_keys=True).encode()
            receipt = cache_dir/(hashlib.sha256(args).hexdigest()+'.json')
            cached = store.read_cached_json(receipt)
            if cached is not None:
                evidence = cached['evidence']
                old_sb = evidence['jpl_sb_ident']
                partitions = receipt.with_suffix('.partitions.json')
                shard_result = sb_partitions.snapshot(partitions) if old_sb['status']!='ok' else None
                since = evidence.get('source_snapshot_at') or evidence.get('checked_at')
                recent = since and datetime.now(timezone.utc)-datetime.fromisoformat(since) < timedelta(days=7)
                if (not refresh and cached.get('all_neighbors_checked') and cached['status'] != 'query_error'
                        and (old_sb['status']=='ok' or (not require_sb_ident and recent and
                             (shard_result is None or shard_result == old_sb)))):
                    reports.append(cached)
                    continue
                prior = dict(evidence) if recent and not refresh else {}
                if shard_result:
                    prior['jpl_sb_ident'] = shard_result
                if require_sb_ident and (old_sb['status']=='timeout' or old_sb.get('partitioned')):
                    prior.setdefault('jpl_sb_ident', old_sb)
                    retry['partition_path'] = partitions
                # Older receipts stored only the eight closest objects from these two services.
                for key, total in [('mpc_mpchecker','total_in_cone'),('jpl_sb_ident','total_in_fov')]:
                    source = prior.get(key) or {}
                    rows = source.get('objects',[])
                    if source.get(total,0)>len(rows) and (not rows or rows[-1]['separation_arcsec']<=120):
                        prior.pop(key,None)
                retry['prior'] = prior
        if cache_dir is not None and not refresh:
            retry["frame_cache"] = cache_dir/"skybot"
        report = deep_verify_track(observations, tolerance_arcsec=tolerance_arcsec, **retry)
        if len(retry.get('prior',{}))>1:
            report['source_snapshot_at'] = retry['prior'].get('source_snapshot_at') or retry['prior'].get('checked_at')
        status, name = _linkage_night_status(report, tolerance_arcsec, require_sb_ident=require_sb_ident)
        record = dict(night=night, obs_code=station, status=status, matched_object=name, evidence=report,
                      all_neighbors_checked=True)
        if receipt is not None:
            warning = store.write_cached_json(receipt,record)
            if warning:
                record['cache_warning'] = warning
        reports.append(record)
    statuses = {r['status'] for r in reports}
    names = {_parse_designation(r['matched_object'])['key'] for r in reports if r['matched_object']}
    if 'query_error' in statuses:
        status = 'query_error'
    elif len(names) > 1:
        status = 'mixed_known'
    elif statuses in ({'known_match'}, {'unmatched'}):
        status = next(iter(statuses))
    else:
        status = 'inconclusive'
    pending, deferred = [], []
    for record in reports:
        sb = record['evidence']['jpl_sb_ident']
        if record['status']=='unmatched' and _sb_timeout(sb):
            deferred.append(dict(night=record['night'],obs_code=record['obs_code'],source='SB-Ident',
                status=sb['status'],completed_partitions=sb.get('completed_partitions'),
                remaining_partitions=sb.get('remaining_partitions')))
        if record['status']!='query_error':
            continue
        data = record['evidence']
        sources = []
        if not data['skybot']['frames'] or any(f['status']!='ok' for f in data['skybot']['frames']):
            sources.append('SkyBoT')
        for key,label in [('mpc_mpchecker','MPChecker'),('jpl_sb_ident','SB-Ident')]:
            if data[key]['status']!='ok':
                sources.append(label)
        if any(h['status']!='ok' for h in data['jpl_horizons']):
            sources.append('Horizons')
        pending.append(dict(night=record['night'],obs_code=record['obs_code'],sources=sources))
    return dict(status=status, checked_at=datetime.now(timezone.utc).isoformat(), nights=reports,pending_sources=pending,
                deferred_sources=deferred,require_sb_ident=require_sb_ident,
                matched_object=reports[0]['matched_object'] if status == 'known_match' else None)
