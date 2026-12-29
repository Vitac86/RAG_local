"""Offline checks for the bounded SQL schema context. No files or database required."""
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from sql_retrieval import rank, retrieve


def catalog(*rows):
    tables = {}
    for key,desc,fields,refs in rows:
        ns,_,name = key.rpartition('.')
        tables[key] = dict(name=name, namespace=ns, description=desc, fields=fields,
                           refs=refs, keys=['ID'], source=ns+'.txt')
    return dict(tables=tables, docs=[], files=1, warnings=[])


class SQLRetrieval(unittest.TestCase):
    def setUp(self):
        self.cat=catalog(
            ('DB.Subaccs','субсчета',{'ID':'int','SubAccCode':'Код субсчета','OwnerFirm_ID':'владелец'},
             {'OwnerFirm_ID':'FIRMS.ID'}),
            ('DB.Firms','деловые партнеры',{'ID':'int','Name':'Название'},{}),
            ('DB.Assets','активы',{'ID':'int','ISIN':'Код ценной бумаги'},{}),
            ('TDB.Subaccs','субсчета',{'AID':'int','SubAccCode':'Код','ImportNote':'Входные данные'},{}),
            ('DB.Position','остатки пар счетов',{'ID':'int','VolFree':'Свободные средства','Asset_ID':'актив','SubAcc_ID':'субсчет'},
             {'Asset_ID':'ASSETS.ID','SubAcc_ID':'SUBACCS.ID'}),
            ('DB.Trades','сделки',{'ID':'int','TradeDate':'Дата','Price':'Цена','SubAcc_ID':'Субсчет'},
             {'SubAcc_ID':'SUBACCS.ID'}),
            ('DB.TradesHist','история сделок',{'ID':'int','TradeDate':'Дата'},{}),
        )

    def test_russian(self):
        self.assertEqual(rank(self.cat,'коды субсчетов')[0],'DB.Subaccs')
        self.assertEqual(rank(self.cat,'Остаток на субсчёте')[0],'DB.Position')
        self.assertEqual(rank(self.cat,'Список сделок за вчера')[0],'DB.Trades')
        self.assertEqual(rank(self.cat,'SubAccCode',1),['DB.Subaccs'])
        self.assertEqual(rank(self.cat,'Трейдерам нужно поле TradeDate')[0],'DB.Trades')
        self.assertEqual(rank(self.cat,'',2),['DB.Assets','DB.Firms'])
        self.assertEqual(rank(self.cat,'',-1),[])

    def test_linked_and_scoped(self):
        r=retrieve(self.cat,'Выведи свободные остатки по активам и субсчетам')
        self.assertEqual(set(r['keys']),{'DB.Position','DB.Assets','DB.Subaccs'})
        self.assertIn('DB.Position.Asset_ID → DB.Assets.ID',r['links'])
        self.assertIn('VolFree',r['text'])
        self.assertEqual(r['sources'],['DB.txt'])
        self.assertNotIn('ImportNote',r['text'])
        for q in ('Покажи субсчета ПБД','[TDB].[Subaccs]'):
            x=retrieve(self.cat,q)
            self.assertEqual(x['keys'],['TDB.Subaccs'])
            self.assertEqual(x['sources'],['TDB.txt'])

    def test_pin_wins_and_deduplication(self):
        r=retrieve(self.cat,'Выведи код субсчета',['TDB.Subaccs','TDB.Subaccs','missing'])
        self.assertEqual(r['keys'],['TDB.Subaccs'])
        self.assertNotIn('OwnerFirm_ID',r['text'])
        self.assertEqual(retrieve(self.cat,'',pinned=['DB.Firms'])['keys'],['DB.Firms'])

    def test_documented_bridge_and_missing_target(self):
        c=catalog(
            ('sales.Users','',{'UserId':'int'},{}),
            ('sales.Teams','',{'TeamId':'int'},{}),
            ('sales.Membership','',{'TeamId':'int','UserId':'int','DeletedId':'int'},
             {'TeamId':'sales.Teams.TeamId','UserId':'sales.Users.UserId','DeletedId':'sales.Users.NotHere'}),
        )
        x=retrieve(c,'Сопоставь',pinned=['sales.Users','sales.Teams'])
        self.assertEqual(x['keys'],['sales.Users','sales.Teams','sales.Membership'])
        self.assertEqual(len(x['links']),2)
        self.assertIn('sales.Teams.TeamId',x['text'])
        self.assertNotIn('NotHere',x['text'])
        c['tables']['sales.Membership']['refs'].clear()
        self.assertEqual(retrieve(c,'Users Teams')['links'],[])

    def test_no_fabricated_column_and_mixed_cases(self):
        self.cat['tables']['DB.Position']['refs']['SubAcc_ID']='SUBACCS.ext'
        self.assertFalse(retrieve(self.cat,'',pinned=['DB.Position','DB.Subaccs'])['links'])
        self.cat['tables']['DB.Position']['refs']['SubAcc_ID']='[DB].[SUBACCS].[id]'
        self.assertEqual(retrieve(self.cat,'',pinned=['DB.Position','DB.Subaccs'])['links'],
                         ['DB.Position.SubAcc_ID → DB.Subaccs.ID'])

    def test_notes_only_and_sources(self):
        c=catalog()
        c['docs']=[dict(source='Описание.pdf · стр. 5',text='Код клиента лежит в ClientCode'),
                   dict(source='Архив.pdf · стр. 2',text='Похожие материалы')]
        r=retrieve(c,'Где взять код клиента?')
        self.assertEqual(r['sources'],['Описание.pdf · стр. 5'])
        self.assertIn('ClientCode',r['text'])
        self.assertEqual(retrieve(c,'Вагоны')['text'],'')

    def test_scoped_constants(self):
        self.cat['docs']=[
            dict(source='db.html',text='БД backQORT · db.html · Константы BS\nИмя BS_TEST — пример DB'),
            dict(source='tdb.html',text='ПБД · tdb.html · Константы BS\nИмя BS_TEST — пример TDB')
        ]
        r=retrieve(self.cat,'Проверь BS_TEST для TDB.Subaccs')
        self.assertIn('пример TDB',r['text'])
        self.assertNotIn('пример DB',r['text'])

    def test_budget_wide_schema_late_field(self):
        fields={f'Column{i}':'Очень длинное описание '*15 for i in range(300)}
        fields['KeyValue']='Последний столбец'
        c=catalog(('dbo.Payments','',fields,{}))
        for n in (0,20,224,1124,3000,9500):
            r=retrieve(c,'Дай KeyValue',budget=n)
            self.assertLessEqual(len(r['text']),n)
            if n>=224:
                self.assertIn('KeyValue',r['text'])

    def test_client_positions_follow_documented_owner(self):
        s=self.cat['tables']['DB.Subaccs']
        s['fields']['BrokerFirm_ID']='Брокер'
        s['refs']['BrokerFirm_ID']='Firms.ID'
        x=retrieve(self.cat,'Покажи остатки клиента')
        self.assertEqual(set(x['keys']),{'DB.Position','DB.Subaccs','DB.Firms'})
        self.assertEqual(set(x['links']),{'DB.Position.SubAcc_ID → DB.Subaccs.ID',
                                          'DB.Subaccs.OwnerFirm_ID → DB.Firms.ID'})

    def test_search_prefix_and_unknown_subject(self):
        self.assertEqual(rank(self.cat,'[TDB].[Suba]'), ['TDB.Subaccs'])
        self.assertEqual(retrieve(self.cat, 'Вагоны')['keys'],[])
        self.assertNotIn('DB.TradesHist',retrieve(self.cat,'Последние сделки за 7 дней')['keys'])

    def test_explicit_ssms(self):
        from sql_metadata import EXAMPLE, SAMPLE_TASK, parse_metadata
        c=parse_metadata(EXAMPLE)
        x=retrieve(c,SAMPLE_TASK)
        self.assertEqual(set(x['keys']),{'dbo.Clients','dbo.Orders'})
        self.assertEqual(x['links'],['dbo.Orders.ClientId → dbo.Clients.ClientId'])
        for field in ('ClientCode','CreatedAt','Amount','OrderId'):
            self.assertIn(field,x['text'])


if __name__ == '__main__':
    unittest.main()
