const state = {
  data: [],
  filtered: [],
  sortKey: 'rule_rank',
  sortDir: 1,
  selected: null,
  setup: 'all',
  group: 'all',
  query: '',
  watchOnly: false,
  favorites: [],
  mapView: 'return',
  capital: null,
};
// Rotation vs 510300: quadrant labels, CSS classes and the order used for sorting.
const quadNames = { Leading: '领先', Weakening: '转弱', Lagging: '落后', Improving: '改善', Benchmark: '基准' };
const quadClass = { Leading: 'q-lead', Weakening: 'q-weak', Lagging: 'q-lag', Improving: 'q-imp', Benchmark: 'q-none' };
const quadChip = q => (q ? `<span class="quad-chip ${quadClass[q]}">${quadNames[q]}</span>` : '');
const $ = s => document.querySelector(s);
const svgNS = 'http://www.w3.org/2000/svg';
const setupNames = {
  Momentum: '动量成立',
  'Strong / wait pullback': '加速强势',
  'Pullback watch': '等待确认',
  'Avoid / broken': '趋势破坏',
  'Absolute up': '绝对动量成立',
  'Absolute down': '绝对动量不成立',
};

// Chinese display labels describe each fund; not official legal names.
const payload = JSON.parse(document.getElementById('dataset').textContent);
const etfNames = Object.fromEntries(payload.rows.map(r => [r.ticker, r.name]));
const etfName = ticker => escapeHTML(etfNames[ticker] || ticker);
const finite = v => typeof v === 'number' && Number.isFinite(v);
const pct = v => (finite(v) ? `${v >= 0 ? '+' : ''}${(v * 100).toFixed(1)}%` : '—');
const price = v =>
  finite(v) ? v.toLocaleString('zh-CN', { minimumFractionDigits: 3, maximumFractionDigits: 3 }) : '—';
const cls = v => (finite(v) ? (v >= 0 ? 'positive' : 'negative') : '');
const scoreText = v => (finite(v) ? v.toFixed(1) : '—');
const weeklyTopN = () => payload.weekly?.top_n || 5;
const statusClass = s =>
  s === 'Momentum' || s === 'Strong / wait pullback'
    ? 'momentum'
    : s === 'Pullback watch' || s === 'Absolute up'
      ? 'wait'
      : 'avoid';
const escapeHTML = s =>
  String(s ?? '').replace(
    /[&<>"']/g,
    c => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' })[c],
  );
setupNames['Data unavailable'] = '数据不足 / 日期不齐';
let previousFocus = null;

function renderKPIs() {
  // Breadth = domestic equity ETFs only (no bonds, commodities, HK or overseas).
  const d = state.data.filter(x => x.eligible && x.asset_class === 'equity' && x.market === '境内'),
    n = d.length;
  const periods = [20, 60, 120];
  const cells = [
    ...periods.map(p => [`${p}日上涨`, d.filter(x => x[`r${p}`] > 0).length]),
    ['多头排列', d.filter(x => x.trend_aligned === true).length, '收盘 > EMA20 > SMA50 > SMA120'],
  ];
  $('#kpiGrid').innerHTML = cells
    .map(
      ([label, k, hint]) =>
        `<div class="readout-cell"${hint ? ` title="${hint}"` : ''}><span class="readout-label">${label}</span><span class="readout-value">${k}<small>/${n}</small></span><span class="readout-bar"><i style="width:${((k / Math.max(n, 1)) * 100).toFixed(1)}%"></i></span></div>`,
    )
    .join('');
  const breadth = periods.map(p => (n ? d.filter(x => x[`r${p}`] > 0).length / n : 0));
  const [title, copy] = marketRegime(breadth, n);
  $('#regimeTitle').textContent = title;
  $('#regimeCopy').textContent = copy;
}

function setupMatch(x) {
  if (state.setup === 'all') return true;
  if (state.setup === 'actionable') return x.setup === 'Momentum' || x.setup === 'Strong / wait pullback';
  if (state.setup === 'watch') return x.setup === 'Pullback watch';
  return x.setup === 'Avoid / broken' || x.setup === 'Data unavailable';
}
function applyFilters() {
  state.filtered = state.data.filter(
    x =>
      (!state.watchOnly || state.favorites.includes(x.ticker)) &&
      (state.group === 'all' || x.group === state.group) &&
      setupMatch(x) &&
      `${x.ticker} ${etfName(x.ticker)}`.toLowerCase().includes(state.query),
  );
  state.filtered.sort((a, b) => {
    const av = a[state.sortKey],
      bv = b[state.sortKey];
    if (!finite(av) && typeof av !== 'string') return 1;
    if (!finite(bv) && typeof bv !== 'string') return -1;
    return typeof av === 'number' ? (av - bv) * state.sortDir : String(av).localeCompare(String(bv)) * state.sortDir;
  });
  renderTable();
  renderScatter();
  renderSectors();
  savePreferences();
  document
    .querySelectorAll('th[data-sort]')
    .forEach(th =>
      th.setAttribute(
        'aria-sort',
        th.dataset.sort === state.sortKey ? (state.sortDir === 1 ? 'ascending' : 'descending') : 'none',
      ),
    );
  $('#watchOnly').setAttribute('aria-pressed', String(state.watchOnly));
}

const hasRotation = () => payload.rows.some(x => Array.isArray(x.rot_tail));
function renderScatter() {
  const rotation = state.mapView === 'rotation' && hasRotation();
  document.querySelectorAll('#mapToggle button').forEach(b => {
    const on = b.dataset.map === (rotation ? 'rotation' : 'return');
    b.classList.toggle('active', on);
    b.setAttribute('aria-pressed', String(on));
  });
  $('#mapTitle').textContent = rotation ? '相对沪深300轮动图' : '20日 × 60日动量象限';
  $('#mapLegend').innerHTML = rotation
    ? ['Leading', 'Improving', 'Weakening', 'Lagging']
        .map(q => `<span><i class="${quadClass[q]}"></i>${quadNames[q]}</span>`)
        .join('')
    : '<span><i class="cool"></i>120日弱</span><span><i class="hot"></i>120日强</span>';
  $('#mapNote').textContent = rotation
    ? '横轴：相对沪深300的强弱比值高于（右）或低于（左）其50日均值；纵轴：这个位置10日内在变强（上）还是变弱（下）。尾迹是评分靠前几只过去4周的位置，每周一个点；指向任意圆点可看它的尾迹。常见顺时针轮动：改善→领先→转弱→落后。只看相对强弱，不代表绝对涨跌。'
    : '右上角代表短中期同步上涨；圆点越大，20日平均成交额越高。点击圆点查看交易参数。';
  $('#scatterChart').setAttribute('aria-label', rotation ? 'ETF 相对沪深300轮动散点图' : 'ETF 20日和60日收益散点图');
  return rotation ? renderRotation() : renderReturnMap();
}
const svgEl = (tag, attrs = {}, text) => {
  const el = document.createElementNS(svgNS, tag);
  Object.entries(attrs).forEach(([k, v]) => el.setAttribute(k, v));
  if (text !== undefined) el.textContent = text;
  return el;
};
function bindDot(dot, x) {
  dot.setAttribute('tabindex', '0');
  dot.setAttribute('role', 'button');
  dot.setAttribute('aria-label', `${x.ticker} ${etfName(x.ticker)} 评分 ${scoreText(x.score)}`);
  dot.addEventListener('keydown', e => {
    if (e.key === 'Enter' || e.key === ' ') {
      e.preventDefault();
      openDrawer(x);
    }
  });
  dot.addEventListener('click', () => openDrawer(x));
  dot.addEventListener('mouseenter', e => showTip(e, x));
  dot.addEventListener('mousemove', moveTip);
  dot.addEventListener('mouseleave', hideTip);
}
// Relative trend (x) vs its 10-session change (y) against 510300; symmetric axes keep the
// origin (the benchmark) centred so quadrant areas are comparable.
function renderRotation() {
  const host = $('#scatterChart');
  host.innerHTML = '';
  const data = state.filtered.filter(x => x.eligible && finite(x.rot_x) && finite(x.rot_y));
  const W = Math.max(320, host.clientWidth || 700),
    H = W < 600 ? 340 : 460,
    m = { l: 48, r: 22, t: 18, b: 42 };
  const svg = svgEl('svg', { viewBox: `0 0 ${W} ${H}` });
  host.append(svg);
  if (!data.length) {
    svg.append(
      svgEl('text', { x: '50%', y: '50%', 'text-anchor': 'middle', style: 'fill: var(--faint)' }, '没有符合条件的 ETF'),
    );
    return;
  }
  const labels = new Set(
    [...data]
      .filter(x => finite(x.score))
      .sort((a, b) => b.score - a.score)
      .slice(0, W < 500 ? 6 : 12)
      .map(x => x.ticker),
  );
  const tailed = [...labels].slice(0, W < 500 ? 3 : 5);
  const pts = data.flatMap(x => (tailed.includes(x.ticker) && x.rot_tail ? x.rot_tail : [[x.rot_x, x.rot_y]]));
  const xr = Math.max(2, ...pts.map(p => Math.abs(p[0]))) * 1.08,
    yr = Math.max(1, ...pts.map(p => Math.abs(p[1]))) * 1.08;
  const xp = v => m.l + ((v + xr) / (2 * xr)) * (W - m.l - m.r),
    yp = v => H - m.b - ((v + yr) / (2 * yr)) * (H - m.t - m.b);
  [
    ['Improving', -xr, 0, yr],
    ['Leading', 0, xr, yr],
    ['Lagging', -xr, 0, -yr],
    ['Weakening', 0, xr, -yr],
  ].forEach(([q, x0, x1, y]) => {
    const top = Math.min(yp(0), yp(y)),
      h = Math.abs(yp(0) - yp(y));
    svg.append(
      svgEl('rect', { x: xp(x0), y: top, width: xp(x1) - xp(x0), height: h, class: `quad-bg ${quadClass[q]}` }),
    );
    const right = x1 > 0;
    svg.append(
      svgEl(
        'text',
        {
          x: right ? xp(x1) - 8 : xp(x0) + 8,
          y: y > 0 ? top + 15 : top + h - 8,
          'text-anchor': right ? 'end' : 'start',
          class: `quad-label ${quadClass[q]}`,
        },
        quadNames[q],
      ),
    );
  });
  for (let i = 0; i <= 4; i++) {
    const xv = -xr + (xr * i) / 2,
      yv = -yr + (yr * i) / 2;
    svg.append(
      svgEl('line', { x1: xp(xv), x2: xp(xv), y1: m.t, y2: H - m.b, class: i === 2 ? 'zero-line' : 'grid-line' }),
    );
    svg.append(
      svgEl('line', { x1: m.l, x2: W - m.r, y1: yp(yv), y2: yp(yv), class: i === 2 ? 'zero-line' : 'grid-line' }),
    );
    svg.append(
      svgEl(
        'text',
        { x: xp(xv), y: H - 16, 'text-anchor': 'middle', class: 'axis-label' },
        `${xv > 0 ? '+' : ''}${xv.toFixed(1)}%`,
      ),
    );
    svg.append(
      svgEl(
        'text',
        { x: m.l - 9, y: yp(yv) + 4, 'text-anchor': 'end', class: 'axis-label' },
        `${yv > 0 ? '+' : ''}${yv.toFixed(1)}`,
      ),
    );
  }
  svg.append(
    svgEl(
      'text',
      { x: (m.l + W - m.r) / 2, y: H - 1, 'text-anchor': 'middle', class: 'axis-label' },
      '相对趋势（较50日均值）→',
    ),
  );
  // Trails: always on for the few strongest names, on hover or focus for any other dot.
  const tail = (x, host) => {
    if (!x.rot_tail) return;
    const cl = quadClass[x.rot_quadrant] || 'q-none';
    // A trail shown on hover may leave the plot; hold it at the edge.
    const at = ([a, b]) => [xp(Math.max(-xr, Math.min(xr, a))), yp(Math.max(-yr, Math.min(yr, b)))];
    host.append(
      svgEl('polyline', {
        points: x.rot_tail.map(p => at(p).join(',')).join(' '),
        class: `rot-tail ${cl}`,
      }),
    );
    x.rot_tail
      .slice(0, -1)
      .forEach((p, i) =>
        host.append(svgEl('circle', { cx: at(p)[0], cy: at(p)[1], r: 1.4 + i * 0.5, class: `rot-step ${cl}` })),
      );
  };
  const trails = svgEl('g', { class: 'trails' }),
    trace = svgEl('g');
  svg.append(trails, trace);
  data.filter(x => tailed.includes(x.ticker)).forEach(x => tail(x, trails));
  const follow = x => {
    trace.innerHTML = '';
    svg.classList.toggle('tracing', !!x);
    if (x) tail(x, trace);
  };
  const placed = [];
  [...data]
    .sort((a, b) => (a.adtv20 || 0) - (b.adtv20 || 0))
    .forEach(x => {
      const r =
        (W < 500 ? 0.75 : 1) * (4 + Math.max(0, Math.min(6, Math.log10(Math.max(x.adtv20 || 1e6, 1e6) / 1e6) * 1.2)));
      const dot = svgEl('circle', {
        cx: xp(x.rot_x),
        cy: yp(x.rot_y),
        r,
        class: `dot rot-dot ${quadClass[x.rot_quadrant] || 'q-none'}${labels.has(x.ticker) ? ' named' : ''}`,
      });
      bindDot(dot, x);
      ['mouseenter', 'focus'].forEach(type => dot.addEventListener(type, () => follow(x)));
      ['mouseleave', 'blur'].forEach(type => dot.addEventListener(type, () => follow()));
      svg.append(dot);
      if (labels.has(x.ticker)) placed.push({ x, cx: xp(x.rot_x), cy: yp(x.rot_y), r });
    });
  placeLabels(svg, placed, W, H, m);
}
function renderReturnMap() {
  const host = $('#scatterChart');
  host.innerHTML = '';
  const data = state.filtered.filter(x => x.eligible);
  const W = Math.max(320, host.clientWidth || 700),
    H = W < 600 ? 340 : 460,
    m = { l: 48, r: 22, t: 18, b: 42 };
  const svg = document.createElementNS(svgNS, 'svg');
  svg.setAttribute('viewBox', `0 0 ${W} ${H}`);
  host.append(svg);
  if (!data.length) {
    svg.innerHTML = `<text x="50%" y="50%" text-anchor="middle" style="fill: var(--faint)">没有符合条件的 ETF</text>`;
    return;
  }
  const xs = data.map(x => x.r60 * 100),
    ys = data.map(x => x.r20 * 100);
  let xmin = Math.min(-2, ...xs),
    xmax = Math.max(2, ...xs),
    ymin = Math.min(-2, ...ys),
    ymax = Math.max(2, ...ys);
  const xp = v => m.l + ((v - xmin) / (xmax - xmin)) * (W - m.l - m.r),
    yp = v => H - m.b - ((v - ymin) / (ymax - ymin)) * (H - m.t - m.b);
  for (let i = 0; i <= 5; i++) {
    const xv = xmin + ((xmax - xmin) * i) / 5,
      yv = ymin + ((ymax - ymin) * i) / 5;
    const vl = document.createElementNS(svgNS, 'line');
    vl.setAttribute('x1', xp(xv));
    vl.setAttribute('x2', xp(xv));
    vl.setAttribute('y1', m.t);
    vl.setAttribute('y2', H - m.b);
    vl.setAttribute('class', Math.abs(xv) < 0.01 ? 'zero-line' : 'grid-line');
    svg.append(vl);
    const ht = document.createElementNS(svgNS, 'text');
    ht.setAttribute('x', xp(xv));
    ht.setAttribute('y', H - 16);
    ht.setAttribute('text-anchor', 'middle');
    ht.setAttribute('class', 'axis-label');
    ht.textContent = `${xv.toFixed(0)}%`;
    svg.append(ht);
    const hl = document.createElementNS(svgNS, 'line');
    hl.setAttribute('x1', m.l);
    hl.setAttribute('x2', W - m.r);
    hl.setAttribute('y1', yp(yv));
    hl.setAttribute('y2', yp(yv));
    hl.setAttribute('class', Math.abs(yv) < 0.01 ? 'zero-line' : 'grid-line');
    svg.append(hl);
    const vt = document.createElementNS(svgNS, 'text');
    vt.setAttribute('x', m.l - 9);
    vt.setAttribute('y', yp(yv) + 4);
    vt.setAttribute('text-anchor', 'end');
    vt.setAttribute('class', 'axis-label');
    vt.textContent = `${yv.toFixed(0)}%`;
    svg.append(vt);
  }
  const xlab = document.createElementNS(svgNS, 'text');
  xlab.setAttribute('x', (m.l + W - m.r) / 2);
  xlab.setAttribute('y', H - 1);
  xlab.setAttribute('text-anchor', 'middle');
  xlab.setAttribute('class', 'axis-label');
  xlab.textContent = '60日收益';
  svg.append(xlab);
  [
    [xp(0), m.t, xp(0), H - m.b],
    [m.l, yp(0), W - m.r, yp(0)],
  ].forEach(coords => {
    const line = document.createElementNS(svgNS, 'line');
    ['x1', 'y1', 'x2', 'y2'].forEach((a, i) => line.setAttribute(a, coords[i]));
    line.setAttribute('class', 'zero-line');
    svg.append(line);
  });
  const placed = [];
  const sorted = [...data].sort((a, b) => a.adtv20 - b.adtv20),
    labels = new Set(
      [...data]
        .filter(x => finite(x.score))
        .sort((a, b) => b.score - a.score)
        .slice(0, W < 500 ? 4 : 10)
        .map(x => x.ticker),
    );
  sorted.forEach(x => {
    const t = Math.max(0, Math.min(1, (x.r120 + 0.15) / 0.7));
    const r =
      (W < 500 ? 0.75 : 1) * (5 + Math.max(0, Math.min(7, Math.log10(Math.max(x.adtv20 || 1e6, 1e6) / 1e6) * 1.3)));
    const dot = document.createElementNS(svgNS, 'circle');
    dot.setAttribute('cx', xp(x.r60 * 100));
    dot.setAttribute('cy', yp(x.r20 * 100));
    dot.setAttribute('r', r);
    // Weak -> strong 120-day return, mixed from the theme's down/up colours.
    dot.style.fill = `color-mix(in oklab, var(--green) ${Math.round(t * 100)}%, var(--red))`;
    dot.setAttribute('fill-opacity', '.78');
    dot.setAttribute('class', 'dot');
    bindDot(dot, x);
    svg.append(dot);
    if (labels.has(x.ticker)) placed.push({ x, cx: xp(x.r60 * 100), cy: yp(x.r20 * 100), r });
  });
  placeLabels(svg, placed, W, H, m);
}

// Short display name for chart labels: drop the generic "ETF" so names stay compact
// (e.g. 中证A500ETF -> 中证A500, 芯片ETF华夏 -> 芯片华夏).
const shortName = ticker => (etfNames[ticker] || ticker).replace(/ETF/g, '') || ticker;

// Label the highest-scoring dots by name. Try four spots around each dot and skip a label
// whose every spot would overlap an earlier label or leave the plot: on a dense chart a
// missing label beats an unreadable pile (hover/tap still shows every ETF).
function placeLabels(svg, items, W, H, m) {
  const boxes = [];
  const hit = (a, b) => a.x < b.x + b.w && b.x < a.x + a.w && a.y < b.y + b.h && b.y < a.y + a.h;
  items
    .sort((a, b) => b.x.score - a.x.score)
    .forEach(({ x, cx, cy, r }) => {
      const lab = document.createElementNS(svgNS, 'text');
      lab.setAttribute('class', 'dot-label');
      lab.textContent = shortName(x.ticker);
      svg.append(lab);
      const { width: w, height: h } = lab.getBBox();
      const spots = [
        [cx + r + 3, cy - r + 2, 'start'],
        [cx - r - 3, cy - r + 2, 'end'],
        [cx + r + 3, cy + r + h - 2, 'start'],
        [cx - r - 3, cy + r + h - 2, 'end'],
      ];
      const fit = spots
        .map(([lx, ly, anchor]) => ({
          lx,
          ly,
          anchor,
          box: { x: anchor === 'end' ? lx - w : lx, y: ly - h + 3, w, h },
        }))
        .find(
          s =>
            s.box.x >= m.l &&
            s.box.x + s.box.w <= W - 2 &&
            s.box.y >= 0 &&
            s.box.y + s.box.h <= H - m.b &&
            !boxes.some(b => hit(b, s.box)),
        );
      if (!fit) return lab.remove();
      lab.setAttribute('x', fit.lx);
      lab.setAttribute('y', fit.ly);
      lab.setAttribute('text-anchor', fit.anchor);
      boxes.push(fit.box);
    });
}

function tableRow(x) {
  const fav = state.favorites.includes(x.ticker);
  const num = (v, extra = '') => `<td class="num ${extra}">${v}</td>`;
  const near = finite(x.near_high250) ? (x.near_high250 === 0 ? '新高' : pct(x.near_high250)) : '—';
  const cells = [
    `<td><button class="favorite" data-favorite="${x.ticker}" aria-label="${fav ? '取消收藏' : '收藏'}${x.ticker}"` +
      ` aria-pressed="${fav}">${fav ? '★' : '☆'}</button></td>`,
    `<td class="ticker-cell"><button type="button" class="ticker-link" aria-label="查看 ${x.ticker} ${etfName(x.ticker)} 详情">` +
      `<span class="ticker-code">${x.ticker}</span><span class="ticker-name">${etfName(x.ticker)}${premiumChip(x)}` +
      `${weeklySet.has(x.ticker) ? '<span class="pick-chip">周清单</span>' : ''}</span></button></td>`,
    num(
      finite(x.rule_rank) ? x.rule_rank : '—',
      `rule-rank${finite(x.rule_rank) && x.rule_rank <= weeklyTopN() ? ' top' : ''}`,
    ),
    `<td class="group-label">${escapeHTML(x.group)}</td>`,
    num(`¥${price(x.close)}`),
    ...['r20', 'r60', 'r120', 'rs60'].map(k => num(pct(x[k]), cls(x[k]))),
    num(`${finite(x.atr_pct) ? (x.atr_pct * 100).toFixed(1) : '—'}%`),
    num(near, x.near_high250 === 0 ? 'positive' : ''),
    num(scoreText(x.score), 'score-cell'),
    `<td class="rank-change">${rankChange(x.ticker)}</td>`,
    `<td><span class="table-chip ${statusClass(x.setup)}">${setupNames[x.setup]}</span></td>`,
  ];
  return `<tr data-code="${x.ticker}">${cells.join('')}</tr>`;
}
function renderTable() {
  $('#resultCount').textContent = `显示 ${state.filtered.length} / ${state.data.length} 只`;
  $('#tableBody').innerHTML = state.filtered.map(tableRow).join('');
  document.querySelectorAll('[data-favorite]').forEach(b =>
    b.addEventListener('click', e => {
      e.stopPropagation();
      const t = b.dataset.favorite;
      state.favorites = state.favorites.includes(t) ? state.favorites.filter(v => v !== t) : [...state.favorites, t];
      applyFilters();
    }),
  );
  if (!state.filtered.length)
    $('#tableBody').innerHTML =
      '<tr><td colspan="14" class="empty-note">没有符合条件的 ETF；可重置筛选或取消「仅看自选」。</td></tr>';
  document.querySelectorAll('#tableBody tr[data-code]').forEach(el => {
    el.addEventListener('click', () => openDrawer(state.data.find(x => x.ticker === el.dataset.code)));
  });
}

function openDrawer(x) {
  if (!x) return;
  previousFocus = document.activeElement;
  state.selected = x;
  const stats = [
    ['20日收益', pct(x.r20), cls(x.r20)],
    ['60日收益', pct(x.r60), cls(x.r60)],
    ['120日收益', pct(x.r120), cls(x.r120)],
    ['60日相对沪深300', pct(x.rs60), cls(x.rs60)],
    ['ATR / 价格', `${finite(x.atr_pct) ? (x.atr_pct * 100).toFixed(2) : '—'}%`, ''],
    ['距120日高点', pct(x.from_high120), cls(x.from_high120)],
    ...(x.rot_quadrant && x.rot_quadrant !== 'Benchmark'
      ? [
          ['相对沪深300轮动', quadChip(x.rot_quadrant), ''],
          ['相对趋势', finite(x.rot_x) ? `${x.rot_x >= 0 ? '+' : ''}${x.rot_x.toFixed(2)}%` : '—', cls(x.rot_x)],
          ['相对动量（10日）', finite(x.rot_y) ? `${x.rot_y >= 0 ? '+' : ''}${x.rot_y.toFixed(2)}` : '—', cls(x.rot_y)],
        ]
      : []),
    ...(finite(x.m13612w) ? [['13612W动量（年化）', pct(x.m13612w), cls(x.m13612w)]] : []),
  ].map(v => `<div class="detail-stat"><span>${v[0]}</span><b class="${v[2]}">${v[1]}</b></div>`);
  const zone = `<b>${price(x.pullback_low)}–${price(x.pullback_high)}</b>`;
  const steps = [
    x.setup === 'Strong / wait pullback'
      ? `距EMA20超过2.5倍ATR，处于加速段；回踩区 ${zone} 仅作参考，2022–2026年回测中此类状态之后未见系统性回落，追高波动也更大。`
      : `回踩观察区 ${zone}，观察是否止跌。`,
    `趋势延续的突破触发参考为 <b>${price(x.breakout_trigger)}</b>。`,
    `结构失效参考 <b>${price(x.stop_ref)}</b>；当前至该位置约 <b>${pct(x.stop_pct)}</b>。`,
  ].map((text, i) => `<div class="trade-step"><b>${['回踩区', '突破触发', '失效参考'][i]}</b><div>${text}</div></div>`);
  $('#drawerContent').innerHTML = [
    `<h2 class="detail-code">${etfName(x.ticker)}</h2>`,
    `<p class="detail-meta">${x.ticker}，${escapeHTML(x.group)}</p>`,
    `<p class="detail-meta">${x.date || '无有效日期'} 收盘 ¥${price(x.close)}（${x.cached ? '同源缓存' : '同花顺前复权日线'}）</p>`,
    `<div class="detail-score"><b>${scoreText(x.score)}</b><span>综合动量评分</span></div>`,
    `<div class="detail-grid">${stats.join('')}</div>`,
    premiumDetail(x),
    `<div class="trade-plan"><h3>${setupNames[x.setup]}</h3>${steps.join('')}</div>`,
    holdingsDetail(x),
    exposureDetail(x),
  ].join('');
  $('#detailDrawer').inert = false;
  $('#detailDrawer').classList.add('open');
  $('#drawerBackdrop').classList.add('open');
  $('#detailDrawer').setAttribute('aria-hidden', 'false');
  $('#drawerClose').focus();
}
function closeDrawer() {
  $('#detailDrawer').classList.remove('open');
  $('#drawerBackdrop').classList.remove('open');
  $('#detailDrawer').setAttribute('aria-hidden', 'true');
  $('#detailDrawer').inert = true;
  previousFocus?.focus();
}
function showTip(e, x) {
  $('#tooltip').innerHTML =
    `<b>${etfName(x.ticker)}</b> ${x.ticker}<br>评分 ${scoreText(x.score)}，距250日高 ${pct(x.near_high250)}<br>20日 ${pct(x.r20)}，60日 ${pct(x.r60)}，120日 ${pct(x.r120)}` +
    (x.rot_quadrant && x.rot_quadrant !== 'Benchmark' ? `<br>相对沪深300：${quadNames[x.rot_quadrant]}` : '');
  $('#tooltip').style.display = 'block';
  moveTip(e);
}
function moveTip(e) {
  $('#tooltip').style.left = `${Math.min(innerWidth - 230, e.clientX + 13)}px`;
  $('#tooltip').style.top = `${e.clientY + 13}px`;
}
function hideTip() {
  $('#tooltip').style.display = 'none';
}

function bind() {
  $('#watchOnly').addEventListener('click', () => {
    state.watchOnly = !state.watchOnly;
    applyFilters();
  });
  $('#resetFilters').addEventListener('click', () => {
    Object.assign(state, { query: '', group: 'all', setup: 'all', watchOnly: false, sortKey: 'rule_rank', sortDir: 1 });
    syncControls();
    applyFilters();
  });
  $('#searchInput').addEventListener('input', e => {
    state.query = e.target.value.trim().toLowerCase();
    applyFilters();
  });
  $('#groupSelect').addEventListener('change', e => {
    state.group = e.target.value;
    applyFilters();
  });
  document.querySelectorAll('#setupFilter button').forEach(b =>
    b.addEventListener('click', () => {
      document.querySelectorAll('#setupFilter button').forEach(x => x.classList.remove('active'));
      b.classList.add('active');
      state.setup = b.dataset.setup;
      syncControls();
      applyFilters();
    }),
  );
  document.querySelectorAll('th[data-sort]').forEach(th =>
    th.addEventListener('click', () => {
      const key = th.dataset.sort;
      state.sortDir =
        state.sortKey === key ? -state.sortDir : ['ticker', 'group', 'setup', 'rule_rank'].includes(key) ? 1 : -1;
      state.sortKey = key;
      applyFilters();
    }),
  );
  document.querySelectorAll('#mapToggle button').forEach(b =>
    b.addEventListener('click', () => {
      state.mapView = b.dataset.map;
      try {
        localStorage.setItem('jade-map-view', state.mapView);
      } catch {}
      renderScatter();
    }),
  );
  $('#drawerClose').addEventListener('click', closeDrawer);
  $('#drawerBackdrop').addEventListener('click', closeDrawer);
  addEventListener('keydown', e => {
    if (e.key === 'Escape') closeDrawer();
    if (e.key === 'Tab' && $('#detailDrawer').classList.contains('open')) trapFocus(e);
  });
  let timer;
  addEventListener('resize', () => {
    clearTimeout(timer);
    timer = setTimeout(() => {
      renderScatter();
    }, 120);
  });
}

function renderSectors() {
  const groups = [...new Set(state.data.map(x => x.group))]
    .map(group => {
      const all = state.data.filter(x => x.group === group),
        d = all.filter(x => x.eligible),
        avg = k => {
          const v = d.map(r => r[k]).filter(finite);
          return v.length ? v.reduce((s, x) => s + x, 0) / v.length : null;
        };
      return {
        group,
        count: d.length,
        total: all.length,
        score: avg('score'),
        returns: [20, 60, 120].map(n => avg(`r${n}`)),
        aligned: d.filter(r => r.trend_aligned).length,
        rising: d.filter(r => r.rot_quadrant === 'Leading' || r.rot_quadrant === 'Improving').length,
        rotated: d.some(r => r.rot_quadrant),
        best: d.length > 1 ? d.filter(r => finite(r.score)).sort((a, b) => b.score - a.score)[0] : null,
      };
    })
    .sort((a, b) => (b.score ?? -Infinity) - (a.score ?? -Infinity));
  const scored = groups.filter(g => finite(g.score)),
    others = groups.filter(g => !finite(g.score));
  const compact = !state.sectorsExpanded && scored.length > 8;
  const shown = compact ? [...scored.slice(0, 5), ...scored.slice(-3), ...others] : groups;
  const toggle =
    scored.length > 8
      ? `<button type="button" class="heat-toggle" id="sectorToggle">${compact ? `展开全部 ${groups.length} 组` : '收起'}</button>`
      : '';
  $('#sectorGrid').innerHTML =
    '<div class="heat-row heat-head"><span>板块 / 动量分</span><span>20日</span><span>60日</span><span>120日</span><span>多头 / 有效</span></div>' +
    shown
      .map(
        g =>
          `<button type="button" class="heat-row${g.best ? ' has-best' : ''}" data-group="${escapeHTML(g.group)}"><span><b>${escapeHTML(g.group)}</b><small>${finite(g.score) ? `评分 ${scoreText(g.score)}` : '不评分'}，${g.count}/${g.total} 有效${g.rotated ? `，领先+改善 ${g.rising}` : ''}</small></span>${g.best ? `<span class="best-chip"><i>最强</i>${escapeHTML(shortName(g.best.ticker))} ${scoreText(g.best.score)}</span>` : ''}${g.returns.map(v => `<span class="heat-cell ${cls(v)}">${pct(v)}</span>`).join('')}<span>${g.aligned}/${g.count}<small>${g.count ? Math.round((g.aligned / g.count) * 100) : 0}% 多头</small></span></button>`,
      )
      .join('') +
    toggle;
  const tg = $('#sectorToggle');
  if (tg)
    tg.addEventListener('click', () => {
      state.sectorsExpanded = !state.sectorsExpanded;
      renderSectors();
    });
  document.querySelectorAll('[data-group]').forEach(b =>
    b.addEventListener('click', () => {
      state.group = b.dataset.group;
      syncControls();
      applyFilters();
      $('.table-section').scrollIntoView({ behavior: 'smooth' });
    }),
  );
}
function marketRegime([b20, b60, b120], n) {
  if (!n) return ['暂无有效样本', '完整窗口不足，暂不判断市场强弱。'];
  if (Math.max(b20, b60, b120) < 0.4)
    return ['多数样本下跌，强势集中于少数方向', '三个周期上涨比例均低于40%；周期表现一致，但不代表整体强势。'];
  if (b120 > 0.65 && b20 < 0.4) return ['长趋势仍在，短线动量收缩', '多数样本保留120日涨幅，但短线参与度不足。'];
  if (b20 > 0.6 && b60 > 0.6) return ['短中期动量扩散', '20日与60日上涨比例均超过60%，上涨参与度较高。'];
  if (b20 > 0.6 && b60 < 0.4) return ['短线回升，中期仍弱', '短线参与度改善，中期趋势尚未同步恢复。'];
  return ['结构分化，等待趋势确认', '各周期参与度尚未形成一致强势，结合板块与趋势状态观察。'];
}
function savePreferences() {
  try {
    localStorage.setItem(
      'jade-preferences-v1',
      JSON.stringify({
        ...Object.fromEntries(
          ['query', 'group', 'setup', 'sortKey', 'sortDir', 'watchOnly', 'favorites', 'capital'].map(k => [
            k,
            state[k],
          ]),
        ),
        v: 2,
      }),
    );
  } catch {}
}
function restorePreferences() {
  try {
    const p = JSON.parse(localStorage.getItem('jade-preferences-v1') || '{}');
    if (typeof p.query === 'string') state.query = p.query;
    if (['all', ...state.data.map(x => x.group)].includes(p.group)) state.group = p.group;
    if (['all', 'actionable', 'watch', 'avoid'].includes(p.setup)) state.setup = p.setup;
    // Before v2 the table sorted by the model score; start returning visitors on the rule's order.
    if (p.v >= 2 && [...document.querySelectorAll('th[data-sort]')].some(x => x.dataset.sort === p.sortKey))
      state.sortKey = p.sortKey;
    if (p.v >= 2 && [1, -1].includes(p.sortDir)) state.sortDir = p.sortDir;
    if (finite(p.capital) && p.capital > 0) state.capital = p.capital;
    state.watchOnly = p.watchOnly === true;
    state.favorites = Array.isArray(p.favorites) ? p.favorites.filter(t => state.data.some(x => x.ticker === t)) : [];
  } catch {}
  syncControls();
}
function syncControls() {
  $('#searchInput').value = state.query;
  $('#groupSelect').value = state.group;
  document.querySelectorAll('#setupFilter button').forEach(b => {
    b.classList.toggle('active', b.dataset.setup === state.setup);
    b.setAttribute('aria-pressed', String(b.dataset.setup === state.setup));
  });
}
function rankChange(ticker) {
  const change = payload.comparison?.changes?.[ticker];
  return change
    ? change.rank_delta > 0
      ? `↑ ${change.rank_delta}`
      : change.rank_delta < 0
        ? `↓ ${-change.rank_delta}`
        : '—'
    : '暂无';
}
function renderChanges() {
  const c = payload.comparison;
  $('#comparisonDate').textContent = c?.asof ? `对比 ${c.asof}` : '暂无对照';
  // Nothing to compare: hide the whole panel rather than show an empty box every day.
  document.querySelector('.changes-section').hidden = !c?.changes;
  if (!c?.changes) {
    $('#dailyChanges').innerHTML =
      '<p class="empty-note">暂无同口径的较早快照。模型、数据源、观察池版本变化，或两天都有新鲜评分的ETF不足90%时暂停比较；不推算历史排名。</p>';
    return;
  }
  const items = Object.entries(c.changes),
    names = list =>
      list.length
        ? list
            .slice(0, 5)
            .map(([t]) => `${etfName(t)} ${t}`)
            .join('、')
        : '无';
  const rises = items.filter(([, v]) => v.rank_delta > 0).sort((a, b) => b[1].rank_delta - a[1].rank_delta);
  $('#dailyChanges').innerHTML =
    [
      [
        '排名上升',
        rises.length
          ? rises
              .slice(0, 3)
              .map(([t, v]) => `${etfName(t)} ↑${v.rank_delta}`)
              .join('、')
          : '无',
      ],
      ['新进入强势', names(items.filter(([, v]) => v.entered_strong))],
      ['新转为趋势破坏', names(items.filter(([, v]) => v.broken))],
    ]
      .map(([title, text]) => `<article><span>${title}</span><p>${text}</p></article>`)
      .join('') +
    (c.excluded?.length
      ? `<p class="empty-note">${c.excluded.length} 只两天未都有新鲜评分，不参与比较：${escapeHTML(c.excluded.map(t => `${etfNames[t] || t} ${t}`).join('、'))}。名次在其余 ${items.length} 只中计算。</p>`
      : '');
}
// The page can be opened long after it was built; check freshness against today's date.
function bjNow() {
  const t = new Date(Date.now() + 8 * 3600e3).toISOString();
  return { date: t.slice(0, 10), time: t.slice(11, 16) };
}
function addDays(d, n) {
  const t = new Date(d + 'T00:00:00Z');
  t.setUTCDate(t.getUTCDate() + n);
  return t.toISOString().slice(0, 10);
}
function staleness(p, now = bjNow()) {
  const cal = p.calendar;
  if (!cal || !p.asof) return null;
  const closed = new Set(cal.holidays),
    trading = d => {
      const w = new Date(d + 'T00:00:00Z').getUTCDay();
      return w > 0 && w < 6 && !closed.has(d);
    };
  // Today's bar counts as final from 20:00 Beijing; allow until update_after before expecting it.
  let expected = now.time >= (cal.update_after || '21:00') ? now.date : addDays(now.date, -1);
  while (!trading(expected)) expected = addDays(expected, -1);
  let lag = 0;
  for (let d = addDays(p.asof, 1); d <= expected && lag < 60; d = addDays(d, 1)) if (trading(d)) lag++;
  const unknown = [...new Set([now.date.slice(0, 4), p.asof.slice(0, 4)])].filter(y => !cal.known.includes(Number(y)));
  return { lag, expected, unknown };
}
function renderStaleness() {
  const s = staleness(payload),
    box = $('#staleBanner');
  if (!s || !box) return;
  if (s.lag < 1) {
    box.hidden = true;
    return;
  }
  box.hidden = false;
  box.innerHTML = `<b>数据可能已过期</b>：页面数据截止 ${escapeHTML(payload.asof)}，按交易日历此时应已更新到 ${escapeHTML(s.expected)}，落后 ${s.lag} 个交易日。自动更新可能失败或延迟，周度清单与评分均以页面数据日期为准。${s.unknown.length ? `（${escapeHTML(s.unknown.join('、'))}年休市安排未收录，仅按工作日估算）` : ''}`;
}
// Appearance: follow the system, or a per-browser choice (auto -> light -> dark).
const themeNames = { auto: '跟随系统', light: '浅色', dark: '深色' };
// Inline SVG (not text glyphs) so the icons render identically on every device.
const themeIcons = {
  auto: '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="8"/><path d="M12 4a8 8 0 0 0 0 16z" class="fill"/></svg>',
  light:
    '<svg viewBox="0 0 24 24" aria-hidden="true"><circle cx="12" cy="12" r="4"/><path d="M12 2.5v2.2M12 19.3v2.2M2.5 12h2.2M19.3 12h2.2M5.3 5.3l1.6 1.6M17.1 17.1l1.6 1.6M5.3 18.7l1.6-1.6M17.1 6.9l1.6-1.6"/></svg>',
  dark: '<svg viewBox="0 0 24 24" aria-hidden="true"><path d="M20 14.6A8 8 0 0 1 9.4 4a8 8 0 1 0 10.6 10.6z"/></svg>',
};
function currentTheme() {
  return document.documentElement.dataset.theme || 'auto';
}
function setTheme(theme) {
  if (theme === 'auto') delete document.documentElement.dataset.theme;
  else document.documentElement.dataset.theme = theme;
  try {
    if (theme === 'auto') localStorage.removeItem('jade-theme');
    else localStorage.setItem('jade-theme', theme);
  } catch (e) {}
  const button = document.getElementById('themeToggle');
  if (button) {
    button.innerHTML = themeIcons[theme];
    button.setAttribute('aria-label', `外观：${themeNames[theme]}，点击切换`);
    button.title = `外观：${themeNames[theme]}`;
  }
}
function bindTheme() {
  const order = ['auto', 'light', 'dark'];
  setTheme(currentTheme());
  document.getElementById('themeToggle')?.addEventListener('click', () => {
    setTheme(order[(order.indexOf(currentTheme()) + 1) % order.length]);
  });
}
// On a phone the two charts start folded; the button only shows at that width (CSS).
function bindFolds() {
  document.querySelectorAll('.foldable').forEach(sec => {
    const head = sec.querySelector('.panel-head');
    if (!head || head.querySelector('.fold-toggle')) return;
    const b = document.createElement('button');
    b.type = 'button';
    b.className = 'fold-toggle';
    b.setAttribute('aria-expanded', 'false');
    b.textContent = '展开';
    b.addEventListener('click', () => {
      const open = sec.classList.toggle('open');
      b.setAttribute('aria-expanded', String(open));
      b.textContent = open ? '收起' : '展开';
    });
    head.appendChild(b);
  });
}
function init() {
  bindTheme();
  bindFolds();
  try {
    state.data = payload.rows;
    state.filtered = [...state.data];
    $('#asOf').textContent = `数据截止 ${payload.asof}，同花顺日线`;
    const invalid = state.data.filter(x => !x.eligible).length,
      cached = state.data.filter(x => x.cached).length;
    $('#dataQuality').textContent =
      `${payload.offline ? '离线快照，' : ''}${payload.generated.replace('T', ' ').replace('+08:00', '').slice(0, 16)} 北京时间更新，${state.data.length - invalid}/${state.data.length} 只完整${cached ? `，${cached} 只用缓存` : ''}`;
    if (invalid || cached || payload.asof < payload.requested_cutoff) $('#dataQuality').classList.add('warning');
    $('#healthSummary').innerHTML = `数据运行记录 <span>${payload.errors.length} 条提醒</span>`;
    $('#healthLog').innerHTML = payload.errors.length
      ? '<ul>' + payload.errors.map(e => `<li>${escapeHTML(e)}</li>`).join('') + '</ul>'
      : '<p>本次同花顺行情请求全部完成。' + (cached ? '存在缓存，请查看数据时间。' : '未使用缓存。') + '</p>';
    const groups = [...new Set(state.data.map(x => x.group))];
    $('#groupSelect').innerHTML += groups
      .map(g => `<option value="${escapeHTML(g)}">${escapeHTML(g)}</option>`)
      .join('');
    document.querySelectorAll('th[data-sort]').forEach(th => {
      th.innerHTML = `<button type="button" class="sort-btn">${th.innerHTML}</button>`;
    });
    restorePreferences();
    try {
      if (localStorage.getItem('jade-map-view') === 'rotation') state.mapView = 'rotation';
    } catch {}
    $('#mapToggle').hidden = !hasRotation();
    renderStaleness();
    renderWeekly();
    renderKPIs();
    renderRegimeState();
    renderChanges();
    bind();
    applyFilters();
  } catch (err) {
    document.querySelector('main').innerHTML =
      `<div class="error-state"><h2>数据载入失败</h2><p>${escapeHTML(err.message)}</p></div>`;
  }
}

const assetNames = { equity: '权益', commodity: '商品', bond: '债券', convertible: '可转债' };
const clusterMembers = Object.fromEntries(
  [...new Set(payload.rows.map(r => r.cluster).filter(Boolean))].map(c => [
    c,
    payload.rows.filter(r => r.cluster === c).map(r => r.ticker),
  ]),
);
function premiumChip(x) {
  if (!finite(x.premium) || Math.abs(x.premium) < 0.01) return '';
  return `<span class="premium-chip ${Math.abs(x.premium) >= 0.03 ? 'hot' : ''}" title="收盘价相对${escapeHTML(x.nav_date || '')}单位净值">${x.premium > 0 ? '溢价' : '折价'} ${(Math.abs(x.premium) * 100).toFixed(1)}%</span>`;
}
function premiumDetail(x) {
  if (!('premium' in x)) return '';
  if (!finite(x.premium)) return '<p class="detail-note">跨境ETF：本次未取得净值，溢价暂不显示。</p>';
  const warn =
    Math.abs(x.premium) >= 0.03 ? '溢价变化会直接影响场内收益，动量中可能含有溢价扩张成分。' : '溢折价处于常见范围。';
  return `<p class="detail-note">跨境ETF · 相对 ${escapeHTML(x.nav_date)} 单位净值 <b class="${x.premium >= 0.03 ? 'negative' : ''}">${x.premium > 0 ? '溢价' : '折价'} ${(Math.abs(x.premium) * 100).toFixed(2)}%</b>。${warn}</p>`;
}
const holdingKinds = { stock: '股票', bond: '债券', fund: '基金' };
function holdingsDetail(x) {
  const h = payload.holdings?.[x.ticker];
  if (!h) return '';
  const section = body => `<div class="shadow-panel"><h3>主要持仓</h3>${body}</div>`;
  if (h.status === 'none')
    return section(
      x.asset_class === 'commodity'
        ? '<p>商品ETF持有实物或期货合约，没有股票或债券持仓可列。</p>'
        : '<p>同花顺没有这只基金的持仓披露。</p>',
    );
  if (h.status !== 'ok') {
    const why = h.status === 'stale' ? '已经过期' : '权重合计超过100%，数据有误';
    return section(`<p>同花顺给出的最近一期披露是 ${escapeHTML(h.date)}，${why}，因此不列出。</p>`);
  }
  const total = h.items.reduce((sum, i) => sum + i.weight, 0);
  const top = h.items[0].weight;
  const rows = h.items.map(
    i =>
      `<li><span>${escapeHTML(i.name)} <small>${escapeHTML(i.code)}</small></span><b>${i.weight.toFixed(2)}%</b><i><i style="width:${((i.weight / top) * 100).toFixed(1)}%"></i></i></li>`,
  );
  return section(
    `<p>前 ${h.items.length} 只${holdingKinds[h.kind] || '证券'}合计占基金净值 <b>${total.toFixed(1)}%</b>。</p>` +
      `<ol class="holding-list">${rows.join('')}</ol>` +
      `<p class="detail-note">来自截至 ${escapeHTML(h.date)} 的定期报告，不是当前持仓，也不是指数的完整成分名单。</p>`,
  );
}
function exposureDetail(x) {
  const lines = [];
  if (x.market && x.market !== '境内')
    lines.push(
      `${x.market === '港股' ? '港股' : '海外'}资产：场内价格以人民币计价，含汇率与溢价变化；不计入A股市场宽度。`,
    );
  if (x.added) lines.push(`${escapeHTML(x.added)} 起加入观察池，从这一天起才参与周度清单，纸面跟踪不会回溯计入。`);
  if (x.cluster)
    lines.push(
      `同类暴露「${escapeHTML(x.cluster)}」：${clusterMembers[x.cluster]
        .filter(t => t !== x.ticker)
        .map(t => `${etfName(t)} ${t}`)
        .join('、')}。近一年日收益相关性 ≥ 0.95，排名靠前时可能代表同一主题。`,
    );
  if (x.eligible && x.asset_class !== 'equity')
    lines.push(
      `${assetNames[x.asset_class]}类资产不与股票ETF一起排名，因此没有综合评分；绝对动量 <b>${x.abs_momentum ? '成立' : '不成立'}</b>（120日收益高于货币ETF同期收益，且收盘在120日均线上方）。`,
    );
  return lines.length
    ? `<div class="shadow-panel"><h3>暴露与资产类别</h3>${lines.map(l => `<p>${l}</p>`).join('')}</div>`
    : '';
}
function rotationCounts() {
  const q = payload.rows.filter(x => x.eligible && x.rot_quadrant && x.rot_quadrant !== 'Benchmark');
  if (!q.length) return '';
  const n = k => q.filter(x => x.rot_quadrant === k).length;
  return `<small class="rotation-counts">相对沪深300（${q.length}只）：${['Leading', 'Improving', 'Weakening', 'Lagging'].map(k => `<span>${quadChip(k)} ${n(k)}</span>`).join('')}</small>`;
}
function renderRegimeState() {
  const r = payload.regime;
  if (!r) return;
  const map = {
    risk_on: ['偏进攻', 'sector-up'],
    neutral: ['中性', 'sector-flat'],
    risk_off: ['偏防守', 'sector-down'],
  };
  const [label, klass] = map[r.state] || ['—', ''];
  $('#regimeState').innerHTML =
    `<span class="regime-chip ${r.state}">双动量状态：${label}</span><small>沪深300 120日 ${pct(r.bench_r120)}，现金 ${pct(r.hurdle)}（${escapeHTML(r.hurdle_source || '')}）；A股权益60日上涨占比 ${finite(r.breadth60) ? Math.round(r.breadth60 * 100) + '%' : '—'}</small>${rotationCounts()}<small class="regime-caveat">仅作背景：2022–2026回测中，按大盘趋势进出（如跌破200日线换国债）跑输一直持有沪深300，因此不作为买卖信号。</small>`;
  renderIndexStrip();
}
function trapFocus(e) {
  const items = [...$('#detailDrawer').querySelectorAll('button,[href],[tabindex]:not([tabindex="-1"])')].filter(
    el => !el.disabled,
  );
  if (!items.length) return;
  const first = items[0],
    last = items[items.length - 1];
  if (!$('#detailDrawer').contains(document.activeElement)) {
    e.preventDefault();
    first.focus();
  } else if (e.shiftKey && document.activeElement === first) {
    e.preventDefault();
    last.focus();
  } else if (!e.shiftKey && document.activeElement === last) {
    e.preventDefault();
    first.focus();
  }
}
const weekly = payload.weekly;
const weeklySet = new Set(((weekly && weekly.picks) || []).map(p => p.ticker));
function navChart(nav) {
  const W = 520,
    H = 150,
    P = 8;
  const vals = nav.flatMap(p => [p.s, p.b, p.e]);
  const lo = Math.min(1, ...vals),
    hi = Math.max(1, ...vals);
  const x = i => P + (W - 2 * P) * (nav.length < 2 ? 1 : i / (nav.length - 1)),
    y = v => H - P - (H - 2 * P) * ((v - lo) / (hi - lo || 1));
  const line = k => nav.map((p, i) => `${i ? 'L' : 'M'}${x(i).toFixed(1)},${y(p[k]).toFixed(1)}`).join('');
  return `<svg class="track-chart" viewBox="0 0 ${W} ${H}" preserveAspectRatio="none" role="img" aria-label="纸面跟踪净值"><line x1="${P}" x2="${W - P}" y1="${y(1)}" y2="${y(1)}" class="base"/><path d="${line('e')}" class="ew"/><path d="${line('b')}" class="bench"/><path d="${line('s')}" class="strat"/></svg>`;
}
// Backtest figures come from reports/backtest.json (payload.backtest); never hard-code them here.
const pct1 = v => (finite(v) ? `${v >= 0 ? '+' : '−'}${Math.abs(v * 100).toFixed(1)}%` : '—');
function btText() {
  const b = payload.backtest;
  if (!b) return '回测结果见 reports/backtest.md。';
  let t = `${b.start.slice(0, 7)}至${b.end.slice(0, 7)}回测（次日开盘成交、单边${(b.cost * 100).toFixed(1)}%）年化${pct1(b.cagr)}、最大回撤${pct1(b.mdd)}，同期沪深300 ${pct1(b.bench_cagr)}、权益ETF等权 ${pct1(b.ew_cagr)}。`;
  if (b.grid_range)
    t += `参数稍变（跳过0–20日、前3–10名）时年化在${pct1(b.grid_range[0])}到${pct1(b.grid_range[1])}之间。`;
  const c = (b.costs || []).find(x => Math.abs(x.cost - 0.003) < 1e-9);
  if (c) t += `单边成本提高到0.3%时年化${pct1(c.cagr)}。`;
  if (b.subsample)
    t += `随机去掉30%的观察池，年化5–95分位为${pct1(b.subsample.cagr_p5)}～${pct1(b.subsample.cagr_p95)}。`;
  if (b.deflated)
    t += `按约${b.deflated.trials}次试验做多重检验校正后，真实优势成立的概率（DSR）约${Math.round(b.deflated.dsr * 100)}%。`;
  return t;
}
function trackPanel(tr) {
  // Too few sessions for a meaningful curve: say so instead of drawing a near-empty chart.
  const chart =
    tr.days < 10
      ? `<p class="track-pending">数据积累中：已跟踪 ${tr.days} 个交易日，满两周后显示净值曲线。</p>`
      : navChart(tr.nav);
  const diff = tr.strategy.total - tr.benchmark.total;
  const verdict =
    diff >= 0
      ? `<span class="positive">跑赢沪深300 ${pct(diff)}</span>`
      : `<span class="negative">跑输沪深300 ${pct(-diff)}</span>`;
  const legend = [
    `<span class="strat">周度清单 ${pct(tr.strategy.total)}</span>`,
    `<span class="bench">沪深300ETF ${pct(tr.benchmark.total)}</span>`,
    `<span class="ew">权益ETF等权 ${pct(tr.equal_weight.total)}</span>`,
    tr.strategy.mdd != null ? `<span>清单最大回撤 ${pct(tr.strategy.mdd)}</span>` : '',
    tr.legacy ? `<span>原规则(不跳过)对照 ${pct(tr.legacy.total)}</span>` : '',
  ];
  const head =
    `<b>纸面跟踪 ${verdict}</b><span>自 ${escapeHTML(weekly.track_start)} 收盘信号起 ${tr.weeks} 周，次日开盘成交，` +
    `已扣单边${(weekly.cost * 100).toFixed(1)}%成本</span>`;
  return `<div class="track"><div class="track-head">${head}</div>${evidenceLine(tr)}${chart}<div class="track-legend">${legend.join('')}</div></div>`;
}
function trackPending() {
  return (
    `<div class="track"><div class="track-head"><b>纸面跟踪</b><span>按 ${escapeHTML(weekly.track_start)} 收盘信号，` +
    `${escapeHTML(weekly.trade_date)} 开盘建仓后开始计入；次日开盘成交，单边成本0.1%。</span></div></div>`
  );
}
function pickCard(p, i) {
  const near = finite(p.near_high) ? (p.near_high > -0.0005 ? '处于新高' : '距高 ' + pct(p.near_high)) : '距高 —';
  return [
    `<button class="pick-card" data-code="${p.ticker}"><span class="pick-rank">${i + 1}</span>`,
    `<b>${etfName(p.ticker)}</b><small>${p.ticker}${weekly.buy.includes(p.ticker) ? ' <em>新进</em>' : ''}</small>`,
    `<span class="pick-metric" title="排序依据：${weekly.skip}个交易日前的收盘价相对当时250日最高收盘价">`,
    `${p.signal > -0.0005 ? '5日前处于新高' : '5日前距高 ' + pct(p.signal)}</span>`,
    premiumChip(state.data.find(x => x.ticker === p.ticker) || {}),
    `<span class="pick-sub">当前${near}，60日 ${pct(p.r60)}</span></button>`,
  ].join('');
}
// Rebalance calculator: equal-weight lots (100 units) for a capital the visitor types in.
// Prices are the latest close; the rule trades at the next open, so amounts are estimates.
function planRows(capital) {
  const next = weekly.holding_from === 'next';
  const per = capital / weekly.picks.length;
  const rows = weekly.picks.map(p => {
    const r = state.data.find(x => x.ticker === p.ticker) || {};
    const px = r.close;
    const lots = finite(px) && px > 0 ? Math.floor(per / (px * 100)) : null;
    const action = !next ? '持有' : weekly.buy.includes(p.ticker) ? '买入' : '调整到';
    return { ticker: p.ticker, action, px, lots, amount: lots != null ? lots * 100 * px : null };
  });
  if (next)
    weekly.sell.forEach(t => rows.unshift({ ticker: t, action: '全部卖出', px: null, lots: null, amount: null }));
  return rows;
}
function renderPlan() {
  const box = $('#planBody');
  if (!box) return;
  const capital = state.capital;
  if (!finite(capital) || capital <= 0) {
    box.innerHTML = '<p class="weekly-note muted">输入准备投入的总资金，按等权算出每只买多少手（1手=100份）。</p>';
    return;
  }
  const rows = planRows(capital);
  const yuan = v => (finite(v) ? `¥${Math.round(v).toLocaleString('zh-CN')}` : '—');
  const used = rows.reduce((a, r) => a + (r.amount || 0), 0);
  const tooSmall = rows.some(r => r.lots === 0);
  box.innerHTML =
    `<table class="plan-table"><thead><tr><th>ETF</th><th>操作</th><th class="num">参考价</th><th class="num">手数</th><th class="num">金额</th></tr></thead><tbody>` +
    rows
      .map(
        r =>
          `<tr class="${r.action === '全部卖出' ? 'sell' : r.action === '买入' ? 'buy' : ''}"><td>${etfName(r.ticker)}<small> ${r.ticker}</small></td><td>${r.action}</td>` +
          `<td class="num">${finite(r.px) ? price(r.px) : '—'}</td><td class="num">${r.lots ?? '—'}</td><td class="num">${yuan(r.amount)}</td></tr>`,
      )
      .join('') +
    `</tbody></table><p class="weekly-note muted">合计 ${yuan(used)}，剩余现金 ${yuan(capital - used)}。按 ${escapeHTML(payload.asof)} 收盘价估算，规则在${weekly.holding_from === 'next' ? ` ${escapeHTML(weekly.trade_date)} ` : '调仓日'}开盘成交，实际金额以成交价为准；未计佣金。${tooSmall ? '资金太少，有的ETF买不到1手，等权会明显偏离。' : ''}资金只保存在本浏览器。</p>`;
}
function planPanel() {
  const v = finite(state.capital) && state.capital > 0 ? state.capital : '';
  return `<div class="panel plan-panel"><div class="panel-head"><h3>调仓计算</h3><label class="plan-input"><span>总资金（元）</span><input id="planCapital" type="number" inputmode="numeric" min="0" step="10000" placeholder="如 100000" value="${v}" /></label></div><div id="planBody"></div></div>`;
}
function bindPlan() {
  const input = $('#planCapital');
  if (!input) return;
  input.addEventListener('input', () => {
    const n = Number(input.value);
    state.capital = Number.isFinite(n) && n > 0 ? n : null;
    renderPlan();
    savePreferences();
  });
  renderPlan();
}
// How much the paper track and the backtest can be trusted, said where the result is shown.
function evidenceLine(tr) {
  const peak = Math.max(...tr.nav.map(p => p.s));
  const dd = tr.nav.length ? tr.nav[tr.nav.length - 1].s / peak - 1 : null;
  const dsr = payload.backtest?.deflated?.dsr;
  const parts = [
    `样本外只有 ${tr.weeks} 周，还不足以判断规则是否有效`,
    finite(dsr) ? `回测扣除多重检验后，真实优势成立的概率约 ${Math.round(dsr * 100)}%（通常要求 ≥95%）` : '',
    finite(dd) ? `当前较跟踪期高点回撤 ${pct(dd)}` : '',
  ].filter(Boolean);
  return `<p class="evidence"><b>证据强度：弱。</b>${parts.join('；')}。</p>`;
}
function renderWeekly() {
  const bm = document.getElementById('btMethod');
  if (bm) bm.textContent = btText();
  const box = $('#weeklySection');
  if (!weekly) {
    box.innerHTML = '<p class="empty-note">历史数据不足250个交易日，本次没有周度清单。</p>';
    return;
  }
  const next = weekly.holding_from === 'next';
  const nm = t => `${etfName(t)}<small> ${t}</small>`;
  const names = list =>
    list
      .map((t, i) => `<span class="name">${escapeHTML(shortName(t))}${i < list.length - 1 ? '、' : ''}</span>`)
      .join('');
  const moved = weekly.buy.length + weekly.sell.length > 0;
  const day = escapeHTML(`${Number(weekly.trade_date.slice(5, 7))}月${Number(weekly.trade_date.slice(8))}日`);
  const title = !next
    ? `本周持有${names(weekly.picks.map(p => p.ticker))}`
    : !moved
      ? `${day}开盘不用调仓，继续持有${weekly.hold.length}只`
      : `${day}开盘${[weekly.sell.length ? `卖出${names(weekly.sell)}` : '', weekly.buy.length ? `买入${names(weekly.buy)}` : ''].filter(Boolean).join('，')}`;
  const basis = next
    ? `依据 ${escapeHTML(weekly.rebalance_date)} 收盘数据，${escapeHTML(weekly.trade_date)} 开盘按等权（各约20%）调整。`
    : `依据 ${escapeHTML(weekly.rebalance_date)} 收盘数据，已于 ${escapeHTML(weekly.trade_date)} 开盘调整。`;
  const trades =
    `<p class="weekly-basis">${basis}${weekly.previous_date ? '' : '首次建仓。'}${moved ? '' : `这次没有买卖，${weekly.hold.length}只都继续持有。`}</p>` +
    (moved
      ? `<div class="trade-lines">${[
          ['sell', '卖出', weekly.sell],
          ['buy', '买入', weekly.buy],
          ['hold', '继续持有', weekly.hold],
        ]
          .map(
            ([k, label, list]) =>
              `<div class="trade ${k}"><span>${label}</span><b>${list.length ? list.map(nm).join('、') : '无'}</b></div>`,
          )
          .join('')}</div>`
      : '');
  const cards = weekly.picks.map((p, i) => pickCard(p, i)).join('');
  const byCluster = {};
  weekly.picks.forEach(p => {
    const r = payload.rows.find(x => x.ticker === p.ticker);
    if (r && r.cluster) (byCluster[r.cluster] = byCluster[r.cluster] || []).push(p.ticker);
  });
  const conc = Object.entries(byCluster)
    .filter(([, v]) => v.length >= 2)
    .map(([k, v]) => `${v.length} 只属于同类暴露「${escapeHTML(k)}」`);
  const concNote = conc.length
    ? `<p class="weekly-note warn">集中度提示：清单中 ${conc.join('，')}，近一年日收益相关性 ≥ 0.95，实际接近押注同一主题，回撤可能更大。</p>`
    : '';
  const hot = weekly.picks
    .map(p => state.data.find(x => x.ticker === p.ticker))
    .filter(r => r && finite(r.premium) && r.premium >= 0.03);
  const premNote = hot.length
    ? `<p class="weekly-note warn">溢价提示：${hot.map(r => `${etfName(r.ticker)} 溢价 ${(r.premium * 100).toFixed(1)}%`).join('、')}（相对 ${escapeHTML(hot[0].nav_date || '最新')} 单位净值）。开盘按场内价买入要承担这部分溢价，溢价回落时即使标的指数不跌也会亏损。规则本身不按溢价过滤（缺少历史溢价数据，无法回测），请自行判断。</p>`
    : '';
  const prov = weekly.provisional
    ? `<p class="weekly-note">按今日收盘，下次调仓的前${weekly.provisional.length}：${weekly.provisional.map(p => etfName(p.ticker)).join('、')}（周五收盘后确定）</p>`
    : '';
  const tr = weekly.track;
  const track = tr ? trackPanel(tr) : trackPending();
  const lg = weekly.ledger;
  const ledgerNote = !lg
    ? ''
    : lg.source !== 'ledger'
      ? '<p class="weekly-note muted">本次没有可用的清单记录，纸面跟踪按当前数据重算。</p>'
      : `<p class="weekly-note muted">纸面跟踪按每周当时记录的清单计算（${lg.weeks} 周，记录只追加不修改，见仓库 track/ledger.json）。${lg.late.length ? `其中 ${lg.late.length} 周是在调仓日开盘后才补记的（${escapeHTML(lg.late.join('、'))}）。` : ''}</p>` +
        (lg.mismatches.length
          ? `<p class="weekly-note warn">按当前代码与数据重算，${lg.mismatches.length} 周的清单与当时记录不同（${escapeHTML(lg.mismatches.join('、'))}）；跟踪以当时记录为准。</p>`
          : '') +
        (lg.missing.length
          ? `<p class="weekly-note warn">记录中的 ${escapeHTML(lg.missing.join('、'))} 已不在观察池、没有价格，跟踪按剩余持仓等权计算。</p>`
          : '') +
        (lg.deferred
          ? '<p class="weekly-note warn">本周清单暂未写入记录：部分ETF本次未能取得最新行情，用的是缓存。为避免把不完整的排名永久记下，等当天稍后数据完整时再记录。</p>'
          : '') +
        (lg.outside_window?.length
          ? `<p class="weekly-note warn">有 ${lg.outside_window.length} 周记录（最早 ${escapeHTML(lg.outside_window[0])}）超出本次抓取的历史窗口，纸面跟踪暂未计入这些周，需要分段抓取历史或保存净值。</p>`
          : '');
  box.innerHTML = `<h2 class="headline">${title}</h2>${trades}
  <div class="zone-block"><h3>离250日高点还有多远</h3><div id="zones"></div>
  <p class="chart-note">橙色是清单里的${weekly.picks.length}只，点名字看详情。距离按 ${escapeHTML(payload.asof)} 收盘计算；清单是按${next ? '这次' : '上次'}调仓日往前${weekly.skip}个交易日的收盘价排的，所以今天离高点更近的，不一定在清单里。</p></div>
  <div class="panel"><div class="pick-grid">${cards}</div>${concNote}${premNote}${prov}</div>
  ${planPanel()}
  <div class="panel track-panel">${track}${ledgerNote}
  <details class="weekly-rules"><summary>规则与回测</summary><p class="weekly-note muted">每周最后一个交易日收盘后，在权益类ETF中按“${weekly.skip}个交易日前距250日最高收盘价的距离”选前5只，下一交易日开盘等权调仓。${escapeHTML(btText())}应按+5%～+12%的保守预期看待。观察池为事后挑选，以纸面跟踪为准。仅为规则计算结果，不构成投资建议。</p></details></div>`;
  renderZones();
  bindPlan();
  box
    .querySelectorAll('.pick-card')
    .forEach(b => b.addEventListener('click', () => openDrawer(state.data.find(x => x.ticker === b.dataset.code))));
}
// How far the ETFs the weekly rule can pick sit below their 250-day closing high, as named bands.
const MIN_TURNOVER = 2e7; // same floor as strategy.py
const ZONES = [
  [5, '5%以内'],
  [10, '5%到10%'],
  [20, '10%到20%'],
  [30, '20%到30%'],
  [40, '30%到40%'],
  [Infinity, '40%以上'],
];
const ZONE_SHOWN = 6; // names listed on a phone before the rest fold away
function renderZones() {
  const host = $('#zones');
  if (!host) return;
  const rows = payload.rows
    .filter(
      x =>
        finite(x.near_high250) &&
        (weeklySet.has(x.ticker) || (x.eligible && x.asset_class === 'equity' && x.adtv20 >= MIN_TURNOVER)),
    )
    .sort((a, b) => b.near_high250 - a.near_high250);
  let from = 0;
  host.innerHTML = ZONES.map(([to, label]) => {
    const all = rows.filter(x => -x.near_high250 * 100 >= from && -x.near_high250 * 100 < to);
    from = to;
    if (!all.length) return '';
    // List members never fold away. Folding one or two names would save nothing.
    const list = [...all.filter(x => weeklySet.has(x.ticker)), ...all.filter(x => !weeklySet.has(x.ticker))];
    const shown = list.length > ZONE_SHOWN + 2 ? ZONE_SHOWN : list.length;
    const names = list
      .map(
        (x, i) =>
          `<button class="zone-name${weeklySet.has(x.ticker) ? ' pick' : ''}${i >= shown ? ' extra' : ''}" data-code="${x.ticker}" title="${x.near_high250 === 0 ? '新高' : pct(x.near_high250)}">${escapeHTML(shortName(x.ticker))}</button>`,
      )
      .join('');
    const more = list.length > shown ? `<button class="zone-more">还有${list.length - shown}只</button>` : '';
    return `<div class="zone"><div class="zone-label"><b>${label}</b><span>${list.length}只</span></div><div class="zone-names">${names}${more}</div></div>`;
  }).join('');
  host
    .querySelectorAll('.zone-name')
    .forEach(b => b.addEventListener('click', () => openDrawer(rows.find(x => x.ticker === b.dataset.code))));
  host.querySelectorAll('.zone-more').forEach(b =>
    b.addEventListener('click', () => {
      const zone = b.closest('.zone');
      zone.classList.add('open');
      zone.querySelector('.extra').focus();
    }),
  );
}
function renderIndexStrip() {
  const box = $('#indexStrip'),
    list = (payload.regime && payload.regime.indices) || [];
  if (!list.length) {
    box.remove();
    return;
  }
  const trendName = { up: '多头排列', down: '空头排列', range: '震荡' },
    trendCls = { up: 'sector-up', down: 'sector-down', range: 'sector-flat' };
  const ma = x =>
    ['50', '120', '250']
      .map(
        k =>
          `<span class="ma ${x.above[k] ? 'on' : ''}" title="收盘${x.above[k] ? '高于' : '低于'}${k}日均线">${k}</span>`,
      )
      .join('');
  const deepest = Math.max(0.01, ...list.map(x => (finite(x.near_high) ? -x.near_high : 0)));
  const cards = list
    .map(
      x =>
        `<button class="index-card" data-code="${x.ticker}"><b>${escapeHTML(x.name)}</b><span class="index-gap"><i style="width:${finite(x.near_high) ? ((-x.near_high / deepest) * 100).toFixed(1) : 0}%"></i></span><span class="index-near">${finite(x.near_high) ? (x.near_high === 0 ? '新高' : pct(x.near_high)) : '—'}</span><span class="index-ma">${ma(x)}</span><span class="index-ret ${cls(x.r20)}">${pct(x.r20)}</span><span class="index-ret ${cls(x.r60)}">${pct(x.r60)}</span><span class="index-trend ${trendCls[x.trend]}">${trendName[x.trend]}</span></button>`,
    )
    .join('');
  const nh = list.filter(x => finite(x.near_high));
  const far = nh.filter(x => x.near_high <= -0.15).length,
    close = nh.filter(x => x.near_high > -0.05).length;
  const best = nh.slice().sort((a, b) => b.near_high - a.near_high)[0];
  const picks = ((weekly && weekly.picks) || []).filter(p => finite(p.near_high));
  const pickAvg = picks.length ? picks.reduce((s, p) => s + p.near_high, 0) / picks.length : null;
  const N = nh.length;
  let lead =
    close === N
      ? `${N}个宽基指数都在250日高点5%以内，普涨格局。`
      : far === N
        ? `${N}个宽基指数全部距250日高点15%以上，整体处于调整期。`
        : close >= N - 1 && far === 0
          ? `多数宽基接近高点（${close}/${N} 个在5%以内），整体偏强。`
          : far >= N - 1 && close === 0
            ? `多数宽基离高点较远（${far}/${N} 个距高点15%以上），整体偏弱。`
            : close && far
              ? `宽基分化：${close} 个在高点5%以内，${far} 个距高点15%以上。`
              : `宽基处于中间状态：${close} 个在高点5%以内，${far} 个距高点15%以上。`;
  if (best)
    lead += `宽基里离高点最近的是${escapeHTML(best.name)}（${best.near_high === 0 ? '新高' : pct(best.near_high)}）`;
  if (pickAvg != null)
    lead += `；周度清单5只平均距高点 ${pct(pickAvg)}${pickAvg - (best ? best.near_high : 0) > 0.03 ? '，强势集中在宽基之外的板块' : ''}。`;
  else lead += '。';
  box.innerHTML = `<div class="index-grid"><div class="index-card index-head" aria-hidden="true"><span>宽基指数</span><span>距250日高</span><span></span><span>站上均线</span><span>20日</span><span>60日</span><span>排列</span></div>${cards}</div><p class="index-lead">${lead}</p>`;
  box.querySelectorAll('.index-card').forEach(b =>
    b.addEventListener('click', () => {
      const r = state.data.find(x => x.ticker === b.dataset.code);
      if (r) openDrawer(r);
    }),
  );
}
init();
