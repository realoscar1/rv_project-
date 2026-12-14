import unittest,time,tempfile,threading
from unittest.mock import patch
from pathlib import Path
from track_live import Track,profile
from route_drive import RouteDrive
from hardware.vehicle_adapter import DryRunMotor

def sample(duty=20):
    return {'action':'profile','car':'OBU_1','duty':duty,
            'runs':[{'distance':1.5,'seconds':3,'coast':.08} for _ in range(3)]}

class TrackTests(unittest.TestCase):
    def setUp(self):
        self.t=Track()
        self.t.update(sample())
        self.t.update(dict(action='start',selected='OBU_1',session='testing123'))
        self.driver=DryRunMotor()
        self.sim=0
        self.drive=RouteDrive('', 'OBU_1',20,self.driver,clock=lambda:self.sim)
    def frame(self,x,dt=.08):
        self.sim+=dt
        with patch('track_live.time.time',return_value=100+self.sim):
            self.t.update(dict(action='frame',session='testing123',captured_ms=(100+self.sim)*1000,
                          cars=dict(OBU_1=dict(s=x,offset=.01))))
            return self.t.snapshot()
    def initial(self):
        for i in range(4): d=self.frame(0.)
        return d
    def test_profile(self):
        p=profile(sample())
        self.assertAlmostEqual(p['speed'],.5)
        self.assertAlmostEqual(p['cutoff'],4.915)
    def test_persistence(self):
        with tempfile.TemporaryDirectory() as tmp:
            p=Path(tmp)/'profiles.json'
            Track(p).update(sample())
            self.assertEqual(Track(p).profiles['OBU_1']['duty'],20)
    def test_reject(self):
        for v in (0,31,float('nan')):
            with self.assertRaises(ValueError): profile(sample(v))
    def test_gap(self):
        self.initial()
        self.assertFalse(self.frame(0.,.6)['cars']['OBU_1']['valid'])
    def test_cutoff(self):
        self.assertFalse(self.drive.verify(self.initial(),True))
        for i in range(1,125):
            d=self.frame(i*.04)
            if self.drive.verify(d):break
        self.assertAlmostEqual(self.drive.position,4.92)
        self.assertEqual(set(d['cars']['OBU_1']['passages']),{'RSU_1','RSU_2'})
    def test_outside(self):
        d=self.initial()
        d['cars']['OBU_1']['offset']=.21
        with self.assertRaises(ValueError):self.drive.verify(d,True)
    def test_wrong_car(self):
        d=self.initial()
        d['selected']='OBU_2'
        with self.assertRaises(ValueError):self.drive.verify(d,True)
    def test_stale(self):
        d=self.initial()
        d['cars']['OBU_1']['age']=.5
        with self.assertRaises(ValueError): self.drive.verify(d,True)
    def test_drop(self):
        d=self.initial()
        calls=iter([d,dict(d,enabled=False)])
        drive=RouteDrive('', 'OBU_1',20,self.driver,read=lambda:next(calls))
        drive.start()
        self.assertTrue(drive.stopped.wait(1))
        drive.worker.join(1)
        self.assertEqual(self.driver.commands,[('f',20),('s',0)])
        drive.start()
        self.assertEqual(len(self.driver.commands),2)
    def test_watchdog(self):
        d=self.initial()
        calls=[d]
        def read():
            if calls:return calls.pop()
            time.sleep(.6)
            return d
        drive=RouteDrive('', 'OBU_1',20,self.driver,read=read)
        drive.start()
        self.assertTrue(drive.stopped.wait(.55))
        self.assertEqual(drive.state,'ROUTE_WATCHDOG')
        self.assertEqual(self.driver.commands[-1],('s',0))
