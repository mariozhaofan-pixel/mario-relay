from app import Console,Server
from tempfile import TemporaryDirectory
from unittest import TestCase
import json,threading,urllib.request,urllib.error,queue
class TestConsole(TestCase):
 def setUp(self):
  self.tmp=TemporaryDirectory(); self.c=Console(self.tmp.name)
 def tearDown(self):self.c.engine.db.close();self.tmp.cleanup()
 def event(self,**kw):
  self.c.dispatch('/api/event',{'contact':'studio-a','text':'动画角色板怎么验收？'}|kw);return self.c.last
 def start(self):self.c.dispatch('/api/control',{'action':'start'})
 def test_default_stopped(self):self.assertEqual(self.event()['reason'],'stopped')
 def test_workflow(self):
  self.start(); d=self.event();self.assertEqual(d['action'],'mock_send');self.assertEqual(d['evidence'],['m-001']);self.assertEqual(len(self.c.transport.outbox),1)
 def test_duplicate(self):
  self.start();self.event(id='duplicate');self.assertEqual(self.event(id='duplicate')['reason'],'duplicate');self.assertEqual(len(self.c.transport.outbox),1)
 def test_sensitive_review_only(self):
  self.start();d=self.event(id='money',text='动画报价多少？');self.assertEqual(d['action'],'review');self.assertNotIn('报价',d['text']);self.c.dispatch('/api/review',{'id':'money','action':'resolved'});self.assertEqual(self.c.review['money']['status'],'resolved');self.assertFalse(self.c.transport.outbox)
 def test_stop(self):
  self.start();self.event();self.c.dispatch('/api/control',{'action':'stop'});self.assertEqual(self.event()['reason'],'stopped');self.assertEqual(len(self.c.transport.outbox),1)
 def test_contact_scope(self):
  self.start();self.c.dispatch('/api/contact',{'id':'studio-a','remove':True});self.assertEqual(self.event()['reason'],'not_allowlisted')
 def test_memory(self):
  self.start();self.c.dispatch('/api/contact',{'id':'new','label':'New','mode':'auto','topics':{'animation':['海鸥']}});self.c.dispatch('/api/memory',{'scope':'new','topic':'animation','text':'海鸥采用绿色动画'});self.assertEqual(self.event(contact='new',text='海鸥颜色')['reason'],'no_verified_relevant_evidence');m=self.c.mem[-1];self.c.dispatch('/api/memory',{'id':m.id,'action':'verify'});self.assertEqual(self.event(contact='new',text='海鸥颜色')['action'],'mock_send');self.c.dispatch('/api/memory',{'id':m.id,'action':'supersede'});self.assertEqual(self.event(contact='new',text='海鸥颜色')['reason'],'no_verified_relevant_evidence')
 def test_persistence_and_reinit(self):
  self.start();self.event(id='persist');self.c.dispatch('/api/settings',{'ttl_seconds':60});self.c.engine.db.close();self.c=Console(self.tmp.name);self.assertTrue(self.c.config['stopped']);self.assertEqual(self.c.ttl,60);self.assertEqual(self.c.state()['audit_total'],1);self.assertFalse(self.c.events);self.assertFalse(self.c.transport.outbox)
 def test_sensitive_memory(self):
  with self.assertRaises(ValueError): self.c.dispatch('/api/memory',{'scope':'studio-a','topic':'animation','text':'密码是123456'})
 def test_ttl(self):
  self.start();self.c.dispatch('/api/settings',{'ttl_seconds':30});self.assertEqual(self.event(age=31)['reason'],'outside_window')
 def test_http_security(self):
  q=queue.Queue()
  def run():
   c=Console(self.tmp.name+'/http');srv=Server(('127.0.0.1',0),c);q.put(srv)
   try:srv.serve_forever()
   finally:srv.server_close();c.engine.db.close()
  th=threading.Thread(target=run,daemon=True);th.start();srv=q.get(timeout=5);url=f'http://127.0.0.1:{srv.server_port}'
  try:
   with urllib.request.urlopen(url+'/api/state') as r:self.assertEqual(json.load(r)['token'],srv.token)
   for h in [{},{'X-Relay-Token':srv.token,'Origin':'https://example.com'},{'X-Relay-Token':srv.token,'Host':'example.com'}]:
    request=urllib.request.Request(url+'/api/control',data=b'{"action":"start"}',headers={'Content-Type':'application/json'}|h)
    with self.assertRaises(urllib.error.HTTPError) as err:urllib.request.urlopen(request)
    self.assertEqual(err.exception.code,403)
  finally:srv.shutdown();th.join()
