"""HTTP end-to-end test of the integrated lab UI, OCR and OBU motor guard."""
import json
from pathlib import Path
import socket
import subprocess
import sys
import time
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from hardware.vehicle_adapter import DryRunMotor, run_pulse

ROOT=Path(__file__).resolve().parent
TRAIN='CP_BOARD_20261202_CS_CAS_0845'


def get(url):
    with urlopen(url,timeout=10) as r:
        return json.load(r)


def post(url,data):
    with urlopen(Request(url,json.dumps(data).encode(),{'Content-Type':'application/json'},
                         method='POST'),timeout=15) as r:
        return json.load(r)


def main():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0))
        port=sock.getsockname()[1]
    log=ROOT/'verification'/'lab_integration.log'
    log.parent.mkdir(exist_ok=True)
    with log.open('w',encoding='utf-8') as out:
        proc=subprocess.Popen([sys.executable,'-u','web_dashboard.py','--port',str(port)],
                              cwd=ROOT,stdout=out,stderr=subprocess.STDOUT)
        base=f'http://127.0.0.1:{port}'
        try:
            for _ in range(100):
                try:
                    get(base+'/api/health')
                    break
                except OSError:
                    time.sleep(.1)
            else:
                raise AssertionError('Server failed to start: '+log.read_text())
            with urlopen(base+'/lab/',timeout=5) as r:
                assert 'Lab Operations Center' in r.read().decode()
            status=get(base+'/api/lab/status?elapsed_s=5')
            assert len(status['tracking']['buses'])==2
            assert len(status['tracking']['road']['rsus'])==3
            data={'kind':'arrival_eta_cell','confirmed':True,'station_id':'OEIRAS',
                  'train_id':TRAIN,'eta_hhmm':'08:50',
                  'observed_at':'2026-12-02T08:48:00+00:00'}
            try:
                post(base+'/api/rail/observation',{**data,'kind':'departures_board'})
            except HTTPError as exc:
                assert exc.code==400
            else:
                raise AssertionError('Departure board accepted as arrival')
            result=post(base+'/api/rail/observation',data)
            assert result['delivery']['controller_processed'],result
            assert result['delivery']['hold_approved_by_simulated_operator'],result
            assert result['train']['observation_source']=='OCR_ARRIVAL_CELL_CONFIRMED_LAB'
            preview=get(base+'/api/rail/event?train_id='+TRAIN)
            assert preview['message']['payload']['observation_source']=='OCR_ARRIVAL_CELL_CONFIRMED_LAB'
            motor=DryRunMotor()
            assert run_pulse(motor,lambda:get(base+'/api/rail/network')['network'],'OBU_1')=='HOLD_ACTIVE_NO_MOTION'
            assert not any(c[0]=='f' for c in motor.commands)
            clear=post(base+'/api/rail/delay',{'train_id':TRAIN,'delay_minutes':0})
            assert clear['delivery']['cancel_requests'][0]['status']=='CANCELLED_CONFIRMED'
            state=get(base+'/api/lab/status')
            assert state['tracking']['buses'][0]['tcp_state']['hold_state']=='NONE'
            print('LAB INTEGRATION HTTP + OCR VALIDATION + TCP HOLD + DRY-RUN GUARD OK')
        finally:
            proc.terminate()
            try:
                proc.wait(timeout=3)
            except subprocess.TimeoutExpired:
                proc.kill()


if __name__=='__main__':
    main()
