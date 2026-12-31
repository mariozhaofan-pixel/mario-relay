"""Group mention routing and native message identity on a repainted window."""
from datetime import datetime
import json
from pathlib import Path
import time
import relay_grok_api as api
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

import studio_capture as capture
from studio_brain import Brain
from studio_runtime import Channel, GroupJob, Runtime


class MentionRouteTests(TestCase):
    def setUp(self):
        root=TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.brain=Brain(Path(root.name)/"memory.sqlite3",public_verify=False)
        self.addCleanup(self.brain.close)
        self.call=self.enterContext(patch.object(self.brain,"_provider_call",return_value={"reply":"嗯，怎么了？"}))

    def test_standalone_address_uses_one_reply_without_tools_or_stale_tasks(self):
        details={}
        self.brain.context.append("room","left","旧的作图指令",speaker="其他成员")
        with patch.object(self.brain,"_local_rag",side_effect=AssertionError("no search for a ping")):
            result=self.brain.reply("room","group","＠Mario\u2005",[("left","过期的话题")],
                speaker="甲",same_speaker=True,cache_key="window",on_context=details.update)
        self.assertEqual(result,"嗯，怎么了？")
        self.call.assert_called_once()
        args,options=self.call.call_args
        self.assertTrue(args[1]["targeted_mention"])
        self.assertEqual(set(options["schema"]["properties"]),{"reply"})
        self.assertFalse(options.get("tools"))
        self.assertEqual(options.get("cache_key"),"window")
        self.assertNotIn("旧的作图指令",str(args[1]))
        self.assertNotIn("过期的话题",str(args[1]))
        self.assertEqual(details["providerStatus"],"reply")

    def test_standalone_failure_does_not_invent_a_reply_or_retry(self):
        for result in (None,{"reply":" "},{"action":"skip","reply":""}):
            self.call.reset_mock()
            self.call.return_value=result
            self.assertFalse(self.brain.reply("room","group","@Mario",[]))
            self.call.assert_called_once()

    def test_question_attachment_and_non_target_keep_their_routes(self):
        for text,kwargs in (("@Mario 帮我分析这段",{}),("@Mario\n引用的正文",{}),
                            ("@Mario",dict(image=b"sample",visual_kind="image")),
                            ("@Mario",dict(attachments=[dict(name="example.md",text="正文",status="read")])),
                            ("@MarioPlus",{})):
            with self.subTest(text=text,inputs=list(kwargs)):
                self.call.reset_mock()
                self.brain.reply("room","group",text,[],**kwargs)
                self.assertTrue(self.call.called)
                self.assertNotEqual(set(self.call.call_args.kwargs["schema"]["properties"]),{"reply"})


class MentionAdapterTests(TestCase):
    def test_one_structured_request_through_configured_model(self):
        with TemporaryDirectory() as root:
            brain=Brain(Path(root)/"memory.sqlite3",public_verify=False)
            try:
                response={"status":"completed","model":"grok-4.7","output":[{
                    "type":"message","role":"assistant","content":[
                    {"type":"output_text","text":json.dumps({"reply":"咋啦？"})}]}]}
                with patch.object(api,"load_config",return_value={"model":"grok-4.7"}), \
                        patch.object(api,"request",return_value=response) as transport,patch.object(api,"record_usage"):
                    self.assertEqual(brain.reply("room","group","@Mario",[],cache_key="room"),"咋啦？")
                transport.assert_called_once()
                body=transport.call_args.kwargs["data"]
                self.assertEqual(body["model"],"grok-4.7")
                self.assertEqual(body["tools"],[])
                self.assertEqual(body["text"]["format"]["schema"]["required"],["reply"])
                self.assertEqual(body["prompt_cache_key"],"room")
            finally:
                brain.close()


class MentionSourceTests(TestCase):
    def setUp(self):
        root=TemporaryDirectory()
        self.addCleanup(root.cleanup)
        brain=Brain(Path(root.name)/"memory.sqlite3",public_verify=False)
        self.addCleanup(brain.close)
        self.r=Runtime(brain,Path(root.name)/"receipts.sqlite3",transport=lambda *_:None)
        self.addCleanup(self.r.close)
        target=capture.Target("room","示例窗口",100,2,3,4,"group",True,360,911)
        self.c=Channel(target,"group")
        self.c.baseline=True
        self.r.channels[target.id]=self.c
        self.base=(("left","先前消息",120,"乙","01:47"),("right","先前答复",220,None,"01:47"))
        self.ping=("left","@Mario\u2005",320,"甲","01:47")
        self.c.rows=self.base+(self.ping,)
        self.c.native_ids={320:"source"}
        self.job=GroupJob(self.ping,{"phase":"思考中"},mentioned=True,request_native_id="source")
        self.c.turn=self.job.turn
        self.c.group_jobs[self.job]=self.job
        self.new=("left","@Mario\u2005",350,"甲","02:07")

    def finish(self,row,key="source",extra=()):
        self.r.observe(self.c,self.base+(row,)+extra,native_ids={350:key})
        self.r.complete_job(self.c,self.job,"模型回复",None,self.r.clock()+90)

    def test_corrected_timestamp_rebinds_only_to_the_original_native_item(self):
        self.finish(self.new)
        self.assertEqual(self.c.stats["alignment_reset"],1)
        self.assertIs(self.c.staged_job,self.job)
        self.assertEqual(self.job.request,self.new)
        self.assertEqual(self.c.ready[2],"模型回复")
        self.assertEqual(self.c.stats["mention_reanchors"],1)

    def test_trimmed_padding_with_same_native_id_retains_exact_visible_source(self):
        row=("left","@Mario",350,"甲","02:07")
        self.finish(row)
        self.assertEqual(self.job.request,row)
        self.assertIs(self.c.staged_job,self.job)

    def test_same_text_from_another_native_message_cannot_replace_the_request(self):
        self.finish((*self.new[:4],"01:47"),key="different")
        self.assertIsNone(self.c.ready)

    def test_missing_native_item_can_resume_the_same_finished_reply(self):
        self.finish(self.new,key=None)
        self.assertIsNone(self.c.ready)
        self.assertEqual(self.c.stats["drafts"],1)
        self.r.observe(self.c,self.c.rows,native_ids={350:"source"})
        self.r.promote_group_job(self.c)
        self.assertIs(self.c.staged_job,self.job)
        self.assertEqual(self.c.ready[2],"模型回复")
        self.assertEqual(self.c.stats["drafts"],1)

    def test_a_reserved_ticket_cannot_be_moved_to_a_repainted_message(self):
        self.job.ticket="reserved"
        self.finish(self.new)
        self.assertIsNone(self.c.ready)
        self.assertEqual(self.job.request,self.ping)

    def test_changed_speaker_never_rebinds(self):
        self.finish((*self.new[:3],"乙","02:07"))
        self.assertIsNone(self.c.ready)

    def test_changed_body_never_rebinds(self):
        self.finish(("left","@Mario 新问题",350,"甲","02:07"))
        self.assertIsNone(self.c.ready)

    def test_timestamp_change_without_identity_waits_for_the_original(self):
        self.job.request_native_id=None
        self.finish(self.new,key=None)
        self.assertIsNone(self.c.ready)
        self.assertEqual(self.c.status,"等待原请求可见")
        self.assertEqual(self.r.events[0]["status"],self.c.status)

    def test_consumed_address_cannot_be_inherited_by_timestamp_pairing(self):
        self.c.opened_at=time.time()-90
        stamp=datetime.now()
        ping=(*self.ping[:4],stamp)
        self.r.group_turn(self.c,[ping])
        self.c.pending_addresses.clear()
        next_row=("left","新话题",425,"甲",stamp)
        self.c.rows=self.base+(ping,next_row)
        self.assertEqual(self.r.group_turn(self.c,[next_row]),[next_row])

    def test_same_speaker_question_replaces_a_finished_but_unsent_ping(self):
        self.r.group_turn(self.c,[self.ping])
        self.job.mention_until=self.c.pending_addresses["甲"]
        self.r.complete_job(self.c,self.job,"还未发出的点名回应",None,self.r.clock()+90)
        self.assertIs(self.c.staged_job,self.job)
        question=("left","这是什么",450,"甲","01:47")
        result=self.r.group_turn(self.c,[question])
        self.assertEqual(result[0][1],"@Mario 这是什么")
        self.assertNotIn(self.job,self.c.group_jobs)
        self.assertIsNone(self.c.ready)

    def test_duplicate_source_cannot_rebind(self):
        self.finish(self.new,extra=((*self.new[:2],450,*self.new[3:]),))
        self.assertIsNone(self.c.ready)
