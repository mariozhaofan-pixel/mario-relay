"""Sticker memory and reply routing, with no chat client or external calls."""
from __future__ import annotations

from contextlib import ExitStack, closing
from io import BytesIO
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from PIL import Image

import relay_grok_api as api
from studio_brain import Brain
from studio_media import MEDIA, ModelAction


def art(color="orange"):
    out=BytesIO()
    with Image.new("RGB",(40,32),color) as tile:
        tile.save(out,"PNG")
    return out.getvalue()


class StickerMemoryTests(unittest.TestCase):
    def setUp(self):
        stack=ExitStack()
        self.addCleanup(stack.close)
        self.db=Path(stack.enter_context(TemporaryDirectory()))/"knowledge.sqlite3"
        self.calls=[]
        self.outputs=[]
        self.brain=self.open()
        self.tile=art()
        self.details={}

    def open(self):
        brain=Brain(self.db,provider=self.model,public_verify=False)
        self.addCleanup(brain.close)
        return brain

    def model(self,system,payload,schema,active,**kw):
        self.calls.append((payload,schema,kw.get("image")))
        return self.outputs.pop(0)

    def turn(self,latest=MEDIA,*,scope="a",kind="group",image=None,**options):
        self.details={}
        return self.brain.reply(scope,kind,latest,options.pop("recent",[]),
            visual_kind="sticker",image=self.tile if image is None else image,
            on_context=self.details.update,**options)

    def remember(self):
        self.outputs.append(dict(action="skip",tone="起哄",reply=""))
        self.assertEqual(self.turn().action,"skip")
        self.assertEqual(self.details["stickerMemory"],"learned")

    def test_skip_still_learns_and_reopening_uses_current_context_with_no_image(self):
        self.brain.context.append("a","left","前一个话题",speaker="speaker")
        self.remember()
        first=self.calls[0]
        self.assertEqual(first[2],self.tile)
        self.assertIn("tone",first[1]["required"])
        self.assertIn("不写画面",first[1]["properties"]["tone"]["description"])
        self.assertNotIn("local_public_project_facts",first[0])
        self.brain.close()
        self.brain=self.open()
        self.brain.context.append("a","left","新话题改成周末爬山",speaker="speaker")
        self.outputs.append(dict(action="reply",reply="那你带路"))
        self.assertEqual(self.turn(speaker="speaker"),"那你带路")
        self.assertEqual(self.details["stickerMemory"],"hit")
        self.assertEqual(len(self.calls),2)
        payload,schema,image=self.calls[-1]
        self.assertIsNone(image)
        self.assertNotIn("tone",schema["properties"])
        self.assertIn("起哄",payload["latest"])
        self.assertIn("新话题改成周末爬山",payload["recent"][-1]["text"])
        with closing(sqlite3.connect(self.db)) as db:
            rows=db.execute("SELECT * FROM studio_sticker_memory").fetchall()
        self.assertEqual(len(rows),1)
        self.assertEqual(len(rows[0]),3)
        self.assertEqual(rows[0][-1],"起哄")
        self.assertFalse(any(isinstance(value,bytes) for value in rows[0]))
        self.assertNotIn("爬山",str(rows))
        self.assertEqual(self.brain.library("起哄","a"),[])

    def test_identical_reaction_can_get_a_different_answer_or_silence(self):
        self.outputs.extend([dict(action="reply",tone="期待",reply="周末走起"),
                             dict(action="reply",reply="先等结果"),dict(action="skip",reply="")])
        self.assertEqual(self.turn(kind="dm",recent=[("left","周末去看电影")]),"周末走起")
        self.assertEqual(self.turn(kind="dm",recent=[("left","等成绩")]),"先等结果")
        self.assertEqual(self.turn(kind="dm").action,"skip")
        self.assertEqual([c[2] for c in self.calls],[self.tile,None,None])
        self.assertNotIn("周末走起",str(self.calls[1][0]))

    def test_same_picture_in_another_window_and_changed_art_are_misses(self):
        self.remember()
        self.outputs.extend([dict(action="skip",tone="期待",reply="") for _ in range(3)])
        self.turn(scope="b",kind="dm")
        self.turn(image=art("blue"))
        self.brain.forget("a")
        self.turn()
        self.assertEqual([c[2] for c in self.calls],[self.tile,self.tile,art("blue"),self.tile])
        self.assertEqual(self.brain.sticker_memory("b",self.tile)[1],"期待")

    def test_context_boundary_and_duplicate_text_do_not_trigger_a_rewrite(self):
        self.remember()
        self.brain.context.append("a","right","先等等！",at=90)
        before=self.brain.context.append("a","left",MEDIA,at=95)
        self.brain.context.append("a","left","后来的消息",at=96,speaker="different")
        self.outputs.append(dict(action="reply",reply="先等等。"))
        self.assertEqual(self.turn(context_before=before,received_at=95).action,"skip")
        self.assertNotIn("后来的消息",str(self.calls[-1][0]))
        self.assertEqual(len(self.calls),2)

    def test_bad_label_disabled_learning_and_failed_provider_leave_no_record(self):
        self.outputs.extend([dict(action="reply",tone="不应该把整段说明放进索引里",reply="行"),None,
                             dict(action="skip",tone="期待",reply="")])
        self.assertEqual(self.turn(),"行")
        self.assertEqual(self.turn(),"")
        self.brain.configure(adaptive=False)
        self.assertEqual(self.turn().action,"skip")
        self.assertNotIn("tone",self.calls[-1][1]["properties"])
        self.brain.configure(adaptive=True)
        self.assertFalse(self.brain.sticker_memory("a",self.tile)[1])
        self.assertTrue(all(c[2] for c in self.calls))

    def test_cancellation_does_not_train_memory(self):
        live=[True]
        def cancel(*args,**kw):
            live[0]=False
            return dict(action="reply",reply="过期",tone="开心")
        self.brain.provider=cancel
        self.assertEqual(self.turn(active=lambda:live[0]),"")
        self.assertFalse(self.brain.sticker_memory("a",self.tile)[1])

    def test_following_text_uses_tone_without_losing_the_option_to_look_closer(self):
        self.remember()
        self.outputs.extend([dict(action="reply",reply="我也去"),dict(action="inspect"),
                             dict(action="reply",reply="橙色")])
        self.assertEqual(self.turn("你也去吗？"),"我也去")
        self.assertEqual(self.details["stickerMemory"],"hit")
        self.assertIn("inspect",self.calls[-1][1]["properties"]["action"]["enum"])
        self.assertIsNone(self.calls[-1][2])
        self.assertEqual(self.turn("这个表情背景是什么颜色？"),"橙色")
        self.assertNotIn("stickerMemory",self.details)
        self.assertEqual([c[2] for c in self.calls[-2:]],[None,self.tile])
        self.assertNotIn("inspect",self.calls[-1][1]["properties"]["action"]["enum"])

    def test_cold_caption_can_learn_in_one_call_and_normal_photos_are_unchanged(self):
        self.outputs.extend([dict(action="reply",reply="走啊",tone="期待"),
                             dict(action="reply",reply="当然"),dict(action="reply",reply="一张图")])
        self.assertEqual(self.turn("看电影去？"),"走啊")
        self.assertEqual(len(self.calls),1)
        self.assertEqual(self.details["stickerMemory"],"learned")
        self.assertEqual(self.turn("还去吗"),"当然")
        self.assertEqual(self.brain.reply("a","dm","看图",[],image=self.tile,visual_kind="image"),"一张图")
        self.assertEqual([c[2] for c in self.calls],[self.tile,None,self.tile])
        self.assertNotIn("tone",self.calls[-1][1]["properties"])

    def test_explicit_edit_still_returns_an_image_action_with_the_attached_reference(self):
        self.remember()
        self.brain.provider=None
        self.brain.image_service=object()
        with patch.object(self.brain,"_provider_call",side_effect=[
                {"action":"inspect"},{"action":"reply","deliverable":"edit","prompt":"改蓝色","reply":""}]) as call:
            result=self.turn("把表情改成蓝色")
        self.assertIsInstance(result,ModelAction)
        self.assertEqual((result.action,result.prompt),("edit","改蓝色"))
        self.assertEqual([c.kwargs["image"] for c in call.call_args_list],[None,self.tile])

    def test_real_adapter_builds_one_vision_then_text_only_without_tools_or_extra_calls(self):
        self.brain.provider=None
        self.brain.image_service=object()
        actual=[]
        def invoke(session,method,route,*,data,timeout):
            actual.append(data)
            response=dict(action="skip",reply="")
            if len(actual)==1:
                response["tone"]="开心"
            return {"status":"completed","model":"grok-4.7",
                    "output":[{"type":"message","role":"assistant","content":[
                        {"type":"output_text","text":json.dumps(response)}]}]}
        with patch.object(api,"load_config",return_value={"model":"grok-4.7"}), \
                patch.object(api,"scan_frame_privacy") as scan,patch.object(api,"record_usage"), \
                patch.object(api,"request",side_effect=invoke), \
                patch.object(self.brain,"_local_rag",side_effect=AssertionError("no generic lookup")):
            for _ in range(2):
                self.assertEqual(self.turn().action,"skip")
        self.assertEqual(len(actual),2)
        self.assertEqual(scan.call_count,1)
        self.assertEqual([b["tools"] for b in actual],[[],[]])
        self.assertIn("input_image",json.dumps(actual[0]))
        self.assertNotIn("input_image",json.dumps(actual[1]))
        self.assertIn("开心",json.dumps(actual[1],ensure_ascii=False))
        self.assertNotIn("tone",actual[1]["text"]["format"]["schema"]["properties"])


if __name__=="__main__":
    unittest.main()
