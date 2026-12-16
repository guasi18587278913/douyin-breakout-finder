"""Exercise the public report CLI after reopening a synthetic run from disk.

DOUYIN_REVALIDATION_OUT retains actual exports; DOUYIN_REVALIDATION_SOURCE
optionally selects an older public source copy for the same tests.
The CLI child disables sockets and subprocesses; no provider or model is used.
"""
import copy
import csv
import hashlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(os.environ.get('DOUYIN_REVALIDATION_SOURCE', Path(__file__).resolve().parents[1])).resolve()
sys.path.insert(0, str(ROOT / 'scripts'))
from core import DAY, Store, default_config, stamp
from demo import ReplayClient
from report import render
from research import accept_research, report_state
from tikhub import video
from workflow import apply_review, get_stats, search, verify

AS_OF = '2026-12-12T00:00:00+00:00'
VID = '9700000000000000001'
AUTHOR = 'synthetic_camping'
EXTRA_IDS = [str(9700000000000000200 + i) for i in range(6)]
OUTSIDE_ID = '9700000000000000999'
PROSE = '这段合成正文把露营收纳的问题落在一件睡袋上。'
CLI_BOOTSTRAP = '''
import runpy, socket, ssl, subprocess, sys
from pathlib import Path
entry, directory = sys.argv[1:]
def blocked(*args, **kwargs):
    raise AssertionError('The offline report attempted network or subprocess access')
socket.socket = blocked
subprocess.Popen = blocked
sys.path.insert(0, str(Path(entry).parent))
sys.argv = [entry, 'report', '--run-dir', directory]
runpy.run_path(entry, run_name='__main__')
'''


def answer():
    return {'format': 'selection-report-v1', 'topic_label': '露营收纳',
            'title': '从睡袋的去处找一个具体选题',
            'intro': ['露营结束后，睡袋怎么收起来，是一个具体的收纳问题。'],
            'lessons': [{'title': '先选定要收纳的物品',
                         'cases': [{'video_id': VID, 'paragraphs': [PROSE, '从标题看，读者能知道讨论的对象和使用场景。'],
                                    'evidence_ids': [VID + ':title']}],
                         'applications': [{'audience': '露营收纳', 'idea': '撤营后，湿雨衣放在哪里？'}],
                         'takeaway': '可以从自己遇到的收纳任务开始，比较具体的安排。'}],
            'closing': {'questions': ['你有哪些物品需要安放？'], 'paragraphs': ['先尝试一个具体场景，再记录真实使用中的问题。']},
            'limitations': ['全部为合成标题与统计，不推断视频内容或传播原因。']}


def prepared(root, plays=24000):
    config = default_config('露营收纳', ['合成露营收纳'], '0')
    config['pricing']['usd_per_request'] = {key: '0' for key in config['pricing']['usd_per_request']}
    store = Store.create(root, config, as_of=AS_OF, demo=True)
    published = int(stamp(AS_OF) - 35 * DAY)

    def raw(vid, date, title):
        return {'aweme_id': vid, 'desc': title, 'create_time': date,
                'author': {'sec_uid': AUTHOR, 'nickname': '合成露营作者', 'follower_count': 1800},
                'statistics': {'digg_count': 200}, 'is_top': False}

    videos = {VID: raw(VID, published, '露营结束，睡袋怎么收起来')}
    control_ids = [str(9700000000000000100 + i) for i in range(10)]
    counts = [800, 1200, 1600, 1800, 2000, 2000, 2400, 2600, 3000, 9000000]
    plays_by_id = {VID: plays}
    for index, (vid, count) in enumerate(zip(control_ids, counts)):
        videos[vid] = raw(vid, published - (10 + index) * DAY, '合成露营对照 %s' % index)
        plays_by_id[vid] = count
    for index, vid in enumerate(EXTRA_IDS):
        videos[vid] = raw(vid, published - (index + 1) * 3600, '补入的合成近邻 %s' % index)
        plays_by_id[vid] = 6000
    videos[OUTSIDE_ID] = raw(OUTSIDE_ID, published - 200 * DAY, '窗外合成作品')
    plays_by_id[OUTSIDE_ID] = 50000000
    fixture = {'queries': {'合成露营收纳': [VID]}, 'authors': {AUTHOR: [VID] + control_ids},
               'videos': videos, 'plays': plays_by_id}
    client = ReplayClient(store, fixture)
    with patch('socket.socket', side_effect=AssertionError('Unexpected network access')):
        search(store, client)
        apply_review(store, {VID: {'decision': 'include', 'reason': '合成露营收纳案例。', 'priority': 1}})
        verify(store, client)
        # These counts already exist before the report is written. Only author
        # history changes later, matching an independent disk/CLI invocation.
        get_stats(store, client, EXTRA_IDS + [OUTSIDE_ID])
        accept_research(store, answer())
        summary = render(store)
    assert summary['report_complete']
    return Store(root), fixture


def change(store, fixture, kind):
    history = store.state['authors'][AUTHOR + ':normal']
    if kind in ('neighbors', 'missing_stats'):
        history['videos'].update({vid: video(fixture['videos'][vid]) for vid in EXTRA_IDS})
        if kind == 'missing_stats':
            store.state['stats'][EXTRA_IDS[0]] = {'play_count': None, 'likes': 9000000}
    elif kind == 'target_unlisted':
        del history['videos'][VID]
    elif kind == 'coverage':
        history.update(complete=False, frontier=None, pages=store.config['max_author_pages'])
    elif kind == 'missing_history':
        del store.state['authors'][AUTHOR + ':normal']
    elif kind == 'unrelated':
        history['videos'][OUTSIDE_ID] = video(fixture['videos'][OUTSIDE_ID])
    else:
        raise ValueError(kind)
    store.save()
    return Store(store.root)


def original_inputs(store):
    state = copy.deepcopy(store.state)
    state.pop('results')  # Only derived numeric results may be refreshed.
    files = [store.root / 'config.json', store.root / 'requests.jsonl', store.root / 'research.json']
    files += list((store.root / 'cache').glob('*.json'))
    return {'state': state, 'files': {p.relative_to(store.root).as_posix(): p.read_bytes() for p in files}}


class ReportRevalidationTests(unittest.TestCase):
    def setUp(self):
        destination = os.environ.get('DOUYIN_REVALIDATION_OUT')
        if destination:
            self.root = Path(destination).resolve() / self._testMethodName
            self.root.mkdir(parents=True, exist_ok=False)
        else:
            temporary = tempfile.TemporaryDirectory()
            self.addCleanup(temporary.cleanup)
            self.root = Path(temporary.name)

    def run_cli(self, store, label='cli'):
        before = original_inputs(store)
        # The CLI prints Chinese JSON to a pipe, which can default to CP1252 on Windows.
        environment = dict(os.environ, PYTHONDONTWRITEBYTECODE='1', PYTHONIOENCODING='utf-8')
        environment.pop('TIKHUB_API_KEY', None)
        process = subprocess.run([sys.executable, '-S', '-c', CLI_BOOTSTRAP,
                                  str(ROOT / 'scripts/run.py'), str(store.root)],
                                 cwd=self.root, env=environment, capture_output=True, encoding='utf-8', timeout=20)
        (self.root / (label + '.log')).write_text(process.stdout + process.stderr, encoding='utf-8')
        self.assertEqual(process.returncode, 0, process.stderr)
        current = Store(store.root)
        self.assertEqual(original_inputs(current), before, 'Original inputs, story or ledger changed')
        summary = json.loads((store.root / 'summary.json').read_text(encoding='utf-8'))
        results = json.loads((store.root / 'results.json').read_text(encoding='utf-8'))
        with (store.root / 'results.csv').open(encoding='utf-8-sig', newline='') as stream:
            rows = list(csv.DictReader(stream))
        with (store.root / 'comparisons.csv').open(encoding='utf-8-sig', newline='') as stream:
            comparisons = list(csv.DictReader(stream))
        html = (store.root / 'report.html').read_text(encoding='utf-8')
        result = next(row for row in results if row['target']['id'] == VID)
        self.assertEqual(result, current.state['results'][VID])
        observed = {'exit_code': process.returncode, 'summary': summary,
                    'result': result, 'csv_rows': rows, 'comparison_rows': comparisons,
                    'old_prose_visible': PROSE in html,
                    'card_visible': 'id="case-%s"' % VID in html or 'id="v-%s"' % VID in html,
                    'ledger_sha256': hashlib.sha256((store.root / 'requests.jsonl').read_bytes()).hexdigest()}
        (self.root / (label + '-observed.json')).write_text(json.dumps(observed, ensure_ascii=False, indent=2) + '\n', encoding='utf-8')
        return current, summary, result, rows, comparisons, html

    def assert_withdrawn(self, summary, html):
        self.assertEqual(summary['report_format'], 'selection-report-v1')
        self.assertFalse(summary['report_complete'])
        self.assertEqual(summary['research_status'], 'awaiting_analysis')
        self.assertEqual(summary['featured_count'], 0)
        self.assertFalse(PROSE in html, 'Old prose is still visible')
        self.assertFalse('id="case-%s"' % VID in html, 'Old editorial card is still visible')
        self.assertFalse('id="v-%s"' % VID in html, 'Old legacy card is still visible')
        self.assertFalse('<details class="data-appendix">' in html,
                         'Invalid selection report fell back to legacy output')

    def test_nearer_history_reopens_and_exports_below_threshold(self):
        store, fixture = prepared(self.root / 'run')
        store = change(store, fixture, 'neighbors')
        _, summary, result, rows, comparisons, html = self.run_cli(store)
        self.assert_withdrawn(summary, html)
        self.assertEqual((result['status'], result['median_plays'], result['ratio']), ('below_threshold', 6000, 4))
        self.assertEqual((rows, comparisons), ([], []))
        self.assertNotIn('24000 ÷ 账号正常播放量 2000 = 12 倍', html)

    def test_target_removed_from_author_history_withdraws_all_outputs(self):
        store, fixture = prepared(self.root / 'run')
        store = change(store, fixture, 'target_unlisted')
        _, summary, result, rows, comparisons, html = self.run_cli(store)
        self.assert_withdrawn(summary, html)
        self.assertEqual((result['status'], result['ratio']), ('pending', None))
        self.assertEqual((rows, comparisons), ([], []))

    def test_still_qualified_uses_new_numbers_but_requires_fresh_prose(self):
        store, fixture = prepared(self.root / 'run', plays=60000)
        store = change(store, fixture, 'neighbors')
        _, summary, result, rows, comparisons, html = self.run_cli(store)
        self.assert_withdrawn(summary, html)
        self.assertEqual((result['status'], result['median_plays'], result['ratio']), ('qualified', 6000, 10))
        self.assertEqual(summary['qualified_count'], 1)
        self.assertEqual((rows[0]['账号正常播放量'], rows[0]['倍数']), ('6000.0', '10.0'))
        self.assertEqual(sum(row['对照播放量'] == '6000' for row in comparisons), 6)

    def test_lost_coverage_is_pending_without_fetching_more_history(self):
        store, fixture = prepared(self.root / 'run')
        store = change(store, fixture, 'coverage')
        _, summary, result, rows, comparisons, html = self.run_cli(store)
        self.assert_withdrawn(summary, html)
        self.assertEqual((result['status'], result['ratio']), ('pending', None))
        self.assertIn('历史分页', result['reason'])
        self.assertEqual((rows, comparisons), ([], []))

    def test_missing_history_cannot_skip_refresh_and_keep_success(self):
        store, fixture = prepared(self.root / 'run')
        store = change(store, fixture, 'missing_history')
        _, summary, result, rows, comparisons, html = self.run_cli(store)
        self.assert_withdrawn(summary, html)
        self.assertEqual((result['status'], result['ratio']), ('pending', None))
        self.assertEqual((rows, comparisons), ([], []))

    def test_missing_current_play_data_does_not_revive_old_statistics(self):
        store, fixture = prepared(self.root / 'run')
        store = change(store, fixture, 'missing_stats')
        _, summary, result, rows, comparisons, html = self.run_cli(store)
        self.assert_withdrawn(summary, html)
        self.assertEqual((result['status'], result['ratio']), ('pending', None))
        self.assertEqual(result['missing_stats'], [EXTRA_IDS[0]])
        self.assertEqual((rows, comparisons), ([], []))

    def test_normal_disk_reopen_keeps_valid_report_and_exports(self):
        store, _ = prepared(self.root / 'run')
        old_html = (store.root / 'report.html').read_bytes()
        _, summary, result, rows, comparisons, html = self.run_cli(store)
        self.assertTrue(summary['report_complete'])
        self.assertEqual((summary['qualified_count'], summary['featured_count']), (1, 1))
        self.assertEqual((result['median_plays'], result['ratio']), (2000, 12))
        self.assertEqual((len(rows), len(comparisons)), (1, 10))
        self.assertIn(PROSE, html)
        self.assertEqual((store.root / 'report.html').read_bytes(), old_html)

    def test_unrelated_history_preserves_complete_report(self):
        store, fixture = prepared(self.root / 'run')
        old_html = (store.root / 'report.html').read_bytes()
        store = change(store, fixture, 'unrelated')
        _, summary, result, rows, comparisons, html = self.run_cli(store)
        self.assertTrue(summary['report_complete'])
        self.assertEqual(result['ratio'], 12)
        self.assertEqual((len(rows), len(comparisons)), (1, 10))
        self.assertEqual((store.root / 'report.html').read_bytes(), old_html)

    def test_read_only_render_checks_history_without_mutating_memory_or_disk(self):
        store, fixture = prepared(self.root / 'run')
        store = change(store, fixture, 'neighbors')
        original_state = copy.deepcopy(store.state)
        original_files = {p.relative_to(store.root): p.read_bytes() for p in store.root.rglob('*') if p.is_file()}
        self.assertEqual(report_state(store)['status'], 'awaiting_analysis')
        html = render(store, write=False)
        self.assertNotIn(PROSE, html)
        self.assertNotIn('id="case-%s"' % VID, html)
        self.assertEqual(store.state, original_state)
        self.assertEqual({p.relative_to(store.root): p.read_bytes() for p in store.root.rglob('*') if p.is_file()}, original_files)
        self.run_cli(store)

    def test_repeated_direct_export_does_not_republish_old_prose(self):
        store, fixture = prepared(self.root / 'run')
        store = change(store, fixture, 'target_unlisted')
        current, first, result, _, _, html = self.run_cli(store)
        self.assert_withdrawn(first, html)
        _, second, repeated, rows, comparisons, html = self.run_cli(Store(current.root), 'repeat')
        self.assert_withdrawn(second, html)
        self.assertEqual(repeated, result)
        self.assertEqual((rows, comparisons), ([], []))

    def test_new_analysis_can_complete_using_recomputed_cached_data(self):
        store, fixture = prepared(self.root / 'run', plays=60000)
        store = change(store, fixture, 'neighbors')
        current, summary, _, _, _, html = self.run_cli(store)
        self.assert_withdrawn(summary, html)
        before = (store.root / 'requests.jsonl').read_bytes()
        accept_research(current, answer())  # Synthetic authoring protocol, no model.
        _, summary, result, rows, comparisons, html = self.run_cli(Store(store.root), 'new-analysis')
        self.assertTrue(summary['report_complete'])
        self.assertEqual((result['median_plays'], result['ratio']), (6000, 10))
        self.assertIn(PROSE, html)
        self.assertIn('60000 ÷ 账号正常播放量 6000 = 10 倍', html)
        self.assertEqual((len(rows), len(comparisons)), (1, 10))
        self.assertEqual((store.root / 'requests.jsonl').read_bytes(), before)

    def test_pending_comparison_can_recover_when_original_evidence_is_restored(self):
        store, fixture = prepared(self.root / 'run')
        original_history = copy.deepcopy(store.state['authors'])
        store = change(store, fixture, 'coverage')
        current, summary, result, _, _, html = self.run_cli(store)
        self.assert_withdrawn(summary, html)
        self.assertEqual(result['status'], 'pending')
        current.state['authors'] = original_history
        current.save()
        _, summary, result, rows, comparisons, html = self.run_cli(Store(current.root), 'restored')
        self.assertTrue(summary['report_complete'])
        self.assertEqual((result['status'], result['ratio']), ('qualified', 12))
        self.assertEqual((len(rows), len(comparisons)), (1, 10))
        self.assertIn(PROSE, html)


if __name__ == '__main__':
    unittest.main()
