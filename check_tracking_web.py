"""HTTP smoke: tracking, calibration, actual TCP OBU state and invalid input."""
import socket, subprocess, sys, time, json
from urllib.request import urlopen
from urllib.error import HTTPError
from pathlib import Path
ROOT=Path(__file__).resolve().parent

def main():
    with socket.socket() as sock:
        sock.bind(('127.0.0.1',0));port=sock.getsockname()[1]
    p=subprocess.Popen([sys.executable,'-u','web_dashboard.py','--port',str(port)],cwd=ROOT,stdout=subprocess.DEVNULL,stderr=subprocess.STDOUT)
    base=f'http://127.0.0.1:{port}'
    try:
        for _ in range(100):
            try:
                with urlopen(base+'/api/health',timeout=1) as r:json.load(r)
                break
            except OSError:time.sleep(.1)
        else:raise AssertionError('server not ready')
        with urlopen(base+'/api/tracking?elapsed_s=5',timeout=5) as r:d=json.load(r)
        assert d['ok'] and len(d['buses'])==2
        assert [x['panel_index'] for x in d['road']['rsus']]==[3,6,9]
        assert all(b['tcp_state'] for b in d['buses'])
        for path in ('/tracking/','/calibration/'):
            with urlopen(base+path,timeout=5) as r:assert r.status==200
        try:urlopen(base+'/api/tracking?elapsed_s=nan',timeout=5)
        except HTTPError as e:assert e.code==400
        else:raise AssertionError('invalid time accepted')
        print('TRACKING WEB SMOKE OK')
    finally:
        p.terminate()
        try:p.wait(timeout=3)
        except subprocess.TimeoutExpired:p.kill()
if __name__=='__main__':main()
