"""Системные функции настольного Фолио. Модуль не требует запущенного Tk."""
from __future__ import annotations

import os
import re
import stat
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from pathlib import Path

HOME = Path(__file__).resolve().parent
DATA = Path(os.environ.get('LOCALAPPDATA') or Path.home() / '.local' / 'share') / 'LocalRAG'
GPU_MODES = {'Авто':-1, 'GPU · 4 слоя':4, 'GPU · 8 слоёв':8, 'GPU · 16 слоёв':16,
             'GPU · 24 слоя':24, 'GPU · 32 слоя':32, 'Только CPU':0}


@contextmanager
def exclusive(folder: Path):
    """Блокируем тот же файл и тот же байт, что и в Фолио 1.0."""
    folder = Path(folder)
    folder.mkdir(parents=True, mode=0o700, exist_ok=True)
    # Файл остаётся на месте. Блокировку снимает ОС при закрытии дескриптора.
    with (folder / 'session.lock').open('a+b') as lock:
        lock.seek(0)
        try:
            if os.name == 'nt':
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise RuntimeError('Индекс уже открыт. Перейдите в первое окно Фолио '
                               'или закройте его перед повторным запуском.') from exc
        yield


def reveal(path: Path):
    """Выделить документ в файловом менеджере, не запуская сам документ."""
    path = Path(path)
    if not path.is_file():
        raise ValueError('Документ недоступен. Проверьте папку и обновите индекс.')
    path = path.resolve(strict=True)
    if sys.platform == 'win32':
        explorer = os.path.join(os.environ.get('SystemRoot', r'C:\Windows'), 'explorer.exe')
        # Explorer разделяет параметры запятыми. В кавычках нужен и путь
        # с запятой без пробелов, для которого list2cmdline их не добавляет.
        subprocess.Popen(f'"{explorer}" /select,"{path}"', executable=explorer, shell=False)
    elif sys.platform == 'darwin':
        subprocess.Popen(['open', '-R', str(path)])
    else:
        subprocess.Popen(['xdg-open', str(path.parent)], stdout=subprocess.DEVNULL,
                         stderr=subprocess.DEVNULL)


def _check_output(idx, target: Path):
    """Проверить существующий файл перед заменой, в том числе через псевдонимы."""
    try:
        info = target.lstat()
    except FileNotFoundError:
        return
    if not stat.S_ISREG(info.st_mode) or info.st_nlink > 1:
        raise ValueError('Выберите обычный файл CSV или укажите новое имя.')
    real = target.resolve(strict=True)
    if real == idx.path.resolve() or HOME in real.parents:
        raise ValueError('Выберите место за пределами файлов программы и базы Фолио.')
    # Папка может ещё сканироваться, поэтому проверяем и не проиндексированные файлы.
    with idx.db() as db:
        for (base,) in db.execute('SELECT path FROM roots'):
            if Path(base) in real.parents:
                raise ValueError('Файл находится в папке с исходными документами. '
                                 'Задайте новое имя CSV или выберите другую папку.')


def save_csv(idx, params: dict, path: Path):
    """Передать весь поток экспорта на диск и заменить цель только после успеха."""
    path = Path(path)
    if path.suffix.casefold() != '.csv' or (os.name == 'nt' and ':' in path.name):
        raise ValueError('Укажите имя файла с расширением .csv.')
    target = path.parent.resolve(strict=True) / path.name
    _check_output(idx, target)
    temp = tempfile.NamedTemporaryFile(dir=target.parent, prefix='.folio-', suffix='.tmp',
                                       mode='wb', delete=False)
    staging = Path(temp.name)
    try:
        with temp:
            for chunk in idx.export(params):
                temp.write(chunk)
            temp.flush()
            os.fsync(temp.fileno())
        # До окончания длительного экспорта папку могли добавить в индекс.
        _check_output(idx, target)
        os.replace(staging, target)
    finally:
        staging.unlink(missing_ok=True)


_CHAT = (
    'qwen3.5', 'qwen3', 'qwen2.5', 'gemma3', 'gemma4', 'llama3.2', 'llama3.1',
    'mistral', 'mistral-small', 'mistral-small3.1', 'gemma2', 'llama3', 'phi4',
    'phi4-mini', 'deepseek-r1', 'gpt-oss', 'qwen2', 'phi3', 'llama2', 'qwen2.5-coder',
)
_EMBED = (
    'bge-m3', 'qwen3-embedding', 'embeddinggemma', 'nomic-embed-text',
    'mxbai-embed-large', 'snowflake-arctic-embed2', 'snowflake-arctic-embed',
    'all-minilm', 'bge-large', 'paraphrase-multilingual',
)


def suggest_models(names: list[str]) -> tuple[str, str]:
    """Выбрать известные семейства. Наличие и возможности проверяет ollama_local."""
    candidates = []
    for name in names:
        if not isinstance(name, str) or not re.fullmatch(r'[a-zA-Z0-9][a-zA-Z0-9_./:-]{0,255}', name):
            continue
        lower = name.casefold()
        if any(mark in lower for mark in ('cloud', 'remote', '://')):
            continue
        family, _, tag = lower.rsplit('/', 1)[-1].partition(':')
        candidates.append((family, tag, name))

    def pick(families):
        ranked = []
        for family, tag, name in candidates:
            if family not in families:
                continue
            if families is _CHAT and ('embed' in tag or 'rerank' in tag):
                continue
            preferred = family in ('qwen3.5', 'qwen3') and tag.split('-')[0] == '4b'
            ranked.append((not preferred, families.index(family),
                           tag not in ('', 'latest', '4b'), name.casefold(), name))
        return min(ranked)[-1] if ranked else ''

    return pick(_CHAT), pick(_EMBED)


def role_lists(catalog):
    """Use Ollama capabilities. Fall back to known families on older servers."""
    chats, embeddings = [], []
    for name, caps in catalog.items():
        if caps:
            can_chat = 'completion' in caps
            can_embed = 'embedding' in caps
        else:
            # Unknown custom aliases stay selectable for a manual test.
            chat, embed = suggest_models([name])
            can_chat, can_embed = not embed, not chat
        if can_chat:
            chats.append(name)
        if can_embed:
            embeddings.append(name)
    return chats, embeddings
