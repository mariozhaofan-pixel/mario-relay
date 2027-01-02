"""Window-bound text recovery against temporary SQLite and a synthetic editor."""
from contextlib import ExitStack,closing
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch
import sqlite3

import numpy as np

import studio_draft_journal as journal
import studio_fields as fields
import studio_runtime as runtime
import studio_send as send
import studio_text_outbox as outbox
import studio_window_writer as writer
from studio_context import ContextStore
from studio_capture import Target

NEW=(("left","基线",180),("right","早前回复",240),("left","Python 如何排查？",310))


def target(key,kind):
    return Target(key,"演示 "+key,ord(key),2,3,4,kind,True,360,911,selected=True)


class Recovery(TestCase):
    def test_background_long_single_line_uses_native_units_and_one_ticket(self):
        self.foreground=self.fail_once=False
        self.answer="灯光和角色的位置保持不变，镜头往前推。" * 6
        self.c.ready=(2,NEW,self.answer,60)
        with patch("studio_image_clipboard.text_lease",side_effect=AssertionError("unexpected clipboard")):
            self.r.attempt(self.c)
        self.assertEqual(self.clicks,1)
        self.assertEqual(len(self.phases()),1)
        self.assertEqual(self.phases()[0][1],"CONFIRMED")
        self.assertFalse(self.value)

    def test_background_multiline_ignores_clipboard_contention_and_sends_once(self):
        self.foreground=self.fail_once=False
        self.answer="首行\n末行"
        self.c.ready=(2,NEW,self.answer,60)
        with patch("studio_image_clipboard.text_lease",side_effect=AssertionError("clipboard")) as lease, \
             patch.object(outbox,"_directed_key",side_effect=AssertionError("shortcut")) as shortcut:
            self.r.attempt(self.c)
        lease.assert_not_called()
        shortcut.assert_not_called()
        self.assertEqual(self.clicks,1)
        self.assertEqual(self.c.turn["fullCopies"],2)
        self.assertEqual([p for _,p in self.phases()],["CONFIRMED"])

    def test_partial_character_input_resumes_only_the_missing_suffix(self):
        self.foreground=self.fail_once=False
        self.answer="前缀和后缀"
        self.c.ready=(2,NEW,self.answer,60)
        calls=[]
        def interrupt(*args):
            calls.append(args[2])
            self.dispatch(*args)
        def guard(*args):
            return len(calls)<2
        with patch.object(outbox,"_guard",side_effect=guard),patch.object(writer,"dispatch",side_effect=interrupt):
            self.r.attempt(self.c)
        self.assertEqual(self.value,"前缀")
        self.assertEqual(self.clicks,0)
        ticket=self.c.continuation[0]
        self.assertTrue(self.c.resume_own)
        self.assertEqual(self.phases(),[(ticket,"QUEUED")])
        self.now+=2
        self.r.attempt(self.c)
        self.assertEqual(self.phases(),[(ticket,"CONFIRMED")])
        self.assertEqual(self.clicks,1)

    def test_exact_visual_prefix_is_rechecked_without_claiming_unread_text(self):
        self.foreground=self.fail_once=False
        self.answer="前缀和后缀"
        self.c.ready=(2,NEW,self.answer,60)
        steps=[]
        def preview(frame,draft):
            steps.append(draft.text)
            return self.value==draft.text
        with patch.object(fields,"editor",return_value=None), \
             patch.object(writer.WindowWriter,"_preview",side_effect=preview):
            with patch.object(outbox,"_guard",side_effect=lambda *a:len(self.value)<2):
                self.r.attempt(self.c)
            self.assertEqual(self.value,"前缀")
            self.assertEqual(self.clicks,0)
            self.assertIsNone(journal.lookup(self.r.receipts.path,self.t))
            self.assertFalse(self.c.resume_own)
            ticket,count,tick,_=self.c.continuation
            self.assertEqual((count,tick),(2,13))
            self.now+=2
            self.r.attempt(self.c)
        self.assertEqual(steps,["前缀","前缀",self.answer,self.answer])
        self.assertEqual(self.phases(),[(ticket,"CONFIRMED")])
        self.assertEqual(self.clicks,1)

    def test_visual_partial_cannot_resume_after_new_keyboard_input(self):
        self.foreground=self.fail_once=False
        self.answer="第一行\n第二行"
        self.c.ready=(2,NEW,self.answer,60)
        with patch.object(fields,"editor",return_value=None), \
             patch.object(outbox,"_guard",side_effect=lambda *a:len(self.value)<2):
            self.r.attempt(self.c)
        self.value="改过"
        self.now+=2
        def later_focus(desktop,*args):
            desktop.active_at_start=False
            desktop.input_tick=18
        with patch.object(writer.WindowWriter,"focus",new=later_focus):
            self.r.attempt(self.c)
        self.assertEqual(self.value,"改过")
        self.assertEqual(self.clicks,0)
        self.assertEqual([p for _,p in self.phases()],["HELD"])

    def test_unsupported_background_emoji_yields_group_slot_then_reuses_ticket(self):
        self.foreground=self.fail_once=False
        self.answer="开头🎬结尾"
        self.c.rows=tuple((*row,"群友" if row[0]=="left" else None,None) for row in NEW)
        self.c.ready=(2,self.c.rows,self.answer,60)
        job=runtime.GroupJob(self.c.rows[-1],self.c.turn,result=(self.answer,None,60),
                             request_native_id="original")
        self.c.native_ids={self.c.rows[-1][2]:"original"}
        self.c.staged_job=job
        self.c.group_jobs[job]=job
        with patch.object(self.r,"queued_source",return_value=True):
            self.r.attempt(self.c)
            self.assertIsNone(self.c.ready)
            self.assertIn(job,self.c.group_jobs)
            self.assertTrue(job.waiting_native)
            self.assertEqual(self.value,"")
            self.assertEqual(self.clicks,0)
            self.assertEqual(self.phases(),[(job.ticket,"QUEUED")])
            self.now+=2
            self.r.promote_group_job(self.c)
            self.assertIsNone(self.c.ready)
            self.foreground=True
            self.now+=2
            self.c.native_ids={self.c.rows[-1][2]:"another"}
            self.r.promote_group_job(self.c)
            self.assertIsNone(self.c.ready)
            self.c.native_ids={self.c.rows[-1][2]:"original"}
            self.r.promote_group_job(self.c)
            self.r.attempt(self.c)
        self.assertEqual(self.clicks,1)
        self.assertEqual(self.phases(),[(job.ticket,"CONFIRMED")])

    def test_real_letter_v_is_verified_and_is_not_deleted(self):
        self.foreground=self.fail_once=False
        self.answer="V"
        self.c.ready=(2,NEW,self.answer,60)
        with patch.object(outbox,"_directed_key",side_effect=AssertionError("shortcut")) as shortcut:
            self.r.attempt(self.c)
        shortcut.assert_not_called()
        self.assertEqual(self.clicks,1)
        self.assertEqual([p for _,p in self.phases()],["CONFIRMED"])

    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        root=Path(stack.enter_context(TemporaryDirectory()))
        self.now=10
        self.value=""
        self.updates=[]
        self.clicks=0
        self.fail_once=True
        self.foreground=True
        self.confirmed=True
        self.t=target("a","group")
        self.c=runtime.Channel(self.t,"group",baseline=True,rows=NEW,seq=2,turn={"source":"本轮"})
        self.answer="原话完整保留"
        self.c.ready=(2,NEW,self.answer,60)
        self.brain=SimpleNamespace(context=ContextStore(root/"context.db"))
        self.r=runtime.Runtime(self.brain,root/"receipts.db",clock=lambda:self.now)
        self.r.ocr=lambda:None
        self.addCleanup(self.r.close)
        self.r.channels[self.t.id]=self.c
        def fake(obj,name,**options):
            return stack.enter_context(patch.object(obj,name,**options))
        fake(runtime.capture,"has_binding",return_value=True)
        fake(runtime.capture,"verify",return_value=True)
        fake(runtime,"window_ready",return_value=True)
        fake(runtime.win32gui,"GetForegroundWindow",side_effect=lambda:self.t.hwnd if self.foreground else 999)
        fake(send,"idle",return_value=True)
        fake(send,"primitives",return_value=SimpleNamespace(empty=lambda f:not bool(self.value),
             unicode_input_units=lambda text:[ord(char) for char in text]))
        fake(fields,"editor",side_effect=lambda t:self.value)
        fake(fields,"replace_editor",side_effect=self.replace)
        fake(outbox,"_guard",side_effect=lambda desktop,*args:desktop.verify())
        fake(outbox.win32api,"GetLastInputInfo",return_value=13)
        fake(outbox,"_retained",side_effect=self.retained)
        fake(writer,"dispatch",side_effect=self.dispatch)
        fake(writer.WindowWriter,"verify",return_value=True)
        fake(writer.WindowWriter,"focus",autospec=True,side_effect=self.focus)
        fake(writer.WindowWriter,"read",side_effect=self.read)
        fake(writer.WindowWriter,"click",autospec=True,side_effect=self.click)
        fake(writer.WindowWriter,"confirm",side_effect=lambda *_:self.confirmed)

    def replace(self,t,before,after):
        self.assertEqual(t,self.t)
        if before!=self.value:
            return False
        self.updates.append((before,after))
        self.value=after
        return True

    def dispatch(self,hwnd,message,unit,flags):
        self.assertEqual((hwnd,message),(self.t.hwnd,writer.con.WM_CHAR))
        self.value+='\n' if unit==0x2029 else chr(unit)

    def focus(self,desktop,*args):
        desktop.active_at_start=self.foreground
        desktop.input_tick=13

    def read(self,*,with_rows):
        frame=np.zeros((912,362,3),np.uint8)
        if self.value:
            frame[880,320,1]=255
        return frame,self.c.rows if with_rows else None

    def retained(self,*args):
        if self.fail_once:
            self.fail_once=False
            raise send.Hold("前台变化，已中止输入")
        return True

    def click(self,desktop,x,y,tick):
        self.assertEqual((x,y,tick),(313,880,13))
        self.assertEqual((desktop.full_copies,desktop.preview_count),(2,2))
        self.assertEqual(self.value,self.answer)
        self.assertIsNone(journal.lookup(self.r.receipts.path,self.t))
        desktop.click_count+=1
        self.clicks+=1
        self.value=""

    def phases(self):
        with closing(sqlite3.connect(self.r.receipts.path)) as db:
            return db.execute("select ticket,phase from studio_receipts").fetchall()

    def interrupt(self):
        self.r.attempt(self.c)
        self.assertTrue(self.c.resume_own)
        self.assertEqual(self.value,self.answer)
        self.assertEqual(self.clicks,0)
        ticket=self.c.continuation[0]
        self.assertEqual(journal.lookup(self.r.receipts.path,self.t),(ticket,"QUEUED",self.answer))
        self.assertEqual(self.brain.context.stats(self.t.id)["count"],0)
        self.now+=2
        return ticket

    def test_focus_change_resumes_bound_raw_text_without_second_input(self):
        ticket=self.interrupt()
        self.r.attempt(self.c)
        self.assertEqual(self.clicks,1)
        self.assertEqual(self.phases(),[(ticket,"CONFIRMED")])
        self.assertEqual(self.updates,[("",self.answer)])
        self.assertTrue(self.c.turn["draftRecovered"])
        self.r.record_rows(self.c,[("right",self.answer)])
        self.assertEqual([row["text"] for row in self.brain.context.recent(self.t.id)],[self.answer])

    def test_background_uses_addressed_input_and_native_verification(self):
        self.foreground=False
        self.fail_once=False
        self.r.attempt(self.c)
        self.assertEqual(self.clicks,1)
        self.assertEqual(self.updates,[])
        self.assertEqual(self.c.turn["editorSource"],"directed")

    def test_empty_input_reselects_same_editor_and_same_unarmed_ticket(self):
        self.foreground=self.fail_once=False
        with patch.object(writer,"dispatch"):
            self.r.attempt(self.c)
        self.assertEqual(self.value,"")
        self.assertEqual(self.clicks,0)
        self.assertEqual(self.c.turn["emptyWrites"],1)
        self.assertFalse(self.c.resume_own)
        self.assertIsNone(journal.lookup(self.r.receipts.path,self.t))
        ticket=self.c.continuation[0]
        self.assertEqual(self.phases(),[(ticket,"QUEUED")])
        self.now+=.2
        with patch.object(outbox,"_editor_click") as select:
            self.r.attempt(self.c)
            select.assert_called_once()
        self.assertEqual((self.clicks,self.phases()),(1,[(ticket,"CONFIRMED")]))

    def test_manual_draft_between_empty_write_and_reselection_stays_intact(self):
        self.foreground=self.fail_once=False
        with patch.object(writer,"dispatch"):
            self.r.attempt(self.c)
        self.value="手动写入的草稿"
        self.now+=.2
        with patch.object(outbox,"_editor_click") as select:
            self.r.attempt(self.c)
            select.assert_not_called()
        self.assertEqual(self.value,"手动写入的草稿")
        self.assertFalse(self.clicks)
        self.assertIsNone(journal.lookup(self.r.receipts.path,self.t))

    def test_switch_between_two_characters_reuses_only_the_verified_prefix(self):
        self.foreground=False
        self.fail_once=False
        def verify():
            if len(self.value)==2:
                raise send.Hold("前台变化，已中止输入")
            return True
        with patch.object(writer.WindowWriter,"verify",side_effect=verify):
            self.r.attempt(self.c)
        self.assertEqual(self.value,self.answer[:2])
        self.assertTrue(self.c.resume_own)
        ticket=self.c.continuation[0]
        self.foreground=True
        self.now+=2
        self.r.attempt(self.c)
        self.assertEqual(self.updates,[(self.answer[:2],self.answer)])
        self.assertEqual(self.clicks,1)
        self.assertEqual(self.phases(),[(ticket,"CONFIRMED")])

    def test_interrupted_draft_edited_by_human_is_not_replaced(self):
        ticket=self.interrupt()
        self.value="人类改过的文字"
        self.r.attempt(self.c)
        self.assertEqual(self.phases(),[(ticket,"HELD")])
        self.r.recover_editor(self.c)
        self.assertEqual(self.value,"人类改过的文字")
        self.assertEqual(self.clicks,0)
        self.assertIsNone(journal.lookup(self.r.receipts.path,self.t))

    def test_restart_retires_exact_unclicked_draft_without_replay(self):
        ticket=self.interrupt()
        self.r.receipts=runtime.Receipts(self.r.receipts.path)
        restored=runtime.Channel(self.t,"group",baseline=True,rows=NEW)
        self.r.recover_editor(restored)
        self.assertEqual(self.phases(),[(ticket,"CANCELLED")])
        self.assertEqual(self.value,"")
        self.assertEqual(self.clicks,0)

    def test_unknown_after_recovery_never_retries(self):
        ticket=self.interrupt()
        self.confirmed=False
        self.r.attempt(self.c)
        self.r.attempt(self.c)
        self.assertEqual(self.clicks,1)
        self.assertEqual(self.phases(),[(ticket,"UNKNOWN")])
        self.assertIsNone(journal.lookup(self.r.receipts.path,self.t))
        self.assertEqual(self.brain.context.stats(self.t.id)["count"],0)
