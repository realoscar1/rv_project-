"""Optional LOCAL TCP loopback round-trip (RTT) timing for JSON protocol messages.

This is NOT V2X/ITS-G5, not an end-to-end controller->RSU->OBU measurement,
and not an estimate of network travel-time prediction accuracy.
"""
from __future__ import annotations
import argparse
import json
import socket
import statistics
import threading
import time
from pathlib import Path
from protocol import make_message, encode_message, decode_message

ROOT=Path(__file__).resolve().parent

def benchmark(count: int=100, output: Path | None=None) -> dict:
    if count<1 or count>10000: raise ValueError('count must be 1..10000')
    ready=threading.Event(); port_holder=[]
    def server():
        with socket.socket(socket.AF_INET,socket.SOCK_STREAM) as ss:
            ss.bind(('127.0.0.1',0));ss.listen(5);ss.settimeout(4)
            port_holder.append(ss.getsockname()[1]);ready.set()
            for _ in range(count):
                with ss.accept()[0] as c:
                    data=b''
                    while not data.endswith(b'\n'):
                        chunk=c.recv(65536)
                        if not chunk: raise RuntimeError('Truncated message')
                        data+=chunk
                    decode_message(data)
                    c.sendall(b'OK\n')
    thr=threading.Thread(target=server,daemon=True);thr.start()
    if not ready.wait(2):raise RuntimeError('Server failed to start')
    timings=[]
    for i in range(count):
        msg=make_message('DENM',sender_id='TRAIN_1',receiver_id='CONTROLLER',
            timestamp='2026-11-23T08:12:00+00:00', payload={
                'event_id':f'latency-{i}', 'train_trip_id':'CP_SIM_001', 'station_id':'OEIRAS',
                'eta':'2026-11-23T08:14:00+00:00','delay_seconds':240})
        start=time.perf_counter_ns()
        with socket.create_connection(('127.0.0.1',port_holder[0]),timeout=3) as sock:
            sock.sendall(encode_message(msg))
            data=b''
            while not data.endswith(b'\n'):
                data+=sock.recv(64)
        delta=(time.perf_counter_ns()-start)/1e6
        if data!=b'OK\n':raise RuntimeError('Invalid echo reply')
        timings.append(delta)
    thr.join(timeout=2)
    ordered=sorted(timings)
    result={'method':'localhost TCP message round-trip (encode/send/validate/ack)',
            'scope':'Synthetic JSON message over loopback; excludes multi-hop C-ITS path and radio',
            'samples':count,'median_ms':round(statistics.median(timings),3),
            'p95_ms':round(ordered[max(0, int(.95*(count-1)))],3),
            'mean_ms':round(statistics.mean(timings),3)}
    if output:
        output.mkdir(parents=True,exist_ok=True)
        (output/'latency_loopback.json').write_text(json.dumps(result,indent=2)+'\n',encoding='utf-8')
    return result

if __name__=='__main__':
    p=argparse.ArgumentParser();p.add_argument('--samples',type=int,default=100)
    p.add_argument('--output',type=Path,default=ROOT/'results');a=p.parse_args()
    print(json.dumps(benchmark(a.samples,a.output),indent=2))
