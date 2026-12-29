"""Walk-forward evaluation of the momentum model and its candidate changes.

    python backtest.py --fetch      # pull ~5 years of daily bars (batch endpoint, 10 per call), then evaluate
    python backtest.py              # re-evaluate from data_cache/backtest_klines.json
    python backtest.py --synthetic  # pipeline check on generated data (no network)

Writes reports/backtest.md and reports/backtest.json. Every config is scored with
model.score_panel and evaluated on the same set of names and dates, so differences come
from the model, not from the sample.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import time
from pathlib import Path
from statistics import NormalDist

import numpy as np
import pandas as pd

import model
import radar
import strategy
from universe import ALL_CODES, ASSET_CLASS, CLUSTERS, UNIVERSE_VERSION

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / 'data_cache/backtest_klines.json'
HORIZONS = (5, 20)
TOP_N = 10
MIN_NAMES = 20
EVAL_MIN_ADTV = 2e7  # evaluate on names that are tradeable in size (yuan/day)
# Weekly-rule robustness (section 6 of the report).
GRID_SKIP = (0, 3, 5, 10, 20)
GRID_TOP = (3, 5, 10)
COSTS = (0.001, 0.002, 0.003)  # per side
TRIALS = 40  # approaches tried across the three analysis rounds before freezing v2 (README)
SUBSAMPLE_DROP = 0.3  # share of candidates removed in each universe-subsample run
BUFFERS = (0, 1, 2, 3, 5)  # research: keep a held name while it ranks within top 5 + k
CORR_CAPS = (None, 0.95, 0.90, 0.85, 0.80, 0.70)  # research: skip picks this correlated with a better one

V1 = model.V1
CONFIGS = [
    V1,
    model.PROD,
    V1.variant('v1 无加减分', trend_bonus=0, rs_bonus=0, overheat_penalty=0),
    V1.variant('v1 + 跳过近5日', skip_recent=5),
    V1.variant('v1 + 风险调整', risk_adjust=True),
    V1.variant('v1 + 连续过热扣分', overheat='linear'),
    V1.variant('v1 + 仅权益排名', rank_scope='equity'),
    V1.variant('v1 + 同类去重', dedupe=True),
    V1.variant('v1 + 3日平滑', smooth=3),
    V1.variant('v1 + 状态缓冲', hysteresis=True),
    model.V2,
]


def _rotation_filter(panel, prod, common):
    """PROD score, but names outside Leading/Improving vs the benchmark rank below every name
    inside: a filter, evaluated on the same sample (top 10 drawn from Leading/Improving first)."""
    q = model.quadrant_panel(*model.rotation(panel))
    return prod['score'].where(q.isin(['Leading', 'Improving']), prod['score'] - 1000)


# Reference rows from other ETF momentum trackers (2026-12). Not production candidates
# unless they pass verdict(); setups shown for them are PROD's.
EXTRAS = (
    ('PROD + 仅领先/改善', dict(filter='rotation vs 510300 in Leading/Improving'), _rotation_filter),
    (
        '三因子（收益+低波动）',
        dict(score='40% r120 + 30% r60 + 30% low vol60 ranks'),
        lambda panel, prod, common: model.three_factor(panel, common),
    ),
    (
        '13612W 动量',
        dict(score='(12*r1m + 4*r3m + 2*r6m + r12m) / 4'),
        lambda panel, prod, common: model.m13612w(panel),
    ),
)


# ---------------------------------------------------------------- data
def fetch(years=5):
    """Batch endpoint first (10 codes per call); if the key lacks permission for it,
    fall back to the single-ETF endpoint that production already uses."""
    key = radar.api_key()
    cutoff = radar.completed_cutoff()
    days = 365 * years - 2  # API window is at most 5 natural years
    start = dt.datetime.combine(cutoff - dt.timedelta(days=days), dt.time(), radar.TZ)
    end = dt.datetime.combine(cutoff, dt.time(23, 59, 59), radar.TZ)
    codes = list(ALL_CODES)
    entries = {}
    batch = True
    for i in range(0, len(codes), 10):
        chunk = codes[i : i + 10]
        if batch:
            try:
                p = radar.api_get(
                    '/api/fund/market/historical-batch',
                    dict(
                        thscodes=','.join(radar.thscode_of(c) for c in chunk),
                        interval='1d',
                        start=int(start.timestamp() * 1000),
                        end=int(end.timestamp() * 1000),
                    ),
                    key,
                )
            except radar.APIError as exc:
                if exc.code not in radar.AUTH_API_CODES:
                    raise
                print(f'批量接口不可用（业务码 {exc.code}），改用单只接口逐只获取', flush=True)
                batch = False
            else:
                groups = {g.get('thscode'): g.get('item') or [] for g in (p.get('data') or {}).get('item') or []}
                for c in chunk:
                    rows = radar.normalize(groups.get(radar.thscode_of(c), []), cutoff)
                    entries[c] = dict(rows=rows, source='同花顺金融API', adjustment='qfq')
                    print(f'{c} {len(rows)} bars', flush=True)
                time.sleep(0.4)
                continue
        for c in chunk:
            try:
                rows = radar.request_history(c, key, days=days, min_bars=1)['rows']
            except radar.APIError as exc:
                if exc.code in radar.AUTH_API_CODES:
                    raise RuntimeError(
                        f'单只接口也返回业务码 {exc.code}：key 无效或没有行情权限，请在同花顺 API Key 管理页检查。'
                    ) from None
                raise
            except ValueError as exc:
                print(f'{c} 无数据：{exc}', flush=True)
                rows = []
            entries[c] = dict(rows=rows, source='同花顺金融API', adjustment='qfq')
            print(f'{c} {len(rows)} bars', flush=True)
            time.sleep(0.4)
    CACHE.parent.mkdir(exist_ok=True)
    CACHE.write_text(
        json.dumps(
            dict(
                fetched_at=dt.datetime.now(radar.TZ).isoformat(timespec='seconds'),
                universe_version=UNIVERSE_VERSION,
                entries=entries,
            ),
            ensure_ascii=False,
        )
    )
    return entries


def synthetic(n=40, days=900, effect=1.0, seed=7):
    """Random walks whose drift is persistent, so momentum has a known positive edge.
    effect=0 gives pure noise (IC should be ~0)."""
    rng = np.random.default_rng(seed)
    dates = pd.bdate_range('2022-01-03', periods=days).strftime('%Y-%m-%d')
    codes = [radar.BENCHMARK] + [f'9{i:05d}' for i in range(1, n)]
    entries = {}
    for code in codes:
        drift = np.zeros(days)
        for t in range(1, days):
            drift[t] = 0.995 * drift[t - 1] + rng.normal(0, 0.00012)
        ret = effect * drift + rng.normal(0, 0.015, days)
        close = 2 * np.exp(np.cumsum(ret))
        spread = np.abs(rng.normal(0, 0.006, days)) * close
        rows = [
            dict(
                date=d,
                open=float(c),
                high=float(c + s),
                low=float(max(c - s, 0.01)),
                close=float(c),
                volume=1e6,
                turnover=float(rng.uniform(3e7, 3e8)),
            )
            for d, c, s in zip(dates, close, spread, strict=True)
        ]
        entries[code] = dict(rows=rows)
    asset = {c: 'equity' for c in codes}
    clusters = {'dup': codes[1:3]}
    return entries, asset, clusters


# ---------------------------------------------------------------- evaluation
def _rank_ic(scores, fwd):
    s, f = scores.rank(axis=1), fwd.where(scores.notna()).rank(axis=1)
    s = s.where(f.notna())
    sc, fc = s.sub(s.mean(axis=1), axis=0), f.sub(f.mean(axis=1), axis=0)
    den = np.sqrt((sc**2).sum(axis=1) * (fc**2).sum(axis=1))
    return ((sc * fc).sum(axis=1) / den.replace(0, np.nan)).where(s.notna().sum(axis=1) >= MIN_NAMES)


def _buckets(scores, fwd):
    """Per date: rank within names that have both a score and a forward return."""
    m = scores.notna() & fwd.notna()
    n = m.sum(axis=1)
    rank = scores.where(m).rank(axis=1, method='first')
    return m, n, rank


def _quintiles(scores, fwd):
    m, n, rank = _buckets(scores, fwd)
    q = np.floor((rank - 1).mul(5).div(n, axis=0))
    f = fwd.where(m)
    out = pd.DataFrame({f'Q{i + 1}': f.where(q == i).mean(axis=1) for i in range(5)})
    return out.where(n >= MIN_NAMES)


def _top(scores, fwd):
    m, n, rank = _buckets(scores, fwd)
    top = rank.gt(n - TOP_N, axis=0) & m
    f = fwd.where(m)
    excess = (f.where(top).mean(axis=1) - f.mean(axis=1)).where(n >= MIN_NAMES)
    valid = (n >= MIN_NAMES).to_numpy()
    t = top.to_numpy()
    keep = valid[1:] & valid[:-1]
    churn = 1 - (t[1:] & t[:-1]).sum(axis=1)[keep] / TOP_N
    return excess, (float(churn.mean()) if len(churn) else None)


def _tstat(series, step):
    x = series.dropna().iloc[::step]
    return float(x.mean() / x.std(ddof=1) * math.sqrt(len(x))) if len(x) > 2 and x.std(ddof=1) > 0 else None


def evaluate(entries, asset_class=ASSET_CLASS, clusters=CLUSTERS, benchmark=radar.BENCHMARK):
    panel = model.build_panel(entries, benchmark)
    close = panel['close']
    fwd = {k: close.shift(-k) / close - 1 for k in HORIZONS}
    equity = np.array([asset_class.get(t, 'equity') == 'equity' for t in close.columns])
    common = panel['eligible'] & equity & (panel['adtv20'] >= EVAL_MIN_ADTV)
    regime = model.regime(panel, asset_class)['state']
    years = pd.Series(pd.to_datetime(close.index).year, index=close.index)
    runs = []
    for cfg in CONFIGS:
        out = model.score_panel(panel, cfg, asset_class, clusters)
        runs.append((cfg.name, {k: v for k, v in cfg.__dict__.items() if k != 'name'}, out['score'], out['setup']))
    if EXTRAS:
        prod = model.score_panel(panel, model.PROD, asset_class, clusters)
        runs += [(name, desc, fn(panel, prod, common), prod['setup']) for name, desc, fn in EXTRAS]
    results = []
    for name, config, score, setup_panel in runs:
        scores = score.where(common)
        res = dict(name=name, config=config)
        for k in HORIZONS:
            ic = _rank_ic(scores, fwd[k])
            qs = _quintiles(scores, fwd[k])
            spread = qs['Q5'] - qs['Q1']
            excess, churn = _top(scores, fwd[k])
            res[f'h{k}'] = dict(
                days=int(ic.notna().sum()),
                ic_mean=float(ic.mean()),
                ic_ir=float(ic.mean() / ic.std()) if ic.std() else None,
                ic_t=_tstat(ic, k),
                ic_positive=float((ic.dropna() > 0).mean()),
                quintiles={c: float(qs[c].mean()) for c in qs},
                q5_q1=float(spread.mean()),
                q5_q1_t=_tstat(spread, k),
                top_excess=float(excess.mean()),
                top_excess_t=_tstat(excess, k),
                top_churn=churn,
                ic_by_year={int(y): float(v) for y, v in ic.groupby(years).mean().dropna().items()},
                ic_by_regime={s: float(v) for s, v in ic.groupby(regime).mean().dropna().items()},
                top_excess_by_regime={s: float(v) for s, v in excess.groupby(regime).mean().dropna().items()},
            )
        # Do the labels separate future returns? Excess 20-day return vs the common set.
        setup = setup_panel.where(common)
        f20 = fwd[20].where(common)
        ex = f20.sub(f20.mean(axis=1), axis=0)
        res['setups'] = {
            s: dict(
                share=float((setup == s).sum().sum() / common.sum().sum()),
                excess20=float(ex.where(setup == s).stack().mean()),
            )
            for s in ('Momentum', 'Strong / wait pullback', 'Pullback watch', 'Avoid / broken')
        }
        strong = setup.isin(model.STRONG) & common
        res['strong_entries_per_day'] = float((strong & ~strong.shift(1, fill_value=False)).sum(axis=1).iloc[1:].mean())
        results.append(res)
    daily = close.pct_change().iloc[-250:]
    corr = daily.corr(min_periods=120)
    pairs = sorted(
        (
            (a, b, float(corr.at[a, b]))
            for i, a in enumerate(corr.columns)
            for b in corr.columns[i + 1 :]
            if pd.notna(corr.at[a, b]) and corr.at[a, b] >= 0.9
        ),
        key=lambda x: -x[2],
    )
    cal = panel['calendar']
    rule = rule_backtest(panel, asset_class)
    valid = common.sum(axis=1) >= MIN_NAMES
    span = (valid[valid].index[0], valid[valid].index[-1]) if valid.any() else (None, None)
    return dict(
        generated=dt.datetime.now(radar.TZ).isoformat(timespec='seconds'),
        calendar=[cal[0], cal[-1]] if cal else None,
        eval_span=list(span),
        names=int(common.any().sum()),
        eval_min_adtv=EVAL_MIN_ADTV,
        top_n=TOP_N,
        regime_share={k: float(v) for k, v in regime[valid].value_counts(normalize=True).items()},
        configs=results,
        high_corr_pairs=pairs[:30],
        rule=rule,
    )


def sharpe_moments(returns):
    """Per-period Sharpe ratio, skewness and (non-excess) kurtosis of a return series."""
    r = pd.Series(returns).dropna()
    sd = r.std(ddof=1)
    return dict(
        sr=float(r.mean() / sd) if sd > 0 else 0.0, skew=float(r.skew()), kurt=float(r.kurt() + 3), n=int(len(r))
    )


def deflated_sharpe(returns, trial_srs, trials):
    """Probabilistic and deflated Sharpe ratio (Bailey & Lopez de Prado, 2014).

    psr: probability that the true per-period Sharpe exceeds 0 given skew/kurtosis.
    dsr: same, against the Sharpe the best of `trials` independent zero-skill attempts would
         reach, with the cross-trial Sharpe variance estimated from `trial_srs` (the
         parameter grid). Grid variants are correlated, so this variance, and with it the
         deflation, is if anything understated."""
    m = sharpe_moments(returns)
    sr, n = m['sr'], m['n']
    if n < 3:
        return None
    z = NormalDist()
    var = float(np.var(trial_srs, ddof=1)) if len(trial_srs) > 1 else 0.0
    gamma = 0.5772156649
    sr0 = (
        math.sqrt(var) * ((1 - gamma) * z.inv_cdf(1 - 1 / trials) + gamma * z.inv_cdf(1 - 1 / (trials * math.e)))
        if trials > 1
        else 0.0
    )
    den = math.sqrt(max(1 - m['skew'] * sr + (m['kurt'] - 1) / 4 * sr**2, 1e-12))
    prob = lambda b: z.cdf((sr - b) * math.sqrt(n - 1) / den)
    return dict(
        sr_annual=sr * math.sqrt(252),
        sr0_annual=sr0 * math.sqrt(252),
        psr=prob(0.0),
        dsr=prob(sr0),
        trials=trials,
        grid=len(trial_srs),
        skew=m['skew'],
        kurt=m['kurt'],
        n=n,
    )


def robustness(panel, asset_class, start, runs=100, seed=1):
    """Parameter grid, cost sensitivity, universe subsampling and the deflated Sharpe."""
    grid = []
    for skip in GRID_SKIP:
        sig = strategy.signal(panel, skip)
        for n in GRID_TOP:
            sim = strategy.simulate(panel, asset_class, start, n=n, sig=sig)
            if len(sim['returns']) < 60:
                continue
            st = strategy.stats(sim['returns'])
            grid.append(
                dict(
                    skip=skip,
                    top=n,
                    cagr=st['cagr'],
                    mdd=st['mdd'],
                    sharpe=st['sharpe'],
                    sr=sharpe_moments(sim['returns'])['sr'],
                    current=(skip == strategy.SKIP and n == strategy.TOP_N),
                )
            )
    costs = []
    for c in COSTS:
        sim = strategy.simulate(panel, asset_class, start, cost=c)
        st = strategy.stats(sim['returns'])
        costs.append(dict(cost=c, cagr=st['cagr'], mdd=st['mdd']))
    # Universe subsampling: how much does the result depend on which ETFs were hand-picked?
    rng = np.random.default_rng(seed)
    pool = [t for t in panel['close'].columns if asset_class.get(t, 'equity') == 'equity' and t != strategy.BENCHMARK]
    sub = []
    for _ in range(runs):
        drop = set(rng.choice(pool, size=int(len(pool) * SUBSAMPLE_DROP), replace=False))
        ac = dict(asset_class) | {t: 'excluded' for t in drop}
        sim = strategy.simulate(panel, ac, start)
        a, b = strategy.stats(sim['returns'])['cagr'], strategy.stats(sim['equal_weight'])['cagr']
        if a is not None and b is not None:
            sub.append((a, a - b))
    sim = strategy.simulate(panel, asset_class, start)
    q = lambda xs, p: float(np.percentile(xs, p))
    cagrs = [g['cagr'] for g in grid if g['cagr'] is not None]
    return dict(
        grid=grid,
        grid_range=[min(cagrs), max(cagrs)] if cagrs else None,
        costs=costs,
        subsample=dict(
            runs=len(sub),
            drop=SUBSAMPLE_DROP,
            cagr_p5=q([x for x, _ in sub], 5),
            cagr_median=q([x for x, _ in sub], 50),
            cagr_p95=q([x for x, _ in sub], 95),
            excess_p5=q([y for _, y in sub], 5),
            excess_median=q([y for _, y in sub], 50),
            beats_equal_weight=float(np.mean([y > 0 for _, y in sub])),
        )
        if sub
        else None,
        deflated=deflated_sharpe(sim['returns'], [g['sr'] for g in grid], TRIALS),
    )


def holding_corr(panel, holdings, window=strategy.CORR_WINDOW):
    """Mean pairwise daily-return correlation of each week's picks over the window before it."""
    ret = panel['close'].pct_change(fill_method=None)
    pos = {d: i for i, d in enumerate(ret.index)}
    vals = []
    for date, codes in holdings:
        if len(codes) < 2:
            continue
        i = pos[date]
        c = ret[codes].iloc[max(0, i - window + 1) : i + 1].corr().to_numpy()
        vals.append(float(np.nanmean(c[np.triu_indices(len(codes), 1)])))
    return float(np.mean(vals)) if vals else None


def corr_caps(panel, asset_class, start):
    """Same rule with a correlation cap on the picks; None is rule v2 as frozen."""
    out = []
    for cap in CORR_CAPS:
        sim = strategy.simulate(panel, asset_class, start, max_corr=cap)
        if len(sim['returns']) < 60:
            continue
        st = strategy.stats(sim['returns'])
        r = sim['returns']
        years = pd.Series(pd.to_datetime(r.index).year, index=r.index)
        yearly = (1 + r).groupby(years).prod() - 1
        out.append(
            dict(
                cap=cap,
                cagr=st['cagr'],
                vol=st['vol'],
                sharpe=st['sharpe'],
                mdd=st['mdd'],
                worst_year=float(yearly.min()),
                turnover=float(sim['turnover'] / (len(r) / 252)),
                corr=holding_corr(panel, sim['holdings']),
                names=len({c for _, cs in sim['holdings'] for c in cs}),
            )
        )
    return out


def buffers(panel, asset_class, start):
    """Same rule with a retention buffer; 0 is rule v2 as frozen. Also at double cost."""
    out = []
    for k in BUFFERS:
        row = dict(buffer=k)
        for label, c in (('', strategy.COST), ('_2x', 2 * strategy.COST)):
            sim = strategy.simulate(panel, asset_class, start, cost=c, buffer=k)
            st = strategy.stats(sim['returns'])
            row |= {f'cagr{label}': st['cagr'], f'mdd{label}': st['mdd'], f'sharpe{label}': st['sharpe']}
            if not label:
                row['turnover'] = float(sim['turnover'] / (len(sim['returns']) / 252))
                r = sim['returns']
                years = pd.Series(pd.to_datetime(r.index).year, index=r.index)
                row['by_year'] = {int(y): float(v) for y, v in ((1 + r).groupby(years).prod() - 1).items()}
        out.append(row)
    return out


def rule_backtest(panel, asset_class, start=None, random_runs=200, seed=0):
    """Portfolio-level test of strategy.py's weekly rule against the benchmark, the
    equal-weight candidate set and random 5-name picks from the same candidates."""
    cal = panel['calendar']
    have = strategy.signal(panel).notna().sum(axis=1)
    first = next((d for d in cal if have.get(d, 0) >= MIN_NAMES), None)
    start = start or first
    if start is None:
        return None
    sim = strategy.simulate(panel, asset_class, start)
    if len(sim['returns']) < 60:
        return None
    years = pd.Series(pd.to_datetime(sim['returns'].index).year, index=sim['returns'].index)
    by = lambda r: {int(y): float(v) for y, v in ((1 + r).groupby(years).prod() - 1).items()}
    # Random picks: same candidates, schedule, next-open execution and costs.
    rng = np.random.default_rng(seed)
    rand = []
    for _ in range(random_runs):
        noise = pd.DataFrame(
            rng.random(panel['close'].shape), index=panel['close'].index, columns=panel['close'].columns
        )
        noise = noise.where(strategy.signal(panel).notna())
        rand.append(strategy.stats(strategy.simulate(panel, asset_class, start, sig=noise)['returns'])['cagr'])
    rand = np.array([r for r in rand if r is not None])
    st = strategy.stats(sim['returns'])
    legacy = strategy.stats(strategy.simulate(panel, asset_class, start, sig=strategy.near_high(panel))['returns'])
    return dict(
        legacy=legacy,
        start=sim['returns'].index[0],
        end=sim['returns'].index[-1],
        rule=strategy.RULE_VERSION,
        cost=strategy.COST,
        strategy=st,
        benchmark=strategy.stats(sim['benchmark']),
        equal_weight=strategy.stats(sim['equal_weight']),
        turnover=float(sim['turnover'] / (len(sim['returns']) / 252)),
        by_year=dict(strategy=by(sim['returns']), benchmark=by(sim['benchmark']), equal_weight=by(sim['equal_weight'])),
        random=dict(
            runs=int(len(rand)),
            median=float(np.median(rand)),
            p95=float(np.percentile(rand, 95)),
            beaten=float((rand < st['cagr']).mean()),
        )
        if len(rand) and st['cagr'] is not None
        else None,
        robustness=robustness(panel, asset_class, start),
        corr_caps=corr_caps(panel, asset_class, start),
        buffers=buffers(panel, asset_class, start),
    )


# ---------------------------------------------------------------- report
def _p(v, digits=2):
    return '—' if v is None or (isinstance(v, float) and not math.isfinite(v)) else f'{v * 100:+.{digits}f}%'


def _f(v, digits=3):
    return '—' if v is None or (isinstance(v, float) and not math.isfinite(v)) else f'{v:+.{digits}f}'


def verdict(base, cand):
    """Adopt only if 20-day IC, Q5-Q1 and top-10 excess all improve and IC is better in most years."""
    b, c = base['h20'], cand['h20']
    years = [y for y in c['ic_by_year'] if y in b['ic_by_year']]
    wins = sum(c['ic_by_year'][y] > b['ic_by_year'][y] for y in years)
    better = c['ic_mean'] > b['ic_mean'] and c['q5_q1'] > b['q5_q1'] and c['top_excess'] > b['top_excess']
    if better and years and wins / len(years) >= 0.6:
        return f'改善（{wins}/{len(years)} 年 IC 更高）'
    if c['ic_mean'] < b['ic_mean'] and c['q5_q1'] < b['q5_q1']:
        return '变差'
    return f'不明确（{wins}/{len(years)} 年 IC 更高）'


def report(res, label='同花顺前复权日线'):
    base = res['configs'][0]
    L = [
        '# 动量模型回测报告',
        '',
        f'- 数据：{label}，日历 {res["calendar"][0]} ~ {res["calendar"][1]}；评估区间 {res["eval_span"][0]} ~ {res["eval_span"][1]}',
        f'- 评估样本：权益类、满足121日对齐、20日均成交额 ≥ {res["eval_min_adtv"] / 1e8:.1f} 亿元，共 {res["names"]} 只；所有方案用同一样本',
        '- 市场状态占比：' + '，'.join(f'{k} {v:.0%}' for k, v in res['regime_share'].items()),
        f'- 生成时间：{res["generated"]}',
        '',
        '## 1. 方案对比（20日前瞻）',
        '',
        '| 方案 | Rank IC | IC t值 | IC>0 天数 | Q5−Q1 | 前10超额 | 前10日换手 | 结论 |',
        '|---|---|---|---|---|---|---|---|',
    ]
    for c in res['configs']:
        h = c['h20']
        L.append(
            f'| {c["name"]} | {_f(h["ic_mean"])} | {_f(h["ic_t"], 2)} | {h["ic_positive"]:.0%} | {_p(h["q5_q1"])} | {_p(h["top_excess"])} | {_p(h["top_churn"], 0) if h["top_churn"] is not None else "—"} | {"基准" if c is base else verdict(base, c)} |'
        )
    L += ['', '## 2. 5日前瞻', '', '| 方案 | Rank IC | IC t值 | Q5−Q1 | 前10超额 |', '|---|---|---|---|---|']
    for c in res['configs']:
        h = c['h5']
        L.append(
            f'| {c["name"]} | {_f(h["ic_mean"])} | {_f(h["ic_t"], 2)} | {_p(h["q5_q1"])} | {_p(h["top_excess"])} |'
        )
    years = sorted({y for c in res['configs'] for y in c['h20']['ic_by_year']})
    L += [
        '',
        '## 3. 分年度 20日 Rank IC',
        '',
        '| 方案 | ' + ' | '.join(map(str, years)) + ' |',
        '|---|' + '---|' * len(years),
    ]
    for c in res['configs']:
        L.append(f'| {c["name"]} | ' + ' | '.join(_f(c['h20']['ic_by_year'].get(y)) for y in years) + ' |')
    states = ['risk_on', 'neutral', 'risk_off']
    L += [
        '',
        '## 4. 分市场状态（20日）',
        '',
        '| 方案 | '
        + ' | '.join(f'{s} IC' for s in states)
        + ' | '
        + ' | '.join(f'{s} 前10超额' for s in states)
        + ' |',
        '|---|' + '---|' * 6,
    ]
    for c in res['configs']:
        h = c['h20']
        L.append(
            f'| {c["name"]} | '
            + ' | '.join(_f(h['ic_by_regime'].get(s)) for s in states)
            + ' | '
            + ' | '.join(_p(h['top_excess_by_regime'].get(s)) for s in states)
            + ' |'
        )
    L += [
        '',
        '## 5. 状态标签是否有区分度（20日超额，相对同日样本均值）',
        '',
        '| 方案 | 动量成立 | 强势·等回踩 | 等待确认 | 趋势破坏 | 每日新进强势 |',
        '|---|---|---|---|---|---|',
    ]
    for c in res['configs']:
        s = c['setups']
        L.append(
            f'| {c["name"]} | '
            + ' | '.join(
                f'{_p(s[k]["excess20"])}（{s[k]["share"]:.0%}）'
                for k in ('Momentum', 'Strong / wait pullback', 'Pullback watch', 'Avoid / broken')
            )
            + f' | {c["strong_entries_per_day"]:.2f} |'
        )
    rule = res.get('rule')
    if rule:
        L += [
            '',
            f'## 6. 周度清单规则（{rule["rule"]}，{rule["start"]} ~ {rule["end"]}，收盘出信号、次日开盘成交，单边成本{rule["cost"]:.1%}）',
            '',
            '| | 年化 | 年化波动 | 夏普 | 最大回撤 |',
            '|---|---|---|---|---|',
        ]
        for name, k in (
            ('周度清单（距250日高点前5）', 'strategy'),
            ('沪深300ETF', 'benchmark'),
            ('权益ETF等权', 'equal_weight'),
        ):
            x = rule[k]
            L.append(
                f'| {name} | {_p(x["cagr"], 1)} | {_p(x["vol"], 1).lstrip("+")} | {_f(x["sharpe"], 2)} | {_p(x["mdd"], 1)} |'
            )
        ys = sorted(rule['by_year']['strategy'])
        L += ['', '| 年份 | ' + ' | '.join(map(str, ys)) + ' |', '|---|' + '---|' * len(ys)]
        for name, k in (('周度清单', 'strategy'), ('沪深300ETF', 'benchmark'), ('等权', 'equal_weight')):
            L.append(f'| {name} | ' + ' | '.join(_p(rule['by_year'][k].get(y), 1) for y in ys) + ' |')
        rnd = rule.get('random')
        L += ['', f'- 年换手约 {rule["turnover"]:.0f} 倍。']
        if rnd:
            L.append(
                f'- 同一候选池随机选5只、同样每周调仓、次日开盘成交和成本，{rnd["runs"]} 次模拟：年化中位数 {_p(rnd["median"], 1)}，95分位 {_p(rnd["p95"], 1)}；本规则超过 {rnd["beaten"]:.0%} 的随机组合。随机组合几乎每周全换，成本拖累比本规则大，这一项只作参考。'
            )
        if rule.get('legacy'):
            L.append(
                f'- 原规则（不跳过最近5日）同口径：年化 {_p(rule["legacy"]["cagr"], 1)}，最大回撤 {_p(rule["legacy"]["mdd"], 1)}。'
            )
        rob = rule.get('robustness')
        if rob:
            L += ['', '### 6.1 交易成本敏感性（单边）', '', '| 单边成本 | 年化 | 最大回撤 |', '|---|---|---|']
            L += [f'| {c["cost"]:.1%} | {_p(c["cagr"], 1)} | {_p(c["mdd"], 1)} |' for c in rob['costs']]
            L += [
                '',
                f'年换手约 {rule["turnover"]:.0f} 倍：单边成本每增加0.1%，年化约少 {rule["turnover"] * 0.1:.1f} 个百分点。跨境ETF开盘时的溢价和冲击成本可能高于国内宽基。',
            ]
            tops = list(GRID_TOP)
            L += [
                '',
                '### 6.2 参数网格（年化；行=跳过最近N日，列=前N名）',
                '',
                '| 跳过 | ' + ' | '.join(f'前{n}' for n in tops) + ' |',
                '|---|' + '---|' * len(tops),
            ]
            cell = {(g['skip'], g['top']): g for g in rob['grid']}
            for k in GRID_SKIP:
                L.append(
                    f'| {k}日 | '
                    + ' | '.join(
                        (
                            f'**{_p(cell[(k, n)]["cagr"], 1)}**'
                            if cell[(k, n)]['current']
                            else _p(cell[(k, n)]['cagr'], 1)
                        )
                        if (k, n) in cell
                        else '—'
                        for n in tops
                    )
                    + ' |'
                )
            if rob['grid_range']:
                L += ['', f'网格内年化 {_p(rob["grid_range"][0], 1)} ~ {_p(rob["grid_range"][1], 1)}，粗体为当前规则。']
            sub = rob.get('subsample')
            if sub:
                L += [
                    '',
                    f'### 6.3 观察池抽样（每次随机去掉 {sub["drop"]:.0%} 的权益ETF，{sub["runs"]} 次）',
                    '',
                    f'- 年化：5分位 {_p(sub["cagr_p5"], 1)}，中位数 {_p(sub["cagr_median"], 1)}，95分位 {_p(sub["cagr_p95"], 1)}',
                    f'- 相对同一抽样池等权的超额：5分位 {_p(sub["excess_p5"], 1)}，中位数 {_p(sub["excess_median"], 1)}；{sub["beats_equal_weight"]:.0%} 的抽样跑赢等权',
                    '- 观察池是事后挑选的；抽样只能说明结果对个别ETF的依赖程度，不能消除“挑选本身”带来的偏差。',
                ]
            d = rob.get('deflated')
            if d:
                L += [
                    '',
                    '### 6.4 多重检验校正（Deflated Sharpe Ratio）',
                    '',
                    f'- 年化夏普 {_f(d["sr_annual"], 2)}（不扣无风险利率，因此略高于上表）；假设先后试过 {d["trials"]} 种做法、都没有真实优势，其中最好的一种预期也能达到年化夏普约 {_f(d["sr0_annual"], 2)}（试验间夏普离散度用 {d["grid"]} 个参数组合估计）。',
                    f'- 真实夏普 > 0 的概率（PSR）{d["psr"]:.0%}；扣除多重检验后真实夏普高于上述门槛的概率（DSR）{d["dsr"]:.0%}。DSR 低于 95% 说明不能排除结果来自反复试验。',
                    f'- 日收益偏度 {_f(d["skew"], 2)}、峰度 {d["kurt"]:.1f}，样本 {d["n"]} 个交易日。网格内的方案高度相关，离散度可能被低估，DSR 偏乐观。',
                ]
        caps = rule.get('corr_caps')
        if caps:
            L += [
                '',
                f'### 6.5 相关性上限（研究用，未上线）：排名靠前的已入选后，跳过与其近{strategy.CORR_WINDOW}日日收益相关性 ≥ 上限的候选',
                '',
                '| 上限 | 年化 | 波动 | 夏普 | 最大回撤 | 最差年份 | 年换手 | 持仓平均相关性 | 用到的ETF数 |',
                '|---|---|---|---|---|---|---|---|---|',
            ]
            for c in caps:
                L.append(
                    f'| {"无（v2）" if c["cap"] is None else c["cap"]} | {_p(c["cagr"], 1)} | {_p(c["vol"], 1)} | {_f(c["sharpe"], 2)} '
                    f'| {_p(c["mdd"], 1)} | {_p(c["worst_year"], 1)} | {c["turnover"]:.1f} | {_f(c["corr"], 2)} | {c["names"]} |'
                )
            L += [
                '',
                '- 这是在 v2 冻结之后加的一组试验，计入多重检验：只有回撤明显改善且年化不明显变差，才值得作为 v3 上线（上线要新规则版本号，纸面跟踪重新计数）。',
            ]
        bufs = rule.get('buffers')
        if bufs:
            years = sorted({y for b in bufs for y in b['by_year']})
            L += [
                '',
                '### 6.6 保留缓冲（研究用，未上线）：已持有的ETF仍在前 5+k 名内就继续持有',
                '',
                '| k | 年化 | 最大回撤 | 夏普 | 年换手 | 年化（成本×2） | 回撤（成本×2） | '
                + ' | '.join(str(y) for y in years)
                + ' |',
                '|---|---|---|---|---|---|---|' + '---|' * len(years),
            ]
            for b in bufs:
                L.append(
                    f'| {b["buffer"]}{"（v2）" if b["buffer"] == 0 else ""} | {_p(b["cagr"], 1)} | {_p(b["mdd"], 1)} | {_f(b["sharpe"], 2)} '
                    f'| {b["turnover"]:.1f} | {_p(b["cagr_2x"], 1)} | {_p(b["mdd_2x"], 1)} | '
                    + ' | '.join(_p(b['by_year'].get(y), 1) for y in years)
                    + ' |'
                )
            L += [
                '',
                '- 缓冲有先验依据（降低换手和成本），但仍是 v2 冻结后的新试验；上线需新版本号并重新计数纸面跟踪。',
            ]
        L += ['', '- 规则在 2026-11-21 根据本数据选定，样本内结果偏乐观；以页面上自 2026-11-20 起的纸面跟踪为准。']
    L += ['', '## 7. 近250日日收益相关性 ≥ 0.90 的组合（用于核对 universe.CLUSTERS）', '']
    L += [f'- {a} / {b}：{r:.3f}' for a, b, r in res['high_corr_pairs']] or ['- 无']
    L += [
        '',
        '## 怎么读',
        '',
        '- **Rank IC**：当日评分排名与之后20日收益排名的相关系数。A股行业动量通常在 0.02–0.08 之间，t值 > 2 才算显著。',
        '- **t值**按不重叠窗口计算（20日每20天取一个点），避免重叠收益夸大显著性。',
        '- **Q5−Q1**：评分最高一档减最低一档的平均20日收益。**前10超额**：前10名平均收益减样本均值。',
        '- **结论**：20日 IC、Q5−Q1、前10超额同时变好，且至少60%年份 IC 更高，才算“改善”。',
        '',
        '## 局限',
        '',
        '- 观察池是今天挑选的，含事后选择偏差；新上市ETF满121日后才进入样本。',
        '- 前复权价格只用于计算收益，不影响结论；未计交易成本、冲击成本和跨境ETF溢价变化。',
        '- 5年只覆盖少数几轮牛熊，分年度和分状态结果的样本更小，需结合判断。',
        '',
    ]
    return '\n'.join(L)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--fetch', action='store_true')
    ap.add_argument('--years', type=int, default=5)
    ap.add_argument('--synthetic', action='store_true')
    args = ap.parse_args()
    if args.synthetic:
        entries, asset, clusters = synthetic()
        res = evaluate(entries, asset, clusters)
        label = '合成数据（仅用于检查流程，不代表真实市场）'
    else:
        entries = fetch(args.years) if args.fetch else json.loads(CACHE.read_text())['entries']
        res = evaluate(entries)
        label = '同花顺前复权日线'
    out = ROOT / 'reports'
    out.mkdir(exist_ok=True)
    suffix = '_synthetic' if args.synthetic else ''
    (out / f'backtest{suffix}.json').write_text(
        json.dumps(res, ensure_ascii=False, indent=1, allow_nan=False, default=str)
    )
    (out / f'backtest{suffix}.md').write_text(report(res, label))
    print((out / f'backtest{suffix}.md').read_text())


if __name__ == '__main__':
    main()
