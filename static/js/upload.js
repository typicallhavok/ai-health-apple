const dialog = $('#howtoDialog');
$('#howto').addEventListener('click', () => dialog.showModal());
$('#closeHowto').addEventListener('click', () => dialog.close());

function describe(coverage) {
  const metrics = Object.keys(coverage.metrics).length;
  return `${metrics} metrics from ${fmtRange(coverage.start, coverage.end)}.`;
}

api('/api/me').then((me) => {
  if (me.coverage.has_data) {
    $('#current').hidden = false;
    $('#currentText').textContent = describe(me.coverage);
  }
});

const drop = $('#drop'), input = $('#file');
drop.addEventListener('click', () => input.click());
drop.addEventListener('keydown', (e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); input.click(); } });
drop.addEventListener('dragover', (e) => { e.preventDefault(); drop.classList.add('over'); });
drop.addEventListener('dragleave', () => drop.classList.remove('over'));
drop.addEventListener('drop', (e) => { e.preventDefault(); drop.classList.remove('over'); if (e.dataTransfer.files[0]) send(e.dataTransfer.files[0]); });
input.addEventListener('change', () => { if (input.files[0]) send(input.files[0]); });

function send(file) {
  const error = $('#error');
  error.textContent = '';
  if (!file.name.toLowerCase().endsWith('.zip')) { error.textContent = 'Please choose the .zip file from Apple Health.'; return; }
  $('#progressWrap').hidden = false;
  $('#fileName').textContent = `${file.name} · ${(file.size / 2 ** 20).toFixed(1)} MB`;
  $('#status').textContent = 'Uploading…';
  const bar = $('#progress');
  bar.classList.remove('busy');
  bar.firstElementChild.style.width = '0%';

  const form = new FormData();
  form.append('file', file);
  const xhr = new XMLHttpRequest();
  xhr.open('POST', '/api/upload');
  xhr.upload.onprogress = (e) => {
    if (!e.lengthComputable) return;
    bar.firstElementChild.style.width = `${(e.loaded / e.total) * 100}%`;
    if (e.loaded === e.total) { $('#status').textContent = 'Importing your data…'; bar.classList.add('busy'); }
  };
  xhr.onload = () => {
    bar.classList.remove('busy');
    let data = {};
    try { data = JSON.parse(xhr.responseText); } catch { /* not JSON */ }
    if (xhr.status === 401) { location.href = '/login'; return; }
    if (xhr.status !== 200) {
      error.textContent = data.detail || `Upload failed (${xhr.status}).`;
      $('#progressWrap').hidden = true;
      return;
    }
    $('#uploader').hidden = true;
    $('#current').hidden = true;
    $('#done').hidden = false;
    $('#doneText').textContent = `Imported ${data.entries.toLocaleString()} entries. ${describe(data.coverage)}`;
  };
  xhr.onerror = () => { bar.classList.remove('busy'); $('#progressWrap').hidden = true; error.textContent = 'Network error. Please try again.'; };
  xhr.send(form);
}

$('#deleteData').addEventListener('click', async () => {
  if (!confirm('Delete your health data? Your account stays. This cannot be undone.')) return;
  try { await api('/api/data', { method: 'DELETE' }); toast('Health data deleted'); location.reload(); } catch (err) { toast(err.message); }
});

$('#deleteAccount').addEventListener('click', async () => {
  if (!confirm('Delete your account, health data and chats? This cannot be undone.')) return;
  try { await api('/api/user/delete', { method: 'DELETE' }); location.href = '/'; } catch (err) { toast(err.message); }
});
