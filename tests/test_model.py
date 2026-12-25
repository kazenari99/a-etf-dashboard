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


if __name__ == '__main__':
    unittest.main()
