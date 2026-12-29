"""SQL revisions against an in-memory catalogue and simulated Ollama responses."""
from pathlib import Path
import json
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ollama_local as ai
from sql_assistant import build_context, draft
from sql_metadata import EXAMPLE, parse_metadata


PREVIOUS = """SELECT TOP (10) c.[ClientId], c.[ClientCode]
FROM [dbo].[Clients] AS c
WHERE c.[ClientCode] = N'Код   «А»'
ORDER BY c.[ClientId];"""
ALL = """SELECT TOP (10) *
FROM [dbo].[Clients] AS c
WHERE c.[ClientCode] = N'Код   «А»'
ORDER BY c.[ClientId];"""
TASK = 'Сделай запрос через *'


class SQLRevision(unittest.TestCase):
    def setUp(self):
        self.cat = parse_metadata(EXAMPLE)

    def call(self, sql, previous=PREVIOUS, task=TASK):
        context = build_context(self.cat, task, previous=previous, num_ctx=4096)
        answer = dict(sql=sql, parameters=[], explanation='Пояснение' if sql else 'Какие поля нужны?')
        response = dict(done=True, message={'content': json.dumps(answer, ensure_ascii=False)})
        with (patch.object(ai, '_require_local', return_value={'capabilities':['completion']}),
              patch.object(ai, 'infer', return_value=response) as send):
            result = draft(self.cat, context, task, 'test', previous, num_ctx=4096, layers=8)
        send.assert_called_once()
        body = send.call_args.args[1]
        self.assertEqual(body['options']['num_ctx'], 4096)
        self.assertEqual(body['options']['num_predict'], 1024)
        self.assertEqual(send.call_args.kwargs['layers'], 8)
        prompt, message = body['messages']
        data = json.loads(message['content'])
        self.assertEqual(data['task'], task)
        self.assertEqual(data.get('previous_sql', ''), previous)
        self.assertIsInstance(result['unchanged'], bool)
        self.assertEqual(result['sql'], sql)
        return result['unchanged'], prompt['content']

    def test_short_task_is_sent_verbatim_with_specific_guidance(self):
        unchanged, prompt = self.call(ALL)
        self.assertFalse(unchanged)
        self.assertIn('Сделай запрос через *', prompt)
        self.assertIn('внешнего SELECT', prompt)
        for item in ('TOP', 'FROM', 'WHERE', 'ORDER BY', 'JOIN'):
            self.assertIn(item, prompt)
        self.assertIn('внешнего SELECT', self.call(ALL, task='Замени поля на звёздочку')[1])

    def test_no_rewrite_or_second_inference_on_repeated_answer(self):
        self.assertTrue(self.call(PREVIOUS)[0])
        reformatted = """SELECT  TOP(10)
         c . [ClientId],c.[ClientCode]   FROM  [dbo].[Clients]
        AS c WHERE c.[ClientCode]=N'Код   «А»' ORDER BY c.[ClientId] ;"""
        self.assertTrue(self.call(reformatted)[0])
        self.assertFalse(self.call('')[0])

    def test_only_revision_requests_get_revision_guidance(self):
        _, guided = self.call(PREVIOUS, task='Оставь первых 10 клиентов')
        self.assertNotIn('внешнего SELECT', guided)
        self.assertIn('Доработай previous_sql', guided)
        changed, initial = self.call(ALL, previous='', task='Покажи клиентов через *')
        self.assertFalse(changed)
        self.assertNotIn('Доработай previous_sql', initial)
        self.assertNotIn('внешнего SELECT', initial)
        for task in ('Посчитай через COUNT(*)', 'Добавь стоимость Price * Qty'):
            self.assertNotIn('внешнего SELECT', self.call(PREVIOUS, task=task)[1])

    def test_quoted_text_and_escaped_delimiters_remain_significant(self):
        for token, altered in [
            ("N'Код   «А»'", "N'Код «А»'"),
            ("N'Код   «А»'", "'Код   «А»'"),
            ("N'Код   «А»'", "N'Код   «а»'"),
            ("N'О''Б  В'", "N'О''Б В'"),
            ("N'X\n  Y'", "N'X Y'"),
            ('[А]]  Б]', '[А]] Б]'),
            ('"А""  Б"', '"А"" Б"'),
            ('[ClientCode]', '[clientcode]'),
            ('[ClientCode]', 'ClientCode'),
            ('1', "'1'"),
        ]:
            with self.subTest(token=token):
                fmt = 'SELECT {} FROM [dbo].[Clients];'
                self.assertFalse(self.call(fmt.format(altered), fmt.format(token))[0])

    def test_comments_do_not_change_token_boundaries(self):
        previous = "SELECT /* ' /* inner */ */ [ClientCode] -- detail\nFROM [dbo].[Clients]"
        out = "SELECT/* ' /* inner */ */[ClientCode]  -- detail\r\n  FROM [dbo].[Clients]"
        self.assertTrue(self.call(out,previous)[0])
        self.assertFalse(self.call(out.replace('detail','change'),previous)[0])
        self.assertFalse(self.call(out.replace('FROM', '-- FROM'),previous)[0])
