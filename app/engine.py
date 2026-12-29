"""Локальный индекс, обновление папок и поиск. Только стандартная библиотека."""
from __future__ import annotations

import array
import csv
import heapq
import io
import json
import os
import re
import sqlite3
import stat
import threading
import time
import zlib
from collections import OrderedDict
from contextlib import contextmanager
from pathlib import Path
from sys import getsizeof

try:
    from math import sumprod as _dot
except ImportError:  # Python 3.10–3.11
    from operator import mul
    def _dot(a,b):
        return sum(map(mul,a,b))

import ollama_local as ai
from readers import EXTENSIONS, NameOnly, iter_file

PAGE = 30
MAX_SEMANTIC = 60
VERSION = 1

SCHEMA = """
CREATE TABLE IF NOT EXISTS roots(
 id INTEGER PRIMARY KEY AUTOINCREMENT, path TEXT UNIQUE, updated INTEGER DEFAULT 0, warning TEXT DEFAULT '');
CREATE TABLE IF NOT EXISTS files(
 id INTEGER PRIMARY KEY AUTOINCREMENT, root INTEGER NOT NULL REFERENCES roots ON DELETE CASCADE,
 name TEXT, name_fold TEXT, stamp INTEGER, size INTEGER, n INTEGER, error TEXT,
 UNIQUE(root,name));
CREATE TABLE IF NOT EXISTS rec(
 id INTEGER PRIMARY KEY AUTOINCREMENT, file INTEGER NOT NULL REFERENCES files ON DELETE CASCADE,
 tag TEXT, body TEXT, data BLOB);
CREATE INDEX IF NOT EXISTS by_file ON rec(file);
CREATE INDEX IF NOT EXISTS by_tag ON rec(tag);
CREATE TABLE IF NOT EXISTS vec(
 id INTEGER PRIMARY KEY REFERENCES rec ON DELETE CASCADE, data BLOB);
CREATE TABLE IF NOT EXISTS config(k TEXT PRIMARY KEY, v TEXT);
"""
FTS = """
CREATE VIRTUAL TABLE IF NOT EXISTS grams USING fts5(body, content='rec', content_rowid='id', tokenize='trigram');
CREATE TRIGGER IF NOT EXISTS add_grams AFTER INSERT ON rec BEGIN
 INSERT INTO grams(rowid,body) VALUES(new.id,new.body);
END;
CREATE TRIGGER IF NOT EXISTS del_grams AFTER DELETE ON rec BEGIN
 INSERT INTO grams(grams,rowid,body) VALUES('delete',old.id,old.body);
END;
"""

class Cancelled(Exception):
    pass


def folded(value):
    return str(value).casefold().replace('ё','е')


def escape(value):
    return folded(value).replace('\\','\\\\').replace('\n','\\n').replace('\r','\\r')


def serialize(record):
    # First line is a tag. Newlines in values are escaped, so a field filter
    # never crosses a real field boundary. Names from CSV may contain "=".
    body = [escape(record['tag'])]
    for group in ('fields','context'):
        if group=='context':
            body.append('')  # Double LF separates own fields from inherited ones.
        for key, value in record[group]:
            body.append(escape(key).replace('=', r'\x3d') + '=' + escape(value))
    blob = json.dumps(record, ensure_ascii=False, separators=(',',':')).encode()
    return ('\n'.join(body) + '\n', zlib.compress(blob, 2))


def unpack(row):
    d = json.loads(zlib.decompress(row['data']))
    d.update(id=row['id'], name=row['name'], root=row['root'])
    return d


def parse_query(query):
    if not isinstance(query, str) or len(query)>1200 or '\x00' in query:
        raise ValueError('Слишком длинный запрос или недопустимый символ.')
    terms, fields = [], []
    # Accept both "Код клиента"="001 002" and Company="ООО «Демо»".
    quoted = r'(?:"(?:[^"\\]|\\.)*"|«[^»]*»)'
    token = re.compile(r'(?:('+quoted+r'|[^\s="«»]+)\s*=\s*)?('+quoted+r'|[^\s"«»]+)(?=\s|$)')
    q = query.strip()
    def unquote(value):
        if value.startswith('«'):
            return value[1:-1]
        if value.startswith('"'):
            return re.sub(r'\\(["\\])',r'\1',value[1:-1])
        return value
    pos = 0
    while pos < len(q):
        m = token.match(q,pos)
        if not m:
            raise ValueError('Проверьте кавычки. Пример запроса — CurrencyId=RUR или "сумма сделки".')
        key, value = m.groups()
        if not key and not value.startswith(('"','«')) and '=' in value:
            raise ValueError('Проверьте значение после знака =. Для пустого поля используйте поле="".')
        value = unquote(value)
        if key:
            fields.append((unquote(key.lstrip('@')), value))
        elif value:
            terms.append(value)
        pos = m.end()
        while pos<len(q) and q[pos].isspace():
            pos+=1
    if len(terms)+len(fields)>48:
        raise ValueError('Укажите до 48 условий.')
    return terms, fields


def field_scope(name):
    for scope in ('self','parent'):
        if name.lower().startswith(scope+':'):
            return scope, name[len(scope)+1:]
    return '',name


def conditions(params, fts, semantic=False):
    if params.get('mode')=='literal':
        text=params.get('q','')
        if len(text)>1200 or '\x00' in text:
            raise ValueError('Укажите фрагмент до 1 200 символов.')
        terms,pairs=([text] if text else []),[]
    else:
        terms, pairs = parse_query(params.get('q',''))
    required = [] if semantic else [escape(x) for x in terms]
    scopes = [''] * len(required)
    for k,v in pairs:
        scope,key=field_scope(k)
        scopes.append(scope)
        required.append('\n'+escape(key).replace('=', r'\x3d')+'='+escape(v)+'\n')
    where, args = [], []
    root = int(params.get('root') or 0)
    if root:
        where.append('f.root=?')
        args.append(root)
    if params.get('file'):
        where.append('instr(f.name_fold,?)>0')
        args.append(folded(params['file']))
    if params.get('tag'):
        where.append('r.tag=?')
        args.append(folded(params['tag'].strip()))
    if fts:
        phrases=['"'+s.replace('"','""')+'"' for s in required if len(s)>=3 and '\x00' not in s]
        if phrases:
            where.append('r.id IN (SELECT rowid FROM grams WHERE grams MATCH ?)')
            args.append(' AND '.join(phrases))
    for scope,value in zip(scopes,required):
        if scope=='self':
            where.append('instr(substr(r.body,1,instr(r.body,char(10)||char(10))),?)>0')
        elif scope=='parent':
            where.append('instr(substr(r.body,instr(r.body,char(10)||char(10))+1),?)>0')
        else:
            where.append('instr(r.body,?)>0')
        args.append(value)
    return (' WHERE '+' AND '.join(where) if where else ''),args,terms,pairs


def render_for_embedding(d):
    lines = [d['tag']]
    for k,v in d['fields']+d['context']:
        if v:
            lines.append(k+' = '+v)
    return '\n'.join(lines)[:5800]


def paths_overlap(first,second):
    return first==second or first in second.parents or second in first.parents


def get_model(c):
    row=c.execute("SELECT v FROM config WHERE k='model'").fetchone()
    return row[0] if row else ''


def now():
    return int(time.time())


def skipped_link(info):
    # Windows junctions may point outside the chosen folder.
    return stat.S_ISLNK(info.st_mode) or getattr(info,'st_reparse_tag',0) in (
        getattr(stat,'IO_REPARSE_TAG_MOUNT_POINT',0xa0000003),
        getattr(stat,'IO_REPARSE_TAG_SYMLINK',0xa000000c))


class Index:
    def __init__(self, path):
        self.path=Path(path)
        self.path.parent.mkdir(parents=True,exist_ok=True,mode=0o700)
        self.mutex=threading.Lock()
        self.cancel=threading.Event()
        self.job=dict(active=False)
        with self.db() as c:
            c.execute('PRAGMA journal_mode=WAL')
            v=c.execute('pragma user_version').fetchone()[0]
            if v not in (0,VERSION):
                raise ValueError('Эта версия приложения не поддерживает имеющийся индекс.')
            c.executescript(SCHEMA)
            # Do not silently leave a previously unindexed database half indexed.
            enabled = c.execute("SELECT v FROM config WHERE k='fts'").fetchone()
            self.fts = not enabled or enabled[0]=='1'
            if self.fts:
                try:
                    c.executescript(FTS)
                    c.execute('SELECT rowid FROM grams LIMIT 1')
                except sqlite3.OperationalError as ex:
                    if enabled or not any(msg in str(ex).lower() for msg in ['fts5','tokenizer','trigram']):
                        raise
                    self.fts=False
            c.execute("INSERT OR REPLACE INTO config VALUES('fts',?)",(str(int(self.fts)),))
            c.execute('PRAGMA user_version='+str(VERSION))

    @contextmanager
    def db(self):
        c=sqlite3.connect(self.path,timeout=12)
        c.row_factory=sqlite3.Row
        c.execute('PRAGMA foreign_keys=ON')
        c.execute('PRAGMA synchronous=NORMAL')
        c.execute('PRAGMA temp_store=MEMORY')
        try:
            with c:
                yield c
        finally:
            c.close()

    def status(self):
        with self.db() as c:
            c.execute('BEGIN')
            roots=[dict(r) for r in c.execute("""SELECT a.*, count(f.id) as files,coalesce(sum(f.n),0) as records,
                coalesce(sum(f.error<>''),0) as errors,coalesce(sum(f.n=0 AND f.error=''),0) as namesonly FROM roots a LEFT JOIN files f ON a.id=f.root
                GROUP BY a.id ORDER BY a.id""")]
            errors=[dict(r) for r in c.execute("SELECT name,error,root FROM files WHERE error<>'' ORDER BY id LIMIT 200")]
            tags=[r[0] for r in c.execute('SELECT DISTINCT tag FROM rec ORDER BY tag LIMIT 500')]
            chat=c.execute("SELECT v FROM config WHERE k='chat'").fetchone()
            return dict(roots=roots,errors=errors,tags=tags,model=get_model(c),chat=chat[0] if chat else '',chat_configured=bool(chat),
                        vectors=c.execute('SELECT COUNT(*) FROM vec').fetchone()[0],
                        fts=self.fts,job=self.job.copy(),db=str(self.path),size=self.path.stat().st_size,
                        extensions=sorted(EXTENSIONS))

    def check(self):
        if self.cancel.is_set():
            raise Cancelled()

    def start(self,action,p):
        if not self.mutex.acquire(False):
            raise ValueError('Дождитесь окончания текущей операции.')
        self.cancel.clear()
        self.job=dict(active=True,action=action,label='Подготовка',done=0,total=0,changed=0,errors=0)
        def run():
            try:
                with self.db() as c:
                    if action=='scan':
                        self.scan(c,p)
                    elif action=='vectors':
                        self.build_vectors(c,p.get('model',''),p.get('force',False))
                    elif action=='remove':
                        root=int(p['root'])
                        c.execute('DELETE FROM roots WHERE id=?',(root,))
                        c.commit()
                    elif action=='clearvectors':
                        c.execute('DELETE FROM vec')
                        c.execute("DELETE FROM config WHERE k='model'")
                        c.commit()
                    else:
                        raise ValueError('Неизвестная операция.')
            except Cancelled:
                self.job.update(message='Остановлено. Завершённые изменения сохранены.')
            except Exception as e:
                self.job.update(error=str(e)[:800] or 'Сбой при обработке файлов.')
            finally:
                self.job.update(active=False)
                self.mutex.release()
        threading.Thread(target=run,daemon=True).start()
        return dict(started=True)

    def scan(self,c,p):
        # Connection-local page cache for FTS and file metadata during import.
        c.execute('PRAGMA cache_size=-16384')
        rootid=int(p.get('root') or 0)
        path=p.get('path','').strip().strip('"')
        if path:
            folder=Path(path).expanduser()
            if not folder.is_absolute():
                raise ValueError('Вставьте полный путь к папке.')
            folder=folder.resolve(strict=True)
            if not folder.is_dir():
                raise ValueError('Выберите папку с документами.')
            for row in c.execute('SELECT id,path FROM roots'):
                existing=Path(row['path'])
                if existing==folder:
                    rootid=row['id']
                    break
                if paths_overlap(existing,folder):
                    raise ValueError('Папка пересекается с добавленной папкой. Выберите другую, чтобы не было дублей.')
            else:
                rootid=c.execute("INSERT INTO roots(path) VALUES(?)",(str(folder),)).lastrowid
                c.commit()
        roots=c.execute('SELECT id,path FROM roots WHERE id=? OR ?=0',(rootid,rootid)).fetchall()
        if not roots:
            raise ValueError('Сначала добавьте папку.')
        for root,base in roots:
            self.check()
            self.scan_one(c,root,Path(base),bool(p.get('force')))
            if path:
                self.job['added']=root

    def scan_one(self,c,root,folder,force):
        from scan_prefetch import prefetch
        discovered=self.job['total']
        records=self.job.get('records',0)
        self.job.update(phase='walk',active_root=root,committed=0,discovered=discovered,
                        records=records,label='Проверяю папку '+folder.name)
        try:
            base=folder.lstat()
            available=stat.S_ISDIR(base.st_mode) and not skipped_link(base)
        except OSError:
            available=False
        if not available:
            c.execute('UPDATE roots SET warning=? WHERE id=?',('Папка недоступна. Сохранены данные прошлой проверки.',root))
            c.commit()
            self.job['errors']+=1
            return
        old={r['name']:r for r in c.execute('SELECT id,name,size,stamp,error FROM files WHERE root=?',(root,))}
        entries=[]
        problems=[]
        unchanged=0
        ignored={'.git','.svn','.hg','node_modules','__pycache__','.venv','.mypy_cache','.pytest_cache'}
        db_names={self.path.name,self.path.name+'-wal',self.path.name+'-shm',self.path.name+'-journal','session.lock'}
        pending=[(folder,'')]
        # On Windows, DirEntry already has the metadata from FindFirstFile.
        # Avoid opening every unchanged document just to query its size and timestamp.
        while pending:
            self.check()
            directory,prefix=pending.pop()
            children=[]
            changed=[]
            local_index=directory==self.path.parent
            try:
                if prefix and skipped_link(directory.lstat()):
                    raise OSError('Каталог заменён ссылкой при чтении.')
                with os.scandir(directory) as listing:
                    for item in listing:
                        self.check()
                        try:
                            info=item.stat(follow_symlinks=False)
                        except OSError as ex:
                            problems.append(str(ex)[:250])
                            continue
                        if skipped_link(info):
                            continue
                        leaf=item.name
                        name=prefix+leaf
                        if stat.S_ISDIR(info.st_mode):
                            if leaf.casefold() not in ignored:
                                children.append((directory/leaf,name+'/'))
                            continue
                        if (not stat.S_ISREG(info.st_mode) or leaf.startswith(('~$','.folio-'))
                                or (local_index and leaf in db_names)):
                            continue
                        discovered+=1
                        self.job['discovered']=discovered
                        previous=old.pop(name,None)
                        if (not force and previous and not previous['error']
                                and info.st_size==previous['size'] and info.st_mtime_ns==previous['stamp']):
                            unchanged+=1
                            continue
                        changed.append((directory/leaf,name,previous,info.st_size,info.st_mtime_ns))
            except OSError as ex:
                problems.append(str(ex)[:250])
            changed.sort(key=lambda item:item[1])
            entries.extend(changed)
            pending.extend(sorted(children,key=lambda item:item[1],reverse=True))
        self.job.update(phase='read',total=discovered,done=self.job['done']+unchanged,
                        label=entries[0][1] if entries else folder.name)
        self.check()
        c.execute('UPDATE roots SET warning=? WHERE id=?',('Обновление не завершено. Повторите проверку папки.',root))
        c.commit()

        def reader(entry):
            f,_,_,size,stamp=entry
            before=f.lstat()
            if skipped_link(before) or not stat.S_ISREG(before.st_mode):
                raise ValueError('Файл заменён ссылкой или специальным файлом. Обновите папку ещё раз.')
            if (size,stamp)!=(before.st_size,before.st_mtime_ns):
                raise ValueError('После проверки папки файл изменился. Обновите папку ещё раз.')
            for record in iter_file(f):
                yield (folded(record['tag']),*serialize(record))
            after=f.lstat()
            if (skipped_link(after) or not stat.S_ISREG(after.st_mode)
                    or (size,stamp)!=(after.st_size,after.st_mtime_ns)):
                raise ValueError('Во время чтения файл изменился. Обновите папку ещё раз.')

        # One writer, bounded transactions. A failed parse rolls back only its
        # own file, including the FTS and vector changes made by SQLite triggers.
        batch_files=batch_records=0
        deadline=time.monotonic()+.35
        try:
            if entries:
                with prefetch(entries,reader,self.check) as sequences:
                    for entry,rows in sequences:
                        self.check()
                        _,name,previous,size,stamp=entry
                        self.job['label']=name
                        if not c.in_transaction:
                            c.execute('BEGIN')
                        c.execute('SAVEPOINT one_file')
                        try:
                            n=self.add_file(c,root,entry,rows,records)
                            self.check()
                        except (sqlite3.Error,MemoryError):
                            raise
                        except Exception as ex:
                            c.execute('ROLLBACK TO one_file')
                            c.execute('RELEASE one_file')
                            self.job['records']=records
                            if isinstance(ex,Cancelled):
                                raise
                            # Do not keep old or partially read records after a parse error.
                            if previous:
                                c.execute('DELETE FROM files WHERE id=?',(previous['id'],))
                            if isinstance(ex,NameOnly):
                                c.execute("INSERT INTO files(root,name,name_fold,stamp,size,n,error) VALUES(?,?,?,?,?,0,'')",
                                          (root,name,folded(name),stamp,size))
                                self.job['changed']+=1
                            else:
                                c.execute('INSERT INTO files(root,name,name_fold,n,error) VALUES(?,?,?,0,?)',
                                          (root,name,folded(name),str(ex)[:600] or type(ex).__name__))
                                self.job['errors']+=1
                        else:
                            c.execute('RELEASE one_file')
                            batch_records+=n
                            records+=n
                            self.job.update(records=records,changed=self.job['changed']+1)
                        self.job['done']+=1
                        batch_files+=1
                        if (not self.job['committed'] or batch_files>=64
                                or batch_records>=4096 or time.monotonic()>=deadline):
                            c.commit()
                            self.job['committed']=self.job['done']
                            batch_files=batch_records=0
                            deadline=time.monotonic()+.35
                        self.check()
            self.check()
        except Cancelled:
            # The interrupted file has already been rolled back at its savepoint.
            c.commit()
            self.job['committed']=self.job['done']
            raise
        if not problems:
            c.executemany('DELETE FROM files WHERE id=?',((r['id'],) for r in old.values()))
            self.job['changed']+=len(old)
        else:
            self.job['errors']+=len(problems)
        warning=('Часть папки недоступна, старые записи могли сохраниться. '+problems[0]) if problems else ''
        c.execute('UPDATE roots SET updated=?, warning=? WHERE id=?',(now(),warning,root))
        c.commit()
        self.job['committed']=self.job['done']

    def add_file(self,c,root,entry,rows,records):
        _,name,previous,size,stamp=entry
        if previous:
            c.execute('DELETE FROM files WHERE id=?',(previous['id'],))
        ident=c.execute("INSERT INTO files(root,name,name_fold,stamp,size,n,error) VALUES(?,?,?,?,?,0,'')",
                        (root,name,folded(name),stamp,size)).lastrowid
        n=0
        values=[]
        volume=0
        insert='INSERT INTO rec(file,tag,body,data) VALUES '
        for n,(tag,body,data) in enumerate(rows,1):
            self.check()
            if n%500==0:
                self.job.update(label=f'{name} · {n:,} записей'.replace(',',' '),records=records+n)
            values.extend((ident,tag,body,data))
            volume+=2*len(body)+len(data)
            # Fewer calls across the Python/SQLite boundary. Stay under the
            # 999-parameter limit even for older SQLite builds.
            if len(values)>=4*128 or volume>=512*1024:
                c.execute(insert+','.join(['(?,?,?,?)']*(len(values)//4)),values)
                values.clear()
                volume=0
        if values:
            c.execute(insert+','.join(['(?,?,?,?)']*(len(values)//4)),values)
        c.execute('UPDATE files SET n=? WHERE id=?',(n,ident))
        return n

    def build_vectors(self,c,model,force):
        if not model or model not in ai.models():
            raise ValueError('Выберите доступную локальную модель для поиска по смыслу.')
        reset=force or get_model(c)!=model
        total=c.execute('SELECT COUNT(*) FROM rec').fetchone()[0]
        if not total:
            raise ValueError('Сначала добавьте документы.')
        start=0 if reset else c.execute('SELECT COUNT(*) FROM vec').fetchone()[0]
        self.job.update(total=total,done=start,reused=0,label='Создаю векторы')
        # Exact input only. Bound the text and float32 payloads and discard them
        # on exit so a rebuild or model change can never use stale vectors.
        cache=OrderedDict()
        cache_bytes=0
        last=0
        length=0 if reset else c.execute('SELECT length(data) FROM vec LIMIT 1').fetchone()
        length=length[0] if length else 0
        while True:
            self.check()
            rows=c.execute('SELECT r.id,r.data FROM rec r WHERE r.id>? '+
               ('' if reset else 'AND NOT EXISTS (SELECT 1 FROM vec WHERE id=r.id) ')+
               'ORDER BY r.id LIMIT 16',(last,)).fetchall()
            if not rows:
                break
            inputs=[render_for_embedding(json.loads(zlib.decompress(row['data']))) for row in rows]
            batch={text:cache.get(text) for text in inputs}
            missing=[text for text,blob in batch.items() if blob is None]
            vectors=ai.embed(missing,model) if missing else []
            self.check()
            if len(vectors)!=len(missing):
                raise ValueError('Модель вернула неполный набор векторов.')
            for text,vector in zip(missing,vectors):
                blob=array.array('f',vector).tobytes()
                length=length or len(blob)
                if not blob or len(blob)!=length:
                    raise ValueError('Размер векторов изменился. Запустите полное перестроение.')
                batch[text]=blob
            for text,blob in batch.items():
                if text in cache:
                    cache.move_to_end(text)
                else:
                    cache[text]=blob
                    cache_bytes+=getsizeof(text)+getsizeof(blob)
            while len(cache)>1024 or cache_bytes>8*1024*1024:
                text,blob=cache.popitem(last=False)
                cache_bytes-=getsizeof(text)+getsizeof(blob)
            if reset:
                c.execute('DELETE FROM vec')
                c.execute("INSERT OR REPLACE INTO config VALUES('model',?)",(model,))
                reset=False
            c.executemany('INSERT INTO vec VALUES(?,?)',
                          ((row['id'],batch[text]) for row,text in zip(rows,inputs)))
            c.commit()
            self.job['done']+=len(rows)
            self.job['reused']+=len(rows)-len(missing)
            last=rows[-1]['id']

    @staticmethod
    def _meta(row):
        reason=row["error"] or ("Извлечено записей — "+str(row["n"]) if row["n"] else
            "Нет доступного текста. Файл пуст, имеет двоичный формат или требует отдельной программы.")
        name=row["name"]
        ext=Path(name).suffix[1:].upper()[:20] or "ФАЙЛ"
        return dict(id=-row["id"],root=row["root"],name=name,line=0,tag=ext,path="Сведения о файле",
                    raw=reason,fields=[["Имя", Path(name).name],["Размер",str(row["size"])+" Б" if row["size"] is not None else "—"],
                                       ["Содержание",reason]],context=[])

    def file_names(self,p,offset):
        where,args=['instr(name_fold,?)>0'],[folded(p.get('q',''))]
        if p.get('root'):
            where.append('root=?')
            args.append(int(p['root']))
        if p.get('file'):
            where.append('instr(name_fold,?)>0')
            args.append(folded(p['file']))
        clause=' FROM files WHERE '+' AND '.join(where)
        with self.db() as c:
            c.execute('BEGIN')
            total=c.execute('SELECT count(*)'+clause,args).fetchone()[0]
            rows=c.execute('SELECT *'+clause+' ORDER BY name_fold,id LIMIT ? OFFSET ?',args+[PAGE,offset])
            hits=[summary(self._meta(row),[],[]) for row in rows]
        return dict(total=total,hits=hits,offset=offset,page=PAGE,terms=[],pairs=[],semantic=False)

    def get(self,c,ident):
        if ident<0:
            row=c.execute('SELECT * FROM files WHERE id=?',(-ident,)).fetchone()
            if row:
                return self._meta(row)

        row=c.execute('SELECT r.id,r.data,f.root,f.name FROM rec r JOIN files f ON r.file=f.id WHERE r.id=?',(ident,)).fetchone()
        if not row:
            raise ValueError('Запись уже обновлена. Повторите поиск.')
        return unpack(row)

    def detail(self,ident):
        with self.db() as c:
            return self.get(c,int(ident))

    def search(self,p):
        semantic=p.get('mode')=='semantic'
        offset=max(0,min(2147483647,int(p.get('offset',0))))
        if p.get('mode')=='names':
            return self.file_names(p,offset)
        clause,args,terms,pairs=conditions(p,self.fts,semantic)
        src=' FROM rec r JOIN files f ON r.file=f.id '
        with self.db() as c:
            c.execute('BEGIN')
            if semantic:
                model=get_model(c)
                if not model or not c.execute('SELECT 1 FROM vec LIMIT 1').fetchone():
                    raise ValueError('В разделе «Модели» создайте индекс для поиска по смыслу.')
                if not terms:
                    raise ValueError('Напишите вопрос для поиска по смыслу. Для фильтров без вопроса выберите «По тексту».')
                if c.execute('SELECT COUNT(*) FROM vec').fetchone()[0]!=c.execute('SELECT COUNT(*) FROM rec').fetchone()[0]:
                    raise ValueError('Документы изменились. Дополните индекс в разделе «Модели».')
                qvec=ai.embed([' '.join(terms)],model)[0]
                # With no filters, score directly from vec without looking up
                # every record and filename. Only read details for this page.
                sql=('SELECT r.id,v.data'+src+'JOIN vec v ON v.id=r.id'+clause
                     if clause else 'SELECT id,data FROM vec')
                def scores():
                    for ident,blob in c.execute(sql,args):
                        v=array.array('f',blob)
                        if len(v)!=len(qvec):
                            raise ValueError('Размер векторов изменился. Перестройте индекс.')
                        yield _dot(v,qvec),ident
                ordered=heapq.nlargest(MAX_SEMANTIC,scores())
                total=len(ordered)
                ids=[ident for score,ident in ordered[offset:offset+PAGE]]
            else:
                total=c.execute('SELECT count(*)'+src+clause,args).fetchone()[0]
                ids=[r[0] for r in c.execute('SELECT r.id'+src+clause+' ORDER BY r.id DESC LIMIT ? OFFSET ?',args+[PAGE,offset])]
            hits=[]
            for ident in ids:
                d=self.get(c,ident)
                hits.append(summary(d,terms if not semantic else [],pairs))
        return dict(hits=hits,total=total,offset=offset,page=PAGE,terms=terms,pairs=pairs,semantic=semantic)

    def ask(self,p):
        ids=p.get('ids',[])
        if not isinstance(ids,list) or not 1<=len(ids)<=8:
            raise ValueError('Нужно от одной до восьми записей.')
        with self.db() as c:
            c.execute('BEGIN')
            hits=[self.get(c,int(i)) for i in ids]
        return ai.answer(p['question'],hits,p['model'])

    def export(self,p):
        if p.get('mode') in ('semantic','names'):
            raise ValueError('Экспорт доступен для поиска по содержимому.')
        clause,args,_,_=conditions(p,self.fts)
        sql='SELECT r.id,r.data,f.root,f.name,a.path dirname FROM rec r JOIN files f ON r.file=f.id JOIN roots a ON a.id=f.root'+clause+' ORDER BY r.id DESC'
        out=io.StringIO(newline='')
        out.write('\ufeff')
        writer=csv.writer(out,delimiter=';')
        writer.writerow(['Файл','Путь внутри','Номер строки, страницы или абзаца','Элемент','Поля','Контекст'])
        with self.db() as c:
            for row in c.execute(sql,args):
                d=unpack(row)
                parts=[str(Path(row['dirname'])/d['name']),d['path'],str(d['line']),d['tag']]
                for section in ['fields','context']:
                    parts.append(' | '.join(k+'='+v for k,v in d[section]))
                writer.writerow([safe_cell(x) for x in parts])
                if out.tell()>50000:
                    yield out.getvalue().encode('utf-8')
                    out.seek(0)
                    out.truncate()
        yield out.getvalue().encode('utf-8')


def safe_cell(s):
    if s.lstrip().startswith(('=','+','-','@')) or s.startswith(('\r','\t','\n')):
        return "'"+s
    return s


def summary(d,terms,pairs):
    words=[folded(x) for x in terms]
    exact={(folded(field_scope(k)[1]),folded(v)) for k,v in pairs}
    choices=[]
    for group in ('fields','context'):
        for k,v in d[group]:
            a,b=folded(k),folded(v)
            match=(a,b) in exact or any(t in a or t in b for t in words)
            if not v and not match:
                continue
            priority=(0 if match else 2)+(group=='context')
            pos=next((b.index(t) for t in words if t in b),0)
            start=max(0,pos-35)
            short=('…' if start else '')+v[start:start+150]+('…' if len(v)>start+150 else '')
            choices.append((priority,[k[:80],short,match]))
    choices.sort(key=lambda x:x[0])
    line=d['line']
    if (d['path'].startswith(('Строки ', 'Строка ')) or ' / Строки ' in d['path']) and words:
        for i,rawline in enumerate(d['raw'].split('\n')):
            if any(w in folded(rawline) for w in words):
                line+=i
                break
    return dict(id=d['id'],tag=d['tag'][:120],name=d['name'],root=d['root'],line=line,
                pairs=[x[1] for x in choices[:4]])
