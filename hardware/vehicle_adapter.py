"""Supervised, bounded traction test using the supplied lab GPIO pin map.

Dry-run is the default. The dashboard NEVER starts the physical motor.
A manual pulse checks the selected OBU's HOLD state and fails stopped on
loss of communication. It does not claim measured position or automatic resume.
"""
from __future__ import annotations

import argparse
import json
import math
import time
from urllib.request import urlopen
from hardware.lab_stack.in_vehicle_network import obu_hw_config as pins

OBU_IDS = ('OBU_1', 'OBU_2')
PWM_HZ = 100  # Matches the team source's open_vehicle() frequency.
MAX_DUTY = 30  # Provisional conservative cap; not a calibrated speed.
MAX_PULSE_S = 1.0


def hold_state(network, obu_id):
    if obu_id not in OBU_IDS or not isinstance(network, dict):
        raise ValueError('Invalid OBU or missing network')
    bus = next((b for b in network.get('buses', []) if b.get('obu_id') == obu_id), None)
    if not bus or bus.get('hold_state') not in ('ACTIVE', 'NONE'):
        raise ValueError('OBU state unavailable')
    return bus['hold_state']


class DryRunMotor:
    def __init__(self):
        self.commands = []

    def forward(self, duty):
        self.commands.append(('f', duty))

    def stop(self):
        self.commands.append(('s', 0))

    def close(self):
        self.stop()


class GPIOMotor:
    """Traction only; steering remains unpowered. Explicit local use only."""
    def __init__(self):
        import RPi.GPIO as gpio
        self.gpio = gpio
        self.pwm = None
        self.configured = []
        gpio.setmode(gpio.BOARD)
        try:
            for pin in (pins.standby, pins.in1_tm, pins.in2_tm, pins.pwm_tm,
                        pins.in1_dm, pins.in2_dm, pins.pwm_dm):
                gpio.setup(pin, gpio.OUT, initial=gpio.LOW)
                self.configured.append(pin)
            self.pwm = gpio.PWM(pins.pwm_tm, PWM_HZ)
            self.pwm.start(0)
        except BaseException:
            self.close()
            raise

    def forward(self, duty):
        if not 0 < duty <= MAX_DUTY:
            raise ValueError('PWM exceeds supervised test limit')
        g = self.gpio
        self.stop()
        g.output(pins.in1_tm, g.LOW)
        g.output(pins.in2_tm, g.HIGH)  # Team source forward polarity.
        g.output(pins.standby, g.HIGH)
        self.pwm.ChangeDutyCycle(duty)

    def stop(self):
        g = self.gpio
        # Disable the H-bridge first; then zero PWM and direction.
        if pins.standby in self.configured:
            g.output(pins.standby, g.LOW)
        if self.pwm is not None:
            self.pwm.ChangeDutyCycle(0)
        for pin in (pins.in1_tm, pins.in2_tm, pins.in1_dm, pins.in2_dm):
            if pin in self.configured:
                g.output(pin, g.LOW)

    def close(self):
        try:
            self.stop()
        finally:
            try:
                if self.pwm is not None:
                    self.pwm.stop()
                    self.pwm = None
            finally:
                if self.configured:
                    self.gpio.cleanup(self.configured)
                    self.configured.clear()


def run_pulse(motor, read_network, obu_id, duty=20, duration=0.25,
              clock=time.monotonic, sleep=time.sleep):
    """Stop on HOLD/unknown state and always stop on completion or exception."""
    if type(duty) is not int or not 1 <= duty <= MAX_DUTY:
        raise ValueError('Duty must be 1..30 percent')
    if not math.isfinite(duration) or not 0 < duration <= MAX_PULSE_S:
        raise ValueError('Pulse duration must be in (0, 1] seconds')
    started = False
    try:
        if hold_state(read_network(), obu_id) == 'ACTIVE':
            return 'HOLD_ACTIVE_NO_MOTION'
        motor.forward(duty)
        started = True
        deadline = clock() + duration
        while clock() < deadline:
            if hold_state(read_network(), obu_id) == 'ACTIVE':
                return 'STOPPED_ON_HOLD'
            sleep(max(0, min(0.05, deadline - clock())))
        return 'PULSE_COMPLETE'
    except (OSError, ValueError, TimeoutError):
        return 'STOPPED_NETWORK_UNAVAILABLE' if started else 'NETWORK_UNAVAILABLE_NO_MOTION'
    finally:
        motor.stop()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--url', required=True, help='Local dashboard or SSH tunnel URL')
    parser.add_argument('--obu', choices=OBU_IDS, required=True)
    parser.add_argument('--duty', type=int, default=20)
    parser.add_argument('--seconds', type=float, default=0.25)
    parser.add_argument('--hardware', action='store_true')
    parser.add_argument('--confirm-wiring', action='store_true')
    args = parser.parse_args()
    if args.hardware and not args.confirm_wiring:
        parser.error('Verify the actual GPIO board and motor driver, lift wheels, supervise, then use --confirm-wiring')
    if args.hardware and input('Wheels lifted, physical power cutoff available, safe to pulse? [y/N] ').strip().lower() != 'y':
        return
    def read():
        with urlopen(args.url.rstrip('/') + '/api/rail/network', timeout=0.25) as response:
            return json.load(response)['network']
    motor = GPIOMotor() if args.hardware else DryRunMotor()
    try:
        status = run_pulse(motor, read, args.obu, args.duty, args.seconds)
        print(json.dumps({'obu':args.obu, 'mode':'HARDWARE' if args.hardware else 'DRY_RUN',
                          'status':status, 'commands':getattr(motor, 'commands', None)}))
    finally:
        motor.close()


if __name__ == '__main__':
    main()
