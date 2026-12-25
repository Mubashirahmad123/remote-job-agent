import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import test from 'node:test';
import { JSDOM } from 'jsdom';
import { REPO, waitFor } from './harness.mjs';

const read = (name) => readFileSync(resolve(REPO, 'frontend', name), 'utf8');
const API = '/api/user/v1';
const JOB = { id: 'j1', title: 'Engineer <b>x</b>', company: 'Acme', url: 'https://jobs.lever.co/acme/1', apply_platform: 'lever' };

function apply(changes = {}) {
  return {
    server_enabled: true, auto_apply_enabled: false, daily_scrape_enabled: false, include_unknown: false,
    daily_limit: 5, min_fit_score: 70, applicant: { first_name: 'Asha' }, company_boards: [], missing: [],
    sent_today: 0, attempts: [], ...changes,
  };
}

function boot(responses = {}) {
  const calls = [];
  const data = {
    '/jobs': [JOB, { ...JOB, id: 'j2', title: 'Clerk', apply_platform: null }],
    '/runs': [], '/materials': [], '/tracker': [], '/cv': [], '/auto-apply': apply(), ...responses,
  };
  const dom = new JSDOM(read('user-dashboard.html'), {
    url: 'https://app.example.test/user-dashboard.html', runScripts: 'outside-only',
  });
  const { window } = dom;
  window.document.cookie = 'rja_user_csrf=token; Path=/';
  window.HTMLFormElement.prototype.reportValidity = function () { return this.checkValidity(); };
  window.fetch = async (url, options) => {
    const path = url.slice(API.length);
    calls.push({ path, method: options.method, headers: options.headers, body: options.body && JSON.parse(options.body) });
    const value = options.method === 'GET' ? data[path] : {};
    return { ok: true, status: 200, json: async () => ({ data: value }) };
  };
  window.eval(read('js/user-workflows.js'));
  return { window, calls, $: (id) => window.document.getElementById(id), data, close: () => window.close() };
}
const submit = (page, form) => form.dispatchEvent(new page.window.Event('submit', { bubbles: true, cancelable: true }));
const writes = (page) => page.calls.filter((call) => call.method !== 'GET');

test('turning Auto-Apply on requires the consent box', async () => {
  const page = boot();
  const form = page.$('applyForm');
  await waitFor(() => form.elements.daily_limit.value === '5');
  assert.equal(page.$('authorizeRow').hidden, true);
  form.elements.auto_apply_enabled.click();
  assert.equal(page.$('authorizeRow').hidden, false);
  submit(page, form);
  assert.equal(writes(page).length, 0, 'nothing is sent without consent');
  form.elements.authorize_submission.click();
  submit(page, form);
  await waitFor(() => writes(page).length === 1);
  const [call] = writes(page);
  assert.equal(call.path, '/auto-apply/settings');
  assert.equal(call.headers['X-CSRF-Token'], 'token');
  assert.equal(call.body.auto_apply_enabled, true);
  assert.equal(call.body.authorize_submission, true);
  assert.equal(call.body.applicant.first_name, 'Asha');
  page.close();
});

test('questions are shown, must all be answered, and are sent by label', async () => {
  const attempt = {
    id: 'a1', job_id: 'j1', title: JOB.title, company: 'Acme', url: JOB.url, status: 'needs_user', reason_code: 'questions',
    questions: [
      { label: 'Sponsorship?*', type: 'choice', options: ['Yes', 'No'] },
      { label: 'Notice period', type: 'text', options: [] },
    ],
  };
  const page = boot({ '/auto-apply': apply({ auto_apply_enabled: true, attempts: [attempt] }) });
  const form = await waitFor(() => page.window.document.querySelector('.ud-questions'));
  assert.equal(page.$('attemptsList').querySelector('b'), null, 'job text is never parsed as HTML');
  assert.equal(page.$('applyNavCount').textContent, '1');
  submit(page, form);
  await waitFor(() => /every question/.test(page.$('attemptsStatus').textContent));
  assert.equal(writes(page).length, 0);
  form.querySelector('input[value="No"]').checked = true;
  form.querySelector('.ua-field input').value = '30 days';
  submit(page, form);
  await waitFor(() => writes(page).length === 1);
  assert.equal(writes(page)[0].path, '/auto-apply/attempts/a1/retry');
  assert.deepEqual(writes(page)[0].body, { answers: { 'Sponsorship?*': 'No', 'Notice period': '30 days' } });
  page.close();
});

test('saved answers can be corrected, and a cleared one is forgotten', async () => {
  const page = boot({ '/auto-apply': apply({ answers: { 'need sponsorship': 'Yes', 'notice period': '30 days' } }) });
  await waitFor(() => page.$('answersList').children.length === 2);
  assert.equal(page.$('answersSection').hidden, false);
  const [sponsorship, notice] = page.$('answersList').querySelectorAll('textarea');
  sponsorship.value = 'No';
  notice.value = ' ';
  submit(page, page.$('answersForm'));
  await waitFor(() => writes(page).length === 1);
  assert.deepEqual([writes(page)[0].method, writes(page)[0].path, writes(page)[0].body],
    ['PUT', '/auto-apply/answers', { answers: { 'need sponsorship': 'No' } }]);
  page.close();
});

test('an unconfirmed application offers no retry', async () => {
  const page = boot({ '/auto-apply': apply({ attempts: [{ id: 'a1', job_id: 'j1', title: 'T', company: 'C', url: JOB.url, status: 'unconfirmed', reason_code: null, questions: [] }] }) });
  await waitFor(() => page.$('attemptsList').textContent.includes('may have been sent'));
  const labels = [...page.$('attemptsList').querySelectorAll('button')].map((node) => node.textContent);
  assert.deepEqual(labels, ['I applied']);
  page.close();
});

test('only supported sites can be queued, while any saved job can be tracked', async () => {
  const page = boot();
  await waitFor(() => page.$('trackJob').options.length === 2);
  assert.deepEqual([...page.$('queueJob').options].map((option) => option.value), ['j1']);
  submit(page, page.$('trackForm'));
  await waitFor(() => writes(page).length === 1);
  assert.deepEqual([writes(page)[0].path, writes(page)[0].body], ['/tracker/j1', { stage: 'applied' }]);
  page.close();
});

const REVIEW = {
  id: 'a1', job_id: 'j1', title: JOB.title, company: 'Acme', url: JOB.url, status: 'awaiting_review', reason_code: null,
  questions: [], updated_at: '2026-12-25T10:00:00Z',
};
const REVIEW_DATA = {
  ...REVIEW, eligibility: 'pass', eligibility_reasons: ['Remote from India'], fit_score: 90, fit_reasons: ['Uses <i>Python</i>'],
  cv: { id: 'cv1', filename: 'asha.pdf' }, applicant: { first_name: 'Asha', website: '' }, answers: { 'notice period': '30 days' },
  cover_letter: 'Dear Acme', letter: { state: 'ready', warnings: [] },
};
const named = (page, id, text) => [...page.$(id).querySelectorAll('button')].find((node) => node.textContent === text);
async function openReview(changes = {}) {
  const page = boot({
    '/auto-apply': apply({ auto_apply_enabled: true, review_before_send: true, attempts: [REVIEW] }),
    '/auto-apply/attempts/a1/review': { ...REVIEW_DATA, ...changes },
  });
  (await waitFor(() => named(page, 'reviewList', 'Review'))).click();
  await waitFor(() => named(page, 'reviewList', 'Approve and send'));
  return page;
}

test('asking before sending is off by default and saved with the settings', async () => {
  const page = boot();
  const form = page.$('applyForm');
  await waitFor(() => form.elements.daily_limit.value === '5');
  assert.equal(form.elements.review_before_send.checked, false);
  form.elements.review_before_send.click();
  submit(page, form);
  await waitFor(() => writes(page).length === 1);
  assert.equal(writes(page)[0].body.review_before_send, true);
  page.close();
});

test('a review shows what will be sent and approves exactly that, with the edited letter', async () => {
  const page = await openReview();
  assert.equal(page.$('applyNavCount').textContent, '1');
  const card = page.$('reviewList');
  for (const text of ['asha.pdf', 'Asha', 'notice period', '30 days', 'Remote from India', 'Uses <i>Python</i>', '90']) {
    assert.ok(card.textContent.includes(text), text);
  }
  assert.equal(card.querySelector('i, b'), null, 'server text is never parsed as HTML');
  assert.equal(writes(page).length, 0, 'looking sends nothing');
  card.querySelector('textarea').value = 'My own words';
  named(page, 'reviewList', 'Approve and send').click();
  await waitFor(() => writes(page).length === 1);
  assert.equal(writes(page)[0].path, '/auto-apply/attempts/a1/approve');
  assert.equal(writes(page)[0].headers['X-CSRF-Token'], 'token');
  assert.deepEqual(writes(page)[0].body, {
    cv_id: 'cv1', cover_letter: 'My own words', applicant: REVIEW_DATA.applicant, answers: REVIEW_DATA.answers,
  });
  page.close();
});

test('a letter being edited survives a refresh of the list', async () => {
  const page = await openReview();
  const letter = page.$('reviewList').querySelector('textarea');
  letter.value = 'Half written';
  page.data['/auto-apply'] = apply({ auto_apply_enabled: true, attempts: [REVIEW, { ...REVIEW, id: 'a2', title: 'Second' }] });
  page.window.document.dispatchEvent(new page.window.CustomEvent('user-view', { detail: 'auto-apply' }));
  await waitFor(() => page.$('reviewList').children.length === 2);
  assert.equal(page.$('reviewList').querySelector('textarea'), letter);
  assert.equal(letter.value, 'Half written');
  page.close();
});

test('a missing letter is explained, and warnings come before approval', async () => {
  const page = await openReview({ cover_letter: '', letter: { state: 'preparing', warnings: [] } });
  assert.match(page.$('reviewList').textContent, /not written yet/);
  page.data['/auto-apply/attempts/a1/review'] = { ...REVIEW_DATA, letter: { state: 'ready', warnings: ['Not in your CV: <b>Rust</b>'] } };
  named(page, 'reviewList', 'Check again').click();
  await waitFor(() => page.$('reviewList').querySelector('textarea').value === 'Dear Acme');
  const warning = [...page.$('reviewList').querySelectorAll('li')].find((node) => node.textContent === 'Not in your CV: <b>Rust</b>');
  assert.ok(warning);
  assert.ok(warning.compareDocumentPosition(named(page, 'reviewList', 'Approve and send')) & 4, 'shown above the button');
  page.close();
});

test('a paused review does not promise a letter', async () => {
  const page = await openReview({ cover_letter: '', letter: { state: 'paused', warnings: [] } });
  assert.match(page.$('reviewList').textContent, /applications are paused/);
  assert.doesNotMatch(page.$('reviewList').textContent, /in a minute/);
  assert.equal(named(page, 'reviewList', 'Check again'), undefined);
  page.close();
});

test('skipping asks first and is sent as skip', async () => {
  const page = await openReview();
  page.window.confirm = () => false;
  named(page, 'reviewList', 'Skip').click();
  assert.equal(writes(page).length, 0);
  page.window.confirm = () => true;
  named(page, 'reviewList', 'Skip').click();
  await waitFor(() => writes(page).length === 1);
  assert.equal(writes(page)[0].path, '/auto-apply/attempts/a1/skip');
  page.close();
});

test('an application cannot be approved without a CV', async () => {
  const page = await openReview({ cv: null });
  assert.equal(named(page, 'reviewList', 'Approve and send').disabled, true);
  assert.match(page.$('reviewList').textContent, /No active CV/);
  page.close();
});

test('a sent application shows what was sent, and a skipped one cannot be retried', async () => {
  const sent = { ...REVIEW, status: 'submitted', has_sent_record: true };
  const skipped = { ...REVIEW, id: 'a2', status: 'cancelled', reason_code: 'skipped' };
  const page = boot({
    '/auto-apply': apply({ attempts: [sent, skipped] }),
    '/auto-apply/attempts/a1/sent': {
      cv_name: 'asha.pdf', cover_letter: '', applicant: { 'Email*': 'a@example.test' }, answers: { 'Notice?': '30 days' },
      sent_at: '2026-12-25T10:00:00Z',
    },
  });
  (await waitFor(() => named(page, 'attemptsList', 'What was sent'))).click();
  await waitFor(() => page.$('attemptsList').textContent.includes('asha.pdf'));
  for (const text of ['Email*', 'a@example.test', 'Notice?', '30 days', 'No cover letter']) {
    assert.ok(page.$('attemptsList').textContent.includes(text), text);
  }
  assert.equal(named(page, 'attemptsList', 'Try again'), undefined);
  page.close();
});

test('server pause is stated plainly', async () => {
  const page = boot({ '/auto-apply': apply({ auto_apply_enabled: true, server_enabled: false }) });
  await waitFor(() => /Nothing will be sent/.test(page.$('applyState').textContent));
  page.close();
});

test('every control in the new sections has a name', async () => {
  const page = boot({ '/tracker': [{ job_id: 'j1', title: 'T', company: 'C', url: null, stage: 'applied', notes: '' }] });
  await waitFor(() => page.$('trackerList').children.length === 1);
  for (const id of ['resume-studio', 'auto-apply', 'pipeline-tracker']) {
    for (const node of page.$(id).querySelectorAll('input,select,textarea,button')) {
      const name = node.getAttribute('aria-label') || node.labels?.[0]?.textContent.trim() || node.textContent.trim();
      assert.ok(name, `unnamed control in ${id}: ${node.outerHTML.slice(0, 80)}`);
    }
  }
  page.close();
});

async function bootSettings(answer) {
  const dom = new JSDOM(read('user-settings.html'), {
    url: 'https://app.example.test/user-settings.html', runScripts: 'outside-only',
  });
  const { window } = dom;
  const posts = [];
  const confirms = [];
  window.document.cookie = 'rja_user_csrf=token; Path=/';
  window.confirm = (text) => { confirms.push(text); return bootSettings.confirm; };
  window.URL.createObjectURL = () => 'blob:data';
  window.URL.revokeObjectURL = () => {};
  window.HTMLAnchorElement.prototype.click = function () { posts.push(['saved', this.download]); };
  window.fetch = async (url, options) => {
    if (options.method !== 'POST') return { ok: true, status: 200, json: async () => ({ data: [] }) };
    posts.push([url, options.body, options.headers['X-CSRF-Token']]);
    return { json: async () => ({ detail: 'That password is not correct.' }), blob: async () => 'zip', ...answer };
  };
  window.eval(read('js/user-settings.js'));
  const $ = (id) => window.document.getElementById(id);
  await waitFor(() => $('sessionState').textContent === 'No active sessions found.');
  return { window, posts, confirms, $, close: () => window.close() };
}

test('settings download the user data as a file', async () => {
  const page = await bootSettings({ ok: true, status: 200 });
  page.$('exportData').click();
  await waitFor(() => page.$('exportStatus').dataset.kind === 'success');
  assert.deepEqual(page.posts, [[`${API}/account/export`, '{}', 'token'], ['saved', 'job-agent-data.zip']]);
  page.close();
});

test('deleting an account needs the password and a confirmation', async () => {
  const page = await bootSettings({ ok: true, status: 204 });
  const form = page.$('deleteForm');
  submit(page, form);
  assert.equal(page.$('deleteStatus').textContent, 'Enter your password.');
  form.elements.password.value = 'secret';
  bootSettings.confirm = false;
  submit(page, form);
  assert.equal(page.confirms.length, 1);
  assert.equal(page.posts.length, 0, 'nothing is sent without confirmation');
  bootSettings.confirm = true;
  submit(page, form);
  await waitFor(() => page.window.document.querySelector('.ua-panel h2').textContent === 'Your account is deleted');
  assert.deepEqual(page.posts, [[`${API}/account/delete`, '{"password":"secret"}', 'token']]);
  page.close();
});

test('a refused deletion says why and keeps the page', async () => {
  const page = await bootSettings({ ok: false, status: 403 });
  bootSettings.confirm = true;
  page.$('deleteForm').elements.password.value = 'wrong';
  submit(page, page.$('deleteForm'));
  await waitFor(() => page.$('deleteStatus').textContent === 'That password is not correct.');
  assert.equal(page.$('deleteForm').elements.password.value, '');
  page.close();
});
