"""Offline provider handoff. No desktop, credentials, model calls or live usage."""
from __future__ import annotations

import base64
from contextlib import ExitStack
import json
from pathlib import Path
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

import relay_grok_api as api
import studio_codex as cli
from studio_brain import Brain, _WRITING_SCHEMA
from studio_grok_link import GrokLink
from studio_harness import TurnTools
from studio_openlux import image_tools
from studio_usage import UsageLedger, usage_turn


def final(text="ok"):
    return {"status":"completed","model":"grok-4.7",
            "output":[{"type":"message","role":"assistant",
                       "content":[{"type":"output_text","text":json.dumps({"reply":text})}]}],
            "usage":{"total_tokens":12,"input_tokens":9,"output_tokens":3}}


class FallbackTests(unittest.TestCase):
    def setUp(self):
        ctx = ExitStack()
        self.addCleanup(ctx.close)
        self.root = Path(ctx.enter_context(tempfile.TemporaryDirectory()))
        self.brain = Brain(self.root/"brain.sqlite3",public_verify=False)
        ctx.callback(self.brain.close)
        self.link = self.brain.link = GrokLink("grok-4.7", SimpleNamespace(state=lambda: {}))
        self.link.record()
        ctx.enter_context(patch.object(api,"load_config",return_value={"model":"grok-4.7"}))
        ctx.enter_context(patch.object(api,"credential",side_effect=AssertionError("no credentials")))
        ctx.enter_context(patch.object(api,"record_usage"))
        self.request = ctx.enter_context(patch.object(api,"request",return_value=final()))
        self.run = ctx.enter_context(patch.object(cli,"_execute",return_value=(
            {"reply":"backup"},{"input_tokens":10,"output_tokens":3,"cached_input_tokens":7})))
        ctx.enter_context(patch.object(cli,"executable",return_value="test-codex.exe"))
        self.info = {}

    def call(self, **extra):
        return self.brain._provider_call("persona",{"kind":"group","latest":"example"},lambda:True,
                                         schema=_WRITING_SCHEMA,on_context=self.info.update,**extra)

    def test_403_billing_and_real_permission_errors_are_different(self):
        def code(data):
            response=Mock()
            response.json.return_value=data
            return api._forbidden(response)
        self.assertEqual(code({"code":"permission-denied",
                               "error":"Team used all available credits or reached its monthly spending limit."}),
                         "billing_required")
        self.assertEqual(code({"error":{"code":"insufficient_credits"}}),"billing_required")
        self.assertEqual(code({"error":"Model access not granted"}),"permission_denied")
        self.assertEqual(code({"error":{"code":"content_policy_violation"}}),"provider_refusal")

    def test_opt_in_is_persisted_and_other_failures_are_not_replayed(self):
        self.assertFalse(self.brain.codex_fallback)
        self.request.side_effect=api.GrokFailure("permission_denied")
        self.assertIsNone(self.call())
        self.run.assert_not_called()
        self.brain.set_codex_fallback(True)
        other=Brain(self.root/"brain.sqlite3")
        self.addCleanup(other.close)
        self.assertTrue(other.codex_fallback)
        for reason in ("provider_refusal","auth","quota_rate","timeout","network","tls","http_500","stale"):
            self.link.record()
            self.request.side_effect=api.GrokFailure(reason)
            self.assertIsNone(self.call())
        self.run.assert_not_called()

    def test_single_handoff_and_recovery_with_separate_usage(self):
        self.brain.set_codex_fallback(True)
        ledger=UsageLedger(self.root)
        target=SimpleNamespace(id="channel",title="Example",kind="group")
        self.request.side_effect=api.GrokFailure("billing_required")
        with usage_turn(ledger,target):
            self.assertEqual(self.call(),{"reply":"backup"})
        self.assertEqual(self.info["codexTokens"],13)
        self.assertEqual(self.info["modelRoute"],"codex")
        self.assertEqual(self.info["routeFallbackReason"],"billing_required")
        self.assertEqual(self.link.state()["code"],"billing_required")
        self.assertFalse(self.run.call_args.args[1].exists())
        totals=ledger.report()["totals"]
        self.assertEqual((totals["grok"]["tokens"],totals["codex"]["tokens"]),(0,13))
        self.assertEqual(totals["grok"]["turns"]+totals["codex"]["turns"],1)
        self.assertEqual(self.call(),{"reply":"backup"})
        self.assertEqual(self.request.call_count,1)
        self.link.record()
        self.request.side_effect=None
        self.assertEqual(self.call(),{"reply":"ok"})
        self.assertEqual(self.request.call_count,2)
        self.assertEqual(self.run.call_count,2)

    def test_tool_result_survives_denial_mid_turn_without_a_second_tool_execution(self):
        self.brain.set_codex_fallback(True)
        tools=TurnTools(self.brain,"group","example",lambda:True,lambda _:None).definitions()
        call={"type":"function_call","name":"search_knowledge","call_id":"step1",
              "arguments":json.dumps({"query":"sample"})}
        self.request.side_effect=[dict(final(),output=[call]),api.GrokFailure("permission_denied")]
        handler=Mock(return_value={"facts":["scope-only-evidence"]})
        self.run.return_value=({"choice":{"final":{"reply":"backup"}}},{"input_tokens":5,"output_tokens":2})
        result=self.call(tools=tools,tool_handler=handler)
        self.assertEqual(result,{"reply":"backup"})
        handler.assert_called_once_with("search_knowledge",{"query":"sample"})
        self.assertIn(b"scope-only-evidence",self.run.call_args.args[2])
        self.assertEqual(self.run.call_count,1)
        self.assertEqual(self.request.call_count,2)

    def test_image_action_stays_with_studio_and_cli_cannot_choose_a_window(self):
        self.brain.set_codex_fallback(True)
        self.link.record("billing_required")
        self.run.return_value=({"choice":{"openlux_generate_image":{"prompt":"sky"}}},{})
        handler=Mock(return_value=None)
        self.assertEqual(self.call(tools=image_tools(False),tool_handler=handler),
                         {"tool":"openlux_generate_image","arguments":{"prompt":"sky"}})
        handler.assert_called_once_with("openlux_generate_image",{"prompt":"sky"})
        self.run.return_value=({"choice":{"reply_to_group":{"mode":"say","instruction":"example"}}},{})
        self.assertIsNone(self.call(tools=image_tools(False),tool_handler=handler))
        self.assertEqual(self.info["providerStatus"],"codex_output")
        self.assertEqual(handler.call_count,1)
        self.request.assert_not_called()

    def test_cli_failure_and_revocation_do_not_return_a_stale_reply(self):
        self.brain.set_codex_fallback(True)
        self.link.record("permission_denied")
        for reason in ("codex_auth","codex_limit","codex_timeout","codex_unavailable","codex_output"):
            self.run.side_effect=api.GrokFailure(reason)
            self.assertIsNone(self.call())
            self.assertEqual(self.info["providerStatus"],reason)
        def revoke(*_):
            self.brain.set_codex_fallback(False)
            return {"reply":"late"},{}
        self.run.side_effect=revoke
        self.assertIsNone(self.call())
        self.request.assert_not_called()
        self.assertEqual(self.link.state()["code"],"permission_denied")

    def test_temporary_media_and_child_are_scoped_and_cleaned(self):
        data=base64.b64encode(b"fixture-pixels").decode()
        body={"text":{"format":{"schema":_WRITING_SCHEMA}},"input":[{
            "role":"user","content":[{"type":"input_text","text":"private-input"},
            {"type":"input_image","image_url":"data:image/png;base64,"+data}]}]}
        def inspect(exe,folder,prompt,images,active,timeout):
            self.assertEqual(Path(images[0]).read_bytes(),b"fixture-pixels")
            self.assertNotIn(data.encode(),prompt)
            self.assertIn(b"private-input",prompt)
            self.assertNotIn("private-input",(folder/"output.json").read_text("utf-8"))
            raise api.GrokFailure("codex_timeout")
        self.run.side_effect=inspect
        with self.assertRaisesRegex(api.GrokFailure,"codex_timeout"):
            cli.infer(body,lambda:True,1)
        self.assertFalse(self.run.call_args.args[1].exists())


class CommandTests(unittest.TestCase):
    def test_desktop_launch_discovers_installed_package_once_and_refreshes_after_update(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(cli, "_store_cli", None), \
                patch.object(cli.shutil, "which", return_value=None), patch.object(cli.subprocess, "run") as probe:
            base = Path(tmp)
            exe = base / "app" / "resources" / "codex.exe"
            exe.parent.mkdir(parents=True)
            exe.touch()
            probe.return_value = Mock(returncode=0, stdout=str(base).encode("utf-8-sig"))
            self.assertEqual(cli.executable(), str(exe))
            self.assertEqual(cli.executable(), str(exe))
            self.assertEqual(probe.call_count, 1)
            exe.unlink()
            probe.return_value = Mock(returncode=0, stdout=b"")
            self.assertIsNone(cli.executable())
            self.assertEqual(probe.call_count, 2)

    def test_path_install_needs_no_package_probe(self):
        with patch.object(cli.shutil, "which", return_value="cli.exe"), patch.object(cli.subprocess, "run") as probe:
            self.assertEqual(cli.executable(), "cli.exe")
            probe.assert_not_called()

    def test_ephemeral_schema_and_cancelled_process(self):
        child=Mock()
        child.poll.return_value=None
        child.communicate.side_effect=[subprocess.TimeoutExpired(["codex"],.3),(b"",b"")]
        alive=Mock(side_effect=[True,True,False])
        with patch.object(cli.subprocess,"Popen",return_value=child) as start:
            with self.assertRaisesRegex(api.GrokFailure,"stale"):
                cli._execute("codex.exe",Path.cwd(),b"private-message",[],alive,40)
        args=start.call_args.args[0]
        self.assertNotIn("private-message"," ".join(args))
        self.assertEqual(args[-1],"-")
        for flag in ("--ephemeral","--ignore-user-config","read-only","--no-subagents","--no-read-memories",
                     "shell_tool","apps","hooks","plugins","computer_use","image_generation"):
            self.assertIn(flag,args)
        self.assertNotIn("CODEX_API_KEY",start.call_args.kwargs["env"])
        child.kill.assert_called_once()

    def test_only_a_completed_structured_message_can_be_returned(self):
        child=Mock(returncode=0)
        child.poll.return_value=0
        event={"type":"item.completed","item":{"type":"agent_message","text":'{"reply":"one"}'}}
        child.communicate.return_value=(json.dumps(event).encode(),b"")
        with patch.object(cli.subprocess,"Popen",return_value=child):
            with self.assertRaisesRegex(api.GrokFailure,"codex_output"):
                cli._execute("codex.exe",Path.cwd(),b"data",[],lambda:True,40)
            child.communicate.return_value=(json.dumps(event).encode()+b'\n{"type":"turn.completed","usage":{}}',b"")
            self.assertEqual(cli._execute("codex.exe",Path.cwd(),b"data",[],lambda:True,40)[0],{"reply":"one"})
