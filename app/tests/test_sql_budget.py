"""Exercise both context profiles with synthetic schema data and a stub response."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import ollama_local as ai
from sql_assistant import build_context, draft
from sql_metadata import parse_metadata, EXAMPLE, SAMPLE_TASK


class SQLBudget(unittest.TestCase):
    def setUp(self):
        self.cat=parse_metadata(EXAMPLE)
        self.ctx=build_context(self.cat,SAMPLE_TASK,num_ctx=4096)
        self.response={'done':True,'message':{'content':json.dumps({
            'sql':'SELECT [ClientCode] FROM [dbo].[Clients];',
            'parameters':[], 'explanation':'Поля из схемы.'})}}

    def send(self,ctx=None,previous='',**options):
        with (patch.object(ai,'_require_local',return_value={'capabilities':['completion']}),
              patch.object(ai,'infer',return_value=self.response) as infer):
            answer=draft(self.cat,ctx or self.ctx,SAMPLE_TASK,'example',previous,**options)
        return answer,infer.call_args

    def test_explicit_layers_and_reserved_reply(self):
        for layers in (-1,0,4,8):
            result,call=self.send(num_ctx=4096,layers=layers)
            self.assertEqual(call.kwargs['layers'],layers)
            self.assertEqual(call.args[1]['options']['num_ctx'],4096)
            self.assertEqual(call.args[1]['options']['num_predict'],1024)
            self.assertIsNone(result['tokens_per_sec'])
        _,call=self.send()
        self.assertNotIn('layers',call.kwargs)
        self.assertEqual(call.args[1]['options']['num_ctx'],8192)
        self.assertEqual(call.args[1]['options']['num_predict'],2048)

    def test_throughput_uses_generation_only(self):
        for count,ns,expected in [(125,2_000_000_000,62.5),(None,None,None),
                                    (-1,100,None),(5,0,None),(True,200,None),(12,'1',None)]:
            self.response.update(eval_count=count,eval_duration=ns,total_duration=90_000_000_000)
            result,_=self.send(num_ctx=4096)
            self.assertEqual(result['tokens_per_sec'],expected)

    def test_wide_schema_preserves_links_and_params(self):
        for t in self.cat['tables'].values():
            t['fields'].update({f'Column{idx}':'\\"Вариант\\" — '*15 for idx in range(100)})
        sizes=[]
        for ctx_size,limit in [(4096,4600),(8192,10400)]:
            prior="SELECT [ClientCode] FROM [dbo].[Clients] WHERE [ClientCode]=@Code;"
            context=build_context(self.cat,SAMPLE_TASK,previous=prior,num_ctx=ctx_size)
            self.assertEqual(context['links'],['dbo.Orders.ClientId → dbo.Clients.ClientId'])
            _,call=self.send(ctx=context,previous=prior,num_ctx=ctx_size)
            prompt=call.args[1]['messages'][1]['content']
            data=json.loads(prompt)
            self.assertEqual(data['previous_sql'],prior)
            self.assertEqual(data['task'],SAMPLE_TASK)
            self.assertEqual(data['catalog'],context['text'])
            self.assertLessEqual(len(prompt),limit)
            sizes.append(len(prompt))
        self.assertGreater(sizes[1],sizes[0])

    def test_default_and_unknown_profile(self):
        self.assertEqual(build_context(self.cat,SAMPLE_TASK),
                         build_context(self.cat,SAMPLE_TASK,num_ctx=8192))
        for n in (2048,999999,'4096',True):
            with self.assertRaisesRegex(ValueError,'4096'):
                build_context(self.cat,SAMPLE_TASK,num_ctx=n)
            with self.assertRaisesRegex(ValueError,'4096'):
                self.send(num_ctx=n)

    def test_oversized_revision_is_not_truncated(self):
        previous='SELECT [ClientCode] FROM [dbo].[Clients] /*'+'x'*4100+'*/;'
        with self.assertRaisesRegex(ValueError,'8192'):
            build_context(self.cat,SAMPLE_TASK,previous=previous,num_ctx=4096)
        bigger=build_context(self.cat,SAMPLE_TASK,previous=previous,num_ctx=8192)
        _,call=self.send(ctx=bigger,previous=previous,num_ctx=8192)
        data=json.loads(call.args[1]['messages'][1]['content'])
        self.assertEqual(data['previous_sql'],previous)
        with patch.object(ai,'_require_local') as local:
            with self.assertRaisesRegex(ValueError,'8192'):
                draft(self.cat,bigger,SAMPLE_TASK,'example',previous,num_ctx=4096)
            local.assert_not_called()

    def test_too_many_pins_prompt_for_larger_profile(self):
        for i in range(18):
            name='Example'+str(i)
            self.cat['tables'][name]=dict(name=name,namespace='',description='',keys=[],
                                           refs={},source='demo',fields={'Id':'int'})
        pinned=list(self.cat['tables'])
        with self.assertRaisesRegex(ValueError,'8192'):
            build_context(self.cat,SAMPLE_TASK,pinned=pinned,num_ctx=4096)
        self.assertEqual(build_context(self.cat,SAMPLE_TASK,pinned=pinned,num_ctx=8192)['keys'],pinned)

    def test_length_finish_advice(self):
        self.response['done_reason']='length'
        with self.assertRaisesRegex(ai.OllamaError,'8192'):
            self.send(num_ctx=4096)
