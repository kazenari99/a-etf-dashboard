import json
import unittest
from pathlib import Path
from unittest.mock import patch

import numpy as np
import pandas as pd

import model
import radar

FIXTURE = json.loads((Path(__file__).parent / 'fixtures/us_model_parity.json').read_text())


class ModelTests(unittest.TestCase):
    def entries(self):
        return json.loads(json.dumps(FIXTURE['entries']))

    def test_pct_against_self_equals_pandas_rank(self):
        df = pd.DataFrame([[3, 1, 2, np.nan], [1, 1, 5, 2]], dtype=float)
        pd.testing.assert_frame_equal(model.pct_against(df, df), df.rank(axis=1, pct=True))

    def test_duplicate_exposure_does_not_stretch_scale(self):
        vals = pd.DataFrame([[0.10, 0.05, 0.01, 0.099]], columns=list('ABCD'))
        ref = vals.copy()
        ref['D'] = np.nan  # D duplicates A's theme, A represents it
        pct = model.pct_against(vals, ref)
        self.assertEqual(pct.at[0, 'C'], 1 / 3)  # C keeps its place on a 3-name scale
        self.assertAlmostEqual(pct.at[0, 'D'], 2.5 / 3)  # D placed between B and A

    def test_published_score_is_v1_without_overheat_penalty(self):
        entries = self.entries()
        rows, latest, regime = radar.analyze(entries)
        p = model.build_panel(entries, radar.BENCHMARK)
        v1 = model.score_panel(p, model.V1)['score']
        for r in (r for r in rows if r['eligible']):
            penalty = 8 if r['dist_ema_atr'] > 2.5 else 0
            self.assertAlmostEqual(r['score'], v1.at[latest, r['ticker']] + penalty, places=10)
            self.assertNotIn('score_v2', r)
        self.assertIn(regime['state'], ('risk_on', 'neutral', 'risk_off'))

    def test_overheated_name_gains_exactly_the_penalty(self):
        entries = self.entries()
        p = model.build_panel(entries, radar.BENCHMARK)
        p['dist_ema_atr'] = p['dist_ema_atr'].copy()
        p['dist_ema_atr'].iloc[-1, 0] = 3.0
        a = model.score_panel(p, model.V1)['score'].iloc[-1, 0]
        b = model.score_panel(p, model.PROD)['score'].iloc[-1, 0]
        self.assertAlmostEqual(b - a, 8.0)

    def test_equity_scope_leaves_bonds_unranked(self):
        entries = self.entries()
        p = model.build_panel(entries, '510300')
        out = model.score_panel(p, model.V1.variant('eq', rank_scope='equity'), {'510050': 'bond'})
        self.assertTrue(out['score']['510050'].isna().all())
        self.assertTrue(out['score']['510500'].notna().iloc[-1])

    def test_hysteresis_holds_strong_until_watch_fails(self):
        idx = ['d1', 'd2', 'd3']
        panel = {
            k: pd.DataFrame({'A': v}, index=idx)
            for k, v in dict(
                close=[10, 10, 10],
                dist_ema_atr=[1, 1, 1],
                r20=[0.1, -0.01, -0.01],
                r60=[0.1, 0.1, -0.1],
                r120=[0.1, 0.1, 0.1],
                sma50=[9, 9, 9],
            ).items()
        }
        panel['trend_aligned'] = pd.DataFrame({'A': [True, True, True]}, index=idx)
        panel['eligible'] = pd.DataFrame({'A': [True, True, True]}, index=idx)
        rs = pd.DataFrame({'A': [0.1, 0.1, 0.1]}, index=idx)
        plain = model._setups(panel, rs, False)['A'].tolist()
        held = model._setups(panel, rs, True)['A'].tolist()
        self.assertEqual(plain, ['Momentum', 'Pullback watch', 'Avoid / broken'])
        self.assertEqual(held, ['Momentum', 'Momentum', 'Avoid / broken'])

    @staticmethod
    def close_panel(series, n=200):
        idx = [f'd{i:03d}' for i in range(n)]
        return {'close': pd.DataFrame(series, index=idx), 'benchmark': 'B'}

    def test_rotation_quadrants_follow_relative_trend_and_its_direction(self):
        t = np.linspace(0, 1, 200)
        p = self.close_panel(
            {
                'B': np.full(200, 100.0),
                'UP': 100 * np.exp(0.4 * t**2),  # strong and accelerating
                'FADE': np.concatenate([np.linspace(100, 140, 185), np.linspace(140, 138, 15)]),
                'DOWN': 100 * np.exp(-0.4 * t**2),
                'REB': np.concatenate([np.linspace(140, 100, 192), np.linspace(100, 102, 8)]),
            }
        )
        x, y = model.rotation(p)
        last = {c: model.quadrant(x[c].iloc[-1], y[c].iloc[-1]) for c in ('UP', 'FADE', 'DOWN', 'REB')}
        self.assertEqual(last, {'UP': 'Leading', 'FADE': 'Weakening', 'DOWN': 'Lagging', 'REB': 'Improving'})
        q = model.quadrant_panel(x, y)
        self.assertEqual(q['UP'].iloc[-1], 'Leading')
        self.assertTrue(q['UP'].iloc[: model.ROT_BASE].isna().all())  # needs a full baseline first
        self.assertIsNone(model.quadrant(float('nan'), 1.0))
        # Causal: changing the last bar does not change earlier values.
        p2 = self.close_panel({k: v.copy() for k, v in p['close'].items()})
        p2['close'].iloc[-1, 1] *= 1.5
        x2, _ = model.rotation(p2)
        pd.testing.assert_series_equal(x['UP'].iloc[:-1], x2['UP'].iloc[:-1])

    def test_13612w_weights_recent_months_and_needs_a_year(self):
        n = 300
        c = np.full(n, 100.0)
        c[-21:] = 110.0  # +10% inside the last month (the bar 21 sessions back is still 100)
        p = self.close_panel({'A': c, 'B': np.full(n, 100.0)}, n)
        m = model.m13612w(p)
        self.assertAlmostEqual(m['A'].iloc[-1], (12 * 0.1 + 4 * 0.1 + 2 * 0.1 + 0.1) / 4)
        self.assertTrue(m['A'].iloc[:252].isna().all())

    def test_three_factor_prefers_lower_volatility_at_equal_returns(self):
        idx = ['d']
        panel = {
            'r120': pd.DataFrame({'A': [0.1], 'B': [0.1], 'C': [0.0]}, index=idx),
            'r60': pd.DataFrame({'A': [0.05], 'B': [0.05], 'C': [0.0]}, index=idx),
            'vol60': pd.DataFrame({'A': [0.1], 'B': [0.3], 'C': [0.2]}, index=idx),
        }
        ranked = pd.DataFrame(True, index=idx, columns=list('ABC'))
        s = model.three_factor(panel, ranked).iloc[0]
        self.assertGreater(s['A'], s['B'])
        self.assertGreater(s['B'], s['C'])

    def test_rows_carry_rotation_fields_and_benchmark_is_the_origin(self):
        rows, latest, _ = radar.analyze(self.entries())
        by = {r['ticker']: r for r in rows}
        self.assertEqual(by[radar.BENCHMARK]['rot_quadrant'], 'Benchmark')
        others = [r for r in rows if r['eligible'] and r['ticker'] != radar.BENCHMARK]
        self.assertTrue(others)
        for r in others:
            self.assertIn(r['rot_quadrant'], model.QUADRANTS)
            self.assertEqual(len(r['rot_tail']), len(radar.ROT_TAIL))
            self.assertAlmostEqual(r['rot_tail'][-1][0], round(r['rot_x'], 2))

    def test_premium_uses_close_on_nav_date(self):
        bars = [dict(date='2026-11-18', close=1.10), dict(date='2026-11-19', close=1.20)]
        self.assertAlmostEqual(radar.premium(bars, dict(date='2026-11-18', unit_nav=1.0)), 0.10)
        self.assertIsNone(radar.premium(bars, dict(date='2026-11-01', unit_nav=1.0)))
        self.assertIsNone(radar.premium(bars, None))

    def test_request_nav_picks_latest_valid(self):
        stamp = lambda d: int(pd.Timestamp(d, tz='Asia/Shanghai').timestamp() * 1000)
        payload = dict(
            code=0,
            data=dict(
                item=[
                    dict(nav_date=stamp('2026-11-17'), unit_nav=1.1),
                    dict(nav_date=stamp('2026-11-18'), unit_nav=1.2),
                    dict(nav_date=stamp('2026-11-19'), unit_nav=None),
                ]
            ),
        )
        with patch.object(radar, 'api_get', return_value=payload):
            self.assertEqual(radar.request_nav('513100', 'k'), dict(date='2026-11-18', unit_nav=1.2))

    def test_request_holdings_keeps_latest_report_sorted(self):
        stamp = lambda d: int(pd.Timestamp(d, tz='Asia/Shanghai').timestamp() * 1000)
        item = lambda name, weight, end, **k: dict(
            thscode='600519.SH', stock_name=name, hold_ratio=weight, asset_type='stock', end_date_ms=stamp(end), **k
        )
        payload = dict(
            code=0,
            data=dict(
                item=[
                    item('乙', 5.123, '2026-09-30'),
                    item('甲', 9.0, '2026-09-30'),
                    item('旧', 50.0, '2026-06-30'),
                    item('坏', None, '2026-09-30'),
                ]
            ),
        )
        with patch.object(radar, 'api_get', return_value=payload):
            got = radar.request_holdings('515170', 'k')
        self.assertEqual((got['date'], got['kind']), ('2026-09-30', 'stock'))
        self.assertEqual([(i['name'], i['weight']) for i in got['items']], [('甲', 9.0), ('乙', 5.12)])

    def test_request_holdings_no_data_is_an_answer_other_errors_are_not(self):
        with patch.object(radar, 'api_get', side_effect=radar.APIError(3002)):
            self.assertEqual(radar.request_holdings('518880', 'k'), dict(date=None, items=[]))
        with patch.object(radar, 'api_get', side_effect=radar.APIError(5001)), self.assertRaises(radar.APIError):
            radar.request_holdings('518880', 'k')

    def test_refresh_holdings_is_weekly_and_survives_failures(self):
        today = pd.Timestamp('2026-12-25').date()
        a, b, c = radar.ALL_CODES[:3]
        report = lambda date, checked: dict(date=date, kind='stock', items=[], checked=checked)
        cache = {
            a: dict(holdings=report('2026-09-30', '2026-12-20')),
            b: dict(holdings=report('2026-09-30', '2026-12-01')),
            c: dict(holdings=report('2026-09-30', '2026-12-01')),
        }
        entries = {code: {} for code in radar.ALL_CODES}
        replies = {b: dict(date='2026-06-30', kind='stock', items=[])}
        asked = []

        def reply(code, key):
            asked.append(code)
            if code in replies:
                return replies[code]
            raise radar.AuthError('HTTP 403')

        with patch.object(radar, 'request_holdings', side_effect=reply), patch.object(radar.time, 'sleep'):
            failed = radar.refresh_holdings(entries, cache, 'k', today)
        self.assertNotIn(a, asked)  # checked five days ago
        # An older report than the one already held never replaces it.
        self.assertEqual(entries[b]['holdings'], report('2026-09-30', '2026-12-25'))
        self.assertEqual(entries[c]['holdings'], cache[c]['holdings'])
        self.assertEqual(failed, radar.ALL_CODES[2:])
        self.assertEqual(len(asked), 4)  # b, then three failures in a row end the attempt

    def test_holdings_payload_hides_stale_and_impossible_reports(self):
        codes = radar.ALL_CODES[:5]
        held = lambda date, *weights: dict(
            holdings=dict(date=date, kind='stock', items=[dict(code='', name='甲', weight=w) for w in weights])
        )
        entries = dict(
            zip(
                codes,
                [
                    held('2026-09-30', 60.0, 9.5),
                    held('2021-09-30', 98.1),
                    held('2026-09-30', 85.7, 85.7),
                    held(None),
                    {},
                ],
                strict=True,
            )
        )
        shown = radar.holdings_payload(entries, '2026-12-25')
        self.assertEqual([shown.get(c, {}).get('status') for c in codes], ['ok', 'stale', 'invalid', 'none', None])
        self.assertNotIn('items', shown[codes[1]])


if __name__ == '__main__':
    unittest.main()
