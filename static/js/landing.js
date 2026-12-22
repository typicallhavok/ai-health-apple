// Sample charts for the landing page (made-up data, labelled as such on the page).
function sample(days, base, wobble, seed, step = false) {
  let x = seed;
  const rand = () => { x = (x * 16807) % 2147483647; return x / 2147483647; };
  const points = [];
  for (let i = 0; i < days; i++) {
    const day = new Date(Date.UTC(2025, 6, 26 + i)).toISOString().slice(0, 10);
    const trend = (i / days) * wobble * 0.6;
    const value = Math.round((base + trend + (rand() - 0.5) * wobble) * 10) / 10;
    const spread = step ? 0 : wobble * (0.5 + rand() * 0.4);
    points.push({ day, value, min: Math.round((value - spread) * 10) / 10, max: Math.round((value + spread) * 10) / 10 });
  }
  return points;
}

const hrv = { points: sample(30, 44, 12, 7), bucket: 'day', unit: 'ms', value_means: 'daily average' };
const steps = { points: sample(30, 7600, 5200, 11, true).map((p) => ({ ...p, value: Math.max(1500, Math.round(p.value)), min: 0, max: 0 })),
  bucket: 'day', unit: 'steps', value_means: 'daily total' };

drawChart($('#heroChart'), hrv);
drawChart($('#miniChart'), steps);
drawChart($('#exampleChart'), steps);
