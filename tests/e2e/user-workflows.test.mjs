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

function boot(responses = {}, script = 'js/user-workflows.js') {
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
  window.fetch = async (url, options = {}) => {
    const path = url.slice(API.length);
    calls.push({ path, method: options.method || 'GET', headers: options.headers, body: options.body && JSON.parse(options.body) });
    const value = (options.method || 'GET') === 'GET' ? structuredClone(data[path]) : {};
    return { ok: true, status: 200, json: async () => ({ data: value }) };
  };
  window.eval(read(script));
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
  page.data['/auto-apply/attempts/a1/review'] = { ...REVIEW_DATA, letter: { state: 'ready', warnings: [{ type: 'skill', message: 'Your CV does not show <b>Rust</b>.', quote: 'I know Rust' }] } };
  named(page, 'reviewList', 'Check again').click();
  await waitFor(() => page.$('reviewList').querySelector('textarea').value === 'Dear Acme');
  const warning = [...page.$('reviewList').querySelectorAll('li')].find((node) => node.textContent === 'Your CV does not show <b>Rust</b>. Letter: “I know Rust”');
  assert.ok(warning);
  assert.ok(warning.compareDocumentPosition(named(page, 'reviewList', 'Approve and send')) & 4, 'shown above the button');
  page.close();
});

test('an unchecked letter and a failed one are explained', async () => {
  const unchecked = await openReview({ letter: { state: 'ready', warnings: null } });
  assert.match(unchecked.$('reviewList').textContent, /not checked against your CV/);
  assert.doesNotMatch(unchecked.$('reviewList').textContent, /found nothing/);
  unchecked.close();
  const failed = await openReview({ cover_letter: '', letter_code: 'letter_quota', letter: { state: 'failed', warnings: [] } });
  assert.match(failed.$('reviewList').textContent, /quota is used up/);
  failed.close();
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

const DUE = { job_id: 'j1', title: 'T <b>x</b>', company: 'C', url: null, stage: 'applied', notes: 'Call Priya',
  applied_at: '2026-12-10T10:00:00Z', follow_up_due: true, follow_up_on: '2026-12-17' };
const followButtons = (page) => [...page.$('trackerList').querySelectorAll('button')]
  .filter((node) => node.textContent === 'I followed up' && !node.hidden);

test('due follow-ups are counted and marked in words', async () => {
  const page = boot({ '/tracker': [DUE, { ...DUE, job_id: 'j2' },
    { ...DUE, job_id: 'j3', follow_up_due: false, follow_up_on: '2099-01-02' },
    { ...DUE, job_id: 'j4', stage: 'offer', follow_up_due: false, follow_up_on: null }] });
  await waitFor(() => page.$('trackerList').children.length === 4);
  assert.equal(page.$('followUpCount').hidden, false);
  assert.equal(page.$('followUpCount').textContent, '2 applications are due for a follow-up');
  const [due, , later, offer] = page.$('trackerList').children;
  assert.match(due.textContent, /Follow-up due since/);
  assert.equal(due.querySelector('b'), null, 'job text is never parsed as HTML');
  assert.match(later.textContent, /Follow up on .*2099/);
  assert.doesNotMatch(later.textContent, /due/);
  assert.doesNotMatch(offer.textContent, /Follow(-| )up/);
  assert.equal(followButtons(page).length, 2);
  page.close();
});

test('nothing is said when no follow-up is due', async () => {
  const page = boot({ '/tracker': [{ ...DUE, follow_up_due: false, follow_up_on: null }] });
  await waitFor(() => page.$('trackerList').children.length === 1);
  assert.equal(page.$('followUpCount').hidden, true);
  assert.equal(followButtons(page).length, 0);
  page.close();
});

test('"I followed up" adds a dated line after unsaved notes and clears the reminder', async () => {
  const page = boot({ '/tracker': [DUE, { ...DUE, job_id: 'j2' }] });
  await waitFor(() => page.$('trackerList').children.length === 2);
  assert.equal(page.$('followUpCount').textContent, '2 applications are due for a follow-up');
  const [notes, otherNotes] = page.$('trackerList').querySelectorAll('textarea');
  notes.value = 'Call Priya\nTyped but not saved';
  otherNotes.value = 'Also typed';
  followButtons(page)[0].click();
  await waitFor(() => /follow-up/i.test(page.$('trackerStatus').textContent));
  const [write] = writes(page);
  assert.deepEqual([writes(page).length, write.method, write.path, write.body.stage], [1, 'PUT', '/tracker/j1', 'applied']);
  assert.match(write.body.notes, /^Call Priya\nTyped but not saved\nFollowed up on \d{4}-\d{2}-\d{2}$/);
  assert.equal(notes.value, write.body.notes);
  assert.equal(otherNotes.value, 'Also typed', 'unsaved text in other rows stays');
  assert.equal(page.$('followUpCount').textContent, '1 application is due for a follow-up');
  assert.equal(followButtons(page).length, 1);
  page.close();
});

test('a note still being saved cannot overwrite the follow-up line', async () => {
  const page = boot({ '/tracker': [DUE] });
  await waitFor(() => page.$('trackerList').children.length === 1);
  const send = page.window.fetch;
  let release;
  const held = new Promise((done) => { release = done; });
  page.window.fetch = async (...args) => {
    const answer = await send(...args);
    if (writes(page).length === 1) await held;
    return answer;
  };
  const notes = page.$('trackerList').querySelector('textarea');
  notes.value = 'New text';
  notes.dispatchEvent(new page.window.Event('change'));
  followButtons(page)[0].click();
  await waitFor(() => writes(page).length === 1);
  await new Promise((done) => setTimeout(done, 20));
  assert.equal(writes(page).length, 1, 'the second save waits for the first');
  release();
  await waitFor(() => writes(page).length === 2);
  assert.match(writes(page)[1].body.notes, /^New text\nFollowed up on /);
  page.close();
});

test('a stage change waits for a follow-up being saved and keeps its line', async () => {
  const page = boot({ '/tracker': [DUE] });
  await waitFor(() => page.$('trackerList').children.length === 1);
  const send = page.window.fetch;
  let release;
  const held = new Promise((done) => { release = done; });
  page.window.fetch = async (...args) => {
    const answer = await send(...args);
    if (writes(page).length === 1) await held;
    return answer;
  };
  followButtons(page)[0].click();
  await waitFor(() => writes(page).length === 1);
  const stage = page.$('trackerList').querySelector('select');
  stage.value = 'interview';
  stage.dispatchEvent(new page.window.Event('change'));
  await new Promise((done) => setTimeout(done, 20));
  assert.equal(writes(page).length, 1);
  release();
  await waitFor(() => writes(page).length === 2);
  assert.equal(writes(page)[1].body.stage, 'interview');
  assert.match(writes(page)[1].body.notes, /Followed up on /);
  page.close();
});

test('removing an entry waits for its saves, so none can create it again', async () => {
  const page = boot({ '/tracker': [DUE] });
  await waitFor(() => page.$('trackerList').children.length === 1);
  page.window.confirm = () => true;
  const send = page.window.fetch;
  let release;
  const held = new Promise((done) => { release = done; });
  page.window.fetch = async (...args) => {
    const answer = await send(...args);
    if (writes(page).length === 1) await held;
    return answer;
  };
  const notes = page.$('trackerList').querySelector('textarea');
  notes.dispatchEvent(new page.window.Event('change'));
  notes.dispatchEvent(new page.window.Event('change'));
  [...page.$('trackerList').querySelectorAll('button')].find((node) => node.textContent === 'Remove').click();
  await waitFor(() => writes(page).length >= 1);
  release();
  await waitFor(() => writes(page).length === 3);
  assert.deepEqual(writes(page).map((call) => call.method), ['PUT', 'PUT', 'DELETE']);
  page.close();
});

test('removing the last due application clears the count', async () => {
  const page = boot({ '/tracker': [DUE] });
  await waitFor(() => page.$('trackerList').children.length === 1);
  page.window.confirm = () => true;
  page.data['/tracker'] = [];
  [...page.$('trackerList').querySelectorAll('button')].find((node) => node.textContent === 'Remove').click();
  await waitFor(() => page.$('trackerList').children.length === 0);
  assert.equal(page.$('followUpCount').hidden, true);
  page.close();
});

test('a follow-up that does not fit or is not saved leaves the notes alone', async () => {
  const page = boot({ '/tracker': [{ ...DUE, notes: 'x'.repeat(4990) }] });
  await waitFor(() => page.$('trackerList').children.length === 1);
  const notes = page.$('trackerList').querySelector('textarea');
  followButtons(page)[0].click();
  await waitFor(() => /5000/.test(page.$('trackerStatus').textContent));
  assert.equal(writes(page).length, 0);
  assert.equal(notes.value.length, 4990);
  notes.value = 'Short';
  page.window.fetch = async () => ({ ok: false, status: 503, json: async () => ({ detail: 'Down' }) });
  followButtons(page)[0].click();
  await waitFor(() => /Down/.test(page.$('trackerStatus').textContent));
  assert.equal(notes.value, 'Short');
  assert.equal(notes.readOnly, false);
  assert.equal(page.$('followUpCount').hidden, false);
  assert.equal(followButtons(page)[0].disabled, false);
  page.close();
});

test('saved jobs say in words whether they are still open, and closed ones stay', async () => {
  const daysAgo = (days) => { const date = new Date(); date.setDate(date.getDate() - days); return date.toISOString(); };
  const job = (id, open_state, checked, seen) => ({
    ...JOB, id, open_state, open_checked_at: checked === null ? null : daysAgo(checked), observed_at: daysAgo(seen),
  });
  const page = boot({
    '/jobs': [job('j1', 'open', 0, 2), job('j2', 'closed', 0, 45), job('j3', 'open', 1, 30),
      job('j4', 'open', 6, 31), job('j5', 'unknown', 0, 1), job('j6', 'unknown', null, 90)],
    '/profile': null, '/scrapes?limit=20': [],
  }, 'js/user-dashboard.js');
  await waitFor(() => page.$('jobsList').children.length === 6);
  const notes = [...page.$('jobsList').children].map((row) => row.querySelector('.ud-job-check')?.textContent ?? null);
  assert.deepEqual(notes, [
    'Open, checked today', 'No longer listed · First seen 45 days ago', 'Open, checked yesterday',
    'Open, checked 6 days ago · First seen 31 days ago', null, 'First seen 90 days ago',
  ]);
  assert.equal(page.$('jobsList').querySelector('b'), null, 'job text is never parsed as HTML');
  page.close();
});

test('server pause is stated plainly', async () => {
  const page = boot({ '/auto-apply': apply({ auto_apply_enabled: true, server_enabled: false }) });
  await waitFor(() => /Nothing will be sent/.test(page.$('applyState').textContent));
  page.close();
});

test('the career page field says which sites are searched and which are only searched', async () => {
  const page = boot({ '/auto-apply': apply({ company_boards: ['teamtailor:acme'] }) });
  const field = page.$('applyForm').elements.company_boards;
  await waitFor(() => field.value === 'teamtailor:acme');
  const help = page.$(field.getAttribute('aria-describedby')).textContent;
  for (const name of ['Greenhouse', 'Lever', 'Ashby', 'Workable', 'Teamtailor']) assert.match(help, new RegExp(name));
  assert.match(help, /Auto-Apply does not send applications to Teamtailor/);
  assert.doesNotMatch(page.$('auto-apply').querySelector('.ud-lede').textContent, /Teamtailor/);
  page.close();
});

test('a draft downloads as PDF or Word, and a refusal is explained', async () => {
  const draft = { id: 'm/1', kind: 'resume', title: 'Resume <b>x</b>', content: 'Asha' };
  const page = boot({ '/materials': [draft] });
  const { window } = page;
  const saved = [];
  window.URL.createObjectURL = () => 'blob:data';
  window.URL.revokeObjectURL = () => {};
  window.HTMLAnchorElement.prototype.click = function () { saved.push(this.download); };
  const list = await waitFor(() => page.$('draftList').children.length === 1 && page.$('draftList'));
  const buttons = [...list.querySelectorAll('button')];
  assert.deepEqual(buttons.map((node) => node.textContent), ['Copy text', 'Download PDF', 'Download Word']);
  assert.deepEqual(buttons.slice(1).map((node) => node.getAttribute('aria-label')),
    ['Download PDF: Resume <b>x</b>', 'Download Word: Resume <b>x</b>']);
  assert.equal(list.querySelector('b'), null);

  const asked = [];
  let answer = { ok: true, status: 200, headers: { get: () => 'attachment; filename="resume-x.pdf"' }, blob: async () => 'file' };
  window.fetch = async (url) => { asked.push(url); return answer; };
  buttons[1].click();
  await waitFor(() => saved.length === 1);
  assert.deepEqual([asked, saved], [[`${API}/materials/m%2F1/download?format=pdf`], ['resume-x.pdf']]);
  assert.match(page.$('draftStatus').textContent, /Check every fact/);

  answer = { ok: false, status: 422, json: async () => ({ detail: 'Download Word instead.' }) };
  buttons[2].click();
  await waitFor(() => page.$('draftStatus').textContent === 'Download Word instead.');
  assert.equal(asked[1], `${API}/materials/m%2F1/download?format=docx`);
  assert.equal(saved.length, 1);
  assert.equal(buttons[2].disabled, false);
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

test('a draft shows what to check, and stays readable', async () => {
  const draft = (id, warnings) => ({ id, title: `Draft ${id}`, content: `Text ${id}`, match_id: 'm1', warnings });
  const page = boot({ '/materials': [
    draft('d1', [{ type: 'skill', message: 'Kubernetes is not in your CV <b>x</b>', quote: 'I use <i>Kubernetes</i>.' }]),
    draft('d2', []), draft('d3', null),
  ] });
  await waitFor(() => page.$('draftList').children.length === 3);
  const [flagged, clean, unchecked] = page.$('draftList').children;
  assert.match(flagged.textContent, /Check these before you use this draft:/);
  assert.match(flagged.textContent, /Kubernetes is not in your CV <b>x<\/b>/);
  assert.match(flagged.textContent, /I use <i>Kubernetes<\/i>\./);
  assert.equal(flagged.querySelector('b, i'), null, 'draft text is never parsed as HTML');
  assert.equal(flagged.querySelector('pre').textContent, 'Text d1');
  assert.doesNotMatch(clean.textContent, /Check these|not checked/);
  assert.match(clean.textContent, /found nothing.*cannot prove every fact.*read the draft/i);
  assert.match(unchecked.textContent, /not checked.*active CV.*takes too long/);
  page.close();
});

test('an application says why its cover letter was not used', async () => {
  const attempt = (id, letter_code) => ({ id, job_id: id, title: 'T', company: 'C', url: JOB.url, status: 'submitted', reason_code: null, letter_code, questions: [] });
  const page = boot({ '/auto-apply': apply({ attempts: [attempt('a1', 'letter_unsupported'), attempt('a2', 'letter_key'), attempt('a3', null)] }) });
  await waitFor(() => page.$('attemptsList').children.length === 3);
  const [unsupported, key, fine] = page.$('attemptsList').children;
  assert.match(unsupported.textContent, /cover letter was not used.*your CV/);
  assert.match(key.textContent, /AI key/);
  assert.doesNotMatch(fine.textContent, /cover letter/);
  page.close();
});

test('new-match emails can be switched on, and saving other settings leaves them alone', async () => {
  const page = boot({ '/auto-apply': apply({ match_digest_enabled: false, email_ready: true }) });
  const form = page.$('applyForm');
  await waitFor(() => form.elements.daily_limit.value === '5');
  assert.equal(form.elements.match_digest_enabled.checked, false);
  assert.equal(page.$('digestNote').hidden, true);
  submit(page, form);
  await waitFor(() => writes(page).length === 1);
  assert.equal('match_digest_enabled' in writes(page)[0].body, false, 'an unchanged switch is not sent');
  await waitFor(() => page.$('applyFormStatus').textContent === 'Settings saved.');
  form.elements.match_digest_enabled.click();
  submit(page, form);
  await waitFor(() => writes(page).length === 2);
  assert.equal(writes(page)[1].body.match_digest_enabled, true);
  page.close();
});

test('the email switch says when this server cannot send email', async () => {
  const page = boot({ '/auto-apply': apply({ match_digest_enabled: true, email_ready: false }) });
  await waitFor(() => page.$('digestNote').hidden === false);
  assert.equal(page.$('applyForm').elements.match_digest_enabled.checked, true);
  page.close();
});

function bootStop(search, response) {
  const dom = new JSDOM(read('user-stop-emails.html'), {
    url: `https://app.example.test/user-stop-emails.html${search}`, runScripts: 'outside-only',
  });
  const { window } = dom;
  const posts = [];
  window.fetch = async (url, options) => { posts.push([options.method, url]); return response; };
  window.eval(read('js/user-stop-emails.js'));
  const $ = (id) => window.document.getElementById(id);
  return { window, posts, $, close: () => window.close() };
}

test('the stop page waits for a click, then stops the emails', async () => {
  const page = bootStop('?token=a%2Bb', { ok: true, status: 200 });
  assert.equal(page.posts.length, 0, 'opening the link changes nothing');
  assert.equal(page.window.location.search, '', 'the token leaves the address bar');
  page.$('stopEmails').click();
  await waitFor(() => page.$('stopStatus').dataset.kind === 'success');
  assert.deepEqual(page.posts, [['POST', `${API}/match-digest/stop?token=a%2Bb`]]);
  assert.equal(page.$('stopEmails').hidden, true);
  page.close();
});

test('a bad stop link explains what to do, and a server error can be retried', async () => {
  const missing = bootStop('', {});
  assert.equal(missing.$('stopEmails').hidden, true);
  assert.match(missing.$('stopStatus').textContent, /Sign in/);
  missing.close();
  const expired = bootStop('?token=x', { ok: false, status: 400 });
  expired.$('stopEmails').click();
  await waitFor(() => /Sign in/.test(expired.$('stopStatus').textContent));
  expired.close();
  const down = bootStop('?token=x', { ok: false, status: 503 });
  down.$('stopEmails').click();
  await waitFor(() => /Try again/.test(down.$('stopStatus').textContent));
  assert.equal(down.$('stopEmails').disabled, false);
  assert.equal(down.$('stopEmails').hidden, false);
  down.close();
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

test('evaluated jobs show the skill gap as plain text and hide empty lines', async (t) => {
  const match = (id, gap) => ({ id, job_title: id, company: 'Acme', eligibility: 'pass', eligibility_reasons: [], fit_score: 60, fit_reasons: [], ...gap });
  const data = {
    '/jobs': [], '/profile': null, '/scrapes': [], '/runs': [{ id: 'r1', status: 'completed', created_at: '2026-12-24T00:00:00Z' }],
    '/runs/r1/matches': [
      match('both', { skill_gap: { matched: ['Python', 'SQL'], missing: ['<img src=x>', 'Docker'] } }),
      match('one', { skill_gap: { matched: [], missing: ['Kafka'] } }),
      match('none', { skill_gap: { matched: [], missing: [] } }),
      match('old', {}),
    ],
  };
  const { window } = new JSDOM(read('user-dashboard.html'), {
    url: 'https://app.example.test/user-dashboard.html', runScripts: 'outside-only',
  });
  t.after(() => window.close());
  window.fetch = async (url) => ({ ok: true, status: 200, json: async () => ({ data: data[url.slice(API.length)] ?? [] }) });
  window.eval(read('js/user-dashboard.js'));
  const list = window.document.getElementById('matchesList');
  await waitFor(() => list.children.length === 4);
  const lines = [...list.children].map((card) => [...card.querySelectorAll('summary .ud-match-title > span')].slice(1).map((node) => node.textContent));
  assert.deepEqual(lines, [
    ['You have: Python, SQL', 'Not in your profile: <img src=x>, Docker'],
    ['Not in your profile: Kafka'], [], [],
  ]);
  assert.equal(list.querySelector('img'), null, 'skill text is never parsed as HTML');
});
