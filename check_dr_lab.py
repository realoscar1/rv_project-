"""Loopback, two complete DR routes, shared departures and a peer outage. No GPIO."""
from datetime import datetime, timedelta
import subprocess
import sys
import time
import argparse

from check_external_obus import BASE, get, wait_for


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--panel-speed", type=int, choices=(1,3), default=1)
    parser.add_argument("--dual-track", action="store_true")
    args = parser.parse_args()
    rate = args.panel_speed
    processes = []

    def launch(*args):
        child = subprocess.Popen([sys.executable, "-u", *args])
        processes.append(child)
        return child

    def snapshot():
        return get("/api/rail/network")["network"]

    try:
        launch("web_dashboard.py", "--port", "18080", "--external-obus", "--live",
               "--panel-speed", str(rate), "--first-departure-in", str(16*rate), "--interval", str(3*rate),
               *(["--dual-track"] if args.dual_track else []))
        wait_for(lambda: get("/api/obu/clock")["ok"])
        start = time.monotonic()
        times = get("/api/obu/clock")["departures"]
        assert (datetime.fromisoformat(times["OBU_2"])-datetime.fromisoformat(times["OBU_1"])).total_seconds() == 3*rate
        for i in (1, 2):
            peer = launch("physical_obu.py", "--live", "--obu", f"OBU_{i}", "--arrival-min", "0",
                          "--shared-schedule", "--dashboard-url", BASE, "--peer-host", "127.0.0.1",
                          "--route", "--motor", "dry-run", "--p5-m", "2.7", "--p5-dwell", "2",
                          "--dr-speed", "1", *(["--lane", str(i)] if args.dual_track else []))
        wait_for(lambda: snapshot()["external_obus_ready"])
        now = datetime.now().astimezone()
        # In two-lane mode, both buses must leave even before this train arrives.
        hhmm = (now+timedelta(minutes=4 if args.dual_track else -4)).strftime("%H:%M")
        observation = dict(kind="arrival_board_consensus", confirmed=True, station_id="OEIRAS",
                           view="arrivals", state_votes=2, train_label="TEST", origin="LISBOA",
                           scheduled_hhmm=hhmm, eta_hhmm=hhmm, status="scheduled", observed_at=now.isoformat())
        assert get("/api/rail/live-observation", observation)["delivery"]["controller_processed"]
        seen = {"OBU_1": set(), "OBU_2": set()}
        dwell = {}
        overlap = False
        deadline = time.monotonic()+35
        while time.monotonic() < deadline:
            buses = snapshot()["buses"]
            if args.dual_track:
                assert [b["track_lane"] for b in buses] == [1, 2]
                overlap |= all(b["tracking"]["phase"] in ("TO_P5", "TO_END") for b in buses)
            for bus in buses:
                phase = bus["tracking"]["phase"]
                key = bus["obu_id"]
                if phase == "AT_P5":
                    dwell.setdefault(key, time.monotonic())
                if phase == "TO_END":
                    assert time.monotonic()-dwell[key] >= 1.25, "Dwell accelerated"
                if phase == "TO_P5" and key == "OBU_1" and phase not in seen[key]:
                    assert 14 < time.monotonic()-start < 19
                seen[key].add(phase)
            if all("ROUTE_CUTOFF" in phases for phases in seen.values()):
                break
            time.sleep(.15)
        assert all({"AT_P4","TO_P5","AT_P5","TO_END","ROUTE_CUTOFF"} <= phases
                   for phases in seen.values()), seen
        assert all(bus["rsu_id"] == "RSU_3" for bus in buses)
        if args.dual_track:
            assert overlap, "Both routes completed but no simultaneous movement was observed"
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
