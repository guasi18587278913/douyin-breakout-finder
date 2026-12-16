"""Offline, synthetic evidence replay; --source can point to an older source tree.

No model, provider, private data, API key, or installation is used.
"""
import argparse
import copy
import json
import sys
import tempfile
from pathlib import Path

FIXTURE = Path(__file__).resolve().parent / 'fixtures' / 'play_comparisons.json'


def load_fixture():
    return json.loads(FIXTURE.read_text(encoding='utf-8'))


def inputs(case):
    from core import DAY, default_config, stamp
    from tikhub import normalize
    fixture = load_fixture()
    as_of = stamp(fixture['as_of'])
    config = default_config('同号播放异常离线回归', ['合成测试'], '0')
    config['pricing']['usd_per_request'] = {key: '0' for key in config['pricing']['usd_per_request']}
    target = {'id': '9900000000000000000', 'author_id': 'synthetic_bakery',
              'author_name': '合成作者', 'followers': 1200,
              'published_at': int(as_of - 30 * DAY), 'title': case['title'],
              'likes': case.get('likes', 100), 'is_top': False}
    baseline = [dict(target, id=str(9900000000000000100 + i),
                     title='同号合成对照 %s' % (i + 1),
                     published_at=int(as_of - (31 + i) * DAY))
                for i in range(len(case['baseline']))]
    rows = [dict(aweme_id=target['id'], play_count=case['plays'], digg_count=case.get('likes', 100))]
    rows += [dict(aweme_id=v['id'], play_count=count, digg_count=900000)
             for v, count in zip(baseline, case['baseline'])]
    stats = normalize('stats', {'code': 200, 'data': {'statistics_list': rows}},
                      {'aweme_ids': ','.join(row['aweme_id'] for row in rows)})['statistics']
    return config, target, baseline, stats, as_of


class NoRequests:
    def __init__(self):
        self.calls = []

    def call(self, operation, params):
        self.calls.append((operation, params))
        raise AssertionError('Offline replay attempted a data request: ' + operation)


def prepared_store(root):
    from core import Store
    from workflow import apply_review, verify
    case = load_fixture()['cases'][0]
    config, target, baseline, stats, _ = inputs(case)
    store = Store.create(root, config, as_of=load_fixture()['as_of'], demo=True)
    store.state['candidates'][target['id']] = copy.deepcopy(target)
    key = target['author_id'] + ':normal'
    store.state['authors'][key] = {
        'author_id': target['author_id'], 'channel': 'normal', 'pages': 1,
        'complete': True, 'frontier': baseline[-1]['published_at'], 'cursor': 0,
        'seen_cursors': [], 'warning': None,
        'videos': {v['id']: copy.deepcopy(v) for v in [target] + baseline}}
    store.state['stats'] = stats
    apply_review(store, {target['id']: {'decision': 'include', 'priority': 1,
                                      'reason': '合成同题案例，用于检查播放比较。'}})
    client = NoRequests()
    verify(store, client)
    return store, client, target['id']


def change_history(store, vid, change):
    from core import DAY
    result = store.state['results'][vid]
    history = store.state['authors'][result['history_key']]
    target = store.state['candidates'][vid]
    if change == 'new_neighbors':
        for index in range(6):
            v = dict(target, id=str(9900000000000000200 + index),
                     title='新补入的同号合成对照 %s' % (index + 1),
                     published_at=target['published_at'] - (index + 1) * 3600)
            history['videos'][v['id']] = v
            store.state['stats'][v['id']] = {'play_count': 6000, 'likes': 5}
    elif change == 'insufficient_history':
        for b in result['baseline'][:5]:
            history['videos'][b['id']]['published_at'] = target['published_at'] - 120 * DAY
    elif change == 'foreign_history':
        for b in result['baseline'][:5]:
            history['videos'][b['id']]['author_id'] = 'different_synthetic_author'
    elif change == 'lost_coverage':
        history.update(complete=False, frontier=None, pages=store.config['max_author_pages'])
    elif change == 'target_unlisted':
        del history['videos'][vid]
    elif change == 'irrelevant_history':
        v = dict(target, id='9900000000000000999', published_at=target['published_at'] - 200 * DAY)
        history['videos'][v['id']] = v
    else:
        raise ValueError(change)
    store.save()


def replay():
    from core import score
    from selection_render import card
    from selection_report import eligible_ids
    from workflow import verify
    fixture = load_fixture()
    checks = []
    for case in fixture['cases']:
        config, target, baseline, stats, as_of = inputs(case)
        result = score(target, baseline, stats, config, as_of=as_of,
                       coverage=case.get('coverage', True))
        observed = {k: result.get(k) for k in case['expected']}
        checks.append({'name': case['name'], 'expected': case['expected'], 'observed': observed,
                       'passed': observed == case['expected'], 'reason': result['reason'],
                       'target_id': target['id'], 'baseline_ids': [v['id'] for v in baseline],
                       'baseline_plays': result.get('baseline_plays'),
                       'missing_stats': result.get('missing_stats', [])})
    for change in ('new_neighbors', 'insufficient_history', 'foreign_history',
                   'lost_coverage', 'target_unlisted', 'irrelevant_history'):
        with tempfile.TemporaryDirectory() as tmp:
            store, client, vid = prepared_store(Path(tmp) / 'run')
            initial = copy.deepcopy(store.state['results'][vid])
            html = card(store, vid, {})
            change_history(store, vid, change)
            visible_before_recheck = vid in eligible_ids(store)
            verify(store, client)
            result = store.state['results'][vid]
            expected = {'visible_before_recheck': change == 'irrelevant_history',
                        'status': 'below_threshold' if change == 'new_neighbors' else
                                  'qualified' if change == 'irrelevant_history' else 'pending',
                        'ratio': 5 if change == 'new_neighbors' else 10 if change == 'irrelevant_history' else None,
                        'requests': 0}
            observed = {'visible_before_recheck': visible_before_recheck,
                        'status': result['status'], 'ratio': result.get('ratio'), 'requests': len(client.calls)}
            checks.append({'name': change, 'expected': expected, 'observed': observed,
                           'passed': observed == expected, 'reason': result['reason'],
                           'initial': {k: initial[k] for k in ('status', 'median_plays', 'ratio')},
                           'selected_ids': [v['id'] for v in result.get('baseline', [])]})
    return {'fixture': 'tests/fixtures/play_comparisons.json', 'synthetic_only': True,
            'model_calls': 0, 'network_calls': 0, 'shared_topic': fixture['shared_topic'],
            'checks': checks, 'passed': sum(c['passed'] for c in checks),
            'failed': sum(not c['passed'] for c in checks)}, html


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path, default=Path(__file__).resolve().parents[1])
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    sys.path.insert(0, str(args.source.resolve() / 'scripts'))
    result, html = replay()
    args.out.parent.mkdir(parents=True, exist_ok=True)
    args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
    args.out.with_suffix('.html').write_text(html, encoding='utf-8')
    print(json.dumps({'passed': result['passed'], 'failed': result['failed'],
                      'model_calls': 0, 'network_calls': 0}, ensure_ascii=False))
    return int(result['failed'] > 0)


if __name__ == '__main__':
    raise SystemExit(main())
