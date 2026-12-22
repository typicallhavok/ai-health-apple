const TILES = ['steps', 'heart_rate', 'hrv', 'active_energy', 'exercise_minutes', 'distance'];
const CHARTS = ['steps', 'heart_rate', 'hrv', 'active_energy'];
const PER_DAY = new Set(['steps', 'active_energy', 'exercise_minutes', 'distance']);

let coverage = null, days = 30, run = 0;

function window_() {
  const end = coverage.end;
  const start = days ? addDays(end, -(days - 1)) : coverage.start;
  return { start: start < coverage.start ? coverage.start : start, end };
}

async function load() {
  const mine = ++run;
  const { start, end } = window_();
  $('#subtitle').textContent = `${fmtRange(start, end)} (the latest data in your export)`;
  const wanted = [...new Set([...TILES, ...CHARTS])].filter((m) => coverage.metrics[m]);
  const results = await Promise.all(wanted.map((m) => api(`/api/series?metric=${m}&start=${start}&end=${end}`)));
  if (mine !== run) return; // a newer range was picked meanwhile
  const byMetric = Object.fromEntries(results.map((r) => [r.metric, r]));

  $('#tiles').innerHTML = TILES.filter((m) => byMetric[m] && byMetric[m].summary).map((m) => {
    const r = byMetric[m], s = r.summary, change = s.change_second_half_vs_first_half_pct;
    const unit = niceUnit(r.unit, m) + (PER_DAY.has(m) ? '/day' : '');
    const delta = change == null ? '' : `<div class="delta"><b>${change >= 0 ? '↑' : '↓'} ${Math.abs(change)}%</b> second half vs first</div>`;
    return `<div class="tile card"><div class="label">${escapeHtml(r.label)}</div>
      <div class="value">${fmtNum(s.average)}<span class="unit">${escapeHtml(unit)}</span></div>${delta}</div>`;
  }).join('');

  const charts = $('#charts');
  charts.innerHTML = '';
  for (const m of CHARTS.filter((x) => byMetric[x] && byMetric[x].points.length)) {
    const r = byMetric[m];
    const card = document.createElement('div');
    card.className = 'card chart-card';
    card.innerHTML = `<h3>${escapeHtml(r.label)}</h3><p class="muted small">${escapeHtml(r.value_means)}${niceUnit(r.unit, r.metric) ? ' · ' + escapeHtml(niceUnit(r.unit, r.metric)) : ''}</p><div class="chart-box"><canvas></canvas></div>`;
    charts.append(card);
    drawChart($('canvas', card), r);
  }
  loadWorkouts(start, end);
}

async function loadWorkouts(start, end) {
  const box = $('#workouts');
  if (!coverage.workouts) { box.hidden = true; return; }
  const rows = await api(`/api/workouts?start=${start}&end=${end}`);
  box.hidden = !rows.length;
  $('tbody', box).innerHTML = rows.slice(0, 10).map((w) => `<tr>
    <td>${escapeHtml(String(w.start_date).slice(0, 10))}</td>
    <td>${escapeHtml(w.activity_type.replace('HKWorkoutActivityType', ''))}</td>
    <td>${fmtNum(w.duration)} ${escapeHtml(w.duration_unit || '')}</td>
    <td>${w.total_distance ? fmtNum(w.total_distance) + ' ' + escapeHtml(w.total_distance_unit || '') : '–'}</td>
    <td>${w.total_energy_burned ? fmtNum(w.total_energy_burned) + ' ' + escapeHtml(w.total_energy_burned_unit || '') : '–'}</td></tr>`).join('');
}

$('#range').addEventListener('click', (e) => {
  const button = e.target.closest('button');
  if (!button) return;
  $$('#range button').forEach((b) => b.classList.toggle('active', b === button));
  days = Number(button.dataset.days);
  load().catch((err) => toast(err.message));
});

api('/api/me').then((me) => {
  coverage = me.coverage;
  if (!coverage.has_data) { $('#empty').hidden = false; return; }
  $('#content').hidden = false;
  return load();
}).catch((err) => toast(err.message));
