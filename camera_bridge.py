"""Validated photo/OCR integration for the controlled Oeiras laboratory.

The input must be an ARRIVAL ETA cell for an explicitly selected train.
A whole departures board is not an arrival forecast. This module does not
claim a live CP feed and never sends directly to the controller.
"""
from __future__ import annotations

import argparse
from datetime import datetime, timedelta
import json
from pathlib import Path
import re
import unicodedata
from urllib.request import Request, urlopen
from urllib.error import HTTPError

OCR_SOURCE = 'OCR_ARRIVAL_CELL_CONFIRMED_LAB'
BOARD_SOURCE = 'OCR_BOARD_CONSENSUS_LAB'
ARRIVAL_TIME = re.compile(r'(?:[01]\d|2[0-3]):[0-5]\d')


def validate_observation(dataset, data):
    if not isinstance(data, dict):
        raise ValueError('Observation must be a JSON object')
    kind = data.get('kind')
    if kind not in ('arrival_eta_cell', 'arrival_board_consensus') or data.get('confirmed') is not True:
        raise ValueError('Only confirmed arrival ETA cells or arrival board consensus are accepted')
    if kind == 'arrival_board_consensus':
        if (data.get('view') != 'arrivals' or type(data.get('state_votes')) is not int
                or data['state_votes'] < 2 or not isinstance(data.get('train_label'), str)
                or not data['train_label'].strip()):
            raise ValueError('Arrival board consensus requires an explicit train label and at least two agreeing frames')
    if data.get('station_id') != dataset['station_id']:
        raise ValueError('Observation station must match the laboratory timetable')
    train_id = data.get('train_id')
    train = next((t for t in dataset['trains'] if t['train_id'] == train_id), None)
    if train is None:
        raise ValueError('Unknown train_id: select the exact trip in the shared timetable')
    eta_hhmm = data.get('eta_hhmm')
    if not isinstance(eta_hhmm, str) or not ARRIVAL_TIME.fullmatch(eta_hhmm):
        raise ValueError('Arrival ETA must be HH:MM')
    try:
        observed = datetime.fromisoformat(data['observed_at'])
        scheduled = datetime.fromisoformat(train['scheduled_arrival'])
    except (ValueError, KeyError, TypeError) as exc:
        raise ValueError('Observation requires an ISO 8601 timestamp with timezone') from exc
    if observed.tzinfo is None or scheduled.tzinfo is None:
        raise ValueError('Timezone offset required')
    if kind == 'arrival_board_consensus' and data.get('scheduled_hhmm') != scheduled.strftime('%H:%M'):
        raise ValueError('OCR scheduled time does not match the selected timetable trip')
    if kind == 'arrival_board_consensus':
        def key(text):
            return ''.join(c for c in unicodedata.normalize('NFKD', str(text)).upper()
                           if c.isascii() and c.isalnum())
        expected_origin = train['origin_direction'].split('→', 1)[0].strip()
        if key(data.get('origin', '')) != key(expected_origin):
            raise ValueError('OCR origin does not match the selected timetable trip')
    local_observed = observed.astimezone(scheduled.tzinfo)
    if local_observed.date().isoformat() != dataset['service_date']:
        raise ValueError('Observation date does not match the timetable snapshot')
    h, m = map(int, eta_hhmm.split(':'))
    eta = scheduled.replace(hour=h, minute=m, second=0, microsecond=0)
    # This weekday morning snapshot does not contain midnight rollover services.
    delay = (eta - scheduled).total_seconds() / 60
    if not 0 <= delay <= 30 or not delay.is_integer():
        raise ValueError('ETA must imply a delay between 0 and 30 minutes on the selected date')
    if eta < local_observed:
        raise ValueError('Arrival ETA is earlier than the observation timestamp')
    if local_observed < scheduled - timedelta(hours=2):
        raise ValueError('Observation is too early for this controlled demonstration')
    return {'train_id': train_id, 'delay_minutes': int(delay),
            'observation_source': BOARD_SOURCE if kind == 'arrival_board_consensus' else OCR_SOURCE,
            'observed_at': observed.isoformat(),
            'eta': eta.isoformat()}


def get_json(url, payload=None, timeout=10):
    if payload is None:
        req = Request(url, headers={'Accept': 'application/json'})
    else:
        req = Request(url, json.dumps(payload).encode('utf-8'),
                      {'Content-Type': 'application/json'}, method='POST')
    try:
        with urlopen(req, timeout=timeout) as response:
            return json.load(response)
    except HTTPError as exc:
        try:
            detail = json.load(exc).get('error', str(exc))
        except (ValueError, AttributeError):
            detail = str(exc)
        raise ValueError(detail) from exc


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('photo', type=Path, help='Cropped arrival ETA cell (not departures board)')
    parser.add_argument('--url', required=True, help='Local dashboard base URL, e.g. http://127.0.0.1:8080')
    parser.add_argument('--train-id', required=True)
    parser.add_argument('--observed-at', required=True, help='Laboratory timetable date and timezone')
    parser.add_argument('--station-id', default='OEIRAS')
    parser.add_argument('--send', action='store_true', help='After review, publish to shared dashboard')
    args = parser.parse_args()
    try:
        from photo_to_mobilink import read_eta
        h, m = read_eta(args.photo)
        base = args.url.rstrip('/')
        data = {'kind': 'arrival_eta_cell', 'confirmed': True, 'station_id': args.station_id,
                'train_id': args.train_id, 'eta_hhmm': f'{h:02}:{m:02}',
                'observed_at': args.observed_at}
        dataset = get_json(base + '/api/shared-schedule')
        result = validate_observation(dataset, data)
        print(json.dumps(result, indent=2))
        if args.send and input('Confirm the selected train, station, arrival cell and date? [y/N] ').strip().lower() == 'y':
            print(json.dumps(get_json(base + '/api/rail/observation', data), indent=2))
        else:
            print('Preview only; no event sent.')
    except (ValueError, OSError, RuntimeError) as exc:
        parser.exit(1, f'Camera bridge: {exc}\n')


if __name__ == '__main__':
    main()
