"""Loopback: actual separate controller/RSUs/OBUs, live clock, OCR consensus rows."""
import argparse
from check_split_lab import wait_until, network, listening, BASE, ROOT
from painel_cam import LiveDenmSender, consensus, ocr_rows
from photo_to_mobilink import read_board
from PIL import Image, ImageDraw, ImageFont
import tempfile
from datetime import datetime,timedelta
from types import SimpleNamespace
import subprocess,sys,time,json
from urllib.request import urlopen

def main():
    parser=argparse.ArgumentParser()
    parser.add_argument('--panel-speed',choices=('1','3'),default='1')
    parser.add_argument('--delay',type=int,choices=(0,4,7))
    parser.add_argument('--dual-track',action='store_true')
    parser.add_argument('--run-routes',action='store_true',
                        help='Wait for both complete dry-run routes after a single stale +4 OCR observation')
    args=parser.parse_args()
    if args.dual_track and args.delay is None:
        parser.error('--dual-track requires an explicit --delay scenario')
    if args.run_routes and not (args.dual_track and args.delay==4 and args.panel_speed=='3'):
        parser.error('--run-routes requires --dual-track --delay 4 --panel-speed 3')
    speed=args.panel_speed
    processes=[]
    def start(*args):
        p=subprocess.Popen([sys.executable,'-u',*args],cwd=ROOT)
        processes.append(p)
    try:
        start('web_dashboard.py','--port','18080','--live','--external-obus','--remote-rsus','--panel-speed',speed,*(['--dual-track'] if args.dual_track else []),
              *(['--first-departure-in','300'] if args.run_routes else []))
        wait_until(lambda:network()['registered_buses']==0)
        for i in range(1,4):
            start('rsu_app.py','--rsu',f'RSU_{i}','--confirm-transfers','--scenario','config/infrastructure_oeiras.json')
            wait_until(lambda:listening(8770+i))
        for i in (1,2):
            timing=['--arrival-min','0','--shared-schedule'] if args.delay is not None else [
                '--arrival-min',str(4 if i==1 else 9)]
            start('physical_obu.py','--live','--obu',f'OBU_{i}','--peer-host','127.0.0.1',
                  '--dashboard-url',BASE,*timing,'--occupancy','10',
                  *(['--lane',str(i),'--route','--motor','dry-run','--p5-m','2.7','--p5-dwell','2','--dr-speed','1'] if args.dual_track else []))
        wait_until(lambda:network()['external_obus_ready'])
        now=datetime.fromisoformat(network()['simulation_clock'])
        at=lambda m:(now+timedelta(minutes=m)).strftime('%H:%M')
        sender=LiveDenmSender(SimpleNamespace(dashboard_url=BASE,station_id='OEIRAS',min_votes=2))
        def observe(label,origin,delay,scheduled=1):
            im=Image.new('RGB',(1740,800),'#0c0b27')
            draw=ImageDraw.Draw(im)
            fonts=['/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf','C:/Windows/Fonts/arialbd.ttf','DejaVuSans-Bold.ttf']
            def font(size):
                for f in fonts:
                    try:return ImageFont.truetype(f,size)
                    except OSError:pass
                raise RuntimeError('Install DejaVu Sans or Arial Bold')
            draw.text((38,60),'OEIRAS     CHEGADAS / ARRIVALS',font=font(54),fill='white')
            columns=(38,300,895,1030,1290)
            for x,t in zip(columns,('HORA','ORIGEM','LN','COMBOIO','OBSERVAÇÕES')):
                draw.text((x,232),t,font=font(32),fill='white')
            for x,t in zip(columns,(at(scheduled),origin,'1',label,'NOVA HORA: '+at(scheduled+delay) if delay else 'HORÁRIO CP')):
                draw.text((x,360),t,font=font(32),fill='white')
            with tempfile.TemporaryDirectory() as tmp:
                from pathlib import Path
                file=Path(tmp)/'board.png'; im.save(file)
                frames=[ocr_rows(read_board(file)) for _ in range(2)]
            row,=consensus(frames,2)
            assert row['train']==label and row['scheduled']==at(scheduled),row
            return sender.maybe_send(row,'arrivals')
        if args.delay is not None:
            with urlopen(BASE+'/api/obu/clock') as r: clock=json.load(r)
            first=datetime.fromisoformat(clock['departures']['OBU_1'])
            now=first-timedelta(minutes=5)  # T on the board, not the capture timestamp
            assert not now.second and not now.microsecond and now>datetime.fromisoformat(clock['now'])
            assert datetime.fromisoformat(clock['departures']['OBU_2'])==now+timedelta(minutes=10)
            assert clock['panel_speed']==int(speed)
            if args.dual_track:
                assert clock['dual_track'] and clock['lanes']=={'OBU_1':1,'OBU_2':2}
            with urlopen(BASE+'/painel/') as r: assert b'data-controller="live"' in r.read()
            with urlopen(BASE+'/api/shared-schedule') as r: assert not json.load(r)['trains']
            result=observe('SUBU 19000','CAIS DO SODRÉ',args.delay,0)
            assert result['controller_processed'] and set(result['rsu_confirmed'])=={'RSU_1','RSU_2','RSU_3'},result
            assert datetime.fromisoformat(result['eta'])==now+timedelta(minutes=args.delay)
            assert result['hold_obu_id']==('OBU_1' if args.delay==4 else None),result
            buses={b['obu_id']:b for b in network()['buses']}
            for key,planned in clock['departures'].items():
                if args.dual_track:
                    assert buses[key]['track_lane'] == int(key[-1])
                assert buses[key]['departure']==planned
                extra=120 if args.delay==4 and key=='OBU_1' else 0
                assert datetime.fromisoformat(buses[key]['authorized_departure'])==datetime.fromisoformat(planned)+timedelta(seconds=extra)
            print(f'PASS {speed}x: delay={args.delay} min; fixed departures, OCR, RSU receipts and authorization')
            if args.run_routes:
                # Do not refresh the OCR observation. It must already be
                # older than the former 45-second gate at the train ETA.
                net=network()
                ev=next(e for e in net['ocr_evidence'] if e['event_id']==result['event_id'])
                assert (datetime.fromisoformat(ev['eta'])-datetime.fromisoformat(ev['observed_at'])).total_seconds()/3>45,ev
                authorized={key:datetime.fromisoformat(bus['authorized_departure']) for key,bus in buses.items()}
                deadline=time.monotonic()+max(0,(max(authorized.values())-datetime.fromisoformat(net['simulation_clock'])).total_seconds()/3)+35
                seen=set()
                while time.monotonic()<deadline:
                    net=network()
                    pc=datetime.fromisoformat(net['simulation_clock'])
                    for bus in net['buses']:
                        key=bus['obu_id']
                        motion=bus['motion']
                        phase=(bus.get('tracking') or {}).get('phase')
                        assert 'BLOCKED' not in motion and (not phase or not phase.startswith('ROUTE_') or phase=='ROUTE_CUTOFF'),bus
                        if phase in ('TO_P5','AT_P5','TO_END','ROUTE_CUTOFF'):
                            assert pc>=authorized[key],(key,pc,authorized[key])
                            if key not in seen:
                                assert (pc-authorized[key]).total_seconds()/3 < 8,(key,pc,authorized[key])
                                seen.add(key)
                        if key=='OBU_1' and key in seen:
                            assert (pc-datetime.fromisoformat(ev['observed_at'])).total_seconds()/3>45
                    if all((b.get('tracking') or {}).get('phase')=='ROUTE_CUTOFF' for b in net['buses']):
                        assert seen=={'OBU_1','OBU_2'},seen
                        assert all(b['rsu_id']=='RSU_3' for b in net['buses']),net['buses']
                        print('PASS 3x: stale OCR before ETA, confirmed +4 HOLD deadline, both complete dry-run routes')
                        break
                    time.sleep(.35)
                else:
                    raise AssertionError(('Dual route completion timed out',net['buses']))
            return
        result=observe('SUBU 18499','CAIS DO SODRÉ',0)
        assert result['controller_processed'] and not result['hold_obu_id'],result
        result=observe('SUBU 18499','CAIS DO SODRÉ',3)
        assert set(result['rsu_confirmed'])=={'RSU_1','RSU_2','RSU_3'},result
        assert result['hold_obu_id']=='OBU_1',result
        result=observe('SUBU 18499','CAIS DO SODRÉ',0)
        wait_until(lambda:any(h['state']=='CANCELLED' for h in network()['holds']))
        second=observe('IC 599','FARO',0,8)
        assert second['controller_processed'],second
        with urlopen(BASE+'/api/shared-schedule') as r: schedule=json.load(r)
        assert {t['train_label'] for t in schedule['trains']}=={'IC 599','SUBU 18499'}
        assert schedule['mode']=='LIVE_OCR'
        print('Dynamic train identities, current clock, remote receipts, HOLD and cancellation: PASS')
    finally:
        for p in reversed(processes):p.terminate()
        for p in processes:p.wait(timeout=10)
if __name__=='__main__':main()
