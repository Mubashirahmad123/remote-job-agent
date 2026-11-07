import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { JSDOM } from 'jsdom';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'frontend');

async function loadPage(pageName, scriptName, url, fetchMock) {
  const [html, script] = await Promise.all([
    readFile(path.join(root, pageName), 'utf8'),
    readFile(path.join(root, 'js', scriptName), 'utf8'),
  ]);
  const dom = new JSDOM(html, { url, runScripts: 'dangerously' });
  dom.window.fetch = fetchMock;
  dom.window.eval(script);
  return dom;
}

async function waitFor(predicate) {
  for (let attempt = 0; attempt < 20; attempt += 1) {
    if (predicate()) return;
    await new Promise((resolve) => setTimeout(resolve, 0));
  }
  assert.fail('Timed out waiting for the lifecycle UI state');
}

test('verification page consumes the link token and reports success', async () => {
  let request;
  const dom = await loadPage(
    'user-verify-email.html',
    'user-verify-email.js',
    'https://app.example.test/user-verify-email.html?token=single-use-token',
    async (url, options) => {
      request = { url, options };
      return { ok: true };
    },
  );
  await waitFor(() => dom.window.document.getElementById('verificationStatus').dataset.kind === 'success');

  assert.equal(request.url, '/api/user/v1/auth/verify-email');
  assert.deepEqual(JSON.parse(request.options.body), { token: 'single-use-token' });
  assert.equal(dom.window.location.search, '');
  assert.match(dom.window.document.getElementById('verificationStatus').textContent, /verified/i);
  dom.window.close();
});

test('password reset request uses an anti-enumeration response', async () => {
  let request;
  const dom = await loadPage(
    'user-password-reset.html',
    'user-password-reset.js',
    'https://app.example.test/user-password-reset.html',
    async (url, options) => {
      request = { url, options };
      return { ok: true, status: 202 };
    },
  );
  const form = dom.window.document.getElementById('resetRequestForm');
  form.elements.email.value = 'person@example.test';
  form.dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }));
  await waitFor(() => dom.window.document.getElementById('requestStatus').dataset.kind === 'success');

  assert.equal(request.url, '/api/user/v1/auth/password-reset');
  assert.deepEqual(JSON.parse(request.options.body), { email: 'person@example.test' });
  assert.match(dom.window.document.getElementById('requestStatus').textContent, /if an account matches/i);
  dom.window.close();
});

test('password reset confirmation submits the token and confirms completion', async () => {
  let request;
  const dom = await loadPage(
    'user-password-reset.html',
    'user-password-reset.js',
    'https://app.example.test/user-password-reset.html?token=reset-token',
    async (url, options) => {
      request = { url, options };
      return { ok: true };
    },
  );
  const form = dom.window.document.getElementById('resetConfirmForm');
  form.elements.password.value = 'new-safe-password-123';
  form.elements.confirmPassword.value = 'new-safe-password-123';
  form.dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }));
  await waitFor(() => dom.window.document.getElementById('confirmStatus').dataset.kind === 'success');

  assert.equal(request.url, '/api/user/v1/auth/password-reset/confirm');
  assert.deepEqual(JSON.parse(request.options.body), {
    token: 'reset-token',
    password: 'new-safe-password-123',
  });
  assert.equal(dom.window.location.search, '');
  assert.match(dom.window.document.getElementById('confirmStatus').textContent, /updated/i);
  dom.window.close();
});
