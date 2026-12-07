"""HTTP smoke test: dashboard Phase 11 uses real Python evaluation output."""
from __future__ import annotations
import json
import subprocess
import sys
import time
from pathlib import Path
from urllib.request import Request, urlopen
from urllib.error import URLError

root = Path(__file__).resolve().parent
process=subprocess.Popen([sys.executable,str(root/'web_dashboard.py'),'--port','18881'], cwd=root,
                         stdout=subprocess.DEVNULL,stderr=subprocess.PIPE)
base='http://127.0.0.1:18881'
try:
    for attempt in range(60):
        if process.poll() is not None:
            raise RuntimeError('web_dashboard.py exited prematurely')
        try:
            with urlopen(base+'/api/health',timeout=1) as h:
                assert json.load(h)['ok']
                break
        except (URLError,TimeoutError):time.sleep(.1)
    else:raise RuntimeError('Dashboard did not respond')
    with urlopen(base+'/',timeout=2) as f:
        page=f.read().decode('utf-8')
        assert 'perfStart' in page and 'Avaliar' in page and 'perfData' in page
    payload=json.dumps({'runs':100,'seed':47}).encode('utf-8')
    with urlopen(Request(base+'/api/evaluate',payload,headers={'Content-Type':'application/json'}),timeout=20) as f:
        data=json.load(f)
        assert data['ok'] and data['summary']['scenarios']==100
    with urlopen(base+'/api/evaluation?scenario=pilot',timeout=2) as f:
        existing=json.load(f)
        assert existing['summary']['source_status'].startswith('HISTORICAL')
        assert existing['summary']['seed'] == 42 or existing['summary']['seed']==47
    with urlopen(base+'/api/scenarios',timeout=2) as f:
        profiles=json.load(f)['scenarios']
        assert {x['id'] for x in profiles}=={'demo','pilot'}
    with urlopen(base+'/results/oeiras_pilot/evaluation_runs.csv',timeout=2) as f:
        csv=f.read().decode('utf-8')
        assert csv.count('\n')>=101
    with urlopen(base+'/results/evaluation_runs.csv',timeout=2) as f:
        csv=f.read().decode('utf-8')
        assert csv.count('\n')>=101
    payload=json.dumps({'runs':50,'seed':9,'scenario':'pilot'}).encode('utf8')
    with urlopen(Request(base+'/api/evaluate',payload,headers={'Content-Type':'application/json'}),timeout=20) as f:
        pilot=json.load(f)
        assert pilot['summary']['scenarios']==50 and pilot['summary']['source_status'].startswith('HISTORICAL')
    print('OEIRAS HTTP SMOKE TEST PASS: demo+pilot evaluation, metadata and CSV downloads',flush=True)
finally:
    process.terminate()
    try:process.wait(timeout=3)
    except subprocess.TimeoutExpired:process.kill()
