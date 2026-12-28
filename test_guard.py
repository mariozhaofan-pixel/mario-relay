import sqlite3,unittest
from dataclasses import replace
from guard import Guard,Permit,Witness,scoped

class Boundaries(unittest.TestCase):
    def setUp(self):
        self.now=1
        self.g=Guard(lambda:self.now)
        self.w=Witness('a','a','b','b','hwnd',True,'id')
        self.p=Permit('a','b','hwnd','topic',0,5,1,'ok')
        self.g.authorize(self.p)
        self.key=self.g.stage(self.w,'topic','ok')
    def finish(self,w=None):
        return self.g.finish(self.key,lambda:w or self.w,lambda _:True)
    def test_once(self):
        self.assertEqual(self.finish(),'ok')
        self.assertIsNone(self.finish())
    def test_stop_restart(self):
        self.g.stop()
        self.g.authorize(self.p)
        self.assertIsNone(self.finish())
    def test_expiry(self):
        self.now=5
        self.assertIsNone(self.finish())
    def test_drift(self):
        for field in ('account','account_check','peer','peer_check','window','message','focused','incoming','direct'):
            with self.subTest(field=field):
                self.setUp()
                self.assertIsNone(self.finish(replace(self.w,**{field:False})))
                self.assertIsNone(self.finish())
    def test_changed_on_second_read(self):
        reads=iter([self.w,replace(self.w,focused=False)])
        self.assertIsNone(self.g.finish(self.key,lambda:next(reads),lambda _:True))
    def test_duplicate(self):
        self.assertIsNone(self.g.finish(self.key,lambda:self.w,lambda _:False))
    def test_topic(self):
        self.assertIsNone(self.g.stage(self.w,'other','ok'))
    def test_reply(self):
        self.assertIsNone(self.g.stage(self.w,'topic','other'))
    def test_scope(self):
        db=sqlite3.connect(':memory:')
        db.execute('create table verified_summaries(scope,source,peer,ts,summary,verified,superseded)')
        for scope in ('scope-zero','scope-one','scope-two','scope-three'):
            for source in ('s','t'):
                for peer in ('x','y'):
                    for ts in (1,2):
                        db.execute('insert into verified_summaries values(?,?,?,?,?,1,0)',(scope,source,peer,ts,scope+source+peer))
        grants={('scope-one','s','x')}
        self.assertEqual(scoped(db,grants,'scope-one','s','x',2),[('scope-onesx',)])
        self.assertEqual(scoped(db,grants,'scope-zero','s','x',2),[])
        db.close()
