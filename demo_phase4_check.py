"""One-command local Phase 4 smoke test: independent TCP processes, simulation only.
Runs in loopback on ports from the scenario. Not required to run project normally.
"""
from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path

ROOT=Path(__file__).resolve().parent
LOGS=ROOT/'demo_logs'
LOGS.mkdir(exist_ok=True)
COMMANDS={
    'rsu1':['rsu_app.py','--rsu','RSU_1','--max-messages','4'],
    'rsu2':['rsu_app.py','--rsu','RSU_2','--max-messages','4'],
    'rsu3':['rsu_app.py','--rsu','RSU_3','--max-messages','2'],
    'controller':['controller.py','--max-events','2'],
}


def main():
    jobs=[]; streams=[]
    try:
        for name,args in COMMANDS.items():
            f=(LOGS/f'{name}.log').open('w',encoding='utf-8')
            streams.append(f)
            proc=subprocess.Popen([sys.executable,*args],cwd=ROOT,stdout=f,stderr=subprocess.STDOUT)
            jobs.append((name,proc))
        time.sleep(.55)
        for name in ('OBU_1','OBU_2','OBU_3'):
            subprocess.run([sys.executable,'demo_obu_sender.py','--obu',name],cwd=ROOT,
                           check=True,timeout=6,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        subprocess.run([sys.executable,'train_sim.py','--transport','tcp','--interval','0.1'],
                       cwd=ROOT,check=True,timeout=6,stdout=subprocess.PIPE,stderr=subprocess.PIPE,text=True)
        for name,proc in jobs:
            proc.wait(timeout=6)
            if proc.returncode:
                raise RuntimeError(f'{name} exited with {proc.returncode}')
        for f in streams: f.flush()
        controller_log=(LOGS/'controller.log').read_text()
        assert 'BUS_STATUS_RECORDED' in controller_log
        assert 'STOP_NOT_RELEVANT' in controller_log
        assert controller_log.count('SENT_NOT_ACKNOWLEDGED') >= 2
        assert 'RSU_3' not in '\n'.join(line for line in controller_log.splitlines()
                                          if 'DENM' in line and 'RSUs:' in line)
        print('PASS: independent TCP processes; OBU_1/2 registered; OBU_3 excluded; 2 DENMs routed.')
        print('Logs:',LOGS)
    finally:
        for name,proc in jobs:
            if proc.poll() is None:
                proc.terminate()
                try: proc.wait(timeout=2)
                except subprocess.TimeoutExpired: proc.kill()
        for f in streams: f.close()


if __name__ == '__main__':
    main()
