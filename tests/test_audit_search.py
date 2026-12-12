"""Audit confirmed, incomplete, overlapping, released and externally removed evidence."""

import json
import tempfile
import unittest
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from urllib.parse import urlencode

import audit_search
import ledger
import store


class AuditTests(unittest.TestCase):
    def setUp(self):
        self.data = Path(self.enterContext(tempfile.TemporaryDirectory())) / 'data'
        self.enterContext(patch.object(store, 'DATA', self.data))
        self.db = ledger.Ledger()
        self.addCleanup(self.db.close)
        store.atomic_json(self.data / 'campaigns' / 'trial' / 'progress.json', {'target': 1})

    def create_group(self, ra=0.005, campaign='trial', candidates=None):
        size = 128
        frames = []
        for index in range(3):
            d = datetime(2013, 1, 1, 0, index * 10, tzinfo=timezone.utc)
            jd = d.timestamp()/86400 + 2440587.5
            name = f'/cell/{campaign}-observation-{index}.fits'
            url = 'https://ps1images.stsci.edu/cgi-bin/fitscut.cgi?' + urlencode(
                {'red': name, 'ra': ra, 'dec': 0, 'size': size, 'format': 'fits'})
            frames.append({'id': f'f0{index+1}', 'filename': name, 'filter': 'g', 'mjd': jd-2400000.5,
                           'utc': d.isoformat(), 'jd_utc': jd, 'source_url': url,
                           'width': size, 'height': size, 'wcs': {'CTYPE1': 'RA---TAN'}})
        seq = {'ra': ra, 'dec': 0, 'skycell': '0000.000', 'night': '2013-01-01', 'frames': frames}
        gid = self.db.claim(campaign, 0, seq, size)
        group = {**seq, 'size': size, 'id': gid, 'released': False, 'reviewed': True,
                 'review': {'id': 'proof-' + gid, 'model': 'gpt-6.2-astra', 'method': 'codex exec --image',
                            'at': store.now()}, 'field_role': 'search', 'note':'visual review', 'candidates': candidates or []}
        store.save_group(group)
        for f in group['frames']:
            for ext in ('.png','.fits'):
                (store.directory(gid) / (f['id'] + ext)).write_bytes(b'archive')
        self.db.finish(gid, group)
        return group

    def test_ledger_proof_survives_missing_and_released_images(self):
        g = self.create_group()
        initial = audit_search.audit('trial', details=True)
        self.assertTrue(initial['completed'])
        self.assertEqual(initial['retention'], {'retained': 1})
        self.assertEqual(initial['groups_with_independent_utc'], 1)
        self.assertEqual(initial['groups'][0]['frames'][0]['filename'], g['frames'][0]['filename'])
        (store.directory(g['id']) / 'f01.png').unlink()
        partial = audit_search.audit('trial')
        self.assertTrue(partial['completed'])
        self.assertEqual(partial['retention'], {'partial': 1})
        self.assertEqual(partial['absent_files'], 1)
        for p in store.directory(g['id']).iterdir():
            if p.suffix in ('.png','.fits'):
                p.unlink()
        absent = audit_search.audit('trial')
        self.assertTrue(absent['completed'])
        self.assertEqual(absent['retention'], {'missing_on_disk': 1})
        store.release(g['id'])
        self.assertEqual(audit_search.audit('trial')['retention'], {'released': 1})

    def test_overlap_at_ra_wrap_and_inconsistent_midpoints_fail_proof(self):
        g = self.create_group()
        other = self.create_group(ra=2.0, campaign='prior')
        self.db.conn.execute('UPDATE searches SET ra=? WHERE gid=?', (359.999, other['id']))
        old = self.db.rows('trial','reviewed')[0]['actual_frames']
        old[1]['utc'] = old[0]['utc']
        self.db.conn.execute('UPDATE searches SET actual_frames=? WHERE gid=?', (json.dumps(old), g['id']))
        proof = audit_search.audit('trial')
        self.assertFalse(proof['completed'])
        self.assertEqual(proof['overlapping_footprints']['with_other_registered_fields'], 1)
        self.assertEqual(proof['groups_with_independent_utc'], 0)
        self.assertEqual(proof['missing_evidence_count'], 1)
        self.assertEqual(proof['count'], 1)

    def test_incomplete_online_queries_are_separate_from_completed_reviews(self):
        g = self.create_group(candidates=[{'id':'C01', 'status':'pending'},
                                          {'id':'C02','status':'query_error','verification':{'status':'query_error','frames':[{}]}},
                                          {'id':'C03','status':'unmatched','verification':{'status':'unmatched','frames':[{}]}}])
        result = audit_search.audit('trial')
        self.assertTrue(result['completed'])
        self.assertEqual(result['unresolved_verification'], 2)
        self.assertEqual(result['unidentified_candidates'], 1)
        record = store.directory(g['id']) / 'group.json'
        record.unlink()
        result = audit_search.audit('trial')
        self.assertFalse(result['completed'])
        self.assertEqual(result['unresolved_verification'], 3)
        self.assertFalse(record.exists())

    def test_missing_store_is_never_created_by_audit(self):
        missing = self.data / 'absent'
        with patch.object(store, 'DATA', missing), self.assertRaisesRegex(ValueError, 'ledger does not exist'):
            audit_search.audit('trial')
        self.assertFalse(missing.exists())

    def test_local_screen_requires_evidence_and_is_not_counted_as_a_sol_call(self):
        g = self.create_group()
        g["screening"] = {"id":"screen-1","version":"test","tracks":[]}
        g["review"].update(stage="program_only",screening_id="screen-1",model=None,matrix_calls=[])
        store.save_group(g)
        self.db.finish(g["id"], g)
        store.retain_candidates(g["id"])
        result = audit_search.audit("trial")
        self.assertTrue(result["completed"])
        self.assertEqual(result["stages"], {"program_only":1})
        self.assertEqual(result["matrix_calls"],0)
        self.assertEqual(result["provenance_models"],{})
        g=store.group(g["id"])
        g["screening"]["tracks"]=[{"id":"T001"}]
        store.save_group(g)
        self.assertFalse(audit_search.audit("trial")["completed"])


if __name__ == '__main__':
    unittest.main()
