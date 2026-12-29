"""Настольное Фолио. Все операции с Tk выполняются в главном потоке."""
from __future__ import annotations

import os
import queue
import re
import threading
import time
import tkinter as tk
from tkinter import ttk, filedialog, messagebox
from pathlib import Path

from desktop_support import HOME, DATA, reveal, save_csv, suggest_models, role_lists, GPU_MODES
import ollama_local as ai
import shortlist
import shortcuts

import visuals as ui
from visuals import (u, ft, metrics, fit, icon, file_icon, glyph, frame, label, button, Surface,
                     rule, scrolling, rounded, BG, PAPER, INK, SOFT, ACCENT, DARK, MINT, HOVER,
                     LINE, MUTED, RED, GOLD, PALE, BLUE_EDGE)

MODES = {'По тексту':'text', 'Код / фраза':'literal', 'По имени файла':'names', 'По смыслу':'semantic'}
DISABLED = 'Отключено'


def gpu_label(value):
    return next(k for k,v in GPU_MODES.items() if v==ai.gpu_setting(value))


def fmt(n):
    return f'{n:,}'.replace(',', ' ')


def clear(w):
    for child in w.winfo_children():
        child.destroy()


def combo(parent,var,values,width=18,editable=False):
    return ttk.Combobox(parent,values=values,textvariable=var,font=ft(13),width=width,
                        state='normal' if editable else 'readonly')


def block(parent,mono=False):
    body=frame(parent,PAPER)
    body.pack(fill='both',expand=True)
    t=tk.Text(body,bg=PAPER,fg=INK,bd=0,highlightthickness=0,wrap='word',font=ft(14,mono=mono),
              padx=u(16),pady=u(12),height=1,width=1,spacing1=u(3),spacing3=u(4),
              cursor='xterm',selectbackground='#d4e4ff',selectforeground=INK,exportselection=False)
    t.pack(fill='both',expand=True)
    scrolling(body,t)

    t.tag_configure('accent',foreground=ACCENT,font=ft(14,True))
    t.tag_configure('caption',foreground=INK,font=ft(14,True),spacing1=u(12),spacing3=u(7))
    t.tag_configure('muted',foreground=SOFT,font=ft(13))
    t.tag_configure('key',foreground=DARK,font=ft(13,False,True))
    t.tag_configure('hit',background=GOLD,foreground=INK)
    t.tag_configure('bold',font=ft(14,True))
    t.tag_configure('link',foreground=DARK)
    t.tag_configure('red',foreground=RED)
    return t


def bindlink(t,tag,callback):
    t.tag_bind(tag,'<Button-1>',lambda e:callback())
    t.tag_bind(tag,'<Enter>',lambda e:(t.configure(cursor='hand2'),t.tag_configure(tag,underline=True)))
    t.tag_bind(tag,'<Leave>',lambda e:(t.configure(cursor='xterm'),t.tag_configure(tag,underline=False)))


def quote(text):
    if not text or re.search(r'[\s="«»]|^@',text):
        return '"'+text.replace('\\','\\\\').replace('"','\\"')+'"'
    return text


def position(d):
    if d['line']==0:
        return ''
    tag=d['tag']
    unit={'PDF':'стр.','DOCX':'абз.','DOCM':'абз.','RTF':'абз.',
          'PPTX':'слайд','PPTM':'слайд','ODP':'слайд'}.get(tag,'строка')
    return f'{unit} {d["line"]}'


def one(text):
    return ' '.join(text.split())


def snip(s,limit):
    return s if len(s)<=limit else s[:limit-1]+'…'


def shortpath(s,limit=85):
    return s if len(s)<=limit else '…'+s[-limit+1:]


class Folio:
    def __init__(self,root,idx):
        SCALE=1.
        self.root,self.idx=root,idx
        sw,sh=root.winfo_screenwidth(),root.winfo_screenheight()
        if os.name=='nt':
            SCALE=max(0.9,min(root.winfo_fpixels('1i')/96,sw/930,sh/650,2.5))
            try:
                root.iconbitmap(default=str(HOME/'Folio.ico'))
            except tk.TclError:
                pass
        ui.init(root,SCALE)
        width,height=min(u(1180),sw-36),min(u(804),sh-u(88))
        root.title('Фолио 1.6   /   Локальный поиск')
        root.configure(bg=BG)
        root.geometry(f'{width}x{height}+{max(0,(sw-width)//2)}+{max(0,(sh-height)//2-25)}')
        root.minsize(min(u(900),width),min(u(560),height))
        root.protocol('WM_DELETE_WINDOW',self.close)


        self.events=queue.Queue()
        self.tickets={}
        self.dlg=None
        self.status={}
        self.chosen=None
        self.params={}
        self.items=[]
        self.page_data={}
        self.current_tab='fields'
        self.active_job=''
        self.quitting=False
        self.exporting=False
        self.model_names=[]
        self.chat_names=[]
        self.embed_names=[]
        self.model_message='Проверяю подключение…'
        self.auto_chat=''
        self.recommended_embed=''
        self.query=tk.StringVar()
        self.mode=tk.StringVar(value='По тексту')
        self.folder=tk.StringVar(value='Все папки')
        self.folder_ids={'Все папки':0}
        self.file=tk.StringVar()
        self.tag=tk.StringVar()
        self.filter_visible=False
        with idx.db() as c:
            settings=dict(c.execute("SELECT k,v FROM config WHERE k IN ('gpu_chat','gpu_embed','embed_choice')"))
        self.gpu_chat=gpu_label(settings.get('gpu_chat'))
        self.gpu_embed=gpu_label(settings.get('gpu_embed'))
        self.stored_embed=settings.get('embed_choice','')
        self.probing=False
        self.rank_cancel=None
        self.test_report=''
        ai.set_gpu(GPU_MODES[self.gpu_chat],GPU_MODES[self.gpu_embed])
        self.sql_window=None
        self.page='search'
        self._shell()
        self.poll_timer=None
        self.dispatch_timer=self.root.after(25,self.dispatch)
        shortcuts.install(self)
        self.root.bind('<F5>',lambda e:self.run_job('scan',{}) if self.page=='search' else None)
        self.root.bind_all('<Button-3>',self.context_menu)
        self.root.bind('<F1>',lambda e:self.sql_window.help() if self.page=='sql' else self.help())
        self.refresh()
        self.discover()

    def open_sql(self):
        if self.sql_window is None:
            from sql_window import SQLWindow
            self.sql_window=SQLWindow(self)
        self.sql_window.show()

    def open_search(self):
        self.page='search'
        self.root.title('Фолио 1.6   /   Локальный поиск')
        self.home.pack(fill='both',expand=True)
        bar=getattr(self,'searchbar',None)
        if bar is not None and bar.winfo_exists():
            bar.focus_set()
        else:
            self.root.focus_set()

    def _shell(self):
        self.home=frame(self.root,BG)
        self.home.pack(fill='both',expand=True)
        top=frame(self.home,PAPER)
        top.pack(fill='x')
        inner=frame(top)
        inner.pack(fill='x',padx=u(28),pady=u(14))
        glyph(inner,'Folio',40).pack(side='left')
        label(inner,'Фолио',23,b=True).pack(side='left',padx=(u(9),u(22)))
        frame(inner,LINE,width=1,height=u(25)).pack(side='left',padx=(0,u(15)))
        self.docs_button=button(inner,'Папки',self.folders,'quiet',icon='folders',bold=True)
        self.docs_button.pack(side='left')
        self.refresh_button=button(inner,'Обновить',lambda:self.run_job('scan',{}),'quiet',icon='reload')
        self.refresh_button.pack(side='left',padx=u(3))
        self.sql_button=button(inner,'SQL-ассистент',self.open_sql,'light',icon='db',size=13,padx=9,
                               hint='Подготовить запрос по схеме SQL Server   Ctrl+Shift+S')
        self.sql_button.pack(side='left',padx=u(2))
        button(inner,'',self.help,'quiet',icon='help',icon_size=22,padx=8,hint='Справка   F1').pack(side='right',padx=(u(11),0))
        self.ollama_button=button(inner,'Ollama',self.models,'outline',icon='chip',hint='Настройки локальных моделей')
        self.ollama_button.pack(side='right')
        rule(self.home)
        foot=self.status_line=frame(self.home,BG)
        foot.pack(side='bottom',fill='x',padx=u(28),pady=u(12))
        self.job_box=Surface(self.home,r=14,pad=8)
        row=self.job_box.body
        self.stop_button=button(row,'Остановить',self.stop,'red',size=13,padx=10)
        self.live_button=button(row,'Искать сейчас',self.preview_results,'light',icon='search',size=13,
                                hint='Поиск по уже сохранённым файлам')
        info=frame(row)
        info.pack(side='top',fill='x',padx=u(11),pady=(u(6),0))
        self.job_clock=label(info,'',13,SOFT)
        self.job_clock.pack(side='right')
        self.job_heading=label(info,'',15,b=True,width=1)
        self.job_heading.pack(fill='x')
        self.meter=tk.Canvas(row,width=1,height=u(7),bg=PAPER,bd=0,highlightthickness=0)
        self.meter.pack(side='top',fill='x',padx=u(12),pady=(u(10),u(5)))
        self.job_detail=label(row,'',13,SOFT,width=1)
        self.job_detail.pack(side='top',fill='x',padx=u(11),pady=(u(3),u(8)))
        self.job_tip=label(row,'',12,SOFT,width=1)

        self.counts=label(foot,'',12,SOFT)
        self.counts.pack(side='right',padx=(u(12),0))
        self.footer=label(foot,'Локальный поиск',12,SOFT)
        self.footer.pack(fill='x',expand=True,side='left')
        self.main=frame(self.home,BG)
        self.main.pack(fill='both',expand=True,padx=u(26),pady=(u(21),0))
        self.stage=''


    def note(self,msg='',error=False):
        self.footer.configure(text=snip(one(str(msg)),100),fg=RED if error else SOFT)

    def thread(self,key,work,done,fail=None):
        ticket=self.bump(key)
        def run():
            try:
                result=work()
            except Exception as exc:
                self.events.put((key,ticket,fail or self.error,str(exc) or type(exc).__name__))
            else:
                self.events.put((key,ticket,done,result))
        threading.Thread(target=run,daemon=True).start()

    def bump(self,key):
        self.tickets[key]=self.tickets.get(key,0)+1
        return self.tickets[key]

    def dispatch(self):
        try:
            for n in range(50):
                key,ticket,callback,data=self.events.get_nowait()
                if self.tickets[key]==ticket:
                    callback(data)
        except queue.Empty:
            pass
        finally:
            if not self.quitting:
                self.dispatch_timer=self.root.after(50,self.dispatch)

    def error(self,err):
        self.note(err,True)
        messagebox.showerror('Фолио',str(err)[:800],parent=self.dlg or self.root)

    def close(self):
        if self.sql_window and not self.sql_window.can_close():
            return
        if self.exporting:
            messagebox.showinfo('Фолио','Дождитесь сохранения CSV.',parent=self.root)
            return
        if self.idx.job['active']:
            if not messagebox.askyesno('Закрыть Фолио','Прервать текущую операцию и выйти? При следующем запуске обновите папки.',parent=self.root):
                return
            self.idx.cancel.set()
        self.cancel_rank()
        if self.sql_window:
            self.sql_window.stop()
        self.quitting=True
        for timer in (self.poll_timer,self.dispatch_timer):
            if timer:
                self.root.after_cancel(timer)
        # Release Tk resources on the UI thread, including when a second
        # root will be created in this process.
        self.root._folio_corners.clear()
        self.root._folio_images.clear()
        self.root._folio_fonts.clear()
        self.root.destroy()

    def context_menu(self,event):
        target=event.widget
        if not isinstance(target,(tk.Text,tk.Entry,ttk.Entry)):
            return
        if target is getattr(self,'list',None):
            return
        menu=tk.Menu(target,tearoff=False,font=ft(13))
        menu.add_command(label='Копировать',command=lambda:target.event_generate('<<Copy>>'))
        if str(target['state'])=='normal':
            menu.add_command(label='Вставить',command=lambda:target.event_generate('<<Paste>>'))
            menu.add_command(label='Вырезать',command=lambda:target.event_generate('<<Cut>>'))
        menu.add_separator()
        menu.add_command(label='Выделить всё',command=lambda:target.event_generate('<<SelectAll>>'))
        try:
            menu.tk_popup(event.x_root,event.y_root)
        finally:
            menu.grab_release()
            menu.destroy()

    def copy(self,text):
        self.root.clipboard_clear()
        self.root.clipboard_append(text)
        self.note('Скопировано')

    def refresh(self,new_root=None,demo=False,partial=None):
        self.status=self.idx.status() if partial is None else partial
        s=self.status
        self.total=sum(r['records'] for r in s['roots'])
        self.files=sum(r['files'] for r in s['roots'])
        self.counts.configure(text=f'Файлов  {fmt(self.files)}     ·     Записей  {fmt(self.total)}' if s['roots'] else '')
        self.docs_button.configure(text='Папки')
        self.refresh_button.configure(state='normal' if s['roots'] and not self.active_job else 'disabled')
        old=self.folder_ids.get(self.folder.get(),0)
        self.folder_ids={'Все папки':0}
        for r in s['roots']:
            folder_name=Path(r['path']).name or r['path']
            title=snip(folder_name,24)
            while title in self.folder_ids:
                title+=f'  ·  {r["id"]}'
            self.folder_ids[title]=r['id']
        use=new_root if new_root is not None else old
        self.folder.set(next((k for k,v in self.folder_ids.items() if v==use),'Все папки'))
        if not s['roots']:
            self.welcome()
            return
        if self.stage!='work':
            self.workspace()
        if partial is None and (sum(r['errors'] for r in s['roots']) or any(r['warning'] for r in s['roots'])):
            self.note('Не все файлы прочитаны. Подробности в разделе «Папки».',True)
        self.folder_combo['values']=list(self.folder_ids)
        self.tag_combo['values']=s['tags']
        if new_root is not None:
            self.query.set('BankAccId=DEMO001 CurrencyId=CNY' if demo else '')
            self.file.set('')
            self.tag.set('')
            self.mode.set('По тексту')
        if partial is None and (not self.total or (new_root and not next((r['records'] for r in s['roots'] if r['id']==new_root),0))):
            self.mode.set('По имени файла')
        self.search()

    def welcome(self):
        self.cancel_rank()
        self.stage='welcome'
        for key in ('search','detail','answer'):
            self.bump(key)
        self.items=[]
        self.chosen=None
        clear(self.main)
        center=frame(self.main)
        center.place(relx=.5,rely=.455,anchor='center')
        glyph(center,'start',240).pack(pady=(0,u(15)))
        label(center,'Поиск по документам и коду',30,b=True).pack(pady=(0,u(11)))
        label(center,'Добавьте папку с файлами или попробуйте поиск на примере.',16,SOFT).pack()
        actions=frame(center)
        actions.pack(pady=(u(28),u(23)))
        button(actions,'Добавить папку',self.add,'main',icon='add',size=15,padx=20,pady=13).pack(side='left',padx=u(6))
        button(actions,'Открыть пример',self.demo,'outline',aftericon='arrow',size=15,padx=19,pady=13).pack(side='left',padx=u(6))
        private=frame(center)
        private.pack()
        glyph(private,'shield',16,'ink').pack(side='left',padx=(0,u(7)))
        label(private,'Файлы и индекс остаются на вашем компьютере',13,SOFT).pack(side='left')
        self.note('')

    def workspace(self):
        clear(self.main)
        self.stage='work'
        self.last_width=0
        self.list_hover=-1
        self.selected=-1
        panel=Surface(self.main,r=14,pad=7)
        panel.pack(fill='x')
        top=panel.body
        glyph(top,'search',22,'blue').pack(side='left',padx=(u(11),u(12)))
        button(top,'Найти',self.search,'main',size=15,padx=25,pady=11).pack(side='right')
        self.mode_combo=combo(top,self.mode,list(MODES),14)
        self.mode_combo.pack(side='right',padx=(u(6),u(12)))
        self.mode_combo.bind('<<ComboboxSelected>>',lambda e:self.change_mode())
        frame(top,LINE,width=1,height=u(24)).pack(side='right')
        button(top,'',self.reset,'quiet',icon='close',hint='Сбросить запрос и фильтры   Esc',padx=8).pack(side='right',padx=u(8))
        self.searchbar=tk.Entry(top,textvariable=self.query,bg=PAPER,fg=INK,font=ft(17),
                                insertbackground=ACCENT,bd=0,highlightthickness=0,selectbackground='#cdddff',
                                selectforeground=INK)
        self.searchbar.pack(side='left',fill='x',expand=True,pady=u(8))
        panel.focus_ring(self.searchbar)
        self.placeholder=label(self.searchbar,'Найти в документах и коде',16,MUTED)
        self.placeholder.bind('<Button-1>',lambda e:self.searchbar.focus_set())
        self.placeholder.configure(cursor='xterm')
        self.searchbar.bind('<Return>',lambda e:self.search())
        self.searchbar.bind('<Escape>',lambda e:self.reset())
        self.searchbar.bind('<FocusIn>',lambda e:self.placeholder.place_forget(),add='+')
        self.searchbar.bind('<FocusOut>',lambda e:self.hint(),add='+')
        self.searchbar.focus_set()
        self.filters=frame(self.main)
        self.filters.pack(fill='x',pady=(u(13),u(17)))
        folder=Surface(self.filters,r=9,pad=4)
        folder.pack(side='left')
        glyph(folder.body,'folder',18,'ink').pack(side='left',padx=(u(7),u(2)))
        self.folder_combo=combo(folder.body,self.folder,[],17)
        self.folder_combo.pack(side='left',padx=(0,u(4)))
        folder.focus_ring(self.folder_combo)
        self.folder_combo.bind('<<ComboboxSelected>>',lambda e:self.search())
        self.more=button(self.filters,'Фильтры',self.toggle,'outline',icon='sliders',pady=10)
        self.more.pack(side='left',padx=u(10))
        self.extras=frame(self.filters)
        label(self.extras,'Имя',13,SOFT).pack(side='left',padx=(0,u(7)))
        file_box=Surface(self.extras,r=9,pad=4)
        file_box.pack(side='left')
        self.filename=tk.Entry(file_box.body,bg=PAPER,fg=INK,font=ft(13),width=13,
                               bd=0,highlightthickness=0,insertbackground=ACCENT)
        self.filename.configure(textvariable=self.file)
        self.filename.pack(side='left',ipady=u(6),padx=u(5))
        file_box.focus_ring(self.filename)
        label(self.extras,'Элемент',13,SOFT).pack(side='left',padx=u(8))
        tag_box=Surface(self.extras,r=9,pad=4)
        tag_box.pack(side='left')
        self.tag_combo=combo(tag_box.body,self.tag,[],12,True)
        self.tag_combo.pack(side='left',padx=(0,u(3)))
        tag_box.focus_ring(self.tag_combo)
        self.tag_combo.bind('<<ComboboxSelected>>',lambda e:self.search())
        for control in (self.filename,self.tag_combo):
            control.bind('<Return>',lambda e:self.search())
        self.filter_visible=False
        self.add_button=button(self.filters,'Добавить папку',self.add,'flat',icon='add',padx=6)
        self.add_button.pack(side='right')
        self.filters.bind('<Configure>',lambda e:self.add_button.configure(text='Папка' if e.width<u(970) else 'Добавить папку'))
        self.quick_bar=Surface(self.main,r=10,pad=5,fill=MINT,edge=BLUE_EDGE)
        self.rank_button=button(self.quick_bar.body,'Уточнить по смыслу',self.rerank,'main',icon='spark',
                                size=13,pady=6,padx=12,hint='Сравнить запрос с выборкой в локальной модели')
        self.rank_button.pack(side='right')
        self.quick_text=label(self.quick_bar.body,'',13,DARK,width=1)
        self.quick_text.pack(fill='x',expand=True,padx=u(10),pady=u(6))
        self.panes=frame(self.main)
        self.panes.pack(fill='both',expand=True)
        self.panes.grid_columnconfigure(0,weight=38,uniform='split')
        self.panes.grid_columnconfigure(1,weight=62,uniform='split')
        self.panes.grid_rowconfigure(0,weight=1)
        left_surface=Surface(self.panes,r=15,pad=6)
        left_surface.grid(row=0,column=0,sticky='nsew',padx=(0,u(8)))
        left=left_surface.body
        details=Surface(self.panes,r=15,pad=6)
        details.grid(row=0,column=1,sticky='nsew',padx=(u(8),0))
        self.right=details.body
        line=frame(left)
        line.pack(fill='x',pady=(u(7),u(10)),padx=u(13))
        self.found=label(line,'Результаты',17,b=True)
        self.found.pack(side='left')
        count=Surface(line,fill=MINT,edge=MINT,r=10,pad=3)
        count.pack(side='left',padx=u(9))
        self.badge=label(count.body,'',12,DARK,b=True,anchor='center')
        self.badge.pack(ipadx=u(5))
        self.export=button(line,'CSV',self.export_csv,'quiet',icon='download',icon_size=16,
                           size=13,pady=6,padx=5,hint='Выгрузить совпадения в CSV')
        self.export.pack(side='right')
        rule(left,padx=u(4))
        foot=frame(left)
        foot.pack(side='bottom',fill='x',pady=(u(6),u(1)),padx=u(8))
        self.prev=button(foot,'',lambda:self.turn(-1),'quiet',icon='prev',padx=8,hint='Предыдущая страница')
        self.prev.pack(side='left')
        self.next=button(foot,'',lambda:self.turn(1),'quiet',icon='next',padx=8,hint='Следующая страница')
        self.next.pack(side='right')
        self.range=label(foot,'',13,SOFT,anchor='center')
        self.range.pack(fill='x',expand=True)
        rule(left,side='bottom',padx=u(4))
        content=frame(left)
        content.pack(fill='both',expand=True)
        self.list=tk.Canvas(content,bg=PAPER,bd=0,highlightthickness=0,width=1,height=1,takefocus=1,yscrollincrement=u(1))
        self.list.pack(fill='both',expand=True)
        scrolling(content,self.list)
        self.row_h=u(102)
        self.list.bind('<Button-1>',self.list_click)
        self.list.bind('<Down>',lambda e:self.step(1))
        self.list.bind('<Up>',lambda e:self.step(-1))
        self.list.bind('<MouseWheel>',self._wheel)
        if self.root.tk.call('tk','windowingsystem')=='x11':
            self.list.bind('<Button-4>',self._wheel)
            self.list.bind('<Button-5>',self._wheel)
        self.list.bind('<Configure>',self.resize_list)
        self.list.bind('<Motion>',self.list_motion)
        self.list.bind('<Leave>',lambda e:self.hover_row(-1))

    def hint(self):
        if self.stage!='work':
            return
        if self.query.get() or self.root.focus_get()==self.searchbar:
            self.placeholder.place_forget()
            return
        self.placeholder.configure(text={'По тексту':'Код, фраза или поле=значение',
           'По имени файла':'Имя файла или часть пути','По смыслу':'Задайте вопрос о документах',
           'Код / фраза':'Введите фрагмент кода или фразу'}[self.mode.get()])
        self.placeholder.place(x=0,rely=.5,anchor='w')


    def change_mode(self):
        if self.mode.get()=='По имени файла':
            self.tag.set('')
        if self.mode.get()=='По смыслу' and not self.query.get().strip():
            self.note('Введите вопрос. Без полного индекса можно подобрать записи по дате или словам.')
        else:
            self.search()
        self.searchbar.focus_set()


    def toggle(self):
        if self.filter_visible:
            self.extras.pack_forget()
            self.more.configure(text='Фильтры' if not self.file.get() and not self.tag.get() else 'Фильтры •',tone='ink')
        else:
            self.extras.pack(side='left')
            self.more.configure(text='Скрыть',tone='blue')
        self.filter_visible=not self.filter_visible

    def reset(self):
        self.mode.set('По тексту' if self.total else 'По имени файла')
        self.folder.set('Все папки')
        self.file.set('')
        self.tag.set('')
        self.query.set('')
        if not self.filter_visible:
            self.more.configure(text='Фильтры')
        self.search()
        self.searchbar.focus_set()

    def search(self,offset=0,params=None):
        if self.stage!='work':
            return
        self.cancel_rank()
        self.quick_bar.pack_forget()
        self.hint()
        if not self.filter_visible:
            self.more.configure(text='Фильтры •' if self.file.get() or self.tag.get() else 'Фильтры')
        p=params or dict(q=self.query.get().strip(),mode=MODES[self.mode.get()],
                         root=self.folder_ids.get(self.folder.get(),0),
                         file=self.file.get().strip(),tag=self.tag.get().strip())
        self.found.configure(text='Результаты')
        self.badge.configure(text='…')
        self.params=p
        self.bump('answer')
        self.bump('detail')
        self.selected=-1
        self.items=[]
        self.page_data={}
        self.chosen=None
        self.export.configure(state='disabled')
        self.prev.configure(state='disabled')
        self.next.configure(state='disabled')
        self.range.configure(text='')
        self.list.delete('all')
        self.list.configure(scrollregion=(0,0,1,1),cursor='arrow')
        self.list_hover=-1

        clear(self.right)
        if p['mode']=='semantic' and (not self.status['model'] or self.status['vectors']!=self.total):
            self.thread('search',lambda:shortlist.collect(self.idx,p),self.present,
                        lambda err:self.no_results(err,True))
        else:
            self.thread('search',lambda:self.idx.search({**p,'offset':offset}),self.present,
                        lambda err:self.no_results(err,True))

    def cancel_rank(self):
        if self.rank_cancel is not None:
            self.rank_cancel.set()
            self.rank_cancel=None
        self.bump('rank')

    def quick_banner(self):
        data=self.page_data
        model=data.get('rank_model')
        if model:
            msg=f'Модель {snip(model,22)} отсортировала выборку. Записей в ней — {fmt(data["total"])}.'
            self.rank_button.configure(text='Готово',state='disabled',icon='check')
        else:
            msg='Модель может отсортировать найденные записи по смыслу.'
            if data.get('capped'):
                msg='Показана часть совпадений. Модель сравнит только эту выборку.'
            self.rank_button.configure(text='Уточнить по смыслу',icon='spark',state='normal')
        self.quick_text.configure(text=msg,fg=DARK)
        self.quick_bar.pack(fill='x',before=self.panes,pady=(0,u(10)))

    def rerank(self):
        if self.rank_cancel is not None:
            self.cancel_rank()
            self.quick_banner()
            self.note('Сортировка отменена. Сохранён исходный порядок.')
            return
        if not self.page_data.get('pool'):
            return
        if self.probing or self.active_job=='vectors':
            self.note('Дождитесь завершения теста или создания векторов.',True)
            return
        model=self.embedding_choice()
        if not model:
            self.models()
            self.test_label.configure(text='Выберите локальную модель в строке «Поиск по смыслу» и сохраните её.',fg=DARK)
            return
        data=self.page_data
        stop=self.rank_cancel=threading.Event()
        self.rank_button.configure(text='Отменить',icon='close')
        self.quick_text.configure(text=f'{snip(model,22)} сравнивает запрос с выборкой. Записей — {fmt(data["total"])}…',fg=DARK)
        def done(result):
            self.rank_cancel=None
            self.present(result)
            recovery=ai.embedding_note(model)
            self.note(recovery or 'Сравнение выполнено локально. Полный индекс не изменён.')
        def fail(reason):
            self.rank_cancel=None
            self.quick_banner()
            self.quick_text.configure(text='Сравнение не удалось. Исходная выборка сохранена.',fg=RED)
            self.error(reason)
        self.thread('rank',lambda:shortlist.rerank(self.idx,data,model,stop),done,fail)

    def only_date(self):
        from engine import parse_query
        from date_search import date_variants
        terms,pairs=parse_query(self.params['q'])
        variants=date_variants(terms)
        if not variants:
            return
        # Preserve the exact field filters, including any scope prefix.
        self.query.set(' '.join([variants[0]]+[quote(k)+'='+quote(v) for k,v in pairs]))
        self.search()


    def no_results(self,text,error=False):
        if not error and self.active_job=='scan':
            text='Папка ещё обрабатывается. Повторите поиск позже или дождитесь завершения.'
        self.badge.configure(text='0')
        self.list.create_text(self.list.winfo_width()//2,u(46),text='Нет совпадений',tags='empty',font=ft(14),fill=SOFT)
        clear(self.right)
        center=frame(self.right)
        center.place(relx=.5,rely=.45,anchor='center')
        glyph(center,'tile-folder',48).pack(pady=(0,u(8)))
        label(center,'Проверьте запрос' if error else 'Ничего не найдено',18,b=True).pack()
        label(center,text,15,RED if error else SOFT,wraplength=u(395),justify='center').pack(pady=u(10))
        if self.page_data.get('kind')=='По дате' and self.page_data.get('has_topic'):
            button(center,'Искать только по дате',self.only_date,'light').pack()
        elif self.params.get('mode')=='semantic' and 'pool' not in self.page_data:
            button(center,'Настроить Ollama',self.models,'light').pack()
        elif self.params.get('mode')!='names':
            button(center,'Искать по имени файла',self.by_name,'light').pack()
        button(center,'Сбросить условия',self.reset).pack(pady=u(4))

    def by_name(self):
        self.mode.set('По имени файла')
        self.change_mode()

    def present(self,res):
        self.page_data=res
        self.items=res['hits']
        if 'pool' in res:
            self.found.configure(text=res['kind'])
            if self.items:
                self.quick_banner()
                self.note('Показана выборка. Для проверки итогов за период откройте полный отчёт.'
                          if res['kind']=='По дате' else 'Показана выборка, до 60 записей. Для всех точных совпадений выберите «По тексту».')
            else:
                self.no_results('В локальном индексе не удалось подобрать записи. Проверьте дату, часть слова или фильтры.')
                return
        if not self.items:
            self.no_results('Проверьте написание, папку и фильтры. Для фрагмента исходного кода попробуйте режим «Код / фраза».')
            return
        n,off=res['total'],res['offset']
        mode=self.params['mode']
        self.found.configure(text=res.get('kind') or {'names':'Файлы','semantic':'По смыслу'}.get(mode,'Результаты'))
        self.badge.configure(text=fmt(n))
        self.range.configure(text=f'{fmt(off+1)}–{fmt(off+len(self.items))}  из  {fmt(n)}')
        if mode in ('text','literal') and not self.exporting:
            self.export.configure(state='normal')
        else:
            self.export.configure(state='disabled')
        self.prev.configure(state='normal' if off else 'disabled')
        self.next.configure(state='normal' if off+len(self.items)<n else 'disabled')
        self.draw_list()
        self.list.yview_moveto(0)
        self.choose(0)

    def resize_list(self,event):
        if self.last_width!=event.width:
            self.last_width=event.width
            if self.items:
                self.draw_list()
            elif self.list.find_withtag('empty'):
                self.list.coords('empty',event.width//2,u(46))

    def draw_list(self):
        c=self.list
        c.delete('all')
        c.configure(scrollregion=(0,0,c.winfo_width(),len(self.items)*self.row_h))
        self.painted=self.selected
        for i in range(len(self.items)):
            self.draw_row(i)

    def draw_row(self,i):
        if not 0<=i<len(self.items):
            return
        c=self.list
        tag='result'+str(i)
        c.delete(tag)
        w,h=c.winfo_width(),self.row_h
        if w<u(100):
            return
        y=i*h
        d=self.items[i]
        chosen=i==self.selected
        if chosen or i==self.list_hover:
            rounded(c,u(4),y+u(4),w-u(14),h-u(8),u(11),MINT if chosen else HOVER,
                    BLUE_EDGE if chosen else None,tags=(tag,))
        elif i+1<len(self.items):
            c.create_line(u(18),y+h-1,w-u(22),y+h-1,fill=LINE,tags=tag)
        name=Path(d['name']).name
        c.create_image(u(36),y+u(36),image=icon(c,file_icon(name),36),tags=tag)
        def line(x,dy,content,color,size,bold=False,right=28):
            s=fit(c,content,w-u(x+right),size,bold)
            c.create_text(u(x),y+u(dy),text=s,anchor='w',font=ft(size,bold),fill=color,tags=tag)
        line(65,25,name,DARK if chosen else INK,14,True,45 if chosen else 24)
        if chosen:
            c.create_image(w-u(29),y+u(36),image=icon(c,'next',18,'blue'),tags=tag)
        info='   ·   '.join(x for x in (d['tag'],position(d)) if x)
        line(65,47,info,SOFT,12,False,44 if chosen else 24)
        brief=self.result_line(d,w-u(47))
        line(19,75,brief,INK if chosen else SOFT,13)

    def result_line(self,d,width):
        # Keep the actual match in view, even on a narrow panel.
        if self.params['mode']=='names':
            return fit(self.list,d['name'],width,13,tail=True)
        if not d['pairs']:
            return ''
        first=d['pairs'][0]
        if first[0] in ('Текст','#text','Код') or len(first[1])>48:
            text=first[1]
            terms=self.page_data.get('terms',[]) if first[2] else []
            word=next((x for x in terms if x and x.casefold() in text.casefold()),None)
            if word:
                idx=text.casefold().find(word.casefold())
                start=text.rfind('\n',0,idx)+1
                end=text.find('\n',idx+len(word))
                line=text[start:end if end!=-1 else None]
                before=one(line[:idx-start])
                value=one(line[idx-start:])
                if before:
                    f=metrics(self.list,13)
                    space=width-f.measure(one(word)+' …')
                    if f.measure(before)>space:
                        before=fit(self.list,before,max(0,space),13,tail=True) if space>u(20) else ''
                    if before and line[idx-start-1].isspace():
                        before+=' '
                return before+value
            return (first[0]+' = ' if first[0] not in ('Текст','#text','Код') else '')+one(text)
        parts=[]
        seen=set()
        f=metrics(self.list,13)
        for k,v,_ in d['pairs']:
            if v and v in seen:
                continue
            piece=k+' = '+(v if v else '""')
            candidate='   ·   '.join(parts+[piece])
            if parts and f.measure(candidate)>width:
                continue
            parts.append(piece)
            seen.add(v)
            if len(parts)==2:
                break
        return '   ·   '.join(parts)

    def row_at(self,y):
        return int(self.list.canvasy(y)//self.row_h)

    def list_click(self,e):
        self.list.focus_set()
        self.choose(self.row_at(e.y))
        return 'break'

    def list_motion(self,e):
        self.hover_row(self.row_at(e.y))

    def hover_row(self,i):
        if i>=len(self.items):
            i=-1
        if i!=self.list_hover:
            old=self.list_hover
            self.list_hover=i
            self.list.configure(cursor='hand2' if i>=0 else 'arrow')
            self.draw_row(old)
            self.draw_row(i)

    def _wheel(self,event):
        if event.num in (4,5):
            n=-1 if event.num==4 else 1
        elif event.delta:
            n=-int(event.delta/120) or (-1 if event.delta>0 else 1)
        else:
            return
        self.list.yview_scroll(n*u(54),'units')
        self.list_motion(event)
        return 'break'

    def highlight_row(self):
        old=self.painted
        self.painted=self.selected
        self.draw_row(old)
        if old!=self.selected:
            self.draw_row(self.selected)

    def see_selected(self):
        if self.selected<0:
            return
        top=self.list.canvasy(0)
        h=self.list.winfo_height()
        start=self.selected*self.row_h
        if start<top or start+self.row_h>top+h:
            p=start if start<top else max(0,start+self.row_h-h)
            self.list.yview_moveto(p/(len(self.items)*self.row_h))

    def step(self,delta):
        self.choose(self.selected+delta)
        self.see_selected()
        return 'break'


    def turn(self,delta):
        r=self.page_data
        if r:
            offset=r['offset']+delta*r['page']
            if 'pool' in r:
                self.cancel_rank()
                self.present(shortlist.page(r,offset))
            else:
                self.search(offset,self.params)

    def choose(self,i):
        if i<0 or i>=len(self.items):
            return
        self.bump('answer')
        self.selected=i
        self.highlight_row()
        self.chosen=None
        clear(self.right)
        ident=self.items[i]['id']
        self.thread('detail',lambda:self.idx.detail(ident),self.inspect)

    def location(self,d):
        base=next((r['path'] for r in self.status['roots'] if r['id']==d['root']),None)
        if base is None:
            # A new folder can become searchable before the scan completes.
            with self.idx.db() as c:
                row=c.execute('SELECT path FROM roots WHERE id=?',(d['root'],)).fetchone()
            if not row:
                raise ValueError('Папка уже удалена из индекса. Повторите поиск.')
            base=row[0]
        return Path(base)/d['name']

    def open_folder(self,d):
        try:
            reveal(self.location(d))
        except (ValueError,OSError) as exc:
            self.error(exc)

    def inspect(self,d,tab=None):
        self.chosen=d
        if tab is None:
            tab='fields' if d['id']<0 or d['name'].lower().endswith(('.xml','.zip','.csv','.tsv','.xls','.xlsx','.xlsm','.ods')) else 'raw'
        clear(self.right)
        self.current_tab=tab
        head=frame(self.right)
        head.pack(fill='x',padx=u(16),pady=(u(15),u(12)))
        glyph(head,file_icon(d['name']),40).pack(side='left',padx=(0,u(12)))
        button(head,'',lambda:self.open_folder(d),'outline',icon='folder',padx=9,pady=9,
               hint='Показать в папке').pack(side='right',padx=(u(6),0))
        button(head,'',lambda:self.copy(str(self.location(d))),'outline',icon='copy',padx=9,pady=9,
               hint='Скопировать путь к файлу').pack(side='right')
        about=frame(head)
        about.pack(fill='x',expand=True,padx=(0,u(8)))
        filename=label(about,'',17,b=True,width=1)
        filename.pack(fill='x')
        match=self.items[self.selected]
        lead=' · '.join(x for x in (d['tag'],position(match)) if x)
        path=d['path']
        if path.startswith('/') and len(path.split('/'))>4:
            path='…/'+'/'.join(path.split('/')[-3:])
        subtitle=' · '.join(x for x in (lead,path) if x)
        sub=label(about,'',12,SOFT,width=1)
        sub.pack(fill='x',pady=(u(4),0))
        if d['path']:
            sub.configure(cursor='hand2')
            sub.bind('<Button-1>',lambda e:self.copy(d['path']))
        def adjust(event):
            filename.configure(text=fit(filename,Path(d['name']).name,event.width-2,17,True))
            sub.configure(text=fit(sub,subtitle,event.width-2,12))
        about.bind('<Configure>',adjust)
        nav=frame(self.right)
        nav.pack(fill='x',padx=u(10))

        tabs=[('fields','Поля'),('raw','Фрагмент'),('ask','Спросить ИИ')]
        if d['id']<0:
            tabs=[('fields','О файле')]
            if d['name'].lower().endswith(('.png','.jpg','.jpeg','.webp')):
                tabs.append(('image','Прочитать изображение'))
            else:
                tabs.append(('content','Найти внутри'))
        for code,title in tabs:
            def activate(code=code):
                if code=='content':
                    self.file.set(d['name'])
                    self.folder.set(next(k for k,v in self.folder_ids.items() if v==d['root']))
                    self.query.set('')
                    self.tag.set('')
                    self.mode.set('По тексту')
                    if not self.filter_visible:
                        self.toggle()
                    self.search()
                elif code!=self.current_tab:
                    self.bump('answer')
                    self.inspect(d,code)
            symbol={'fields':'fields','raw':'code','ask':'spark','image':'image','content':'search'}[code]
            button(nav,title,activate,'tab-on' if tab==code else 'tab',icon=symbol,
                   tone='iris' if code in ('ask','image') and tab!=code else None,
                   padx=12,pady=11).pack(side='left',padx=(0,u(3)))
        rule(self.right,padx=u(5))

        if tab in ('ask','image'):
            self.qa(d,tab)
            return
        if tab=='raw':
            actions=frame(self.right)
            actions.pack(fill='x',side='bottom',padx=u(10),pady=u(3))
            button(actions,'Копировать',lambda:self.copy(d['raw']),'flat',icon='copy',pady=6).pack(side='right')
            if d['name'].lower().endswith(('.xml','.zip')):
                label(actions,'Восстановленный XML',12,SOFT).pack(side='left',padx=u(6))
            t=block(self.right,mono=True)
            raw=d['raw'][:200000]
            if d['path'].startswith(('Строка ', 'Строки ')) or ' / Строки ' in d['path']:
                t.tag_configure('linenumber',foreground=MUTED,font=ft(13,False,True))
                for i,part in enumerate(raw.split('\n')):
                    if i:
                        t.insert('end','\n')
                    t.insert('end',str(d['line']+i).rjust(3)+'  ', 'linenumber')
                    self.mark(t,part)
            else:
                self.mark(t,raw)
            if len(d['raw'])>200000:
                t.insert('end','\n\nПоказаны первые 200 000 символов. Кнопка копирует весь фрагмент.','muted')
        else:
            anchor=next(((k,v) for k,v in d['fields']+d['context'] if k.lower() in ('bankaccid','uniclientcode') and v and len(v)<120),None)
            if anchor:
                more=frame(self.right)
                more.pack(side='bottom',fill='x',padx=u(8),pady=(0,u(5)))
                rule(more,padx=u(5))
                link=button(more,'Все записи по '+snip('='.join(anchor),38),lambda:self.field(*anchor,True),
                            'flat',icon='search',size=13,pady=8)
                link.pack(anchor='w',pady=(u(6),0))
                more.bind('<Configure>',lambda e:link.configure(text=fit(link,'Все записи по '+'='.join(anchor),e.width-u(55),13,True)))
            t=block(self.right)
            t.configure(tabs=(u(190),),spacing1=u(5),spacing3=u(5),padx=u(20),pady=u(8))
            t.tag_configure('number',foreground=MUTED,font=ft(13))
            for fields,scope,title in [(d['fields'],'self','Поля записи'),(d['context'],'parent','Родительские поля')]:
                if not fields:
                    continue
                t.insert('end',title,'caption')
                t.insert('end','    '+fmt(len(fields))+'\n','number')

                for i,(k,v) in enumerate(fields):
                    tag=f'{scope}_{i}'
                    can_filter=d['id']>0 and len(k)+len(v)<1150 and '\n' not in k+v and '\r' not in k+v
                    t.insert('end',snip(k,130),('key' if can_filter else 'muted',tag))
                    if can_filter:
                        others=d['context'] if scope=='self' else d['fields']
                        field=scope+':'+k if any(x[0].lower()==k.lower() for x in others) else k
                        bindlink(t,tag,lambda k=field,v=v:self.field(k,v))
                    t.insert('end','\t' if metrics(t,13,False,True).measure(k[:30])<u(178) else '    ')
                    is_hit=any(a.casefold() in (k.casefold(),scope+':'+k.casefold()) and b.casefold()==v.casefold() for a,b in self.page_data['pairs'])
                    self.mark(t,snip(v,5000) or 'пусто',is_hit)
                    t.insert('end','\n')
        t.configure(state='disabled')
        self.detail_text=t

    def mark(self,t,text,exact=False):
        if exact:
            t.insert('end',text,'hit')
            return
        terms=[] if self.page_data.get('semantic') else self.page_data.get('terms',[])
        if not terms:
            t.insert('end',text)
            return
        pos=0
        for n,m in enumerate(re.finditer('|'.join(re.escape(v) for v in terms if v),text,re.I)):
            if n>300:
                break
            t.insert('end',text[pos:m.start()])
            t.insert('end',m.group(),'hit')
            pos=m.end()
        t.insert('end',text[pos:])

    def field(self,k,v,fresh=False):
        previous=self.query.get() if not fresh and self.mode.get()=='По тексту' else ''
        query=(previous+' '+quote(k)+'='+quote(v)).strip()
        if len(query)>1200:
            self.note('Слишком длинное условие.',True)
            return
        self.query.set(query)
        self.mode.set('По тексту')
        if fresh:
            self.tag.set('')
            self.file.set('')
        self.search()


    def qa(self,d,tab):
        pane=frame(self.right)
        pane.pack(fill='both',expand=True,padx=u(15),pady=u(11))
        image=tab=='image'
        selected=self.status.get('chat') or self.auto_chat
        if not selected or (self.model_names and selected not in self.chat_names):
            glyph(pane,'tile-ai',48).pack(anchor='w',pady=(u(10),u(4)))
            label(pane,'Выберите локальную модель',17,b=True).pack(anchor='w',pady=(u(10),u(6)))
            label(pane,'В настройках Ollama укажите модель для ответов и нажмите «Сохранить».',14,SOFT,
                  wraplength=u(390)).pack(anchor='w',pady=u(7))
            button(pane,'Настроить Ollama',self.models,'main',icon='chip').pack(anchor='w',pady=u(8))
            return
        label(pane,'Локальная модель   ·   '+snip(selected,48),13,SOFT).pack(anchor='w',pady=(0,u(8)))
        if image:
            label(pane,'Модель с поддержкой изображений прочитает выбранный файл. '
                  'Результат не сохраняется в индексе.',14,SOFT,wraplength=u(400)).pack(anchor='w',pady=u(7))
        else:
            box=Surface(pane,fill=PALE,pad=6,r=10)
            box.pack(fill='x')
            self.question=tk.Text(box.body,bg=PALE,fg=INK,font=ft(14),height=3,width=12,wrap='word',
                                  bd=0,highlightthickness=0,padx=u(5),pady=u(3),undo=True)
            self.question.pack(fill='x')
            box.focus_ring(self.question)

            self.question.bind('<Control-Return>',lambda e:(ask(),'break')[1])
            if self.params.get('mode')=='semantic':
                self.question.insert('1.0',self.page_data.get('question') or ' '.join(self.page_data['terms']))
            self.question.focus_set()
        actions=frame(pane)
        actions.pack(fill='x',pady=u(10))
        one_only='Эта запись'
        many=f'Первые на странице ({min(len(self.items),8)})'
        self.scope=tk.StringVar(value=many if len(self.items)>1 and self.params.get('mode')=='semantic' else one_only)
        if not image and len(self.items)>1:
            combo(actions,self.scope,[one_only,many],22).pack(side='left')
        answer=block(pane)
        answer.configure(state='disabled')
        def render(text,refs=None,items=None):
            answer.configure(state='normal')
            answer.delete('1.0','end')
            if self.page_data.get('kind') and not image:
                answer.insert('end','ИИ видит до 8 записей. Суммы по всей папке здесь не рассчитываются.\n\n','muted')
            answer.insert('end',text)
            if refs:
                answer.insert('end','\n\nПроверить по источникам\n','caption')
                for i in refs:
                    record=items[i-1]
                    tag='ref'+str(i)
                    answer.insert('end',f'[{i}] {record["name"]}   {position(record)}\n',('link',tag))
                    bindlink(answer,tag,lambda r=record:self.open_reference(r))
            answer.configure(state='disabled')
            self.ask_button.configure(state='normal')
        def ask():
            if self.ask_button['state']=='disabled':
                return
            if image:
                path=self.location(d)
                def perform():
                    from image_reader import recognize
                    return recognize(path,selected)
                callback=lambda result:render(result)
            else:
                q=self.question.get('1.0','end-1c').strip()
                if not q:
                    self.question.focus_set()
                    render('Напишите вопрос о найденных записях.')
                    return
                rows=self.items[:8] if self.scope.get()==many else [d]
                request=dict(model=selected,question=q,ids=[h['id'] for h in rows])
                perform=lambda:self.idx.ask(request)
                callback=lambda result:render(result['text'],result['refs'],rows)
            render('Модель обрабатывает запрос…')
            self.ask_button.configure(state='disabled')
            self.thread('answer',perform,callback,render)
        self.ask_button=button(actions,'Распознать текст' if image else 'Спросить',ask,'main',icon='send')
        self.ask_button.pack(side='right')
        self.answer_text=answer
        render('Проверьте коды и суммы по оригиналу. Модель может ошибаться.')

    def open_reference(self,record):
        for i,row in enumerate(self.items):
            if row['id']==record['id']:
                self.choose(i)
                self.see_selected()
                return

    def export_csv(self):
        path=filedialog.asksaveasfilename(parent=self.root,title='Сохранить все результаты',
                 filetypes=[('CSV','*.csv')],initialfile='Folio_results.csv',defaultextension='.csv')
        if not path:
            return
        self.exporting=True
        self.export.configure(state='disabled')
        p=self.params.copy()
        self.note('Сохраняю результаты поиска…')
        def finished(err=None):
            self.exporting=False
            if self.stage=='work' and self.items and self.params['mode'] in ('text','literal'):
                self.export.configure(state='normal')
            if err:
                self.error(err)
            else:
                self.note('Сохранено в '+path)
        self.thread('export',lambda:save_csv(self.idx,p,Path(path)),finished,finished)

    def add(self):
        path=filedialog.askdirectory(parent=self.dlg or self.root,title='Папка с документами или кодом',mustexist=True)
        if path:
            self.run_job('scan',dict(path=path))

    def demo(self):
        self.run_job('scan',dict(path=str(HOME/'Demo')),demo=True)

    def run_job(self,action,p,demo=False):
        if self.active_job or self.exporting:
            self.note('Дождитесь окончания операции.',True)
            return
        if action=='scan' and not p and not self.status['roots']:
            self.add()
            return
        try:
            self.idx.start(action,p)
        except Exception as exc:
            self.error(exc)
            return
        if self.rank_cancel is not None:
            self.cancel_rank()
            self.quick_banner()
        self.dismiss()
        self.active_job=action
        self.job_model=p.get('model','')
        self.is_demo=demo
        self.job_start=time.monotonic()
        self.preview_open=False
        self.preview_pending=False
        self.stop_button.pack_forget()
        self.live_button.pack_forget()
        self.job_tip.pack_forget()
        if action in ('scan','vectors'):
            self.stop_button.configure(state='normal')
            self.stop_button.pack(side='right',padx=(u(4),0))
        if action=='scan':
            self.live_button.configure(state='disabled')
            self.live_button.pack(side='right',padx=u(5))
        self.job_tip.pack(side='left',fill='x',expand=True,padx=(u(11),u(3)))
        self.counts.pack_forget()
        self.display_job()
        self.note('')
        self.refresh_button.configure(state='disabled')
        self.render_job(self.idx.job.copy())
        self.poll_timer=self.root.after(70,self.poll)

    def display_job(self):
        self.job_box.place_forget()
        self.job_box.pack_forget()
        self.compact_job=self.stage!='welcome'
        if self.compact_job:
            self.job_detail.pack_forget()
            self.job_tip.pack_forget()
            self.job_tip.pack(side='left',fill='x',expand=True,padx=(u(11),u(3)))
        else:
            self.job_detail.pack(side='top',before=self.stop_button if self.stop_button.winfo_manager() else self.job_tip,
                                 fill='x',padx=u(11),pady=(u(3),u(8)))
        if self.stage=='welcome':
            self.main.pack_forget()
            self.job_box.place(relx=.5,rely=.49,anchor='center',width=u(735))
        else:
            if not self.main.winfo_manager():
                self.main.pack(fill='both',expand=True,padx=u(26),pady=(u(21),0))
            self.job_box.pack(side='bottom',before=self.main,fill='x',padx=u(26),pady=(u(9),0))

    def preview_results(self):
        root=self.idx.job.get('active_root')
        if not root or self.active_job!='scan' or self.preview_pending:
            return
        self.preview_pending=True
        self.live_button.configure(state='disabled')
        def ready(status):
            self.preview_pending=False
            self.preview_open=True
            self.refresh(root,partial=status)
            self.live_button.pack_forget()
            self.display_job()
            self.note('Папка ещё обрабатывается. Повторите поиск клавишей Enter, чтобы увидеть новые записи.')
        def failed(message):
            self.preview_pending=False
            self.note(message,True)
        self.thread('preview',self.idx.status,ready,failed)

    def stop(self):
        self.idx.cancel.set()
        self.stop_button.configure(state='disabled')
        self.live_button.configure(state='disabled')
        self.job_tip.configure(text='Останавливаю…')
        self.note('Сохраняю полностью прочитанные файлы…' if self.active_job=='scan' else 'Остановка после текущей операции…')

    @staticmethod
    def elapsed(seconds):
        minutes,s=divmod(int(max(0,seconds)),60)
        return f'{minutes//60}:{minutes%60:02}:{s:02}' if minutes>=60 else f'{minutes:02}:{s:02}'

    def render_job(self,j):
        n,total=j.get('done',0),j.get('total',0)
        elapsed=time.monotonic()-self.job_start
        self.job_clock.configure(text=self.elapsed(elapsed))
        walking=j.get('phase')=='walk'
        bar=self.meter
        w,h=bar.winfo_width(),bar.winfo_height()
        bar.delete('all')
        rounded(bar,0,0,w,h,h//2,MINT)
        if total and not walking:
            offset,length=0,min(w,round(w*n/total))
        else:
            length=w//5
            offset=int((w-length)*abs((elapsed*.7)%2-1))
        rounded(bar,offset,0,length,h,h//2,ACCENT,outside=MINT)
        title='Подготовка'
        detail=j.get('label','')
        tip=''
        if self.active_job=='scan':
            tip='Чтение файлов и запись индекса выполняются на CPU'
            if walking:
                title='Обход папки   ·   Найдено файлов — '+fmt(j['discovered'])
            elif total:
                title=f'Проверено файлов   {fmt(n)} из {fmt(total)}    ·    {100*n//total}%'
                records=j.get('records',0)
                if records:
                    title+=f'    ·    Записей   {fmt(records)}'
                if self.preview_open:
                    tip='Доступны уже сохранённые файлы. Нажмите Enter для нового поиска.'
                elif j.get('committed'):
                    tip='Можно искать в уже сохранённых файлах'
                    if not self.preview_pending and not self.idx.cancel.is_set():
                        self.live_button.configure(state='normal')
                if j.get('errors'):
                    title+='    ·    Ошибок   '+fmt(j['errors'])
        elif self.active_job=='vectors':
            title=f'Векторный индекс   ·   {fmt(n)} из {fmt(total)}' if total else 'Векторный индекс'
            tip='Модели обрабатывают фрагменты в локальной Ollama'
            if j.get('reused'):
                detail=f'Повторно использовано векторов — {fmt(j["reused"])}'
            recovery=ai.embedding_note(self.job_model)
            if recovery:
                detail=recovery+' '+detail
        else:
            title='Обновление индекса'
        def trimmed(control,text,tail=False,size=13,b=False):
            width=control.winfo_width()
            control.configure(text=fit(control,text,width-2,size,b,tail=tail) if width>10 else snip(text,85))
        trimmed(self.job_heading,title,False,15,True)
        trimmed(self.job_detail,detail,True)
        if not self.idx.cancel.is_set():
            trimmed(self.job_tip,detail if self.compact_job else tip,self.compact_job,12)

    def poll(self):
        self.poll_timer=None
        j=self.idx.job.copy()
        if j['active']:
            self.render_job(j)
            self.poll_timer=self.root.after(180,self.poll)
            return
        self.bump('preview')
        action=self.active_job
        self.active_job=''
        self.job_box.place_forget()
        self.job_box.pack_forget()
        if not self.main.winfo_manager():
            self.main.pack(fill='both',expand=True,padx=u(26),pady=(u(21),0))
        self.counts.pack(side='right',before=self.footer,padx=(u(12),0))
        self.refresh(None if self.preview_open else j.get('added'),self.is_demo)
        if j.get('error'):
            self.error(j['error'])
        elif j.get('errors'):
            self.note('Есть ошибки чтения. Подробности в разделе «Папки».',True)
        elif j.get('message'):
            self.note(j['message'])
        elif action=='scan':
            self.note(f'Проверено файлов — {fmt(j["done"])}. Изменений — {fmt(j["changed"])}. Время — {self.elapsed(time.monotonic()-self.job_start)}.')
        else:
            self.note('Готово')


    def discover(self):
        self.model_message='Проверяю подключение…'
        def apply(catalog,message=None):
            names=self.model_names=list(catalog)
            self.chat_names,self.embed_names=role_lists(catalog)
            chat=suggest_models(self.chat_names)[0]
            self.recommended_embed=suggest_models(self.embed_names)[1]
            self.auto_chat=chat if not self.status.get('chat_configured') else ''
            active=self.status.get('chat') or self.auto_chat
            self.model_message=message or ('Моделей на компьютере — '+str(len(names)) if names else
                'Ollama подключена. Установленные локальные модели пока не найдены.')
            txt='Ollama   ·   '+snip(active,19) if active in self.chat_names else 'Ollama'
            self.ollama_button.configure(text=txt,tone='good' if names else 'ink')
            if self.dlg and self.dialogue=='models':
                self.fill_models()
        self.thread('models',ai.model_catalog,apply,lambda msg:apply({},msg))

    def embedding_choice(self):
        # A previous release allowed a chat-only model in the search slot.
        options=(self.stored_embed,self.status['model'],self.recommended_embed)
        return next((name for name in options if name in self.embed_names),'')

    def dismiss(self):
        if self.dlg is not None:
            self.dlg.destroy()
            self.dlg=None

    def dialog(self,kind,title,w=650,h=490):
        self.dismiss()
        self.dialogue=kind
        d=self.dlg=tk.Toplevel(self.root)
        d.withdraw()
        d.configure(bg=PAPER)
        d.title(title+'   /   Фолио')
        d.transient(self.root)
        width=min(u(w),self.root.winfo_screenwidth()-20)
        height=min(u(h),self.root.winfo_screenheight()-70)
        x=max(0,self.root.winfo_rootx()+(self.root.winfo_width()-width)//2)
        y=max(0,self.root.winfo_rooty()+(self.root.winfo_height()-height)//2)
        d.geometry(f'{width}x{height}+{x}+{y}')
        d.minsize(min(width,u(540)),min(height,u(410)))
        d.protocol('WM_DELETE_WINDOW',self.dismiss)
        d.bind('<Escape>',lambda e:self.dismiss())
        pane=frame(d)
        pane.pack(fill='both',expand=True,padx=u(22),pady=u(18))
        header=frame(pane)
        header.pack(fill='x',pady=(0,u(15)))
        glyph(header,{'help':'help','models':'chip','folders':'folders'}[kind],24,'blue').pack(side='left',padx=(0,u(10)))
        label(header,title,21,b=True).pack(side='left')
        d.deiconify()
        d.grab_set()
        return pane

    def models(self):
        self.model_pane=self.dialog('models','Модели Ollama',715,585)
        self.dlg.minsize(min(u(620),self.root.winfo_screenwidth()-20),
                         min(u(530),self.root.winfo_screenheight()-70))
        self.chat_gpu_choice=tk.StringVar(value=self.gpu_chat)
        self.embed_gpu_choice=tk.StringVar(value=self.gpu_embed)
        self.chat_choice=tk.StringVar()
        self.embed_choice=tk.StringVar()
        self.choice_changed=False
        self.discover()
        self.fill_models()

    def fill_models(self):
        pane=self.model_pane
        if hasattr(self,'model_area') and self.model_area.winfo_exists():
            self.model_area.destroy()
        p=self.model_area=frame(pane)
        p.pack(fill='both',expand=True)
        if not self.choice_changed or self.chat_choice.get() not in [DISABLED,*self.chat_names]:
            chat=self.status['chat'] or self.auto_chat
            self.chat_choice.set(chat if chat in self.chat_names or not self.model_names and chat else DISABLED)
        if not self.choice_changed or self.embed_choice.get() not in self.embed_names:
            prompt='Выберите модель эмбеддингов' if self.embed_names else 'Нет модели для поиска'
            self.embed_choice.set(self.embedding_choice() or prompt)
        row=frame(p)
        row.pack(fill='x')
        button(row,'Обновить список',self.discover,'light',icon='reload',size=13).pack(side='right')
        label(row,self.model_message,13,SOFT,wraplength=u(397)).pack(side='left')
        self.test_controls=[]
        def changed(event):
            self.choice_changed=True
            self.test_label.configure(text='Число задаёт, сколько слоёв запросить на GPU. «Авто» подбирает по памяти. Нажмите «Тест».',fg=SOFT)
        def model_row(title,role,model,gpu,choices):
            label(p,title,14,b=True).pack(anchor='w',pady=(u(12),u(5)))
            line=frame(p)
            line.pack(fill='x')
            test=button(line,'Тест',lambda:self.test_model(role,model.get(),gpu.get()),
                        'outline',icon='play',pady=10,size=13,hint='Проверить модель на учебных данных')
            test.pack(side='right',padx=(u(9),0))
            self.test_controls.append(test)
            for var,values,width in [(gpu,list(GPU_MODES),15),(model,choices,18)]:
                box=Surface(line,pad=4,r=9)
                if var is gpu:
                    box.pack(side='right',padx=(u(8),0))
                else:
                    box.pack(fill='x',expand=True)
                ctrl=combo(box.body,var,values,width)
                ctrl.pack(fill='x',padx=u(4))
                box.focus_ring(ctrl)
                ctrl.bind('<<ComboboxSelected>>',changed)
        model_row('Ответы по документам и коду','chat',self.chat_choice,self.chat_gpu_choice,[DISABLED,*self.chat_names])
        model_row('Поиск по смыслу','embed',self.embed_choice,self.embed_gpu_choice,self.embed_names)
        block=Surface(p,pad=6,fill=PALE,edge=LINE,r=10)
        block.pack(fill='x',pady=(u(11),u(3)))
        self.more_test=button(block.body,'Подробнее',self.show_test,'flat',size=12,padx=6)
        self.test_label=label(block.body,'',13,SOFT,wraplength=u(485))
        self.test_label.pack(fill='x',padx=u(6),pady=u(3))
        tip='«Авто» подбирает слои по памяти. Число задаёт количество слоёв на GPU. Для SQL есть отдельные настройки в окне ассистента.'
        if self.model_names and not self.embed_names:
            tip='Для поиска по смыслу нужна модель эмбеддингов, например bge-m3. Поиск по тексту и дате уже доступен.'
        elif self.stored_embed in self.model_names and self.stored_embed not in self.embed_names:
            tip='Прежняя модель не подходит для поиска. Проверьте выбор во второй строке и нажмите «Сохранить».'
        self.test_label.configure(text=tip)
        if self.test_report:
            self.more_test.pack(side='right',before=self.test_label,padx=u(5))
        if self.probing:
            self.probe_busy(True)
        n=self.status['vectors']
        label(p,f'Векторы   {fmt(n)} из {fmt(self.total)}   ·   '+(snip(self.status['model'],35) or 'индекс ещё не создан'),
              13,SOFT).pack(anchor='w',pady=u(8))
        buttons=frame(p)
        buttons.pack(fill='x')
        button(buttons,'Дополнить индекс' if n else 'Создать индекс',self.vector_job,'light',size=13).pack(side='left')
        if n:
            button(buttons,'Перестроить',lambda:self.vector_job(True),size=13).pack(side='left',padx=u(8))
            button(buttons,'Удалить векторы',self.forget_vectors,'red',size=13).pack(side='left')
        bottom=frame(p)
        bottom.pack(side='bottom',fill='x')
        button(bottom,'Сохранить',self.save_models,'main').pack(side='right')
        button(bottom,'Закрыть',self.dismiss,'quiet').pack(side='right',padx=u(6))
        label(p,'Для поиска без полного индекса сохраните модель и введите запрос с датой или ключевыми словами в режиме «По смыслу».',
              13,SOFT,wraplength=u(555)).pack(anchor='w',pady=u(10))

    def show_test(self):
        if self.test_report:
            messagebox.showinfo('Проверка локальной модели',self.test_report,parent=self.dlg or self.root)

    def probe_busy(self,active):
        for ctrl in self.test_controls:
            ctrl.configure(state='disabled' if active else 'normal')
        if active:
            self.test_label.configure(text='Загружаю модель и проверяю скорость…',fg=DARK)

    def test_model(self,role,model,gpu):
        if self.probing:
            return
        if self.active_job=='vectors':
            self.test_label.configure(text='Дождитесь окончания создания векторов.',fg=RED)
            return
        if not model or model==DISABLED or model not in (self.embed_names if role=='embed' else self.chat_names):
            self.test_label.configure(text='Сначала выберите установленную модель в этой строке.',fg=RED)
            return
        self.probing=True
        self.probe_busy(True)
        self.more_test.pack_forget()
        self.test_report=''
        gpu_value=GPU_MODES[gpu]
        def work():
            try:
                result=ai.probe(model,role,gpu_value)
            except ai.OllamaError as exc:
                return str(exc),True,ai.version()
            return result,False,''
        def finished(out):
            text,error,version=out
            self.probing=False
            info=(model+' · выбрано «'+gpu+'»\n\n'+text)
            if version:
                info+='\n\nВерсия Ollama — '+version+r'. Журнал Windows находится в %LOCALAPPDATA%\Ollama\server.log.'
            self.test_report=info
            if self.dlg and self.dialogue=='models':
                self.probe_busy(False)
                msg=snip(model,24)+'  ·  '+text
                if (not error and role=='embed' and model==self.embed_choice.get()
                        and self.embed_gpu_choice.get()==gpu and ai.embedding_cpu_fallback(model,gpu_value)):
                    self.embed_gpu_choice.set('Только CPU')
                    self.choice_changed=True
                    msg='На CPU тест прошёл. Нажмите «Сохранить», чтобы оставить этот режим для поиска.'
                self.more_test.pack(side='right',before=self.test_label,padx=u(5))
                self.test_label.configure(text=snip(msg,156),fg=RED if error else DARK)
        self.thread('test_model',work,finished,lambda msg:finished((msg,True,'')))


    def save_models(self,close=True):
        choice=self.chat_choice.get()
        chat='' if choice==DISABLED else choice
        if chat and chat not in self.chat_names and (self.model_names or chat!=self.status.get('chat')):
            self.error('Выберите установленную модель. Если загрузка завершена, обновите список.')
            return False
        if self.active_job:
            self.error('Сначала завершите обновление индекса.')
            return False
        embed=self.embed_choice.get()
        if embed in self.model_names and embed not in self.embed_names:
            self.error('В строке «Поиск по смыслу» выберите модель эмбеддингов, например bge-m3.')
            return False
        if embed not in self.embed_names:
            embed=self.stored_embed if self.stored_embed not in self.model_names else ''
        gc=self.chat_gpu_choice.get()
        ge=self.embed_gpu_choice.get()
        with self.idx.db() as c:
            c.executemany("INSERT OR REPLACE INTO config VALUES(?,?)",[
                ('chat',chat),('gpu_chat',str(GPU_MODES[gc])),('gpu_embed',str(GPU_MODES[ge])),('embed_choice',embed)])
        self.gpu_chat,self.gpu_embed=gc,ge
        self.stored_embed=embed
        ai.set_gpu(GPU_MODES[gc],GPU_MODES[ge])
        self.status.update(chat=chat,chat_configured=True)
        self.auto_chat=''
        if close:
            self.dismiss()
        self.discover()
        if self.stage=='work' and self.chosen and self.current_tab in ('ask','image'):
            self.bump('answer')
            self.inspect(self.chosen,self.current_tab)
        self.note('Выбор модели сохранён.')
        return True

    def vector_job(self,force=False):
        if self.probing:
            self.error('Дождитесь окончания теста модели.')
            return
        model=self.embed_choice.get()
        if model not in self.embed_names:
            self.error('Выберите установленную модель эмбеддингов, например bge-m3.')
            return
        if not self.total:
            self.error('Сначала добавьте папку с документами.')
            return
        todo=self.total if force or model!=self.status['model'] else self.total-self.status['vectors']
        if todo>=100000:
            warning=(f'Предстоит обработать {fmt(todo)} записей. Это может занять много времени и места на диске. '
                     'Для поиска с датой или ключевыми словами доступна небольшая выборка без полного индекса. '
                     'Запустить обработку всех оставшихся записей?')
            if not messagebox.askyesno('Полный векторный индекс',warning,parent=self.dlg,default='no'):
                return
        if self.status['vectors'] and (force or model!=self.status['model']):
            if not messagebox.askyesno('Векторы','Заменить текущий индекс векторов?',parent=self.dlg):
                return
        if self.save_models(False):
            self.run_job('vectors',dict(model=model,force=force))

    def forget_vectors(self):
        if messagebox.askyesno('Удалить векторы','Текстовый поиск останется доступен. Продолжить?',parent=self.dlg):
            self.run_job('clearvectors',{})


    def folders(self):
        p=self.dialog('folders','Папки и файлы',760,530)
        row=frame(p)
        row.pack(fill='x')
        button(row,'Добавить папку',self.add,'main',icon='add').pack(side='left')
        button(row,'Обновить всё',lambda:self.run_job('scan',{}),'light',icon='reload').pack(side='left',padx=u(10))
        button(row,'Открыть пример',self.demo,aftericon='arrow').pack(side='right')
        label(p,'Файлы остаются на месте. После изменений обновите индекс кнопкой «Обновить» или F5.',
              13,SOFT,wraplength=u(670)).pack(anchor='w',pady=(u(10),u(3)))
        bottom=frame(p)
        bottom.pack(side='bottom',fill='x',pady=(u(7),0))
        button(bottom,'Закрыть',self.dismiss,'light').pack(side='right')
        label(bottom,shortpath(str(self.idx.path),65),12,SOFT).pack(side='left')
        t=block(p)
        for r in self.status['roots']:
            t.image_create('end',image=icon(t,'folder',18,'blue'))
            t.insert('end','  '+r['path']+'\n','bold')
            line=f'Файлов  {fmt(r["files"])}     Записей  {fmt(r["records"])}     Только имя  {r["namesonly"]}     Ошибок  {r["errors"]}'
            t.insert('end',line+'\n','muted')
            if r['warning']:
                t.insert('end',r['warning']+'\n','red')
            for code,title in [('select','Искать здесь'),('scan','Обновить'),('force','Перечитать всё'),('remove','Убрать из индекса')]:
                tag=code+str(r['id'])
                t.insert('end',title,('link' if code!='remove' else 'red',tag))
                t.insert('end','     ')
                bindlink(t,tag,lambda code=code,r=r:self.folder_action(code,r))
            t.insert('end','\n\n')
        if not self.status['roots']:
            t.insert('end','Добавьте папку с файлами или откройте учебный пример.','muted')
        if self.status['errors']:
            t.insert('end','Ошибки чтения  ·  до 200 файлов\n','caption')
            for e in self.status['errors']:
                t.insert('end',str(self.location(e))+'\n','bold')
                t.insert('end',e['error']+'\n','red')
        t.configure(state='disabled')

    def folder_action(self,code,r):
        if code=='select':
            self.dismiss()
            self.refresh(new_root=r['id'])
        elif code=='remove':
            if messagebox.askyesno('Убрать папку из индекса','Убрать эту папку из поиска? Оригиналы останутся на диске.\n\n'+r['path'],parent=self.dlg):
                self.run_job('remove',dict(root=r['id']))
        elif code=='scan' or messagebox.askyesno('Перечитать файлы','Для этой папки нужно будет заново построить векторы. Продолжить?',parent=self.dlg):
            self.run_job('scan',dict(root=r['id'],force=code=='force'))

    def help(self):
        p=self.dialog('help','Как искать',670,535)
        button(p,'Понятно',self.dismiss,'main').pack(side='bottom',anchor='e',pady=(u(8),0))
        t=block(p)
        t.configure(spacing1=u(1),spacing3=u(1),padx=u(4))
        t.insert('end','Начните с кода, фразы или значения поля. Примеры можно нажать, если уже есть папки.\n','muted')
        for q,mode,desc in [
            ('CurrencyId=RUR','По тексту','Совпадение полного значения поля'),
            ('BankAccId=DEMO001 CurrencyId=CNY','По тексту','Два поля в одной ветке отчёта'),
            ('"Учебный центр"','По тексту','Фраза целиком'),
            ('client_id = 42','Код / фраза','Фрагмент с пробелами и знаками'),
            ('.pdf','По имени файла','Имена файлов и пути внутри папок')]:
            t.insert('end','\n'+q+'\n',('key',q))
            t.insert('end',desc+'\n','muted')
            bindlink(t,q,lambda q=q,m=mode:self.example(q,m))
        t.insert('end','\nПоля и файлы\n','bold')
        t.insert('end','Нажмите на имя поля, чтобы добавить условие поиска. Префикс self: ограничивает поиск самой записью, parent: — её родителями. Фильтры позволяют указать часть имени файла или тег. В режиме «По имени файла» доступны и двоичные файлы.\n')
        t.insert('end','\nМодели\n','bold')
        t.insert('end','Нажмите Ollama, чтобы проверить модели. Для вопросов по найденным записям достаточно диалоговой модели. Если полного векторного индекса нет, режим «По смыслу» сначала подберёт до 60 записей по дате, словам или полям. «Уточнить по смыслу» сравнивает только эту выборку в локальной модели. Для сравнения со всей базой создайте полный индекс и дополняйте его после обновления папок.\n')
        t.insert('end','\nКонфиденциальность\n','bold')
        t.insert('end','Индекс SQLite содержит текст и хранится без шифрования на компьютере. Подключайте только нужные папки. Нажатие «Спросить» передаёт фрагменты локальной Ollama. Фолио не запускает код из найденных файлов.')
        t.configure(state='disabled')

    def example(self,q,mode):
        if self.stage!='work':
            return
        self.dismiss()
        self.mode.set(mode)
        self.file.set('')
        self.tag.set('')
        self.query.set(q)
        self.search()

