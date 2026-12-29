"""The index writer must see file order, parser errors and cancellation."""
import threading
import unittest
from scan_prefetch import prefetch
from engine import Cancelled


class Pipeline(unittest.TestCase):
    def test_out_of_order_completion_and_interrupted_reader(self):
        completed=threading.Event()
        def produce(i):
            if i==0:
                if not completed.wait(3):
                    raise AssertionError('no read-ahead')
            if i==1:
                completed.set()
            for n in range(650):
                if n==550 and i==2:
                    raise ValueError('late parse error')
                yield i,str(n),b'bytes'
        consumed=[]
        with prefetch(range(10),produce,lambda:None,workers=2) as streams:
            for i,rows in streams:
                consumed.append(i)
                if i==2:
                    with self.assertRaisesRegex(ValueError,'late parse'):
                        list(rows)
                elif i!=4:
                    self.assertEqual(list(rows),[(i,str(n),b'bytes') for n in range(650)])
                else:
                    self.assertEqual(next(rows)[0],4)
        self.assertEqual(consumed,list(range(10)))

    def test_cancel_while_waiting_for_new_block(self):
        trigger=threading.Event()
        release=threading.Event()
        done=threading.Event()
        def produce(i):
            trigger.set()
            release.wait(5)
            done.set()
            yield i,'',b'x'
        def check():
            if trigger.is_set():
                raise Cancelled()
        try:
            with self.assertRaises(Cancelled):
                with prefetch(range(8),produce,check,workers=1) as streams:
                    for _,rows in streams:
                        list(rows)
        finally:
            release.set()
        self.assertTrue(done.wait(2))

