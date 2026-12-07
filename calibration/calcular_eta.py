#!/usr/bin/env python3
"""Calibração MobiLink a partir do CSV exportado por medir_velocidade.html.

Não controla o carro nem lê sensores. Usa tempos registados por um observador.
"""
import argparse
import csv
import json
from pathlib import Path
from statistics import median


def positive_number(value):
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f > 0 and f != float('inf') and f == f:
        return f
    return None


def load_config(path):
    data = json.loads(Path(path).read_text(encoding="utf-8"))
    total = float(data['route_length_m'])
    rsus = data['rsus']
    coords = [float(node['s_m']) for node in rsus]
    if len(coords) != 3 or not (0 < coords[0] < coords[1] < coords[2] < total):
        raise ValueError('RSU coordinates must be strictly ordered inside the road.')
    return data


def speed_samples(rows, car, config):
    results = []
    rsu1, rsu2, rsu3 = (float(r['s_m']) for r in config['rsus'])
    for row in rows:
        if row.get('car_id', '').strip() != car:
            continue
        # CSV contains elapsed seconds relative to the START marker.
        try:
            t0, t1, t2, t3, t4 = (
                float(row[key]) for key in ('t_start_s', 't_rsu1_s', 't_rsu2_s', 't_rsu3_s', 't_end_s')
            )
        except (ValueError, KeyError, TypeError):
            continue
        if not (t0 <= t1 < t2 < t3 < t4):
            continue
        if t1 <= t0:
            continue
        v_start = rsu1 / (t1 - t0)
        v_12 = (rsu2 - rsu1) / (t2 - t1)
        v_23 = (rsu3 - rsu2) / (t3 - t2)
        v_end = (float(config['route_length_m']) - rsu3) / (t4 - t3)
        if all(positive_number(v) for v in (v_start, v_12, v_23, v_end)):
            results.append({"start": v_start, "rsu1_rsu2": v_12, "rsu2_rsu3": v_23, "last": v_end,
                            "whole": float(config['route_length_m'])/(t4-t0), "elapsed": t4-t0})
    return results


def predict_times(config, v_mps, current_s):
    if not positive_number(v_mps):
        raise ValueError('Speed must be > 0')
    if not (0 <= current_s <= float(config['route_length_m'])):
        raise ValueError('Current position must be within the route')
    points = [(r['id'], float(r['s_m'])) for r in config['rsus']]
    points.append(('END', float(config['route_length_m'])))
    return [(name, s, max(0, s-current_s)/v_mps) for name, s in points if s >= current_s]


def main():
    p = argparse.ArgumentParser(description="Speed calibration and virtual RSU ETA predictions")
    p.add_argument('--csv', required=True, help='CSV exported by the HTML stopwatch')
    p.add_argument('--car', required=True, help='e.g. BUS_01')
    p.add_argument('--position', type=float, default=0.0, help='Current longitudinal position in metres')
    p.add_argument('--config', default=str(Path(__file__).with_name('road_map_9_panels.json')))
    args = p.parse_args()
    config = load_config(args.config)
    with open(args.csv, newline='', encoding='utf-8-sig') as f:
        samples = speed_samples(csv.DictReader(f), args.car, config)
    if not samples:
        raise SystemExit(f'No valid completed runs found for car {args.car!r}. First take 3 measurements in the HTML stopwatch.')
    # Median cruise speed reduces the effect of starts, stops and outlier manual clicks.
    cruise = median([v for s in samples for v in (s['rsu1_rsu2'], s['rsu2_rsu3'])])
    whole = median([s['whole'] for s in samples])
    print(f'CAR: {args.car}; valid runs: {len(samples)}')
    print(f'Median speed, whole route: {whole:.3f} m/s')
    print(f'Median speed, RSU1-RSU3 cruise segments: {cruise:.3f} m/s')
    print(f'Current longitudinal position: {args.position:.2f} m')
    print('Predicted passage times (constant cruise speed, not measured GPS):')
    for name, pos, remaining in predict_times(config, cruise, args.position):
        print(f'  {name:5} at s={pos:.2f} m: ETA {remaining:.2f} s')
    print('Warning: at START, cruise-speed predictions can be optimistic because they omit acceleration.')


if __name__ == '__main__':
    main()
