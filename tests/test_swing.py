import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

import backtest
import swing

T0_CODE = '513100'  # 纳指ETF: cross-border, T+0
T1_CODE = '512760'  # 芯片ETF: domestic equity, T+1
NO_COST = swing.BASE.variant('test', cost=0.0)


def toy_panel(bars, codes=(T1_CODE,), focus_day=1, atr=0.1, pivot=10.0):
    """Hand-built panel: every code gets the same `bars` [(open, high, low, close), ...] and
    qualifies for the focus list only at `focus_day`. Trigger = pivot + 0.1 ATR = 10.01, R = 0.06."""
    n = len(bars)
    dates = list(pd.bdate_range('2025-01-02', periods=n).strftime('%Y-%m-%d'))
    cols = ['510300', *codes]

    def frame(bench, value):
        data = {'510300': [bench] * n if np.isscalar(bench) else bench}
        for c in codes:
            data[c] = [value] * n if np.isscalar(value) else value
        return pd.DataFrame(data, index=dates)[cols]

    o, h, lo, c = (list(x) for x in zip(*bars, strict=True))
    vars_ = [-1.0] * n
    vars_[focus_day] = 1.0
    return dict(
        open=frame(1.0, o),
        high=frame(1.0, h),
        low=frame(1.0, lo),
        close=frame(1.0, c),
        atr=frame(0.01, atr),
        ext50=frame(1.0, 2.0),
        sma_exit=frame(0.0, 0.0),
        sma20=frame(0.5, 0.0),
        sma200=frame(1.0, 1.0),
        sma200_prev=frame(1.0, 1.0),
        adr5=frame(0.01, 0.01),
        adr20=frame(0.02, 0.02),
        vars=frame(0.0, vars_),
        pivot_high=frame(1.0, pivot),
        eligible=frame(True, True),
        adtv20=frame(1e9, 1e9),
        calendar=dates,
        benchmark='510300',
    )


QUIET = (9.9, 9.95, 9.85, 9.9)
HOLD = (10.10, 10.20, 10.08, 10.15)  # above every stop of the entries below


@patch.object(swing, 'MIN_NAMES', 1)
class SwingSimulationTests(unittest.TestCase):
    def test_three_stops_cap_the_loss_at_two_thirds_r(self):
        # T+0 ETF: filled at 10.01, the day's low 9.90 takes all three stops (9.99 / 9.97 / 9.95).
        p = toy_panel([QUIET, QUIET, (9.99, 10.05, 9.90, 9.95), QUIET], codes=(T0_CODE,))
        sim = swing.simulate(p, NO_COST, added={})
        self.assertEqual(len(sim['trades']), 1)
        t = sim['trades'][0]
        self.assertAlmostEqual(t['entry'], 10.01)
        self.assertAlmostEqual(t['r'], -2 / 3, places=6)
        self.assertEqual(t['stops_hit'], 3)
        one = swing.simulate(p, NO_COST.variant('one', stops=(1.0,)), added={})
        self.assertAlmostEqual(one['trades'][0]['r'], -1.0, places=6)

    def test_t1_etf_cannot_stop_out_on_the_buy_day(self):
        bars = [QUIET, QUIET, (9.99, 10.05, 9.90, 9.95), (10.02, 10.10, 10.00, 10.05)]
        sim = swing.simulate(toy_panel(bars, codes=(T1_CODE,)), NO_COST, added={})
        self.assertEqual(sim['trades'], [])
        self.assertEqual([x['code'] for x in sim['open']], [T1_CODE])
        # Next morning's gap below every stop sells at the open: the loss exceeds -2/3 R.
        bars[3] = (9.80, 9.85, 9.70, 9.75)
        t = swing.simulate(toy_panel(bars, codes=(T1_CODE,)), NO_COST, added={})['trades'][0]
        self.assertAlmostEqual(t['r'], (9.80 - 10.01) / 0.06, places=6)

    def test_gap_above_trigger_is_not_chased(self):
        bars = [QUIET, QUIET, (10.05, 10.20, 10.04, 10.15), HOLD]
        self.assertEqual(swing.simulate(toy_panel(bars), NO_COST, added={})['open'], [])
        chased = swing.simulate(toy_panel(bars), NO_COST.variant('chase', chase_gaps=True), added={})
        self.assertAlmostEqual(chased['open'][0]['entry'], 10.05)

    def test_fill_far_above_the_open_is_skipped(self):
        # Open 9.90 -> trigger 10.01 is 0.11 above the open, more than 0.6 ATR (0.06).
        bars = [QUIET, QUIET, (9.90, 10.05, 9.90, 10.0), HOLD]
        self.assertEqual(swing.simulate(toy_panel(bars), NO_COST, added={})['open'], [])
        loose = swing.simulate(toy_panel(bars), NO_COST.variant('no lod', lod_atr=None), added={})
        self.assertEqual(len(loose['open']), 1)

    def test_stops_move_to_breakeven_after_t_plus_3(self):
        up = (10.05, 10.10, 10.02, 10.08)
        bars = [QUIET, QUIET, (10.0, 10.05, 10.0, 10.03), up, up, up, (10.03, 10.05, 10.00, 10.02)]
        t = swing.simulate(toy_panel(bars, codes=(T0_CODE,)), NO_COST, added={})['trades'][0]
        self.assertEqual(t['sessions'], 4)
        self.assertEqual(t['exit'], 'breakeven')
        self.assertAlmostEqual(t['r'], 0.0, places=6)

    def test_ten_ma_exit_after_t_plus_3(self):
        up = (10.05, 10.10, 10.02, 10.08)
        bars = [QUIET, QUIET, (10.0, 10.05, 10.0, 10.03), up, up, up, up, (10.20, 10.25, 10.15, 10.2)]
        p = toy_panel(bars, codes=(T0_CODE,))
        p['sma_exit'].iloc[5:, 1] = 10.09  # close 10.08 below the 10-MA at T+3 -> sell at the next open
        t = swing.simulate(p, NO_COST, added={})['trades'][0]
        self.assertEqual((t['exit'], t['exit_date']), ('ma', p['calendar'][6]))
        self.assertAlmostEqual(t['r'], (10.05 - 10.01) / 0.06, places=6)

    def test_at_most_three_new_positions_per_session(self):
        codes = ('512760', '512480', '159995', '588000', '512100')
        bars = [QUIET, QUIET, (10.0, 10.05, 10.0, 10.03), HOLD]
        cfg = NO_COST.variant('small', max_weight=0.1)
        self.assertEqual(len(swing.simulate(toy_panel(bars, codes=codes), cfg, added={})['open']), 3)
        free = cfg.variant('free', max_new=None)
        self.assertEqual(len(swing.simulate(toy_panel(bars, codes=codes), free, added={})['open']), 5)

    def test_size_follows_risk_and_cap(self):
        bars = [QUIET, QUIET, (10.0, 10.05, 10.0, 10.03), HOLD]
        uncapped = NO_COST.variant('big', max_weight=1.0, risk=0.001)
        t = swing.simulate(toy_panel(bars), uncapped, added={})
        self.assertAlmostEqual(t['exposure'].iloc[1], 0.001 / 0.06 * 10.03, places=3)  # entry-day close
        capped = swing.simulate(toy_panel(bars), NO_COST, added={})  # 1% risk wants 167% -> capped at 25%
        self.assertAlmostEqual(capped['exposure'].iloc[1], 0.25 * 10.03 / 10.01, places=3)

    def test_market_gate_blocks_new_entries(self):
        bars = [QUIET, QUIET, (10.0, 10.05, 10.0, 10.03), HOLD]
        p = toy_panel(bars)
        p['sma20'].iloc[:, 0] = 2.0  # benchmark below its 20-MA
        self.assertEqual(swing.simulate(p, NO_COST, added={})['open'], [])
        self.assertEqual(len(swing.simulate(p, NO_COST.variant('off', market_gate=False), added={})['open']), 1)


class SwingIndicatorTests(unittest.TestCase):
    def rows(self, n=260, seed=1):
        rng = np.random.default_rng(seed)
        c = 10 * np.exp(np.cumsum(rng.normal(0.0005, 0.012, n)))
        dates = pd.bdate_range('2024-01-02', periods=n).strftime('%Y-%m-%d')
        o = c * (1 + rng.normal(0, 0.003, n))
        return [
            dict(date=d, open=a, high=max(a, b) * 1.006, low=min(a, b) * 0.994, close=b, volume=1, turnover=t)
            for d, a, b, t in zip(dates, o, c, rng.uniform(5e7, 2e8, n), strict=True)
        ]

    def test_indicators_are_causal(self):
        rows = self.rows()
        full = swing.indicators(rows)
        for k in (220, 240):
            part = swing.indicators(rows[:k])
            pd.testing.assert_series_equal(part.iloc[-1], full.iloc[k - 1], check_names=False)

    def test_atr_multiple_from_50ma(self):
        ind = swing.indicators(self.rows()).iloc[-1]
        sma50 = pd.Series([r['close'] for r in self.rows()]).iloc[-50:].mean()
        c = ind['close']
        self.assertAlmostEqual(ind['ext50'], ((c - sma50) / sma50) / (ind['atr'] / c), places=9)

    def test_settlement_classes(self):
        self.assertTrue(swing.same_day_sellable('513100'))  # 纳指
        self.assertTrue(swing.same_day_sellable('518880'))  # 黄金
        self.assertFalse(swing.same_day_sellable('512760'))  # 芯片

    def test_pipeline_on_synthetic_data(self):
        entries, asset, _ = backtest.synthetic(n=30, days=600, seed=5)
        cfgs = [swing.BASE, swing.VARIANTS[-1]]
        res = swing.run(entries, asset, {c: '境内' for c in asset}, variants=cfgs, added={})
        self.assertEqual([v['name'] for v in res['variants']], [c.name for c in cfgs])
        self.assertGreater(res['variants'][1]['trades']['n'], res['variants'][0]['trades'].get('n', 0))
        text = swing.report(res, 'test')
        self.assertIn('方案对比', text)
        self.assertIn('焦点名单', text)


if __name__ == '__main__':
    unittest.main()
