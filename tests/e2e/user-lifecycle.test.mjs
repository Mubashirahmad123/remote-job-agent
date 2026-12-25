import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import test from 'node:test';
import { fileURLToPath } from 'node:url';
import { JSDOM } from 'jsdom';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..', '..', 'frontend');

async function loadPage(pageName, scriptName, url, fetchMock, configureWindow) {
  const scriptNames = Array.isArray(scriptName) ? scriptName : [scriptName];
  const [html, ...scripts] = await Promise.all([
    readFile(path.join(root, pageName), 'utf8'),
    ...scriptNames.map((name) => readFile(path.join(root, 'js', name), 'utf8')),
  ]);
  const dom = new JSDOM(html, { url, runScripts: 'dangerously' });
  dom.window.fetch = fetchMock;
  if (configureWindow) configureWindow(dom.window);
  scripts.forEach((script) => dom.window.eval(script));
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

test('a password the server rejects gets a readable message', async () => {
  const dom = await loadPage('user-login.html', 'user-auth.js', 'https://app.example.test/user-login.html',
    async () => ({ ok: false, status: 422, json: async () => ({ detail: [{ msg: 'too short' }] }) }));
  const form = dom.window.document.querySelector('[data-user-auth]');
  form.elements.email.value = 'a@example.test';
  form.elements.password.value = 'short';
  form.dispatchEvent(new dom.window.Event('submit', { cancelable: true }));
  await waitFor(() => form.querySelector('.ua-status').dataset.kind === 'error');
  assert.match(form.querySelector('.ua-status').textContent, /at least 12 characters/);
  dom.window.close();
});

test('sign-in opens the dashboard once a profile is saved, and setup before that', async () => {
  const cases = [
    [{ ok: true, json: async () => ({ data: { version: 1 } }) }, '/user-dashboard.html'],
    [{ ok: true, json: async () => ({ data: null }) }, '/user-onboarding.html'],
    [{ ok: false, json: async () => ({}) }, '/user-dashboard.html'],
  ];
  for (const [profile, expected] of cases) {
    const html = await readFile(path.join(root, 'user-login.html'), 'utf8');
    const script = await readFile(path.join(root, 'js', 'user-auth.js'), 'utf8');
    const dom = new JSDOM(html, { url: 'https://app.example.test/user-login.html', runScripts: 'dangerously' });
    const opened = [];
    dom.window.openPage = (target) => opened.push(target);
    dom.window.fetch = async (url) => (url.endsWith('/profile') ? profile : { ok: true, status: 200 });
    // jsdom cannot navigate, so record the destination instead.
    dom.window.eval(script.replaceAll('window.location.assign(', 'window.openPage('));
    const form = dom.window.document.querySelector('[data-user-auth]');
    form.elements.email.value = 'a@example.test';
    form.elements.password.value = 'long-enough-password';
    form.dispatchEvent(new dom.window.Event('submit', { cancelable: true }));
    await waitFor(() => opened.length === 1);
    assert.deepEqual(opened, [expected]);
    dom.window.close();
  }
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

test('profile setup validates and saves one section at a time', async () => {
  let savedProfile;
  const dom = await loadPage(
    'user-onboarding.html',
    'user-onboarding.js',
    'https://app.example.test/user-onboarding.html',
    async (url, options = {}) => {
      if (options.method !== 'PUT') return { ok: true, status: 200, json: async () => ({ data: null }) };
      savedProfile = JSON.parse(options.body);
      return { ok: true, status: 200, json: async () => ({ data: { version: 1 } }) };
    },
  );
  const { document } = dom.window;
  const form = document.getElementById('profileForm');
  const steps = [...form.querySelectorAll('[data-profile-step]')];
  const next = form.querySelector('[data-profile-next]');
  const back = form.querySelector('[data-profile-back]');

  await waitFor(() => document.getElementById('profileStepLabel').textContent.startsWith('Step 1 of 3'));
  assert.equal(steps[0].hidden, false);
  assert.equal(steps[1].hidden, true);
  assert.equal(back.hidden, true);

  next.click();
  assert.equal(steps[0].hidden, false, 'required role fields prevent advancing');

  form.elements.targetRoles.value = 'Product designer';
  form.elements.experienceYears.value = '5';
  next.click();
  assert.equal(steps[0].hidden, true);
  assert.equal(steps[1].hidden, false);
  assert.equal(document.getElementById('profileProgress').value, 2);

  form.elements.residenceCountry.value = 'India';
  next.click();
  assert.equal(steps[2].hidden, false);
  assert.equal(document.querySelector('[data-profile-save]').hidden, false);

  back.click();
  assert.equal(steps[1].hidden, false);
  assert.equal(form.elements.residenceCountry.value, 'India');
  next.click();
  form.elements.shortlistLimit.value = '10';
  form.dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }));
  await waitFor(() => document.querySelector('.ua-status').dataset.kind === 'success');

  assert.equal(savedProfile.experience_years, 5);
  assert.equal(savedProfile.eligibility_requirements.residence_country, 'India');
  assert.equal(savedProfile.preferences.daily_shortlist_limit, 10);
  assert.match(document.querySelector('.ua-status').textContent, /version 1 saved/i);
  assert.match(document.querySelector('.ua-status').textContent, /existing match results still reflect/i);
  dom.window.close();
});

test('user dashboard stores workspace jobs and evaluates with visible evidence', async () => {
  const calls = [];
  const jobs = [{
    id: 'job-1',
    title: '<script>not executable</script> Product Designer',
    company: 'Example Studio',
    url: 'https://jobs.example.test/1',
    description: 'Build tools for remote teams.',
    facts: { is_remote: true, remote_work_countries: null, skills: [] },
    observed_at: '2026-10-15T12:00:00Z',
  }];
  let createdJob;
  let run;
  const dom = await loadPage(
    'user-dashboard.html',
    'user-dashboard.js',
    'https://app.example.test/user-dashboard.html',
    async (url, options = {}) => {
      calls.push({ url, options });
      if (url === '/api/user/v1/profile') {
        return { ok: true, status: 200, json: async () => ({ data: { id: 'profile-1', version: 1 } }) };
      }
      if (url === '/api/user/v1/jobs' && options.method === 'POST') {
        createdJob = JSON.parse(options.body);
        jobs.push({ ...createdJob, id: 'job-2', observed_at: '2026-10-15T12:30:00Z' });
        return { ok: true, status: 201, json: async () => ({ data: jobs[1] }) };
      }
      if (url === '/api/user/v1/jobs') {
        return { ok: true, status: 200, json: async () => ({ data: jobs }) };
      }
      if (url === '/api/user/v1/scrapes?limit=20') {
        return { ok: true, status: 200, json: async () => ({ data: [] }) };
      }
      if (url === '/api/user/v1/runs/evaluate') {
        run = { id: 'run-1', status: 'completed', created_at: '2026-10-15T12:40:00Z' };
        return { ok: true, status: 201, json: async () => ({ data: run }) };
      }
      if (url === '/api/user/v1/runs') {
        return { ok: true, status: 200, json: async () => ({ data: run ? [run] : [] }) };
      }
      if (url === '/api/user/v1/runs/run-1/matches') {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            data: [{
              id: 'match-1',
              job_title: 'Product Designer',
              company: 'Example Studio',
              eligibility: 'unknown',
              fit_score: 40,
              eligibility_reasons: ['<img src=x onerror=alert(1)>'],
              fit_reasons: ['The posting title includes a user-selected target role.'],
            }],
          }),
        };
      }
      return { ok: false, status: 404, json: async () => ({ detail: 'Unexpected request' }) };
    },
  );
  const { document } = dom.window;
  document.cookie = 'rja_user_csrf=csrf-test; Path=/';

  await waitFor(() => document.getElementById('evaluateJobs').disabled === false);
  assert.equal(document.querySelectorAll('#jobsList script').length, 0);
  assert.match(document.getElementById('jobsList').textContent, /<script>not executable<\/script>/);
  assert.match(document.getElementById('profileState').textContent, /Version 1 is ready/);
  assert.equal(document.getElementById('summaryJobs').textContent, '1');
  assert.equal(document.getElementById('jobsNavCount').textContent, '1');
  const unavailableSections = [...document.querySelectorAll('.ud-nav-disabled')].map((node) => node.textContent);
  assert.equal(document.querySelector('[data-user-view="scrape-monitor"]').disabled, false);
  assert.deepEqual(unavailableSections, []);
  document.getElementById('userSidebarBrand').click();
  assert.equal(document.documentElement.getAttribute('data-user-sidebar'), 'collapsed');
  assert.equal(dom.window.localStorage.getItem('rja-user-sidebar'), 'collapsed');
  document.getElementById('userSidebarBrand').dispatchEvent(new dom.window.KeyboardEvent('keydown', {
    key: 'Enter',
    bubbles: true,
  }));
  assert.equal(document.documentElement.getAttribute('data-user-sidebar'), 'expanded');
  document.getElementById('userSidebarBrand').click();
  assert.equal(document.documentElement.getAttribute('data-user-sidebar'), 'collapsed');
  document.querySelector('[data-user-view="curated-jobs"]').click();
  assert.equal(document.getElementById('command-deck').hidden, true);
  assert.equal(document.getElementById('curated-jobs').hidden, false);
  assert.equal(document.getElementById('userViewTitle').textContent, 'Curated Jobs');

  const form = document.getElementById('jobForm');
  form.elements.title.value = 'Senior Product Designer';
  form.elements.company.value = 'North Star';
  form.elements.remoteCountries.value = '';
  form.closest('details').open = true;
  form.dispatchEvent(new dom.window.Event('submit', { bubbles: true, cancelable: true }));
  await waitFor(() => document.getElementById('jobFormStatus').textContent === 'Job saved to your workspace.');

  assert.equal(createdJob.title, 'Senior Product Designer');
  assert.equal(createdJob.facts.remote_work_countries, null);
  const saveRequest = calls.find((call) => call.options.method === 'POST' && call.url === '/api/user/v1/jobs');
  assert.equal(saveRequest.options.headers['X-CSRF-Token'], 'csrf-test');
  assert.match(document.getElementById('jobsStatus').textContent, /2 saved postings/);

  document.getElementById('evaluateJobs').click();
  await waitFor(() => document.getElementById('runsStatus').textContent === 'Showing evidence from this saved evaluation.');
  const evaluateRequest = calls.find((call) => call.url === '/api/user/v1/runs/evaluate');
  assert.deepEqual(JSON.parse(evaluateRequest.options.body), {});
  assert.equal(evaluateRequest.options.headers['X-CSRF-Token'], 'csrf-test');
  assert.equal(document.getElementById('summaryRuns').textContent, '1');
  assert.match(document.getElementById('summaryLatestRun').textContent, /completed/i);
  assert.match(document.getElementById('matchesList').textContent, /Eligibility evidence/);
  assert.match(document.getElementById('matchesList').textContent, /<img src=x onerror=alert\(1\)>/);
  assert.equal(document.querySelectorAll('#matchesList img').length, 0);
  assert.ok(calls.every((call) => call.url.startsWith('/api/user/v1/')));
  dom.window.close();
});

test('user scrape monitor starts a manual workspace run and renders source history', async () => {
  const calls = [];
  const priorRun = {
    id: 'scrape-old',
    profile_version_id: 'profile-2',
    evaluation_run_id: null,
    status: 'failed',
    source_results: [{ source: 'remoteok', status: 'failed', fetched_jobs: 0, saved_jobs: 0, error_code: 'source_unavailable' }],
    events: [{ timestamp: '2026-10-14T12:00:00Z', type: 'run', source: null, level: 'error', message: 'Previous run did not complete.' }],
    fetched_jobs: 0,
    saved_jobs: 0,
    error_code: 'all_sources_failed',
    created_at: '2026-10-14T12:00:00Z',
    started_at: '2026-10-14T12:00:01Z',
    completed_at: '2026-10-14T12:00:05Z',
  };
  let runs = [priorRun];
  const dom = await loadPage(
    'user-dashboard.html',
    'user-dashboard.js',
    'https://app.example.test/user-dashboard.html',
    async (url, options = {}) => {
      calls.push({ url, options });
      if (url === '/api/user/v1/profile') {
        return { ok: true, status: 200, json: async () => ({ data: { id: 'profile-1', version: 3 } }) };
      }
      if (url === '/api/user/v1/jobs') return { ok: true, status: 200, json: async () => ({ data: [] }) };
      if (url === '/api/user/v1/runs') return { ok: true, status: 200, json: async () => ({ data: [] }) };
      if (url === '/api/user/v1/scrapes?limit=20') {
        return { ok: true, status: 200, json: async () => ({ data: runs }) };
      }
      if (url === '/api/user/v1/scrapes' && options.method === 'POST') {
        const newRun = {
          id: 'scrape-1',
          profile_version_id: 'profile-1',
          evaluation_run_id: 'evaluation-1',
          status: 'completed',
          source_results: [
            { source: 'remoteok', status: 'completed', fetched_jobs: 4, saved_jobs: 2 },
            { source: 'remotive', status: 'empty', fetched_jobs: 0, saved_jobs: 0 },
          ],
          events: [
            { timestamp: '2026-10-15T12:00:00Z', type: 'run', source: null, level: 'info', message: 'Manual scrape started with the saved profile.' },
            { timestamp: '2026-10-15T12:00:01Z', type: 'source', source: 'remoteok', level: 'info', message: 'Found 4 postings and saved 2 new jobs.' },
            { timestamp: '2026-10-15T12:00:02Z', type: 'source', source: 'remotive', level: 'warning', message: 'No matching postings found.' },
            { timestamp: '2026-10-15T12:00:05Z', type: 'run', source: null, level: 'info', message: 'Scrape finished with 2 new jobs saved.' },
          ],
          fetched_jobs: 4,
          saved_jobs: 2,
          error_code: null,
          created_at: '2026-10-15T12:00:00Z',
          started_at: '2026-10-15T12:00:01Z',
          completed_at: '2026-10-15T12:00:05Z',
        };
        runs = [newRun, priorRun];
        return { ok: true, status: 202, json: async () => newRun };
      }
      return { ok: false, status: 404, json: async () => ({ detail: 'Unexpected request' }) };
    },
  );
  const { document } = dom.window;
  document.cookie = 'rja_user_csrf=csrf-test; Path=/';
  await waitFor(() => document.getElementById('startScrape').disabled === false);

  document.querySelector('[data-user-view="scrape-monitor"]').click();
  assert.equal(document.getElementById('scrape-monitor').hidden, false);
  document.getElementById('startScrape').click();
  await waitFor(() => document.getElementById('scrapeMonitorEvents').textContent.includes('Scrape finished'));

  const startRequest = calls.find((call) => call.url === '/api/user/v1/scrapes' && call.options.method === 'POST');
  assert.equal(startRequest.options.headers['X-CSRF-Token'], 'csrf-test');
  assert.match(document.getElementById('scrapeMonitorSummary').textContent, /Fetched4/);
  assert.match(document.getElementById('scrapeMonitorBoards').textContent, /RemoteOK/);
  assert.match(document.getElementById('scrapeMonitorBoards').textContent, /Remotive/);
  assert.equal(document.querySelector('.ud-scrape-progress').getAttribute('aria-valuenow'), '100');
  document.querySelector('[data-run-id="scrape-old"]').click();
  assert.match(document.getElementById('scrapeMonitorEvents').textContent, /Previous run did not complete/);
  assert.equal(document.getElementById('startScrape').disabled, false);
  assert.ok(calls.every((call) => call.url.startsWith('/api/user/v1/')));
  dom.window.close();
});

test('user dashboard mobile navigation opens, switches views, and returns focus', async () => {
  const dom = await loadPage(
    'user-dashboard.html',
    'user-dashboard.js',
    'https://app.example.test/user-dashboard.html',
    async (url) => {
      if (url === '/api/user/v1/profile') return { ok: true, status: 200, json: async () => ({ data: null }) };
      if (url === '/api/user/v1/jobs') return { ok: true, status: 200, json: async () => ({ data: [] }) };
      return { ok: true, status: 200, json: async () => ({ data: [] }) };
    },
    (window) => {
      window.matchMedia = (query) => ({ matches: query === '(max-width: 768px)', addListener() {} });
    },
  );
  const { document } = dom.window;
  assert.equal(document.getElementById('userSidebarBrand').hasAttribute('role'), false);

  const menuButton = document.getElementById('userMobileNav');
  menuButton.click();
  assert.equal(menuButton.getAttribute('aria-expanded'), 'true');
  assert.equal(document.getElementById('userSidebar').classList.contains('is-open'), true);

  document.querySelector('[data-user-view="curated-jobs"]').click();
  assert.equal(document.getElementById('curated-jobs').hidden, false);
  assert.equal(document.getElementById('userSidebar').classList.contains('is-open'), false);
  assert.equal(menuButton.getAttribute('aria-expanded'), 'false');
  assert.equal(document.activeElement, menuButton);
  await waitFor(() => document.getElementById('jobsStatus').textContent.includes('No saved jobs'));
  await waitFor(() => document.getElementById('runsStatus').textContent.includes('Evaluate your saved jobs'));
  dom.window.close();
});

test('user dashboard requires a saved profile before evaluation', async () => {
  const dom = await loadPage(
    'user-dashboard.html',
    'user-dashboard.js',
    'https://app.example.test/user-dashboard.html',
    async (url) => {
      if (url === '/api/user/v1/profile') {
        return { ok: true, status: 200, json: async () => ({ data: null }) };
      }
      if (url === '/api/user/v1/jobs') {
        return { ok: true, status: 200, json: async () => ({ data: [{ id: 'job-1', title: 'Engineer', company: 'Example' }] }) };
      }
      return { ok: true, status: 200, json: async () => ({ data: [] }) };
    },
  );
  const { document } = dom.window;
  await waitFor(() => document.getElementById('jobsStatus').textContent.includes('1 saved posting'));
  assert.equal(document.getElementById('evaluateJobs').disabled, true);
  assert.match(document.getElementById('profileState').textContent, /Set up a search profile/);
  dom.window.close();
});

test('user theme toggle persists across user pages and updates the browser theme color', async () => {
  const dom = await loadPage(
    'user-dashboard.html',
    'user-theme.js',
    'https://app.example.test/user-dashboard.html',
    async () => ({ ok: true, status: 200, json: async () => ({ data: null }) }),
  );
  const { document, localStorage } = dom.window;
  const toggle = document.querySelector('[data-user-theme-toggle]');

  await waitFor(() => toggle.dataset.wired === 'true');
  assert.equal(document.documentElement.getAttribute('data-user-theme'), 'light');
  assert.equal(toggle.getAttribute('aria-label'), 'Use dark mode');
  assert.equal(toggle.getAttribute('aria-pressed'), 'false');
  assert.equal(toggle.querySelector('[data-theme-icon="dark"]').hasAttribute('hidden'), false);
  assert.equal(toggle.querySelector('[data-theme-icon="light"]').hasAttribute('hidden'), true);
  toggle.click();
  assert.equal(document.documentElement.getAttribute('data-user-theme'), 'dark');
  assert.equal(localStorage.getItem('rja-user-theme'), 'dark');
  assert.equal(toggle.getAttribute('aria-label'), 'Use light mode');
  assert.equal(toggle.getAttribute('aria-pressed'), 'true');
  assert.equal(toggle.querySelector('[data-theme-icon="dark"]').hasAttribute('hidden'), true);
  assert.equal(toggle.querySelector('[data-theme-icon="light"]').hasAttribute('hidden'), false);
  assert.equal(document.querySelector('meta[name="theme-color"]').content, '#101914');
  dom.window.close();

  const nextPage = await loadPage(
    'user-onboarding.html',
    'user-theme.js',
    'https://app.example.test/user-onboarding.html',
    async () => ({ ok: true, status: 200, json: async () => ({ data: null }) }),
    (window) => window.localStorage.setItem('rja-user-theme', 'dark'),
  );
  await waitFor(() => nextPage.window.document.querySelector('[data-user-theme-toggle]').dataset.wired === 'true');
  assert.equal(nextPage.window.document.documentElement.getAttribute('data-user-theme'), 'dark');
  assert.equal(nextPage.window.document.querySelector('[data-user-theme-toggle]').getAttribute('aria-label'), 'Use light mode');
  nextPage.window.close();

  const userPages = [
    'user-dashboard.html',
    'user-onboarding.html',
    'user-login.html',
    'user-signup.html',
    'user-password-reset.html',
    'user-verify-email.html',
    'user-settings.html',
  ];
  for (const pageName of userPages) {
    const markup = await readFile(path.join(root, pageName), 'utf8');
    assert.match(markup, /js\/user-theme\.js/, `${pageName} does not apply the saved theme before paint`);
    assert.match(markup, /data-user-theme-toggle/, `${pageName} does not provide a theme control`);
  }
});
