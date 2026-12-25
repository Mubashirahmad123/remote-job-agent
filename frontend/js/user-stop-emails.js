/** "Stop these emails" page. Works without signing in; only the click changes anything. */
(function () {
  'use strict';
  var status = document.getElementById('stopStatus');
  var button = document.getElementById('stopEmails');
  var token = new URLSearchParams(window.location.search).get('token');
  if (window.history && window.history.replaceState) {
    window.history.replaceState(null, '', window.location.pathname);
  }

  function show(message, kind) {
    status.textContent = message;
    status.dataset.kind = kind || 'error';
  }
  function invalid() {
    button.hidden = true;
    show('This link is not valid or has expired. Sign in and turn the emails off in your Auto-Apply settings.');
  }

  if (!token) {
    invalid();
    return;
  }
  button.addEventListener('click', async function () {
    button.disabled = true;
    try {
      var response = await fetch('/api/user/v1/match-digest/stop?token=' + encodeURIComponent(token), {
        method: 'POST',
        credentials: 'omit'
      });
      if (response.status === 400 || response.status === 422) {
        invalid();
        return;
      }
      if (!response.ok) throw new Error('not stopped');
      button.hidden = true;
      show('Done. You will not get more emails about new matches.', 'success');
    } catch (_) {
      button.disabled = false;
      show('The emails are still on, because the server did not respond as expected. Try again.');
    }
  });
}());
