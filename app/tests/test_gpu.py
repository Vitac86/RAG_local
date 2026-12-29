"""Ollama transport options and device reporting, without an installed model."""
import json
import unittest
from unittest.mock import patch
import ollama_local as ai


class PlacementTests(unittest.TestCase):
    def setUp(self):
        self.log=[]
        self.loaded={}
        def fake(path,payload=None,timeout=None):
            self.log.append((path,payload))
            if path=='/api/tags':
                return {'models':[{'name':'synthetic'},{'name':'other','remote':True}]}
            if path=='/api/show':
                return {'capabilities':['completion','embedding']}
            if path=='/api/ps':
                return self.loaded
            if path=='/api/embed':
                return {'embeddings':[[1.,0.]]*len(payload['input'])}
            if path=='/api/chat':
                return {'message':{'content':json.dumps({'facts':[]})}}
            raise AssertionError(path)
        mocked=patch.object(ai,'_call',side_effect=fake)
        mocked.start()
        self.addCleanup(mocked.stop)
        self.addCleanup(ai.set_gpu,-1,-1)
        ai.set_gpu(-1,-1)

    def test_auto_and_split(self):
        ai.embed(['test'],'synthetic')
        self.assertNotIn('num_gpu', self.log[-1][1].get('options',{}))
        ai.set_gpu(4,8)
        ai.embed(['test'],'synthetic')
        self.assertEqual(self.log[-1][1]['options'],{'num_gpu':8})
        ai.answer('Тест?', [dict(name='a',raw='x',fields=[],line=3,tag='XML')],'synthetic')
        self.assertEqual(self.log[-1][1]['options']['num_gpu'],4)
        self.assertEqual(self.log[-1][1]['options']['num_ctx'],8192)
        ai.set_gpu(99,0)
        ai.embed(['test'],'synthetic')
        self.assertEqual(self.log[-1][1]['options'],{'num_gpu':0})
        self.assertEqual(ai.gpu_setting('bad'),-1)

    def test_memory_is_not_utilization(self):
        self.assertIn('неизвестно',ai.placement('synthetic'))
        record={'name':'synthetic:latest','size':1024**3}
        self.loaded={'models':[record]}
        self.assertIn('Нет данных',ai.placement('synthetic'))
        record['size_vram']=0
        self.assertEqual('Только CPU',ai.placement('synthetic'))
        record['size_vram']=2**28
        self.assertEqual('CPU + GPU · в видеопамяти 256 МиБ',ai.placement('synthetic'))
        record['size_vram']=2**30
        self.assertEqual('GPU · в видеопамяти 1024 МиБ',ai.placement('synthetic'))
        self.assertIn('не загружена',ai.placement('unknown'))
        record['remote_host']='other'
        self.assertIn('не загружена',ai.placement('synthetic'))

    def test_probe_does_not_change_runtime_defaults(self):
        ai.set_gpu(4,0)
        self.loaded={'models':[{'name':'synthetic','size_vram':2**28}]}
        for role,endpoint in [('chat','/api/chat'),('embed','/api/embed')]:
            self.log.clear()
            self.assertIn('256 МиБ',ai.probe('synthetic',role,8))
            probes=[p for path,p in self.log if path==endpoint]
            self.assertEqual(len(probes),2)
            self.assertEqual([p['options']['num_gpu'] for p in probes],[8,8])
        ai.embed(['текст'],'synthetic')
        self.assertEqual(self.log[-1][1]['options']['num_gpu'],0)
        self.log.clear()
        for role in ('chat','embed'):
            with self.assertRaises(ai.OllamaError):
                ai.probe('other',role,8)
        self.assertEqual({path for path,_ in self.log},{'/api/tags'})

