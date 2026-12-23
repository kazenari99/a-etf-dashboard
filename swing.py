"""Daily-bar version of the swing process in Jeff Sun's "My Trading Tools, Process & Routine"
(https://jfsrev.substack.com/p/my-trading-tools-process-routine, read 2026-12-23), applied
to this ETF universe. Research only: not on the page and not part of the frozen weekly rule.

    python swing.py              # data_cache/backtest_klines.json (written by backtest.py --fetch)
    python swing.py --cache data_cache/hithink_klines.json   # production cache (latest focus list)
    python swing.py --synthetic  # pipeline check on generated data (no network)

Writes reports/swing.md and reports/swing.json. docs/SWING.md maps every rule to the article
and says which numbers the article states, which are inferred and which are guesses.

Daily bars cannot see the intraday parts of the method (30-minute opening-range high, the low
of day at the moment of entry, intraday relative-volume run rate). The simulation therefore:
  * screens at the close (post-market focus list), executes the next session;
  * buys with a stop order at the 20-session high + 0.1 ATR and does not chase an open above it;
  * assumes the worst intraday path: the day's low comes after the fill, so the low of day at
    the fill is the open, and a stop inside the day's range is hit;
  * sets the initial risk R to 0.6 ATR, the widest low-of-day distance the article accepts;
  * keeps A-share T+1: domestic equity ETFs cannot be sold on the day they are bought.
"""

from __future__ import annotations

import argparse
import json
import math
from dataclasses import dataclass, replace
from pathlib import Path

import numpy as np
import pandas as pd

import model
import strategy
from universe import ADDED, ASSET_CLASS, ETF_GROUPS, MARKET

ROOT = Path(__file__).resolve().parent
CACHE = ROOT / 'data_cache/backtest_klines.json'
BENCHMARK = '510300'
MIN_ADTV = 2e7  # yuan; same tradeability floor as the weekly rule
MIN_NAMES = 20
VARS_N = 21  # one month of sessions
CASH_RATE = 0.015  # idle cash earns roughly the money-market yield
NAMES = {code: name for items in ETF_GROUPS.values() for code, name in items}


@dataclass(frozen=True)
class SwingConfig:
    name: str = '基准方案'
    # Entry filters (focus list at the close).
    rs_first: bool = True  # "Relative Strength First, Setup Second": VARS > 0
    max_ext: float | None = 4.0  # hard rule 2: no entry beyond 4x ATR% from the 50-MA
    min_ext: float | None = 0.0  # breakouts above the 50-MA only (inferred)
    no_declining_200: bool = True  # hard rule 7: not against a declining 200-MA
    tight: float | None = 1.0  # VCP proxy: 5-day ADR% below 20-day ADR% (threshold is a guess)
    market_gate: bool = True  # benchmark above its 20-MA and below index_ext
    index_ext: float = 6.0  # "6-7 x ATR% multiple from 50-MA for indexes" (extension)
    # Execution (next session).
    pivot: int = 20  # trigger = highest high of the last `pivot` sessions + trigger_buffer ATR
    trigger_buffer: float = 0.1
    chase_gaps: bool = False  # hard rules 10/13: an open above the trigger is not bought
    lod_atr: float | None = 0.6  # hard rule 1: no entry if the fill is > 0.6 ATR above the low of day
    max_new: int | None = 3  # hard rule 9: at most 3 new positions per session
    # Risk and management.
    stop_atr: float = 0.6  # initial risk R, in ATR
    stops: tuple = (1 / 3, 2 / 3, 1.0)  # 3-stop strategy: thirds stopped at -R/3, -2R/3, -R
    breakeven_after: int = 3  # T+3: remaining stops move to the entry price after the close of day 3
    trim_ext: float | None = 7.0  # sell into strength at 7x ATR% from the 50-MA
    trim_frac: float = 1 / 3  # of the initial position (fraction is a guess)
    exit_ma: int = 10  # 10-MA sell rule: close below it (from T+3) exits at the next open
    risk: float = 0.01  # equity at risk per trade
    max_weight: float = 0.25  # one position at most 25% of equity; no leverage
    settlement: bool = True  # T+1 for domestic equity ETFs
    cost: float = strategy.COST  # per side

    def variant(self, name, **changes):
        return replace(self, name=name, **changes)


BASE = SwingConfig()
VARIANTS = [
    BASE,
    BASE.variant('去掉 LoD≤0.6ATR', lod_atr=None),
    BASE.variant('去掉 4×ATR% 上限', max_ext=None),
    BASE.variant('去掉 200日线下降过滤', no_declining_200=False),
    BASE.variant('去掉 每日≤3笔', max_new=None),
    BASE.variant('高开也追', chase_gaps=True),
    BASE.variant('去掉 大盘过滤', market_gate=False),
    BASE.variant('去掉 收敛过滤', tight=None),
    BASE.variant('去掉 VARS>0', rs_first=False),
    BASE.variant('单一止损 −1R', stops=(1.0,)),
    BASE.variant('不受T+1限制（假设）', settlement=False),
    BASE.variant(
        '仅突破（去掉全部过滤）',
        rs_first=False,
        max_ext=None,
        min_ext=None,
        no_declining_200=False,
        tight=None,
        market_gate=False,
        chase_gaps=True,
        lod_atr=None,
        max_new=None,
    ),
]


# ---------------------------------------------------------------- indicators
def indicators(rows, pivot=BASE.pivot, exit_ma=BASE.exit_ma):
    """Per-ETF swing indicators on its own calendar; every value at t uses bars up to t."""
    f = model._frame(rows)
    o, h, lo, c = f['open'], f['high'], f['low'], f['close']
    prev = c.shift(1)
    tr = pd.concat([h - lo, (h - prev).abs(), (lo - prev).abs()], axis=1).max(axis=1)
    out = pd.DataFrame(index=f.index)
    out['open'], out['high'], out['low'], out['close'] = o, h, lo, c
    # Wilder ATR (TradingView ta.atr); the seed differs from TradingView's but decays within ~100 bars.
    out['atr'] = tr.ewm(alpha=1 / 14, adjust=False, min_periods=14).mean()
    out['sma_exit'] = c.rolling(exit_ma).mean()
    out['sma20'] = c.rolling(20).mean()
    sma50 = c.rolling(50).mean()
    out['sma200'] = c.rolling(200).mean()
    out['sma200_prev'] = out['sma200'].shift(20)
    # ATR% multiple from the 50-MA: % above the 50-MA divided by ATR as % of price.
    out['ext50'] = ((c - sma50) / sma50) / (out['atr'] / c)
    rng = h / lo - 1
    out['adr20'] = rng.rolling(20).mean()
    out['adr5'] = rng.rolling(5).mean()
    out['pivot_high'] = h.rolling(pivot).max()
    turnover = f['turnover']
    if not turnover.notna().any() and 'volume' in f:
        turnover = pd.to_numeric(f['volume'], errors='coerce')
    out['rvol50'] = turnover / turnover.rolling(50).mean().shift(1)
    out['chg_atr'] = (c - prev) / out['atr'].shift(1)
    return out


def build(entries, benchmark=BENCHMARK, cfg=BASE):
    """Swing panels on the benchmark calendar, plus eligibility and turnover from model.build_panel."""
    base = model.build_panel(entries, benchmark)
    cal = base['calendar']
    fields = {}
    for t in entries:
        rows = entries[t].get('rows') or []
        if not rows:
            continue
        ind = indicators(rows, cfg.pivot, cfg.exit_ma).reindex(cal)
        for col in ind.columns:
            fields.setdefault(col, {})[t] = ind[col]
    tickers = list(base['close'].columns)
    panel = {k: pd.DataFrame(v, index=cal).reindex(columns=tickers) for k, v in fields.items()}
    bench = panel['chg_atr'][benchmark] if benchmark in panel['chg_atr'] else 0.0
    # Volatility-adjusted relative strength: one month of daily moves in ATR units, minus the
    # benchmark's. The article names VARS but not its formula; this is a proxy (docs/SWING.md).
    panel['vars'] = panel['chg_atr'].sub(bench, axis=0).rolling(VARS_N, min_periods=VARS_N).sum()
    panel['eligible'] = base['eligible']
    panel['adtv20'] = base['adtv20']
    panel['calendar'] = cal
    panel['benchmark'] = benchmark
    return panel


def same_day_sellable(code, asset_class=ASSET_CLASS, market=MARKET):
    """Cross-border, commodity, bond and convertible ETFs settle T+0; domestic equity ETFs T+1."""
    return market.get(code, '境内') != '境内' or asset_class.get(code, 'equity') != 'equity'


def tradable(panel, asset_class=ASSET_CLASS, added=None):
    """Liquid, aligned, not bonds or cash; later additions join from their ADDED date."""
    cols = panel['close'].columns
    kind = np.array([asset_class.get(t, 'equity') not in ('bond', 'cash') for t in cols])
    ok = panel['eligible'] & kind & (panel['adtv20'] >= MIN_ADTV)
    added = ADDED if added is None else added
    dates = pd.Series(ok.index, index=ok.index)
    for code, since in added.items():
        if code in ok.columns:
            ok[code] &= dates >= since
    return ok


def focus(panel, cfg=BASE, asset_class=ASSET_CLASS, added=None):
    """Post-market focus list: True where an ETF qualifies at the close (entry the next session)."""
    p = panel
    need = ('atr', 'ext50', 'vars', 'sma200', 'pivot_high', 'adr5', 'adr20')
    f = tradable(p, asset_class, added) & np.logical_and.reduce([p[k].notna() for k in need])
    if cfg.rs_first:
        f &= p['vars'] > 0
    if cfg.max_ext is not None:
        f &= p['ext50'] <= cfg.max_ext
    if cfg.min_ext is not None:
        f &= p['ext50'] > cfg.min_ext
    if cfg.no_declining_200:
        f &= ~((p['close'] < p['sma200']) & (p['sma200'] < p['sma200_prev']))
    if cfg.tight is not None:
        f &= p['adr5'] / p['adr20'] < cfg.tight
    return f.fillna(False).astype(bool)


def market_gate(panel, cfg=BASE):
    """Situational awareness as a yes/no for new longs: benchmark above its 20-MA and not extended."""
    b = panel['benchmark']
    if not cfg.market_gate:
        return pd.Series(True, index=panel['close'].index)
    c, ma, ext = panel['close'][b], panel['sma20'][b], panel['ext50'][b]
    return ((c > ma) & (ext < cfg.index_ext)).fillna(False)


def situation(panel, date, market=MARKET, asset_class=ASSET_CLASS):
    """Market read for one session: the numbers the article's top-down checks look at."""
    b = panel['benchmark']
    cal = list(panel['close'].index)
    i = cal.index(date)
    c = panel['close'][b]
    ups = 0
    while i - ups - 1 >= 0 and c.iloc[i - ups] > c.iloc[i - ups - 1]:
        ups += 1
    dom = [t for t in panel['close'].columns if market.get(t) == '境内' and asset_class.get(t, 'equity') == 'equity']
    row, ma = panel['close'].loc[date, dom], panel['sma20'].loc[date, dom]
    ok = row.notna() & ma.notna()
    return dict(
        date=date,
        benchmark=b,
        ext50=_num(panel['ext50'].at[date, b]),
        above_ma20=bool(c.iloc[i] > panel['sma20'].at[date, b]),
        up_streak=ups,
        breadth_ma20=float((row[ok] > ma[ok]).mean()) if ok.any() else None,
        breadth_names=int(ok.sum()),
    )


def _num(v):
    return float(v) if v is not None and pd.notna(v) and math.isfinite(float(v)) else None


# ---------------------------------------------------------------- simulation
def simulate(panel, cfg=BASE, asset_class=ASSET_CLASS, market=MARKET, start=None, added=None):
    """Event-driven daily simulation. Decisions at the close of i, actions during i+1.

    Order inside a session: orders from the previous close at the open (trims, 10-MA exits),
    then stops (only for shares that can be sold today), then new stop-order entries, then
    same-day stops on the new shares where T+0 allows it. Returns dict(returns, benchmark,
    equal_weight, exposure, trades, open)."""
    cal = list(panel['close'].index)
    cols = list(panel['close'].columns)
    A = lambda k: panel[k].to_numpy(float)
    OP, H, L, C = A('open'), A('high'), A('low'), A('close')
    CF = panel['close'].ffill().to_numpy(float)
    ATR, EXT, SMA_X, VARS = A('atr'), A('ext50'), A('sma_exit'), A('vars')
    TRIG = A('pivot_high') + cfg.trigger_buffer * ATR
    FOCUS = focus(panel, cfg, asset_class, added).to_numpy()
    GATE = market_gate(panel, cfg).to_numpy()
    LIQ = tradable(panel, asset_class, added).to_numpy()
    T0 = np.array([same_day_sellable(t, asset_class, market) or not cfg.settlement for t in cols])
    bi = cols.index(panel['benchmark']) if panel['benchmark'] in cols else None

    evaluable = (LIQ & np.isfinite(A('sma200')) & np.isfinite(VARS)).sum(axis=1)
    first = next((i for i, d in enumerate(cal) if evaluable[i] >= MIN_NAMES and (start is None or d >= start)), None)
    empty = pd.Series(dtype=float)
    if first is None or first >= len(cal) - 1:
        return dict(returns=empty, benchmark=empty, equal_weight=empty, exposure=empty, trades=[], open=[])

    cash, nav_prev = 1.0, 1.0
    pos = {}
    trades, out, bench, ew, expo = [], [], [], [], []
    daily_cash = CASH_RATE / 252

    def sell(j, p, qty, price, reason):
        nonlocal cash
        qty = min(qty, p['shares'])
        if qty <= 0:
            return
        cash += qty * price * (1 - cfg.cost)
        p['proceeds'] += qty * price * (1 - cfg.cost)
        p['shares'] -= qty
        p['exits'].append((cal[d], reason, round(float(price), 4)))
        left = qty
        for lot in p['lots']:  # take from the lots with the highest stop first
            take = min(left, lot[1])
            lot[1] -= take
            left -= take
        p['lots'] = [lot for lot in p['lots'] if lot[1] > 1e-12]

    def close_out(j, p):
        pnl = p['proceeds'] - p['outlay']
        trades.append(
            dict(
                code=cols[j],
                entry_date=cal[p['start']],
                exit_date=cal[d],
                entry=round(p['entry'], 4),
                risk_r=round(p['R'], 4),
                weight=round(p['weight'], 4),
                sessions=d - p['start'],
                r=pnl / (p['shares0'] * p['R']),
                ret=pnl / p['outlay'],
                pnl=pnl,
                stops_hit=sum(1 for _, why, _ in p['exits'] if why == 'stop'),
                exit=p['exits'][-1][1],
            )
        )

    for i in range(first, len(cal) - 1):
        d = i + 1
        equity_i = nav_prev
        # 1. Orders from the close of i, at the open.
        for j, p in list(pos.items()):
            if p['order'] and np.isfinite(OP[d, j]):
                qty = p['shares'] if p['order'] == 'all' else min(p['shares'], cfg.trim_frac * p['shares0'])
                sell(j, p, qty, OP[d, j], 'ma' if p['order'] == 'all' else 'trim')
                p['order'] = None
        # 2. Stops on shares that may be sold today (bought before today, or T+0).
        for j, p in list(pos.items()):
            if p['shares'] > 0 and np.isfinite(OP[d, j]) and (T0[j] or p['start'] < d):
                for stop, qty in [tuple(lot) for lot in p['lots']]:
                    if OP[d, j] <= stop:
                        sell(j, p, qty, OP[d, j], 'stop' if stop < p['entry'] else 'breakeven')
                    elif L[d, j] <= stop:
                        sell(j, p, qty, stop, 'stop' if stop < p['entry'] else 'breakeven')
            if p['shares'] <= 1e-12:
                close_out(j, p)
                del pos[j]
        # 3. New entries from the focus list of i.
        if GATE[i]:
            order = [j for j in np.nonzero(FOCUS[i])[0] if j not in pos]
            order.sort(key=lambda j: -VARS[i, j])
            new = 0
            for j in order:
                if cfg.max_new is not None and new >= cfg.max_new:
                    break
                trig, o, h = TRIG[i, j], OP[d, j], H[d, j]
                if not (np.isfinite(trig) and np.isfinite(o) and np.isfinite(h)):
                    continue
                if o >= trig:
                    if not cfg.chase_gaps:
                        continue
                    fill = o
                elif h >= trig:
                    fill = trig
                else:
                    continue
                # Worst path: the low comes after the fill, so the low of day at the fill is the open.
                if cfg.lod_atr is not None and fill - min(o, fill) > cfg.lod_atr * ATR[i, j]:
                    continue
                R = cfg.stop_atr * ATR[i, j]
                if not R > 0:
                    continue
                shares = min(cfg.risk * equity_i / R, cfg.max_weight * equity_i / fill, cash / (fill * (1 + cfg.cost)))
                if shares * fill < 0.01 * equity_i:  # skip slivers when cash runs out
                    continue
                outlay = shares * fill * (1 + cfg.cost)
                cash -= outlay
                k = len(cfg.stops)
                p = dict(
                    start=d,
                    entry=float(fill),
                    R=float(R),
                    shares0=shares,
                    shares=shares,
                    weight=shares * fill / equity_i,
                    outlay=outlay,
                    proceeds=0.0,
                    lots=sorted(([fill - s * R, shares / k] for s in cfg.stops), key=lambda x: -x[0]),
                    exits=[],
                    order=None,
                    trimmed=False,
                )
                pos[j] = p
                new += 1
                if T0[j]:
                    for stop, qty in [tuple(lot) for lot in p['lots']]:
                        if L[d, j] <= stop:
                            sell(j, p, qty, stop, 'stop')
                    if p['shares'] <= 1e-12:
                        close_out(j, p)
                        del pos[j]
        # 4. At the close of d: breakeven after T+3, trims into strength, 10-MA exit.
        for j, p in pos.items():
            age = d - p['start']
            if age >= cfg.breakeven_after:
                for lot in p['lots']:
                    lot[0] = max(lot[0], p['entry'])
            if not np.isfinite(C[d, j]):
                continue
            if cfg.trim_ext is not None and not p['trimmed'] and EXT[d, j] >= cfg.trim_ext:
                p['order'], p['trimmed'] = 'trim', True
            if age >= cfg.breakeven_after and np.isfinite(SMA_X[d, j]) and C[d, j] < SMA_X[d, j]:
                p['order'] = 'all'
        cash *= 1 + daily_cash
        held = sum(p['shares'] * CF[d, j] for j, p in pos.items() if np.isfinite(CF[d, j]))
        nav = cash + held
        out.append(nav / nav_prev - 1)
        expo.append(held / nav if nav > 0 else 0.0)
        nav_prev = nav
        cc = C[d] / C[i] - 1
        bench.append(float(cc[bi]) if bi is not None and np.isfinite(cc[bi]) else 0.0)
        m = LIQ[i] & np.isfinite(cc)
        ew.append(float(cc[m].mean()) if m.any() else 0.0)
    idx = cal[first + 1 :]
    still = [
        dict(
            code=cols[j], entry_date=cal[p['start']], entry=round(p['entry'], 4), shares_left=p['shares'] / p['shares0']
        )
        for j, p in pos.items()
    ]
    return dict(
        returns=pd.Series(out, index=idx),
        benchmark=pd.Series(bench, index=idx),
        equal_weight=pd.Series(ew, index=idx),
        exposure=pd.Series(expo, index=idx),
        trades=trades,
        open=still,
    )


def trade_stats(trades, n_stops=3):
    """Journal metrics from the article: win rate, average R, average win/loss, profit factor."""
    if not trades:
        return dict(n=0)
    r = np.array([t['r'] for t in trades])
    pnl = np.array([t['pnl'] for t in trades])
    wins, losses = r[r > 0], r[r <= 0]
    gross_loss = -pnl[pnl <= 0].sum()
    return dict(
        n=len(trades),
        win_rate=float((r > 0).mean()),
        avg_r=float(r.mean()),
        median_r=float(np.median(r)),
        avg_win_r=float(wins.mean()) if len(wins) else None,
        avg_loss_r=float(losses.mean()) if len(losses) else None,
        best_r=float(r.max()),
        worst_r=float(r.min()),
        profit_factor=float(pnl[pnl > 0].sum() / gross_loss) if gross_loss > 0 else None,
        all_stops_hit=float(np.mean([t['stops_hit'] >= n_stops for t in trades])) if n_stops > 1 else None,
        median_sessions=float(np.median([t['sessions'] for t in trades])),
        avg_weight=float(np.mean([t['weight'] for t in trades])),
        risk_pct=float(np.mean([t['risk_r'] / t['entry'] for t in trades])),  # R as % of the entry price
        equity_risk=float(np.mean([t['weight'] * t['risk_r'] / t['entry'] for t in trades])),  # after the cap
        exits={e: int(sum(t['exit'] == e for t in trades)) for e in ('stop', 'breakeven', 'trim', 'ma')},
    )


def focus_list(panel, date, cfg=BASE, equity=1.0, asset_class=ASSET_CLASS, added=None):
    """Tomorrow's orders from today's close: trigger, three stops and the size for cfg.risk."""
    i = list(panel['close'].index).index(date)
    f = focus(panel, cfg, asset_class, added).iloc[i]
    rows = []
    for t in f[f].index:
        atr = panel['atr'].at[date, t]
        trig = panel['pivot_high'].at[date, t] + cfg.trigger_buffer * atr
        R = cfg.stop_atr * atr
        weight = min(cfg.risk / (R / trig), cfg.max_weight)
        rows.append(
            dict(
                code=t,
                name=NAMES.get(t, t),
                close=_num(panel['close'].at[date, t]),
                trigger=round(float(trig), 4),
                stops=[round(float(trig - s * R), 4) for s in cfg.stops],
                lod_limit=round(float(cfg.lod_atr * atr), 4) if cfg.lod_atr is not None else None,
                to_trigger_atr=_num((trig - panel['close'].at[date, t]) / atr),
                ext50=_num(panel['ext50'].at[date, t]),
                vars=_num(panel['vars'].at[date, t]),
                adr20=_num(panel['adr20'].at[date, t]),
                rvol50=_num(panel['rvol50'].at[date, t]),
                weight=round(float(weight), 4),
                risk_at_cap=_num(weight * R / trig),
                amount=round(float(weight * equity), 2),
            )
        )
    rows.sort(key=lambda r: -(r['vars'] or 0))
    return rows


# ---------------------------------------------------------------- run and report
def run(entries, asset_class=ASSET_CLASS, market=MARKET, variants=None, added=None):
    variants = VARIANTS if variants is None else variants
    panel = build(entries)
    results = []
    for cfg in variants:
        sim = simulate(panel, cfg, asset_class, market, added=added)
        rets = sim['returns']
        years = pd.Series(pd.to_datetime(rets.index).year, index=rets.index)
        by = lambda r: {int(y): float(v) for y, v in ((1 + r).groupby(years).prod() - 1).items()}
        results.append(
            dict(
                name=cfg.name,
                config={k: v for k, v in cfg.__dict__.items() if k != 'name'},
                span=[rets.index[0], rets.index[-1]] if len(rets) else None,
                portfolio=strategy.stats(rets),
                exposure=float(sim['exposure'].mean()) if len(rets) else None,
                trades=trade_stats(sim['trades'], len(cfg.stops)),
                by_year=by(rets) if len(rets) else {},
                open=sim['open'],
                recent=sim['trades'][-15:],
                bench=strategy.stats(sim['benchmark']),
                equal_weight=strategy.stats(sim['equal_weight']),
                bench_by_year=by(sim['benchmark']) if len(rets) else {},
            )
        )
    last = panel['calendar'][-1]
    return dict(
        calendar=[panel['calendar'][0], last],
        situation=situation(panel, last, market, asset_class),
        gate_open=bool(market_gate(panel).iloc[-1]),
        focus=focus_list(panel, last, asset_class=asset_class, added=added),
        variants=results,
    )


def _p(v, digits=1):
    return '—' if v is None or (isinstance(v, float) and not math.isfinite(v)) else f'{v * 100:+.{digits}f}%'


def _pc(v):
    return '—' if v is None else f'{v:.0%}'


def _f(v, digits=2):
    return '—' if v is None or (isinstance(v, float) and not math.isfinite(v)) else f'{v:+.{digits}f}'


def report(res, label='同花顺前复权日线'):
    base = res['variants'][0]
    s = res['situation']
    L = [
        '# 波段流程（Jeff Sun）日线回测',
        '',
        f'- 数据：{label}，日历 {res["calendar"][0]} ~ {res["calendar"][1]}',
        '- 规则来源与每条参数的出处（原文 / 推断 / 猜测）见 docs/SWING.md。研究用，不上页面，不改周度清单。',
        '- 执行：收盘出焦点名单，次日以“20日最高价+0.1ATR”止损买单入场，高开越过触发价不追；'
        '假设日内最坏路径（先成交、后见日低），初始风险 R=0.6ATR；境内权益ETF T+1，当日不能止损。',
        f'- 成本单边 {BASE.cost:.1%}，闲置资金按年化 {CASH_RATE:.1%} 计息；单笔风险 {BASE.risk:.0%} 净值，单只上限 {BASE.max_weight:.0%}，不加杠杆。',
        '',
        '## 1. 方案对比',
        '',
        '下表逐条去掉一条规则，用来看每条规则的作用，不是调参：从中挑最好的一行等于在样本内选参数，'
        '需要按多重检验折扣（README 已记约40次试验，这里再加12次）。',
        '',
        '| 方案 | 年化 | 最大回撤 | 夏普 | 平均仓位 | 笔数 | 胜率 | 平均R | 平均亏损R | 盈亏比(PF) |',
        '|---|---|---|---|---|---|---|---|---|---|',
    ]
    for v in res['variants']:
        p, t = v['portfolio'], v['trades']
        L.append(
            f'| {v["name"]} | {_p(p["cagr"])} | {_p(p["mdd"])} | {_f(p["sharpe"])} | '
            f'{_pc(v["exposure"])} | {t.get("n", 0)} | {_pc(t.get("win_rate"))} | {_f(t.get("avg_r"))} | '
            f'{_f(t.get("avg_loss_r"))} | {_f(t.get("profit_factor"))} |'
        )
    if base['span']:
        b, e = base['bench'], base['equal_weight']
        L += [
            '',
            f'同期（{base["span"][0]} ~ {base["span"][1]}）：沪深300ETF 年化 {_p(b["cagr"])}、回撤 {_p(b["mdd"])}；'
            f'可交易观察池等权 年化 {_p(e["cagr"])}、回撤 {_p(e["mdd"])}。',
        ]
    t = base['trades']
    if t.get('n'):
        L += [
            '',
            '## 2. 基准方案的交易统计',
            '',
            f'- 笔数 {t["n"]}，胜率 {t["win_rate"]:.0%}，平均 {_f(t["avg_r"])}R，中位数 {_f(t["median_r"])}R；'
            f'平均盈利 {_f(t["avg_win_r"])}R，平均亏损 {_f(t["avg_loss_r"])}R；最好 {_f(t["best_r"])}R，最差 {_f(t["worst_r"])}R',
            f'- 三档止损全部打掉的占比 {_pc(t["all_stops_hit"])}；'
            f'持有中位数 {t["median_sessions"]:.0f} 个交易日；平均仓位 {t["avg_weight"]:.0%} 净值',
            '- 最后一笔卖出原因：' + '，'.join(f'{k} {v}' for k, v in t['exits'].items()),
            '- 分年度：'
            + '，'.join(
                f'{y} {_p(r)}（沪深300 {_p(base["bench_by_year"].get(y))}）' for y, r in base['by_year'].items()
            ),
            f'- R 平均为入场价的 {t["risk_pct"]:.2%}：{BASE.risk:.0%} 风险需要约 {BASE.risk / t["risk_pct"]:.0%} 仓位，'
            f'被 {BASE.max_weight:.0%} 上限截断后实际单笔风险平均 {t["equity_risk"]:.2%} 净值；'
            f'往返成本 {2 * BASE.cost:.1%} 约等于每笔 {2 * BASE.cost / t["risk_pct"]:.2f}R',
            '',
            '仓位上限和成本是这套方法搬到A股ETF的核心问题：原文用高ADR%的个股和杠杆ETF，'
            '使紧止损下的仓位不超过本金；A股ETF波动低、没有杠杆ETF、多数T+1，同样的R倍数换不成同样的净值收益。',
        ]
    L += [
        '',
        f'## 3. 最新收盘（{s["date"]}）的情境与焦点名单',
        '',
        f'- 沪深300ETF：距50日线 {_f(s["ext50"], 1)} 倍ATR%，{"在" if s["above_ma20"] else "不在"}20日线上方，'
        f'连涨 {s["up_streak"]} 天；境内权益ETF站上20日线 {_pc(s["breadth_ma20"])}'
        f'（{s["breadth_names"]}只）',
        f'- 大盘过滤：{"开放（可以开新仓）" if res["gate_open"] else "关闭（不开新仓）"}',
        '',
    ]
    if res['focus']:
        L += [
            '| 代码 | 名称 | 收盘 | 触发价 | 止损(−⅓R/−⅔R/−1R) | 距触发(ATR) | 距50日线(ATR%倍) | VARS | 仓位 |',
            '|---|---|---|---|---|---|---|---|---|',
        ]
        for r in res['focus']:
            L.append(
                f'| {r["code"]} | {r["name"]} | {r["close"]:.3f} | {r["trigger"]:.3f} | '
                f'{" / ".join(f"{x:.3f}" for x in r["stops"])} | {_f(r["to_trigger_atr"])} | {_f(r["ext50"], 1)} | '
                f'{_f(r["vars"], 1)} | {r["weight"]:.0%} |'
            )
        L += ['', '次日开盘价已高于触发价则放弃；成交价高于开盘0.6ATR以上也放弃；每天最多3笔，按VARS从高到低。']
    else:
        L.append('今天没有满足条件的ETF。')
    return '\n'.join(L) + '\n'


def load(path):
    data = json.loads(Path(path).read_text())
    return data.get('entries', data)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument('--cache', default=str(CACHE))
    ap.add_argument('--synthetic', action='store_true')
    args = ap.parse_args()
    if args.synthetic:
        import backtest

        entries, asset, _ = backtest.synthetic(days=900)
        res = run(entries, asset, {c: '境内' for c in asset}, added={})
        label = '合成数据（仅用于检查流程，不代表真实市场）'
    else:
        res = run(load(args.cache))
        label = '同花顺前复权日线'
    out = ROOT / 'reports'
    out.mkdir(exist_ok=True)
    suffix = '_synthetic' if args.synthetic else ''
    (out / f'swing{suffix}.json').write_text(
        json.dumps(res, ensure_ascii=False, indent=1, allow_nan=False, default=str)
    )
    (out / f'swing{suffix}.md').write_text(report(res, label))
    print((out / f'swing{suffix}.md').read_text())


if __name__ == '__main__':
    main()
