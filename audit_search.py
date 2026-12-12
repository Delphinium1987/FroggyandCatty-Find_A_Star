"""Read-only audit of blind review provenance, non-overlapping fields and image retention."""

import json
import math
import sqlite3
from bisect import bisect_right
from collections import Counter
from contextlib import closing
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlsplit

import ledger
import review
import store


def _snapshot(name):
    path = store.DATA / 'search-ledger.sqlite3'
    if not path.is_file():
        raise ValueError('Search ledger does not exist')
    with closing(sqlite3.connect(path.resolve().as_uri() + '?mode=ro', uri=True, timeout=30)) as db:
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA query_only=ON')
        db.execute('BEGIN')
        counts = dict(db.execute('SELECT status,count(*) FROM searches WHERE campaign=? GROUP BY status', (name,)))
        rows = [dict(r) for r in db.execute("SELECT * FROM searches WHERE campaign=? AND status='reviewed' "
                                            'ORDER BY tile_index,gid', (name,))]
        fields = [dict(r) for r in db.execute('SELECT gid,campaign,ra,dec,size,radius_deg,status FROM searches '
                                              "WHERE status <> 'unusable' ORDER BY dec,gid")]
        sources = {}
        for gid, filename, band, mjd in db.execute('SELECT e.gid,e.name,e.band,e.mjd FROM exposures e '
                "JOIN searches s ON e.gid=s.gid WHERE s.campaign=? AND s.status='reviewed'", (name,)):
            sources.setdefault(gid, set()).add((filename, band, mjd))
        votes = {}
        pending_groups = pending_tracks = 0
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='review_queue' AND type='table'").fetchone():
            pending_groups, pending_tracks = db.execute("""SELECT count(*),coalesce(sum(q.tracks),0)
                FROM review_queue q JOIN searches s USING(gid) WHERE s.campaign=? AND s.status='ready'""", (name,)).fetchone()
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='matrix_votes' AND type='table'").fetchone():
            for v in db.execute("SELECT v.* FROM matrix_votes v JOIN searches s ON s.gid=v.gid WHERE s.campaign=?",(name,)):
                votes.setdefault(v["gid"],[]).append(dict(v))
    return counts, rows, fields, sources, votes, pending_groups, pending_tracks


def _overlaps(fields, reviewed):
    # A declination difference greater than the sum of both radii excludes a pair at any RA.
    # Calculate radii from the cutout sizes, independently of the saved radius_deg field.
    declinations = [f['dec'] for f in fields]
    radii = [ledger._radius(f['size']) for f in fields]
    largest = max(radii, default=0)
    within = against_other = 0
    examples = []
    for i, a in enumerate(fields):
        last = bisect_right(declinations, a['dec'] + radii[i] + largest, i + 1)
        for j in range(i + 1, last):
            b = fields[j]
            if a['gid'] not in reviewed and b['gid'] not in reviewed:
                continue
            distance = ledger._distance(a['ra'], a['dec'], b['ra'], b['dec'])
            if distance <= radii[i] + radii[j]:
                if a['gid'] in reviewed and b['gid'] in reviewed:
                    within += 1
                else:
                    against_other += 1
                if len(examples) < 30:
                    examples.append({'a': a['gid'], 'b': b['gid'], 'separation_arcsec': distance * 3600})
    return {'count': within + against_other, 'within_reviewed': within,
            'with_other_registered_fields': against_other, 'checked_fields': len(fields), 'examples': examples}


def _unix_utc(value):
    epoch = datetime.fromisoformat(value)
    if epoch.utcoffset() is None or epoch.utcoffset().total_seconds() != 0:
        raise ValueError('Explicit UTC required')
    return epoch.timestamp()


def _check_frame(frame, row, sources):
    name = frame['filename']
    if ((name.rsplit('/', 1)[-1], frame['filter'], frame['mjd']) not in sources or not name.endswith('.fits')):
        raise ValueError('FITS archive exposure differs from reservation')
    query = urlsplit(frame['source_url'])
    params = parse_qs(query.query)
    if (query.scheme != 'https' or query.hostname != 'ps1images.stsci.edu' or params.get('red') != [name]
            or int(params['size'][0]) != row['size'] or float(params['ra'][0]) != row['ra']
            or float(params['dec'][0]) != row['dec'] or params.get('format') != ['fits']):
        raise ValueError('FITS cutout URL differs from recorded field')
    store.identifier(frame['id'])


def _audit_group(row, sources, states, votes):
    gid = row['gid']
    reasons = []
    try:
        frames, provenance = json.loads(row['actual_frames']), json.loads(row['review'])
    except (TypeError, ValueError) as exc:
        frames, provenance = [], {}
        reasons.append(f'Invalid ledger evidence JSON: {exc}')
    if not isinstance(frames, list) or not all(isinstance(f, dict) for f in frames):
        frames = []
        reasons.append('Malformed actual exposure list')
    if not isinstance(provenance, dict):
        provenance = {}
    ids = {f.get('id') for f in frames}
    epochs = {f.get('jd_utc') for f in frames}
    names = {f.get('filename') for f in frames}
    if len(frames) < 3 or any(None in values or len(values) != len(frames) for values in (ids, names, epochs)):
        reasons.append('Independent exposures, frame IDs or UTC epochs missing')
    utc_valid = len(frames) >= 3 and None not in epochs and len(epochs) == len(frames)
    for frame in frames:
        try:
            epoch = _unix_utc(frame['utc'])
            if not math.isfinite(frame['jd_utc']) or abs((frame['jd_utc'] - 2440587.5) * 86400 - epoch) > .01:
                raise ValueError('UTC midpoint and JD disagree')
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            utc_valid = False
            reasons.append(f"{frame.get('id')}: invalid UTC midpoint: {exc}")
        try:
            _check_frame(frame, row, sources)
        except (KeyError, TypeError, ValueError, OverflowError) as exc:
            reasons.append(f"{frame.get('id')}: {exc}")
    stage = provenance.get("stage","legacy_visual")
    valid_model = provenance.get("model") in review.ALLOWED_MODELS
    if stage == "program_only":
        valid_model = provenance.get("model") is None
    elif stage == "matrix":
        valid_model = provenance.get("model") == review.MODEL
    if (row['role'] != 'search' or row['tile_index'] is None or not provenance.get('id') or
            not provenance.get('at') or not provenance.get('method') or not valid_model):
        reasons.append('Blind search tile or Codex review provenance missing')
    group = {}
    files = missing = 0
    try:
        group = store.group(gid)
        if stage in ("program_only","matrix"):
            screen = group["screening"]
            if screen["id"] != provenance.get("screening_id") or not screen.get("version"):
                reasons.append("Missing matching screening evidence")
            if stage=="program_only" and (screen["tracks"] or group["candidates"]):
                reasons.append("Local-only review with unresolved proposals")
            if stage=="matrix":
                receipts = [v for v in votes if v["screen_id"]==screen["id"] and v["model"]==review.MODEL]
                if (not receipts or {v["track_id"] for v in receipts} != {t["id"] for t in screen["tracks"]}
                        or {v["call_id"] for v in receipts} != set(provenance["matrix_calls"])):
                    reasons.append("Missing Sol matrix receipts")
        if (not group.get('reviewed') or group.get('field_role') != 'search' or group.get('id') != gid
                or any(group[k] != row[k] for k in ('ra','dec','size','night','skycell'))
                or group.get('review') != provenance or not group.get('note', '').strip()
                or len(group['candidates']) != row['candidate_count'] or ledger._actual(group) != frames):
            reasons.append('Ledger snapshot differs from group metadata')
        for f in group['frames']:
            if f.get('width') != row['size'] or f.get('height') != row['size'] or not f.get('wcs'):
                reasons.append('Missing native image dimensions or WCS')
                break
        for candidate in group['candidates']:
            status = candidate.get('status', 'pending')
            check = candidate.get('verification') or {}
            if status != 'pending' and (check.get('status') != status or not check.get('frames')):
                status = 'missing_verification'
            states[status] += 1
    except (OSError, TypeError, KeyError, AttributeError, ValueError) as exc:
        reasons.append(f'Group record unavailable: {exc}')
        if not group and row['candidate_count']:
            states['missing_verification'] += row['candidate_count']
    kept = set(group.get("retention",{}).get("kept_frames",[]))
    for fid in ids:
        if not isinstance(fid, str) or not store.SAFE_ID.fullmatch(fid):
            continue
        for ext in ('.fits', '.png'):
            p = store.directory(gid) / (fid + ext)
            if "retention" in group and p.is_file() != (fid in kept):
                reasons.append(f"{fid}: retention record differs from disk")
            if p.is_file():
                files += 1
            else:
                missing += 1
    if files and missing:
        retention = 'candidate_frames' if group.get("retention") else 'partial'
    elif files:
        retention = 'retained'
    elif group.get('released'):
        retention = 'released'
    else:
        retention = 'missing_on_disk'
    item = {k: row[k] for k in ('gid','tile_index','ra','dec','size','skycell','night')}
    rejected = sum((c.get("follow_up") or {}).get("status") == "rejected_artifact"
                   and c.get("status") in ("unmatched", "ambiguous", "inconclusive")
                   for c in group.get("candidates", []))
    item.update(review=provenance, retention=retention, independent_utc=utc_valid, rejected_artifacts=rejected,
                frames=[{k: f.get(k) for k in ('id','filename','filter','utc','jd_utc')}
                                                              for f in frames])
    return item, reasons, files, missing


def audit(name='blind-1000', *, details=False):
    """Snapshot the SQLite ledger without opening its write-capable application class."""
    store.identifier(name)
    progress_path = store.DATA / 'campaigns' / name / 'progress.json'
    progress = store.read_json(progress_path) if progress_path.is_file() else {}
    target = progress.get('target')
    counts, rows, fields, sources, votes, pending_groups, pending_tracks = _snapshot(name)
    if not counts and not progress:
        raise ValueError(f'Unknown search campaign: {name}')
    reviewed = {row['gid'] for row in rows}
    overlaps = _overlaps(fields, reviewed)
    tiles = {r['tile_index'] for r in rows if r['tile_index'] is not None}
    states, retention, models = Counter(), Counter(), Counter()
    missing_evidence, evidence, review_ids = {}, [], set()
    exposures = retained_files = absent_files = independent_utc_groups = rejected_artifacts = 0
    methods, calls = Counter(), set()
    for row in rows:
        item, reasons, present, absent = _audit_group(row, sources.get(row['gid'], set()), states, votes.get(row['gid'],[]))
        rid = item['review'].get('id')
        if rid in review_ids:
            reasons.append('Duplicate visual-review ID')
        review_ids.add(rid)
        if reasons:
            missing_evidence[row['gid']] = reasons
        if item['review'].get('model'):
            models[item['review']['model']] += 1
        methods[item['review'].get('stage','legacy_visual')] += 1
        calls.update(item['review'].get("matrix_calls",[]))
        retention[item['retention']] += 1
        independent_utc_groups += item['independent_utc']
        exposures += len(item['frames'])
        rejected_artifacts += item['rejected_artifacts']
        retained_files += present
        absent_files += absent
        if details:
            evidence.append(item)
    used, image_bytes = store.inventory()
    proven = not missing_evidence and overlaps['count'] == 0 and len(tiles) == len(rows)
    unresolved = sum(states[k] for k in ('pending', 'query_error', 'missing_verification'))
    result = {'campaign': name, 'audited_at': datetime.now(timezone.utc).isoformat(), 'target': target,
              'count': len(rows), 'completed': bool(target and len(rows) == target and proven), 'ledger_states': counts,
              'distinct_tiles': len(tiles), 'overlapping_footprints': overlaps, 'observed_exposures': exposures,
              'groups_with_independent_utc': independent_utc_groups,
              'provenance_models': dict(models), 'stages':dict(methods),'matrix_calls':len(calls),
              'missing_evidence_count': len(missing_evidence),
              'missing_evidence': missing_evidence, 'candidate_status': dict(states), 'candidates': sum(states.values()),
              'unresolved_verification': unresolved,
              'rejected_after_image_follow_up': rejected_artifacts,
              'unidentified_candidates': sum(states[k] for k in ('unmatched', 'ambiguous', 'inconclusive')) - rejected_artifacts,
              'retention': dict(retention),
              'retained_files': retained_files, 'absent_files': absent_files,
              'storage': {'total_files': used, 'bytes': image_bytes, 'limit_bytes': store.LIMIT_BYTES,
                          'within_limit': image_bytes <= store.LIMIT_BYTES}}
    if details:
        result['groups'] = evidence
    if progress.get("mode") == "screen":
        result.update(screened_or_previously_reviewed=len(rows) + pending_groups,
                      awaiting_sol_groups=pending_groups, awaiting_sol_tracks=pending_tracks,
                      screening_target_reached=len(rows) + pending_groups == target)
    return result
