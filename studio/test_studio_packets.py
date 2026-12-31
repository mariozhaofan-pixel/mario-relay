"""Isolated envelope detection, native interaction and receipt accounting."""
from contextlib import ExitStack
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
import time
import unittest
from unittest.mock import patch

import numpy as np
import studio_capture as capture
import studio_packets as packets
from studio_runtime import Channel, Runtime


def target(kind="dm", scale=1):
    return capture.Target("test-"+kind, "Example", 42, 10, 2, 3, kind, True,
                          int(360*scale), int(910*scale), True)


def frame(t, *, outgoing=False, card_id="native.1"):
    scale = t.client_width/360
    image = np.zeros((t.client_height+1, t.client_width+2, 3), np.uint8)
    y = int(550*scale)
    x = int((43 if outgoing else 70)*scale)+1
    h = int((123 if t.kind == "group" else 103)*scale)
    image[y+h-int(94*scale):y+h-int(6*scale),x:x+int(247*scale)] = (53,141,225)
    card = dict(id=card_id,y=y,h=h,done=False,claimed=False,mobile=False)
    meta = dict(width=image.shape[1], height=image.shape[0], valid=True, hwnd=t.hwnd, pid=t.pid,
                born_high=t.born_high, born_low=t.born_low, generation=4)
    return capture.Packet(meta,bytearray(image.tobytes()),time.monotonic()), card


class Packets(unittest.TestCase):
    def setUp(self):
        folder = TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name)/"receipts.sqlite3"

    def test_direction_scales_and_card_states(self):
        for kind in ("dm", "group"):
            for scale in (1, 1.25):
                t = target(kind,scale)
                with self.subTest(kind=kind,scale=scale):
                    data, card = frame(t)
                    view = packets.frame_view(t,data)
                    self.assertTrue(packets.likely(view))
                    self.assertTrue(packets.incoming(t,view,card))
                    self.assertFalse(packets.incoming(t,view,dict(card,done=True)))
                    self.assertFalse(packets.incoming(t,view,dict(card,mobile=True)))
                    out, _ = frame(t,outgoing=True)
                    self.assertFalse(packets.incoming(t,packets.frame_view(t,out),card))
                    data.meta["hwnd"]=99
                    self.assertIsNone(packets.frame_view(t,data))

    def test_old_cards_plain_orange_and_repaint_are_not_new(self):
        t = target()
        data, card = frame(t)
        watch = packets.Watch()
        with patch.object(packets,"cards",return_value=[card]):
            self.assertFalse(watch.candidates(t,data,False))
            self.assertFalse(watch.candidates(t,data,True))
        with patch.object(packets,"cards",return_value=[]):
            self.assertFalse(watch.candidates(t,data,True))
        new = dict(card,id="native.2")
        with patch.object(packets,"cards",return_value=[new]):
            self.assertEqual(watch.candidates(t,data,True),[new])
        data.clear()
        with patch.object(packets,"cards",side_effect=AssertionError("empty frame queried")):
            self.assertFalse(watch.candidates(t,data,True))

    def test_automatic_claim_and_own_detail_close(self):
        for kind in ("dm","group"):
            t = target(kind)
            data, card = frame(t)
            watch = packets.Watch()
            blank = dict(visible=False)
            cover = dict(visible=True,cover=True,id="cover",open=dict(x=181,y=506))
            with ExitStack() as stack:
                def stub(obj,name,**kwargs):
                    return stack.enter_context(patch.object(obj,name,**kwargs))
                stub(packets.cap,"verify",return_value=True)
                stub(packets,"cards",return_value=[card])
                stub(packets.win32process,"GetWindowThreadProcessId",return_value=(18,t.pid))
                stub(packets,"thread_windows",side_effect=[{1,2},{1,2,3}])
                stub(packets.win32gui,"IsWindow",return_value=True)
                stub(packets.win32gui,"GetClassName",return_value=capture.WEIXIN_CLASS)
                stub(packets,"detail_window",return_value=True)
                close = stub(packets,"close_detail",return_value=True)
                stub(packets,"panel",side_effect=[blank,cover,cover,blank])
                stub(packets,"receipt",return_value="claimed")
                click = stub(packets,"click")
                self.assertTrue(watch.run(t,data,card,self.path,lambda:True))
                self.assertEqual(click.call_count,2)
                self.assertEqual(click.call_args.args,(t.hwnd,(181,506)))
                close.assert_called_once_with(t,3)
                self.assertFalse(watch.run(t,data,card,self.path,lambda:True))
                self.assertFalse(packets.Watch().run(t,data,card,self.path,lambda:True))
                self.assertEqual(watch.counts["claimed"],1)
                self.assertIn("已关窗",watch.counts["lastStatus"])
                self.assertEqual(packets.stats(self.path,t.id),watch.counts)
                self.assertNotIn("native",str(watch.counts))

    def test_no_reclaim_after_uncertain_result_or_when_paused(self):
        t = target()
        data, card = frame(t)
        watch = packets.Watch()
        def uncertain(_t,_card,_frame,_active,result):
            result.update(opened=True, pressed=True, outcome="unconfirmed",coverClosed=True)
        with patch.object(packets, "process",side_effect=uncertain) as work:
            self.assertFalse(watch.run(t,data,card,self.path,lambda:False))
            self.assertTrue(watch.run(t,data,card,self.path,lambda:True))
            self.assertFalse(watch.run(t,data,card,self.path,lambda:True))
            work.assert_called_once()
            self.assertEqual((watch.counts["opened"],watch.counts["claimed"]),(1,0))

    def test_recycled_runtime_id_is_new_after_a_claimed_card_disappears(self):
        t = target("group")
        first_packet, first = frame(t, card_id="recycled")
        blank_packet, _ = frame(t, card_id="recycled")
        next_packet, next_card = frame(t, card_id="recycled")
        watch = packets.Watch()
        watch.ready = True

        def claimed(_target, _card, _frame, active, result):
            self.assertTrue(active())
            result.update(opened=True, pressed=True, outcome="claimed",
                          detail=True, closed=True, coverClosed=True)

        with patch.object(packets, "cards", return_value=[first]) as read, \
             patch.object(packets, "process", side_effect=claimed) as work:
            self.assertEqual(watch.candidates(t, first_packet, True), [first])
            self.assertTrue(watch.run(t, first_packet, first, self.path, lambda: True))
            self.assertFalse(watch.candidates(t, first_packet, True))
            read.return_value = [dict(first, claimed=True, done=True)]
            self.assertFalse(watch.candidates(t, first_packet, True))
            read.return_value = [next_card]
            self.assertEqual(watch.candidates(t, next_packet, True), [next_card])
            self.assertTrue(watch.run(t, next_packet, next_card, self.path, lambda: True))
            self.assertFalse(watch.candidates(t, next_packet, True))
            read.return_value = []
            self.assertFalse(watch.candidates(t, blank_packet, True))
            restarted = packets.Watch()
            restarted.prime(t)
            read.return_value = [next_card]
            self.assertEqual(restarted.candidates(t, next_packet, True), [next_card])
            self.assertTrue(restarted.run(t, next_packet, next_card, self.path, lambda: True))
            self.assertFalse(restarted.candidates(t, next_packet, True))

        self.assertEqual(work.call_count, 3)
        self.assertEqual(packets.stats(self.path, t.id)["seen"], 3)
        self.assertEqual(packets.stats(self.path, t.id)["claimed"], 3)

    def test_unconfirmed_card_does_not_retry_after_disappearance_or_reload(self):
        t = target("group")
        pending_packet, pending_card = frame(t, card_id="pending")
        blank_packet, _ = frame(t, card_id="pending")
        watch = packets.Watch()
        watch.ready = True

        def uncertain(_target, _card, _frame, active, result):
            self.assertTrue(active())
            result.update(opened=True, pressed=True, outcome="unconfirmed",
                          detail=False, closed=False, coverClosed=False)

        with patch.object(packets, "cards", side_effect=[[pending_card], [], [pending_card], [], [pending_card]]), \
             patch.object(packets, "process", side_effect=uncertain) as work:
            self.assertEqual(watch.candidates(t, pending_packet, True), [pending_card])
            self.assertTrue(watch.run(t, pending_packet, pending_card, self.path, lambda: True))
            self.assertFalse(watch.candidates(t, blank_packet, True))
            self.assertEqual(watch.candidates(t, pending_packet, True), [pending_card])
            self.assertFalse(watch.run(t, pending_packet, pending_card, self.path, lambda: True))
            restarted = packets.Watch()
            restarted.prime(t)
            self.assertEqual(restarted.candidates(t, pending_packet, True), [pending_card])
            self.assertFalse(restarted.run(t, pending_packet, pending_card, self.path, lambda: True))

        self.assertEqual(work.call_count, 1)
        self.assertEqual(packets.stats(self.path, t.id)["seen"], 1)
        self.assertEqual(packets.stats(self.path, t.id)["claimed"], 0)

    def test_unclaimed_prime_becomes_eligible_after_blank_frame_and_row_reuse(self):
        t = target("group")
        historical_packet, historical = frame(t, card_id="recycled-prime")
        blank_packet, _ = frame(t, card_id="recycled-prime")
        blank_packet.clear()
        next_packet, next_card = frame(t, card_id="recycled-prime")
        watch = packets.Watch()

        def claimed(_target, _card, _frame, active, result):
            self.assertTrue(active())
            result.update(opened=True, pressed=True, outcome="claimed",
                          detail=True, closed=True, coverClosed=True)

        with patch.object(packets, "cards", side_effect=[[historical], [historical], [next_card], [next_card]]), \
             patch.object(packets, "process", side_effect=claimed) as work:
            watch.prime(t)
            self.assertFalse(watch.candidates(t, historical_packet, True))
            self.assertFalse(watch.candidates(t, blank_packet, True))
            self.assertEqual(watch.candidates(t, next_packet, True), [next_card])
            self.assertTrue(watch.run(t, next_packet, next_card, self.path, lambda: True))
            self.assertFalse(watch.candidates(t, next_packet, True))

        self.assertEqual(work.call_count, 1)
        self.assertEqual(packets.stats(self.path, t.id)["seen"], 1)
        self.assertEqual(packets.stats(self.path, t.id)["claimed"], 1)

    def test_existing_cover_or_changed_button_is_untouched(self):
        t = target()
        packet, card = frame(t)
        old = dict(visible=True,id="old",open=dict(x=20,y=45))
        with patch.object(packets,"panel",return_value=dict(old,id="other")), \
             patch.object(capture,"verify",return_value=True),patch.object(packets,"click") as click:
            packets.process(t,card,packets.frame_view(t,packet),lambda:True,{})
            self.assertFalse(packets.press(t,old,"open",lambda:True))
            click.assert_not_called()

    def test_runtime_handles_only_new_cards_on_the_current_generation(self):
        t=target("group")
        data,card=frame(t)
        rt=Runtime(SimpleNamespace(auto_open_packets=True),self.path)
        self.addCleanup(rt.close)
        ch=Channel(t,t.kind,baseline=True,generation=4)
        def confirmed(_t,_card,_frame,active,result):
            self.assertTrue(active())
            result.update(opened=True,pressed=True,outcome="claimed",coverClosed=True,detail=True,closed=True)
        with patch.object(capture,"has_binding",return_value=True), \
             patch.object(packets,"cards",return_value=[card]) as read, \
             patch.object(packets,"process",side_effect=confirmed) as work:
            self.assertFalse(rt.process_packets(ch,data))
            self.assertTrue(ch.red_packets.ready)
            self.assertFalse(rt.process_packets(ch,data))
            read.return_value=[dict(card,id="native.2")]
            ch.generation=5
            self.assertFalse(rt.process_packets(ch,data))
            ch.generation=4
            self.assertTrue(rt.process_packets(ch,data))
            self.assertFalse(rt.process_packets(ch,data))
            ch.stop.set()
            read.return_value=[dict(card,id="native.3")]
            self.assertFalse(rt.process_packets(ch,data))
            work.assert_called_once()
            self.assertEqual(ch.red_packets.counts["claimed"],1)
            self.assertEqual(ch.stats["packet_errors"],0)
            self.assertEqual(len(rt.events),1)
            self.assertIn("已领取 · 已关窗",rt.events[0]["status"])

    def test_close_targets_only_the_verified_detail_and_checks_disappearance(self):
        import win32con
        t=target()
        handle=98
        with patch.object(capture,"verify",return_value=True), \
             patch.object(packets.win32gui,"IsWindow",return_value=True), \
             patch.object(packets.win32gui,"IsWindowVisible",side_effect=[True,True,False]), \
             patch.object(packets.win32process,"GetWindowThreadProcessId",return_value=(10,t.pid)), \
             patch.object(packets.win32gui,"GetClassName",return_value=capture.WEIXIN_CLASS), \
             patch.object(packets.fields,"_query",side_effect=[{},dict(detail=True)]) as query, \
             patch.object(packets.win32gui,"PostMessage") as post:
            self.assertFalse(packets.close_detail(t,t.hwnd))
            self.assertFalse(packets.close_detail(t,handle))
            post.assert_not_called()
            self.assertTrue(packets.close_detail(t,handle))
            query.assert_called_with(t,b"packet-detail 98")
            post.assert_called_once_with(handle,win32con.WM_CLOSE,0,0)

    def test_only_the_same_card_with_a_claimed_receipt_counts(self):
        t=target()
        _,card=frame(t)
        with patch.object(packets,"cards",return_value=[dict(card,claimed=True,done=True)]) as read:
            self.assertEqual(packets.receipt(t,"other"),"")
            self.assertEqual(packets.receipt(t,card["id"]),"claimed")
            read.return_value=[dict(card,done=True)]
            self.assertEqual(packets.receipt(t,card["id"]),"ended")
            read.return_value=[dict(card,mobile=True)]
            self.assertEqual(packets.receipt(t,card["id"]),"mobile")

    def test_read_only_and_disabled_windows_do_not_query(self):
        t = target()
        data, _ = frame(t)
        rt = Runtime(SimpleNamespace(),self.path)
        self.addCleanup(rt.close)
        ch = Channel(t,t.kind,baseline=True)
        with patch.object(packets,"cards",side_effect=AssertionError("not enabled")) as probe:
            self.assertFalse(rt.process_packets(ch,data))
            ch.read_only=True
            rt.auto_open_packets=True
            self.assertFalse(rt.process_packets(ch,data))
            probe.assert_not_called()
