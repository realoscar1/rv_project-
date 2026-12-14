"""Loopback rehearsal using synthetic OCR rows, a separate controller, three RSUs and two OBUs."""
from pathlib import Path
import socket
import subprocess
import sys
import time
from types import SimpleNamespace
from urllib.request import urlopen
import json

from painel_cam import DenmSender, consensus


ROOT = Path(__file__).resolve().parent
BASE = 'http://127.0.0.1:18080'
TRAIN = 'CP_BOARD_20261202_CS_CAS_0845'


def wait_until(read):
    for _ in range(100):
        try:
            if read():
                return
        except OSError:
            pass
        time.sleep(0.1)
    raise RuntimeError(f'Timed out waiting for {read}')


def listening(port):
    with socket.create_connection(('127.0.0.1', port), timeout=1):
        return True


def network():
    with urlopen(BASE + '/api/rail/network', timeout=2) as res:
        return json.load(res)['network']


def observe(sender, name):
    row = dict(train="SUBU", destination="CAIS DO SODRE", scheduled="08:45", platform="LC",
               status="scheduled" if name == "normal" else "revised_time",
               revised=None if name == "normal" else "08:50")
    agreed, = consensus([[row], [row]], 2)
    return sender.maybe_send(agreed, "arrivals")


def main():
    processes = []

    def start(*args):
        p = subprocess.Popen([sys.executable, '-u', *args], cwd=ROOT)
        processes.append(p)

    try:
        start('web_dashboard.py', '--port', '18080', '--remote-rsus', '--external-obus')
        wait_until(lambda: network()['registered_buses'] == 0)
        for i in range(1, 4):
            start('rsu_app.py', '--rsu', f'RSU_{i}', '--confirm-transfers',
                  '--scenario', 'config/scenario_oeiras_panel_tcp.json')
            wait_until(lambda: listening(8770 + i))
        for i in (1, 2):
            start('physical_obu.py', '--obu', f'OBU_{i}', '--peer-host', '127.0.0.1',
                  '--dashboard-url', BASE)
        wait_until(lambda: network()['external_obus_ready'])
        sender = DenmSender(SimpleNamespace(dashboard_url=BASE, train_id=TRAIN, trip_train='SUBU',
                            replay_observed_at='2026-12-02T08:44:00+00:00', min_votes=2))
        assert observe(sender, 'normal') is None
        receipt = observe(sender, 'atraso')
        assert set(receipt['rsu_confirmed']) == {'RSU_1', 'RSU_2'}, receipt
        assert receipt['hold_obu_id'] == 'OBU_1', receipt
        assert network()['buses'][0]['authorized_departure'].endswith('08:53:00+00:00')
        cleared = observe(sender, 'normal')
        assert cleared['cancel_requests'][0]['status'] == 'CANCELLED_CONFIRMED', cleared
        print('OCR, remote RSU receipts, OBU hold and cancellation: PASS')
    finally:
        for p in reversed(processes):
            p.terminate()
        for p in processes:
            p.wait(timeout=10)


if __name__ == '__main__':
    main()
