"""Meaningful contract checks. Does not rerun route search or publish output."""
from pathlib import Path
import copy
import hashlib
import json
import math
import sys

sys.path.insert(0, str(Path(__file__).resolve().parent))
import run as ext


def near(a, b, path='root'):
    if isinstance(a, dict):
        b = {str(k): v for k, v in b.items()}
        assert set(map(str, a)) == set(b), path
        for k, value in a.items():
            near(value, b[str(k)], path+'.'+str(k))
    elif isinstance(a, list):
        assert len(a) == len(b), path
        for i, (x, y) in enumerate(zip(a, b)):
            near(x, y, path+f'[{i}]')
    elif isinstance(a, (int, float)):
        assert math.isclose(a, b, rel_tol=1e-10, abs_tol=1e-7), (path, a, b)
    else:
        assert a == b, (path, a, b)


def main():
    ext.init_worker()
    reference = json.loads((ext.ROOT/'output/验证/逐日.json').read_text(encoding='utf8'))
    _, _, context = ext.sim.prepare_day(ext._MODEL, ext._ROUTES, 24401, record_map=False)
    results = {}
    for key in ('current', 'single', 'dual'):
        case = ext._CASES[key]
        result = ext.sim.simulate(case['lines'], [l['segments'] for l in case['lines']],
                                  case['fleet'], access=ext._MODEL['current_service']['access'],
                                  record_map=False, **context)
        known = next(x for x in reference[key] if x['seed'] == 24401)
        near(result['daily'], {k: known[k] for k in result['daily']})
        near(result['service'], known['service'])
        results[key] = True
    print('PASS: all published metrics and line statistics reproduce for seed 24401 in three schemes')

    roads = context['roads']
    stop_nodes = {f['properties']['name']:f['properties']['road_node'] for f in ext._MODEL['features']
                  if f['properties'].get('kind') == 'stop'}
    def start(e):
        return roads[abs(e)]['from_node' if e > 0 else 'to_node']
    def end(e):
        return start(-e)
    checks = 0
    for case in ext._CASES.values():
        names = {n for line in case['lines'] for n in line['stops'][:-1]}
        for disabled in sorted(names):
            closed_lines = [ext.remove_stops(line, {disabled}) for line in case['lines']]
            access = ext.station_access(closed_lines, context)
            assert all(a['stop'] != disabled for a in access.values())
            for old, new in zip(case['lines'], closed_lines):
                assert disabled not in new['stops']
                original = sum(old['segments'], [])
                changed = sum(new['segments'], [])
                assert len(original) == len(changed)
                assert any(original[i:] + original[:i] == changed for i in range(len(original)))
                for i, leg in enumerate(new['segments']):
                    assert start(leg[0]) == stop_nodes[new['stops'][i]]
                    assert end(leg[-1]) == stop_nodes[new['stops'][i+1]]
                    assert all(end(a) == start(b) for a,b in zip(leg, leg[1:]))
                checks += 1
    print('PASS:', checks, 'route/closure combinations preserve signed physical edges and access')

    payload = json.loads((ext.ROOT/'output/潮汐韧性/dashboard_data.json').read_text(encoding='utf8'))
    paired = json.loads((ext.ROOT/'output/潮汐韧性/paired_days.json').read_text(encoding='utf8'))
    assert len(paired) == len(payload['seeds'])
    assert len(set(payload['seeds'])) == len(paired)
    assert [d['dual']['seed'] for d in paired] == payload['seeds']
    matched = 0
    for day in paired:
        for name in ('current','single','dual'):
            result = day[name]
            ref = next(v for v in reference[name] if v['seed'] == result['seed'])
            near(result['daily'], {k:ref[k] for k in result['daily']})
            near(result['service'], ref['service'])
            matched += 1
        jobs = day['dual_dispatch']['dispatch']
        available = 420
        for j in jobs:
            assert available <= j['decision_at'] <= j['pickup_at'] < j['deliver_at'] < 1350
            available = j['pickup_at'] if j.get('cancelled') else j['deliver_at']
            assert 0 <= j['amount'] <= 20
            if j['amount']:
                assert j['stock_at_pickup']-j['amount'] >= j['source_floor']
        assert len({r['action_hash'] for r in day.values()}) == 1
        assert len({r['daily']['trips'] for r in day.values()}) == 1
    frames = 0
    for case in payload['replay'].values():
        assert len(case['series']) == 931
        assert len(case['stock_order']) == 76
        assert len(case['stock_frames']) == len(case['series'])
        for row, stocks in zip(case['series'], case['stock_frames']):
            assert len(stocks) == 76 and min(stocks) >= 0
            assert sum(stocks) + row['riding'] + row['truck'] == 1500
            assert row['dorm'] + row['teaching'] == sum(stocks)
            assert row['waiting'] >= 0
            assert row['zones']['教学区'] == sum(stocks[55:]) == row['teaching']
            assert sum(row['zones'].values()) == sum(stocks)
            assert row['truck'] == sum(j['amount'] for j in case['dispatch']
                                       if j['pickup_at'] <= row['t'] < j['deliver_at'])
        assert max(t['waiting'] for t in case['series']) == case['daily']['peak_queue']
        for line in case['lines']:
            if 'phase_edges' in line:
                assert line['segments'][-1][-len(line['phase_edges']):] == line['phase_edges']
        frames += len(case["series"])
        for job in case['dispatch']:
            assert job['pickup_at'] <= job['deliver_at'] < 1350
            assert 0 <= job['amount'] <= 20
            if job['amount']:
                assert job['stock_at_pickup'] - job['amount'] >= job['source_floor']
    print('PASS:', frames, 'replay frames conserve bicycles and expose valid dispatch jobs')
    print('Published scheme-days matched:', matched)
    checks = dict(matched_scheme_days=matched,upstream_seed_24401=results, closure_cases=checks,
                  replay_frames=frames, paired_days=len(paired), passed=True)
    ext.write_json(ext.ROOT/'output/潮汐韧性/verification.json', checks)


if __name__ == '__main__':
    main()
