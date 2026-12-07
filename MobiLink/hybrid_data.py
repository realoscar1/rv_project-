"""Oeiras hybrid source: published CP train times + optional official Carris GTFS.

No fake bus is marked official. Delays/occupancy/holds remain simulated.
Uses only the Python standard library; network is needed only for --download.
"""
from __future__ import annotations
import argparse
import csv
import io
import json
import re
import urllib.request
import zipfile
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parent
DATA = ROOT / 'data' / 'shared_oeiras.json'
OFFICIAL_GTFS = 'https://api.carrismetropolitana.pt/gtfs'
CP_REFERENCE = 'https://cp.pt/info/documents/20117/595713/comboios-urbanos-lisboa-cascais.pdf/8190d7e2-0dc8-f0d4-adba-3f792632c113?download=true&t=1795086149982&version=5.0'
TZ = ZoneInfo('Europe/Lisbon')
# Published CP time rows at Oeiras for weekdays, valid since 8 November 2026.
# No official train number is published in the timetable; local IDs are invented as keys only.
CP_OEIRAS_WEEKDAY_MORNING = {
    'Cais do Sodré → Cascais': ['08:15','08:18','08:30','08:33','08:45','08:48','09:00','09:03','09:15','09:18'],
    'Cascais → Cais do Sodré': ['08:06','08:10','08:21','08:25','08:36','08:40','08:51','08:55','09:06','09:10'],
}


def dt_for(service_date: date, clock: str) -> datetime:
    h, m, *rest = map(int, clock.split(':'))
    return datetime(service_date.year,service_date.month,service_date.day,tzinfo=TZ) + timedelta(hours=h,minutes=m,seconds=rest[0] if rest else 0)


def cp_trains(service_date: date) -> list[dict]:
    if service_date.weekday() >= 5:
        raise ValueError('This CP reference covers weekdays only; choose Mon–Fri, excluding public holidays')
    trains = []
    for direction, times in CP_OEIRAS_WEEKDAY_MORNING.items():
        route = 'CS_CAS' if direction.startswith('Cais') else 'CAS_CS'
        for clock in times:
            trains.append({
                'train_id': f'CP_BOARD_{service_date:%Y%m%d}_{route}_{clock.replace(":", "")}',
                'train_trip_id': f'CP_TIMETABLE_{service_date:%Y%m%d}_{route}_{clock.replace(":", "")}',
                'origin_direction': direction,
                'station_id': 'OEIRAS',
                'scheduled_arrival': dt_for(service_date,clock).isoformat(timespec='seconds'),
                'expected_arrival': dt_for(service_date,clock).isoformat(timespec='seconds'),
                'delay_minutes': 0,
                'status': 'scheduled',
                'train_number_verified': False,
                'source': 'CP_PUBLISHED_WEEKDAY_TIMETABLE',
            })
    return sorted(trains,key=lambda x:x['scheduled_arrival'])


def open_table(z:zipfile.ZipFile, name:str):
    candidates = [p for p in z.namelist() if p.rsplit('/',1)[-1].lower()==name.lower()]
    if not candidates: return iter(())
    with z.open(candidates[0]) as binary:
        reader = csv.DictReader(io.TextIOWrapper(binary,encoding='utf-8-sig',newline=''))
        yield from reader


def active_services(z:zipfile.ZipFile, day:date) -> set[str]:
    iso=day.strftime('%Y%m%d')
    dow=['monday','tuesday','wednesday','thursday','friday','saturday','sunday'][day.weekday()]
    active=set()
    calendar_present=any(p.rsplit('/',1)[-1]=='calendar.txt' for p in z.namelist())
    if calendar_present:
        for row in open_table(z,'calendar.txt'):
            if row.get('start_date','')<=iso<=row.get('end_date','') and row.get(dow)=='1':
                active.add(row['service_id'])
    # GTFS allows a feed consisting solely of calendar_dates.txt.
    if not calendar_present:
        for row in open_table(z,'calendar_dates.txt'):
            if row.get('date')==iso and row.get('exception_type')=='1':active.add(row['service_id'])
        return active
    for row in open_table(z,'calendar_dates.txt'):
        if row.get('date')==iso:
            if row.get('exception_type')=='1': active.add(row['service_id'])
            if row.get('exception_type')=='2': active.discard(row['service_id'])
    return active


def origin_match(name:str)->bool:
    s=name.casefold()
    return 'oeiras' in s and any(t in s for t in ('estação','estacao','terminal'))


def dest_match(name:str)->bool:
    s=name.casefold()
    return ('cavaco silva' in s and '(ist)' in s) or ('taguspark' in s and 'núcleo central' in s)


def gtfs_buses(gtfs_zip: Path, service_date:date, min_clock='08:20',max_clock='10:00')->list[dict]:
    """Find actual planned trips that serve Oeiras station THEN IST/Taguspark.

    Date-specific calendar (+ exceptions), actual stop sequence and direction are checked.
    Stop names are used only to DISCOVER candidate IDs; output uses official GTFS IDs.
    """
    with zipfile.ZipFile(gtfs_zip) as z:
        stops={r['stop_id']:r for r in open_table(z,'stops.txt')}
        starts={sid for sid,r in stops.items() if origin_match(r.get('stop_name',''))}
        ends={sid for sid,r in stops.items() if dest_match(r.get('stop_name',''))}
        if not starts: raise ValueError('No Oeiras railway-station bus stops found in GTFS; inspect stops.txt')
        if not ends: raise ValueError('No IST or Taguspark central stops found in GTFS; inspect stops.txt')
        route_names={r['route_id']:r.get('route_short_name',r['route_id']) for r in open_table(z,'routes.txt')}
        active=active_services(z,service_date)
        valid={r['trip_id']:(r['route_id'],r.get('trip_headsign',''),r.get('direction_id','0'))
               for r in open_table(z,'trips.txt') if r['service_id'] in active}
        # Read only station and destination stop times for active trips; avoid loading the entire file.
        candidate={}
        for r in open_table(z,'stop_times.txt'):
            trip=r['trip_id']; sid=r['stop_id']
            if trip not in valid or (sid not in starts and sid not in ends): continue
            candidate.setdefault(trip,[]).append({
                'stop_id':sid,'sequence':int(r['stop_sequence']),
                'arrival_time':r.get('arrival_time') or r.get('departure_time'),
                'departure_time':r.get('departure_time') or r.get('arrival_time'),
            })
        rows=[]
        low=dt_for(service_date,min_clock)
        high=dt_for(service_date,max_clock)
        for trip,times in candidate.items():
            origins=sorted((r for r in times if r['stop_id'] in starts),key=lambda a:a['sequence'])
            dests=sorted((r for r in times if r['stop_id'] in ends),key=lambda a:a['sequence'])
            for o in origins:
                # Prefer the actual IST stop; only fall back to Taguspark Núcleo Central.
                after=[d for d in dests if d['sequence']>o['sequence']]
                ist=[d for d in after if '(ist)' in stops[d['stop_id']]['stop_name'].casefold()]
                d=ist[0] if ist else (after[0] if after else None)
                if d is None:continue
                depart=dt_for(service_date,o['departure_time'])
                arrive=dt_for(service_date,d['arrival_time'])
                if not low<=depart<=high or arrive<depart:continue
                route_id,headsign,direction=valid[trip]
                orow,drow=stops[o['stop_id']],stops[d['stop_id']]
                rows.append({
                    'route_id':route_names.get(route_id,route_id),
                    'gtfs_route_id':route_id,'trip_id':trip,'direction_id':direction,
                    'headsign':headsign,
                    'origin_stop_id':o['stop_id'],'origin_stop_name':orow['stop_name'],
                    'destination_stop_id':d['stop_id'],'destination_stop_name':drow['stop_name'],
                    'origin_stop_sequence':o['sequence'],'destination_stop_sequence':d['sequence'],
                    'departure_time':depart.isoformat(timespec='seconds'),
                    'arrival_time':arrive.isoformat(timespec='seconds'),
                    'latitude':float(orow.get('stop_lat') or 0),'longitude':float(orow.get('stop_lon') or 0),
                    'source':'CARRIS_METROPOLITANA_GTFS_STATIC',
                })
                break
        return sorted(rows,key=lambda r:(r['departure_time'],r['route_id'],r['trip_id']))


def build_dataset(service_date:date, buses:list[dict]|None=None, *, filename:str='', source_sha256:str='')->dict:
    cp=cp_trains(service_date)
    data={
      'schema_version':1,'station_id':'OEIRAS','timezone':'Europe/Lisbon','service_date':service_date.isoformat(),
      'simulation_clock':dt_for(service_date,'08:30').isoformat(timespec='seconds'),
      'mode':'PUBLISHED_TIMETABLE_WITH_SIMULATED_DELAYS',
      'trains':cp,'buses':list(buses or []),
      'data_quality':{
        'cp':'PUBLISHED_CP_TIMETABLE_NOV_8_2026_WEEKDAY_SAMPLE_NOT_REALTIME',
        'bus':'OFFICIAL_STATIC_GTFS' if buses else ('GTFS_PROCESSED_ZERO_MATCHING_TRIPS' if filename else 'NOT_LOADED_NO_BUS_SCHEDULES'),
        'delays':'CONTROLLED_SYNTHETIC_ONLY',
        'vehicle_location':'NOT_MEASURED',
        'valid_for_public_holidays':False,
        'cp_train_ids':'LOCAL_KEYS_NOT_OFFICIAL_TRAIN_NUMBERS',
        'gtfs_filename':filename or None,'gtfs_sha256':source_sha256 or None,
      },
      'sources':{'cp':CP_REFERENCE,'bus':OFFICIAL_GTFS},
    }
    return data


def save_json(data, dest:Path):
    dest.parent.mkdir(parents=True,exist_ok=True)
    dest.write_text(json.dumps(data,ensure_ascii=False,indent=2)+'\n',encoding='utf-8')


def build_gtfs_scenario(data:dict, *, transfer_seconds:int=240)->dict|None:
    """Build a *simulation* controller fixture using GTFS planned times.
    Only first two matching buses are modelled in phase-11 engine, no invented alternative.
    """
    buses=data['buses']
    if len(buses)<2: return None
    date_=date.fromisoformat(data['service_date'])
    # Choose CP event from published morning times, then two trips after its time window.
    desired=dt_for(date_,'08:45')
    train=min(data['trains'],key=lambda t:abs((datetime.fromisoformat(t['scheduled_arrival'])-desired).total_seconds()))
    # Preserve the selected GTFS trip order. No fake journey with later departure.
    candidate_floor=dt_for(date_,'08:43')  # demo event time; exclude already departed services
    selected=[b for b in buses if datetime.fromisoformat(b['departure_time'])>=candidate_floor][:3]
    if len(selected)<2:return None
    cfg={
      'scenario_id':f'OEIRAS_OFFICIAL_GTFS_{date_:%Y%m%d}',
      'station_id':'OEIRAS','controller_id':'CONTROLLER',
      'train':{'train_id':train['train_id'],'trip_id':train['train_trip_id'],
               'event_id':'SIM_DELAY_GTFS_SCENARIO','scheduled_arrival':train['scheduled_arrival'],
               'updates':[{'timestamp':dt_for(date_,'08:44').isoformat(timespec='seconds'),
                           'eta':(datetime.fromisoformat(train['scheduled_arrival'])+timedelta(minutes=4)).isoformat(timespec='seconds')}]},
      'controller':{'listen_host':'127.0.0.1','listen_port':8765,'transfer_seconds':transfer_seconds,
                    'target_stop_ids':list(dict.fromkeys(b['origin_stop_id'] for b in selected)),
                    'buffer_seconds':0,'max_hold_seconds':180,'transferring_passengers':10,
                    'min_net_benefit_seconds':1,'max_status_age_seconds':300,'minimum_response_seconds':10},
      'rsus':[], 'obus':[],
      'scenario_metadata':{
        'display_name':f'Oeiras → IST (CP publicado + GTFS {date_}; atrasos sintéticos)',
        'status':'REAL_PLANNED_TIMETABLES_SIMULATED_DELAYS_AND_VEHICLES',
        'reference_date':date_.isoformat(),'reference_timezone':'Europe/Lisbon',
        'train_reference':CP_REFERENCE,'bus_reference':OFFICIAL_GTFS,
        'class_start':dt_for(date_,'09:30').isoformat(timespec='seconds'),
        'evaluation_now':dt_for(date_,'08:44').isoformat(timespec='seconds'),
        'notes':'Train times from CP published weekday table, bus trips/stop IDs from GTFS. Not realtime. Bus status, occupancy, road effects and delays are synthetic. The Phase 11 model analyzes only the first two GTFS services; do not generalize to all service options.'}
    }
    for i,b in enumerate(selected):
        r=f'RSU_{i+1}'; obu=f'OBU_{i+1}'
        cfg['rsus'].append({'rsu_id':r,'station_id':'OEIRAS','host':'127.0.0.1',
                            'port':8771+i,'served_stop_ids':[b['origin_stop_id']]})
        cfg['obus'].append({'obu_id':obu,'its_station_id':101+i,'rsu_id':r,
            'route_id':b['route_id'],'trip_id':b['trip_id'],'direction_id':str(b['direction_id']),
            'stop_id':b['origin_stop_id'],'stop_sequence':[b['origin_stop_id'],b['destination_stop_id']],
            'next_stop_index':0,'service_status':'AT_STOP','departure_time':b['departure_time'],
            'occupancy':10+i*5,'can_hold':True,'latitude':b['latitude'],'longitude':b['longitude'],
            'speed_mps':0,'heading_deg':0,'listen_host':'127.0.0.1','listen_port':8781+i,
            'destination_arrival_time':b['arrival_time'],'downstream_impact_passenger_seconds':0})
    return cfg


def main():
    p=argparse.ArgumentParser(description='Build shared Oeiras CP timetable and optional Carris static GTFS.')
    p.add_argument('--date',default='2026-12-02',help='Weekday service date YYYY-MM-DD, not holiday')
    p.add_argument('--gtfs',type=Path,help='Locally downloaded Carris GTFS ZIP')
    p.add_argument('--download',action='store_true',help='Download latest GTFS using your own network (not required)')
    p.add_argument('--output',type=Path,default=DATA)
    a=p.parse_args()
    day=date.fromisoformat(a.date)
    if day.weekday()>=5: p.error('Choose a weekday; no weekend CP reference included')
    import hashlib
    filename='';sha='';buses=[]
    if a.download:
        path=ROOT/'data'/'CM_GTFS_latest.zip';path.parent.mkdir(parents=True,exist_ok=True)
        try:
            with urllib.request.urlopen(OFFICIAL_GTFS,timeout=60) as response, path.open('wb') as f:
                while True:
                    chunk=response.read(1024*1024)
                    if not chunk:break
                    f.write(chunk)
        except Exception as exc:
            p.error(f'Could not download official GTFS: {exc}. Use --gtfs with a local ZIP instead.')
        a.gtfs=path
    if a.gtfs:
        if not zipfile.is_zipfile(a.gtfs):p.error(f'Not a ZIP: {a.gtfs}')
        buses=gtfs_buses(a.gtfs,day)
        filename=a.gtfs.name;sha=hashlib.sha256(a.gtfs.read_bytes()).hexdigest()
    dataset=build_dataset(day,buses,filename=filename,source_sha256=sha)
    save_json(dataset,a.output)
    scenario=build_gtfs_scenario(dataset)
    target=ROOT/'config'/'scenario_oeiras_gtfs.json'
    if scenario:
        save_json(scenario,target)
    elif target.exists():
        target.unlink()  # avoid mistaking stale scenario for new official GTFS
    print(json.dumps({'output':str(a.output),'cp_trains':len(dataset['trains']),
        'gtfs_bus_trips':len(buses),'gtfs_scenario_ready':bool(scenario),
        'note':'Only CP snapshot present until GTFS is provided; delays and bus occupancy simulated.'},ensure_ascii=False,indent=2))

if __name__=='__main__': main()
