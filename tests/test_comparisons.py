"""Offline regression for comparable history, metric separation and explanations."""
import copy
import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'scripts'))
from core import score
from selection_render import card
from selection_report import eligible_ids
from workflow import refresh_changed_results, verification_fingerprint, verify
from replay_comparisons import change_history, inputs, load_fixture, prepared_store, replay


class ComparablePlaysTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.store, self.client, self.vid = prepared_store(Path(self.tmp.name) / 'run')

    def test_synthetic_matrix_and_history_replays(self):
        result, _ = replay()
        self.assertEqual(result['failed'], 0, [c for c in result['checks'] if not c['passed']])
        self.assertEqual(result['passed'], 18)

    def test_new_neighbors_withdraw_old_card_before_verification(self):
        change_history(self.store, self.vid, 'new_neighbors')
        self.assertNotIn(self.vid, eligible_ids(self.store))
        verify(self.store, self.client)
        result = self.store.state['results'][self.vid]
        self.assertEqual((result['status'], result['median_plays'], result['ratio']),
                         ('below_threshold', 6000, 5))
        self.assertIn('30000 ÷ 账号正常播放量 6000 = 5 倍', result['reason'])
        self.assertEqual(self.client.calls, [])

    def test_refresh_recalculates_without_any_data_request(self):
        change_history(self.store, self.vid, 'new_neighbors')
        refresh_changed_results(self.store)
        self.assertEqual(self.store.state['results'][self.vid]['ratio'], 5)
        self.assertEqual(self.client.calls, [])

    def test_missing_new_neighbor_plays_cannot_reuse_old_success(self):
        change_history(self.store, self.vid, 'new_neighbors')
        self.store.state['stats']['9900000000000000200'] = {'likes': 900000}
        refresh_changed_results(self.store)
        result = self.store.state['results'][self.vid]
        self.assertEqual(result['status'], 'pending')
        self.assertIsNone(result['ratio'])
        self.assertEqual(result['missing_stats'], ['9900000000000000200'])
        self.assertNotIn(self.vid, eligible_ids(self.store))

    def test_irrelevant_old_post_keeps_fingerprint_and_budget(self):
        original = copy.deepcopy(self.store.state['results'][self.vid])
        events = copy.deepcopy(self.store.events)
        change_history(self.store, self.vid, 'irrelevant_history')
        verify(self.store, self.client)
        self.assertEqual(self.store.state['results'][self.vid], original)
        self.assertEqual(self.store.events, events)
        self.assertEqual(self.client.calls, [])

    def test_missing_history_withdraws_eligibility(self):
        self.store.state['authors'].clear()
        self.assertNotIn(self.vid, eligible_ids(self.store))

    def test_saved_comparison_metadata_is_not_aliased(self):
        result = self.store.state['results'][self.vid]
        old = result['verification_fingerprint']
        change_history(self.store, self.vid, 'foreign_history')
        self.assertNotEqual(old, verification_fingerprint(self.store, self.store.state['candidates'][self.vid], result))

    def test_explanation_shows_middle_pair_and_unrounded_threshold(self):
        case = next(c for c in load_fixture()['cases'] if c['name'] == 'cooking_even_median')
        config, target, baseline, stats, as_of = inputs(case)
        result = score(target, baseline, stats, config, as_of=as_of)
        self.assertIn('(500 + 600) ÷ 2 = 550', result['reason'])
        self.assertIn('5500 ÷ 账号正常播放量 550 = 10 倍', result['reason'])
        stats[target['id']]['play_count'] = 5499
        result = score(target, baseline, stats, config, as_of=as_of)
        self.assertEqual(result['status'], 'below_threshold')
        self.assertIn('9.998181818181818 倍', result['reason'])

    def test_invalid_counts_and_likes_do_not_become_plays(self):
        config, target, baseline, stats, as_of = inputs(load_fixture()['cases'][0])
        for invalid in (None, True, -1, '3万', float('nan'), float('inf')):
            with self.subTest(value=invalid):
                stats[target['id']] = {'play_count': invalid, 'likes': 30000}
                result = score(target, baseline, stats, config, as_of=as_of)
                self.assertEqual(result['status'], 'pending')
                self.assertIsNone(result['ratio'])
                self.assertEqual(result['missing_stats'], [target['id']])

    def test_valid_numeric_strings_are_normalized_before_arithmetic(self):
        config, target, baseline, stats, as_of = inputs(load_fixture()['cases'][0])
        for row in stats.values():
            row['play_count'] = str(row['play_count'])
        result = score(target, baseline, stats, config, as_of=as_of)
        self.assertEqual((result['status'], result['median_plays'], result['ratio']), ('qualified', 3000, 10))
        self.assertTrue(all(isinstance(value, int) for value in result['baseline_plays'].values()))

    def test_article_read_counts_cannot_fill_douyin_play_counts(self):
        from tikhub import normalize
        config, target, baseline, stats, as_of = inputs(load_fixture()['cases'][0])
        context = load_fixture()['shared_topic']
        payload = {'code': 200, 'data': {'statistics_list': [
            {'aweme_id': target['id'], 'read_count': context['wechat_reads'],
             'usual_read_count': context['usual_wechat_reads'], 'digg_count': 800}]}}
        stats.update(normalize('stats', payload, {'aweme_ids': target['id']})['statistics'])
        result = score(target, baseline, stats, config, as_of=as_of)
        self.assertEqual(result['status'], 'pending')
        self.assertIsNone(result['ratio'])

    def test_details_have_recalculable_reason_and_comparison_limits(self):
        html = card(self.store, self.vid, {})
        details = html[html.index('<details'):]
        self.assertIn('(3000 + 3000) ÷ 2 = 3000', details)
        self.assertIn('30000 ÷ 账号正常播放量 3000 = 10 倍', details)
        self.assertIn('目标本身不参与对照', details)
        self.assertIn('不保证同题材', details)
        self.assertIn('未对齐相同发布后时长', details)
        self.assertIn('不能证明选题造成播放增长、问价或成交', details)
        self.assertNotIn('问价', html[:html.index('<details')])

    def test_explanation_is_recomputed_even_when_saved_reason_is_old_or_wrong(self):
        self.store.state['results'][self.vid]['reason'] = '<script>untrusted</script>'
        html = card(self.store, self.vid, {})
        self.assertNotIn('untrusted', html)
        self.assertNotIn('<script>', html)
        self.assertIn('30000 ÷ 账号正常播放量 3000 = 10 倍', html)
        self.store.state['results'][self.vid].pop('reason')
        self.assertIn('30000 ÷ 账号正常播放量 3000 = 10 倍', card(self.store, self.vid, {}))


if __name__ == '__main__':
    unittest.main()
