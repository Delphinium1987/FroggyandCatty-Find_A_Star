"""Offline checks for the photo budget and resumable survey, using isolated temporary files."""

import sys
import os
import tempfile
import threading
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import store
import survey


class EmptyFrameError(ValueError):
    pass


def sequence(key):
    return {'id': key, 'ra': 115.0, 'dec': -8.0, 'night': '2012-01-02', 'skycell': '1234.001',
            'frames': [{'filename': f'{key}-{i}', 'shortname': f'{key}-{i}'} for i in range(3)]}


class StorageTests(unittest.TestCase):
    @unittest.skipUnless(os.name == "nt", "Windows directory sharing")
    def test_group_commit_retries_transient_staging_directory_access_denied(self):
        replace = os.replace
        commits = []
        def briefly_busy(src, dst):
            if Path(src).name == ".pending":
                commits.append(1)
                if len(commits) == 1:
                    exc = PermissionError("temporary Windows directory lock")
                    exc.winerror = 5
                    raise exc
            replace(src,dst)
        with patch.object(os,"replace", side_effect=briefly_busy):
            group = store.acquire(sequence("concurrent-staging"),64)
        self.assertEqual(len(commits),2)
        self.assertEqual(self.archive.fetch_frame.call_count,3)
        self.assertEqual(len(store.group(group["id"])["frames"]),3)

    @unittest.skipUnless(os.name == "nt", "Windows file sharing")
    def test_temporarily_open_manifest_recovers_without_losing_old_data(self):
        path = self.data / "progress.json"
        store.atomic_json(path, {"completed": 17})
        replace = os.replace
        attempts = []

        def replace_after_reader_closes(src, dest):
            attempts.append(1)
            if len(attempts) == 1:
                self.assertEqual(store.read_json(dest)["completed"], 17)
                error = PermissionError("sharing violation")
                error.winerror = 32
                raise error
            replace(src, dest)

        with patch.object(os, "replace", side_effect=replace_after_reader_closes):
            store.atomic_json(path, {"completed": 18})
        self.assertEqual(store.read_json(path)["completed"], 18)
        self.assertEqual(len(attempts), 2)

    def setUp(self):
        scratch = self.enterContext(tempfile.TemporaryDirectory())
        self.data = Path(scratch) / 'data'
        self.enterContext(patch.object(store, 'DATA', self.data))
        self.archive = SimpleNamespace(fetch_frame=Mock(return_value=(b'fits', {})),
                                       preview_png=Mock(return_value=b'png'), EmptyFrameError=EmptyFrameError)
        self.enterContext(patch.dict(sys.modules, archive=self.archive))

    def test_exact_byte_limit_includes_all_previews_and_staging_without_a_file_count_cap(self):
        self.assertEqual(store.LIMIT_BYTES, 50_000_000_000)
        existing = self.data / 'groups' / 'previous'
        existing.mkdir(parents=True)
        for i in range(251):
            for extension in ('.fits', '.png'):
                (existing / f'{i}{extension}').write_bytes(b'x')
        counts = []
        write_bytes = Path.write_bytes

        def count_during_write(path, data):
            size = write_bytes(path, data)
            counts.append(store.inventory()[1])
            return size

        with patch.object(store, 'LIMIT_BYTES', 523), patch.object(Path, 'write_bytes', count_during_write):
            first = store.acquire(sequence('A'), 64)
        self.assertEqual(counts, [506, 509, 513, 516, 520, 523])
        self.assertEqual(store.acquire(sequence('A'), 64)['id'], first['id'])
        with patch.object(store, 'LIMIT_BYTES', 543), self.assertRaises(store.StorageLimitError):
            store.acquire(sequence('B'), 64)  # One byte short. No part of B can be committed.
        self.assertEqual(store.inventory(), (508, 523))

    def test_overlapping_downloads_cannot_spend_the_last_bytes_twice(self):
        rendezvous = threading.Barrier(2, timeout=5)
        def pause_fetch(group, exposure, size):
            if exposure == group['frames'][0]:
                rendezvous.wait()
            return b'fits', {}
        self.archive.fetch_frame.side_effect = pause_fetch
        with patch.object(store, 'LIMIT_BYTES', 21), ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(store.acquire, sequence(key), 64) for key in ('A', 'B')]
            errors = [job.exception(timeout=10) for job in jobs]
            self.assertEqual(errors.count(None), 1)
            self.assertEqual(sum(isinstance(e, store.StorageLimitError) for e in errors), 1, errors)
            self.assertEqual(store.inventory(), (6, 21))

    def test_interrupted_download_and_orphaned_staging_are_recoverable(self):
        self.archive.fetch_frame.side_effect = [(b'fits', {}), OSError('network interrupted')]
        with self.assertRaisesRegex(OSError, 'network interrupted'):
            store.acquire(sequence('A'), 64)
        self.assertEqual(store.groups(), [])
        self.assertEqual(store.inventory()[0], 0)
        staging = self.data / 'groups' / '.pending'
        staging.mkdir(parents=True)
        (staging / 'f01.fits').write_bytes(b'interrupted process')
        self.archive.fetch_frame.side_effect = None
        with patch.object(store, 'LIMIT_BYTES', 21):
            store.acquire(sequence('A'), 64)
        self.assertEqual(store.inventory()[0], 6)
        self.assertFalse(staging.exists())

    def test_partial_disk_write_is_rolled_back(self):
        write = Path.write_bytes
        def interrupted(path, content):
            if path.name == 'f02.fits':
                write(path, content[:2])
                raise OSError('disk write interrupted')
            return write(path, content)
        with patch.object(Path, 'write_bytes', interrupted), self.assertRaisesRegex(OSError, 'disk write interrupted'):
            store.acquire(sequence('A'), 64)
        self.assertEqual(store.inventory(), (0, 0))
        self.assertEqual(store.groups(), [])
        store.acquire(sequence('A'), 64)
        self.assertEqual(store.inventory(), (6, 21))

    def test_release_retry_and_reacquisition_preserve_reviews(self):
        group = store.acquire(sequence('A'), 64)
        history = [{'note': 'first pass', 'candidates': []}]
        group.update(reviewed=True, candidates=[{'id': 'C01'}], note='second pass',
                     review={'model': 'gpt-6.2-astra'}, history=history)
        store.save_group(group)
        unlink = Path.unlink
        def interrupted(path, *args, **kwargs):
            if path.name == 'f02.png':
                raise PermissionError('busy')
            return unlink(path, *args, **kwargs)
        with patch.object(Path, 'unlink', interrupted), self.assertRaises(PermissionError):
            store.release(group['id'])
        self.assertTrue(store.group(group['id'])['released'])
        self.assertEqual(store.release(group['id'])['used'], 0)
        restored = store.acquire(sequence('A'), 64)
        for key in ('created', 'review', 'history', 'candidates', 'note'):
            self.assertEqual(group[key], restored.get(key), key)
        self.assertFalse(restored['released'])
        self.assertEqual(store.inventory()[0], 6)

    def test_empty_exposure_in_four_frame_group_preserves_frame_numbers(self):
        four = sequence('four')
        four['frames'].append({'filename': 'four-3', 'shortname': 'four-3'})
        self.archive.fetch_frame.side_effect = [(b'fits', {}), EmptyFrameError('chip gap'),
                                               (b'fits', {}), (b'fits', {})]
        group = store.acquire(four, 64)
        self.assertEqual([f['id'] for f in group['frames']], ['f01', 'f03', 'f04'])
        self.assertEqual(group['omitted'][0]['exposure'], 'four-1')
        self.assertEqual(store.inventory()[0], 6)
        store.release(group['id'])
        self.archive.fetch_frame.side_effect = None
        with self.assertRaisesRegex(ValueError, 'exposures differ'):
            store.acquire(four, 64)
        self.assertTrue(store.group(group['id'])['released'])
        self.assertEqual(store.inventory()[0], 0)

    def plan(self, tiles):
        name = 'grid'
        args = SimpleNamespace(name=name, ra=359.99, dec=0, rows=1, cols=tiles, step=4,
                               filters='grizy', frames=3, size=64, hours=3, start=None, end=None)
        survey.create_plan(args)
        return survey.plan_file(name)

    def test_plan_preserves_empty_tiles_transient_errors_and_queued_sequences(self):
        path = self.plan(3)
        tiles = store.read_json(path)['tiles']
        self.assertTrue(tiles[0][0] > 359 and tiles[-1][0] < 1)
        with patch.object(survey, 'discover', side_effect=[[], OSError('offline'),
                          [sequence('empty'), sequence('B')], []]) as discover:
            first = survey.advance('grid', 1)
            self.assertEqual(first['tiles_scanned_total'], 1)
            self.assertFalse(first['finished'])
            with self.assertRaisesRegex(OSError, 'offline'):
                survey.advance('grid', 1)
            self.assertEqual(store.read_json(path)['cursor'], 1)
            self.archive.fetch_frame.side_effect = [EmptyFrameError('chip gap'), OSError('retry')]
            with self.assertRaisesRegex(OSError, 'retry'):
                survey.advance('grid', 1)
            saved = store.read_json(path)
            self.assertEqual(saved['cursor'], 2)
            self.assertEqual([s['id'] for s in saved['queue']], ['B'])
            self.assertEqual(len(saved['skipped']), 2)
            self.assertEqual(saved['completed'], [])
            self.assertEqual(store.inventory()[0], 0)
            self.archive.fetch_frame.side_effect = None
            group_id = survey.advance('grid', 1)['group']['id']
            self.assertEqual(discover.call_count, 3)
            self.assertTrue(survey.advance('grid', 1)['finished'])
            self.assertEqual(store.read_json(path)['completed'], [group_id])

    def test_plan_replays_after_group_commit_without_redownloading(self):
        path = self.plan(1)
        save = store.atomic_json
        def interrupted(file, value):
            if file == path and value['completed']:
                raise OSError('interrupted before plan commit')
            save(file, value)
        with patch.object(survey, 'discover', return_value=[sequence('A')]), patch.object(store, 'atomic_json', interrupted):
            with self.assertRaisesRegex(OSError, 'plan commit'):
                survey.advance('grid', 1)
        self.assertEqual(store.inventory()[0], 6)
        self.assertEqual(store.read_json(path)['completed'], [])
        group_id = survey.advance('grid', 1)['group']['id']
        self.assertEqual(self.archive.fetch_frame.call_count, 3)
        self.assertEqual(store.read_json(path)['completed'], [group_id])
        self.assertTrue(survey.advance('grid', 1)['finished'])

    def test_full_plan_resumes_after_releasing_disk_space(self):
        path = self.plan(1)
        with patch.object(store, 'LIMIT_BYTES', 21), patch.object(survey, 'discover', return_value=[sequence('B')]):
            previous = store.acquire(sequence('A'), 64)
            with self.assertRaisesRegex(ValueError, 'limit'):
                survey.advance('grid', 1)
            saved = store.read_json(path)
            self.assertEqual(saved['cursor'], 1)
            self.assertEqual([s['id'] for s in saved['queue']], ['B'])
            store.release(previous['id'])
            group_id = survey.advance('grid', 1)['group']['id']
            self.assertEqual(store.read_json(path)['completed'], [group_id])
            self.assertEqual(store.inventory()[0], 6)

    def test_reclaim_only_releases_completed_inactive_empty_searches_supplied_by_caller(self):
        all_ids = []
        group_by_tag = {}
        for tag in ('control', 'candidate', 'historic', 'unreviewed', 'active', 'partial', 'outsider', 'eligible'):
            item = store.acquire(sequence(tag), 64, field_role='control' if tag == 'control' else 'search')
            if tag != 'unreviewed':
                item.update(reviewed=True, review={'model': 'gpt-6.2-astra'}, note='visual evidence')
            if tag == 'candidate':
                item['candidates'] = [{'id': 'C01'}]
            if tag == 'historic':
                item['history'] = [{'candidates': [{'id': 'C02'}]}]
            if tag == 'partial':
                (store.directory(item['id']) / 'f01.png').unlink()
            store.save_group(item)
            group_by_tag[tag] = item
            if tag != 'outsider':
                all_ids.append(item['id'])
        eligible_id = group_by_tag['eligible']['id']
        before = store.inventory()
        # With enough free space there is no reclamation.
        store.acquire(sequence('room'), 64, reclaim_from=all_ids)
        self.assertFalse(store.group(eligible_id)['released'])
        limit = before[1] + 21
        with store.hold_images(group_by_tag['active']['id']), patch.object(store, 'LIMIT_BYTES', limit):
            # Preflight needs two groups. One eligible group must be left intact when insufficient.
            with patch.object(self.archive, 'preview_png', return_value=b'x' * 10), self.assertRaises(store.StorageLimitError):
                store.acquire(sequence('too-large'), 64, reclaim_from=all_ids)
            self.assertFalse(store.group(eligible_id)['released'])
            store.acquire(sequence('new'), 64, reclaim_from=all_ids)
        self.assertEqual(store.inventory()[1], limit)
        archived = store.group(eligible_id)
        self.assertTrue(archived['released'])
        self.assertEqual(archived['review'], group_by_tag['eligible']['review'])
        self.assertEqual(archived['releases'][-1]['reason'], 'campaign storage quota')
        for tag, item in group_by_tag.items():
            if tag != 'eligible':
                self.assertFalse(store.group(item['id'])['released'], tag)


if __name__ == '__main__':
    unittest.main()
