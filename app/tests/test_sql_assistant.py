"""The stub implements the local Ollama wire protocol. No DB or models needed."""
import json
import threading
import unittest
from http.server import BaseHTTPRequestHandler, HTTPServer
from unittest.mock import patch
import sys
from pathlib import Path

sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
import ollama_local as ai
from sql_metadata import EXAMPLE, EXPORT_SQL, parse_metadata, SAMPLE_TASK
from sql_assistant import validate, build_context, example_select, draft

QUERY="""SELECT c.[ClientCode], COUNT(o.[OrderId]) AS [Qty], COALESCE(SUM(o.[Amount]), 0) AS [Total]
FROM [dbo].[Clients] AS c
LEFT JOIN [dbo].[Orders] AS o ON c.[ClientId]=o.[ClientId]
    AND o.[CreatedAt] >= @DateFrom AND o.[CreatedAt] < @DateTo
GROUP BY c.[ClientId], c.[ClientCode];"""


class Import(unittest.TestCase):
    def test_metadata(self):
        for text in (EXAMPLE,EXAMPLE.partition('\n')[2], '\ufeff'+EXAMPLE.replace('\n','\r\n')):
            data=parse_metadata(text)
            self.assertEqual(len(data['tables']),2)
            orders=data['tables']['dbo.Orders']
            self.assertEqual(orders['keys'],['OrderId'])
            self.assertEqual(orders['refs'],{'ClientId':'dbo.Clients.ClientId'})
            self.assertIn('decimal(19,4)', orders['fields']['Amount'])
            self.assertFalse(validate(QUERY,data)['errors'])
            self.assertTrue(validate(QUERY.replace('[Amount]','[Nonexistent]'),data)['errors'])

    def test_csv(self):
        for text in ['TABLE_SCHEMA,TABLE_NAME,COLUMN_NAME,DATA_TYPE\ndbo,Assets,Price,"decimal(12,2)"',
                     'Схема;Таблица;Поле;Тип\ndbo;Assets;Price;decimal(12,2)']:
            self.assertEqual(parse_metadata(text)['tables']['dbo.Assets']['fields']['Price'],'decimal(12,2)')

    def test_reject_wrong_input(self):
        for text in ('',EXPORT_SQL,'Some\tData\n1\t2','TableName;ColumnName\n',
                     EXAMPLE+EXAMPLE.partition('\n')[2].replace('Demo\t','Other\t')):
            with self.assertRaises(ValueError):
                parse_metadata(text)

    def test_builder(self):
        cat=parse_metadata(EXAMPLE)
        ctx=build_context(cat,SAMPLE_TASK)
        self.assertIn('dbo.Orders.ClientId → dbo.Clients.ClientId',ctx['links'])
        self.assertEqual(set(ctx['keys']),{'dbo.Orders','dbo.Clients'})
        self.assertLessEqual(len(ctx['text']),10400)
        stmt=example_select(cat['tables']['dbo.Orders'])
        self.assertIn('[dbo].[Orders]',stmt)
        self.assertFalse(validate(stmt,cat)['errors'])

    def test_unrelated(self):
        with self.assertRaises(ValueError):
            build_context(parse_metadata(EXAMPLE),'высота снежного покрова')


class Handler(BaseHTTPRequestHandler):
    def do_GET(self):
        data=json.loads(self.rfile.read(int(self.headers.get('Content-Length') or 0)) or 'null')
        self.server.calls.append((self.path,data))
        if self.path=='/api/tags':
            reply={'models':[{'name':'qwen3:4b'}]}
        elif self.path=='/api/show':
            reply={'capabilities':['thinking','completion'],'remote_host':self.server.remote}
        elif self.path=='/api/chat':
            reply=self.server.reply
        else:
            raise AssertionError(self.path)
        body=json.dumps(reply).encode()
        self.send_response(200)
        self.send_header('Content-Length',str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    do_POST=do_GET

    def log_message(self,*a):
        pass


class Integration(unittest.TestCase):
    def setUp(self):
        self.cat=parse_metadata(EXAMPLE)
        self.ctx=build_context(self.cat,SAMPLE_TASK)
        self.server=server=HTTPServer(('127.0.0.1',0),Handler)
        server.remote=''
        server.calls=[]
        self.output(QUERY)
        worker=threading.Thread(target=server.serve_forever,kwargs={'poll_interval':0.01},daemon=True)
        worker.start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        p=patch.object(ai,'_PORT',server.server_port)
        p.start()
        self.addCleanup(p.stop)

    def output(self,sql):
        self.server.reply={'done':True,'message':{'content':json.dumps(
            {'sql':sql,'parameters':['@DateFrom date','@DateTo date'],'explanation':'Проверь даты.'})}}

    def ask(self,previous='',cancel=None):
        return draft(self.cat,self.ctx,SAMPLE_TASK,'qwen3:4b',previous,cancel)

    def test_plain_and_followup(self):
        self.assertEqual(self.ask()['sql'],QUERY)
        answer=self.ask(QUERY.replace('[Qty]','[AmountValue]'))
        self.assertFalse(answer['check']['errors'])
        body=self.server.calls[-1][1]
        self.assertFalse(body['think'])
        self.assertEqual(body['options']['num_ctx'],8192)
        self.assertIn('sql',body['format']['required'])
        self.assertIn('AmountValue',body['messages'][1]['content'])
        self.assertGreater(len(body['messages'][1]['content']),500)

    def test_remote_rejected_before_schema(self):
        self.server.remote='example.invalid'
        with self.assertRaises(ai.OllamaError):
            self.ask()
        self.assertNotIn('/api/chat',[a[0] for a in self.server.calls])

    def test_cancel(self):
        e=threading.Event()
        e.set()
        with self.assertRaises(ValueError):
            self.ask(cancel=e)
        self.assertEqual(self.server.calls,[])

    def test_bad_message(self):
        for reply in ({'done':False},{'message':{'content':'not json'}},{'done_reason':'length'}):
            self.server.reply=reply
            with self.assertRaises(ai.OllamaError):
                self.ask()

    def test_unknown_write_and_clarify(self):
        self.output('DELETE FROM dbo.Clients')
        with self.assertRaises(ai.OllamaError):
            self.ask()
        self.output('SELECT Wrong FROM dbo.Orders')
        self.assertTrue(self.ask()['check']['errors'])
        self.output('')
        self.assertFalse(self.ask()['sql'])
