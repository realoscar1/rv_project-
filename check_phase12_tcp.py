"""Actual localhost TCP end-to-end smoke: V6 delay -> Controller -> RSU -> OBU."""
import json, socket, subprocess, sys, time
from urllib.request import Request,urlopen
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def get(url):
    with urlopen(url,timeout=10) as r: return json.load(r)

def post(url,data):
    with urlopen(Request(url,json.dumps(data).encode('utf-8'),{'Content-Type':'application/json'},method='POST'), timeout=15) as r:
        return json.load(r)

def check():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    log=ROOT/'verification'/'phase12_tcp_server.log'
    log.parent.mkdir(exist_ok=True)
    with log.open('w',encoding='utf-8') as out:
        server=subprocess.Popen([sys.executable,'-u','web_dashboard.py','--port',str(port)],cwd=ROOT,
                                stdout=out,stderr=subprocess.STDOUT)
        try:
            base=f'http://127.0.0.1:{port}'
            for _ in range(100):
                try:
                    if get(base+'/api/health')['ok']:break
                except Exception:time.sleep(.1)
            else:raise AssertionError('server not ready')
            initial=get(base+'/api/rail/network')['network']
            assert initial['registered_buses']>=2
            shared=get(base+'/api/shared-schedule')
            tid=next(x['train_id'] for x in shared['trains'] if x['train_id'].endswith('CS_CAS_0845'))
            result=post(base+'/api/rail/delay',{'train_id':tid,'delay_minutes':5})
            assert result['ok']
            assert result['delivery']['controller_processed']
            assert result['delivery']['rsu_confirmed']
            state=get(base+'/api/rail/network')['network']
            assert state['last_decision']['status']=='AUTO_HOLD_SENT',state['last_decision']
            assert any(x['state']=='ACTIVE' for x in state['holds']),state
            assert state['buses'][0]['authorized_departure'].endswith('08:53:00+00:00'),state['buses']
            preview=get(base+'/api/rail/event?train_id='+tid)
            assert preview['sent_to_controller']
            again=post(base+'/api/rail/delay',{'train_id':tid,'delay_minutes':5})
            assert again['delivery']['duplicate_skipped']
            cleared=post(base+'/api/rail/delay',{'train_id':tid,'delay_minutes':0})
            state2=get(base+'/api/rail/network')['network']
            assert any(h['state']=='CANCELLED' for h in state2['holds']),state2['holds']
            assert state2['buses'][0]['authorized_departure'].endswith('08:51:00+00:00')
            print('PHASE12 TCP END-TO-END OK')
        finally:
            server.terminate()
            try:server.wait(timeout=3)
            except subprocess.TimeoutExpired:server.kill()

if __name__=='__main__':check()
