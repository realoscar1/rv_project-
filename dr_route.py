"""One straight trip. P4 is the departure line. Distances are in metres."""
import threading
from route_drive import RouteDrive
from track_live import MARKS, number


class DeadReckoning(RouteDrive):
    """Integrate commanded motion. GPIO also requires the independent camera lease."""

    def __init__(self, *args, p5, dwell, simulated_speed=None, **kwargs):
        super().__init__(*args, **kwargs)
        self.p5 = number(p5, .2, MARKS[-1] - .2)
        self.dwell = number(dwell, 1, 120)
        self.speed = None if simulated_speed is None else number(simulated_speed, .05, 1.5)
        self.camera = simulated_speed is None
        self.s = 0.
        self.velocity = 0.
        self.state = 'AT_P4'
        self.network_deadline = 0
        self.second_leg = False

    def report(self):
        with self.lock:
            eta = None
            if self.state == 'TO_P5':
                eta = round(max(0., self.p5-self.margin-self.s)/self.speed, 2)
            elif self.state == 'AT_P5':
                eta = 0.
            return dict(position_m=round(self.s, 3), speed_mps=self.velocity, eta_p5_s=eta,
                        phase=self.state, source='DR_CAMERA' if self.camera else 'DR_SIM',
                        p5_m=self.p5)

    def heartbeat(self):
        with self.lock:
            now = self.clock()
            if self.started and now > self.network_deadline:
                self.stop('LINK')
            else:
                self.network_deadline = now + 2

    def stop(self, reason='ABORT'):
        with self.lock:
            self.velocity = 0.
            if not self.camera:
                self.position = self.s
            super().stop(reason)

    def start(self):
        with self.lock:
            if self.started or self.stopped.is_set():
                return self.state
            self.started = True
            try:
                begin = self.clock()
                self.margin = 0.
                if self.camera:
                    self.verify(self.read(), True)
                    if self.clock()-begin > .18:
                        raise ValueError('LATENCY')
                    self.margin = self.profile['margin']
                    self.speed = self.profile['speed']
                    if min(self.p5, MARKS[-1]-self.p5) <= self.margin+.1:
                        raise ValueError('STOP_SPACING')
                    self.end += self.dwell
                self.last = self.clock()
                self.network_deadline = self.last + 2
                self.lease = begin + .30
                self.state = 'TO_P5'
                self.velocity = self.speed
                self.motor.forward(self.duty)
                threading.Thread(target=self.watchdog, daemon=True).start()
                self.worker = threading.Thread(target=self.monitor, daemon=True)
                self.worker.start()
            except Exception:
                self.stop('START_FAILED')
            return self.state

    def step(self, now):
        if self.stopped.is_set():
            return
        if now > self.network_deadline or now < self.last or now-self.last > .30:
            self.stop('TIMEOUT')
            return
        self.s = min(MARKS[-1] if self.second_leg else self.p5, self.s + self.velocity * (now-self.last))
        self.last = now
        if self.state == 'AT_P5':
            if now >= self.resume:
                self.second_leg = True
                self.state = 'TO_END'
                self.velocity = self.speed
                self.progress_at = now
                self.motor.forward(self.duty)
            return
        target = MARKS[-1] if self.second_leg else self.p5
        if self.camera and abs(self.position-self.s) > self.margin+.10:
            self.stop('DRIFT')
            return
        if max(self.s, self.position or 0.) >= target-self.margin:
            if self.second_leg:
                self.stop('CUTOFF')
            else:
                self.motor.stop()
                self.velocity = 0.
                self.state = 'AT_P5'
                self.resume = now + self.dwell
                self.progress_at = now

    def monitor(self):
        try:
            while not self.stopped.wait(.04):
                start = self.clock()
                frame = self.read() if self.camera else None
                with self.lock:
                    if self.stopped.is_set():
                        return
                    now = self.clock()
                    if now-start > .18 or now > self.lease:
                        self.stop('LATENCY')
                        return
                    if self.camera:
                        if self.state == 'AT_P5':
                            self.progress_at = now
                        if self.verify(frame):
                            self.stop('CUTOFF')
                            return
                        if self.state == 'AT_P5':
                            if self.position > self.p5+.05:
                                self.stop('OVERSHOOT')
                                return
                            if now >= self.resume:
                                if self.position < self.p5-self.margin-.10 or frame['cars'][self.car]['speed'] is None or abs(frame['cars'][self.car]['speed']) > .10:
                                    self.stop('P5_UNCONFIRMED')
                                    return
                                self.s = self.position
                    self.step(now)
                    self.lease = start + .30
        except Exception:
            self.stop('LOST')
