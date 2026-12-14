"""Loopback: actual separate controller/RSUs/OBUs, live clock, OCR consensus rows."""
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
    processes=[]
    def start(*args):
        p=subprocess.Popen([sys.executable,'-u',*args],cwd=ROOT)
        processes.append(p)
    try:
        start('web_dashboard.py','--port','18080','--live','--external-obus','--remote-rsus')
        wait_until(lambda:network()['registered_buses']==0)
        for i in range(1,4):
            start('rsu_app.py','--rsu',f'RSU_{i}','--confirm-transfers','--scenario','config/infrastructure_oeiras.json')
            wait_until(lambda:listening(8770+i))
        for i in (1,2):
            start('physical_obu.py','--live','--obu',f'OBU_{i}','--peer-host','127.0.0.1',
                  '--dashboard-url',BASE,'--arrival-min','0','--depart-in-seconds',str(18 if i==1 else 27),'--motor','dry-run','--occupancy','10')
        wait_until(lambda:network()['external_obus_ready'])
        now=datetime.now().astimezone()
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
        result=observe('SUBU 18499','CAIS DO SODRÉ',0,-4)
        assert result['controller_processed'] and not result['hold_obu_id'],result
        assert set(result['rsu_confirmed'])=={'RSU_1','RSU_2','RSU_3'},result
        finish=time.monotonic()+36
        while time.monotonic()<finish:
            buses=network()['buses']
            if all(b['motion'].endswith('DRY_RUN_COMPLETE') for b in buses): break
            time.sleep(.25)
        else: raise AssertionError(buses)
        print('OCR, both RSU receipts and two timed one-shot dry-run departures: PASS')
    finally:
        for p in reversed(processes):p.terminate()
        for p in processes:p.wait(timeout=10)
if __name__=='__main__':main()
