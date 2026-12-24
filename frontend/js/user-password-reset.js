(function () {
  'use strict';
  var requestForm = document.getElementById('resetRequestForm');
  var confirmForm = document.getElementById('resetConfirmForm');
  var token = new URLSearchParams(window.location.search).get('token');

  if (token) {
    requestForm.hidden = true;
    confirmForm.hidden = false;
    document.getElementById('reset-title').textContent = 'Choose a new password';
    document.querySelector('.ua-intro').textContent = 'Choose a password with at least 12 characters.';
    if (window.history && window.history.replaceState) {
      window.history.replaceState(null, '', window.location.pathname);
    }
  }

  function show(element, message, kind) {
    element.textContent = message;
    element.dataset.kind = kind || 'error';
  }

  requestForm.addEventListener('submit', async function (event) {
    event.preventDefault();
    if (!requestForm.reportValidity()) return;
    var button = requestForm.querySelector('button[type="submit"]');
    button.disabled = true;
    show(document.getElementById('requestStatus'), 'Sending your request…', 'info');
    try {
      var response = await fetch('/api/user/v1/auth/password-reset', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({email: requestForm.elements.email.value.trim()})
      });
      if (!response.ok) throw new Error('Reset request rejected');
      requestForm.reset();
      show(
        document.getElementById('requestStatus'),
        'If an account matches that email, a reset link will arrive shortly.',
        'success'
      );
    } catch (_) {
      show(document.getElementById('requestStatus'), 'We could not reach the service. Your request was not confirmed; please try again.');
    } finally {
      button.disabled = false;
    }
  });

  confirmForm.addEventListener('submit', async function (event) {
    event.preventDefault();
    if (!confirmForm.reportValidity()) return;
    var password = confirmForm.elements.password.value;
    if (password !== confirmForm.elements.confirmPassword.value) {
      show(document.getElementById('confirmStatus'), 'The passwords do not match.');
      confirmForm.elements.confirmPassword.focus();
      return;
    }
    if (!token) {
      show(document.getElementById('confirmStatus'), 'This reset link is missing its token. Request a new link.');
      return;
    }

    var button = confirmForm.querySelector('button[type="submit"]');
    button.disabled = true;
    show(document.getElementById('confirmStatus'), 'Saving your new password…', 'info');
    try {
      var response = await fetch('/api/user/v1/auth/password-reset/confirm', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({token: token, password: password})
      });
      if (!response.ok) {
        show(document.getElementById('confirmStatus'), 'This link is invalid or expired. Request a new reset link.');
        return;
      }
      token = null;
      confirmForm.reset();
      confirmForm.elements.password.disabled = true;
      confirmForm.elements.confirmPassword.disabled = true;
      button.textContent = 'Password updated';
      button.disabled = true;
      show(document.getElementById('confirmStatus'), 'Your password has been updated. Sign in with your new password.', 'success');
    } catch (_) {
      show(document.getElementById('confirmStatus'), 'We could not reach the service. Your password was not confirmed as changed; please retry.');
    } finally {
      if (token) button.disabled = false;
    }
  });
}());
