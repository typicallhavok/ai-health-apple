const LOGO = '<svg class="avatar" viewBox="0 0 32 32" aria-hidden="true"><rect width="32" height="32" rx="9" fill="#0f9d8a"/><path d="M5 17h5l3-7 5 13 3-6h6" fill="none" stroke="#fff" stroke-width="2.4" stroke-linecap="round" stroke-linejoin="round"/></svg>';
const messages = $('#messages'), scroller = $('#scroll'), input = $('#input'), sendButton = $('#send');
let me = null, chatId = null, provider = localStorage.getItem('provider') || 'groq', busy = false;

// ---------------------------------------------------------------- rendering
function markdown(text) {
  return DOMPurify.sanitize(marked.parse(text, { breaks: true }));
}

// A reply is markdown with optional ```chart blocks (JSON) the agent attached.
function renderContent(content) {
  const wrap = document.createElement('div');
  wrap.className = 'md';
  const parts = content.split(/```chart\n([\s\S]*?)```/g);
  parts.forEach((part, i) => {
    if (i % 2 === 0) {
      if (part.trim()) wrap.insertAdjacentHTML('beforeend', markdown(part));
      return;
    }
    try {
      const spec = JSON.parse(part);
      const card = document.createElement('div');
      card.className = 'msg-chart';
      card.innerHTML = `<h4>${escapeHtml(spec.label)}${niceUnit(spec.unit, spec.metric) ? ' (' + escapeHtml(niceUnit(spec.unit, spec.metric)) + ')' : ''}</h4>
        <p class="muted small">${escapeHtml(spec.value_means || '')}</p><div class="chart-box"><canvas></canvas></div>`;
      wrap.append(card);
      requestAnimationFrame(() => { drawChart($('canvas', card), spec); scroller.scrollTop = scroller.scrollHeight; });
    } catch { /* ignore a malformed chart block */ }
  });
  return wrap;
}

function addMessage(role, content, steps = []) {
  const row = document.createElement('div');
  row.className = `msg ${role}`;
  if (role === 'user') {
    row.innerHTML = '<div class="bubble"></div>';
    row.firstChild.textContent = content;
  } else {
    row.innerHTML = LOGO + '<div class="bubble" style="flex:1;min-width:0"></div>';
    const bubble = row.lastChild;
    if (steps.length) bubble.insertAdjacentHTML('beforeend', `<div class="steps-used">${steps.map((s) => `<span class="chip plain">${escapeHtml(s)}</span>`).join('')}</div>`);
    bubble.append(renderContent(content));
  }
  messages.append(row);
  scroller.scrollTop = scroller.scrollHeight;
  return row;
}

function showEmpty(show) {
  $('#empty').hidden = !show;
  messages.hidden = show;
}

function renderQuota(quota) {
  const el = $('#quota');
  if (quota.unlimited) { el.textContent = 'Unlimited prompts'; return; }
  el.textContent = `${quota.left} of ${quota.limit} free prompts left today`;
  sendButton.title = quota.left ? '' : 'You are out of prompts for today';
  me.quota = quota;
}

function renderProviders() {
  const box = $('#providers');
  if (!me.providers.some((p) => p.id === provider)) provider = me.providers.length ? me.providers[0].id : provider;
  box.innerHTML = me.providers.map((p) => `<button data-id="${p.id}" class="${p.id === provider ? 'active' : ''}">${escapeHtml(p.label)}</button>`).join('');
  box.hidden = me.providers.length < 2;
}
$('#providers').addEventListener('click', (e) => {
  const button = e.target.closest('button');
  if (!button) return;
  provider = button.dataset.id;
  localStorage.setItem('provider', provider);
  renderProviders();
});

// ---------------------------------------------------------------- chats
async function loadChats() {
  const { chats } = await api('/api/chat/list');
  const list = $('#chatList');
  list.innerHTML = chats.length ? '' : '<p class="muted small" style="padding:.5rem .75rem">Your chats will show up here.</p>';
  for (const chat of chats) {
    const item = document.createElement('div');
    item.className = 'chat-item' + (chat.chat_id === chatId ? ' active' : '');
    item.innerHTML = '<span></span><button title="Delete chat" aria-label="Delete chat">×</button>';
    $('span', item).textContent = chat.chat_name;
    item.addEventListener('click', () => openChat(chat.chat_id, chat.chat_name));
    $('button', item).addEventListener('click', async (e) => {
      e.stopPropagation();
      if (!confirm('Delete this chat?')) return;
      await api(`/api/chat/${chat.chat_id}`, { method: 'DELETE' });
      if (chat.chat_id === chatId) newChat();
      loadChats();
    });
    list.append(item);
  }
}

async function openChat(id, name) {
  chatId = id;
  $('#title').textContent = name;
  $('#shell').classList.remove('open');
  const { messages: history } = await api(`/api/chat/${id}/messages`);
  messages.innerHTML = '';
  history.forEach((m) => addMessage(m.role, m.content));
  showEmpty(!history.length);
  $$('.chat-item').forEach((el) => el.classList.toggle('active', $('span', el).textContent === name));
  loadChats();
}

function newChat() {
  chatId = null;
  messages.innerHTML = '';
  $('#title').textContent = 'New chat';
  $('#shell').classList.remove('open');
  showEmpty(true);
  $$('.chat-item').forEach((el) => el.classList.remove('active'));
  input.focus();
}

// ---------------------------------------------------------------- sending
async function send(text) {
  text = text.trim();
  if (!text || busy) return;
  if (!me.quota.unlimited && me.quota.left <= 0) { toast('You are out of free prompts for today. They reset 24 hours after you use them.'); return; }
  busy = true; sendButton.disabled = true;
  showEmpty(false);
  addMessage('user', text);
  input.value = ''; input.style.height = 'auto';
  const thinking = document.createElement('div');
  thinking.className = 'msg';
  thinking.innerHTML = LOGO + '<div class="thinking"><span class="dots"><i></i><i></i><i></i></span> Looking at your data…</div>';
  messages.append(thinking);
  scroller.scrollTop = scroller.scrollHeight;
  try {
    if (!chatId) chatId = (await api('/api/chat/new', { method: 'POST' })).chat_id;
    const reply = await api(`/api/chat/${chatId}/message`, { method: 'POST', body: { message: text, provider } });
    thinking.remove();
    addMessage('assistant', reply.response, reply.steps);
    renderQuota(reply.quota);
    loadChats().then(() => { const active = $('.chat-item.active span'); if (active) $('#title').textContent = active.textContent; });
  } catch (err) {
    thinking.remove();
    const row = addMessage('assistant', err.message);
    row.classList.add('failed');
    input.value = text;
  } finally {
    busy = false; sendButton.disabled = false; input.focus();
  }
}

$('#form').addEventListener('submit', (e) => { e.preventDefault(); send(input.value); });
input.addEventListener('keydown', (e) => { if (e.key === 'Enter' && !e.shiftKey) { e.preventDefault(); send(input.value); } });
input.addEventListener('input', () => { input.style.height = 'auto'; input.style.height = Math.min(input.scrollHeight, 140) + 'px'; });
$('#suggest').addEventListener('click', (e) => { if (e.target.tagName === 'BUTTON') send(e.target.textContent); });
$('#newChat').addEventListener('click', newChat);
$('#sideToggle').addEventListener('click', () => $('#shell').classList.toggle('open'));

(async function init() {
  me = await api('/api/me');
  if (!me.coverage.has_data) { location.href = '/upload'; return; }
  renderProviders();
  renderQuota(me.quota);
  showEmpty(true);
  await loadChats();
})().catch((err) => toast(err.message));
