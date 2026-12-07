"""Phase 11 reproducible synthetic scenarios using the EXISTING MobiLink decision engine.

Usage: python evaluation.py --runs 500 --seed 42
Outputs: paired CSV + JSON summary in results/, without requiring external services.
This is a scenario-based engine evaluation, NOT an end-to-end TCP benchmark or field study.
"""
from __future__ import annotations
import argparse
import copy
import csv
import json
import random
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from controller import load_decision_policy
from metrics import summarize
from mobilink import assess_connection, parse_time
from protocol import make_message, relay_via_rsu

ROOT = Path(__file__).resolve().parent
SCENARIO = ROOT / 'config' / 'scenario_oeiras.json'
NOW = '2026-11-23T08:12:50+00:00'
SCHEDULED_TRAIN_ARRIVAL = parse_time('2026-11-23T08:10:00+00:00')
CLASS_START = parse_time('2026-11-23T09:30:00+00:00')


def iso(dt: datetime) -> str:
    return dt.isoformat(timespec='seconds')


def evaluate_one(trial: int, rng: random.Random, scenario: dict[str, Any], *, scenario_path: Path = SCENARIO) -> dict[str, Any]:
    """One paired trial (fixed timetable vs MobiLink) with identical exogenous conditions."""
    delay = rng.choice([0,1,2,3,3,4,4,5,6]) * 60
    transfer = rng.choice([120,150,180,210,240,270])
    passengers = rng.randint(1, 25)
    onboard = rng.randint(8, 50)
    downstream = rng.choice([0,0,0,300,600,1200])
    # ETA errors and bus traffic delays are synthetic and shared between both arms.
    error = rng.choice([-90,-60,-30,0,0,0,30,60,90])
    traffic = rng.choice([0,0,0,300,600,900,1200])
    operator = rng.choices(['APPROVED','REJECTED','SILENT'], weights=[75,15,10])[0]
    loss_if_approved = rng.random() < 0.08

    metadata = scenario.get('scenario_metadata', {})
    scheduled_train = parse_time(scenario['train']['scheduled_arrival'])
    class_start = parse_time(metadata.get('class_start', CLASS_START.isoformat()))
    now_text = metadata.get('evaluation_now', NOW)
    expected = scheduled_train + timedelta(seconds=delay)
    actual_train = expected + timedelta(seconds=error)
    ready_actual = actual_train + timedelta(seconds=transfer)
    time_now = parse_time(now_text)
    b1 = scenario['obus'][0]
    b2 = scenario['obus'][1]
    departures = [parse_time(b1['departure_time']), parse_time(b2['departure_time'])]
    arrivals = [parse_time(b1['destination_arrival_time']),
                parse_time(b2['destination_arrival_time']) + timedelta(seconds=traffic)]
    statuses = []
    for i, b in enumerate(scenario['obus']):
        payload = {k:copy.deepcopy(b[k]) for k in ('route_id','trip_id','direction_id','stop_id',
                   'stop_sequence','next_stop_index','service_status','departure_time','occupancy','can_hold')}
        payload['destination_arrival_time'] = iso(arrivals[i]) if i < 2 else b['destination_arrival_time']
        payload['downstream_impact_passenger_seconds'] = downstream if i == 0 else 0
        if i == 0: payload['occupancy'] = onboard
        seen_at = iso(time_now-timedelta(seconds=85)) if metadata else '2026-11-23T08:11:25+00:00'
        msg = make_message('BUS_STATUS', sender_id=b['obu_id'], receiver_id='CONTROLLER',
                           timestamp=seen_at,payload=payload)
        statuses.append(relay_via_rsu(msg, b['rsu_id']))
    event_time = iso(time_now-timedelta(seconds=50)) if metadata else '2026-11-23T08:12:00+00:00'
    train = make_message('DENM',sender_id=scenario['train']['train_id'],receiver_id=scenario['controller_id'],
                         timestamp=event_time,
                         payload={'event_id':f'ETA_{trial}', 'train_trip_id':scenario['train']['trip_id'],
                                  'station_id':scenario['station_id'],'eta':iso(expected),'delay_seconds':delay})
    policy = replace(load_decision_policy(scenario_path), transfer_seconds=transfer,
                     transferring_passengers=passengers)
    decision = assess_connection(train,statuses,policy,now=now_text,
                                 target_stop_ids=tuple(scenario['controller']['target_stop_ids']))
    requested = decision['status'] == 'HOLD_CANDIDATE'
    applied = requested and operator == 'APPROVED'
    confirmed = applied and not loss_if_approved
    applied_hold = decision['selected']['hold_seconds'] if applied else 0
    hold_departure = departures[0] + timedelta(seconds=applied_hold)
    # The study compares the first two bus journeys listed in its fixture.
    # In the historical pilot both depart at 08:50; a later no-hold alternative
    # has NOT been established and must never be invented.

    def arm(first_departure: datetime) -> tuple[str, datetime | None, int | None, bool | None]:
        if ready_actual <= first_departure:
            bus, dep, arrival = 'OBU_1', first_departure, arrivals[0] + (first_departure - departures[0])
        elif ready_actual <= departures[1]:
            bus, dep, arrival = 'OBU_2', departures[1], arrivals[1]
        else:
            return 'NONE', None, None, None
        return bus, arrival, round((dep-ready_actual).total_seconds()), arrival<=class_start

    base_bus, base_arrival, base_wait, base_ontime = arm(departures[0])
    with_bus, with_arrival, with_wait, with_ontime = arm(hold_departure)
    group_saving = (round((base_arrival-with_arrival).total_seconds())*passengers
                    if base_arrival is not None and with_arrival is not None else 0)
    extra_onboard = onboard * applied_hold
    return {
        'trial_id': trial,'scenario_id':scenario['scenario_id'],
        'train_delay_seconds':delay,'train_eta':iso(expected),
        'actual_train_arrival':iso(actual_train),'eta_error_seconds':error,
        'transfer_seconds':transfer,'transferring_passengers':passengers,
        'bus_occupancy':onboard,'estimated_downstream_penalty_passenger_seconds':downstream,
        'traffic_delay_obu2_seconds':traffic,'decision_status':decision['status'],
        'selected_obu':decision.get('selected',{}).get('obu_id',''),
        'hold_requested':requested,'operator_decision':operator if requested else 'NOT_REQUESTED',
        'response_dropped':applied and loss_if_approved,
        'hold_applied':applied, 'hold_confirmed':confirmed,
        'proposed_hold_seconds':decision.get('selected',{}).get('hold_seconds',0),
        'applied_hold_seconds':applied_hold,
        'baseline_bus':base_bus,'baseline_wait_seconds':base_wait,
        'baseline_arrival':iso(base_arrival) if base_arrival else None,
        'baseline_on_time':base_ontime,
        'mobilink_bus':with_bus,'mobilink_wait_seconds':with_wait,
        'mobilink_arrival':iso(with_arrival) if with_arrival else None,
        'mobilink_on_time':with_ontime,
        'observed_group_arrival_saving_seconds':group_saving,
        'extra_onboard_delay_passenger_seconds':extra_onboard,
        'downstream_penalty_passenger_seconds':downstream if applied else 0,
        'observed_net_passenger_seconds':group_saving-extra_onboard-(downstream if applied else 0),
    }


def run_evaluation(*, runs: int = 500, seed: int = 42, output_dir: Path | None = None,
                   scenario_path: Path | None = None) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    if not 1<=runs<=10000: raise ValueError('runs must be between 1 and 10000')
    if not isinstance(seed,int): raise ValueError('seed must be an integer')
    source = Path(scenario_path) if scenario_path is not None else SCENARIO
    config = json.loads(source.read_text(encoding='utf-8'))
    if len(config.get('obus',[])) < 2:
        raise ValueError('Evaluation requires at least two modeled bus trips')
    rng = random.Random(seed)
    rows = [evaluate_one(i+1,rng,config,scenario_path=source) for i in range(runs)]
    summary = summarize(rows,seed=seed)
    metadata = config.get('scenario_metadata', {})
    summary['scenario_id'] = config['scenario_id']
    summary['scenario_label'] = metadata.get('display_name','Oeiras laboratory demonstration (synthetic)')
    summary['source_status'] = metadata.get('status','SYNTHETIC_LABORATORY_DEMONSTRATION')
    summary['schedule_reference_date'] = metadata.get('reference_date','2026-11-23 (invented)')
    summary['class_start'] = metadata.get('class_start','2026-11-23T09:30:00+00:00')
    summary['scenario_notes'] = metadata.get('notes','Synthetic timetable constructed to test an authorization workflow.')
    if metadata:
        summary['assumptions'].append('Historical planning snapshot; bus trips not independently verified for the simulated day or current date.')
    if output_dir is not None:
        output_dir.mkdir(parents=True, exist_ok=True)
        with (output_dir/'evaluation_runs.csv').open('w',encoding='utf-8',newline='') as f:
            writer = csv.DictWriter(f,fieldnames=list(rows[0]))
            writer.writeheader();writer.writerows(rows)
        (output_dir/'evaluation_summary.json').write_text(json.dumps(summary,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')
    return rows,summary


def main() -> None:
    p=argparse.ArgumentParser(description='Reproducible, synthetic paired scenario evaluation')
    p.add_argument('--runs',type=int,default=500)
    p.add_argument('--seed',type=int,default=42)
    p.add_argument('--output',type=Path,default=None)
    p.add_argument('--scenario',choices=('demo','pilot','official'),default='demo',
                   help='demo=synthetic; pilot=historical planning; official=static GTFS imported locally')
    args=p.parse_args()
    scenarios={'demo':SCENARIO,'pilot':ROOT/'config'/'scenario_oeiras_pilot.json',
               'official':ROOT/'config'/'scenario_oeiras_gtfs.json'}
    if args.scenario=='official' and not scenarios['official'].exists():
        p.error('Official GTFS scenario not yet available. Run hybrid_data.py --download or --gtfs FILE.zip')
    scenario_path=scenarios[args.scenario]
    outputs={'demo':ROOT/'results', 'pilot':ROOT/'results'/'oeiras_pilot',
             'official':ROOT/'results'/'oeiras_official_gtfs'}
    out=args.output or outputs[args.scenario]
    _,summary=run_evaluation(runs=args.runs,seed=args.seed,output_dir=out,scenario_path=scenario_path)
    print(json.dumps({key:summary[key] for key in ('scenarios','seed','baseline','mobilink',
          'hold_requests','approved_holds','net_passenger_minutes_observed_pairs')},indent=2))
    print(f'CSV and JSON saved in: {out.resolve()}')

if __name__=='__main__': main()
