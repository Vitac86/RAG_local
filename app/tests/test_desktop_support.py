"""Проверки без окна, сети и реальных пользовательских документов."""
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import desktop_support as support
from engine import Index


class DesktopSupportTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name).resolve()
        self.docs = self.folder / 'Отчёты'
        self.docs.mkdir()
        self.doc = self.docs / 'Биржа,декабрь.csv'
        self.doc.write_text('Код;Валюта\n001;RUB\n002;EUR', encoding='utf-8')
        self.output = self.folder / 'Выборка.CSV'

    def index(self):
        idx = Index(self.folder / 'data' / 'index.db')
        idx.start('scan', {'path': str(self.docs)})
        self.assertTrue(idx.mutex.acquire(timeout=10))
        idx.mutex.release()
        self.assertNotIn('error', idx.job)
        self.assertEqual(idx.job['errors'], 0)
        return idx

    def test_paths_and_legacy_lock(self):
        base = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share')
        self.assertEqual(support.DATA, base / 'LocalRAG')
        self.assertTrue((support.HOME / 'Demo').is_dir())
        folder = self.folder / 'index'
        # Проверяем совместимость с блокировкой версии 1.0 в отдельном процессе.
        old = """
import os, sys
with open(sys.argv[1], 'a+b') as lock:
    lock.seek(0)
    try:
        if os.name == 'nt':
            import msvcrt
            msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        sys.exit(3)
"""
        cmd = [sys.executable, '-B', '-c', old, str(folder / 'session.lock')]
        with support.exclusive(folder):
            self.assertEqual(subprocess.run(cmd, timeout=15).returncode, 3)
            with self.assertRaisesRegex(RuntimeError, 'уже открыт'):
                with support.exclusive(folder):
                    self.fail('Допущен повторный запуск.')
        self.assertEqual(subprocess.run(cmd, timeout=15).returncode, 0)
        with self.assertRaisesRegex(OSError, 'Тест'):
            with support.exclusive(folder):
                raise OSError('Тест')
        with support.exclusive(folder):
            pass

    def test_csv_stream_and_replacement(self):
        idx = self.index()
        self.output.write_bytes(b'old')
        params = {'q': 'Валюта=RUB'}
        expected = b''.join(idx.export(params))
        support.save_csv(idx, params, self.output)
        self.assertEqual(self.output.read_bytes(), expected)
        self.assertIn(b'001', expected)
        self.assertNotIn(b'002', expected)
        self.assertFalse(list(self.folder.glob('.folio-*')))
        new = self.docs / 'Новая выгрузка.csv'
        support.save_csv(idx, params, new)
        self.assertEqual(new.read_bytes(), expected)

    def test_export_failure_leaves_no_partial_files(self):
        idx = self.index()
        self.output.write_bytes(b'old')

        def broken(params):
            yield b'partial'
            raise OSError('нет места')

        with patch.object(idx, 'export', broken):
            with self.assertRaisesRegex(OSError, 'нет места'):
                support.save_csv(idx, {}, self.output)
        with patch.object(support.os, 'replace', side_effect=PermissionError('занято')):
            with self.assertRaisesRegex(PermissionError, 'занято'):
                support.save_csv(idx, {}, self.output)
        self.assertEqual(self.output.read_bytes(), b'old')
        self.assertFalse(list(self.folder.glob('.folio-*')))

    def test_protects_source_database_and_application(self):
        idx = self.index()
        pending = self.docs / 'Подпапка' / 'Новый.csv'
        pending.parent.mkdir()
        pending.write_bytes(b'new')
        program = self.folder / 'program'
        program.mkdir()
        asset = program / 'Справочник.csv'
        asset.write_bytes(b'reference')
        with patch.object(support, 'HOME', program):
            for path in (self.doc, pending, asset, idx.path, program / 'Folio.pyw'):
                with self.subTest(name=path.name):
                    before = path.read_bytes() if path.exists() else None
                    with self.assertRaises(ValueError):
                        support.save_csv(idx, {}, path)
                    self.assertEqual(before, path.read_bytes() if path.exists() else None)
        self.assertEqual(idx.search({})['total'], 2)

    def test_protects_aliases(self):
        idx = self.index()
        original = self.doc.read_bytes()
        alias = self.folder / 'Псевдоним'
        try:
            alias.symlink_to(self.docs, target_is_directory=True)
            self.output.symlink_to(self.doc)
        except OSError:
            self.skipTest('Нет разрешения на создание символических ссылок.')
        for path in (alias / self.doc.name, self.output):
            with self.assertRaises(ValueError):
                support.save_csv(idx, {}, path)
        self.assertTrue(self.output.is_symlink())
        self.assertEqual(self.doc.read_bytes(), original)

    def test_reveal_does_not_execute_document(self):
        with patch.object(support.subprocess, 'Popen') as launch:
            with patch.object(support.sys, 'platform', 'win32'):
                support.reveal(self.doc)
                command = launch.call_args.args[0]
                self.assertIn(f'/select,"{self.doc}"', command)
                self.assertTrue(launch.call_args.kwargs['executable'].endswith('explorer.exe'))
                self.assertFalse(launch.call_args.kwargs['shell'])
            with patch.object(support.sys, 'platform', 'linux'):
                support.reveal(self.doc)
                self.assertEqual(launch.call_args.args[0], ['xdg-open', str(self.docs)])
            with self.assertRaises(ValueError):
                support.reveal(self.output)
            self.assertEqual(launch.call_count, 2)

    def test_chat_and_embedding_selection(self):
        candidates = ['qwen3.5:9b', 'qwen3:4b', 'gemma3:4b', 'nomic-embed-text:latest']
        self.assertEqual(support.suggest_models(candidates), ('qwen3:4b', 'nomic-embed-text:latest'))
        candidates.extend(['qwen3.5:4b', 'qwen3-embedding:4b', 'bge-m3:latest'])
        for collection in (candidates, list(reversed(candidates))):
            self.assertEqual(support.suggest_models(collection), ('qwen3.5:4b', 'bge-m3:latest'))
        unknown = ['qwen3.5:4b-cloud', 'CLOUD/bge-m3:latest', 'remote/qwen3:4b',
                   'https://example.invalid/qwen3:4b', 'other:latest', 'qwen3-reranker']
        self.assertEqual(support.suggest_models(unknown), ('', ''))
        self.assertEqual(support.suggest_models(['BAAI/bge-m3']), ('', 'BAAI/bge-m3'))
        self.assertEqual(support.suggest_models(['Qwen3:4b']), ('Qwen3:4b', ''))
        self.assertEqual(support.suggest_models([]), ('', ''))


if __name__ == '__main__':
    unittest.main()
