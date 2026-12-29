"""Local SQL assistant window. No client, password or SQL execution code."""
from __future__ import annotations

from pathlib import Path
import re
import sqlite3
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox

from visuals import (frame, label, glyph, rule, button, scrolling, u, ft, fit,
                     LINE, PAPER, BG, INK, SOFT, ACCENT, DARK, MINT, RED, MUTED, PALE)
from desktop_support import GPU_MODES, role_lists, suggest_models
from sql_metadata import EXPORT_SQL, EXAMPLE, SAMPLE_TASK, parse_metadata
from sql_schema import parse_folder
from sql_retrieval import rank
from sql_assistant import build_context, validate, draft, example_select
import ollama_local as ai
from sql_workspace import SQLWorkspace
from sql_format import format_sql
from sql_projection import auto_all_fields
from sql_notebook import scope_id

GREEN='#137052'


def text_box(parent, mono=False, height=2, readonly=False, border=False, size=14):
    shell=frame(parent,PAPER,border=border)
    shell.pack(fill='both',expand=True)
    t=tk.Text(shell,bd=0,height=height,width=1,highlightthickness=0,wrap='word',
              font=ft(size,mono=mono),padx=u(11),pady=u(9),bg=PAPER,fg=INK,
              insertbackground=INK,selectbackground='#d3e4ff',selectforeground=INK,
              exportselection=False,undo=not readonly,spacing3=u(2))
    t.pack(fill='both',expand=True)
    scrolling(shell,t)
    if readonly:
        t.configure(state='disabled')
    t.tag_configure('h',foreground=DARK,font=ft(size,True),spacing1=u(5))
    t.tag_configure('soft',foreground=SOFT)
    t.tag_configure('bad',foreground=RED)
    t.tag_configure('good',foreground=GREEN)
    return t


def value(t):
    return t.get('1.0','end-1c').strip()


def fill(t, text='', frozen=True):
    t.configure(state='normal')
    t.delete('1.0','end')
    t.insert('1.0',text)
    t.mark_set('insert','1.0')
    t.yview_moveto(0)
    if frozen:
        t.configure(state='disabled')
    else:
        t.edit_reset()
        t.edit_modified(False)


def section(t, heading, body='', tag='h'):
    t.configure(state='normal')
    t.insert('end',heading+'\n',tag)
    if body:
        t.insert('end',body+'\n\n')
    t.configure(state='disabled')


def fmt(n):
    return f'{n:,}'.replace(',',' ')


class SQLWindow(SQLWorkspace):
    def __init__(self,app):
        self.app=app
        self.win=w=frame(app.root,BG)
        self.init_workspace()
        self.catalog=None
        self.path=None
        self.pinned=[]
        self.keys=[]
        self.context=None
        self.base_catalog=None
        self.cancel=None
        self.active=False
        self.last_sql=''
        self.selected_tab=''
        self.filter_job=None
        self.edit_token=None
        self.model=tk.StringVar(w)
        with self.app.idx.db() as db:
            settings=dict(db.execute("SELECT k,v FROM config WHERE k IN ('sql_ctx','sql_gpu')"))
        mode=ai.gpu_setting(settings.get('sql_gpu'))
        self.gpu=tk.StringVar(w,value=next(k for k,v in GPU_MODES.items() if v==mode))
        self.ctx=tk.StringVar(w,value='8192' if settings.get('sql_ctx')=='8192' else '4096')
        self.watching=False
        self.checking=False
        self.query=tk.StringVar(w)
        self.timer=None
        self.locked=[]
        self.header()
        self.status=label(w,'',13,SOFT,width=1)
        self.status.pack(side='bottom',fill='x',padx=u(21),pady=u(7))
        self.editor=main=frame(w)
        main.pack(fill='both',expand=True,padx=u(18),pady=(u(10),0))
        self.sidebar=frame(main,PAPER,border=True,width=u(310))
        self.sidebar.pack(side='left',fill='y',padx=(0,u(14)))
        self.sidebar.pack_propagate(False)
        self.right=frame(main)
        self.right.pack(fill='both',expand=True)
        self.left_panel()
        self.right_panel()
        self.reset()
        self.model_list(app.chat_names)
        if not app.chat_names:
            self.refresh_models()

    def header(self):
        self.make_navigation()
        h=self.options=frame(self.win,PAPER)
        h.pack(fill='x')
        r=frame(h)
        r.pack(fill='x',padx=u(16),pady=(u(4),u(6)))
        label(r,'Модель',12,SOFT).pack(side='left')
        self.refresh=button(r,'',self.refresh_models,'quiet',icon='reload',padx=7,hint='Обновить список и размещение модели')
        box=frame(r,PAPER,border=True)
        box.pack(side='left',padx=(u(6),0))
        self.models=ttk.Combobox(box,textvariable=self.model,width=17,state='readonly',font=ft(13))
        self.models.pack()
        self.models.bind('<<ComboboxSelected>>',lambda e:self.read_placement(force=True))
        self.refresh.pack(side='left',padx=(0,u(6)))
        bar=r
        self.selectors=[self.models]
        for title,var,values,width in [('GPU',self.gpu,list(GPU_MODES),13),
                                       ('Контекст',self.ctx,['4096','8192'],6)]:
            label(bar,title,13,SOFT).pack(side='left',padx=(0,u(6)))
            box=frame(bar,PAPER,border=True)
            box.pack(side='left',padx=(0,u(9)))
            selector=ttk.Combobox(box,textvariable=var,width=width,values=values,state='readonly',font=ft(13))
            selector.pack()
            selector.bind('<<ComboboxSelected>>',self.change_settings)
            self.selectors.append(selector)
        self.test_btn=button(bar,'Тест',self.test_gpu,'light',icon='play',size=12,pady=5,padx=9,
                             hint='Прогрев и тест с выбранными настройками SQL, без данных базы')
        self.test_btn.pack(side='left')
        self.locked.append(self.test_btn)
        self.residency=label(bar,'',12,DARK,width=1,anchor='e')
        self.residency.pack(side='right',fill='x',expand=True,padx=(u(7),0))
        rule(self.win)

    def change_settings(self,event=None):
        # Persist only numeric options. Keep document and embedding settings intact.
        ctx=self.ctx.get()
        layers=GPU_MODES[self.gpu.get()]
        self.app.bump('sql_placement')
        self.checking=False
        self.residency.configure(text='Для замера нажми «Тест»')
        if self.context and (event is None or event.widget is self.selectors[2]):
            self.context=None
            self.show_context()
        note='Настройки SQL изменены. Нажми «Тест», чтобы проверить размещение в памяти.'
        if layers in (4,8):
            note='Это частичная загрузка. Для большего числа слоёв выбери «Авто» и нажми «Тест».'
        elif ctx=='8192':
            note='В контекст 8192 помещается больше схемы. Для модели может остаться меньше видеопамяти.'
        elif layers==-1:
            note='Ollama подберёт слои по памяти. Если сохранился старый режим, см. справку «?».'
        try:
            with self.app.idx.db() as db:
                db.execute('PRAGMA busy_timeout=150')
                db.executemany('INSERT OR REPLACE INTO config VALUES(?,?)',
                               [('sql_ctx',ctx),('sql_gpu',str(layers))])
        except sqlite3.Error:
            return self.say('Индекс занят. Эти настройки SQL действуют до закрытия Фолио.',True)
        self.say(note)

    def read_placement(self,force=False):
        # Never wait on Ollama from Tk, and discard replies for an earlier model.
        if self.checking and not force:
            return
        model=self.model.get()
        if force:
            self.residency.configure(text='Проверяю размещение…' if model else 'Модель не выбрана')
        if not model:
            self.app.bump('sql_placement')
            self.checking=False
            return
        self.checking=True
        def done(result):
            self.checking=False
            if self.model.get()==model:
                self.residency.configure(text=result)
        self.app.thread('sql_placement',lambda:ai.sql_placement(model),done,
                        lambda err:done('Размещение неизвестно'))

    def test_gpu(self):
        if self.active:
            return
        model=self.model.get()
        if not model:
            return self.say('Сначала выбери локальную модель ответов.',True)
        if self.app.active_job=='vectors':
            return self.say('Для сравнения скорости дождись окончания индексации по смыслу.',True)
        layers,ctx=GPU_MODES[self.gpu.get()],int(self.ctx.get())
        self.run('Прогрев и тест модели',lambda ev:ai.probe(model,'chat',layers,num_ctx=ctx,cancel=ev),
                 lambda report:self.say(report),monitor=True)

    def left_panel(self):
        col=self.sidebar
        r=frame(col)
        r.pack(fill='x',padx=u(14),pady=(u(9),u(4)))
        label(r,'Схема базы',16,b=True).pack(side='left')
        self.clear_btn=button(r,'Сбросить',self.clear_source,'quiet',size=12,padx=5,pady=5)
        self.clear_btn.pack(side='right')
        self.demo_btn=button(r,'Пример',self.demo,'flat',size=12,padx=5,pady=5)
        self.demo_btn.pack(side='right')
        r=frame(col)
        r.pack(fill='x',padx=u(13))
        self.folder_btn=button(r,'Папка',self.folder_menu,'light',icon='folder',aftericon='down',size=13,padx=8)
        self.folder_btn.pack(side='left',expand=True,fill='x')
        self.ssm=button(r,'Из SSMS',self.import_dialog,'light',icon='copy',size=13,padx=8)
        self.ssm.pack(side='left',expand=True,fill='x',padx=(u(8),0))
        self.source=label(col,'',13,INK,b=True,width=1)
        self.source.pack(fill='x',padx=u(15),pady=(u(13),u(4)))
        self.stats=label(col,'',12,SOFT,width=1)
        self.stats.pack(fill='x',padx=u(15),pady=(0,u(10)))
        self.scope_box=frame(col)
        self.scope_buttons={}
        for key,title in [('','Обе'),('DB','БД'),('TDB','ПБД')]:
            b=button(self.scope_box,title,lambda k=key:self.select_scope(k),'quiet',
                     size=12,pady=5,padx=8,hint={'':'Общий список','DB':'Основная база','TDB':'Промежуточная база'}[key])
            b.pack(side='left',fill='x',expand=True)
            self.scope_buttons[key]=b
            self.locked.append(b)
        self.scope_box.pack(fill='x',padx=u(13),pady=(0,u(7)))
        rule(col)
        line=self.lookup_row=frame(col,PALE,border=True)
        line.pack(fill='x',padx=u(12),pady=u(9))
        glyph(line,'search',16).pack(side='left',padx=(u(8),u(4)))
        self.search=tk.Entry(line,textvariable=self.query,font=ft(13),relief='flat',
                             bd=0,highlightthickness=0,bg=PALE,fg=INK,width=1,insertbackground=INK)
        self.search.pack(side='left',fill='x',expand=True,pady=u(7))
        button(line,'',lambda:self.query.set(''),'quiet',icon='close',padx=4,pady=4,
               icon_size=16,hint='Очистить поиск таблиц').pack(side='right')
        self.query.trace_add('write',self.queue_filter)
        self.search.bind('<Return>',lambda e:self.filter_now())
        self.list_header=label(col,'',12,SOFT,width=1)
        self.list_header.pack(fill='x',padx=u(15),pady=(0,u(5)))
        body=frame(col)
        body.pack(fill='both',expand=True)
        self.list=tk.Listbox(body,font=ft(13,mono=True),bg=PAPER,fg=INK,
                         selectbackground=MINT,selectforeground=DARK,relief='flat',
                         height=2,bd=0,exportselection=False,highlightthickness=0,
                         activestyle='none',selectborderwidth=u(3))
        self.list.pack(fill='both',expand=True,padx=(u(9),u(4)))
        scrolling(body,self.list)
        self.list.bind('<<ListboxSelect>>',lambda e:self.details())
        self.list.bind('<Double-Button-1>',lambda e:self.pin())
        self.list.bind('<Return>',lambda e:self.pin())
        r=frame(col)
        r.pack(fill='x',padx=u(10),pady=u(4))
        self.pin_btn=button(r,'Закрепить',self.pin,'light',size=12,padx=9,pady=5,
                            hint='Всегда включать эту таблицу в описание для модели')
        self.pin_btn.pack(side='left')
        self.starter=button(r,'SELECT TOP',self.sample_select,'flat',size=12,padx=7,pady=5,
                            hint='Создать пример SELECT без вызова модели')
        self.starter.pack(side='right')
        rule(col)
        area=frame(col,height=u(116))
        area.pack(fill='both',expand=True)
        area.pack_propagate(False)
        self.fields=text_box(area,readonly=True,size=13)
        self.locked.extend([self.clear_btn,self.demo_btn,self.folder_btn,self.ssm,self.starter,self.pin_btn])

    def right_panel(self):
        task_box=frame(self.right,PAPER,border=True)
        task_box.pack(fill='x')
        r=frame(task_box)
        r.pack(fill='x',padx=u(14),pady=(u(8),0))
        label(r,'Задача',16,b=True).pack(side='left')
        self.new_btn=button(r,'Новая задача',self.new_task,'quiet',size=12,pady=4,padx=5)
        self.new_btn.pack(side='right')
        self.task=text_box(task_box,height=3 if self.win.winfo_screenheight()>=u(840) else 2)
        self.task_hint=label(r,'Что выбрать или изменить?',12,MUTED,width=1)
        self.task_hint.pack(side='left',fill='x',expand=True,padx=u(12))
        rule(task_box)
        actions=frame(task_box)
        actions.pack(fill='x',padx=u(10),pady=u(8))
        self.ask_btn=button(actions,'Написать SQL',self.generate,'main',icon='spark',size=13,
                            hint='Написать запрос по схеме   Ctrl+Enter')
        self.ask_btn.pack(side='left')
        self.revise_btn=button(actions,'Доработать',lambda:self.generate(True),'flat',size=13,
                              hint='Изменить текущий SQL   Ctrl+Shift+Enter')
        self.revise_btn.pack(side='left',padx=u(4))
        self.stop_btn=button(actions,'Стоп',self.stop,'red',size=13,padx=7,state='disabled')
        self.stop_btn.pack(side='right')
        self.preview_btn=button(actions,'Подобрать таблицы',self.preview,'quiet',size=13,padx=6)
        self.preview_btn.pack(side='right')
        out=frame(self.right,PAPER,border=True)
        out.pack(fill='both',expand=True,pady=(u(8),0))
        r=frame(out)
        r.pack(fill='x',padx=u(8))
        self.tabs={}
        for k,title in [('sql','SQL'),('review','Проверка'),('context','Контекст'),('diff','Изменения')]:
            self.tabs[k]=button(r,title,lambda k=k:self.tab(k),'tab',size=12,padx=7,pady=8)
            self.tabs[k].pack(side='left')
        self.copy_btn=button(r,'Копировать',self.copy_sql,'flat',icon='copy',size=13,padx=7)
        self.copy_btn.pack(side='right')
        self.save_btn=button(r,'',self.save,'quiet',icon='download',padx=6,hint='Сохранить .sql   Ctrl+S')
        self.save_btn.pack(side='right')
        rule(out)
        footer=frame(out)
        footer.pack(fill='x',side='bottom',padx=u(8),pady=u(6))
        self.check_btn=button(footer,'Проверить',self.manual_check,'outline',icon='check',size=13,pady=6,padx=9)
        self.check_btn.pack(side='right')
        self.check_label=label(footer,'',12,SOFT,width=1)
        self.check_label.pack(side='left',fill='x',expand=True,padx=u(5))
        self.make_toolbar(out)
        self.pages={k:frame(out) for k in self.tabs}
        self.sql=text_box(self.pages['sql'],mono=True)
        self.intro=frame(self.pages['sql'],PAPER)
        card=frame(self.intro,PAPER)
        card.place(relx=.5,rely=.5,anchor='center')
        label(card,'Запрос по структуре базы',18,INK,True,anchor='center').pack()
        label(card,'Выбери папку со схемой или вставь метаданные из SSMS.\nДля первого знакомства подойдёт учебная база.',13,SOFT,
              justify='center',anchor='center').pack(pady=(u(8),u(12)))
        r=frame(card)
        r.pack()
        try_demo=button(r,'Открыть пример',self.demo,'main',icon='play',size=13)
        try_demo.pack(side='left')
        from_ssms=button(r,'Из SSMS',self.import_dialog,'light',icon='copy',size=13)
        from_ssms.pack(side='left',padx=(u(8),0))
        self.locked.extend([try_demo,from_ssms])
        self.sql.bind('<<Modified>>',self.sql_edit)
        self.sql.tag_configure('keyword',foreground='#2e50b9',font=ft(14,True,True))
        self.sql.tag_configure('parameter',foreground='#704092')
        self.diff_view=text_box(self.pages['diff'],readonly=True,mono=True,size=13)
        self.review=text_box(self.pages['review'],readonly=True)
        self.context_view=text_box(self.pages['context'],readonly=True,size=13)
        self.locked.extend([self.ask_btn,self.new_btn,self.preview_btn,self.revise_btn,
                            self.check_btn,self.copy_btn,self.save_btn])
        self.tab('sql')

    def tab(self,key):
        if key=='diff':
            self.render_diff()
        self.selected_tab=key
        for k,b in self.tabs.items():
            b.kind='tab-on' if key==k else 'tab'
            b.paint()
            self.pages[k].pack_forget()
        self.pages[key].pack(fill='both',expand=True)

    def say(self,msg,error=False):
        self.status.config(text=fit(self.win,' '.join(str(msg).split()),max(u(730),self.win.winfo_width()-u(45)),13),
                           fg=RED if error else SOFT)

    def error(self,msg):
        self.say(msg,True)
        messagebox.showerror('SQL-ассистент',str(msg)[:1200],parent=self.win)

    def model_list(self,names):
        self.models['values']=names
        selected=self.model.get()
        chosen=next((m for m in (selected,self.app.status.get('chat'),self.app.auto_chat,
            suggest_models(names)[0],*names) if m and m in names),'')
        self.model.set(chosen)
        self.read_placement(force=True)

    def refresh_models(self):
        if self.active:
            return
        self.refresh.config(state='disabled')
        def done(catalog,err=''):
            self.refresh.config(state='normal')
            self.model_list(role_lists(catalog)[0])
            if not self.model.get() and not self.active:
                self.say(err or 'Нет модели ответов. Запусти Ollama и обнови список. Просмотр схемы и проверка доступны.',True)
            elif not self.active:
                self.say('Модели обновлены. Схема и SQL остаются на этом компьютере.')
        self.app.thread('sql_models',ai.model_catalog,done,lambda err:done({},err))

    def run(self,message,work,callback,*,monitor=False):
        if self.active:
            return
        self.active=True
        token=self.cancel=threading.Event()
        self.win.configure(cursor='watch')
        for b in self.locked:
            b.config(state='disabled')
        self.stop_btn.config(state='normal')
        self.sql.config(state='disabled')
        self.task.config(state='disabled')
        for selector in self.selectors:
            selector.config(state='disabled')
        self.watching=monitor
        if monitor:
            self.app.bump('sql_models')
            self.refresh.config(state='disabled')
        started=time.monotonic()
        def tick():
            elapsed=int(time.monotonic()-started)
            self.say(f'{message}   ·   {elapsed} с')
            if self.watching and elapsed%3==0:
                self.read_placement()
            self.timer=self.win.after(1000,tick)
        tick()
        def complete(result,error=False):
            self.unlock()
            if error:
                self.error(result)
            else:
                callback(result)
        self.app.thread('sql_work',lambda:work(token),complete,lambda e:complete(e,True))

    def unlock(self):
        if self.timer:
            self.win.after_cancel(self.timer)
            self.timer=None
        self.active=False
        self.win.configure(cursor='')
        for b in self.locked:
            b.config(state='normal')
        self.stop_btn.config(state='disabled')
        self.sql.config(state='normal')
        self.task.config(state='normal')
        for selector in self.selectors:
            selector.config(state='readonly')
        if self.watching:
            self.watching=False
            self.refresh.config(state='normal')
            self.read_placement(force=True)
        self.update_actions()

    def stop(self):
        if self.active:
            self.cancel.set()
            self.app.bump('sql_work')
            self.unlock()
            self.say('Ожидание остановлено. Если Ollama уже получила запрос, её ответ будет отброшен.')

    def folder_menu(self):
        menu=tk.Menu(self.win,tearoff=False,font=ft(13))
        menu.add_command(label='Выбрать папку…',command=self.pick_folder)
        if self.path:
            menu.add_command(label='Перечитать текущую папку',command=lambda:self.load_folder(self.path))
        roots=self.app.status.get('roots',[])
        if roots:
            menu.add_separator()
            menu.add_command(label='Папки из Фолио',state='disabled')
            for info in roots:
                path=info['path']
                menu.add_command(label=fit(self.win,path,u(540),13,tail=True),
                                 command=lambda p=path:self.load_folder(p))
        menu.tk_popup(self.folder_btn.winfo_rootx(),self.folder_btn.winfo_rooty()+self.folder_btn.winfo_height())

    def pick_folder(self):
        path=filedialog.askdirectory(parent=self.win,title='Папка со схемами и описаниями базы',mustexist=True)
        if path:
            self.load_folder(path)

    def load_folder(self,path):
        self.run('Читаю описание базы',lambda ev:parse_folder(path,ev),
                 lambda cat:self.install(cat,str(path),str(path)))

    def import_dialog(self):
        d=tk.Toplevel(self.win)
        d.withdraw()
        d.title('Схема из SQL Server   /   Фолио')
        d.transient(self.win.winfo_toplevel())
        d.configure(bg=PAPER)
        sw,sh=d.winfo_screenwidth(),d.winfo_screenheight()
        w,h=min(u(800),sw-35),min(u(640),sh-u(76))
        d.geometry(f'{w}x{h}+{(sw-w)//2}+{(sh-h)//2-u(12)}')
        d.minsize(min(w,u(670)),min(h,u(515)))
        pane=frame(d)
        pane.pack(fill='both',expand=True,padx=u(20),pady=u(15))
        r=frame(pane)
        r.pack(fill='x')
        label(r,'1. Получи схему',17,b=True).pack(side='left')
        copy=button(r,'Копировать запрос',lambda:copy_template(),'light',icon='copy',size=13)
        copy.pack(side='right')
        def copy_template():
            self.app.copy(EXPORT_SQL)
            copy.config(text='Скопировано')
        label(pane,'В SSMS выбери базу, открой новое окно запроса и выполни этот SELECT. Он читает\nописания объектов текущей базы. Данные из клиентских таблиц не нужны.',13,SOFT).pack(fill='x',pady=u(7))
        box=frame(pane,PAPER,border=True,height=u(115))
        box.pack(fill='x')
        box.pack_propagate(False)
        fill(text_box(box,mono=True,size=12),EXPORT_SQL)
        r=frame(pane)
        r.pack(fill='x',pady=(u(10),u(4)))
        label(r,'2. Вставь результат',17,b=True).pack(side='left')
        def paste():
            try:
                data=d.clipboard_get()
            except tk.TclError:
                error.config(text='В буфере нет текста. Скопируй результат в SSMS.')
                return
            if len(data)>32000000:
                error.config(text='Более 32 млн знаков. Ограничь список таблиц.')
                return
            fill(grid,data,False)
            error.config(text='Скопировано строк — '+fmt(len(data.splitlines())),fg=SOFT)
        button(r,'Из буфера',paste,'light',icon='copy',size=13).pack(side='right')
        label(pane,'Выдели всю сетку результатов и скопируй с заголовками (Ctrl+Shift+C).\nПодойдёт и своя выгрузка с колонками TableName, ColumnName и DataType.',13,SOFT).pack(fill='x',pady=(0,u(8)))
        r=frame(pane)
        r.pack(fill='x',side='bottom',pady=(u(10),0))
        error=label(r,'Действует до сброса схемы или выхода из Фолио.',12,SOFT,width=1)
        def accept():
            data=grid.get('1.0','end-1c')
            if not data.strip() or data.strip()==EXPORT_SQL.strip():
                error.config(text='Нужны строки результата из SSMS.',fg=RED)
                return
            d.destroy()
            self.load_metadata(data)
        button(r,'Загрузить схему',accept,'main',size=13).pack(side='right')
        button(r,'Отмена',d.destroy,'quiet',size=13).pack(side='right',padx=u(5))
        error.pack(side='left',fill='x',expand=True)
        grid=text_box(pane,mono=True,border=True,size=12)
        grid.config(wrap='none')
        d.bind('<Escape>',lambda e:d.destroy())
        d.deiconify()
        d.grab_set()
        grid.focus_set()

    def load_metadata(self,data):
        def done(cat):
            database=next(iter(cat['tables'].values())).get('database','')
            self.install(cat,'SSMS'+(' · '+database if database else ''))
        self.run('Разбираю результат SSMS',lambda ev:parse_metadata(data),done)

    def demo(self):
        self.install(parse_metadata(EXAMPLE,'Учебная схема'), 'Пример · Demo',task=SAMPLE_TASK)

    def replace_ok(self):
        return not value(self.sql) or messagebox.askyesno('Заменить SQL?',
            'Текущий текст запроса в редакторе будет заменён. Продолжить?',parent=self.win)

    def clear_source(self):
        if self.replace_ok():
            self.reset()

    def reset(self):
        self.catalog=None
        self.scope_key=''
        self.pinned=[]
        self.path=None
        self.base_catalog=None
        self.scope_box.pack_forget()
        self.intro.place(x=0,y=0,relwidth=1,relheight=1)
        self.sql.configure(takefocus=False)
        self.intro.lift()
        self.query.set('')
        self.source.config(text='Источник не выбран')
        self.stats.config(text='Папка со схемой или результат SSMS')
        self.filter_now()
        self.new_task(False)
        self.say('Выбери папку, вставь результат из SSMS или открой пример на двух таблицах.')

    def install(self,cat,title,path=None,task=None):
        if not cat['tables'] and not cat['docs']:
            self.error('Не найдено схем или описаний. Выбери папку с HTML, TXT, DDL или CSV.\n'+'\n'.join(cat['warnings'][:5]))
            return
        if not self.replace_ok():
            return
        keep=value(self.task) if not self.catalog or (path and path==self.path) else ''
        self.intro.place_forget()
        self.sql.configure(takefocus=True)
        self.base_catalog=self.catalog=cat
        self.scope_box.pack_forget()
        if {'DB','TDB'} <= {t['namespace'] for t in cat['tables'].values() if not t.get('database')}:
            self.scope_box.pack(fill='x',padx=u(13),pady=(0,u(7)),after=self.stats)
        self.scope=''
        self.path=path
        if path:
            cat['origin']=str(Path(path).resolve())
        self.scope_key=scope_id(cat,self.scope)
        self.pinned=[]
        self.query.set('')
        self.source.config(text=fit(self.win,Path(path).name if path and Path(path).name else title,u(272),13,True,tail=True))
        self.update_scope()
        self.after_install(cat,task,keep)

    def select_scope(self,scope):
        if self.active or scope==self.scope:
            return
        self.scope=scope
        cat=self.base_catalog
        if scope:
            other='ПБД бэк-офиса' if scope=='DB' else 'БД backQORT'
            cat=dict(cat,tables={k:t for k,t in cat['tables'].items() if t['namespace']==scope},
                     docs=[d for d in cat['docs'] if not d['text'].startswith(other+' · ')])
        self.catalog=cat
        self.scope_key=scope_id(cat,self.scope)
        self.start_dialog()
        self.pinned=[k for k in self.pinned if k in cat['tables']]
        self.update_scope()
        self.filter_now()
        self.context=None
        self.show_context()
        if value(self.sql):
            self.review_sql()
        self.say('Изменён список таблиц. Контекст будет подобран заново.')

    def update_scope(self):
        cat=self.catalog
        for k,b in self.scope_buttons.items():
            b.kind='active' if k==self.scope else 'quiet'
            b.paint()
        fields=sum(len(t['fields']) for t in cat['tables'].values())
        desc=f"{fmt(len(cat['tables']))} табл.  ·  {fmt(fields)} полей" if fields else f"{fmt(len(cat['docs']))} фрагм. текста"
        self.stats.config(text=desc+f"  ·  {cat['files']} файл.")

    def after_install(self,cat,task,keep):
        self.filter_now()
        self.new_task(False)
        fill(self.task,task or keep,False)
        if cat['warnings']:
            self.tab('context')
            self.say('Есть замечания к источнику. Проверь вкладку «Контекст».',True)
        elif not cat['tables']:
            self.say('Загружены текстовые описания. Для проверки полей добавь выгрузку SSMS или DDL.')
        else:
            self.say('Схема загружена. История хранится на этом ПК.' if self.recording.get() else 'Схема загружена. Запись истории отключена.')
        self.task.focus_set()

    def new_task(self,confirm=True):
        if confirm and not self.replace_ok():
            return
        self.start_dialog()
        self.context=None
        self.last_sql=''
        self.note={}
        fill(self.task,'',False)
        fill(self.sql,'',False)
        fill(self.review,'Здесь появятся замечания к SQL, параметры и пояснение модели.')
        self.show_context()
        self.check_label.config(text='Только подготовка SQL. Подключения к БД нет.',fg=SOFT)
        self.tab('sql')
        self.update_actions()
        self.task.focus_set()

    def queue_filter(self,*args):
        if self.filter_job:
            self.win.after_cancel(self.filter_job)
        self.filter_job=self.win.after(230,self.filter_now)

    def filter_now(self):
        if self.filter_job:
            self.win.after_cancel(self.filter_job)
            self.filter_job=None
        q=self.query.get().strip()
        tables=self.catalog['tables'] if self.catalog else {}
        old=self.selection()
        if q and tables:
            keys=rank(self.catalog,q,limit=200)
            includes=[k for k in tables if q.casefold() in k.casefold()]
            keys=list(dict.fromkeys(includes+keys))[:200]
        else:
            keys=list(dict.fromkeys(self.pinned+sorted(tables,key=str.casefold)))
        self.keys=keys
        self.list.delete(0,'end')
        if keys:
            self.list.insert('end',*(('✓ ' if key in self.pinned else '  ')+key for key in keys))
        if keys:
            i=keys.index(old) if old in keys else 0
            self.list.selection_set(i)
            self.list.activate(i)
            self.list.see(i)
        self.list_header.config(text=('Таблицы и поля  ·  '+fmt(len(keys))+
                   (f'  ·  Закреплено {len(self.pinned)}' if self.pinned else '')) if keys else
                   ('Нет совпадений' if q else 'Поиск по таблицам и полям'))
        self.details()

    def selection(self):
        idx=self.list.curselection()
        return self.keys[idx[0]] if idx and idx[0]<len(self.keys) else None

    def details(self):
        key=self.selection()
        self.pin_btn.config(text='Открепить' if key in self.pinned else 'Закрепить')
        self.update_actions()
        if not key:
            msg='Выбери таблицу для просмотра полей.' if self.catalog else (
                'Выбери папку со своими описаниями базы или открой учебный пример.\n\n'
                '«Из SSMS» даст запрос для выгрузки схемы и окно для вставки результата.')
            fill(self.fields,msg)
            return
        t=self.catalog['tables'][key]
        fill(self.fields)
        section(self.fields,key,(t['description']+'\n' if t['description'] else '')+t['source'])
        if t['keys']:
            section(self.fields,'Ключевые поля',', '.join(t['keys']))
        self.fields.config(state='normal')
        search=self.query.get().strip().casefold()
        fields=list(t['fields'].items())
        if search:
            fields.sort(key=lambda it:(search not in it[0].casefold(),search not in it[1].casefold()))
        for col,desc in fields[:1500]:
            self.fields.insert('end',col,'h')
            ref=t['refs'].get(col)
            if ref:
                self.fields.insert('end','  →  '+ref,'good')
                desc=desc.removesuffix(' · Ссылка '+ref)
            self.fields.insert('end','\n'+desc+'\n','soft')
        self.fields.config(state='disabled')

    def update_actions(self):
        if self.active:
            return
        has_sql=bool(value(self.sql))
        self.toolbar_state(has_sql)
        for b,yes in ((self.clear_btn,self.catalog),(self.ask_btn,self.catalog),(self.preview_btn,self.catalog),
                       (self.revise_btn,self.catalog and has_sql),(self.starter,self.selection()),
                       (self.pin_btn,self.selection()),(self.check_btn,self.catalog and has_sql),
                       (self.copy_btn,has_sql),(self.save_btn,has_sql)):
            b.config(state='normal' if yes else 'disabled')

    def pin(self):
        key=self.selection()
        if not key or self.active:
            return
        if key in self.pinned:
            self.pinned.remove(key)
        elif len(self.pinned)<8:
            self.pinned.append(key)
        else:
            self.say('Можно закрепить до восьми таблиц. Сними лишние закрепления.',True)
            return
        self.query.set('')
        self.filter_now()
        self.say('Закреплено — '+(', '.join(self.pinned) or 'нет')+'. Повтори подбор для обновления контекста.')

    def show_context(self):
        t=self.context_view
        fill(t)
        if self.path:
            section(t,'Папка',self.path)
        if self.catalog and self.catalog['warnings']:
            section(t,'Замечания к источнику','\n'.join(self.catalog['warnings']),'bad')
        if self.context:
            c=self.context
            section(t,'Таблицы',', '.join(c['keys']) or 'Использованы текстовые описания')
            if c.get('links'):
                section(t,'Связи из схемы','\n'.join(c['links']))
            section(t,'В дополнение к схеме',
                    f"Примеры — {len(c.get('example_ids',[]))}   ·   Термины — {len(c.get('term_ids',[]))}   ·   Реплики — {c.get('history_count',0)}")
            section(t,'Источники','\n'.join(c['sources']))
            section(t,'Контекст последнего подбора',c['text'])
        else:
            section(t,'Подбор по задаче','Введи задачу и нажми «Подобрать таблицы». '
                    'Здесь можно посмотреть фрагменты схемы до обращения к модели.')
        t.yview_moveto(0)

    def preview(self):
        task=value(self.task)
        ctx=int(self.ctx.get())
        cat,pins=self.catalog,list(self.pinned)
        previous=value(self.sql)
        memory=self.resources(bool(previous) or self.pending_question)
        def ready(c):
            self.context=c
            self.show_context()
            self.tab('context')
            self.say('Подбор для «Доработать» с учётом текущего SQL.' if previous else 'Подбор завершён без вызова модели. Проверь таблицы и связи.')
        self.run('Подбираю таблицы',lambda ev:build_context(cat,task,pins,previous,num_ctx=ctx,**memory),ready)

    def generate(self,revise=False):
        if self.active:
            return 'break'
        cat,pins=self.catalog,list(self.pinned)
        model=self.model.get()
        task=value(self.task)
        if not cat or not task:
            self.say('Загрузи описание БД и напиши задачу.',True)
            self.task.focus_set()
            return 'break'
        previous=value(self.sql) if revise else ''
        if revise and not previous:
            self.say('Сначала напиши или вставь SQL. Для нового запроса нажми Ctrl+Enter.',True)
            self.tab('sql')
            return 'break'
        if not model:
            self.error('Запусти Ollama, загрузи модель ответов и нажми обновление списка справа вверху.\n'
                       'Например, в PowerShell можно выполнить ollama pull qwen3:4b')
            return 'break'
        if not revise and not self.replace_ok():
            return 'break'
        layers,ctx=GPU_MODES[self.gpu.get()],int(self.ctx.get())
        follow=bool(revise or self.pending_question)
        memory=self.resources(follow)
        automatic=self.autoformat.get()
        before=value(self.sql)
        def work(ev):
            c=build_context(cat,task,pins,previous,num_ctx=ctx,**memory)
            result=draft(cat,c,task,model,previous,ev,num_ctx=ctx,layers=layers)
            raw=result['sql']
            if raw and not result.get('unchanged'):
                candidate=raw if revise else auto_all_fields(raw,cat,task)
                if automatic:
                    try:
                        candidate=format_sql(candidate)
                    except ValueError:
                        result['format_skipped']=True
                result['sql']=candidate
            return c,result
        def apply(res):
            self.context,info=res
            if not follow:
                self.start_dialog()
            if revise:
                self.snapshot(previous)
            self.pending_question=not bool(info['sql'])
            self.show_context()
            if not info['sql']:
                fill(self.review)
                section(self.review,'Нужно уточнение',info['explanation'])
                self.tab('review')
                self.say('Введи уточнение и продолжи диалог. Текущий SQL не изменён.')
                self.record(task,'',info['explanation'],'clarify')
                return
            if revise and info.get('unchanged') and info['sql']==previous:
                # Do not replace the editor, selection or undo buffer with an echo.
                self.tab('sql')
                self.say('Модель вернула тот же SQL. Уточни, что заменить и что сохранить.',True)
                self.record(task,info['sql'],info['explanation'],'repeat')
                return
            self.before=before
            self.place_sql(info['sql'],info,revision=revise)
            if revise:
                self.sql.focus_set()
                if info.get('unchanged'):
                    self.say('Изменилось только форматирование SQL. Ctrl+Z отменяет правку.')
                else:
                    self.say('SQL обновлён. Проверь результат. Ctrl+Z отменяет правку.')
            if info.get('tokens_per_sec'):
                speed=f"{info['tokens_per_sec']:.1f}".replace('.',',')
                self.say(self.status.cget('text')+f'   ·   {speed} ток/с')
            if info.get('format_skipped'):
                self.say('Форматирование пропущено. Проверь исходный SQL.')
            self.record(task,info['sql'],info['explanation'],'revision' if revise else 'answer')
        self.run('Модель дорабатывает SQL' if revise else 'Модель готовит запрос',work,apply,monitor=True)
        return 'break'

    def sample_select(self):
        key=self.selection()
        if key and self.replace_ok():
            try:
                sql=example_select(self.catalog['tables'][key])
            except ValueError as err:
                self.error(err)
                return
            self.start_dialog()
            note='Локальный шаблон для '+key+'. Все поля, до 100 строк. Модель не вызывалась.'
            self.place_sql(sql,dict(explanation=note))
            self.record('SELECT TOP (100) · '+key,sql,note,'template')

    def place_sql(self,sql,info,*,revision=False):
        if revision:
            # Keep a successful model edit as one undoable change.
            self.sql.edit_separator()
            self.sql.replace('1.0','end-1c',sql)
            self.sql.edit_separator()
            self.sql.edit_modified(False)
            self.sql.yview_moveto(0)
        else:
            fill(self.sql,sql,False)
        self.sql.mark_set('insert','end-1c')
        self.last_sql=sql
        self.note=info
        if self.edit_token:
            self.win.after_cancel(self.edit_token)
        self.paint_sql()
        self.update_actions()
        self.review_sql()
        self.tab('sql')

    def sql_edit(self,event=None):
        if not self.sql.edit_modified():
            return
        self.sql.edit_modified(False)
        if self.edit_token:
            self.win.after_cancel(self.edit_token)
        self.edit_token=self.win.after(175,self.paint_sql)
        self.update_actions()
        self.check_label.config(text='Текст изменён. Повтори проверку.',fg=SOFT)
        fill(self.review,'Запрос изменён. Нажми «Проверить», чтобы обновить замечания.')

    def paint_sql(self):
        self.edit_token=None
        for tag in ('keyword','parameter'):
            self.sql.tag_remove(tag,'1.0','end')
        s=self.sql.get('1.0','end-1c')
        if len(s)>24000:
            return
        for m in re.finditer(r'@\w+|\b(?:select|top|as|with|from|left|join|right|outer|on|inner|case|when|then|else|end|distinct|and|or|not|null|where|group|having|order|by|over|partition|asc|desc|union|all|between|in|is|sum|avg|count|max|min|cast|convert|coalesce)\b',s,re.I):
            self.sql.tag_add('parameter' if m[0][0]=='@' else 'keyword',
                             f'1.0+{m.start()}c',f'1.0+{m.end()}c')

    def review_sql(self):
        sql=value(self.sql)
        try:
            d=validate(sql,self.catalog)
        except ValueError as err:
            self.error(err)
            return None
        t=self.review
        fill(t)
        if d['errors']:
            msg='Есть ошибки. Открой «Проверка».'
            section(t,'Замечания к запросу','\n'.join(d['errors']),'bad')
        elif d['warnings']:
            msg='Есть предупреждения. Открой «Проверка».'
        else:
            msg='Неизвестных имён не найдено.'
            section(t,msg,tag='good')
        if d['warnings']:
            section(t,'Обрати внимание','\n'.join(d['warnings']))
        self.check_label.config(text=msg,fg=RED if d['errors'] else SOFT if d['warnings'] else GREEN)
        if self.note and sql==self.last_sql:
            if self.note.get('parameters'):
                section(t,'Параметры','\n'.join(self.note['parameters']))
            if self.note.get('explanation'):
                section(t,'Пояснение',self.note['explanation'])
        if d['used']:
            section(t,'Использованные таблицы','\n'.join(k+'  ·  '+self.catalog['tables'][k]['source'] for k in d['used']))
        section(t,'Границы проверки','Предварительная сверка по описанию. Логику соединений, суммы и типы '
                'параметров проверь в SSMS. Фолио не подключается к серверу и не выполняет SQL.','soft')
        t.yview_moveto(0)
        self.say('Проверь замечания и параметры перед использованием. Запрос не выполнялся.')
        return d

    def manual_check(self):
        self.review_sql()
        self.tab('review')

    def exportable(self):
        if self.active or not value(self.sql) or not self.catalog:
            return ''
        d=self.review_sql()
        if not d or d['blocked']:
            self.tab('review')
            self.say('Для экспорта нужен один SELECT или WITH … SELECT.',True)
            return ''
        if d['errors'] or d['warnings']:
            issue='\n'.join((d['errors']+d['warnings'])[:4])
            if not messagebox.askyesno('Сверка схемы',issue[:680]+'\n\nПродолжить с этим черновиком?',parent=self.win):
                self.tab('review')
                return ''
        return value(self.sql)

    def copy_sql(self):
        sql=self.exportable()
        if sql:
            self.app.copy(sql)
            self.say('SQL скопирован без пояснений.')

    def save(self):
        sql=self.exportable()
        if sql:
            target=filedialog.asksaveasfilename(parent=self.win,title='Сохранить запрос',defaultextension='.sql',
                         filetypes=[('Запрос SQL','*.sql')],initialfile='Query.sql')
            if target:
                try:
                    path=Path(target)
                    if path.suffix.lower()!='.sql':
                        raise ValueError('Используй расширение .sql.')
                    path.write_text(sql+'\n',encoding='utf-8-sig')
                    self.say('Сохранено — '+str(path))
                except (OSError,ValueError) as exc:
                    self.error(exc)
        return 'break'

    def help(self):
        messagebox.showinfo('SQL-ассистент',
            '1. Нажми «Папка» и выбери каталог со схемами. Подойдут описания в формате '
            'backQORT, DDL, CSV и текстовые описания. Другой вариант — «Из SSMS». Там есть готовый запрос метаданных.\n\n'
            '2. Опиши результат, фильтры и период. Двойной щелчок по таблице закрепляет её. '
            '«Подобрать таблицы» показывает состав контекста без вызова модели.\n\n'
            '3. «Все поля (*)» сворачивает простой список полей. «Изменения» показывает разницу. '
            'Сохранить проверенный пример можно через «В библиотеку». В «Словаре» укажи значения терминов и поля.\n\n'
            '4. «Написать SQL» (Ctrl+Enter) создаёт новый запрос. «Доработать» (Ctrl+Shift+Enter) отправит '
            'модели текущий запрос и замечания вместе с задачей. Пример правки — «Замени список полей на SELECT *. '
            'Остальное сохрани». Ctrl+Z отменяет правку. Параметры и пояснения — в «Проверке».\n\n'
            'Для 4 ГБ видеопамяти начни с «Авто» и 4096. Число слоёв задаёт, сколько блоков модели '
            'попросить разместить на GPU. Режим 8192 оставляет больше места для описания базы. '
            '«Тест» проверяет только выбранную модель без схемы. Справа показана доля модели в памяти '
            'при последнем замере. Стрелки обновляют показания.\n\n'
            'Если после возврата на «Авто» остался прежний режим, дождись выгрузки модели из памяти '
            'или после завершения всех запросов выполни в PowerShell ollama stop с именем модели. '
            'Затем нажми «Тест». Настройки SQL независимы от поиска и ответов по документам.\n\n'
            'Фолио готовит только SELECT для SQL Server. Запрос не запускается. Без модели доступны '
            'просмотр полей, «SELECT TOP» и проверка. «Сбросить» удалит схему и задачу из окна. '
            'История и библиотека хранятся локально. В «Истории» можно выключить запись и очистить диалоги.',parent=self.win)
