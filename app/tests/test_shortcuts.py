"""Exercise Windows virtual-key inputs and Russian Tk keysyms without a live desktop."""
import unittest
from types import SimpleNamespace
from unittest.mock import Mock
import shortcuts


class ShortcutTests(unittest.TestCase):
    def test_windows_codes_do_not_require_latin_characters(self):
        for key in 'acvxzyks':
            for symbol in ('??', '', 'Cyrillic_ef', key.upper()):
                with self.subTest(key=key, symbol=symbol):
                    self.assertEqual(shortcuts.key_name(ord(key.upper()), symbol, True), key)
        self.assertEqual(shortcuts.key_name(13, '??', True),'return')

    def test_cyrillic_symbols(self):
        for ru,latin in zip('фсмчянлы','acvxzyks'):
            self.assertEqual(shortcuts.key_name(77, ru.upper(), False), latin)
        self.assertEqual(shortcuts.key_name(39, 'Cyrillic_YERU', False), 's')
        self.assertEqual(shortcuts.key_name(38, 'Cyrillic_ef', False), 'a')
        self.assertEqual(shortcuts.key_name(90, 'KP_Enter', False), 'return')

    def test_scope_modifiers_and_revision(self):
        root=Mock()
        root.tk.call.return_value='win32'
        app=SimpleNamespace(root=root,sql_window=Mock(),open_sql=Mock())
        sql=app.sql_window
        sql.active=False
        shortcuts.install(app)
        handle=root.bind_class.call_args.args[2]
        target=Mock()
        target.winfo_toplevel.return_value=sql.win
        def send(code, mask=4):
            return handle(SimpleNamespace(widget=target,state=mask,keycode=code,keysym='??'))
        for flags in (0,1,4|0x8,4|0x20000):
            self.assertIsNone(send(83,flags))
        sql.save.assert_not_called()
        self.assertEqual(send(83),'break')
        sql.save.assert_called_once_with()
        self.assertEqual(send(13,5),'break')
        sql.generate.assert_called_once_with(revise=True)
        target.winfo_toplevel.return_value=Mock()
        self.assertIsNone(send(13,5))
        sql.generate.assert_called_once()
        target.winfo_toplevel.return_value=root
        self.assertEqual(send(83,5),'break')
        app.open_sql.assert_called_once_with()


if __name__ == '__main__':
    unittest.main()
