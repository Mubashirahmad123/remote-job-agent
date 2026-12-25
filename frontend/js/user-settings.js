(function () {
  'use strict';
  var form = document.getElementById('settingsForm'); if (!form) return;
  var status = form.querySelector('.ua-status'), state = document.getElementById('integrationState'), button = form.querySelector('button'), sessions = document.getElementById('sessionState');
  function csrf() { var match = document.cookie.match(/(?:^|; )rja_user_csrf=([^;]*)/); return match ? decodeURIComponent(match[1]) : ''; }
  function message(text, kind) { status.textContent = text; status.dataset.kind = kind || 'error'; }
  async function loadSessions() { try { var response = await fetch('/api/user/v1/settings/sessions', {credentials: 'same-origin'}); var data = (await response.json()).data; sessions.textContent = ''; data.forEach(function (item) { var row = document.createElement('div'), label = document.createElement('span'), end = document.createElement('button'); row.className = 'ua-session'; label.textContent = item.is_current ? 'This browser session' : 'Another signed-in session'; end.type = 'button'; end.textContent = 'End'; end.addEventListener('click', async function () { var result = await fetch('/api/user/v1/settings/sessions/' + encodeURIComponent(item.id), {method: 'DELETE', credentials: 'same-origin', headers: {'X-CSRF-Token': csrf()}}); if (result.status === 204 && item.is_current) { window.location.replace('/user-login.html'); return; } if (result.ok) loadSessions(); else message('The session could not be ended.'); }); row.append(label, end); sessions.appendChild(row); }); if (!data.length) sessions.textContent = 'No active sessions found.'; } catch (_) { sessions.textContent = 'Session status is currently unavailable.'; } }
  function providerButton(text, label, run) {
    var control = document.createElement('button');
    control.type = 'button';
    control.textContent = text;
    control.setAttribute('aria-label', label);
    control.addEventListener('click', async function () {
      control.disabled = true;
      try { await run(); } catch (_) { message('Cannot reach the server. Please try again.'); }
      control.disabled = false;
    });
    return control;
  }
  async function detail(response, fallback) {
    try { return (await response.json()).detail || fallback; } catch (_) { return fallback; }
  }
  function renderProviders(items) {
    var container = document.getElementById('integrationList');
    container.textContent = '';
    items.forEach(function (item) {
      var row = document.createElement('div'), label = document.createElement('span');
      var url = '/api/user/v1/settings/integrations/' + encodeURIComponent(item.provider);
      var options = {credentials: 'same-origin', headers: {'X-CSRF-Token': csrf()}};
      row.className = 'ua-session';
      label.textContent = item.provider + (item.validated_at ? ': working' : ': not checked');
      row.append(label, providerButton('Check', 'Check the ' + item.provider + ' key', async function () {
        message('Checking your key…', 'info');
        var response = await fetch(url + '/validate', Object.assign({method: 'POST'}, options));
        if (!response.ok) { message(await detail(response, 'The key could not be checked.')); return; }
        message('Your ' + item.provider + ' key works.', 'success');
        await load();
      }), providerButton('Remove', 'Remove the ' + item.provider + ' key', async function () {
        if (!window.confirm('Remove your ' + item.provider + ' key?')) return;
        var response = await fetch(url, Object.assign({method: 'DELETE'}, options));
        if (!response.ok) { message(await detail(response, 'The key was not removed.')); return; }
        message('Provider key removed.', 'success');
        await load();
      }));
      container.appendChild(row);
    });
  }
  async function load() { try { var response = await fetch('/api/user/v1/settings/integrations', {credentials: 'same-origin'}); if (response.status === 401) { window.location.replace('/user-login.html'); return; } var data = (await response.json()).data; renderProviders(data); state.textContent = data.length ? 'Connected: ' + data.map(function (x) { return x.provider; }).join(', ') + '. Keys remain hidden.' : 'No provider keys are connected yet.'; } catch (_) { state.textContent = 'Provider status is currently unavailable.'; } loadSessions(); }
  function say(id, text, kind) { var line = document.getElementById(id); line.textContent = text; line.dataset.kind = kind || 'error'; }
  function accountPost(path, body) {
    return fetch('/api/user/v1/account/' + path, {method: 'POST', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf()}, body: JSON.stringify(body || {})});
  }
  document.getElementById('exportData').addEventListener('click', async function (event) {
    var control = event.currentTarget;
    control.disabled = true;
    say('exportStatus', 'Preparing your download…', 'info');
    try {
      var response = await accountPost('export');
      if (response.status === 401) { window.location.replace('/user-login.html'); return; }
      if (!response.ok) { say('exportStatus', await detail(response, 'Your data could not be prepared.')); return; }
      var link = document.createElement('a');
      link.href = window.URL.createObjectURL(await response.blob());
      link.download = 'job-agent-data.zip';
      link.click();
      window.setTimeout(function () { window.URL.revokeObjectURL(link.href); }, 60000);
      say('exportStatus', 'Your download has started.', 'success');
    } catch (_) { say('exportStatus', 'Cannot reach the server. Please try again.'); } finally { control.disabled = false; }
  });
  document.getElementById('deleteForm').addEventListener('submit', async function (event) {
    event.preventDefault();
    var field = event.currentTarget.elements.password, control = event.currentTarget.querySelector('button');
    if (!field.value) { say('deleteStatus', 'Enter your password.'); field.focus(); return; }
    if (!window.confirm('Delete your account and all your data? This cannot be undone.')) return;
    control.disabled = true;
    say('deleteStatus', 'Deleting your account…', 'info');
    try {
      var response = await accountPost('delete', {password: field.value});
      if (response.status === 401) { window.location.replace('/user-login.html'); return; }
      if (!response.ok) { say('deleteStatus', await detail(response, 'Your account was not deleted.')); return; }
      var panel = document.querySelector('.ua-panel'), title = document.createElement('h2'), text = document.createElement('p');
      title.textContent = 'Your account is deleted';
      title.tabIndex = -1;
      text.className = 'ua-intro';
      text.textContent = 'Your data has been removed. You can close this page.';
      panel.replaceChildren(title, text);
      title.focus();
    } catch (_) { say('deleteStatus', 'Cannot reach the server. Please try again.'); } finally { field.value = ''; control.disabled = false; }
  });
  form.addEventListener('submit', async function (event) { event.preventDefault(); var provider = form.elements.provider.value, secret = form.elements.secret.value; if (!secret) { message('Enter a provider key.'); return; } button.disabled = true; message('Saving provider key…', 'success'); try { var response = await fetch('/api/user/v1/settings/integrations/' + encodeURIComponent(provider), {method: 'PUT', credentials: 'same-origin', headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf()}, body: JSON.stringify({secret: secret})}); form.elements.secret.value = ''; if (!response.ok) { var body = {}; try { body = await response.json(); } catch (_) {} message(body.detail || 'The provider key was not saved.'); return; } message('Provider key saved. Its value is hidden.', 'success'); await load(); } catch (_) { message('Cannot reach the server. Please try again.'); } finally { button.disabled = false; } }); load();
}());
