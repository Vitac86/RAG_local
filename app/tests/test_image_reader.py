"""Offline vision API simulation, using only small synthetic test fixtures."""
import base64
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import image_reader
import ollama_local as api


MODEL = "qwen3.5:4b"
PNG = base64.b64decode("iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mNk+A8AAQUBAScY42YAAAAASUVORK5CYII=")
WEBP = base64.b64decode("UklGRhoAAABXRUJQVlA4TA0AAAAvAAAAEAcQERGIiP4HAA==")
# Only container signatures are parsed locally. The mock does not decode pixels.
JPEG = b"\xff\xd8\xff\xe0\x00\x10JFIF\x00\x01\x01\x00\x00\x01\x00\x01\x00\x00\xff\xd9"


class TestImageReader(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.path = self.folder / "скан записей.PNG"
        self.path.write_bytes(PNG)
        self.routes = {
            "/api/tags": {"models": [{"name": MODEL}, {"name": "plain:2"},
                                     {"name": "alias", "remote_host": "example.invalid"}]},
            "/api/show": {"capabilities": ["completion", "vision"]},
            "/api/chat": {"done": True, "message": {"content": "Код\t00127\r\nСумма\t4,01\n"}},
        }
        self.log = []

        def fake(path, payload=None, timeout=None):
            self.log.append((path, payload))
            return self.routes[path]

        mock = patch.object(api, "_call", side_effect=fake)
        mock.start()
        self.addCleanup(mock.stop)

    def test_formats_and_local_preflight(self):
        for extension, content in [("PNG", PNG), ("JpG", JPEG), ("jpeg", JPEG), ("webp", WEBP)]:
            with self.subTest(ext=extension):
                self.log.clear()
                path = self.path.with_suffix("." + extension)
                path.write_bytes(content)
                self.assertEqual(image_reader.recognize(path, MODEL), "Код\t00127\nСумма\t4,01")
                self.assertEqual([x[0] for x in self.log], ["/api/tags", "/api/show", "/api/chat"])
                payload = self.log[-1][1]
                self.assertIs(payload["think"], False)
                self.assertIs(payload["stream"], False)
                self.assertEqual(payload["model"], MODEL)
                self.assertNotIn(path.name, str(payload))
                self.assertEqual(base64.b64decode(payload["messages"][1]["images"][0]), content)
                self.assertEqual(path.read_bytes(), content)

    def test_bad_files_never_contact_model(self):
        for ext, content in [("jpg", PNG), ("txt", PNG), ("webp", b"RIFF"), ("png", b"")]:
            path = self.path.with_suffix("." + ext)
            path.write_bytes(content)
            with self.assertRaises(api.OllamaError):
                image_reader.recognize(path, MODEL)
        with self.path.open("wb") as out:
            out.truncate(10 * 1024 * 1024 + 1)
        with self.assertRaisesRegex(api.OllamaError, "10 МБ"):
            image_reader.recognize(self.path, MODEL)
        self.path.unlink()
        with self.assertRaisesRegex(api.OllamaError, "прочитать"):
            image_reader.recognize(self.path, MODEL)
        self.assertFalse(self.log)

    def test_no_image_sent_without_local_vision(self):
        for name in ("", "alias", "fake:cloud", "missing"):
            with self.assertRaises(api.OllamaError):
                image_reader.recognize(self.path, name)
        for meta in ({"capabilities": ["completion"]}, {"capabilities": []},
                     {"capabilities": ["vision"], "remote_host": "example.invalid"}):
            self.routes["/api/show"] = meta
            with self.assertRaises(api.OllamaError):
                image_reader.recognize(self.path, MODEL)
        self.assertNotIn("/api/chat", [p for p, _ in self.log])

    def test_no_text_and_no_thinking_option_for_regular_model(self):
        self.routes["/api/chat"]["message"]["content"] = "NO_TEXT"
        self.assertIn("не обнаружен", image_reader.recognize(self.path, "plain:2"))
        self.assertNotIn("think", self.log[-1][1])

    def test_incomplete_and_untrusted_output(self):
        for reply in ({"done": False}, {"done_reason": "length"}, {"remote_model": "alias"},
                      {"message": {}}, {"message": {"content": 3}}):
            self.routes["/api/chat"] = {"message": {"content": "test"}, **reply}
            with self.assertRaises(api.OllamaError):
                image_reader.recognize(self.path, MODEL)


if __name__ == "__main__":
    unittest.main()
