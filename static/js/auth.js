let mode = 'login';

function setMode(next) {
  mode = next;
  const signIn = mode === 'login';
  const problems = { consent: 'Please tick the box to agree to the Terms to create your account.',
  google: 'Google sign-in did not work. Please try again.' };
const queryError = new URLSearchParams(location.search).get('error');
if (queryError in problems) $('#error').textContent = problems[queryError];
if ($('#google')) $('#google').addEventListener('click', (e) => {
  e.preventDefault();
  location.href = '/auth/google' + ($('#consent').checked ? '?consent=1' : '');
});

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
    if (!$('#consent').checked) { error.textContent = problems.consent; return; }
    body.consent = true;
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
