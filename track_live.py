"""Measurements on a straight 5.40 m track, in metres from START."""
import time, math, json, statistics, threading
from pathlib import Path
from collections import deque
from copy import deepcopy

CARS = ('OBU_1','OBU_2')
MARKS = (0.,1.5,3.3,5.1,5.4)

def number(v,lo,hi):
    if type(v) not in (int,float) or not math.isfinite(v) or not lo<=v<=hi:
        raise ValueError(f'Esperado valor entre {lo} e {hi}')
    return v

def profile(data):
    duty=number(data['duty'],1,30)
    if type(duty)!=int or len(data['runs'])!=3: raise ValueError('PWM inteiro e três ensaios por carro')
    speeds=[]; stops=[]
    for run in data['runs']:
        length=number(run['distance'],.1,5.4)
        seconds=number(run['seconds'],.05,120)
        speeds.append(number(length/seconds,.05,1.5))
        stops.append(number(run['coast'],0,1.5))
    if max(speeds)>1.35*min(speeds): raise ValueError('Velocidades inconsistentes. Repete as medições.')
    # Allow for frame age, polling, communication and motor cutoff, plus a fixed margin.
    margin=max(stops)+max(speeds)*.65+.08
    return dict(duty=duty,runs=data['runs'],speed=statistics.median(speeds),
                vmax=max(speeds),cutoff=5.4-margin,margin=margin)

class Track:
    def __init__(self,path=None):
        self.path=path
        self.lock=threading.RLock()
        self.profiles={}
        if path and path.exists():
            for car,p in json.loads(path.read_text()).items():
                if car in CARS: self.profiles[car]=profile(p)
        self.reset()
    def reset(self):
        self.points={c:deque(maxlen=8) for c in CARS}
        self.last=0; self.session=None; self.enabled=False; self.selected=None
        self.passages={c:{} for c in CARS}
    def update(self,d):
        with self.lock:
            action=d['action']
            if action=='stop':
                self.reset()
                return
            if action=='profile':
                car=d['car']
                if car not in CARS: raise ValueError('OBU inválida')
                p=profile(d)
                self.reset()
                self.profiles[car]=p
                if self.path:
                    self.path.parent.mkdir(parents=True,exist_ok=True)
                    tmp=self.path.with_suffix('.tmp')
                    tmp.write_text(json.dumps(self.profiles,indent=2))
                    tmp.replace(self.path)
                return
            if action=='start':
                self.reset()
                self.session=d['session']
                self.selected=d.get('selected')
                if self.selected not in (*CARS,None): raise ValueError('Seleção inválida')
                if not isinstance(self.session,str) or len(self.session)<8: raise ValueError('Sessão inválida')
                self.enabled=True
                return
            if action!='frame' or not self.enabled or self.session!=d['session']:
                raise ValueError('Sessão de pista inativa')
            now=time.time()
            ts=number(d['captured_ms'],0,1e15)/1000
            if ts<=self.last or not -.025<=now-ts<=.25: raise ValueError('Fotograma fora de prazo')
            self.last=ts
            for car in CARS:
                q=self.points[car]
                pos=d['cars'].get(car)
                if pos is None:
                    q.clear()
                    continue
                x=number(pos['s'], -.10, 5.5)
                y=number(pos['offset'],-.30,.30)
                if q and (ts-q[-1][0]>.3 or abs(x-q[-1][1])>2*(ts-q[-1][0])+.04):
                    q.clear()
                if q:
                    for i,m in enumerate(MARKS[1:],1):
                        if q[-1][1]<m<=x:
                            self.passages[car].setdefault('RSU_'+str(i) if i<4 else 'END',ts)
                q.append((ts,x,y))
    def snapshot(self):
        with self.lock:
            now=time.time()
            result=dict(selected=self.selected,enabled=self.enabled,session=self.session,marks=MARKS,cars={},profiles=deepcopy(self.profiles))
            for car,q in self.points.items():
                age=now-q[-1][0] if q else None
                valid=bool(self.enabled and len(q)>=3 and -.025<=age<=.3)
                rec=dict(valid=valid,age=age,s=None,offset=None,speed=None,passages=dict(self.passages[car]))
                if valid:
                    dt=q[-1][0]-q[0][0]
                    rec.update(s=q[-1][1],offset=q[-1][2],speed=(q[-1][1]-q[0][1])/dt if dt>.04 else None)
                result['cars'][car]=rec
            return result
