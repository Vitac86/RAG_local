"""Tk smoke test for SQL profiles. Temporary index, simulated local Ollama, no GPU required."""
import json
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ollama_local as ai
from desktop import Folio
from engine import Index
from sql_window import value


def main():
    errors, chats = [], []
    selected = {'name': 'qwen3:4b', 'size': 4200, 'size_vram': 720, 'context_length': 8192}
    bge = {'name': 'bge-m3:latest', 'size': 664, 'size_vram': 664, 'context_length': 4096}
    sql = 'SELECT [ClientCode]\nFROM [dbo].[Clients];'

    def service(path, payload=None, timeout=None):
        if path == '/api/tags':
            return {'models': [bge, selected]}
        if path == '/api/show':
            return {'capabilities': ['embedding'] if payload['model'] == bge['name'] else ['completion', 'thinking']}
        if path == '/api/ps':
            return {'models': [bge, selected.copy()]}
        if path == '/api/chat':
            chats.append(payload)
            selected['context_length'] = payload['options']['num_ctx']
            selected['size_vram'] = 0 if payload['options'].get('num_gpu') == 0 else 3400
            return dict(done=True, eval_count=24, eval_duration=2000000000,
                        message={'content':json.dumps(dict(sql=sql, explanation='Тест', parameters=[]))})
        raise AssertionError(path)

    def pump(ready):
        deadline = time.monotonic() + 10
        while True:
            root.update()
            if errors:
                raise errors[0]
            if ready():
                return
            if time.monotonic() > deadline:
                raise TimeoutError('GUI did not settle')
            time.sleep(.02)

    with (tempfile.TemporaryDirectory() as tmp,
          patch.object(ai, '_call', side_effect=service),
          patch.object(messagebox, 'showerror', side_effect=lambda *a, **kw: errors.append(AssertionError(a))),
          patch.object(messagebox, 'askyesno', return_value=True)):
        idx = Index(Path(tmp)/'test.db')
        with idx.db() as db:
            db.executemany('INSERT OR REPLACE INTO config VALUES(?,?)', [('gpu_chat','4'),('gpu_embed','8')])
        root = tk.Tk()
        root.report_callback_exception = lambda kind, value, tb: errors.append(value.with_traceback(tb))
        app = Folio(root, idx)
        try:
            pump(lambda:app.chat_names)
            app.open_sql()
            w = app.sql_window
            pump(lambda:not w.checking)
            assert w.gpu.get() == 'Авто' and w.ctx.get() == '4096'
            assert 'GPU 17% · CPU 83% · 8192' in w.residency['text'], w.residency['text']
            w.demo()
            w.test_btn.invoke()
            pump(lambda:not w.active and not w.checking)
            assert len(chats) == 2
            assert all(len(p['messages']) == 1 and 'dbo.' not in str(p) for p in chats)
            assert '4096' in w.residency['text']
            w.ask_btn.invoke()
            pump(lambda:not w.active and not w.checking)
            assert value(w.sql) == sql and '12,0 ток/с' in w.status['text']
            assert len(chats) == 3
            assert all('num_gpu' not in p['options'] and p['options']['num_ctx'] == 4096 for p in chats)
            assert ai._gpu == (4,8)
            w.gpu.set('GPU · 24 слоя')
            w.ctx.set('8192')
            w.selectors[2].event_generate('<<ComboboxSelected>>')
            pump(lambda:w.context is None)
            assert 'Тест' in w.residency['text']
            w.revise_btn.invoke()
            pump(lambda:not w.active and not w.checking)
            assert chats[-1]['options']['num_gpu'] == 24 and chats[-1]['options']['num_ctx'] == 8192
            assert 'тот же SQL' in w.status['text'] and value(w.sql) == sql
            assert json.loads(chats[-1]['messages'][1]['content'])['previous_sql'] == sql
            original = sql
            sql = original.replace('[ClientCode]', '*')
            w.task.delete('1.0','end')
            w.task.insert('1.0','Сделай запрос через *')
            w.task.focus_force()
            pump(lambda:root.focus_get() is w.task)
            before = len(chats)
            w.task.event_generate('<Control-Shift-Return>')
            pump(lambda:not w.active and not w.checking)
            assert len(chats) == before + 1
            assert json.loads(chats[-1]['messages'][1]['content'])['previous_sql'] == original
            assert value(w.sql) == sql and 'обновлён' in w.status['text']
            w.sql.event_generate('<<Undo>>')
            pump(lambda:value(w.sql) == original)
            w.sql.event_generate('<<Redo>>')
            pump(lambda:value(w.sql) == sql)
            with idx.db() as db:
                saved = dict(db.execute('SELECT k,v FROM config'))
                assert saved['sql_ctx'] == '8192' and saved['sql_gpu'] == '24'
                assert saved['gpu_chat'] == '4' and saved['gpu_embed'] == '8'
            w.win.destroy()
            app.sql_window = None
            app.open_sql()
            w = app.sql_window
            pump(lambda:not w.checking)
            assert w.gpu.get() == 'GPU · 24 слоя' and w.ctx.get() == '8192'
            w.gpu.set('Только CPU')
            w.test_btn.invoke()
            pump(lambda:not w.active and not w.checking)
            assert 'CPU 100%' in w.residency['text'] and chats[-1]['options']['num_gpu'] == 0
            print('OK: SQL profiles, independent defaults, persistence, context, mock speed and placement')
        finally:
            app.close()


if __name__ == '__main__':
    main()
