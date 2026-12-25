import base64, datetime as dt, gzip, json, time
import pandas as pd
import radar
from universe import ALL_CODES, EQUITY_CODES, MARKET

key = radar.api_key()
cutoff = radar.completed_cutoff()
out = {'catalog': {}}
for tag in ('industry', 'cn_concept', 'region', 'tszs'):
    p = radar.api_get('/api/a-share-index/catalog/ths-index-list', dict(tag=tag), key)
    out['catalog'][tag] = [(x['thscode'], x['name']) for x in p['data']['item']]
    print(tag, len(out['catalog'][tag]), flush=True)
    time.sleep(0.4)
start = int(dt.datetime.combine(cutoff - dt.timedelta(days=560), dt.time(), radar.TZ).timestamp() * 1000)
end = int(dt.datetime.combine(cutoff, dt.time(23, 59, 59), radar.TZ).timestamp() * 1000)
frames, turn, failed = {}, {}, []


def add(code, items):
    if not items:
        failed.append(code)
        return
    day = [dt.datetime.fromtimestamp(b['date_ms'] / 1000, radar.TZ).date().isoformat() for b in items]
    frames[code] = pd.Series([b['close_price'] for b in items], index=day, dtype=float)
    turn[code] = pd.Series([b.get('turnover') for b in items], index=day, dtype=float)


codes = [c for c, _ in out['catalog']['industry']]
batch = True
for i in range(0, len(codes), 10):
    chunk = codes[i:i + 10]
    if batch:
        try:
            p = radar.api_get('/api/a-share-index/prices/historical-batch', dict(thscodes=','.join(chunk), interval='1d', start=start, end=end), key)
            got = {g['thscode']: g['item'] for g in p['data']['item']}
            for c in chunk:
                add(c, got.get(c))
            time.sleep(0.4)
            continue
        except radar.APIError as exc:
            print('batch unavailable', exc.code, flush=True)
            batch = False
    for c in chunk:
        try:
            add(c, radar.api_get('/api/a-share-index/prices/historical', dict(thscode=c, interval='1d', start=start, end=end), key)['data']['item'])
        except radar.APIError as exc:
            failed.append(c)
            print(c, exc.code, flush=True)
        time.sleep(0.4)
etf = {}
for c in [c for c in ALL_CODES if c in EQUITY_CODES and MARKET[c] == '境内']:
    rows = radar.request_history(c, key)['rows']
    etf[c] = pd.Series({r['date']: float(r['close']) for r in rows})
    time.sleep(0.4)
E = pd.DataFrame(etf).sort_index()
I = pd.DataFrame(frames).reindex(E.index)
corr = pd.concat([E, I], axis=1).pct_change(fill_method=None).iloc[-250:].corr(min_periods=200).loc[I.columns, E.columns]
tv = pd.DataFrame(turn).reindex(E.index).iloc[-250:].mean()
out |= dict(failed=failed, span=[E.index[-250], E.index[-1]], corr=corr.round(3).T.to_dict(), turnover_share=(tv / tv.sum()).round(5).to_dict())
blob = base64.b64encode(gzip.compress(json.dumps(out, ensure_ascii=False).encode())).decode()
print('COV-BEGIN')
for i in range(0, len(blob), 100):
    print('V:' + blob[i:i + 100])
print('COV-END')
