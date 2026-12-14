"""Arrival board observations, no preloaded timetable. Local station wall time."""
import time
import hashlib
import re
from datetime import datetime, timedelta
from threading import RLock
from copy import deepcopy
from protocol import make_message

class WallClock:
    """One timetable per controller process. Hardware uses monotonic real seconds."""
    def __init__(self, speed=1):
        if speed not in (1, 3):
            raise ValueError("Invalid timetable speed")
        self.speed = speed
        self.origin = datetime.now().astimezone()
        self.start = time.monotonic()

    def now(self):
        elapsed = (time.monotonic() - self.start) * self.speed
        return (self.origin + timedelta(seconds=elapsed)).isoformat()

    def capture_time(self, stamp):
        # The Pi sends a wall timestamp, including the time spent on OCR.
        return self.origin + (stamp - self.origin) * self.speed


    def advance(self, seconds):
        return self.now()

class LiveRail:
    def __init__(self, station_id="OEIRAS", speed=1):
        self.station_id = station_id
        self.clock = WallClock(speed)
        self.lock = RLock()
        self.trains = {}

    def dataset(self):
        now = datetime.fromisoformat(self.clock.now())
        with self.lock:
            trains = deepcopy(list(self.trains.values()))
        for t in trains:
            t['stale'] = (now-datetime.fromisoformat(t['observed_at'])).total_seconds() > 90 * self.clock.speed
        return dict(station_id=self.station_id, service_date=now.date().isoformat(),
                    simulation_clock=now.isoformat(), mode="LIVE_OCR", trains=sorted(trains,key=lambda t:t['expected_arrival']))

    def observe(self, data):
        now = datetime.fromisoformat(self.clock.now())
        if (data.get('station_id') != self.station_id or data.get('view') != 'arrivals'
                or data.get('kind') != 'arrival_board_consensus' or data.get('confirmed') is not True
                or type(data.get('state_votes')) is not int or data['state_votes'] < 2):
            raise ValueError('Confirmed arrival board observation required')
        def label(key):
            value = data.get(key)
            if not isinstance(value,str) or not 1 <= len(value.strip()) <= 100:
                raise ValueError('Missing '+key)
            return ' '.join(value.upper().split())
        def hhmm(key):
            value = data.get(key)
            if not isinstance(value,str) or not re.fullmatch(r'(?:[01]\d|2[0-3]):[0-5]\d',value):
                raise ValueError('Invalid '+key)
            h,m = map(int,value.split(':'))
            return h*60+m
        train,origin=label('train_label'),label('origin')
        if not isinstance(data.get('observed_at'),str): raise ValueError('Missing observation timestamp')
        observed=datetime.fromisoformat(data['observed_at'])
        if observed.tzinfo is None:
            raise ValueError("Observation timezone required")
        observed = self.clock.capture_time(observed)
        if not -5 <= (now-observed).total_seconds()/self.clock.speed <= 90:
            raise ValueError('Observation time invalid/stale; synchronize clocks')
        scheduled=hhmm('scheduled_hhmm')
        status=data.get('status')
        if status not in ('scheduled','revised_time','cancelled'):
            raise ValueError('No confirmed numerical ETA')
        eta=scheduled if status=='cancelled' else hhmm('eta_hhmm')
        delay=(eta-scheduled)%1440
        if status=='scheduled' and delay!=0 or delay>360:
            raise ValueError('Implausible ETA')
        midnight=now.replace(hour=0,minute=0,second=0,microsecond=0)
        options=[midnight+timedelta(days=d,minutes=scheduled) for d in (-1,0,1)]
        # Choose the scheduled day whose revised ETA is nearest the observation.
        sched=min(options,key=lambda d:abs((d+timedelta(minutes=delay)-observed).total_seconds()))
        expected=sched+timedelta(minutes=delay)
        if not -15*60 <= (expected-now).total_seconds() <= 12*3600:
            raise ValueError('ETA outside current board horizon')
        key='OCR_'+hashlib.sha256(f'{self.station_id}|{train}|{origin}|{sched.date()}|{scheduled}'.encode()).hexdigest()[:24]
        row=dict(train_id=key,train_trip_id=key,train_label=train,origin_direction=origin,
                 station_id=self.station_id,scheduled_arrival=sched.isoformat(),
                 expected_arrival=expected.isoformat(),delay_minutes=delay,status=status,
                 observed_at=observed.isoformat(),observation_source='OCR_BOARD_CONSENSUS_LIVE',
                 state_votes=data['state_votes'])
        with self.lock:
            old=self.trains.get(key)
            if old and observed < datetime.fromisoformat(old['observed_at']):
                raise ValueError('Out-of-order OCR observation')
            self.trains[key]=row
            for k,t in list(self.trains.items()):
                if (now-datetime.fromisoformat(t['observed_at'])).total_seconds()>86400:
                    del self.trains[k]
        return row

    def event(self, train_id):
        with self.lock:
            t=self.trains.get(train_id)
            if not t: raise ValueError('Unknown observed train')
            return make_message('DENM',sender_id=train_id,receiver_id='CONTROLLER',
                timestamp=t['observed_at'],payload=dict(event_id='LIVE_'+train_id,
                train_trip_id=train_id,station_id=self.station_id,eta=t['expected_arrival'],
                delay_seconds=t['delay_minutes']*60,observation_source=t['observation_source'],
                observed_at=t['observed_at'],timetable_source='CAMERA_ARRIVAL_BOARD',cancelled=t['status']=='cancelled'))
