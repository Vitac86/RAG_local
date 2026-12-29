"""Assign models to compatible GUI selectors without sending prompts."""
import unittest
from unittest.mock import patch

import desktop_support as support
import ollama_local as ai


class ModelRolesTests(unittest.TestCase):
    def test_scoped_model_lists_and_coder_recommendation(self):
        names = ['bge-m3:latest', 'qwen3:4b', 'qwen2.5-coder:1.5b', 'custom:embed',
                 'multimodal', 'online-alias', 'remote:cloud']
        def stub(path, payload=None, timeout=None):
            if path == '/api/tags':
                return {'models':[{'name':name} for name in names]}
            self.assertEqual(path, '/api/show')
            self.assertEqual(set(payload), {'model'})
            name = payload['model']
            self.assertNotEqual(name, 'remote:cloud')
            if name == 'online-alias':
                return {'remote_host':'example.invalid','capabilities':['completion']}
            if name == 'multimodal':
                return {'capabilities':['completion','embedding','vision']}
            if name in names[1:3]:
                return {'capabilities':['completion','tools']}
            return {'capabilities':['embedding']}
        with patch.object(ai,'_call',side_effect=stub):
            roles = ai.model_catalog()
        self.assertNotIn('online-alias', roles)
        self.assertNotIn('remote:cloud', roles)
        answers, search = support.role_lists(roles)
        self.assertEqual(set(answers), {'qwen3:4b','qwen2.5-coder:1.5b','multimodal'})
        self.assertEqual(set(search), {'bge-m3:latest','custom:embed','multimodal'})
        self.assertEqual(support.suggest_models(answers)[0], 'qwen3:4b')
        self.assertEqual(support.suggest_models(['qwen2.5-coder:1.5b']), ('qwen2.5-coder:1.5b',''))

    def test_older_daemon_or_unavailable_metadata(self):
        names = ['bge-m3:latest', 'qwen3:4b', 'qwen2.5-coder:1.5b', 'local-alias']
        with patch.object(ai,'models',return_value=names), \
                patch.object(ai,'_call',side_effect=ai.OllamaError('no metadata')):
            answers, search = support.role_lists(ai.model_catalog())
        self.assertEqual(answers,names[1:])
        self.assertEqual(search,['bge-m3:latest','local-alias'])

    def test_ollama_capabilities_take_precedence_over_alias(self):
        answers,search = support.role_lists({'qwen3:custom':{'embedding'},'alias':{'completion'}})
        self.assertEqual(answers,['alias'])
        self.assertEqual(search,['qwen3:custom'])


if __name__ == '__main__':
    unittest.main()
