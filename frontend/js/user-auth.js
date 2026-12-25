(function () {
  'use strict';
  var form = document.querySelector('[data-user-auth]');
  if (!form) return;
  var mode = form.getAttribute('data-user-auth');
  var status = form.querySelector('.ua-status');
  var button = form.querySelector('button[type="submit"]');
  function message(text, kind) { status.textContent = text; status.dataset.kind = kind || 'error'; }
  form.addEventListener('submit', async function (event) {
    event.preventDefault();
    var email = form.elements.email.value.trim();
    var password = form.elements.password.value;
    if (!email || !password) { message('Enter your email and password.'); return; }
    if (mode === 'signup' && password.length < 12) { message('Use a password with at least 12 characters.'); return; }
    button.disabled = true; message(mode === 'signup' ? 'Creating your account…' : 'Signing you in…', 'success');
    try {
      var response = await fetch('/api/user/v1/auth/' + (mode === 'signup' ? 'signup' : 'login'), {
        method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({email: email, password: password})
      });
      if (response.ok && mode === 'signup') { form.reset(); message('Check your email for the verification link, then return here to sign in.', 'success'); return; }
      if (response.ok) {
        // Only an account without a saved profile needs the setup page.
        var profile = await fetch('/api/user/v1/profile', {credentials: 'same-origin'});
        var needsSetup = profile.ok && !(await profile.json()).data;
        window.location.assign(needsSetup ? '/user-onboarding.html' : '/user-dashboard.html');
        return;
      }
      if (response.status === 429) { message('Too many attempts. Please wait before trying again.'); return; }
      var body = {}; try { body = await response.json(); } catch (_) {}
      if (response.status === 422) { message('Enter a valid email address and your password, which has at least 12 characters.'); return; }
      message(typeof body.detail === 'string' ? body.detail : (mode === 'signup' ? 'We could not create your account.' : 'We could not sign you in.'));
    } catch (_) { message('Cannot reach the server. Please try again.'); }
    finally { button.disabled = false; }
  });
}());
