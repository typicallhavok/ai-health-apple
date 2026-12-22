let mode = 'login';

function setMode(next) {
  mode = next;
  const signIn = mode === 'login';
  $$('.tabs button').forEach((b) => b.classList.toggle('active', b.dataset.mode === mode));
  $$('[data-only="register"]').forEach((el) => { el.hidden = signIn; });
  $('#heading').textContent = signIn ? 'Welcome back' : 'Create your account';
  $('#submit').textContent = signIn ? 'Sign in' : 'Create account';
  $('#password').autocomplete = signIn ? 'current-password' : 'new-password';
  $('#error').textContent = '';
}

$$('.tabs button').forEach((b) => b.addEventListener('click', () => setMode(b.dataset.mode)));

$('#form').addEventListener('submit', async (event) => {
  event.preventDefault();
  const error = $('#error'), button = $('#submit');
  error.textContent = '';
  const body = { username: $('#username').value.trim(), password: $('#password').value };
  if (mode === 'register') {
    body.name = $('#name').value.trim() || body.username;
    if (body.password.length < 8) { error.textContent = 'Use at least 8 characters for your password.'; return; }
  }
  button.disabled = true;
  try {
    const result = await api(mode === 'login' ? '/api/login' : '/api/register', { method: 'POST', body, noRedirect: true });
    location.href = result.next;
  } catch (err) {
    error.textContent = err.message.includes('[') || err.message.includes('Something went wrong')
      ? 'Check your details: username 3-40 letters, numbers, . _ - and a password of 8+ characters.' : err.message;
    button.disabled = false;
  }
});
