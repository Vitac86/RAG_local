"""Shortcuts scoped to Folio widgets, independent of EN / RU keyboard layout."""
from __future__ import annotations

import tkinter as tk
from tkinter import ttk

_TAG = 'FolioShortcuts'
_RU = {'ф':'a', 'с':'c', 'м':'v', 'ч':'x', 'я':'z', 'н':'y', 'л':'k', 'ы':'s'}
_KEYSYMS = {
    'cyrillic_ef':'a', 'cyrillic_es':'c', 'cyrillic_em':'v', 'cyrillic_che':'x',
    'cyrillic_ya':'z', 'cyrillic_en':'y', 'cyrillic_el':'k', 'cyrillic_yeru':'s',
}
_EDIT = {'c':'<<Copy>>', 'x':'<<Cut>>', 'v':'<<Paste>>', 'z':'<<Undo>>', 'y':'<<Redo>>'}


def key_name(keycode, keysym, win32):
    # Tk's %k is the virtual-key code on Windows and an unrelated hardware
    # code on X11. Ctrl combinations may have an empty or nonprinting %A.
    if win32 and isinstance(keycode, int):
        if 65 <= keycode <= 90:
            return chr(keycode).lower()
        if keycode == 13:
            return 'return'
    name = str(keysym).lower()
    if name == 'kp_enter':
        return 'return'
    return _KEYSYMS.get(name, _RU.get(name, name))


def _edit(widget, key, shift):
    if not isinstance(widget, (tk.Text, tk.Entry, ttk.Entry)):
        return
    if shift:
        if key != 'z':
            return
        key = 'y'
    if key == 'a':
        if isinstance(widget, tk.Text):
            # Do not include the artificial newline at the end of a Tk text.
            widget.tag_add('sel', '1.0', 'end-1c')
        else:
            widget.selection_range(0, 'end')
        return 'break'
    if key not in _EDIT:
        return
    if key != 'c' and str(widget['state']) != 'normal':
        return 'break'
    if key in ('z', 'y') and (not isinstance(widget, tk.Text) or not widget.cget('undo')):
        return
    widget.event_generate(_EDIT[key])
    return 'break'


def install(app):
    root = app.root
    win32 = root.tk.call('tk', 'windowingsystem') == 'win32'

    def first(widget):
        # Run before the widget class so native English shortcuts never fire twice.
        if isinstance(widget, tk.Misc):
            tags = widget.bindtags()
            if _TAG not in tags:
                widget.bindtags((_TAG, *tags))

    def dispatch(event):
        state = event.state
        if not state & 4 or state & (0x8 | 0x20000):
            return  # Leave AltGr and Ctrl+Alt to the keyboard layout.
        key = key_name(event.keycode, event.keysym, win32)
        shift = bool(state & 1)
        widget = event.widget
        top = widget.winfo_toplevel()
        sql = app.sql_window
        in_sql = sql is not None and (top is sql.win or
                  (top is root and getattr(app,'page','search') == 'sql'))
        if top is root and not in_sql:
            if key == 'k' and not shift:
                bar = getattr(app, 'searchbar', None)
                if bar is not None and bar.winfo_exists():
                    bar.focus_set()
                return 'break'
            if key == 's' and shift:
                app.open_sql()
                return 'break'
        elif in_sql:
            if getattr(sql,'page','editor') in ('term','example','history'):
                if key == 's' and not shift and sql.page != 'history':
                    sql.panel.save()
                    return 'break'
                return _edit(widget,key,shift)
            if key == 's' and not shift:
                if not sql.active:
                    sql.save()
                return 'break'
            if key == 'return':
                sql.generate(revise=shift)
                return 'break'
        return _edit(widget, key, shift)

    first(root)
    root.bind_class(_TAG, '<Control-KeyPress>', dispatch)
    # FocusIn covers dynamically created fields including modal paste dialogs.
    root.bind_all('<FocusIn>', lambda event: first(event.widget), add='+')
