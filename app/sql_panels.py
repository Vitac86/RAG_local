"""Local collection and conversation views inside the Folio workspace."""
from __future__ import annotations
import sqlite3
import tkinter as tk
from tkinter import messagebox
from visuals import (frame, label, button, glyph, rule, scrolling, u, ft, fit, PAPER, BG, INK,
                     DARK, SOFT, MINT, PALE, RED, LINE)
from sql_assistant import validate
from sql_workspace import read,put,checkbox

_TITLES={'history':'История диалогов','example':'Библиотека SQL','term':'Словарь'}
_ACTIONS={'answer':'Запрос','revision':'Правка','manual':'Снимок','template':'Шаблон',
          'format':'Формат','star':'Все поля','repeat':'Без правок','library':'Библиотека',
          'clarify':'Уточнение'}


def entry(parent,var):
    shell=frame(parent,PAPER,border=True)
    shell.pack(fill='x',pady=(u(4),u(8)))
    e=tk.Entry(shell,font=ft(14),textvariable=var,relief='flat',bg=PAPER,fg=INK,
               insertbackground=INK,highlightthickness=0,bd=0)
    e.pack(fill='x',padx=u(8),pady=u(7))
    return e


def editor(parent,mono=False,expand=True,lines=3):
    shell=frame(parent,PAPER,border=True)
    shell.pack(fill='both' if expand else 'x',expand=expand,pady=(u(5),u(10)))
    t=tk.Text(shell,font=ft(13,mono=mono),wrap='word',width=1,height=lines,bd=0,bg=PAPER,
              fg=INK,padx=u(10),pady=u(9),insertbackground=INK,undo=True,highlightthickness=0)
    t.pack(fill='both',expand=True)
    scrolling(shell,t)
    return t


class CollectionPanel:
    def __init__(self,owner,kind,seed=False):
        self.owner=owner
        self.kind=kind
        self.history=kind=='history'
        self.book=owner.book
        self.scope=owner.scope_key
        self.item=None
        self.rows=[]
        self.original=()
        self.win=w=frame(owner.win,BG)
        w.pack(fill='both',expand=True,padx=u(18),pady=(u(14),0))
        header=frame(w)
        header.pack(fill='x',pady=(0,u(10)))
        label(header,_TITLES[kind],19,b=True).pack(side='left')
        scope_name={'DB':'БД','TDB':'ПБД'}.get(owner.scope,'')
        origin=owner.source['text']+('  /  '+scope_name if scope_name else '')
        label(header,fit(w,origin,u(235),12),12,SOFT).pack(side='left',padx=u(14))
        button(header,'К редактору',lambda:owner.switch('editor'),'outline',icon='code',size=12).pack(side='right')
        base=frame(w)
        base.pack(fill='both',expand=True)
        side=frame(base,PAPER,border=True,width=u(304))
        side.pack(side='left',fill='y',padx=(0,u(12)))
        side.pack_propagate(False)
        search=frame(side)
        search.pack(fill='x',padx=u(12),pady=(u(12),0))
        self.query=tk.StringVar(w)
        label(search,'Поиск по тексту и SQL' if kind!='term' else 'Поиск по словарю',12,SOFT).pack(anchor='w')
        self.search=entry(search,self.query)
        if self.history:
            self.only=tk.BooleanVar(w,value=False)
            checkbox(search,'Только текущий диалог',self.only,self.reload).pack(anchor='w',pady=(0,u(6)))
        else:
            button(search,'Новый пример' if kind=='example' else 'Добавить термин',self.new,'light',
                   icon='add',size=13).pack(fill='x',pady=(0,u(8)))
        self.count=label(side,'',12,SOFT)
        self.count.pack(fill='x',padx=u(13),pady=u(5))
        holder=frame(side)
        holder.pack(fill='both',expand=True,padx=u(6),pady=u(5))
        self.list=tk.Listbox(holder,height=2,width=1,font=ft(13),bd=0,relief='flat',highlightthickness=0,
                            selectbackground=MINT,selectforeground=DARK,bg=PAPER,fg=INK,
                            selectborderwidth=u(5),activestyle='none',exportselection=False)
        self.list.pack(fill='both',expand=True)
        scrolling(holder,self.list)
        self.list.bind('<<ListboxSelect>>',self.choose)
        self.list.bind('<Double-Button-1>',lambda e:self.open() if kind!='term' else self.title_field.focus_set())
        self.query.trace_add('write',lambda *_:self.filter())
        right=frame(base,PAPER,border=True)
        right.pack(fill='both',expand=True)
        pane=frame(right)
        pane.pack(fill='both',expand=True,padx=u(16),pady=u(12))
        self.heading=label(pane,'',16,INK,True,width=1)
        self.heading.pack(fill='x',pady=(0,u(5)))
        foot=frame(pane)
        foot.pack(fill='x',side='bottom',pady=(u(5),0))
        if self.history:
            bar=frame(pane)
            bar.pack(fill='x',pady=(0,u(8)))
            checkbox(bar,'Хранить историю на диске',owner.recording,owner.save_prefs).pack(side='left')
            button(bar,'Очистить историю',self.clear,'red',size=12,padx=7,pady=5).pack(side='right')
            self.transcript=editor(pane)
            self.transcript.tag_configure('user',font=ft(13,True),foreground=DARK,spacing1=u(6))
            self.transcript.tag_configure('sub',foreground=SOFT,font=ft(12),spacing1=u(8))
            self.transcript.tag_configure('code',font=ft(13,mono=True),foreground=INK,background=PALE)
            self.transcript.tag_configure('focus',foreground='#137052',font=ft(13,True),spacing1=u(8))
            self.use_button=button(foot,'Восстановить',self.open,'main',size=12,padx=9)
            self.use_button.pack(side='right')
            self.compare=button(foot,'Сравнить с SQL',self.compare_current,'light',size=12,padx=8)
            self.compare.pack(side='right',padx=u(6))
            self.remove_btn=button(foot,'Удалить диалог',self.remove,'red',size=12,padx=6)
        else:
            self.title=tk.StringVar(w)
            label(pane,'Термин или сокращение' if kind=='term' else 'Название примера',12,SOFT).pack(anchor='w')
            self.title_field=entry(pane,self.title)
            label(pane,'Определение, коды и поля таблиц' if kind=='term' else 'Когда использовать пример',12,SOFT).pack(anchor='w')
            self.description=editor(pane,expand=kind=='term',lines=2)
            self.sql=None
            if kind=='example':
                label(pane,'Проверенный запрос SQL',12,SOFT).pack(anchor='w')
                self.sql=editor(pane,mono=True)
            info=('Запиши термин так, как используешь его в вопросах. В определении укажи таблицу, поля и правило.'
                  if kind=='term' else 'Сохраняй только сверенные запросы. Подходящие примеры попадут в контекст модели.')
            label(pane,info,12,SOFT,wraplength=u(456)).pack(side='bottom',anchor='w',pady=(u(2),u(4)))
            button(foot,'Сохранить',self.save,'main',icon='check',size=12,padx=9).pack(side='right')
            if kind=='example':
                self.use_button=button(foot,'В редактор',self.open,'light',size=12,padx=8)
                self.use_button.pack(side='right',padx=u(6))
            self.remove_btn=button(foot,'Удалить',self.remove,'red',size=12,padx=6)
        self.remove_btn.pack(side='left')
        self.reload()
        if seed:
            self.new(True)

    def data(self):
        return self.title.get().strip(),read(self.description),read(self.sql) if self.sql else ''

    def can_leave(self):
        if self.history or not self.original or self.original==self.data():
            return True
        return messagebox.askyesno('Несохранённая запись','Отменить изменения в этой записи?',parent=self.win)

    def reload(self,selected=None):
        if self.history:
            self.all=self.book.history(self.scope)
            self.numbers={}
            self.dialogs={}
            for row in self.all:
                group=self.dialogs.setdefault(row['dialog_id'],[])
                group.append(row)
                self.numbers[row['id']]=(self.dialogs[row['dialog_id']][0]['id'],len(group))
            self.all.reverse()
        else:
            self.all=self.book.items(self.kind,self.scope)
        self.filter()
        row=next((r for r in self.rows if r['id']==selected),self.rows[0] if self.rows else None)
        self.display(row)

    def filter(self):
        terms=self.query.get().strip().casefold().split()
        self.list.delete(0,'end')
        self.rows=[]
        for row in self.all:
            if self.history and self.only.get() and row['dialog_id']!=self.owner.dialog_id:
                continue
            if terms:
                body=' '.join(str(row.get(k,'')) for k in ('task','title','sql','description','explanation','updated')).casefold()
                if not all(term in body for term in terms):
                    continue
            if self.history:
                dialog,n=self.numbers[row['id']]
                caption=f"№{dialog} · {n}   "+(row['task'] or row['sql'] or 'Уточнение')
            else:
                caption=row['title']
            self.rows.append(row)
            self.list.insert('end',fit(self.win,caption,u(251),13))
        self.count.configure(text=f'Найдено записей · {len(self.rows)}')
        dirty=not self.history and bool(self.original) and self.original!=self.data()
        if self.item not in self.rows and not dirty:
            self.display(self.rows[0] if self.rows else None)
            return
        self.highlight()
        if self.item is not None:
            state='normal' if self.item in self.rows else 'disabled'
            self.remove_btn.config(state=state)
            if self.kind=='example':
                self.use_button.config(state=state)

    def highlight(self):
        self.list.selection_clear(0,'end')
        if self.item in self.rows:
            n=self.rows.index(self.item)
            self.list.selection_set(n)
            self.list.see(n)

    def choose(self,event=None):
        selected=self.list.curselection()
        if selected:
            row=self.rows[selected[0]]
            if row==self.item:
                return
            if self.can_leave():
                self.display(row)
            else:
                self.highlight()

    def display(self,row):
        self.item=row
        self.highlight()
        state='normal' if row else 'disabled'
        self.remove_btn.config(state=state)
        if self.history:
            self.use_button.config(state=state)
            self.compare.config(state='normal' if row and row['sql'] and read(self.owner.sql) else 'disabled')
            t=self.transcript
            t.config(state='normal')
            t.delete('1.0','end')
            if not row:
                self.heading.config(text='Нет сохранённых версий')
                t.insert('end','Здесь появятся задачи и ответы. В редакторе можно сохранить собственный снимок через «+ Версия».')
            else:
                dialog,n=self.numbers[row['id']]
                self.heading.config(text=f"Диалог №{dialog}   ·   Версия {n}   ·   {row['updated']}")
                for turn in self.dialogs[row['dialog_id']]:
                    selected=turn['id']==row['id']
                    if selected:
                        t.mark_set('chosen','end-1c')
                        t.mark_gravity('chosen','left')
                    tag='focus' if selected else 'sub'
                    heading=_ACTIONS.get(turn['kind'],'Версия')
                    t.insert('end',f"{self.numbers[turn['id']][1]}. {heading}   ·   {turn['updated']}"+('   ·   выбрано' if selected else '')+'\n',tag)
                    t.insert('end',turn['task']+'\n','user')
                    if turn['sql']:
                        t.insert('end',turn['sql']+'\n','code')
                    if turn['explanation']:
                        t.insert('end',turn['explanation']+'\n')
                    t.insert('end','\n')
                t.yview('chosen')
            t.config(state='disabled')
            return
        self.heading.config(text=('Редактирование   ·   '+row['updated']) if row else
                            ('Новый термин' if self.kind=='term' else 'Новый пример'))
        self.title.set(row['title'] if row else '')
        put(self.description,row['description'] if row else '')
        if self.sql:
            put(self.sql,row['sql'] if row else '')
            self.use_button.config(state=state)
        self.original=self.data()

    def new(self,seed=False):
        if not self.can_leave():
            return
        self.display(None)
        if seed:
            self.title.set(' '.join(read(self.owner.task).split())[:100])
            put(self.description,read(self.owner.task))
            put(self.sql,read(self.owner.sql))
        self.title_field.focus_set()
        self.title_field.selection_range(0,'end')

    def save(self):
        if self.history:
            return
        title,desc,sql=self.data()
        try:
            if self.sql and sql:
                checks=validate(sql,self.owner.catalog)
                if checks['blocked'] or checks['errors']:
                    raise ValueError(' '.join(checks['errors'][:2]) or 'Нужен один запрос на чтение.')
                detail='\n'.join(checks['warnings'][:3])
                if not messagebox.askyesno('Проверенный пример',
                        'Подтверждаете, что проверили запрос и хотите использовать его как пример для этой схемы?'
                        + ('\n\n'+detail if detail else ''),parent=self.win):
                    return
            i=self.book.save_item(self.kind,self.scope,title,desc,sql,self.item['id'] if self.item else None)
        except (ValueError,sqlite3.Error) as err:
            self.owner.error(err)
            return
        self.query.set('')
        self.reload(i)
        self.owner.say('Сохранено локально. Подходящие записи появятся в «Контексте» при следующем подборе.')

    def open(self):
        if self.item and self.item in self.rows and self.can_leave():
            self.owner.restore(self.item,self.history)

    def compare_current(self):
        if self.item and self.item in self.rows and self.item['sql']:
            self.owner.before=self.item['sql']
            self.owner.switch('editor')
            self.owner.tab('diff')
            self.owner.say('Сравнение выбранной версии с SQL в редакторе.')

    def remove(self):
        if not self.item or self.item not in self.rows:
            return
        prompt='Удалить весь выбранный диалог со всеми версиями?' if self.history else 'Удалить выбранную запись и её правки?'
        if not messagebox.askyesno('Подтверждение удаления',prompt,parent=self.win):
            return
        if self.history:
            dialog=self.item['dialog_id']
            self.book.delete_dialog(self.scope,dialog)
            if dialog==self.owner.dialog_id:
                self.owner.start_dialog()
        else:
            self.book.delete_item(self.kind,self.scope,self.item['id'])
        self.reload()
        self.owner.say('Запись удалена.')

    def clear(self):
        if messagebox.askyesno('Очистить историю?',
            'Удалить все диалоги выбранной схемы и базы? Библиотека и словарь сохранятся.',parent=self.win):
            self.book.clear_history(self.scope)
            self.owner.start_dialog()
            self.reload()
            self.owner.say('История этой базы очищена.')
