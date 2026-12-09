"""Thread-safe shared CP timetable state for the integrated V6 board and MobiLink.

The bridge models a synthetic change to PUBLISHED train times. It does not read
cameras or assert actual CP delays; it never dispatches live railway messages.
"""
from __future__ import annotations
from copy import deepcopy
from datetime import datetime,timedelta
from pathlib import Path
from threading import RLock
import json
from protocol import make_message

ROOT=Path(__file__).resolve().parent
DATA=ROOT/'data'/'shared_oeiras.json'

class RailBridge:
    def __init__(self, source:Path=DATA):
        self.source=Path(source)
        self.lock=RLock()
        self.delays={}
        self.observations={}

    def dataset(self):
        with self.lock:
            d=json.loads(self.source.read_text(encoding='utf-8'))
            for t in d['trains']:
                mins=self.delays.get(t['train_id'],0)
                t['delay_minutes']=mins
                t['expected_arrival']=(datetime.fromisoformat(t['scheduled_arrival'])+
                                       timedelta(minutes=mins)).isoformat(timespec='seconds')
                t['status']='delayed' if mins else 'scheduled'
                if t['train_id'] in self.observations:
                    t.update(self.observations[t['train_id']])
            d['data_quality']['delays']='CONTROLLED_LAB_INPUT_NOT_REALTIME' if any(
                x.get('observation_source') in ('OCR_ARRIVAL_CELL_CONFIRMED_LAB', 'OCR_BOARD_CONSENSUS_LAB')
                for x in self.observations.values()) else 'CONTROLLED_SYNTHETIC_ONLY'
            return d

    def set_delay(self, train_id:str, minutes:int, *, observation_source='PANEL_V6_SIMULATION_NOT_OCR', observed_at=None):
        if type(minutes) is not int or not 0<=minutes<=30:
            raise ValueError('delay_minutes must be an integer between 0 and 30')
        if not isinstance(train_id,str):raise ValueError('train_id must be a string')
        ids={t['train_id'] for t in self.dataset()['trains']}
        if train_id not in ids: raise ValueError('Unknown train_id')
        with self.lock:
            self.delays[train_id]=minutes
            self.observations[train_id]={'observation_source':observation_source,'observed_at':observed_at}
        return next(t for t in self.dataset()['trains'] if t['train_id']==train_id)

    def event(self, train_id:str):
        d=self.dataset()
        t=next((x for x in d['trains'] if x['train_id']==train_id),None)
        if t is None:raise ValueError('Unknown train_id')
        if not t['delay_minutes']:raise ValueError('No delay exists for this train')
        event_time=d['simulation_clock']
        # Not transmitted to a controller by this API. A camera adapter can
        # reuse the same schema once actual observations have been validated.
        return make_message('DENM',sender_id=t['train_id'],receiver_id='CONTROLLER',
             timestamp=event_time,payload={
                'event_id':f"PANEL_SIM_{train_id}",
                'train_trip_id':t['train_trip_id'],
                'station_id':d['station_id'],
                'eta':t['expected_arrival'],
                'delay_seconds':t['delay_minutes']*60,
                'observation_source':t.get('observation_source','PANEL_V6_SIMULATION_NOT_OCR'),
                'timetable_source':'CP_PUBLISHED_SCHEDULE_NOT_REALTIME',
             })
