"""End-to-end HTTP smoke for V6 integration; runs only on localhost."""
from __future__ import annotations
import json, socket, subprocess, sys, time
from urllib.request import Request, urlopen
from urllib.error import HTTPError
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def get(url):
    with urlopen(url,timeout=5) as r:
        ct=r.headers.get('Content-Type','')
        return json.loads(r.read()) if 'json' in ct else r.read().decode('utf-8')

def main():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0));port=s.getsockname()[1]
    server=subprocess.Popen([sys.executable,'web_dashboard.py','--port',str(port)],cwd=ROOT,
                            stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
    try:
        base=f'http://127.0.0.1:{port}'
        for _ in range(90):
            try:
                if get(base+'/api/health')['ok']:break
            except Exception:time.sleep(.1)
        else:raise RuntimeError('Backend did not start; stderr: '+str(server.poll()))
        shared=get(base+'/api/shared-schedule')
        assert len(shared['trains'])==20,shared
        assert shared['buses']==[],shared
        assert shared['data_quality']['bus']=='NOT_LOADED_NO_BUS_SCHEDULES'
        panel=get(base+'/painel-v6/?mobilink=1')
        assert 'MobiLink' in panel or 'mobilink' in panel
        assert 'mobilink-controls' in panel
        js=get(base+'/painel-v6/bridge_panel.js')
        assert '/api/shared-schedule' in js
        tid=next(t['train_id'] for t in shared['trains'] if '0845' in t['train_id'] and 'CS_CAS' in t['train_id'])
        msg=json.dumps({'train_id':tid,'delay_minutes':5}).encode()
        req=Request(base+'/api/rail/delay',msg,{'Content-Type':'application/json'},method='POST')
        with urlopen(req,timeout=5) as r: updated=json.load(r)
        assert updated['ok'] and updated['train']['delay_minutes']==5
        shared2=get(base+'/api/shared-schedule')
        t=next(t for t in shared2['trains'] if t['train_id']==tid)
        assert t['expected_arrival'].endswith('08:50:00+00:00'),t
        event=get(base+'/api/rail/event?train_id='+tid)
        assert event['message']['type']=='DENM'
        assert event['message']['payload']['eta']==t['expected_arrival']
        assert event['message']['payload']['delay_seconds']==300
        assert event['sent_to_controller']
        assert updated['delivery']['controller_processed']
        assert updated['delivery']['rsu_confirmed']
        assert updated['delivery']['hold_approved_by_simulated_operator']
        assert all(x['id']!='official' for x in get(base+'/api/scenarios')['scenarios'])
        try: get(base+'/painel-v6/../../protocol.py')
        except HTTPError as e:assert e.code==404
        else:raise AssertionError('Unexpected path traversal')
        print('HYBRID WEB SMOKE OK: shared schedule, V6 -> TCP controller -> RSUs -> OBU, profile guard')
    finally:
        server.terminate()
        try:server.wait(timeout=3)
        except subprocess.TimeoutExpired:server.kill()

if __name__=='__main__': main()
