"""Longitudinal laboratory motion model; no GPS, radio ranging or motor control."""
from __future__ import annotations
import csv
import math
from pathlib import Path
from statistics import median
from calibration.calcular_eta import load_config, speed_samples

ROOT = Path(__file__).resolve().parent
MAP = ROOT / 'calibration' / 'road_map_9_panels.json'
MEASUREMENTS = ROOT / 'data' / 'lab_measurements.csv'
BUS_OBU = {'BUS_01': 'OBU_1', 'BUS_02': 'OBU_2'}
EXAMPLE_SPEEDS = {'BUS_01': 0.30, 'BUS_02': 0.40}
SEGMENTS = ('start', 'rsu1_rsu2', 'rsu2_rsu3', 'last')


def load_profiles(path=MEASUREMENTS, map_path=MAP):
    """Use only completed, geometry-compatible calibration runs; label fallback."""
    geometry = load_config(map_path)
    rows = []
    rejected = 0
    if Path(path).exists():
        with Path(path).open(newline='', encoding='utf-8-sig') as file:
            for row in csv.DictReader(file):
                try:
                    compatible = (int(row['panel_rsu1']), int(row['panel_rsu2']), int(row['panel_rsu3'])) == tuple(r['panel_index'] for r in geometry['rsus'])
                    compatible &= math.isclose(float(row['route_length_m']), geometry['route_length_m'], abs_tol=0.0001)
                    compatible &= all(math.isclose(float(row[f's_rsu{i}_m']), r['s_m'], abs_tol=0.0001) for i, r in enumerate(geometry['rsus'], 1))
                    if not compatible:
                        rejected += 1
                        continue
                except (KeyError, ValueError, TypeError):
                    rejected += 1
                    continue
                if row.get('car_id') not in BUS_OBU or not speed_samples([row], row['car_id'], geometry):
                    rejected += 1
                    continue
                rows.append(row)
    profiles = {}
    for bus, speed in EXAMPLE_SPEEDS.items():
        samples = speed_samples(rows, bus, geometry)
        profiles[bus] = {'obu_id': BUS_OBU[bus], 'samples': len(samples),
                         'source': 'MEASURED_CALIBRATION' if samples else 'ILLUSTRATIVE_NOT_MEASURED',
                         'segment_speed_mps': [median([s[k] for s in samples]) for k in SEGMENTS] if samples else [speed] * 4}
    return geometry, profiles, rejected


def estimate(geometry, speeds, elapsed_s):
    """Piecewise constant speed model from START, clamped to END."""
    if not math.isfinite(elapsed_s) or elapsed_s < 0:
        raise ValueError('Elapsed time must be finite and non-negative')
    points = [0.0, *[r['s_m'] for r in geometry['rsus']], geometry['route_length_m']]
    if len(speeds) != 4 or any(not math.isfinite(v) or v <= 0 for v in speeds):
        raise ValueError('Four positive finite segment speeds are required')
    times = [0.0]
    for a, b, v in zip(points, points[1:], speeds):
        times.append(times[-1] + (b-a)/v)
    position, current_speed = points[-1], 0.0
    for i, v in enumerate(speeds):
        if elapsed_s < times[i+1]:
            position = min(points[i+1], points[i] + v * (elapsed_s-times[i]))
            current_speed = v
            break
    rsus = [{'rsu_id': r['id'], 's_m': r['s_m'],
             'distance_m': max(0.0, r['s_m']-position),
             'eta_seconds': max(0.0, times[i+1]-elapsed_s),
             'passed': elapsed_s >= times[i+1]} for i, r in enumerate(geometry['rsus'])]
    # No coverage radius has been measured. Nearest is geometric only.
    nearest = min(geometry['rsus'], key=lambda r: abs(r['s_m']-position))['id']
    return {'position_m': position, 'speed_mps': current_speed, 'nearest_rsu': nearest,
            'rsus': rsus, 'finished': elapsed_s >= times[-1],
            'end_eta_seconds': max(0.0, times[-1]-elapsed_s)}


def snapshot(elapsed_s=0.0, bus2_start_s=2.0, network=None, path=MEASUREMENTS):
    for value in (elapsed_s, bus2_start_s):
        if not math.isfinite(value) or not 0 <= value <= 3600:
            raise ValueError('Time must be between 0 and 3600 seconds')
    geometry, profiles, rejected = load_profiles(path)
    network_buses = {b['obu_id']: b for b in (network or {}).get('buses', [])}
    buses = []
    for bus, profile in profiles.items():
        offset = bus2_start_s if bus == 'BUS_02' else 0.0
        motion = estimate(geometry, profile['segment_speed_mps'], max(0.0, elapsed_s-offset))
        if elapsed_s < offset:
            motion['speed_mps'] = 0.0
            for rsu in motion['rsus']:
                rsu['eta_seconds'] += offset-elapsed_s
            motion['end_eta_seconds'] += offset-elapsed_s
        buses.append({'bus_id': bus, **profile, **motion, 'started': elapsed_s >= offset,
                      'tcp_state': network_buses.get(profile['obu_id'])})
    return {'ok': True, 'mode': 'ESTIMATED_LAB_MOTION_NOT_LIVE_TELEMETRY', 'elapsed_s': elapsed_s,
            'road': geometry, 'buses': buses, 'rejected_csv_rows': rejected,
            'network_note': 'TCP schedule and HOLD status shown for reference only; physical motion is not controlled and clocks are separate.'}
