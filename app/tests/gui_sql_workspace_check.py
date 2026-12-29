"""Isolated integration check: python3 -B tests/gui_sql_workspace_check.py."""
import sys
from pathlib import Path
import tempfile
import tkinter as tk
from tkinter import messagebox
import time
from unittest.mock import patch

sys.dont_write_bytecode=True
qa=Path(__file__).resolve().parent
sys.path.insert(0,str(qa.parent))
import ollama_local as ai
from desktop import Folio
from engine import Index
from sql_workspace import put,read


def main():
    errors=[]
    issues=[]
    def pump():
        for i in range(5):
            root.update()
            if errors:
                raise errors.pop(0)
            time.sleep(.008)
    def nav(page):
        w.nav[page].invoke()
        pump()
        assert w.page==page,(page,w.page,w.status['text'])
        if page=='editor':
            assert w.panel is None and w.editor.winfo_ismapped()
        else:
            assert w.panel.win.winfo_ismapped() and not w.editor.winfo_ismapped()
        return w.panel
    def choose(p,n):
        p.list.selection_clear(0,'end')
        p.list.selection_set(n)
        p.list.event_generate('<<ListboxSelect>>')
        pump()
        assert p.item==p.rows[n]
    def button(p,caption):
        def walk(widget):
            yield widget
            for c in widget.winfo_children():
                yield from walk(c)
        b=next(c for c in walk(p.win) if getattr(c,'title','')==caption and hasattr(c,'invoke'))
        assert b.winfo_ismapped() and b.winfo_width()>1,caption
        b.invoke()
        pump()
    def filtered(p):
        p.query.set('not-a-real-term-000')
        pump()
        assert not p.rows and not p.list.curselection()
        if p.item and p.remove_btn['state']!='disabled':
            issues.append('active delete for filtered-out '+p.kind)
        p.query.set('')
        pump()
    def fake(path,*args,**kwargs):
        if path in ('/api/tags','/api/ps'):
            return dict(models=[])
        errors.append(AssertionError('unexpected AI '+path))
    with (tempfile.TemporaryDirectory() as tmp,
          patch.object(ai,'_call',side_effect=fake),
          patch.object(messagebox,'askyesno',return_value=True) as accept,
          patch.object(messagebox,'showerror',side_effect=lambda *a,**kw:errors.append(AssertionError(a)))):
        root=tk.Tk()
        root.report_callback_exception=lambda cls,val,tb: errors.append(val.with_traceback(tb))
        idx=Index(Path(tmp)/'index.db')
        app=Folio(root,idx)
        try:
            app.open_sql()
            w=app.sql_window
            pump()
            assert w.book.path.parent==Path(tmp)
            assert not w.scope_key
            w.nav['term'].invoke()
            assert w.page=='editor'
            w.demo()
            pump()
            scope=w.scope_key
            assert scope
            p=nav('term')
            p.title.set('Договор')
            put(p.description,'Клиент по таблице Clients')
            accept.return_value=False
            w.nav['history'].invoke()
            assert w.page=='term' and p.title.get()=='Договор'
            accept.return_value=True
            button(p,'Сохранить')
            assert len(p.rows)==1
            p.title.set('Договор клиента')
            button(p,'Сохранить')
            assert len(p.rows)==1 and p.rows[0]['title']=='Договор клиента'
            button(p,'Добавить термин')
            p.title.set('Заказ')
            put(p.description,'Таблица Orders')
            button(p,'Сохранить')
            assert len(p.rows)==2
            filtered(p)
            p.query.set('клиент')
            pump()
            assert len(p.rows)==1
            choose(p,0)
            assert p.title.get()=='Договор клиента'
            p.remove_btn.invoke()
            assert len(w.book.items('term',scope))==1
            print('PASS term CRUD, filter, refused discard')
            nav('editor')
            a='SELECT ClientId FROM dbo.Clients;'
            b='SELECT ClientCode FROM dbo.Clients;'
            put(w.task,'Выбрать клиентов')
            put(w.sql,a)
            w.sql_edit()
            w.update_actions()
            w.tool_buttons[2].invoke()
            pump()
            p=w.panel
            assert p.kind=='example' and read(p.sql)==a
            p.title.set('Клиенты')
            button(p,'Сохранить')
            assert len(p.all)==1
            put(p.sql,b)
            button(p,'Сохранить')
            assert len(p.all)==1 and p.item['sql']==b
            filtered(p)
            choose(p,0)
            p.use_button.invoke()
            pump()
            assert w.page=='editor' and read(w.sql)==b and read(w.task)=='Клиенты'
            assert len(w.resources(True)['terms'])==1 and len(w.resources(True)['examples'])==1
            assert w.turns[-1]['kind']=='library'
            first=w.dialog_id
            put(w.task,'Состояние А')
            put(w.sql,a)
            w.manual_version()
            put(w.task,'Состояние Б')
            put(w.sql,b)
            w.manual_version()
            p=nav('history')
            p.only.set(True)
            p.reload()
            assert len(p.rows)==3 and all(r['dialog_id']==first for r in p.rows)
            filtered(p)
            choose(p,1)
            assert 'Состояние А' in read(p.transcript) and 'Состояние Б' in read(p.transcript)
            p.compare.invoke()
            pump()
            assert w.selected_tab=='diff' and w.page=='editor'
            assert a in read(w.diff_view) and b in read(w.diff_view) and read(w.sql)==b
            p=nav('history')
            choose(p,1)
            p.use_button.invoke()
            pump()
            assert w.dialog_id==first and read(w.sql)==a and read(w.task)=='Состояние А'
            assert w.turns[-1]['task']=='Состояние А'
            print('PASS library add/edit/seed, history compare and restore')
            w.hide()
            pump()
            app.open_sql()
            pump()
            assert w is app.sql_window and read(w.sql)==a and w.page=='editor'
            w.float_btn.invoke()
            pump()
            assert w.detached
            p=nav('term')
            w.float_btn.invoke()
            pump()
            assert not w.detached and w.page=='term'
            nav('editor')
            w.recording.set(False)
            w.save_prefs()
            n=len(w.book.history(scope))
            w.manual_version()
            assert len(w.book.history(scope))==n
            w.recording.set(True)
            w.save_prefs()
            p=nav('history')
            choose(p,0)
            p.remove_btn.invoke()
            pump()
            assert not w.book.history(scope,first) and first!=w.dialog_id
            p.clear()
            assert not w.book.history(scope)
            assert len(w.book.items('example',scope))==1 and len(w.book.items('term',scope))==1
            p=nav('example')
            p.remove_btn.invoke()
            assert not w.book.items('example',scope)
            p=nav('term')
            p.remove_btn.invoke()
            assert not w.book.items('term',scope)
            nav('editor')
            print('PASS navigation, detach, history off, dialog and collection deletes')
            assert not issues, issues
        finally:
            accept.return_value=True
            app.close()
if __name__=='__main__':
    main()
