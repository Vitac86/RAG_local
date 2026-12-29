"""Read ahead from a small window of files while the index writer runs.

Each stream has independent bounded buffers. Data never leaves RAM and only the
calling thread touches SQLite. Results and any parse errors retain file order.
"""
from collections import deque
from contextlib import contextmanager
import os
import queue
import threading

_CHUNK=192
_BYTES=512*1024
_WINDOW=6


def _readers(entries):
    # One producer and one DB writer for a local disk. A second producer
    # hides round trips on UNC paths and mapped Windows drives.
    if os.name=='nt' and entries and (os.cpu_count() or 1)>=4:
        path=entries[0][0]
        if path.drive.startswith('\\\\'):
            return 2
        if path.anchor:
            import ctypes
            try:
                if ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(path.anchor))==4:
                    return 2
            except (OSError,AttributeError):
                pass
    return 1


@contextmanager
def prefetch(entries, reader, check, *, workers=None):
    if workers is None:
        workers=_readers(entries)
    if not workers:
        yield ((entry,reader(entry)) for entry in entries)
        return
    done=threading.Event()
    work=queue.Queue()
    pending=deque()
    source=iter(entries)

    def send(channel,block,end):
        while not done.is_set() and not channel.abandoned:
            try:
                channel.put((block,end),timeout=.10)
                return True
            except queue.Full:
                pass
        return False

    def prepare(entry,channel):
        block=[]
        size=0
        try:
            for row in reader(entry):
                if done.is_set() or channel.abandoned:
                    return
                block.append(row)
                size+=len(row[1])*2+len(row[2])
                if size>=_BYTES or len(block)>=_CHUNK:
                    if not send(channel,block,None):
                        return
                    block=[]
                    size=0
        except BaseException as exc:
            send(channel,(),exc)
        else:
            send(channel,block,True)

    def produce():
        while not done.is_set():
            item=work.get()
            if item is None or done.is_set():
                return
            prepare(*item)
            del item

    def consume(channel):
        while True:
            check()
            try:
                block,end=channel.get(timeout=.10)
            except queue.Empty:
                continue
            if isinstance(end,BaseException):
                raise end
            yield from block
            if end:
                return

    def schedule():
        for entry in source:
            channel=queue.Queue(maxsize=2)
            channel.abandoned=False
            pending.append((entry,channel))
            work.put((entry,channel))
            return True
        return False

    def sequences():
        while pending:
            check()
            entry,channel=pending.popleft()
            yield entry,consume(channel)
            channel.abandoned=True
            check()
            schedule()

    threads=[]
    try:
        for _ in range(_WINDOW):
            check()
            if not schedule():
                break
        for n in range(min(workers,len(pending))):
            thread=threading.Thread(target=produce,daemon=True,name=f'FolioReader{n}')
            thread.start()
            threads.append(thread)
        yield sequences()
    finally:
        done.set()
        for thread in threads:
            work.put(None)
        # A disconnected share can block inside the OS. Never wait forever.
        for thread in threads:
            thread.join(timeout=.2)

