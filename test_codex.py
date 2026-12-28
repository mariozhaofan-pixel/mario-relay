from codex_bridge import Bridge,Closed,SYNTH,cli_path
import os
import unittest
from unittest.mock import patch
class BridgeTest(unittest.TestCase):
    def setUp(self):
        self.b=Bridge('demo-model',synthetic_opt_in=True)
        self.addCleanup(self.b.close)
        self.obj=dict(isolatedDynamicTools=True,modelProvider="openai",model="demo-model",approvalPolicy="never",sandbox=dict(type='readOnly',networkAccess=False),thread=dict(id='a'))
    def test_disabled_by_default(self):
        b=Bridge('demo-model')
        self.addCleanup(b.close)
        with patch('codex_bridge.subprocess.Popen') as popen:
            with self.assertRaisesRegex(Closed,'NO_GRANT'):b.open()
            popen.assert_not_called()
    def test_no_arbitrary_input(self):
        with patch.object(self.b,'rpc') as rpc:
            with self.assertRaisesRegex(Closed,'INPUT'):self.b.answer('unlisted')
            rpc.assert_not_called()
    def test_relative_executable_blocked(self):
        with patch.dict(os.environ,{'RELAY_CODEX_EXE':'relative.exe'}):
            with self.assertRaisesRegex(Closed,'NO_CLI'):cli_path()
    def test_isolation_required(self):
        for change in [{'dynamicTools':[1]},{'environments':[1]},{'isolatedDynamicTools':False},{'modelProvider':'external'},{'model':'other'},{'approvalPolicy':'on-request'},{'sandbox':dict(type='readOnly',networkAccess=True)}]:
            with patch.object(self.b,'rpc',return_value=self.obj|change):
                with self.assertRaises(Closed):self.b.new()
    def test_parameters(self):
        with patch.object(self.b,'rpc',return_value=self.obj) as call:
            self.b.new()
            method,params=call.call_args.args
            self.assertEqual(method,'thread/start')
            self.assertTrue(params['ephemeral'] and params['isolatedDynamicTools'])
            self.assertFalse(params['environments'] or params['dynamicTools'] or params['runtimeWorkspaceRoots'])
    def feed(self,items):
        with patch.object(self.b,'rpc',side_effect=[self.obj,{'turn':{'id':'one'}}]):
            self.b.new()
            for x in items:self.b.events.put(x)
            return self.b.answer(SYNTH[0],timeout=.08)
    def test_no_partial_or_wrong_peer(self):
        events=[dict(method='item/agentMessage/delta',params=dict(threadId='a',turnId='one',delta='ignored')),
                dict(method='item/completed',params=dict(threadId='b',turnId='one',item=dict(type='agentMessage',text='{"reply":"not for this scope"}'))),
                dict(method='turn/completed',params=dict(threadId='a',turn=dict(id='one',status='completed')))]
        with self.assertRaises(Closed):self.feed(events)
    def test_nontext_rejected(self):
        with self.assertRaises(Closed):self.feed([dict(method='item/started',params=dict(threadId='a',turnId='one',item=dict(type='commandExecution')))])
    def test_timeout(self):
        with self.assertRaisesRegex(Closed,'TIMEOUT'):self.feed([])
        self.assertTrue(self.b.cancel.is_set())
    def test_final(self):
        events=[dict(method='item/completed',params=dict(threadId='a',turnId='one',item=dict(type='agentMessage',text='{"reply":"只改一个变量"}'))),
                dict(method='turn/completed',params=dict(threadId='a',turn=dict(id='one',status='completed')))]
        self.assertEqual(self.feed(events)['text'],'只改一个变量')
