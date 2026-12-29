"""SQL placement labels and synthetic Ollama requests, without a running server."""
import threading
import unittest
from unittest.mock import patch

import ollama_local as ai


class SqlGpuTests(unittest.TestCase):
    def label(self, *rows, model='qwen3:4b'):
        with patch.object(ai, '_call', return_value={'models': list(rows)}) as request:
            result = ai.sql_placement(model)
            request.assert_called_once_with('/api/ps', timeout=4)
            return result

    def test_split_and_context_for_selected_tag(self):
        unrelated = dict(name='qwen3:8b', size=100, size_vram=100, context_length=4096)
        remote = dict(unrelated, name='qwen3:4b', remote_host='example.invalid')
        selected = dict(model='qwen3:4b', size=6, size_vram=1, context_length=8192)
        self.assertEqual(self.label(None, unrelated, remote, selected),
                         'В памяти · GPU 17% · CPU 83% · 8192 ток.')
        self.assertEqual(self.label(unrelated, remote), 'Модель не загружена')
        # Halfway cases use Go's math.Round on the CPU share (12.5% -> 13%).
        selected.update(size=8, size_vram=7, context_length=4096)
        self.assertEqual(self.label(selected), 'В памяти · GPU 87% · CPU 13% · 4096 ток.')

    def test_single_device_and_optional_context(self):
        row = dict(name='test:latest', size=2048, size_vram=0)
        self.assertEqual(self.label(row, model='test'), 'В памяти · CPU 100%')
        row.update(size_vram=2048, context_length=4096)
        self.assertEqual(self.label(row, model='test'), 'В памяти · GPU 100% · 4096 ток.')
        for ctx in (None, -1, False, 'unexpected metadata', 0):
            with self.subTest(context_length=ctx):
                self.assertEqual(self.label(dict(row, context_length=ctx), model='test'),
                                 'В памяти · GPU 100%')

    def test_unknown_or_unavailable(self):
        for total, gpu in ((None, 12), (0, 0), (100, None), (100, -1), (100, 101),
                           (100, '70'), (100, True), (False, 0)):
            with self.subTest(total=total, gpu=gpu):
                label = self.label(dict(name='qwen3:4b', size=total, size_vram=gpu, context_length=4096))
                self.assertEqual(label, 'Нет данных о видеопамяти · 4096 ток.')
        with patch.object(ai, '_call', side_effect=[{}, ai.OllamaError('private details')]) as request:
            self.assertEqual(ai.sql_placement(''), 'Модель не выбрана')
            request.assert_not_called()
            self.assertEqual(ai.sql_placement('test'), 'Размещение неизвестно')
            self.assertEqual(ai.sql_placement('test'), 'Размещение неизвестно')

    def test_layer_settings_and_inference(self):
        with patch.object(ai, '_call', return_value={}) as request:
            for n in (0, 4, 8, 16, 24, 32):
                for value in (n, str(n)):
                    with self.subTest(layers=value):
                        self.assertEqual(ai.gpu_setting(value), n)
                        ai.infer('/api/chat', {'options': {'num_ctx': 4096}}, 30, layers=value)
                        self.assertEqual(request.call_args.args[1]['options'], {'num_gpu': n, 'num_ctx': 4096})
            for value in (-1, 'auto', 99, 48, 3, None):
                self.assertEqual(ai.gpu_setting(value), -1)

    def test_probe_stops_after_cancelled_warmup(self):
        cancel = threading.Event()
        def warmup(*args):
            cancel.set()
            return {'message': {'content': 'warmup'}}
        with (patch.object(ai, '_require_local', return_value={'capabilities':['completion']}),
              patch.object(ai, 'infer', side_effect=warmup) as request):
            with self.assertRaisesRegex(ai.OllamaError,'остановлен'):
                ai.probe('synthetic', 'chat', -1, num_ctx=4096, cancel=cancel)
            self.assertEqual(request.call_count, 1)

    def test_probe_placement_for_embeddings(self):
        bge = dict(name='bge-m3:latest', size=1300*1048576, size_vram=156*1048576, context_length=4096)
        with patch.object(ai, '_call', return_value={'models':[bge]}):
            detail = ai.placement('bge-m3',detail=True)
            self.assertIn('GPU 12% · CPU 88% · 4096 ток.',detail)
            self.assertIn('156 МиБ',detail)

    def test_sql_probe_4k_and_legacy_defaults(self):
        def response(path, payload=None, timeout=None):
            if path == '/api/tags':
                return {'models': [{'name': 'qwen3:4b'}]}
            if path == '/api/show':
                return {'capabilities': ['completion', 'thinking']}
            if path == '/api/chat':
                return {'message': {'content': 'test'}}
            if path == '/api/ps':
                return {'models': []}
            raise AssertionError(path)

        with patch.object(ai, '_call', side_effect=response) as request:
            ai.probe('qwen3:4b', 'chat', '24', num_ctx=4096)
            ai.probe('qwen3:4b', 'chat', -1)
            calls = [c.args[1] for c in request.call_args_list if c.args[0] == '/api/chat']
            self.assertEqual([r['options']['num_ctx'] for r in calls], [4096, 4096, 8192, 8192])
            self.assertEqual([r['options'].get('num_gpu') for r in calls], [24, 24, None, None])
            self.assertTrue(all('keep_alive' not in r and r.get('think') is False for r in calls))


if __name__ == '__main__':
    unittest.main()
