// Shared helpers: API calls, toasts, number formats and the one chart style used everywhere.
const $ = (selector, root = document) => root.querySelector(selector);
const $$ = (selector, root = document) => [...root.querySelectorAll(selector)];

async function api(path, { method = 'GET', body, noRedirect } = {}) {
  const isForm = body instanceof FormData;
  const response = await fetch(path, {
    method, credentials: 'same-origin',
    headers: body && !isForm ? { 'Content-Type': 'application/json' } : {},
    body: body && !isForm ? JSON.stringify(body) : body,
  });
  const data = await response.json().catch(() => null);
  if (response.status === 401 && !noRedirect) { location.href = '/login'; throw new Error('Please log in'); }
  if (!response.ok) throw new Error((data && data.detail) || `Something went wrong (${response.status})`);
  return data;
}

function toast(message) {
  const el = Object.assign(document.createElement('div'), { className: 'toast', textContent: message });
  document.body.append(el);
  setTimeout(() => el.remove(), 3500);
}

async function logout() { await api('/api/logout', { method: 'POST', noRedirect: true }); location.href = '/'; }
document.addEventListener('click', (e) => { if (e.target.closest('[data-logout]')) logout(); });

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
function fmtDay(iso, bucket = 'day') {
  const [y, m, d] = iso.split('-').map(Number);
  return bucket === 'month' ? `${MONTHS[m - 1]} ${y}` : `${MONTHS[m - 1]} ${d}`;
}
function fmtRange(start, end) { return `${fmtDay(start)} ${start.slice(0, 4)} to ${fmtDay(end)} ${end.slice(0, 4)}`; }
function fmtNum(n) {
  if (n == null) return '–';
  return Math.abs(n) >= 100 ? Math.round(n).toLocaleString() : (Math.round(n * 10) / 10).toString();
}
function isoDay(date) { return date.toISOString().slice(0, 10); }
function addDays(iso, days) { const d = new Date(iso + 'T00:00:00Z'); d.setUTCDate(d.getUTCDate() + days); return isoDay(d); }
function escapeHtml(text) { return text.replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c])); }

// Apple's unit names are not friendly: show bpm, kcal, steps instead.
const UNIT_NAMES = { 'count/min': 'bpm', Cal: 'kcal' };
function niceUnit(unit, metric) {
  if (unit === 'count') return metric === 'steps' ? 'steps' : metric === 'flights_climbed' ? 'flights' : '';
  return UNIT_NAMES[unit] || unit || '';
}

// One chart style: totals are bars, averages are a line with their low-high band behind.
const ACCENT = '#0f9d8a';
function drawChart(canvas, spec) {
  const old = Chart.getChart(canvas);
  if (old) old.destroy();
  const points = spec.points;
  const labels = points.map((p) => fmtDay(p.day, spec.bucket));
  const unit = niceUnit(spec.unit, spec.metric) ? ` ${niceUnit(spec.unit, spec.metric)}` : '';
  const totals = (spec.value_means || '').startsWith('daily total');
  const style = getComputedStyle(document.documentElement);
  const muted = style.getPropertyValue('--muted').trim() || '#66726d';

  const datasets = totals
    ? [{ type: 'bar', data: points.map((p) => p.value), backgroundColor: ACCENT, borderRadius: 4, maxBarThickness: 18 }]
    : [
        { data: points.map((p) => p.max), borderWidth: 0, pointRadius: 0, fill: false, order: 3 },
        { data: points.map((p) => p.min), borderWidth: 0, pointRadius: 0, fill: '-1', backgroundColor: 'rgba(15,157,138,.13)', order: 3 },
        { data: points.map((p) => p.value), borderColor: ACCENT, backgroundColor: ACCENT, borderWidth: 2.5,
          pointRadius: points.length <= 31 ? 3 : 0, pointHoverRadius: 5, tension: 0.3, order: 1 },
      ];
  new Chart(canvas, {
    type: totals ? 'bar' : 'line',
    data: { labels, datasets },
    options: {
      responsive: true, maintainAspectRatio: false, animation: { duration: 400 },
      interaction: { mode: 'index', intersect: false },
      plugins: {
        legend: { display: false },
        tooltip: {
          filter: (item) => totals || item.datasetIndex === 2,
          displayColors: false, backgroundColor: '#17201d', padding: 10, cornerRadius: 10,
          callbacks: {
            label: (item) => {
              const p = points[item.dataIndex];
              const base = `${fmtNum(p.value)}${unit}`;
              return totals || p.min === p.max ? base : `${base}  (range ${fmtNum(p.min)}–${fmtNum(p.max)})`;
            },
          },
        },
      },
      scales: {
        x: { grid: { display: false }, border: { display: false }, ticks: { color: muted, maxTicksLimit: 6, maxRotation: 0 } },
        y: { grid: { color: '#eef2f0' }, border: { display: false }, ticks: { color: muted, maxTicksLimit: 5, callback: (v) => fmtNum(v) }, beginAtZero: totals },
      },
    },
  });
}
