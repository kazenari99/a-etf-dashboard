"""TEMPORARY: what /api/fund/portfolio/holdings returns for the pool (public periodic-report disclosures)."""
import base64, collections, datetime as dt, gzip, json, time
import radar
from universe import ALL_CODES

key = radar.api_key()
out, fails, run = {}, 0, time.time()
for code in ALL_CODES:
    try:
        d = radar.api_get('/api/fund/portfolio/holdings', dict(thscode=radar.thscode_of(code)), key, attempts=2).get('data') or {}
        items = d.pop('item', None) or []
        out[code] = dict(n=len(items), meta=d, items=items[:12], types=collections.Counter(i.get('asset_type') for i in items),
                         ends=sorted({str(i.get('end_date_ms')) for i in items}), total=round(sum(i.get('hold_ratio') or 0 for i in items), 2))
        fails = 0
        print(code, len(items), dict(out[code]['types']), [dt.datetime.fromtimestamp(int(e) / 1000, radar.TZ).date().isoformat() for e in out[code]['ends'] if e.isdigit()], out[code]['total'], flush=True)
    except Exception as exc:
        fails += 1
        out[code] = dict(error=f'{type(exc).__name__}: {exc}')
        print(code, out[code]['error'], flush=True)
        if fails >= 5:
            break
    time.sleep(0.4)
print('seconds', round(time.time() - run))
blob = base64.b64encode(gzip.compress(json.dumps(out, ensure_ascii=False).encode())).decode()
print('HOLD-BEGIN')
for i in range(0, len(blob), 160):
    print('V:' + blob[i:i + 160])
print('HOLD-END')
