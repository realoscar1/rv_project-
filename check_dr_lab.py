"""Loopback, two complete DR routes, shared departures and a peer outage. No GPIO."""
from datetime import datetime, timedelta
import subprocess
import sys
import time

from check_external_obus import BASE, get, wait_for


def main():
    processes = []

    def launch(*args):
        child = subprocess.Popen([sys.executable, "-u", *args])
        processes.append(child)
        return child

    def snapshot():
        return get("/api/rail/network")["network"]

    try:
        launch("web_dashboard.py", "--port", "18080", "--external-obus", "--live",
               "--first-departure-in", "16", "--interval", "3")
        wait_for(lambda: get("/api/obu/clock")["ok"])
        times = get("/api/obu/clock")["departures"]
        assert (datetime.fromisoformat(times["OBU_2"])-datetime.fromisoformat(times["OBU_1"])).total_seconds() == 3
        for i in (1, 2):
            peer = launch("physical_obu.py", "--live", "--obu", f"OBU_{i}", "--arrival-min", "0",
                          "--shared-schedule", "--dashboard-url", BASE, "--peer-host", "127.0.0.1",
                          "--route", "--motor", "dry-run", "--p5-m", "2.7", "--p5-dwell", "2",
                          "--dr-speed", "1")
        wait_for(lambda: snapshot()["external_obus_ready"])
        now = datetime.now().astimezone()
        hhmm = (now-timedelta(minutes=4)).strftime("%H:%M")
        observation = dict(kind="arrival_board_consensus", confirmed=True, station_id="OEIRAS",
                           view="arrivals", state_votes=2, train_label="TEST", origin="LISBOA",
                           scheduled_hhmm=hhmm, eta_hhmm=hhmm, status="scheduled", observed_at=now.isoformat())
        assert get("/api/rail/live-observation", observation)["delivery"]["controller_processed"]
        seen = {"OBU_1": set(), "OBU_2": set()}
        deadline = time.monotonic()+35
        while time.monotonic() < deadline:
            buses = snapshot()["buses"]
            for bus in buses:
                seen[bus["obu_id"]].add(bus["tracking"]["phase"])
            if all("ROUTE_CUTOFF" in phases for phases in seen.values()):
                break
            time.sleep(.15)
        assert all({"AT_P4","TO_P5","AT_P5","TO_END","ROUTE_CUTOFF"} <= phases
                   for phases in seen.values()), seen
        assert all(bus["rsu_id"] == "RSU_3" for bus in buses)
        peer.terminate()
        peer.wait(timeout=4)
        wait_for(lambda: not snapshot()["external_obus_ready"])
        wait_for(lambda: not snapshot()["buses"][1]["registered"])
        print("Shared departures, two stops, RSU handover and link loss PASS")
    finally:
        for child in reversed(processes):
            child.terminate()
            child.wait(timeout=5)


if __name__ == "__main__":
    main()
