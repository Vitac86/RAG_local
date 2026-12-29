"""Light desktop controls for Folio. Raster assets are bundled for offline use."""
from __future__ import annotations

import json
import math
import os
from pathlib import Path
import tkinter as tk
from tkinter import font, ttk

BASE=Path(__file__).resolve().parent/'theme'
BG,PAPER,INK,SOFT='#f5f7fc','#ffffff','#17253e','#53627b'
ACCENT,DARK,MINT,HOVER='#335ee3','#2649c6','#eaf0ff','#f2f5fc'
LINE,MUTED,RED,GOLD='#dfe5f0','#697a94','#b33344','#ffe8a6'
PALE,BLUE_EDGE,VIOLET='#f7f9fd','#bbcaff','#7549d3'
FACE='Segoe UI' if os.name=='nt' else 'Inter'
MONO='Consolas' if os.name=='nt' else 'DejaVu Sans Mono'
_SCALE=1.
_ATLAS=json.loads((BASE/'icons.json').read_text(encoding='utf8'))
_SIZES=[16,18,20,22,24,28,30,32,36,40,44,48,54,60,64,72,80,96]


def u(n):
    return int(round(n*_SCALE))


def ft(size=14,b=False,mono=False):
    return (MONO if mono else FACE,-max(1,u(size)),'bold' if b else 'normal')


def metrics(widget,size=14,b=False,mono=False):
    root=widget._root()
    key=ft(size,b,mono)
    if key not in root._folio_fonts:
        root._folio_fonts[key]=font.Font(root=root,font=key)
    return root._folio_fonts[key]


def fit(widget,text,width,size=14,b=False,mono=False,tail=False):
    text=' '.join(str(text).split())[:1000]
    f=metrics(widget,size,b,mono)
    if f.measure(text)<=width:
        return text
    left,right=0,len(text)
    while right-left>1:
        mid=(left+right)//2
        test=text[-mid:] if tail else text[:mid]
        if f.measure(test+'…')<=width:
            left=mid
        else:
            right=mid
    return ('…'+text[-left:] if tail and left else text[:left]+'…')


def icon(widget,name,size=18,tone='ink'):
    root=widget._root()
    cache=root._folio_images
    if name in ('start','Folio'):
        sizes=[240,300,360,480,600] if name=='start' else [40,64,96]
        px=min(sizes,key=lambda x:abs(x-u(size)))
        key=name+str(px)
        if key not in cache:
            cache[key]=tk.PhotoImage(master=root,file=str(BASE/(key+'.png')))
        return cache[key]
    px=min(_SIZES,key=lambda x:abs(x-u(size)))
    keyname=name if name.startswith('tile-') else name+'-'+tone
    key=(keyname,px)
    if key not in cache:
        if px not in cache:
            cache[px]=tk.PhotoImage(master=root,file=str(BASE/('icons%d.png'%px)))
        idx=_ATLAS[keyname]
        sx,sy=(idx%16)*px,(idx//16)*px
        target=tk.PhotoImage(master=root,width=px,height=px)
        root.tk.call(str(target),'copy',str(cache[px]),'-from',sx,sy,sx+px,sy+px)
        cache[key]=target
    return cache[key]


def file_icon(name):
    suffix=Path(name).suffix.lower()
    for key,exts in [
        ('xml','.xml .xsd .xsl .xslt .html .htm .svg'),
        ('sql','.sql .psql .plsql .ddl .sqlite .db'),
        ('sheet','.xlsx .xlsm .xls .csv .tsv .ods'),
        ('pdf','.pdf'),('image','.png .webp .jpeg .jpg .bmp'),
        ('doc','.docx .doc .odt .rtf .md .txt .log .docm .eml'),
        ('slides','.pptx .ppt .odf .odp .pptm'),
        ('code','.py .pyw .c .h .cpp .cs .rs .js .java .kt .jsx .rb .sh .json .ts .tsx .php .css .yml .yaml .go .lua .ps1 .ini .ipynb')
    ]:
        if suffix in exts.split():
            return 'tile-'+key
    return 'tile-file'


def init(root,scale):
    global _SCALE
    _SCALE=scale
    root._folio_images={}
    root._folio_fonts={}
    root._folio_corners={}
    style=ttk.Style(root)
    style.theme_use('clam')
    down=icon(root,'down',16)
    style.element_create('Folio.downarrow','image',down,sticky='')
    style.layout('TCombobox',[('Combobox.field',{'sticky':'nswe','children':[
        ('Folio.downarrow',{'side':'right','sticky':'ns'}),
        ('Combobox.padding',{'sticky':'nswe','children':[
            ('Combobox.textarea',{'sticky':'nswe'})]})]})])
    style.configure('TCombobox',padding=(u(6),u(6),u(3),u(6)),fieldbackground=PAPER,
                    bordercolor=PAPER,lightcolor=PAPER,darkcolor=PAPER,foreground=INK,
                    background=PAPER,arrowcolor=SOFT,borderwidth=0)
    style.map('TCombobox',fieldbackground=[('readonly',PAPER)],selectbackground=[('readonly',PAPER)],
              selectforeground=[('readonly',INK)],bordercolor=[('focus',PAPER),('!focus',PAPER)],
              lightcolor=[('focus',PAPER),('!focus',PAPER)],darkcolor=[('focus',PAPER),('!focus',PAPER)])
    style.layout('Vertical.TScrollbar',[('Vertical.Scrollbar.trough',{'sticky':'ns',
        'children':[('Vertical.Scrollbar.thumb',{'expand':True,'sticky':'nswe'})]})])
    style.configure('Vertical.TScrollbar',width=u(6),gripcount=0,background='#c8d2e5',
                    troughcolor=PAPER,lightcolor=PAPER,darkcolor=PAPER,bordercolor=PAPER,
                    arrowsize=u(6),borderwidth=0)
    style.map('Vertical.TScrollbar',background=[('active','#96aacc')])
    style.configure('TProgressbar',background=ACCENT,troughcolor=MINT,lightcolor=ACCENT,darkcolor=ACCENT)
    root.option_add('*TCombobox*Listbox.font',ft(14))
    root.option_add('*TCombobox*Listbox.selectBackground',MINT)
    root.option_add('*TCombobox*Listbox.selectForeground',DARK)
    root.option_add('*TCombobox*Listbox.background',PAPER)
    root.option_add('*TCombobox*Listbox.foreground',INK)


def _corners(c,r,outer,stroke,fill,weight):
    """Antialias the small border corners once per palette and radius."""
    root=c._root()
    cache=root._folio_corners
    key=(r,outer,stroke,fill,weight)
    if key in cache:
        return cache[key]
    colors=[tuple(ch//257 for ch in c.winfo_rgb(col)) for col in (outer,stroke,fill)]
    pixels=[]
    for y in range(r):
        row=[]
        for x in range(r):
            dist=math.hypot(r-x-.5,r-y-.5)
            a=min(1.,max(0.,r+.5-dist))
            b=min(1.,max(0.,r+.5-dist-weight))
            rgb=[round((1-a)*v+(a-b)*w+b*z) for v,w,z in zip(*colors)]
            row.append('#%02x%02x%02x'%tuple(rgb))
        pixels.append(row)
    result=[]
    for rows in (pixels,pixels[::-1]):
        for reverse in (False,True):
            img=tk.PhotoImage(master=root,width=r,height=r)
            img.put(' '.join('{%s}'%' '.join(line[::-1] if reverse else line) for line in rows))
            result.append(img)
    cache[key]=result
    return result


def rounded(c,x,y,w,h,r,fill,stroke=None,outside=None,weight=1,tags=()):
    if w<2 or h<2:
        return
    r=min(max(0,r),w//2,h//2)
    if not stroke or stroke==fill:
        weight=0
        stroke=fill
    def box(a,b,x2,y2,col):
        if a<x2 and b<y2:
            c.create_rectangle(a,b,x2,y2,fill=col,outline='',tags=tags)
    box(x+r,y,x+w-r,y+h,stroke)
    box(x,y+r,x+w,y+h-r,stroke)
    if weight:
        box(x+r,y+weight,x+w-r,y+h-weight,fill)
        box(x+weight,y+r,x+w-weight,y+h-r,fill)
    if r:
        corners=_corners(c,r,outside or c['bg'],stroke,fill,weight)
        for img,(a,b) in zip(corners,((x,y),(x+w-r,y),(x,y+h-r),(x+w-r,y+h-r))):
            c.create_image(a,b,image=img,anchor='nw',tags=tags)


def frame(parent,bg=None,border=False,**kw):
    return tk.Frame(parent,bg=bg or parent['bg'],highlightthickness=1 if border else 0,
                    highlightbackground=LINE,highlightcolor=ACCENT,bd=0,**kw)


def label(parent,text='',size=14,color=INK,b=False,**kw):
    return tk.Label(parent,bg=kw.pop('bg',parent['bg']),fg=color,text=text,font=ft(size,b),
                    bd=0,padx=0,pady=0,anchor=kw.pop('anchor','w'),
                    justify=kw.pop('justify','left'),**kw)


def glyph(parent,name,size=18,tone='ink',**kw):
    return label(parent,image=icon(parent,name,size,tone),**kw)


def rule(parent,**options):
    f=frame(parent,LINE,height=1)
    f.pack(fill='x',**options)
    return f


class Surface(tk.Canvas):
    def __init__(self,parent,fill=PAPER,edge=LINE,r=13,pad=6,**kw):
        super().__init__(parent,bg=parent['bg'],bd=0,highlightthickness=0,width=1,height=1,**kw)
        self.edge=edge
        self.fill=fill
        self.radius=u(r)
        self.body=frame(self,fill)
        self.body.pack(fill='both',expand=True,padx=u(pad),pady=u(pad))
        self.bind('<Configure>',self.redraw)

    def redraw(self,event=None):
        self.delete('shell')
        rounded(self,0,0,self.winfo_width(),self.winfo_height(),self.radius,self.fill,self.edge,tags='shell')

    def focus_ring(self,control):
        edge=self.edge
        def ring(active):
            self.edge='#94acfb' if active else edge
            self.redraw()
        control.bind('<FocusIn>',lambda e:ring(True),add='+')
        control.bind('<FocusOut>',lambda e:ring(False),add='+')


class Action(tk.Canvas):
    def __init__(self,parent,title,command,kind='flat',**kw):
        self.title=title
        self.command=command
        self.kind=kind
        self.hover=self.pressed=self.focused=False
        self.sym=kw.pop('icon',None)
        self.endicon=kw.pop('aftericon',None)
        self.tone=kw.pop('tone',None)
        self.size=kw.pop('size',14)
        self.icon_size=kw.pop('icon_size',18)
        self.pad=u(kw.pop('padx',13))
        self.py=u(kw.pop('pady',8))
        self.strong=kw.pop('bold',kind in ('main','active','tab-on','flat'))
        self.radius=u(kw.pop('radius',9))
        self.fore=kw.pop('fg',None)
        self.tooltip=kw.pop('hint',None)
        self._tip=None
        self._timer=None
        super().__init__(parent,bg=parent['bg'],bd=0,highlightthickness=0,takefocus=1,cursor='hand2',**kw)
        self.resize()
        self.bind('<Configure>',self.paint)
        self.bind('<Enter>',self.enter)
        self.bind('<Leave>',self.leave)
        self.bind('<FocusIn>',lambda e:self.focused_set(True))
        self.bind('<FocusOut>',lambda e:self.focused_set(False))
        self.bind('<ButtonPress-1>',self.press)
        self.bind('<ButtonRelease-1>',self.release)
        self.bind('<Return>',lambda e:self.invoke())
        self.bind('<space>',lambda e:self.invoke())
        self.bind('<Destroy>',self.hide_tip)

    def resize(self):
        f=metrics(self,self.size,self.strong)
        n=int(bool(self.sym))+int(bool(self.endicon))
        self.textwidth=f.measure(self.title)
        self.groupwidth=self.textwidth+n*(u(self.icon_size)+(u(7) if self.title else 0))
        super().configure(width=self.groupwidth+2*self.pad,height=max(f.metrics('linespace'),u(self.icon_size))+2*self.py)
        self.paint()

    def configure(self,cnf=None,**kw):
        if not kw and cnf is None:
            return super().configure()
        if 'text' in kw or 'icon' in kw or 'tone' in kw:
            self.title=kw.pop('text',self.title)
            self.sym=kw.pop('icon',self.sym)
            self.tone=kw.pop('tone',self.tone)
            self.resize()
        if 'state' in kw:
            kw['cursor']='arrow' if kw['state']=='disabled' else 'hand2'
        if kw or cnf:
            res=super().configure(cnf,**kw)
            self.paint()
            return res

    config=configure

    def focused_set(self,value):
        self.focused=value
        self.paint()

    def enter(self,event):
        self.hover=True
        self.paint()
        if self.tooltip:
            self._timer=self.after(520,self.show_tip)

    def show_tip(self):
        self._timer=None
        if not self.hover or not self.winfo_exists():
            return
        d=self._tip=tk.Toplevel(self)
        d.wm_overrideredirect(True)
        d.configure(bg=INK)
        d.withdraw()
        label(d,self.tooltip,12,PAPER).pack(padx=u(9),pady=u(5))
        d.update_idletasks()
        x=min(self.winfo_screenwidth()-d.winfo_reqwidth()-10,self.winfo_rootx())
        y=self.winfo_rooty()+self.winfo_height()+u(3)
        d.geometry(f'+{max(0,x)}+{y}')
        d.deiconify()
        d.lift()

    def hide_tip(self,event=None):
        if self._timer:
            self.after_cancel(self._timer)
            self._timer=None
        if self._tip:
            self._tip.destroy()
            self._tip=None

    def leave(self,event):
        self.hide_tip()
        self.hover=False
        self.paint()

    def press(self,event):
        self.hide_tip()
        self.pressed=True
        self.paint()

    def release(self,event):
        fire=self.pressed and 0<=event.x<self.winfo_width() and 0<=event.y<self.winfo_height()
        self.pressed=False
        self.paint()
        if fire:
            self.invoke()

    def invoke(self):
        if self['state']!='disabled' and self.command:
            self.command()
        return 'break'

    def paint(self,event=None):
        self.delete('all')
        width,height=self.winfo_width(),self.winfo_height()
        if width<2 or height<2:
            return
        base=self['bg']
        kind=self.kind
        bg,fg,active,border={
          'flat':(base,ACCENT,MINT,None),'main':(ACCENT,PAPER,DARK,None),
          'quiet':(base,SOFT,HOVER,None),'light':(MINT,DARK,'#dce7ff',None),
          'red':(base,RED,'#ffefed',None),'active':(MINT,ACCENT,'#dde7ff',None),
          'outline':(PAPER,INK,HOVER,LINE),'tab':(base,SOFT,PALE,None),
          'tab-on':(base,ACCENT,base,None)
        }[kind]
        fg=self.fore or fg
        tone=self.tone or ('white' if kind=='main' else 'blue' if fg in (ACCENT,DARK) else 'ink')
        if self['state']=='disabled':
            fg,tone='#98a6bf','pale'
            if kind=='main':
                bg,fg,tone='#93a9ef',PAPER,'white'
        else:
            if self.hover or self.pressed:
                bg=active
            if self.focused:
                border='#88a5fc'
        if bg!=base or border:
            rounded(self,0,0,width,height,self.radius,bg,border)
        if kind=='tab-on':
            self.create_rectangle(0,height-u(3),width,height,outline='',fill=ACCENT)
        x=(width-self.groupwidth)//2
        y=height//2+(1 if self.pressed else 0)-(u(1) if kind.startswith('tab') else 0)
        if self.sym:
            self.create_image(x+u(self.icon_size)//2,y,image=icon(self,self.sym,self.icon_size,tone))
            x+=u(self.icon_size)+u(7)
        if self.title:
            self.create_text(x,y,anchor='w',text=self.title,font=ft(self.size,self.strong),fill=fg)
            x+=self.textwidth+u(7)
        if self.endicon:
            self.create_image(x+u(self.icon_size)//2,y,image=icon(self,self.endicon,self.icon_size,tone))


button=Action


def scrolling(parent,widget):
    bar=ttk.Scrollbar(parent,orient='vertical',command=widget.yview)
    def sync(start,end):
        bar.set(start,end)
        if float(start)<=0 and float(end)>=1:
            bar.place_forget()
        else:
            bar.place(relx=1,y=0,anchor='ne',width=u(7),relheight=1)
            bar.lift()
    widget.configure(yscrollcommand=sync)
    return bar

