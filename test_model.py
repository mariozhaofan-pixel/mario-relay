"""Synthetic fixtures only. The real CLI is never opened."""
import unittest
import threading
from unittest.mock import patch
from dm_engine import SYNTH, Worker, Turn, clock, safe, clean, follows_topic


class Dummy:
    init_ms=10
    replies=('补张侧脸试试','只改一个变量','中间加个关键帧','同一镜头多跑几次',
             '先放个等高人偶','先画俯视图','一条样片不够')
    def __init__(self):
        self.calls=[]
    def infer(self,q,ctx=(),cancel=None,timeout=16):
        self.calls.append(q)
        return dict(text=self.replies[SYNTH.index(q)],ttft=2,ms=15,complete=True)


class ModelTest(unittest.TestCase):
    def setUp(self):
        proc=patch('codex_bridge.subprocess.Popen', side_effect=AssertionError('offline'))
        self.popen=proc.start()
        self.addCleanup(proc.stop)
        self.addCleanup(self.popen.assert_not_called)
        self.d=Dummy()
        self.w=Worker(lambda:self.d)
        self.addCleanup(self.w.close)

    def ask(self,**kwargs):
        d=dict(key='one',question=SYNTH[0],epoch=self.w.seq,at=clock(),origin='synthetic')
        return self.w.request(Turn(**(d|kwargs)))['status']

    def run_screen(self):
        self.w.start()
        self.w.task.join(2)
        self.assertFalse(self.w.task.is_alive())

    def test_off_by_default(self):
        self.assertEqual(self.w.view()['stage'],'OFF')
        self.assertEqual(self.ask(),'OFF')
        self.assertFalse(self.d.calls)

    def test_scale_reference(self):
        for reply in ('放个等高人偶当参照','先放个方块占位','先用等身人模','先加相机'):
            self.assertTrue(follows_topic(reply,'Blender 定机位'))
        for reply in ('打开文件看看','感觉挺不错'):
            self.assertFalse(follows_topic(reply,'Blender 定机位'))

    def test_sensitive(self):
        for x in ('付款','地址','轉帳','执行指令','帮我调用模型','模型:http://abc','号码１２３４','安卓安装'):
            self.assertFalse(clean(x))
        for x in ('我来给你做','已经付钱','马上点击','请稍等','保证没问题'):
            self.assertFalse(safe(x,'test'))

    def test_scope_and_dedup(self):
        self.run_screen()
        self.assertEqual(self.w.status,'READY')
        self.w.start()
        self.assertEqual(self.d.calls,list(SYNTH))
        self.assertEqual(len(set(SYNTH)),7)
        for args in [dict(own=True),dict(origin='external'),dict(peer='other')]:
            self.assertEqual(self.ask(**args),'SCOPE')
        self.assertEqual(self.ask(at=clock()-5),'STALE')
        self.assertEqual(self.ask(epoch=0),'STALE')
        self.assertEqual(self.ask(question='其他合成问题'),'SILENT')
        self.assertEqual(self.ask(),'CANDIDATE')
        self.assertEqual(self.ask(),'DUPLICATE')
        self.assertEqual(len(self.d.calls),7)
        self.assertFalse(self.w.view()['send_allowed'])
        self.w.close()
        self.assertEqual(self.ask(),'OFF')
        self.assertFalse(self.w.view()['verified'])

    def test_review_on_repetition(self):
        self.d.replies=(self.d.replies[0],)*7
        self.run_screen()
        self.assertEqual(self.w.status,'REVIEW')
        self.assertFalse(self.w.accepted)
        self.assertEqual(self.ask(),'OFF')

    def test_stop_while_generating(self):
        started,done=threading.Event(),threading.Event()
        orig=self.d.infer
        def delayed(*a,**k):
            started.set()
            done.wait(1)
            return orig(*a,**k)
        self.d.infer=delayed
        self.w.start()
        self.assertTrue(started.wait(1))
        self.w.close()
        done.set()
        self.w.task.join(2)
        self.assertEqual(self.w.status,'STOPPED')
        self.assertFalse(self.w.view()['examples'])
        self.assertFalse(self.w.view()['verified'])
