"""Semantic ranking and bounded embedding reuse, with synthetic local inputs only."""
import array
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import engine


class VectorTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.index = engine.Index(Path(folder.name) / "index.sqlite")
        with self.index.db() as c:
            c.execute("INSERT INTO roots(path) VALUES(?)", (folder.name,))
            c.execute("INSERT INTO files(root,name,name_fold,n,error) VALUES(1,'doc.xml','doc.xml',0,'')")
        names = patch.object(engine.ai, "models", return_value=["test", "alt"])
        names.start()
        self.addCleanup(names.stop)

    def add(self, keys):
        with self.index.db() as c:
            for n, key in enumerate(keys, 1):
                d = dict(line=n, tag="Row", fields=[["Key", key]], context=[], path=f"/Row[{n}]")
                body, data = engine.serialize(d)
                c.execute("INSERT INTO rec(file,tag,body,data) VALUES(1,'row',?,?)", (body, data))

    def build(self, model="test", force=False):
        with self.index.db() as c:
            self.index.build_vectors(c, model, force)

    def test_exact_reuse_retains_rows_scores_ties_and_filters(self):
        self.add(["A", "B", "a", "C"] * 21)
        embeddings = {"A": [1., 0.], "B": [0., 1.], "a": [-1., 0.], "C": [0., -1.]}
        def encode(texts, model):
            return [embeddings[t[-1]] for t in texts]
        with patch.object(engine.ai, "embed", side_effect=encode) as embed:
            self.build()
            self.assertEqual(embed.call_count, 1)
            self.assertEqual(len(embed.call_args.args[0]), 4)
            self.assertEqual(self.index.job["reused"], 80)
            self.assertEqual(self.index.status()["vectors"], 84)
            query = dict(q="A", mode="semantic")
            pages = [self.index.search(dict(query, offset=n)) for n in (0, engine.PAGE)]
            ids = [row["id"] for page in pages for row in page["hits"]]
            expected = sorted(range(1, 85), key=lambda i: ((1,0,-1,0)[(i-1)%4],i), reverse=True)
            self.assertEqual(ids, expected[:engine.MAX_SEMANTIC])
            scoped = self.index.search(dict(query, q="A Key=B", root=1, tag="Row", file="DOC"))
            self.assertEqual([row["id"] for row in scoped["hits"]], list(range(82, 0, -4)))
            embed.reset_mock()
            self.build()
            embed.assert_not_called()
            self.build(force=True)
            self.build("alt")
            self.assertEqual([call.args[1] for call in embed.call_args_list], ["test", "alt"])

    def test_cancel_keeps_complete_batches_and_stale_query_skips_model(self):
        self.add([str(n) for n in range(35)])
        def encode(texts, model):
            if self.index.job["done"]:
                self.index.cancel.set()
            return [[1., 0.] for t in texts]
        with patch.object(engine.ai, "embed", side_effect=encode) as embed:
            with self.assertRaises(engine.Cancelled):
                self.build()
            n = self.index.status()["vectors"]
            self.assertTrue(0 < n < 35)
            self.index.cancel.clear()
            embed.reset_mock()
            with self.assertRaisesRegex(ValueError, "Дополните"):
                self.index.search(dict(q="тест", mode="semantic"))
            embed.assert_not_called()
            embed.side_effect = lambda texts, model: [[1., 0.] for t in texts]
            self.build()
            self.assertEqual(sum(len(x.args[0]) for x in embed.call_args_list), 35-n)
            self.assertEqual(self.index.status()["vectors"], 35)

    def test_invalid_rebuild_preserves_previous_vectors(self):
        self.add(["A", "B"])
        with patch.object(engine.ai, "embed", return_value=[[1., 0.], [0., 1.]]) as embed:
            self.build()
            for invalid in ([[1.]], [[1.], [0., 1.]]):
                embed.return_value = invalid
                with self.assertRaises(ValueError):
                    self.build("alt")
                self.assertEqual(self.index.status()["model"], "test")
                self.assertEqual(self.index.status()["vectors"], 2)
            with self.index.db() as c:
                self.assertEqual(c.execute("SELECT data FROM vec WHERE id=1").fetchone()[0],
                                 array.array("f", [1., 0.]).tobytes())


if __name__ == "__main__":
    unittest.main()
