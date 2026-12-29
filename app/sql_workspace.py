"""Navigation and local versioning for the SQL workspace. No query execution."""
from __future__ import annotations

import sqlite3
import tkinter as tk
from tkinter import messagebox
from uuid import uuid4

from visuals import (frame, label, button, glyph, rule, u, ft, PAPER, BG, INK, DARK,
                     SOFT, LINE, MINT, RED)
from sql_format import format_sql, diff_rows
from sql_notebook import Notebook
from sql_projection import all_fields


def read(widget):
    return widget.get('1.0','end-1c').strip()


def put(widget,text):
    widget.configure(state='normal')
    widget.delete('1.0','end')
    widget.insert('1.0',text)
    widget.edit_reset()
    widget.edit_modified(False)
    widget.yview_moveto(0)


def checkbox(parent,title,var,command):
    return tk.Checkbutton(parent,text=title,variable=var,command=command,font=ft(12),
                          bg=PAPER,fg=SOFT,bd=0,highlightthickness=0,activebackground=PAPER,
                          activeforeground=DARK,selectcolor=PAPER,cursor='hand2')


class SQLWorkspace:
    def init_workspace(self):
        self.page='editor'
        self.panel=None
        self.detached=False
        self.scope_key=''
        self.scope=''
        self.book=Notebook(self.app.idx.path.with_name('sql_notebook.sqlite3'))
        with self.app.idx.db() as db:
            prefs=dict(db.execute("SELECT k,v FROM config WHERE k IN ('sql_record','sql_format')"))
        self.recording=tk.BooleanVar(self.win,value=prefs.get('sql_record','1')=='1')
        self.autoformat=tk.BooleanVar(self.win,value=prefs.get('sql_format','1')=='1')
        self.start_dialog()

    def save_prefs(self):
        try:
            with self.app.idx.db() as db:
                db.execute('PRAGMA busy_timeout=200')
                db.executemany('INSERT OR REPLACE INTO config VALUES(?,?)',
                     [('sql_record',str(int(self.recording.get()))),('sql_format',str(int(self.autoformat.get())))])
        except sqlite3.Error:
            self.say('Индекс занят. Выбор действует до закрытия программы.',True)
            return
        self.say('Настройки сохранены. '+('История хранится на этом компьютере.' if self.recording.get()
                 else 'Новые сообщения и версии не записываются на диск.'))

    def start_dialog(self):
        self.dialog_id=uuid4().hex
        self.turns=[]
        self.before=''
        self.pending_question=False

    def record(self,task,sql,explanation,kind):
        if not self.scope_key:
            return
        turn=dict(task=task,sql=sql,explanation=explanation or '',kind=kind,dialog_id=self.dialog_id)
        self.turns.append(turn)
        self.turns=self.turns[-12:]
        if self.recording.get():
            try:
                turn['id']=self.book.append(self.scope_key,self.dialog_id,task,sql,explanation or '',kind)
            except sqlite3.Error:
                self.say('Запись истории не удалась. Сохрани нужный текст через Ctrl+S.',True)

    def snapshot(self,sql):
        if sql and not any(t['sql']==sql for t in self.turns[-1:]):
            self.record('До правки',sql,'Текст из редактора','manual')

    def resources(self,follow):
        if not self.scope_key:
            return {}
        return dict(examples=self.book.items('example',self.scope_key),
                    terms=self.book.items('term',self.scope_key),
                    history=list(self.turns[-3:]) if follow else [])

    def show(self):
        if self.detached:
            self.win.tk.call('wm','deiconify',self.win)
            self.win.lift()
        else:
            self.app.home.pack_forget()
            self.win.pack(fill='both',expand=True)
            self.app.page='sql'
            self.app.root.title('Фолио 1.6   /   SQL-ассистент')
        if self.page=='editor':
            self.task.focus_set()
            if self.model.get():
                self.read_placement(force=True)
            else:
                self.refresh_models()

    def hide(self):
        if self.detached:
            self.toggle_window()
        self.win.pack_forget()
        self.app.open_search()

    def toggle_window(self):
        root=self.app.root
        w=self.win
        if self.detached:
            w.tk.call('wm','forget',w)
            self.detached=False
            self.float_btn.config(text='Отделить')
            self.show()
        else:
            w.pack_forget()
            try:
                w.tk.call('wm','manage',w)
            except tk.TclError:
                self.show()
                self.say('В этой сборке Tk доступен только встроенный режим.',True)
                return
            self.detached=True
            self.app.open_search()
            w.tk.call('wm','title',w,'SQL-ассистент   /   Фолио 1.6')
            width=min(u(1160),root.winfo_screenwidth()-30)
            height=min(u(790),root.winfo_screenheight()-u(80))
            w.tk.call('wm','geometry',w,f'{width}x{height}')
            w.tk.call('wm','minsize',w,min(u(900),width),min(u(560),height))
            if not hasattr(self,'dock_command'):
                self.dock_command=w.register(self.toggle_window)
            w.tk.call('wm','protocol',w,'WM_DELETE_WINDOW',self.dock_command)
            self.float_btn.config(text='Встроить')
            w.lift()
            w.focus_set()

    def can_close(self):
        if not self.win.winfo_exists():
            return True
        if self.panel is not None and not self.panel.can_leave():
            return False
        sql=read(self.sql)
        if self.active or (sql and (not self.recording.get() or
                  not any(row.get('id') and row.get('sql')==sql for row in self.turns))):
            return messagebox.askyesno('Закрыть Фолио?',
                'В SQL-ассистенте есть активная операция или текст вне истории. Закрыть программу?',
                parent=self.win.winfo_toplevel())
        return True

    def make_navigation(self):
        h=frame(self.win,PAPER)
        h.pack(fill='x')
        bar=frame(h)
        bar.pack(fill='x',padx=u(15),pady=(u(6),u(3)))
        glyph(bar,'Folio',28).pack(side='left',padx=(0,u(7)))
        label(bar,'Фолио',17,b=True).pack(side='left',padx=(0,u(12)))
        button(bar,'Поиск',self.hide,'quiet',icon='search',size=13,padx=7,
               hint='Вернуться к документам и коду').pack(side='left')
        self.nav={}
        for key,title in [('editor','SQL-ассистент'),('history','История'),('example','Библиотека'),('term','Словарь')]:
            b=button(bar,title,lambda k=key:self.switch(k),'active' if key=='editor' else 'quiet',
                     size=13,padx=10,pady=7)
            b.pack(side='left',padx=u(1))
            self.nav[key]=b
            if key!='editor':
                self.locked.append(b)
        button(bar,'',self.help,'quiet',icon='help',padx=6,hint='Как пользоваться').pack(side='right')
        self.float_btn=button(bar,'Отделить',self.toggle_window,'quiet',size=12,padx=8,
                              hint='Показать SQL рядом с поиском или вернуть в главное окно')
        self.float_btn.pack(side='right')
        rule(self.win)

    def switch(self,target,seed=False,force=False):
        from sql_panels import CollectionPanel
        if self.active or (self.page==target and not seed):
            return
        if target!='editor' and not self.scope_key:
            self.say('Сначала загрузи схему или открой «Пример». Записи разделены по базам.',True)
            return
        if self.panel is not None:
            if not force and not self.panel.can_leave():
                return
            self.panel.win.destroy()
            self.panel=None
        self.page=target
        for k,b in self.nav.items():
            b.kind='active' if k==target else 'quiet'
            b.paint()
        if target=='editor':
            self.options.pack(fill='x')
            self.editor.pack(fill='both',expand=True,padx=u(18),pady=(u(10),0))
            self.task.focus_set()
            self.say('Ctrl+Enter — новый запрос. Ctrl+Shift+Enter — доработать текущий SQL.')
        else:
            self.editor.pack_forget()
            self.options.pack_forget()
            self.panel=CollectionPanel(self,target,seed)
            self.say('Записи относятся к выбранной схеме и базе. Хранилище находится на этом компьютере.')

    def make_toolbar(self,out):
        r=frame(out)
        r.pack(fill='x',padx=u(7),pady=u(2))
        self.tool_buttons=[]
        for title,fn,hint in [
            ('Формат',self.format_current,'Расставить отступы и переносы без обращения к модели'),
            ('Все поля (*)',self.use_star,'Заменить столбцы на * для просмотра одной таблицы'),
            ('В библиотеку',lambda:self.switch('example',seed=True),'Сохранить проверенный пример для следующих задач'),
            ('+ Версия',self.manual_version,'Сохранить текущий SQL и задачу в истории')]:
            b=button(r,title,fn,'quiet',size=12,padx=6,pady=4,hint=hint)
            b.pack(side='left')
            self.tool_buttons.append(b)
            self.locked.append(b)
        self.auto_box=checkbox(r,'Автоформат',self.autoformat,self.save_prefs)
        self.auto_box.pack(side='right',padx=u(3))
        self.locked.append(self.auto_box)
        rule(out)

    def toolbar_state(self,has_sql):
        for b in self.tool_buttons:
            b.config(state='normal' if has_sql and self.scope_key else 'disabled')

    def manual_version(self):
        if not self.recording.get():
            self.say('Включи сохранение на вкладке «История».',True)
            return
        self.record(read(self.task) or 'Моя версия',read(self.sql),'Сохранено вручную','manual')
        if self.turns and self.turns[-1].get('id'):
            self.say('Версия сохранена. Открой «Историю», чтобы сравнить её или восстановить.')

    def format_current(self):
        self.transform(format_sql,'Форматирование','format')

    def use_star(self):
        self.transform(all_fields,'Все поля (*)','star')

    def transform(self,func,title,kind):
        if self.active or not self.scope_key:
            return
        before=read(self.sql)
        try:
            text=func(before)
        except ValueError as exc:
            return self.say(str(exc),True)
        if text==before:
            return self.say('SQL уже в таком виде.')
        self.snapshot(before)
        self.before=before
        self.place_sql(text,dict(explanation=title+'. Локальная правка.'),revision=True)
        self.sql.focus_set()
        self.say(title+' · см. «Изменения». Ctrl+Z вернёт предыдущий вариант.')
        self.record(read(self.task) or title,text,title,kind)

    def render_diff(self):
        box=self.diff_view
        old,new=self.before,read(self.sql)
        box.config(state='normal')
        box.delete('1.0','end')
        if not old:
            box.insert('end','Внеси правку или выбери в «Истории» версию для сравнения.','soft')
        elif old==new:
            box.insert('end','Версии совпадают.','soft')
        elif max(len(old),len(new))>50000:
            box.insert('end','Для сравнения выбери тексты до 50 000 знаков.','bad')
        else:
            rows=diff_rows(old,new)
            box.tag_configure('-',background='#fff1ef',foreground='#ad3241')
            box.tag_configure('+',background='#e5f7ef',foreground='#10674b')
            box.insert('end',f'− Удалено строк: {sum(a=="-" for a,_ in rows)}    ','-')
            box.insert('end',f'+ Добавлено: {sum(a=="+" for a,_ in rows)}\n\n','+')
            for mark,line in rows:
                box.insert('end',mark+'  '+line+'\n',mark)
        box.configure(state='disabled')
        box.yview_moveto(0)

    def restore(self,row,history=False):
        if (read(self.sql) or read(self.task)) and not messagebox.askyesno('Открыть версию?',
                'Текст задачи и SQL в редакторе будут заменены. Продолжить?',parent=self.win):
            return
        prior=read(self.sql)
        self.snapshot(prior)
        self.switch('editor',force=True)
        self.pinned=[]
        self.filter_now()
        self.new_task(False)
        self.before=prior
        if history:
            self.dialog_id=row['dialog_id']
            self.turns=[r for r in self.book.history(self.scope_key,self.dialog_id) if r['id']<=row['id']][-12:]
            self.pending_question=row['kind']=='clarify'
        put(self.task,row['task'] if history else row['title'])
        if row['sql']:
            self.place_sql(row['sql'],dict(explanation=row['explanation'] if history else row['description']))
        else:
            put(self.review,row['explanation'])
            self.review.config(state='disabled')
            self.tab('review')
        if not history:
            self.record(row['title'],row['sql'],row['description'],'library')
        self.say('Версия открыта. Для следующей правки нажми «Доработать».')
