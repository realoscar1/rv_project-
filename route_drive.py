"""One straight supervised run per trip. Tracking frames act as a short local lease."""
import threading, time, json, math
from urllib.request import urlopen

class RouteDrive:
    def __init__(self,url,car,duty,motor,read=None,clock=time.monotonic):
        self.url=url.rstrip('/')+'/api/track'
        self.car,self.duty,self.motor=car,duty,motor
        self.clock=clock
        self.read=read or self.fetch
        self.state='ROUTE_ARMED'
        self.lock=threading.RLock()
        self.stopped=threading.Event()
        self.started=False
        self.session=None
        self.position=None
        self.worker=None
        self.lease=0

    def fetch(self):
        with urlopen(self.url,timeout=.18) as res:
            return json.load(res)

    def verify(self,data,initial=False):
        if not data['enabled'] or not data['session']: raise ValueError('OFFLINE')
        if not initial and data['session']!=self.session: raise ValueError('SESSION')
        if data.get('selected')!=self.car: raise ValueError('SELECT_CAR')
        profile=data['profiles'].get(self.car)
        if not profile or profile['duty']!=self.duty: raise ValueError('PROFILE')
        if not initial and profile!=self.profile: raise ValueError('CHANGED_PROFILE')
        car=data['cars'][self.car]
        if not car['valid'] or not -.025<=car['age']<=.25: raise ValueError('LOST')
        x=car['s']
        if not -.06<=x<=5.5 or not abs(car['offset'])<=.15: raise ValueError('OUTSIDE')
        if initial:
            if abs(x)>.06 or car['speed'] is None or abs(car['speed'])>.10: raise ValueError('START')
            self.profile=profile
            self.session=data['session']
            self.baseline=car['offset']
            self.progress=x
            self.position=x
            self.progress_at=self.clock()
            self.end=self.clock()+min(120,1.6*5.4/profile['speed']+2)
        else:
            if abs(car['offset']-self.baseline)>.09: raise ValueError('LATERAL')
            if x<self.progress-.055: raise ValueError('REVERSE')
            if x>=self.progress+.03:
                self.progress=x
                self.progress_at=self.clock()
            if self.clock()-self.progress_at>1.3: raise ValueError('NO_PROGRESS')
            if self.clock()>self.end: raise ValueError('TIMEOUT')
            if car['speed'] is not None and abs(car['speed'])>self.profile['vmax']*1.35+.10:
                raise ValueError('SPEED')
        self.position=x
        return x>=self.profile['cutoff']

    def stop(self,reason='ABORT'):
        with self.lock:
            if self.stopped.is_set(): return
            self.stopped.set()
            self.state='ROUTE_'+reason
            self.motor.stop()
            print(f'{self.car}: {self.state} · s={self.position}',flush=True)

    def start(self):
        with self.lock:
            if self.started or self.stopped.is_set(): return self.state
            self.started=True
            try:
                begin=self.clock()
                data=self.read()
                self.verify(data,True)
                if self.clock()-begin>.18: raise ValueError('LATENCY')
                self.state='ROUTE_RUNNING'
                self.lease=begin+.30
                self.worker=threading.Thread(target=self.monitor,daemon=True)
                self.motor.forward(self.duty)
                self.worker.start()
                threading.Thread(target=self.watchdog,daemon=True).start()
            except Exception as exc:
                self.stop(str(exc) if isinstance(exc,ValueError) else 'ERROR')
            return self.state

    def watchdog(self):
        while not self.stopped.wait(.015):
            if self.clock()>self.lease:
                self.stop('WATCHDOG')
                return

    def monitor(self):
        try:
            while not self.stopped.wait(.04):
                start=self.clock()
                data=self.read()
                with self.lock:
                    if self.stopped.is_set(): return
                    if self.clock()-start>.18 or self.clock()>self.lease:
                        self.stop('LATENCY')
                        return
                    if self.verify(data):
                        self.stop('CUTOFF')
                        return
                    self.lease=start+.30
        except Exception as exc:
            self.stop(str(exc) if isinstance(exc,ValueError) else 'LOST')
