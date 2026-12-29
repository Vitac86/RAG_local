"""Loopback HTTP recovery tests. No real Ollama or private data."""
import json
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
import sys
import threading
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ollama_local as ai


MODEL = 'bge-m3:latest'


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        size = int(self.headers.get('Content-Length', 0))
        data = json.loads(self.rfile.read(size)) if size else {}
        self.server.requests.append((self.path, data))
        status, response = self.server.handle_api(self.path, data)
        body = response if isinstance(response, bytes) else json.dumps(response).encode()
        self.send_response(status)
        self.send_header('Content-Type', 'application/json')
        self.send_header('Content-Length', str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST = do_GET

    def log_message(self, *args):
        pass


def valid(data):
    return 200, {'embeddings': [[0., 1.] if text == 'b' else [1., 0.] for text in data['input']]}


def mode(data):
    return data.get('options', {}).get('num_gpu', -1)


class RecoveryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = HTTPServer(('127.0.0.1', 0), Handler)
        cls.addClassCleanup(cls.server.server_close)
        worker = threading.Thread(target=cls.server.serve_forever, args=(.02,), daemon=True)
        worker.start()
        cls.addClassCleanup(worker.join, 2)
        cls.addClassCleanup(cls.server.shutdown)
        port = patch.object(ai, '_PORT', cls.server.server_port)
        port.start()
        cls.addClassCleanup(port.stop)

    def setUp(self):
        self.server.requests = []
        self.server.handle_api = self.api
        self.serve = valid
        self.metadata = {'capabilities': ['embedding', 'completion']}
        self.revision = '0.25.0'
        plans = patch.object(ai, '_embed_plans', {})
        plans.start()
        self.addCleanup(plans.stop)
        self.addCleanup(ai.set_gpu, *ai._gpu)
        ai.set_gpu(8, 4)

    def api(self, path, data):
        if path == '/api/tags':
            return 200, {'models': [{'name': MODEL}, {'name': 'alternative'}]}
        if path == '/api/show':
            return 200, self.metadata
        if path == '/api/ps':
            return 200, {'models': [{'name': MODEL, 'size_vram': 0}]}
        if path == '/api/version':
            return 200, {'version': self.revision}
        if path == '/api/embed':
            return self.serve(data)
        return 500, {'error': 'CUDA error'}

    def calls(self):
        return [(mode(data), len(data['input'])) for path, data in self.server.requests
                if path == '/api/embed']

    def test_auto_and_four_layers_fail_cpu_passes_probe_and_build(self):
        self.serve = lambda d: valid(d) if mode(d) == 0 else (500, {'error': 'CUDA out of memory'})
        for requested in (-1, 4):
            self.server.requests.clear()
            result = ai.probe(MODEL, 'embed', requested)
            self.assertIn('HTTP 500', result)
            self.assertIn('CPU', result)
            self.assertEqual(self.calls(), [(requested, 1), (0, 1), (0, 8)])
            self.assertTrue(ai.embedding_cpu_fallback(MODEL, requested))
            self.assertFalse(ai.embedding_cpu_fallback(MODEL, 0))
            self.assertFalse(ai.embedding_cpu_fallback('alternative', requested))
            ai.set_gpu(8, requested)
            self.assertEqual(len(ai.embed(['a'] * 16, MODEL)), 16)
            self.assertEqual(self.calls()[-1], (0, 16))
            self.assertIn('CPU', ai.embedding_note(MODEL))
        self.serve = valid
        ai.probe(MODEL, 'embed', 4)
        self.assertEqual(self.calls()[-2:], [(4, 1), (4, 8)])
        self.assertFalse(ai.embedding_note(MODEL))

    def test_batch_only_error_keeps_order_and_remembers_singles(self):
        self.serve = lambda d: valid(d) if len(d['input']) == 1 else (500, {'error': 'batch error'})
        result = ai.embed(['a', 'b', 'c'], MODEL)
        self.assertEqual(result, [[1., 0.], [0., 1.], [1., 0.]])
        self.assertEqual(self.calls(), [(4, 3), (4, 1), (4, 1), (4, 1)])
        self.assertIn('одной записи', ai.embedding_note(MODEL))
        self.assertFalse(ai.embedding_cpu_fallback(MODEL))
        ai.embed(['b', 'a'], MODEL)
        self.assertEqual(self.calls()[-2:], [(4, 1), (4, 1)])

    def test_nan_400_can_recover_on_specific_record(self):
        def nan(d):
            if mode(d) == 0 or 'b' not in d['input']:
                return valid(d)
            return 400, {'error': {'message': 'embedding contains NaN or Inf values'}}
        self.serve = nan
        self.assertEqual(ai.embed(['a', 'b', 'c', 'd'], MODEL),
                         [[1., 0.], [0., 1.], [1., 0.], [1., 0.]])
        self.assertEqual(self.calls(), [(4, 4), (4, 1), (4, 1), (0, 1), (0, 2)])
        self.assertTrue(ai.embedding_cpu_fallback(MODEL))
        self.assertIn('HTTP 400', ai.embedding_note(MODEL))

    def test_persistent_failure_is_bounded_and_redacted(self):
        private = r'C:\Users\FictionalName\Private\invoice.xml'
        self.serve = lambda d: (500, {'error': f'failed to load model {private} KEY=secret {d["input"]}'})
        with self.assertRaises(ai.OllamaError) as caught:
            ai.embed(['DO_NOT_ECHO'] * 16, MODEL)
        self.assertEqual(self.calls(), [(4, 16), (4, 1), (0, 1)])
        self.assertFalse(ai.embedding_note(MODEL))
        msg = str(caught.exception)
        self.assertIn('HTTP 500', msg)
        self.assertIn('/api/embed', msg)
        self.assertIn('failed to load model', msg)
        self.assertIn('CPU', msg)
        self.assertNotRegex(msg, 'DO_NOT_ECHO|secret|FictionalName|invoice')
        self.assertLess(len(msg), 550)
        self.server.requests.clear()
        with self.assertRaises(ai.OllamaError):
            ai.embed(['a'], MODEL, layers=0)
        self.assertEqual(self.calls(), [(0, 1)])

    def test_ineligible_responses_not_retried(self):
        for status, body in [(400, {'error': 'invalid input'}), (404, {}), (503, {}),
                             (500, {'error': 'does not support embeddings'}),
                             (413, b'secret' * 10000), (404, b'not-json-secret')]:
            self.server.requests.clear()
            self.serve = lambda d: (status, body)
            with self.assertRaises(ai.OllamaHTTPError) as caught:
                ai.embed(['a', 'b'], MODEL)
            self.assertEqual(self.calls(), [(4, 2)])
            self.assertNotIn('secret', str(caught.exception))
            self.assertEqual(caught.exception.status, status)

    def test_recheck_privacy_before_fallback_and_keep_chat_separate(self):
        def fail(d):
            self.metadata['remote_host'] = 'untrusted'
            return 500, {'error': 'CUDA error'}
        self.serve = fail
        with self.assertRaisesRegex(ai.OllamaError, 'локальн'):
            ai.embed(['a'], MODEL)
        self.assertEqual(self.calls(), [(4, 1)])
        self.metadata.pop('remote_host')
        with self.assertRaisesRegex(ai.OllamaHTTPError, '/api/chat'):
            ai.probe(MODEL, 'chat', 8)
        self.assertEqual([mode(d) for p,d in self.server.requests if p == '/api/chat'], [8])

    def test_version_is_metadata_only(self):
        self.assertEqual(ai.version(), '0.25.0')
        self.revision = 'unexpected secret'
        self.assertEqual(ai.version(), 'неизвестна')


if __name__ == '__main__':
    unittest.main()
