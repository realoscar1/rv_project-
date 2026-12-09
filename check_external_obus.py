"""End-to-end external OBU process test. Loopback emulates the private links."""
import json
from pathlib import Path
import subprocess
import sys
import time
from urllib.request import Request,urlopen

ROOT=Path(__file__).resolve().parent
BASE="http://127.0.0.1:18080"
TRAIN="CP_BOARD_20261202_CS_CAS_0845"

def get(path,data=None):
    req=Request(BASE+path, data=json.dumps(data).encode() if data is not None else None,
                headers={"Content-Type":"application/json"})
    with urlopen(req,timeout=10) as r: return json.load(r)

def wait_for(fn):
    for _ in range(120):
        try:
            value=fn()
            if value: return value
        except OSError: pass
        time.sleep(.1)
    raise AssertionError("Timed out")

def main():
    processes=[]
    try:
        processes.append(subprocess.Popen([sys.executable,"-u","web_dashboard.py","--port","18080","--external-obus"],cwd=ROOT))
        wait_for(lambda:get("/api/obu/clock")["ok"])
        assert get("/api/rail/network")["network"]["registered_buses"]==0
        for key in ("OBU_1","OBU_2"):
            processes.append(subprocess.Popen([sys.executable,"-u","physical_obu.py","--obu",key,
                         "--peer-host","127.0.0.1","--dashboard-url",BASE],cwd=ROOT))
        wait_for(lambda:get("/api/rail/network")["network"]["external_obus_ready"])
        before=get("/api/rail/network")["network"]
        assert before["registered_buses"]==2
        assert [x["peer_observations"][0]["obu_id"] for x in before["buses"]]==["OBU_2","OBU_1"]
        result=get("/api/rail/delay",{"train_id":TRAIN,"delay_minutes":5})
        assert result["delivery"]["hold_obu_id"]=="OBU_1",result
        assert result["delivery"]["hold_approved_by_simulated_operator"],result
        clear=get("/api/rail/delay",{"train_id":TRAIN,"delay_minutes":0})
        assert clear["delivery"]["cancel_requests"][0]["status"]=="CANCELLED_CONFIRMED",clear
        print("EXTERNAL OBU PROCESSES + V2V + RSU + CONTROLLER + HOLD CANCEL OK",flush=True)
    finally:
        for p in reversed(processes): p.terminate()
        for p in reversed(processes):
            try: p.wait(timeout=5)
            except subprocess.TimeoutExpired: p.kill()

if __name__=="__main__": main()
