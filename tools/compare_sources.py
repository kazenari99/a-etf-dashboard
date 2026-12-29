"""One-off check: can Tonghuashun's public web K-line endpoint stand in for the paid API?

Fetches the same ETFs from both sources over the same window and compares, day by day,
the forward-adjusted close, the turnover and the 20/60/120-session returns the model ranks
on. Also fetches the web endpoint's unadjusted close, to tell which adjustment method the
paid API uses (proportional vs. the additive "raw/s - u" method the web endpoint documents
for funds). The README rule "never mix adjustment batches" means the fallback is usable
only if the forward-adjusted series agree.

Endpoint and request shape as documented by simonlin1212/a-stock-data (Apache-2.0),
SKILL.md section 1.9; this is an independent minimal client, not a copy of that code.

    HITHINK_API_KEY=... python tools/compare_sources.py [report.md]
"""

from __future__ import annotations

import datetime as dt
import json
import math
import sys
import time
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import radar  # noqa: E402

THS_URL = 'https://quota-h.10jqka.com.cn/fuyao/common_hq_aggr/quote/v1/single_kline'
CODES = ['510300', '510880', '515080', '512800', '511010', '513100', '513120', '518880', '159915', '511880']
DAYS = 400
TZ = dt.timezone(dt.timedelta(hours=8))


def ths_market(code):
    if code.startswith('5'):
        return '20'  # SSE ETF / LOF / REITs
    if code.startswith(('15', '16', '18')):
        return '36'  # SZSE funds
    raise ValueError(f'unsupported fund code {code}')


def ths_kline(code, adjust, start, end):
    """adjust: 'forward' (qfq), 'actual' (none) or 'backward' (hfq). Returns {date: row}."""
    body = {
        'code_list': [{'codes': [code], 'market': ths_market(code)}],
        'data_fields': ['1', '7', '8', '9', '11', '13', '19'],
        'trade_class': 'intraday',
        'time_period': 'day_1',
        'trade_date': -1,
        'begin_time': int(dt.datetime.combine(start, dt.time(), TZ).timestamp() * 1000),
        'end_time': int(dt.datetime.combine(end + dt.timedelta(days=1), dt.time(), TZ).timestamp() * 1000) - 1,
        'adjust_type': adjust,
    }
    req = urllib.request.Request(
        THS_URL,
        data=json.dumps(body).encode(),
        method='POST',
        headers={
            'Content-Type': 'application/json',
            'Referer': 'https://stock.10jqka.com.cn/',
            'User-Agent': 'Mozilla/5.0',
        },
    )
    with urllib.request.urlopen(req, timeout=40) as r:
        payload = json.load(r)
    if payload.get('status_code') != 0:
        raise RuntimeError(f'THS error: {str(payload)[:200]}')
    series = payload['data']['quote_data']
    if not series or (str(series[0].get('code')), str(series[0].get('market'))) != (code, ths_market(code)):
        raise RuntimeError(f'THS returned a different instrument for {code}')
    out = {}
    for bar in series[0].get('value') or []:
        day = dt.datetime.fromtimestamp(bar[0] / 1000, TZ).date().isoformat()
        out[day] = dict(zip(('open', 'high', 'low', 'close', 'volume', 'amount'), bar[1:7], strict=True))
    return out


def ret(closes, n):
    return closes[-1] / closes[-1 - n] - 1 if len(closes) > n else math.nan


def compare(code, key, cutoff):
    paid = {r['date']: r for r in radar.request_history(code, key, days=DAYS, min_bars=1)['rows']}
    start = dt.date.fromisoformat(min(paid))
    web_q = ths_kline(code, 'forward', start, cutoff)
    web_raw = ths_kline(code, 'actual', start, cutoff)
    days = sorted(set(paid) & set(web_q) & set(web_raw))
    if len(days) < 130:
        return dict(code=code, error=f'only {len(days)} common sessions')
    pq = [paid[d]['close'] for d in days]
    wq = [web_q[d]['close'] for d in days]
    wr = [web_raw[d]['close'] for d in days]
    rel = [abs(a / b - 1) for a, b in zip(pq, wq, strict=True)]
    # Ratio paid/web over time: constant if both use the same method; a step at each
    # ex-dividend date if one is proportional and the other additive.
    ratio = [a / b for a, b in zip(pq, wq, strict=True)]
    amount = [
        abs(paid[d]['turnover'] / web_q[d]['amount'] - 1)
        for d in days
        if isinstance(paid[d].get('turnover'), (int, float)) and web_q[d].get('amount')
    ]
    dist_days = sum(1 for a, b in zip(wr, wq, strict=True) if abs(a - b) > 1e-6)  # raw != qfq: before a distribution
    return dict(
        code=code,
        sessions=len(days),
        only_paid=len(set(paid) - set(web_q)),
        only_web=len(set(web_q) - set(paid)),
        close_max_rel=max(rel),
        close_days_over_1bp=sum(1 for x in rel if x > 1e-4),
        ratio_drift=max(ratio) / min(ratio) - 1,
        raw_differs=dist_days,
        amount_median_rel=sorted(amount)[len(amount) // 2] if amount else math.nan,
        amount_max_rel=max(amount) if amount else math.nan,
        **{f'r{n}_diff': ret(pq, n) - ret(wq, n) for n in (20, 60, 120)},
        last=days[-1],
    )


def fmt_pct(x, digits=3):
    return '—' if x is None or (isinstance(x, float) and math.isnan(x)) else f'{x * 100:.{digits}f}%'


def report(results):
    lines = [
        '# 数据源对比：同花顺金融 API vs 同花顺网页 K 线接口',
        '',
        f'- 生成时间：{dt.datetime.now(TZ).isoformat(timespec="seconds")}；每只取约 {DAYS} 个自然日',
        '- 收盘价都是前复权；“比值漂移”= 两源收盘价之比的最大/最小 - 1，为 0 说明复权方法相同，'
        '在分红日出现台阶说明一家按比例、一家等差。“网页原始≠前复权天数”> 0 表示区间内有分红/折算。',
        '',
        '| 代码 | 共同交易日 | 仅付费/仅网页 | 收盘最大相对差 | 差>0.01%天数 | 比值漂移 | 网页原始≠前复权天数 '
        '| 成交额中位差/最大差 | 20/60/120日收益差 |',
        '|---|---|---|---|---|---|---|---|---|',
    ]
    for r in results:
        if 'error' in r:
            lines.append(f'| {r["code"]} | 失败：{r["error"]} |||||||')
            continue
        lines.append(
            f'| {r["code"]} | {r["sessions"]} | {r["only_paid"]}/{r["only_web"]} | {fmt_pct(r["close_max_rel"])} '
            f'| {r["close_days_over_1bp"]} | {fmt_pct(r["ratio_drift"])} | {r["raw_differs"]} '
            f'| {fmt_pct(r["amount_median_rel"], 2)}/{fmt_pct(r["amount_max_rel"], 2)} '
            f'| {fmt_pct(r["r20_diff"], 2)} / {fmt_pct(r["r60_diff"], 2)} / {fmt_pct(r["r120_diff"], 2)} |'
        )
    ok = [r for r in results if 'error' not in r]
    worst_ret = max(
        (abs(r[f'r{n}_diff']) for r in ok for n in (20, 60, 120) if not math.isnan(r[f'r{n}_diff'])), default=math.nan
    )
    lines += [
        '',
        f'- 成功 {len(ok)}/{len(results)} 只；收盘最大相对差 {fmt_pct(max((r["close_max_rel"] for r in ok), default=math.nan))}；'
        f'比值漂移最大 {fmt_pct(max((r["ratio_drift"] for r in ok), default=math.nan))}；收益差最大 {fmt_pct(worst_ret, 3)}',
    ]
    return '\n'.join(lines) + '\n'


def main():
    key = radar.api_key()
    cutoff = radar.completed_cutoff()
    results = []
    for code in CODES:
        try:
            results.append(compare(code, key, cutoff))
        except Exception as exc:  # report every code, even when one source fails
            results.append(dict(code=code, error=f'{type(exc).__name__}: {str(exc)[:120]}'))
        print(json.dumps(results[-1], ensure_ascii=False, default=str), flush=True)
        time.sleep(1)
    text = report(results)
    out = Path(sys.argv[1] if len(sys.argv) > 1 else 'reports/source_comparison.md')
    out.parent.mkdir(exist_ok=True)
    out.write_text(text, encoding='utf-8')
    print(text)


if __name__ == '__main__':
    main()
