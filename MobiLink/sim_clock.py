"""Shared, replayable clock for local MobiLink experiments.

The test driver is the only writer; controller and OBU are readers. Time is
stored in one atomic ISO-8601 JSON file, not synchronized through the network.
This models a single-host simulation, not a production clock service.
"""
from __future__ import annotations

import argparse
import json
import os
import tempfile
from datetime import datetime, timedelta
from pathlib import Path


def parse_iso(value: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
    except (AttributeError, ValueError) as exc:
        raise ValueError('A timezone-aware ISO-8601 timestamp is required') from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError('Timestamp must include an offset')
    return parsed


class SimulationClock:
    """Atomic single-writer clock shared by local processes via a JSON file."""

    def __init__(self, path: str | Path):
        self.path = Path(path)

    def now(self) -> str:
        data = json.loads(self.path.read_text(encoding='utf-8'))
        if data.get('version') != 1:
            raise ValueError('Unsupported simulation clock format')
        stamp = data['now']
        parse_iso(stamp)
        return stamp

    def set(self, when: str, *, allow_rewind: bool = False) -> str:
        current = None
        if self.path.exists():
            current = parse_iso(self.now())
        target = parse_iso(when)
        if current is not None and target < current and not allow_rewind:
            raise ValueError('Clock cannot move backwards; use --reset for a new replay')
        self.path.parent.mkdir(parents=True, exist_ok=True)
        payload = json.dumps({'version': 1, 'now': target.isoformat()}, indent=2) + '\n'
        fd, temporary = tempfile.mkstemp(prefix='clock-', suffix='.tmp', dir=self.path.parent)
        try:
            with os.fdopen(fd, 'w', encoding='utf-8') as file:
                file.write(payload)
                file.flush()
                os.fsync(file.fileno())
            os.replace(temporary, self.path)
        finally:
            if os.path.exists(temporary):
                os.unlink(temporary)
        return target.isoformat()

    def advance(self, seconds: int) -> str:
        if type(seconds) is not int or seconds < 0:
            raise ValueError('advance seconds must be a nonnegative integer')
        next_time = parse_iso(self.now()) + timedelta(seconds=seconds)
        return self.set(next_time.isoformat())


def main() -> None:
    parser = argparse.ArgumentParser(description='MobiLink shared simulation clock')
    parser.add_argument('--file', type=Path, default=Path('runtime/clock.json'))
    group = parser.add_mutually_exclusive_group(required=True)
    group.add_argument('--init', help='Initial timezone-aware ISO timestamp')
    group.add_argument('--set', dest='set_time', help='Set time (forward only)')
    group.add_argument('--advance', type=int, help='Advance simulated seconds')
    group.add_argument('--show', action='store_true')
    args = parser.parse_args()
    clock = SimulationClock(args.file)
    if args.init is not None:
        print(clock.set(args.init, allow_rewind=True))
    elif args.set_time is not None:
        print(clock.set(args.set_time))
    elif args.advance is not None:
        print(clock.advance(args.advance))
    else:
        print(clock.now())


if __name__ == '__main__':
    main()
