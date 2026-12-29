"""Фолио — запуск без терминала через pythonw.exe."""
import sys
import os
from pathlib import Path

sys.dont_write_bytecode = True


def error(text):
    if os.name == 'nt':
        import ctypes
        ctypes.windll.user32.MessageBoxW(None, str(text), 'Фолио', 0x10)
    elif sys.stderr is not None:
        print(text, file=sys.stderr)


def main():
    if sys.version_info < (3, 10):
        error('Для Фолио нужен Python 3.10 или новее с компонентом Tcl/Tk.')
        return
    if os.name == 'nt':
        import ctypes
        try:
            ctypes.windll.user32.SetProcessDPIAware()
            ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID('Folio.LocalRAG')
        except OSError:
            pass
    try:
        import tkinter as tk
        from tkinter import messagebox
    except ImportError:
        error('В установленном Python отсутствует Tk. В установщике Python выберите Modify и включите tcl/tk and IDLE.')
        return
    from engine import Index
    from desktop_support import DATA, exclusive
    from desktop import Folio

    DATA.mkdir(parents=True, exist_ok=True, mode=0o700)
    with exclusive(DATA):
        root = tk.Tk()
        root.withdraw()
        root.report_callback_exception = lambda kind, ex, tb: messagebox.showerror(
            'Фолио', str(ex) or kind.__name__, parent=root)
        ui = Folio(root, Index(DATA / 'index.db'))
        root.deiconify()
        root.mainloop()


if __name__ == '__main__':
    try:
        main()
    except Exception as ex:
        error('Не удалось открыть Фолио.\n\n' + (str(ex) or type(ex).__name__))

