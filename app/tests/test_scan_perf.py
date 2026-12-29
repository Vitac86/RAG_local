"""Invariants for the batched folder scanner. Uses temporary synthetic XML only."""
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import engine


class ScanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.folder = self.base / 'Документы'
        self.folder.mkdir()
        self.idx = engine.Index(self.base / 'index.db')

    def scan(self, **kw):
        self.idx.start('scan', dict(path=str(self.folder), **kw))
        self.assertTrue(self.idx.mutex.acquire(timeout=12))
        self.idx.mutex.release()
        self.assertNotIn('error', self.idx.job)
        return self.idx.job.copy()

    def hits(self, q):
        return self.idx.search({'q': q})['total']

    def report(self, name, value, count=1):
        p = self.folder / name
        p.write_text('<Root>' + f'<Row Code="{value}"/>' * count + '</Root>', encoding='utf8')
        return p

    def test_multiple_batches_and_metadata_only_recheck(self):
        for j in range(135):
            self.report(f'{j:03}.xml', f'test-{j}')
        (self.folder / 'two.bin').write_bytes(b'\x00\x01\x02')
        (self.folder / '~$draft.xml').write_bytes(b'<Row Code="ignored"/>')
        (self.folder / '.git').mkdir()
        self.report('.git/hidden.xml', 'hidden')
        first = self.scan()
        self.assertEqual((first['phase'], first['active_root']), ('read', self.idx.status()['roots'][0]['id']))
        for key in ('total', 'changed', 'done', 'committed', 'discovered'):
            self.assertEqual(first[key], 136, key)
        self.assertEqual(first['records'], 135)
        self.assertEqual(self.hits(''), 135)
        self.assertEqual(self.hits('Code=test-7'), 1)
        with patch.object(engine, 'iter_file', side_effect=AssertionError('reopened unchanged file')) as reader:
            again = self.scan()
        reader.assert_not_called()
        self.assertEqual((again['changed'], again['done'], again['records']), (0, 136, 0))
        self.assertEqual(self.scan(force=True)['changed'], 136)
        self.assertEqual(self.hits('test-'), 135)

    def test_cancel_during_one_file_keeps_prior_files_and_restores_old_snapshot(self):
        self.report('a.xml', 'first')
        self.report('b.xml', 'second')
        self.report('c.xml', 'old')
        removed = self.report('d.xml', 'previous')
        self.scan()
        old_id = self.idx.search({'q': 'Code=old'})['hits'][0]['id']
        with self.idx.db() as c:
            c.execute('INSERT INTO vec(id,data) VALUES(?,?)', (old_id,b'1234'))
        self.report('a.xml', 'ready-A')
        self.report('b.xml', 'ready-B')
        self.report('c.xml', 'interrupted', 1201)
        removed.unlink()
        check = self.idx.check
        early = []

        def interrupt():
            if self.idx.job.get('records', 0) >= 502:
                early.append((self.idx.job['committed'], self.hits('Code=ready-A')))
                self.idx.cancel.set()
            check()

        with patch.object(self.idx, 'check', interrupt):
            result = self.scan()
        self.assertEqual(early, [(1, 1)])
        self.assertIn('Остановлено', result['message'])
        self.assertEqual((result['committed'], result['done'], result['records']), (2, 2, 2))
        self.assertEqual(self.hits('ready-'), 2)
        self.assertEqual(self.hits('Code=old'), 1)
        self.assertEqual(self.hits('Code=previous'), 1)
        self.assertEqual(self.hits('interrupted'), 0)
        self.assertEqual(self.idx.status()['vectors'], 1)
        self.assertTrue(self.idx.status()['roots'][0]['warning'])
        self.assertEqual(self.scan()['errors'], 0)
        self.assertEqual(self.hits('interrupted'), 1201)
        self.assertEqual(self.hits('Code=old'), 0)
        self.assertEqual(self.hits('Code=previous'), 0)
        self.assertEqual(self.idx.status()['vectors'], 0)

    def test_malformed_and_modified_files_do_not_publish_partial_rows(self):
        self.report('a.xml', 'before')
        self.report('b.xml', 'ok')
        target = self.report('c.xml', 'moving', 900)
        self.report('d.xml', 'normal', 129)
        broken = self.report('e.xml', 'malformed', 1400)
        broken.write_bytes(broken.read_bytes()[:-7] + b'</wrong>')
        self.report('f.xml', 'after')
        actual = engine.iter_file

        def changed_in_flight(path):
            yield from actual(path)
            if path == target:
                self.report('c.xml', 'new')

        with patch.object(engine, 'iter_file', changed_in_flight):
            result = self.scan()
        self.assertEqual((result['errors'], result['records']), (2, 132))
        self.assertEqual(self.hits('moving'), 0)
        self.assertEqual(self.hits('malformed'), 0)
        self.assertEqual(self.hits('Code=normal'), 129)
        self.assertEqual(self.hits('Code=after'), 1)
        self.assertEqual(self.scan()['errors'], 1)
        self.assertEqual(self.hits('Code=new'), 1)

    def test_missing_subdirectory_preserves_previously_indexed_files(self):
        locked = self.folder / 'locked'
        locked.mkdir()
        self.report('locked/test.xml', 'preserve')
        self.scan()
        actual = os.scandir

        def blocked(path):
            if path == locked:
                raise PermissionError('synthetic unavailable directory')
            return actual(path)

        self.report('new.xml', 'added')
        with patch.object(os, 'scandir', blocked):
            result = self.scan()
        self.assertEqual(result['errors'], 1)
        self.assertEqual(self.hits('Code=preserve'), 1)
        self.assertEqual(self.hits('Code=added'), 1)
        self.assertTrue(self.idx.status()['roots'][0]['warning'])

    def test_no_traversal_through_links(self):
        outside = self.base / 'unrelated'
        outside.mkdir()
        private = outside / 'report.xml'
        private.write_bytes(b'<Row Code="private"/>')
        try:
            (self.folder / 'link.xml').symlink_to(private)
            (self.folder / 'nested').symlink_to(outside, target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest('Creating local symbolic links is unavailable')
        self.report('ok.xml', 'visible')
        result = self.scan()
        self.assertEqual((result['errors'], result['discovered']), (0, 1))
        self.assertEqual(self.hits('private'), 0)
        self.assertEqual(self.hits('visible'), 1)


if __name__ == '__main__':
    unittest.main()
