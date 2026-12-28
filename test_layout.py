"""Synthetic only. Run python -B -X utf8 test_layout.py for checks and timings."""
from dataclasses import replace
from math import ceil
from time import perf_counter_ns
from uuid import UUID
import json
import unittest
from layout import Binding, Event, Rejected, ContextRing, plan


def identities(n):
    return [Binding("demo", "test", f"room{i}", 100+i, 500,
                    (42, 100+i, -9), UUID(int=1+i//3)) for i in range(n)]


class Preview(unittest.TestCase):
    def test_count_dpi_bounds(self):
        for n in range(3,7):
            for dpi in (96,120,144,168):
                out = plan((-3840, -40, 3840, 1450), dpi, n)
                self.assertEqual(len(out), n)
                last = None
                for x, y, w, h in out:
                    self.assertEqual((y, h), (-40, 1450))
                    self.assertTrue(-3840 <= x and x + w <= 0 and w < h)
                    self.assertGreaterEqual(w, ceil(300*dpi/96))
                    if last is not None:
                        self.assertGreaterEqual(x-last, ceil(8*dpi/96))
                    last = x + w

    def test_exact_minimum(self):
        self.assertEqual(plan((0,0,1840,560),96,6)[-1], (1540,0,300,560))
        with self.assertRaisesRegex(ValueError, "寬度"):
            plan((0,0,1839,560),96,6)
        with self.assertRaisesRegex(ValueError, "高度"):
            plan((0,0,1840,559),96,6)
        with self.assertRaisesRegex(ValueError, "寬度.*高度"):
            plan((0,0,1920,800),144,6)

    def test_invalid(self):
        for n in (2, 7, 3.5, False):
            with self.assertRaises(ValueError):
                plan((0,0,4000,1400),96,n)
        with self.assertRaises(ValueError):
            plan((0,0,10,20),0,3)


class Isolation(unittest.TestCase):
    def setUp(self):
        self.t = 100
        self.r = ContextRing(clock=lambda:self.t, capacity=4, limit=3)
        self.b = identities(6)
        self.tickets = [self.r.bind(i,b) for i,b in enumerate(self.b)]
        self.t = 110

    def test_every_lane(self):
        for t,b in zip(self.tickets,self.b):
            for j in range(1,8):
                self.r.push(t,b,Event(str(j),100+j,b.session+str(j)))
        for t,b in zip(self.tickets,self.b):
            self.assertEqual([e.text for e in self.r.before(t,b,108)],
                             [b.session+str(j) for j in (5,6,7)])
            self.assertEqual([e.at for e in self.r.before(t,b,106)], [104,105])

    def test_each_anchor(self):
        for change in (dict(hwnd=99), dict(pid=123), dict(runtime_id=(7,)),
                       dict(account="different"), dict(scope="different"),
                       dict(session="unknown"),dict(desktop=str(UUID(int=8)))):
            r = ContextRing(clock=lambda:self.t)
            b = self.b[0]
            t = r.bind(0,b)
            self.t += 1
            r.push(t,b,Event("x", self.t,"synthetic"))
            with self.assertRaises(Rejected):
                r.before(t,replace(b,**change),self.t)
            with self.assertRaises(Rejected):
                r.before(t,b,self.t)

    def test_clone(self):
        for change in (dict(hwnd=100),dict(runtime_id=self.b[0].runtime_id),
                       dict(session="room0")):
            r = ContextRing(clock=lambda:self.t)
            t = r.bind(0,self.b[0])
            self.t += 1
            with self.assertRaises(Rejected):
                r.bind(1,replace(self.b[1],**change))
            with self.assertRaises(Rejected):
                r.before(t,self.b[0],self.t)

    def test_unknown_and_rebind(self):
        t,b=self.tickets[0],self.b[0]
        with self.assertRaises(Rejected):
            self.r.push(t,None,Event("x",101,"test"))
        new = self.r.bind(0,b)
        self.t += 1
        with self.assertRaises(Rejected):
            self.r.push(t,b,Event("x",111,"stale"))
        self.r.revoke(t)
        self.assertEqual(self.r.before(new,b,111),())
        self.r.revoke(new)
        with self.assertRaises(Rejected):
            self.r.before(new,b,111)

    def test_order_and_replay(self):
        t,b=self.tickets[0],self.b[0]
        for j in range(1,6):
            self.r.push(t,b,Event(str(j),100+j,"synthetic", "outgoing"))
        for event in (Event("1",110,"evicted"), Event("x",100,"old"),
                      Event("x",105,"ambiguous"),Event("x",111,"future"),
                      Event("x",110,"x","unknown"),Event("x",float('nan'),"x")):
            with self.assertRaises(Rejected):
                self.r.push(t,b,event)
        self.t = 130
        with self.assertRaises(Rejected):
            self.r.push(t,b,Event("x",110,"stale"))
        for cutoff in (110,131,float("nan")):
            with self.assertRaises(Rejected):
                self.r.before(t,b,cutoff)
        self.t = 706
        self.assertEqual(self.r.before(t,b,706),())

    def test_stop_and_clock(self):
        self.t = 99
        with self.assertRaises(Rejected):
            self.r.expire()
        self.r.stop()
        self.t = 101
        with self.assertRaises(Rejected):
            self.r.bind(0,self.b[0])
        for t,b in zip(self.tickets,self.b):
            with self.assertRaises(Rejected):
                self.r.before(t,b,self.t)

    def test_missing_anchor(self):
        b=self.b[0]
        for change in (dict(desktop=UUID(int=0)),dict(runtime_id=()),dict(pid=0),
                       dict(hwnd=False),dict(session=" "),dict(account=" ")):
            with self.assertRaises(Rejected):
                replace(b,**change)


def measure():
    now = 1.
    rows = []
    for n in range(3,7):
        lanes = identities(n)
        r = ContextRing(clock=lambda:now)
        grants = [r.bind(i,b) for i,b in enumerate(lanes)]
        samples = []
        for j in range(200):
            now += .05
            for t,b in zip(grants,lanes):
                ev = Event(str(j),now,b.session)
                begin = perf_counter_ns()
                r.push(t,b,ev)
                context = r.before(t,b,now)
                samples.append((perf_counter_ns()-begin)/1e6)
                if len(context) != min(j,3) or any(e.text != b.session or e.at >= now for e in context):
                    raise RuntimeError("isolation")
        r.stop()
        samples.sort()
        rows.append({"lanes":n,"events":len(samples),
                     **{f"p{p}_ms":round(samples[ceil(len(samples)*p/100)-1],5) for p in (50,95)}})
    return {"synthetic_push_before_only":rows}


if __name__=="__main__":
    result=unittest.main(exit=False)
    if not result.result.wasSuccessful():
        raise SystemExit(1)
    print(json.dumps(measure()))
