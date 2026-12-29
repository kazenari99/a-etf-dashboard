import datetime as dt
import io
import json
import unittest
from unittest.mock import patch

import numpy as np

import radar
import strategy
from universe import ALL_CODES, CASH_ETF


def web_payload(code, market, days):
    rows = []
    for i, d in enumerate(days):
        t = int(dt.datetime.combine(d, dt.time(), radar.TZ).timestamp() * 1000)
        p = 1 + i * 0.01
        rows.append([t, p, p * 1.01, p * 0.99, p, 1000, 1e8])
    return {
        'status_code': 0,
        'data': {
            'quote_data': [
                {'code': code, 'market': market, 'data_fields': ['1', '7', '8', '9', '11', '13', '19'], 'value': rows}
            ]
        },
    }


class Response(io.BytesIO):
    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def trading_days(n, end):
    out, d = [], end
    while len(out) < n:
        if d.weekday() < 5:
            out.append(d)
        d -= dt.timedelta(days=1)
    return out[::-1]


class WebFallbackTests(unittest.TestCase):
    def test_parses_into_the_paid_api_row_shape(self):
        cutoff = dt.date(2026, 12, 25)
        days = trading_days(130, cutoff)
        body = json.dumps(web_payload('510300', '20', days)).encode()
        with (
            patch.object(radar, 'completed_cutoff', return_value=cutoff),
            patch('urllib.request.urlopen', return_value=Response(body)) as op,
        ):
            got = radar.request_history_web('510300')
        sent = json.loads(op.call_args[0][0].data)
        self.assertEqual(sent['adjust_type'], 'forward')
        self.assertEqual(sent['code_list'], [{'codes': ['510300'], 'market': '20'}])
        self.assertEqual(got['source'], radar.WEB_SOURCE)
        self.assertEqual(len(got['rows']), 130)
        self.assertEqual(set(got['rows'][0]), {'date', 'open', 'high', 'low', 'close', 'volume', 'turnover'})
        self.assertEqual(got['rows'][-1]['date'], cutoff.isoformat())

    def test_rejects_another_instrument_or_changed_columns(self):
        cutoff = dt.date(2026, 12, 25)
        days = trading_days(130, cutoff)
        wrong = web_payload('510500', '20', days)
        cols = web_payload('510300', '20', days)
        cols['data']['quote_data'][0]['data_fields'] = ['1', '7']
        for bad in (wrong, cols):
            with (
                patch.object(radar, 'completed_cutoff', return_value=cutoff),
                patch('urllib.request.urlopen', return_value=Response(json.dumps(bad).encode())),
                self.assertRaises(ValueError),
            ):
                radar.request_history_web('510300')

    def test_market_codes(self):
        self.assertEqual(radar.web_market('513100'), '20')
        self.assertEqual(radar.web_market('159915'), '36')
        for code in [*ALL_CODES, CASH_ETF[0]]:
            radar.web_market(code)  # every universe member is supported

    def test_build_falls_back_per_etf_and_says_so(self):
        cutoff = dt.date(2026, 12, 25)
        rows = [
            dict(date=d.isoformat(), open=1.0, high=1.0, low=1.0, close=1.0, volume=1, turnover=1e8)
            for d in trading_days(300, cutoff)
        ]
        fresh = lambda src: dict(rows=rows, source=src, adjustment='qfq', fetched_at='', request_id=None, cached=False)

        def paid(code, key):
            if code == '510300':
                raise RuntimeError('boom')
            return fresh('同花顺金融API')

        with (
            patch.object(radar, 'api_key', return_value='k'),
            patch.object(radar, 'request_history', side_effect=paid),
            patch.object(radar, 'request_history_web', return_value=fresh(radar.WEB_SOURCE)) as web,
            patch.object(radar, 'request_nav', side_effect=RuntimeError('skip')),
            patch.object(radar, 'refresh_holdings', return_value=[]),
            patch.object(radar, 'analyze_full', side_effect=RuntimeError('stop after fetch')),
            patch('time.sleep'),
        ):
            with self.assertRaises(RuntimeError):
                radar.build()
        web.assert_called_once_with('510300')


class RuleRankTests(unittest.TestCase):
    def test_table_rank_matches_the_rule_and_excludes_non_candidates(self):
        days = trading_days(400, dt.date(2026, 12, 25))
        rng = np.random.default_rng(5)
        entries = {}
        for code in [*ALL_CODES, CASH_ETF[0]]:
            c = np.exp(np.cumsum(rng.normal(0.0003, 0.012, len(days))))
            entries[code] = dict(
                rows=[
                    dict(date=d.isoformat(), open=v, high=v, low=v, close=v, volume=1, turnover=1e8)
                    for d, v in zip(days, c, strict=True)
                ]
            )
        rows, latest, _, _ = radar.analyze_full(entries)
        panel, _ = radar.prepare_panel(entries)
        top = [r['ticker'] for r in sorted((r for r in rows if r['rule_rank']), key=lambda r: r['rule_rank'])][:5]
        self.assertEqual(top, strategy.picks(panel, radar.ASSET_CLASS, latest))
        for r in rows:
            if radar.ASSET_CLASS.get(r['ticker'], 'equity') != 'equity':
                self.assertIsNone(r['rule_rank'])
