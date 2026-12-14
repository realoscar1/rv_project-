"""One straight trip using only local monotonic time and PWM calibration."""
import json
import math
import statistics
import threading
import time

END = 5.4


def number(value, low, high):
    if type(value) not in (int, float) or not math.isfinite(value) or not low <= value <= high:
        raise ValueError(f"Expected a finite value between {low} and {high}")
    return value


def load_profile(path, car, duty):
    """Read three independent runs, in metres and seconds, for one PWM."""
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, dict):
        raise ValueError("Expected a calibration object")
    # Also accept profiles saved by the previous dashboard.
    if car in data:
        data = data[car]
    elif data.get("obu") != car:
        raise ValueError("Wrong OBU calibration")
    if not isinstance(data, dict) or data.get("duty") != duty or type(data.get("duty")) is not int:
        raise ValueError("Calibration PWM mismatch")
    runs = data.get("runs")
    if not isinstance(runs, list) or len(runs) != 3:
        raise ValueError("Three calibration runs required")
    speeds, coasts = [], []
    for row in runs:
        if not isinstance(row, dict):
            raise ValueError("Invalid run")
        distance = number(row.get("distance"), .1, END)
        seconds = number(row.get("seconds"), .05, 120)
        speeds.append(number(distance / seconds, .05, 1.5))
        coasts.append(number(row.get("coast"), 0, 1.5))
    if max(speeds) > 1.35 * min(speeds):
        raise ValueError("Inconsistent calibration speeds")
    return statistics.median(speeds), max(speeds), max(coasts)


class DeadReckoning:
    def __init__(self, car, duty, motor, *, p5, dwell, simulated_speed=None,
                 profile=None, clock=time.monotonic):
        self.car, self.duty, self.motor = car, duty, motor
        self.clock = clock
        self.p5 = number(p5, .2, END - .2)
        self.dwell = number(dwell, 1, 120)
        if (profile is None) == (simulated_speed is None):
            raise ValueError("Choose either measured profile or simulated speed")
        if profile is not None:
            self.speed, self.vmax, self.coast = load_profile(profile, car, duty)
            # Reserve for loop latency and errors. Budget each motor cut separately.
            self.margin = .08 + .30 * self.vmax
            if min(self.p5, END-self.p5) <= self.margin+self.coast+.1:
                raise ValueError("Insufficient stopping distance")
            self.source = "DR_CALIBRATED"
        else:
            self.speed = self.vmax = number(simulated_speed, .05, 1.5)
            self.coast = self.margin = 0.
            self.source = "DR_SIM"
        self.s = self.upper = self.velocity = 0.
        self.state = "AT_P4"
        self.lock = threading.RLock()
        self.stopped = threading.Event()
        self.started = False
        self.network_deadline = 0.
        self.second_leg = False

    def report(self):
        with self.lock:
            eta = None
            if self.state == "TO_P5":
                eta = round(max(0., self.p5-self.margin-self.coast-self.upper)/self.vmax, 2)
            elif self.state == "AT_P5":
                eta = 0.
            return dict(position_m=round(self.s, 3), speed_mps=self.velocity, eta_p5_s=eta,
                        phase=self.state, source=self.source, p5_m=self.p5)

    def heartbeat(self):
        with self.lock:
            now = self.clock()
            if self.started and now > self.network_deadline:
                self.stop("LINK")
            else:
                self.network_deadline = now + 2

    def stop(self, reason="ABORT"):
        with self.lock:
            if self.stopped.is_set():
                return
            self.stopped.set()
            self.velocity = 0.
            self.state = "ROUTE_" + reason
            self.motor.stop()

    def start(self):
        with self.lock:
            if self.started or self.stopped.is_set():
                return self.state
            self.started = True
            try:
                self.last = self.clock()
                self.network_deadline = self.last + 2
                self.state = "TO_P5"
                self.velocity = self.speed
                self.motor.forward(self.duty)
                threading.Thread(target=self.watchdog, daemon=True).start()
                self.worker = threading.Thread(target=self.monitor, daemon=True)
                self.worker.start()
            except Exception:
                self.stop("START_FAILED")
            return self.state

    def step(self, now):
        if self.stopped.is_set():
            return
        dt = now - self.last
        if now > self.network_deadline or not 0 <= dt <= .30:
            self.stop("TIMEOUT")
            return
        self.last = now
        if self.state == "AT_P5":
            if now >= self.resume:
                self.second_leg = True
                self.state = "TO_END"
                self.velocity = self.speed
                self.motor.forward(self.duty)
            return
        target = END if self.second_leg else self.p5
        self.s = min(target, self.s + self.velocity * dt)
        self.upper += self.vmax * dt
        if self.upper + self.coast + self.margin >= target:
            # Account for roll-out once, then freeze throughout the dwell.
            self.s = min(target, self.s + self.coast)
            self.upper = min(target, self.upper + self.coast)
            if self.second_leg:
                self.stop("CUTOFF")
            else:
                self.motor.stop()
                self.velocity = 0.
                self.state = "AT_P5"
                self.resume = now + self.dwell

    def watchdog(self):
        while not self.stopped.wait(.015):
            with self.lock:
                now = self.clock()
                if now > self.network_deadline or now-self.last > .30:
                    self.stop("WATCHDOG")
                    return

    def monitor(self):
        try:
            while not self.stopped.wait(.02):
                with self.lock:
                    self.step(self.clock())
        except Exception:
            self.stop("ERROR")
