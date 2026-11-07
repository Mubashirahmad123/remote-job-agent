(function () {
  'use strict';
  var status = document.getElementById('verificationStatus');
  var token = new URLSearchParams(window.location.search).get('token');
  if (window.history && window.history.replaceState) {
    window.history.replaceState(null, '', window.location.pathname);
  }

  function show(message, kind) {
    status.textContent = message;
    status.dataset.kind = kind || 'error';
  }

  if (!token) {
    show('This link is missing its verification token. Request a new link by creating your account again or contact support.');
    return;
  }

  fetch('/api/user/v1/auth/verify-email', {
    method: 'POST',
    credentials: 'same-origin',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({token: token})
  }).then(function (response) {
    if (!response.ok) throw new Error('Verification link rejected');
    show('Your email is verified. You can now sign in.', 'success');
  }).catch(function () {
    show('This link is invalid or expired. Contact support for a fresh verification link.');
  });
}());
