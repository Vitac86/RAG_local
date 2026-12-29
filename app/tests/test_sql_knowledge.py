"""Offline SQL references, chosen from an in-memory demo database."""
import json
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import ollama_local as ai
from sql_assistant import build_context, draft
from sql_metadata import EXAMPLE, parse_metadata

ORDERS = 'SELECT [OrderId], [Amount]\nFROM [dbo].[Orders]\nWHERE [Amount] > @Min;'
CLIENTS = 'SELECT ClientCode FROM dbo.Clients;'
EXAMPLES = [dict(id=5,title='Заявки',description='Выше порога',sql=ORDERS),
            dict(id=7,title='Клиенты',description='Справочник',sql=CLIENTS)]
TERMS = [dict(id=4,title='Лоты / ЛТ (лотики)',description='Заявки из [dbo].[Orders], значение Amount'),
         dict(id=8,title='ДС',description='В данном примере отсутствуют.')]
HISTORY = [dict(task='Покажи коды клиентов',sql=CLIENTS,explanation='Справочник'),
           dict(task='Выбери заявки',sql=ORDERS,explanation='Минимальная сумма')]


class SQLKnowledge(unittest.TestCase):
    def setUp(self):
        self.cat=parse_metadata(EXAMPLE)

    def test_alias_only_expands_to_schema_then_to_matching_example(self):
        for alias in ['ЛОТЫ','лотики','лт']:
            c=build_context(self.cat,'Покажи '+alias,terms=TERMS,examples=EXAMPLES,num_ctx=4096)
            self.assertEqual(c['keys'][0],'dbo.Orders')
            self.assertEqual(c['term_ids'],[4])
            self.assertEqual(c['example_ids'],[5])
            self.assertIn(ORDERS,c['text'])
            self.assertNotIn(CLIENTS,c['text'])
            self.assertIn('Проверенный пример · Заявки',c['sources'])
            self.assertIn('Словарь · Лоты',c['text'])

    def test_no_partial_abbreviation_or_generic_matches(self):
        c=build_context(self.cat,'Покажи ставки НДС за год',pinned=['dbo.Clients'],
                        terms=TERMS,examples=EXAMPLES)
        self.assertEqual(c['term_ids'],[])
        self.assertEqual(c['example_ids'],[])
        self.assertEqual(c['history_count'],0)

    def test_verified_title_only_and_invalid_examples(self):
        rows=[dict(id=i,title='Крупняк',sql=query) for i,query in enumerate([
            'DELETE FROM dbo.Orders;', 'SELECT * FROM Missing;',
            'SELECT MissingField FROM dbo.Orders;', 'SELECT 1;', ORDERS])]
        c=build_context(self.cat,'Крупняк',examples=rows)
        self.assertEqual(c['keys'][0],'dbo.Orders')
        self.assertEqual(c['example_ids'],[4])
        self.assertNotIn('Missing',c['text'])

    def test_dictionary_distinguishes_same_table_in_two_catalogues(self):
        self.cat['tables']={ns+'.Orders':dict(self.cat['tables']['dbo.Orders'],
                                              namespace=ns,database='')
                            for ns in ('DB','TDB')}
        samples=[dict(id=3,title='Заявки',sql='SELECT * FROM [Orders];')]
        for ns in ('DB','TDB'):
            terms=[dict(id=1,title='Реестр',description='Заявки из '+ns+'.Orders')]
            c=build_context(self.cat,'Реестр',examples=samples,terms=terms)
            self.assertEqual(c['keys'],[ns+'.Orders'])
            self.assertEqual(c['example_ids'],[3])

    def test_history_provides_context_for_followup_in_original_order(self):
        c=build_context(self.cat,'А теперь только первые пять',history=HISTORY)
        self.assertEqual(c['history_count'],2)
        self.assertEqual(c['keys'][0],'dbo.Orders')
        self.assertLess(c['text'].index(CLIENTS),c['text'].index(ORDERS))
        other=build_context(self.cat,'Клиенты')
        self.assertNotIn('Минимальная сумма',other['text'])
        self.assertEqual(other['history_count'],0)

    def test_answer_to_clarification_uses_original_question_for_lookup(self):
        history=[dict(task='Покажи заявки клиента',sql='',explanation='С какой даты?')]
        c=build_context(self.cat,'Начиная с января',history=history,num_ctx=4096)
        self.assertIn('dbo.Orders',c['keys'])
        self.assertIn('С какой даты?',c['text'])
        self.assertEqual(c['history_count'],1)

    def test_followup_recovers_term_across_two_clarifications(self):
        history=[dict(task='Покажи ЛТ',sql='',explanation='С какой даты?'),
                 dict(task='Начиная с января',sql='',explanation='Какой порог?')]
        for size in (4096,8192):
            c=build_context(self.cat,'Сто рублей',history=history,num_ctx=size,
                            terms=TERMS,examples=EXAMPLES)
            self.assertIn('dbo.Orders',c['keys'])
            self.assertEqual(c['term_ids'],[4])
            self.assertEqual(c['example_ids'],[5])
            self.assertEqual(c['history_count'],2)
            self.assertLess(c['text'].index('С какой даты?'),c['text'].index('Какой порог?'))

    def test_revision_uses_prior_table_without_duplicating_sql(self):
        c=build_context(self.cat,'Добавь сортировку',previous=ORDERS,
                        terms=[dict(id=1,title='Amount',description='Сумма заявки')],
                        history=HISTORY,examples=EXAMPLES)
        self.assertEqual(c['term_ids'],[1])
        self.assertEqual(c['keys'][0],'dbo.Orders')
        self.assertNotIn(ORDERS,c['text'])
        self.assertIn('Выбери заявки',c['text'])
        self.assertIn('previous_sql',c['text'])

    def test_complete_examples_and_budget_for_escaped_json(self):
        for table in self.cat['tables'].values():
            table['fields'].update({f'Field{i}':'"значение"\\'*10 for i in range(90)})
        huge='SELECT /*'+'X'*2200+'*/ OrderId FROM dbo.Orders;'
        rows=[dict(id=9,title='Заявки',sql=huge),EXAMPLES[0]]
        for ctx,limit in ((4096,4600),(8192,10400)):
            task='Выведи ЛТ с клиентами'
            c=build_context(self.cat,task,pinned=list(self.cat['tables']),examples=rows,
                            terms=TERMS,history=HISTORY,num_ctx=ctx)
            self.assertIn(ORDERS,c['text'])
            self.assertEqual('X'*40 in c['text'],ctx==8192)
            self.assertEqual(huge in c['text'],ctx==8192)
            self.assertIn('dbo.Orders.ClientId → dbo.Clients.ClientId',c['links'])
            reply={'done':True,'message':{'content':json.dumps(dict(sql=ORDERS))}}
            with (patch.object(ai,'_require_local',return_value={}),
                  patch.object(ai,'infer',return_value=reply) as send):
                draft(self.cat,c,task,'demo',num_ctx=ctx)
            prompt,user=send.call_args.args[1]['messages']
            self.assertIn('SELECT *',prompt['content'])
            self.assertIn('только справкой',prompt['content'])
            self.assertLessEqual(len(user['content']),limit)
            self.assertEqual(json.loads(user['content']),{'task':task,'catalog':c['text']})
