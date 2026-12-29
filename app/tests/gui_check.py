"""Для проверки приложения запустите этот файл из Python с поддержкой Tk.

Настоящие Tk, XML-парсер и индекс. Только временные документы. Без сетевых вызовов.
"""
import sys
import tempfile
import time
import tkinter as tk
from pathlib import Path
from tkinter import messagebox
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import ollama_local as ai
from desktop import Folio, u
from engine import Index, PAGE

REPORT = 'Сводка отчётов № 728, ' + 'ABC-2026-12-31_' * 8 + 'отдел 3 (итог).xml'


def documents(folder):
    folder.mkdir()
    count = PAGE * 2 + 5
    rows = [f'<Row Code="{i:05}" Group="{i % 3}"/>' for i in range(count)]
    # В том же файле есть другое имя элемента, в другом файле — тот же элемент.
    rows.append('<Summary Group="1" Code="other-tag"/>')
    (folder / REPORT).write_text('<Report>\n' + '\n'.join(rows) + '\n</Report>', encoding='utf-8')
    (folder / 'Поправка.xml').write_bytes(b'<Row Group="1" Code="previous"/>')
    (folder / 'Макет.bin').write_bytes(b'\x00\xff\x01\x00')
    return count


def exercise(root, ui, folder, count, errors):
    idx = ui.idx

    def wait(label, ready):
        deadline = time.monotonic() + 8
        while True:
            root.update()
            if errors:
                raise errors[0]
            if ready():
                return
            if time.monotonic() > deadline:
                raise TimeoutError(f'{label}. Задание {idx.job}, параметры {ui.params}, '
                                   f'найдено {ui.page_data.get("total")}, '
                                   f'выбрано {getattr(ui, "selected", None)}')
            time.sleep(.01)

    def idle():
        return not ui.active_job and not idx.job['active']

    def selection(i):
        wait(f'Выбор записи {i}', lambda: len(ui.items) > i and ui.chosen and ui.selected == i
             and ui.chosen['id'] == ui.items[i]['id'])
        assert ui.chosen == idx.detail(ui.items[i]['id']), 'Карточка не совпадает с выбранной записью'

    def page(total, offset=0, mode='text'):
        wait('Обновление результатов', lambda: idle() and ui.page_data
             and ui.page_data['offset'] == offset and ui.page_data['total'] == total)
        assert ui.params['mode'] == mode
        expected = idx.search({**ui.params, 'offset': offset})
        assert ui.items == expected['hits'], 'В окне отображается другая страница индекса'
        if total:
            selection(0)
        else:
            assert not ui.items and not ui.chosen, 'В пустой выдаче осталась старая карточка'
        return [d['id'] for d in ui.items]

    def scroll_positions(parent):
        # Стандартный интерфейс прокрутки Tk. Не зависит от типа или имени виджета.
        positions = {}
        for child in parent.winfo_children():
            view = getattr(child, 'yview', None)
            if callable(view) and child.winfo_ismapped():
                bounds = view()
                if bounds and len(bounds) == 2 and bounds[1] - bounds[0] < 1:
                    positions[child] = bounds[0]
            positions.update(scroll_positions(child))
        return positions

    def click(widget, y=None):
        root.update()
        assert widget.winfo_ismapped()
        point = {'x': widget.winfo_width() // 2,
                 'y': widget.winfo_height() // 2 if y is None else y}
        assert 0 <= point['y'] < widget.winfo_height()
        for kind in ('<Motion>', '<ButtonPress-1>', '<ButtonRelease-1>'):
            if widget.winfo_exists():
                widget.event_generate(kind, **point)
        root.update()

    def check_list_width():
        canvas = ui.list
        labels = [item for item in canvas.find_all() if canvas.type(item) == 'text']
        assert len(labels) >= len(ui.items), 'Не все результаты отрисованы'
        for item in labels:
            left, _, right, _ = canvas.bbox(item)
            assert left >= 0 and right <= canvas.winfo_width(), 'Текст выходит за границы списка'

    assert not ui.status['roots']
    ui.run_job('scan', {'path': str(folder)})
    total = count + 2
    first = page(total)
    assert len(first) == PAGE and ui.files == 3 and not idx.status()['errors']
    assert not ui.auto_chat and not ui.model_names and not ui.status['chat']

    original_size = root.geometry()
    root.geometry(f'{u(900)}x{u(590)}')
    wait('Сжатие окна', lambda: root.winfo_width() == u(900))
    check_list_width()
    canvas = ui.list
    click(canvas, ui.row_h + ui.row_h // 2)
    selection(1)
    assert ui.location(ui.chosen) == folder / REPORT
    assert ui.location(ui.chosen).is_file()
    # Один и тот же пиксель после движения колеса указывает на другую запись.
    y = ui.row_h // 2
    for _ in range(6):
        canvas.event_generate('<MouseWheel>', x=30, y=y, delta=-120)
    root.update()
    top = canvas.canvasy(0)
    assert top > ui.row_h
    target = int((top + y) // ui.row_h)
    click(canvas, y)
    selection(target)
    assert ui.chosen['id'] == first[target], 'Щелчок не учёл положение прокрутки'
    for _ in range(6):
        canvas.event_generate('<MouseWheel>', x=30, y=y, delta=120)
    root.update()
    assert canvas.canvasy(0) < top
    click(canvas, y)
    selection(0)
    root.geometry(original_size)
    root.update()
    check_list_width()
    print('Клики на canvas, колесо мыши и длинные имена при изменении размера — OK', flush=True)

    before = scroll_positions(root)
    # Быстрые переходы проверяют, что запоздалая карточка не сменит активную.
    for _ in range(PAGE - 1):
        ui.step(1)
        root.update()
    selection(PAGE - 1)
    after = scroll_positions(root)
    moved = [w for w in before.keys() & after.keys() if after[w] > before[w]]
    assert moved, 'При переходе к последней записи список остался в начале'
    for _ in range(PAGE - 1):
        ui.step(-1)
        root.update()
    selection(0)
    back = scroll_positions(root)
    assert any(back.get(w, 1) < after[w] for w in moved), 'Список не вернулся к первой записи'

    click(ui.next)
    second = page(total, PAGE)
    ui.turn(1)
    last = page(total, PAGE * 2)
    assert len(last) == total % PAGE
    assert len(set(first + second + last)) == total, 'Потери или дубли при смене страниц'
    click(ui.prev)
    assert page(total, PAGE) == second
    ui.turn(-1)
    assert page(total) == first
    print('Пагинация и прокрутка вперёд и назад — OK', flush=True)

    if not ui.filter_visible:
        ui.toggle()
    ui.query.set('Group=1')
    ui.file.set('СВОДКА')
    ui.tag.set('Row')
    ui.search()
    page(len(range(1, count, 3)))
    for item in ui.items:
        assert item['name'] == REPORT and item['tag'] == 'Row'
        assert ['Group', '1'] in idx.detail(item['id'])['fields']
    ui.reset()
    assert page(total) == first
    assert not any(v.get() for v in (ui.query, ui.tag, ui.file))
    assert not ui.params.get('root')
    print('Запрос, фильтры имени и элемента, сброс — OK', flush=True)

    ui.field('Code', '00007', True)
    page(1)
    record = ui.chosen
    assert 'Code="00007"' in record['raw']
    for tab in ('raw', 'ask', 'raw', 'fields'):
        ui.inspect(record, tab)
        wait(f'Вкладка {tab}', lambda: ui.current_tab == tab)
        selection(0)
        assert ui.chosen == record
    print('Фрагмент, ИИ без модели и возврат к исходной записи — OK', flush=True)

    # Вторая строка поиска должна заменить первую, даже если та ещё ищется.
    ui.query.set('Group=1')
    ui.search()
    ui.query.set('Макет')
    ui.search()
    page(0)
    ui.by_name()
    page(1, mode='names')
    assert ui.chosen['id'] < 0 and ui.location(ui.chosen) == folder / 'Макет.bin'
    ui.reset()
    assert page(total) == first
    print('Пустая выдача и поиск двоичного файла по имени — OK', flush=True)

    ui.query.set('Code=previous')
    ui.search()
    page(1)
    changed = folder / 'Поправка.xml'
    changed.write_bytes(b'<Row Group="2" Code="replacement"/>')
    ui.folders()
    ui.folder_action('scan', ui.status['roots'][0])
    page(0)
    assert idx.job['changed'] == 1 and idx.search({'q': 'Code=previous'})['total'] == 0
    ui.query.set('Code=replacement')
    ui.search()
    revised = page(1)
    assert ui.location(ui.chosen) == changed
    ui.run_job('scan', {})
    assert page(1) == revised and idx.job['changed'] == 0
    assert idx.search({})['total'] == total
    print('Изменение XML и повторная проверка без дублей — OK', flush=True)

    originals = {f.name: f.read_bytes() for f in folder.iterdir()}
    ui.folders()
    ui.folder_action('remove', ui.status['roots'][0])
    wait('Удаление папки из индекса', lambda: idle() and not ui.status['roots'])
    assert not ui.items and not ui.chosen
    assert not idx.status()['roots'] and idx.search({})['total'] == 0
    assert idx.search({'mode': 'names'})['total'] == 0
    assert {f.name: f.read_bytes() for f in folder.iterdir()} == originals
    print('Удаление папки из поиска с сохранением оригиналов — OK', flush=True)


def main():
    errors = []

    def failure(*args, **kwargs):
        errors.append(AssertionError((args, kwargs.get('message'))))

    with tempfile.TemporaryDirectory() as temp, \
            patch.object(ai, 'models', side_effect=ai.OllamaError('Нет подключения')), \
            patch.object(ai, '_call', side_effect=AssertionError('Сетевой вызов')) as api, \
            patch.object(messagebox, 'showerror', side_effect=failure), \
            patch.object(messagebox, 'askyesno', return_value=True):
        base = Path(temp).resolve()
        folder = base / 'Отчёты теста'
        count = documents(folder)
        root = tk.Tk()
        root.report_callback_exception = lambda kind, value, tb: errors.append(value.with_traceback(tb))
        ui = Folio(root, Index(base / 'index.db'))
        try:
            exercise(root, ui, folder, count, errors)
            api.assert_not_called()
        finally:
            ui.close()


if __name__ == '__main__':
    main()
