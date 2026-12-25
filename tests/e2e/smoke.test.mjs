/**
 * Frontend E2E smoke — real dashboard, real API, real data path.
 *
 * Every assertion here exists because something in this class of bug actually
 * shipped and went unnoticed:
 *   - a <script> that 404s (js/data/mockData.js was loaded for months)
 *   - a guard on an undefined global that is permanently false (MOCK_SKILLS,
 *     MOCK_SOURCES) and silently renders nothing
 *   - an error state that is unreachable, so an outage looks like a spinner
 *   - a widget rendering empty in every environment with no error anywhere
 *
 * Unit tests passed through all of it. These don't.
 */

import { test, before, after, describe } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { resolve } from 'node:path';
import { startApi, stopApi, loadDashboard, waitFor, text, REPO } from './harness.mjs';

let api;

before(async () => { api = await startApi({ port: 8731 }); }, { timeout: 60000 });
after(async () => { await stopApi(api); });

describe('asset integrity', () => {
  test('every <script src> in index.html returns 200', async () => {
    const html = readFileSync(resolve(REPO, 'frontend', 'index.html'), 'utf8');
    const srcs = [...html.matchAll(/<script[^>]+src="([^"]+)"/g)].map((m) => m[1]);
    assert.ok(srcs.length >= 10, `expected the full script list, got ${srcs.length}`);
    const bad = [];
    for (const src of srcs) {
      const res = await fetch(`${api.base}/${src.replace(/^\//, '')}`);
      if (!res.ok) bad.push(`${src} -> ${res.status}`);
    }
    assert.deepEqual(bad, [], `dead <script src> (this is how mockData.js hid): ${bad.join(', ')}`);
  });

  test('no script references a JobAgent global that is never assigned', async () => {
    const files = [
      'js/api.js', 'js/store.js', 'js/escape.js', 'js/app.js',
      // js/auth.js assigns JobAgent.auth, which js/app.js calls. It was missing
      // from this list when login shipped, so the suite reported "auth
      // referenced but never defined" — a real failure, caused by adding a file
      // here without adding it to the inventory this test scans.
      'js/auth.js',
      'js/components/toast.js', 'js/components/navigation.js',
      // gestures.js assigns JobAgent.gestures, which navigation.js (drawer
      // swipe) and jobDrawer.js (sheet swipe) both call. It was missing here
      // and from index.html, so both swipe paths silently no-oped.
      'js/components/gestures.js',
      'js/components/scrapeMonitor.js', 'js/components/dashboard.js',
      'js/components/jobDesk.js', 'js/components/jobDrawer.js',
      'js/components/resumeStudio.js', 'js/components/autoApply.js',
      'js/components/tracker.js',
    ];
    let src = '';
    for (const f of files) src += readFileSync(resolve(REPO, 'frontend', f), 'utf8') + '\n';
    // Strip comments so prose about removed globals isn't counted as usage.
    const code = src.replace(/\/\*[\s\S]*?\*\//g, '').replace(/(^|[^:])\/\/.*$/gm, '$1');
    const assigned = new Set([...code.matchAll(/JobAgent\.(\w+)\s*=/g)].map((m) => m[1]));
    const used = new Set([...code.matchAll(/JobAgent\.(\w+)/g)].map((m) => m[1]));
    const external = new Set(['API_BASE']); // set by the host page/harness
    const missing = [...used].filter((u) => !assigned.has(u) && !external.has(u));
    assert.deepEqual(missing, [], `referenced but never defined: ${missing.join(', ')}`);
  });
});

describe('happy path — live API', () => {
  let ctx;
  before(async () => {
    ctx = await loadDashboard(api.base);
    // Boot path, not an assertion: 30s so parallel-suite load can't turn a slow
  // stats boot into a hook failure that sinks this file unit.
  await waitFor(() => ctx.window.JobAgent?.store?.state?.stats, { label: 'stats loaded', timeout: 30000 });
  }, { timeout: 60000 });

  test('page boots with no uncaught same-origin script errors', () => {
    assert.deepEqual(ctx.errors, [], `jsdom errors: ${ctx.errors.join(' | ')}`);
  });

  test('every same-origin asset the page requests resolves', () => {
    // External CDN failures (fonts) are sandbox egress, not an app defect —
    // asserted separately so they can never hide a real same-origin 404.
    const sameOriginFailures = ctx.errors.filter((e) => /Could not load/.test(e));
    assert.deepEqual(sameOriginFailures, []);
  });

  test('the UI actually calls the endpoints it claims to', () => {
    const joined = ctx.requests.join('\n');
    for (const ep of ['/api/jobs', '/api/stats', '/api/skills', '/api/tracker', '/api/health']) {
      assert.ok(joined.includes(ep), `never requested ${ep}. Requested:\n${joined}`);
    }
  });

  test('metrics render real counts, not placeholders', async () => {
    const total = await waitFor(() => {
      const v = text(ctx.window, 'metricTotalJobs');
      return v && v !== '—' ? v : null;
    }, { label: 'metricTotalJobs' });
    assert.equal(total, '7', 'fixture has 7 jobs');
    assert.equal(text(ctx.window, 'activeJobsBadge'), '7', 'sidebar badge must match');
  });

  test('skill cloud renders real pills from /api/skills', async () => {
    const cloud = await waitFor(() => {
      const el = ctx.window.document.getElementById('topSkillsCloud');
      return el && el.querySelectorAll('.skill-pill').length ? el : null;
    }, { label: 'skill pills' });

    const pills = [...cloud.querySelectorAll('.skill-pill')].map((p) => p.textContent.trim());
    assert.ok(pills.length >= 4, `expected several pills, got ${pills.length}`);
    // Regression: this widget rendered an empty div in every environment.
    assert.ok(cloud.innerHTML.trim().length > 0, 'skill cloud must never be silently empty');

    const names = pills.map((p) => p.replace(/\d+%$/, '').trim());
    assert.ok(names.includes('Python'), `Python missing from ${JSON.stringify(names)}`);
    assert.ok(names.includes('React'), `React missing from ${JSON.stringify(names)}`);

    // Role nouns from TECH_FILTER must never surface as skills. The fixture
    // carries a legacy row ("back-end, Engineer, Developer, developer,
    // Back-end") written by the old parser, so this assertion has something
    // real to bite on — a clean fixture would let the regression through.
    for (const junk of ['Developer', 'Engineer', 'Software', 'Web', 'Backend', 'Back-end', 'Full-Stack']) {
      assert.ok(!names.includes(junk), `role noun "${junk}" leaked into the skill cloud`);
    }
    // Percentages must be real numbers, not NaN/undefined.
    for (const p of pills) assert.match(p, /\d+%$/, `pill without a percentage: ${p}`);
  });

  test('skill percentages use the stack-bearing denominator', async () => {
    // Fixture: 7 jobs; 4 contribute skills (2 non-technical + 1 legacy
    // role-noun-only row contribute none); Python in all 4 -> 100%.
    const res = await fetch(`${api.base}/api/skills?limit=50`);
    const body = await res.json();
    assert.equal(body.total_jobs, 7);
    assert.equal(body.jobs_with_stack, 4);
    const python = body.skills.find((s) => s.name === 'Python');
    assert.equal(python.count, 4);
    assert.equal(python.pct, 100);
  });

  test('sources grid renders live boards', async () => {
    const grid = await waitFor(() => {
      const el = ctx.window.document.getElementById('sourcesGrid');
      return el && el.querySelectorAll('.source-item-card').length ? el : null;
    }, { label: 'source cards' });
    const names = [...grid.querySelectorAll('.source-meta-name')].map((n) => n.textContent.trim());
    assert.ok(names.includes('Remotive'), `expected Remotive in ${JSON.stringify(names)}`);
    assert.ok(!grid.textContent.includes('Loading live stats'), 'loading text must be replaced');
  });

  test('sources grid merges aliased board names', async () => {
    // The fixture carries RemoteOKAPI and Remojobs-Backend — historical labels
    // for RemoteOK and Remotive. Both must appear merged, never as separate
    // cards competing for the same top-8 slots.
    const grid = await waitFor(() => {
      const el = ctx.window.document.getElementById('sourcesGrid');
      return el && el.querySelectorAll('.source-item-card').length ? el : null;
    }, { label: 'source cards' });
    const names = [...grid.querySelectorAll('.source-meta-name')].map((n) => n.textContent.trim());
    for (const alias of ['RemoteOKAPI', 'Remojobs-Backend', 'Remojobs-Frontend', 'FounditIN']) {
      assert.ok(!names.includes(alias), `alias "${alias}" rendered as its own source card`);
    }
    assert.ok(names.includes('RemoteOK'), `expected merged RemoteOK in ${JSON.stringify(names)}`);
    assert.ok(names.includes('Remotive'), `expected merged Remotive in ${JSON.stringify(names)}`);
    assert.equal(new Set(names).size, names.length, 'duplicate source cards rendered');

    // Counts must survive the merge, not be halved or double-counted.
    const res = await fetch(`${api.base}/api/stats`);
    const stats = await res.json();
    assert.equal(
      Object.values(stats.by_source).reduce((a, b) => a + b, 0),
      stats.total_jobs,
      'by_source must still sum to total_jobs after alias merging',
    );
  });

  test('job cards render from /api/jobs', async () => {
    const cards = await waitFor(() => {
      const els = ctx.window.document.querySelectorAll('#jobsGridContainer .job-card');
      return els.length ? els : null;
    }, { label: 'job cards' });
    const titles = [...cards].map((c) => c.querySelector('.job-role-title')?.textContent.trim());
    assert.ok(titles.includes('Senior back-end Engineer'), `got ${JSON.stringify(titles)}`);
  });

  test('an empty filtered list states it in BOTH views, not just the cards (B5)', async () => {
    // Drive the store through its real public API (the same path the search
    // input uses). The card grid got its empty state in the first pass; the
    // table view used to render a blank <tbody> that read as a layout bug.
    const win = ctx.window;
    win.JobAgent.store.setFilter('search', 'zzz-no-such-job-e2e');
    try {
      await waitFor(() => {
        const el = win.document.getElementById('jobsGridContainer');
        return el && el.textContent.includes('No remote jobs match') ? el : null;
      }, { label: 'card grid empty state' });
      const tbody = win.document.getElementById('jobsTableBody');
      const stateRow = tbody && tbody.querySelector('tr td.jobs-table-state:not(.is-error)');
      assert.ok(stateRow, `table must state emptiness, got: ${(tbody && tbody.innerHTML || '').slice(0, 160)}`);
      assert.match(stateRow.textContent, /No remote jobs match/);
    } finally {
      // Must land before the next test re-renders with demos data.
      win.JobAgent.store.setFilter('search', '');
    }
  });

  test('no "undefined" / "NaN" / "[object Object]" leaks into rendered text', () => {
    const body = ctx.window.document.body.textContent;
    for (const bad of ['undefined', 'NaN', '[object Object]']) {
      assert.ok(!body.includes(bad), `rendered text contains "${bad}"`);
    }
  });

  // --- Phone navigation ----------------------------------------------------
  // The sidebar is an off-canvas drawer below 768px, so every one of these
  // paths is the only way a phone can change view. They are DOM-level and
  // width-independent (jsdom does no layout), which is exactly why the class
  // contract is worth pinning: a renamed class silently leaves the drawer
  // unopenable on a phone while looking untouched on a desktop.

  test('the phone drawer opens, closes on a pick, and unlocks the page', () => {
    const doc = ctx.window.document;
    const btn = doc.getElementById('btnMobileNav');
    const sidebar = doc.getElementById('appSidebar');
    const scrim = doc.getElementById('sidebarScrim');
    assert.ok(btn && sidebar && scrim, 'drawer trigger, sidebar and scrim must all exist');
    assert.equal(btn.getAttribute('aria-controls'), 'appSidebar');
    assert.equal(sidebar.classList.contains('is-open'), false, 'the drawer starts closed');

    btn.click();
    assert.ok(sidebar.classList.contains('is-open'), 'the trigger did not open the drawer');
    assert.ok(scrim.classList.contains('is-open'), 'the scrim did not follow the drawer');
    assert.ok(doc.body.classList.contains('nav-open'), 'the page behind the drawer must not scroll');
    assert.equal(btn.getAttribute('aria-expanded'), 'true');
    assert.equal(btn.getAttribute('aria-label'), 'Close navigation menu');

    doc.querySelector('.nav-item[data-tab="jobs"]').click();
    assert.equal(sidebar.classList.contains('is-open'), false, 'picking a view must close the drawer');
    assert.equal(doc.body.classList.contains('nav-open'), false, 'the scroll lock must be released');
    assert.ok(doc.getElementById('view-jobs').classList.contains('active'), 'the view did not switch');
    assert.equal(text(ctx.window, 'currentViewTitle'), 'Curated Jobs Matrix');

    btn.click();
    scrim.click();
    assert.equal(sidebar.classList.contains('is-open'), false, 'tapping the scrim must close the drawer');

    btn.click();
    ctx.window.dispatchEvent(new ctx.window.KeyboardEvent('keydown', { key: 'Escape' }));
    assert.equal(sidebar.classList.contains('is-open'), false, 'Escape must close the drawer');
    assert.equal(btn.getAttribute('aria-expanded'), 'false');
  });

  test('the theme toggle flips exactly once per click', () => {
    // js/theme.js owns the toggle; navigation.js used to wire a second listener
    // that read the same attribute and flipped it straight back, so the button
    // looked dead. Two clicks must therefore return to where it started.
    const doc = ctx.window.document;
    const btn = doc.getElementById('btnThemeToggle');
    const start = doc.documentElement.getAttribute('data-theme');
    assert.ok(start === 'dark' || start === 'light', `data-theme not set: ${start}`);
    btn.click();
    const once = doc.documentElement.getAttribute('data-theme');
    assert.notEqual(once, start, 'one click did not change the theme');
    btn.click();
    assert.equal(doc.documentElement.getAttribute('data-theme'), start, 'the second click did not return');
    assert.equal(
      doc.body.classList.contains('theme-dark'),
      doc.documentElement.getAttribute('data-theme') === 'dark',
      'the body class and data-theme disagree',
    );
  });

  test('the desktop sidebar folds and opens from the panel itself', () => {
    const doc = ctx.window.document;
    const root = doc.documentElement;
    const brand = doc.getElementById('sidebarBrand');
    assert.ok(brand, 'the sidebar brand must be the collapse control');
    assert.equal(brand.getAttribute('role'), 'button');
    assert.equal(brand.getAttribute('aria-controls'), 'appSidebar');
    assert.equal(doc.getElementById('btnSidebarToggle'), null, 'the old foot button must be gone');
    assert.equal(doc.getElementById('btnSidebarToggleTop'), null, 'the header button must be gone');

    brand.click();
    assert.equal(root.getAttribute('data-sidebar'), 'collapsed', 'one click on the panel did not fold it');
    assert.equal(brand.getAttribute('aria-expanded'), 'false');
    assert.match(brand.getAttribute('aria-label'), /Expand/);
    assert.equal(ctx.window.localStorage.getItem('rja-sidebar'), 'collapsed', 'the choice was not stored');

    brand.click();
    assert.equal(root.getAttribute('data-sidebar'), 'expanded', 'the second click did not open the panel');
    assert.equal(brand.getAttribute('aria-expanded'), 'true');
    assert.match(brand.getAttribute('aria-label'), /Collapse/);
    assert.equal(ctx.window.localStorage.getItem('rja-sidebar'), 'expanded');
  });

  test('toasts carry no inline placement, so the phone can re-anchor them', () => {
    // Placement lives in css/components.css (and css/mobile.css moves it above
    // the home indicator). An inline style would win over both and put half the
    // toast off-screen on a 375px phone.
    const window = ctx.window;
    window.JobAgent.toast.show('check');
    const toast = window.document.querySelector('.app-toast');
    assert.ok(toast, 'no toast rendered');
    assert.equal(toast.getAttribute('style'), null, 'toast has inline styles that beat the stylesheet');
    assert.ok(toast.querySelector('.toast-icon'), 'toast icon span missing');

    window.JobAgent.toast.show('check', 'warn');
    assert.ok(window.document.querySelector('.toast-icon.is-warn'), 'warn toasts need .toast-icon.is-warn');
  });

  test('Sync Sheets fires the real refresh exactly once and never fakes success (B1)', async () => {
    // navigation.js used to wire a second handler on this button that showed
    // "Syncing..." and then, from its own 800ms setTimeout, a guaranteed
    // "Google Sheets sync complete" toast — a success claim on work it never
    // did, running beneath the real handler in app.js (audit 2026-10-18, B1).
    const doc = ctx.window.document;
    const btn = doc.getElementById('btnSyncSheets');
    assert.ok(btn, 'btnSyncSheets missing');
    const refreshHits = () => ctx.requests.filter((u) => u.includes('/api/jobs/refresh')).length;
    const before = refreshHits();
    btn.click();
    await waitFor(() => refreshHits() > before, { label: 'POST /api/jobs/refresh issued' });
    await waitFor(() => /refreshed|refresh failed/i.test(
      doc.querySelector('.app-toast')?.textContent || ''), { label: 'the outcome toast' });
    // Wait past the retired fake handler's 800ms window: on that regression
    // its success copy would appear now and stay for the toast TTL.
    await new Promise((r) => ctx.window.setTimeout(r, 950));
    const toasts = [...doc.querySelectorAll('.app-toast')].map((t) => t.textContent).join(' | ');
    assert.doesNotMatch(toasts, /sync complete/i);
  });

  test('CV import is labeled "selected locally" and claims no upload/parse (B2)', () => {
    // handleUploadedFile() once rendered an emerald "Uploaded & Parsed" badge
    // and toasted "Extracted skills and contact profile cache" — while
    // nothing was ever uploaded, parsed, extracted or cached. The UI may
    // only describe what actually happened. POST /api/cv/upload now exists;
    // this handler is the FALLBACK for a deployment without that route (or
    // during an outage), so its copy must stay humble.
    const doc = ctx.window.document;
    const studio = ctx.window.JobAgent.resumeStudio;
    assert.ok(studio, 'resumeStudio not wired');
    studio.handleUploadedFile('fixture_cv.pdf', 2048);
    const zone = doc.getElementById('dropzoneActiveFile');
    assert.ok(zone, 'dropzoneActiveFile missing');
    assert.match(zone.textContent, /Current:\s*fixture_cv\.pdf/, zone.textContent);
    assert.ok(zone.textContent.includes('Selected locally'), zone.textContent);
    assert.doesNotMatch(zone.textContent, /& Parsed/, zone.textContent);
    const toast = doc.querySelector('.app-toast');
    assert.ok(toast, 'no toast rendered for the selection');
    assert.match(toast.textContent, /nothing was uploaded or parsed/i, toast.textContent);
  });

  test('a confirmed upload reports exactly what the server said', async () => {
    // Component contract: with JobAgent.api.uploadCv stubbed to the server's
    // honest reply shape, the dropzone must show "Registered · <tags>" with
    // the real numbers in the toast — and never the invented copy that
    // triggered audit B2 ("Uploaded & Parsed", "Extracted skills …").
    const doc = ctx.window.document;
    const studio = ctx.window.JobAgent.resumeStudio;
    const orig = ctx.window.JobAgent.api.uploadCv;
    let sentFile = null;
    ctx.window.JobAgent.api.uploadCv = async (file) => {
      sentFile = file;
      return {
        stored_name: 'cv_backend__1a2b3c4d.pdf',
        size_bytes: 2048,
        tags: ['backend'],
        profile_cached: false,
        cached_profile: null,
        message: 'Registered in the CV library (default CV untouched). Parses on the next pipeline run.',
      };
    };
    try {
      const file = new ctx.window.File(
        [new Uint8Array([0x25, 0x50, 0x44, 0x46, 0x2d, 0x31, 0x2e, 0x34])],
        'cv_backend_pick.pdf', { type: 'application/pdf' },
      );
      await studio.uploadCvFile(file);
      assert.ok(sentFile && sentFile.name === 'cv_backend_pick.pdf',
        'the picked File object must be the body handed to the upload');
      const zone = doc.getElementById('dropzoneActiveFile');
      assert.ok(zone, 'dropzoneActiveFile missing');
      assert.match(zone.textContent, /Current:\s*cv_backend_pick\.pdf/, zone.textContent);
      assert.ok(zone.textContent.includes('Registered · backend'), zone.textContent);
      assert.doesNotMatch(zone.textContent, /& Parsed/, zone.textContent);
      const toast = doc.querySelector('.app-toast');
      assert.ok(toast, 'no toast for a confirmed upload');
      assert.match(toast.textContent, /2\.0 KB/, toast.textContent);
      assert.match(toast.textContent, /tags: backend/, toast.textContent);
      assert.match(toast.textContent, /Parses on the next pipeline run/, toast.textContent);
      assert.doesNotMatch(toast.textContent, /Extracted skills/i, toast.textContent);
    } finally {
      ctx.window.JobAgent.api.uploadCv = orig;
    }
  });

  test('upload wiring exists end to end: route, client fn, changed handlers', () => {
    // What a naive edit breaks: renaming uploadCv or reverting the change
    // handlers silently downgrades the dropzone to the local-only fallback
    // while every unit test still passes. Pin the chain instead.
    const read = (rel) => readFileSync(resolve(REPO, 'frontend', rel), 'utf8');
    const api = read('js/api.js');
    const studio = read('js/components/resumeStudio.js');
    assert.match(api, /'\/api\/cv\/upload'/, 'api.js must POST /api/cv/upload');
    assert.match(api, /async function uploadCv\(/, 'api.js must export an uploadCv client fn');
    assert.match(api, /uploadCv,/, 'uploadCv must be in the API export list');
    assert.match(studio, /async uploadCvFile\(/, 'resumeStudio must own the upload handler');
    assert.match(studio, /JobAgent\.api\.uploadCv\(file\)/, 'the handler must call the real client fn');
    assert.match(studio, /this\.uploadCvFile\(f\b/, 'both file pickers must route through uploadCvFile');
    assert.doesNotMatch(studio, /this\.handleUploadedFile\(file\.name/, 'change/drop handlers must not bypass the upload path');
  });

  test('dashboard column mapping counts needs_review as review (B5 tracker parity)', () => {
    // The dashboard metrics used to bucket needs_review under 'applied'
    // while the tracker itself knew the column — a silent count drift.
    const dashboard = ctx.window.JobAgent.dashboard;
    assert.ok(dashboard && typeof dashboard._trackerColumn === 'function',
      'dashboard._trackerColumn missing');
    assert.equal(dashboard._trackerColumn('needs_review'), 'review');
    for (const [status, column] of [
      ['review', 'review'], ['filled_ready', 'review'], ['package_only', 'review'],
      ['applied', 'applied'], ['interviewing', 'interview'], ['offer', 'offer'],
      ['rejected', 'archived'],
    ]) {
      assert.equal(dashboard._trackerColumn(status), column,
        `column mapping drifted for status ${status}`);
    }
  });

  test('a failed live generation shows the demo card with a persistent reason', async () => {
    // The old behavior: a 3.2s warn toast, then the demo engine rendered a
    // package indistinguishable from generated material (and even blamed
    // 'the API is unreachable' while the API had just answered 500).
    const doc = ctx.window.document;
    const studio = ctx.window.JobAgent.resumeStudio;
    const btn = doc.getElementById('btnGenerateTailored');
    assert.ok(btn, 'btnGenerateTailored missing');
    const select = doc.getElementById('tailorJobSelect');
    const liveOption = [...select.options].find(
      (o) => o.value && !/^mock-/.test(o.value) && !/^\d+$/.test(o.value));
    if (liveOption) select.value = liveOption.value;
    const origResume = ctx.window.JobAgent.api.createResume;
    ctx.window.JobAgent.api.createResume = () => Promise.reject(new Error('HTTP 500: boom'));
    try {
      btn.click();
      const note = await waitFor(() => {
        const card = doc.getElementById('generatedPreviewCard');
        const el = card && card.querySelector('.package-notice');
        return (el && el.textContent.includes('Live generation failed')) ? el : null;
      }, { label: 'persistent demo reason on the preview card', timeout: 15000 });
      assert.match(note.textContent, /not generated material/);
      assert.doesNotMatch(note.textContent, /unreachable/i,
        'an HTTP failure must not be mislabeled as an outage');
      assert.equal(btn.disabled, false, 'the generate button must recover for a retry');
    } finally {
      ctx.window.JobAgent.api.createResume = origResume;
    }
  });

  test('the drawer save button sets the real tailor target, not a phantom bookmark', () => {
    // The old toast claimed 'Job bookmarked in your saved list' — a list
    // that exists nowhere. The button now performs the real Tailor-target
    // mechanic; the guard pins copy AND effect.
    const restore = ctx.window.JobAgent.store.state.selectedJob;
    try {
      ctx.window.JobAgent.store.state.selectedJob = {
        job_title: 'Backend Dev (B4 fixture)', job_fingerprint: 'fp-e2e-b4', id: 1,
      };
      const drawer = ctx.window.JobAgent.jobDrawer;
      assert.ok(drawer && drawer.btnDrawerSave, 'btnDrawerSave wiring missing');
      drawer.btnDrawerSave.click();
      const toasts = [...ctx.window.document.querySelectorAll('.app-toast')]
        .map((t) => t.textContent).join(' | ');
      assert.doesNotMatch(toasts, /bookmarked/i, 'the phantom saved-list copy must stay dead');
      assert.match(toasts, /Tailor target set/, toasts);
    } finally {
      ctx.window.JobAgent.store.state.selectedJob = restore;
    }
  });

  test('the drawer shows only the job text that was scraped, nothing added', () => {
    // Four generic "Role Requirements" bullets used to be appended to every
    // description, and a missing salary was shown as "Competitive" — both read
    // as facts about the job that the posting never stated.
    const doc = ctx.window.document;
    const drawer = ctx.window.JobAgent.jobDrawer;
    const describe = (job) => {
      drawer.open({ job_title: 'Data Analyst', company: 'Acme', timezone: 'EU', ...job });
      return doc.querySelector('.drawer-description-text').textContent;
    };
    try {
      const summary = 'Own the weekly report.\nWork with <finance>.';
      assert.equal(describe({ summary, tech_stack: 'python, sql' }), summary);
      assert.doesNotMatch(drawer.drawerBody.textContent, /Competitive/);
      assert.match(drawer.drawerBody.textContent, /Salary not listed/);

      assert.equal(describe({ summary: '', tech_stack: '' }), 'No description recorded.');
      assert.doesNotMatch(drawer.drawerBody.textContent, /Role Requirements|modern tooling/);

      describe({ summary, salary: '$90k' });
      assert.match(drawer.drawerBody.textContent, /\$90k/);
    } finally {
      drawer.close();
    }
  });

  test('demo package download refuses honestly instead of shipping a fake .zip', () => {
    const doc = ctx.window.document;
    const studio = ctx.window.JobAgent.resumeStudio;
    const btn = doc.getElementById('btnDownloadPackage');
    assert.ok(btn, 'btnDownloadPackage missing');
    studio.lastResult = null;
    btn.click();
    const toasts = [...doc.querySelectorAll('.app-toast')].map((t) => t.textContent).join(' | ');
    assert.match(toasts, /No live package to download/i, toasts);
    assert.doesNotMatch(toasts, /Downloading tailored package/, toasts);
  });

  test('stale mock wording stays out of the live-loaders sources (Q5)', () => {
    // The mock corpus never existed in this codebase; a 'fallback to mock'
    // claim anywhere (comment or console copy) is the stale wording the
    // audit flagged — including the '[store] stats fallback to mock' warn.
    const read = (rel) => readFileSync(resolve(REPO, 'frontend', rel), 'utf8');
    for (const rel of ['js/store.js', 'js/components/dashboard.js', 'js/app.js']) {
      assert.doesNotMatch(read(rel), /fallback to mock/i,
        `${rel} still claims a mock fallback that never existed`);
    }
  });
});

describe('failure path — API unreachable', () => {
  let ctx;
  before(async () => {
    // Point the page at a port nothing listens on: the exact scenario where
    // dead mock guards used to leave a permanent "Loading…" on screen.
    ctx = await loadDashboard(api.base, { apiBase: 'http://127.0.0.1:9' });
    await waitFor(() => ctx.window.JobAgent?.store?.state?.errors?.stats, { label: 'stats error recorded' });
  }, { timeout: 60000 });

  test('page still boots without uncaught same-origin errors', () => {
    assert.deepEqual(ctx.errors, [], `jsdom errors: ${ctx.errors.join(' | ')}`);
  });

  test('sources grid shows an explicit failure, never a stuck spinner', async () => {
    const grid = await waitFor(() => {
      const el = ctx.window.document.getElementById('sourcesGrid');
      return el && !el.textContent.includes('Loading live stats') ? el : null;
    }, { label: 'sources grid to stop loading' });
    assert.match(grid.textContent, /unavailable|No live sources/i,
      `outage must be stated, got: ${grid.textContent.trim().slice(0, 160)}`);
  });

  test('the store records WHY each section failed', () => {
    // Mutation-tested: swallowing the message (errors.skills = '') still
    // renders a generic "unavailable", so asserting the rendered word alone
    // cannot tell a reported failure from a hidden one.
    const errs = ctx.window.JobAgent.store.state.errors;
    for (const key of ['jobs', 'stats', 'skills']) {
      assert.ok(errs[key] && errs[key].length > 0,
        `errors.${key} is empty — the cause was swallowed, not reported`);
    }
  });

  test('the failure reason reaches the DOM, not just the console', async () => {
    const cloud = await waitFor(() => {
      const el = ctx.window.document.getElementById('topSkillsCloud');
      return el && /unreachable|API/i.test(el.textContent) ? el : null;
    }, { label: 'skill cloud naming the cause' });
    assert.match(cloud.textContent, /unreachable|API \d{3}|API error/i,
      `expected the actual cause on screen, got: ${cloud.textContent.trim().slice(0, 160)}`);
  });

  test('skill cloud states why it is empty', async () => {
    const cloud = await waitFor(() => {
      const el = ctx.window.document.getElementById('topSkillsCloud');
      return el && el.textContent.trim() && !el.textContent.includes('Aggregating') ? el : null;
    }, { label: 'skill cloud terminal state' });
    assert.match(cloud.textContent, /unavailable|No active listings|No tech_stack/i,
      `expected an explanation, got: ${cloud.textContent.trim().slice(0, 160)}`);
    assert.equal(cloud.querySelectorAll('.skill-pill').length, 0, 'must not invent pills');
  });

  test('job desk surfaces the API error instead of silently empty', async () => {
    const container = await waitFor(() => {
      const el = ctx.window.document.getElementById('jobsGridContainer');
      return el && el.textContent.includes('API error') ? el : null;
    }, { label: 'job desk error banner' });
    assert.match(container.textContent, /API error/);
    // And it must not claim a fallback corpus that does not exist.
    assert.ok(!/cached mock data/i.test(container.textContent),
      'must not claim mock data that was never shipped');
  });

  test('the job desk TABLE also states the API error, never a blank tbody (B5)', async () => {
    // The card grid got this banner in the first pass; the table view used
    // to render an empty <tbody> that read as a layout bug.
    const body = await waitFor(() => {
      const el = ctx.window.document.getElementById('jobsTableBody');
      return el && el.textContent.includes('API error') ? el : null;
    }, { label: 'jobs table error row' });
    const stateRow = body.querySelector('tr td.jobs-table-state.is-error');
    assert.ok(stateRow, `expected an .jobs-table-state.is-error row, got: ${body.innerHTML.slice(0, 160)}`);
    assert.match(stateRow.textContent, /API error/);
  });

  test('no fabricated numbers appear anywhere during an outage', () => {
    const body = ctx.window.document.body.textContent;
    assert.ok(!/\b(147|24|1,?247)\b/.test(body),
      'legacy hardcoded demo figures must not reappear when live data is missing');
  });

  test('CV upload falls back to the honest local-only state during an outage', async () => {
    // B4 second half: with the API dead, the upload path (UNREACHABLE) must
    // degrade to the same humble wording as before the endpoint existed —
    // never to a green "Registered" that no server confirmed.
    const doc = ctx.window.document;
    const studio = ctx.window.JobAgent.resumeStudio;
    const file = new ctx.window.File(
      [new Uint8Array(64)], 'cv_backend_offline.pdf', { type: 'application/pdf' },
    );
    await studio.uploadCvFile(file);
    const zone = doc.getElementById('dropzoneActiveFile');
    assert.ok(zone, 'dropzoneActiveFile missing');
    assert.ok(zone.textContent.includes('Selected locally'), zone.textContent);
    assert.doesNotMatch(zone.textContent, /Registered/, zone.textContent);
    const toast = doc.querySelector('.app-toast');
    assert.ok(toast, 'no toast for the offline fallback');
    assert.match(toast.textContent, /nothing was uploaded or parsed/i, toast.textContent);
  });
});


// --- login flow (real API with auth enforced) --------------------------------
//
// Everything above runs against an OPEN api (no users), which is how the suite
// predates login. This block boots a second API with a real user in a throwaway
// store, because the sign-in path is the one flow the dashboard cannot work
// without and it had zero end-to-end coverage: grep for login/auth/cookie/401
// across this file previously returned nothing.

describe('login flow — auth enforced', () => {
  let authed;

  before(async () => { authed = await startApi({ port: 8741, auth: true }); }, { timeout: 60000 });
  after(async () => { await stopApi(authed); });

  test('the login page is reachable with no session', async () => {
    const r = await fetch(`${authed.base}/login.html`);
    assert.equal(r.status, 200);
  });

  test('the dashboard shell is NOT reachable with no session', async () => {
    // Both entry points: the `GET /` gate and the StaticFiles path that used to
    // bypass it by naming the file directly.
    for (const path of ['/', '/index.html']) {
      const r = await fetch(`${authed.base}${path}`, { redirect: 'manual' });
      assert.equal(r.status, 302, `${path} should redirect to the login page`);
      assert.match(r.headers.get('location') || '', /login\.html/);
    }
  });

  test('/api/health is gated but /api/health/live is not', async () => {
    assert.equal((await fetch(`${authed.base}/api/health`)).status, 401);
    assert.equal((await fetch(`${authed.base}/api/health/live`)).status, 200);
  });

  test('a wrong password renders an error and keeps the visitor on the page', async () => {
    const ctx = await loadDashboard(authed.base, { page: 'login.html' });
    const doc = ctx.window.document;
    doc.getElementById('loginUsername').value = authed.credentials.username;
    doc.getElementById('loginPassword').value = 'definitely-not-the-password';
    doc.getElementById('loginForm').dispatchEvent(
      new ctx.window.Event('submit', { bubbles: true, cancelable: true }),
    );

    const err = await waitFor(() => {
      const el = doc.getElementById('loginError');
      return el && el.textContent.trim() ? el : null;
    }, { label: 'login error message' });
    assert.match(err.textContent, /Invalid username or password/i);
    assert.equal(ctx.navigations.length, 0, 'must not navigate away on failure');
    assert.ok(
      ctx.requests.some((u) => u.endsWith('/api/auth/login')),
      'the form must actually POST to /api/auth/login',
    );
    assert.equal(doc.getElementById('loginPassword').value, '', 'password field must be cleared');
    assert.equal(doc.querySelector('button[type="submit"]').disabled, false, 'must re-enable to retry');
    assert.deepEqual(ctx.errors, [], `same-origin script errors: ${ctx.errors.join('; ')}`);
  });

  test('correct credentials set the cookie and navigate to the dashboard', async () => {
    const ctx = await loadDashboard(authed.base, { page: 'login.html' });
    const doc = ctx.window.document;
    doc.getElementById('loginUsername').value = authed.credentials.username;
    doc.getElementById('loginPassword').value = authed.credentials.password;
    doc.getElementById('loginForm').dispatchEvent(
      new ctx.window.Event('submit', { bubbles: true, cancelable: true }),
    );

    await waitFor(() => (ctx.navigations.length ? ctx.navigations : null),
      { label: 'post-login navigation' });
    // The target URL is not observable (jsdom cannot navigate and location is
    // non-configurable), so assert the attempt plus the call that caused it:
    // login.html has exactly one navigation site, `replace('/')` after a 200.
    assert.equal(ctx.navigations.length, 1, 'exactly one navigation on success');
    assert.ok(ctx.requests.some((u) => u.endsWith('/api/auth/login')));
    assert.equal(doc.getElementById('loginError').textContent.trim(), '',
      'no error should be rendered on a successful sign-in');
    assert.deepEqual(ctx.errors, [], `same-origin script errors: ${ctx.errors.join('; ')}`);
  });

  test('the session cookie the page receives is HttpOnly and SameSite=Lax', async () => {
    const cookie = await authed.login();
    assert.match(cookie, /^rja_session=/);
    // Re-fetch through HTTP to inspect the flags the browser would have stored.
    const r = await fetch(`${authed.base}/api/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(authed.credentials),
    });
    const raw = (r.headers.getSetCookie?.() ?? []).join('\n').toLowerCase();
    assert.match(raw, /httponly/);
    assert.match(raw, /samesite=lax/);
    assert.match(raw, /path=\//);
  });

  test('an authenticated dashboard reveals the session chip with the username', async () => {
    const cookie = await authed.login();
    const ctx = await loadDashboard(authed.base, { cookie });

    const chip = await waitFor(() => {
      const el = ctx.window.document.getElementById('sessionChip');
      return el && !el.classList.contains('hidden') ? el : null;
    }, { label: 'session chip' });
    assert.equal(ctx.window.document.getElementById('sessionUsername').textContent,
      authed.credentials.username);
    assert.equal(ctx.window.document.getElementById('sessionInitial').textContent, 'E2');
    assert.ok(chip, 'chip must be revealed for a real session');
  });

  test('sign-out invalidates the session server-side, not just locally', async () => {
    const cookie = await authed.login();

    // The cookie must work before logout...
    assert.equal((await fetch(`${authed.base}/api/health`, { headers: { Cookie: cookie } })).status, 200);

    const ctx = await loadDashboard(authed.base, { cookie });
    await waitFor(() => {
      const el = ctx.window.document.getElementById('sessionChip');
      return el && !el.classList.contains('hidden') ? el : null;
    }, { label: 'session chip before sign-out' });

    ctx.window.document.getElementById('btnSignOut').click();
    await waitFor(() => (ctx.navigations.length ? ctx.navigations : null),
      { label: 'post-signout navigation' });
    assert.ok(
      ctx.requests.some((u) => u.endsWith('/api/auth/logout')),
      'sign-out must call the server, not just drop the cookie locally',
    );

    // ...and must be dead afterwards. This is the assertion that distinguishes a
    // real server-side revocation from clearing a cookie in the browser.
    await waitFor(async () => {
      const r = await fetch(`${authed.base}/api/health`, { headers: { Cookie: cookie } });
      return r.status === 401 ? true : null;
    }, { label: 'session invalidated server-side' });
  });

  test('a mid-action 401 bounces the live page to login instead of failing silently (B3)', async () => {
    // Recovery contract: the session dies while the dashboard is up (expiry,
    // another-device logout) and the FIRST API call afterwards redirects the
    // whole page to login.html. A silent 401 here means every action on screen
    // keeps failing while looking alive.
    const cookie = await authed.login();
    const mctx = await loadDashboard(authed.base, { cookie });
    await waitFor(() => {
      const el = mctx.window.document.getElementById('sessionChip');
      return el && !el.classList.contains('hidden') ? el : null;
    }, { label: 'session chip' });

    // Revoke OUTSIDE the page, exactly as expiry/other-device logout does.
    const kill = await fetch(`${authed.base}/api/auth/logout`, {
      method: 'POST', headers: { Cookie: cookie },
    });
    assert.ok(kill.ok, 'external revocation should succeed');

    // A mid-action call from the page: the harness still carries the (now
    // dead) cookie, so the server answers 401 and api.js must bounce.
    mctx.window.JobAgent.api.getStats().catch(() => {}); // redirect throws by design
    await waitFor(() => (mctx.navigations.length ? mctx.navigations : null),
      { label: 'mid-action 401 redirect' });
    assert.ok(mctx.requests.some((u) => u.includes('/api/stats')),
      'the bounce must have been triggered by a real API call');
  });

  test('an unauthenticated dashboard load is bounced to the login page', async () => {
    const ctx = await loadDashboard(authed.base);  // no cookie
    await waitFor(() => (ctx.navigations.length ? ctx.navigations : null),
      { label: '401 redirect' });
    // api.js sends every 401 to `baseUrl() + '/login.html'` via location.replace.
    assert.ok(ctx.navigations.length >= 1, 'a 401 must bounce the page to the login screen');
    assert.ok(
      ctx.requests.some((u) => u.includes('/api/')),
      'the dashboard must have attempted an authenticated API call first',
    );
  });

  test('the login response reports the role so the UI can gate admin affordances', async () => {
    const r = await fetch(`${authed.base}/api/auth/login`, {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify(authed.credentials),
    });
    const body = await r.json();
    assert.equal(body.authenticated, true);
    assert.equal(body.username, authed.credentials.username);
    assert.equal(body.role, 'admin', 'the first user on a fresh store bootstraps as admin');
  });
});

// ---------------------------------------------------------------------------
// Header layout contract.
//
// The header used to carry a global search region whose wrapper had a fixed
// `width: 420px`, which set the row's intrinsic minimum at ~1350px. The header
// only gets (viewport - the 256px fixed sidebar) of space, so it overflowed
// below roughly a 1610px window, i.e. on nearly every laptop — and since the
// buttons are `white-space: nowrap` and cannot shrink, the last flex item
// (#btnSignOut) was the casualty. The search has since been removed outright
// (the Jobs view has its own filter), leaving a two-region row.
//
// jsdom does no layout, so overflow cannot be asserted directly. What CAN be
// pinned is the contract that makes overflow impossible, which is what a future
// edit would most plausibly break.
// ---------------------------------------------------------------------------
describe('header layout contract', () => {
  const read = (rel) => readFileSync(resolve(REPO, 'frontend', rel), 'utf8');
  const stripComments = (css) => css.replace(/\/\*[\s\S]*?\*\//g, '');

  /** All declaration blocks for a selector, concatenated (media queries included). */
  function declarations(css, selector) {
    const clean = stripComments(css);
    const escaped = selector.replace(/[.*+?^${}()|[\]\\]/g, '\\$&');
    const re = new RegExp(`${escaped}\\s*\\{([^}]*)\\}`, 'g');
    const out = [];
    let m;
    while ((m = re.exec(clean)) !== null) out.push(m[1]);
    return out.join('\n');
  }

  test('.header-right can never be squeezed', () => {
    const d = declarations(read('css/layout.css'), '.header-right');
    assert.match(
      d,
      /flex:\s*0 0 auto/,
      '.header-right holds the session controls and must not shrink; without flex: 0 0 auto the row overflow pushes #btnSignOut off-screen',
    );
  });

  test('.header-left shrinks to an ellipsis rather than widening the row', () => {
    const css = read('css/layout.css');
    assert.match(declarations(css, '.header-left'), /min-width:\s*0/);
    const bc = declarations(css, '.breadcrumb-current');
    assert.match(bc, /text-overflow:\s*ellipsis/);
    assert.match(bc, /overflow:\s*hidden/);
  });

  test('the global search input is not in the header', () => {
    const html = read('index.html');
    const header = html.match(/<header class="app-header">[\s\S]*?<\/header>/);
    assert.ok(header, 'no .app-header in index.html');
    assert.doesNotMatch(
      header[0],
      /globalSearchInput|quick-search/,
      'the header search was removed; re-adding it needs a width contract or #btnSignOut gets pushed off-screen again',
    );
  });

  test('#btnSignOut still has an icon and an accessible name at every tier', () => {
    const html = read('index.html');
    const btn = html.match(/<button[^>]*id="btnSignOut"[\s\S]*?<\/button>/);
    assert.ok(btn, 'no #btnSignOut button in index.html');
    assert.match(btn[0], /<svg/, 'the <=900px tier hides the label and shows the icon only; without an <svg> the button would render empty');
    assert.match(btn[0], /<span>Sign out<\/span>/, 'the visible label must exist at wide tiers');
    assert.match(btn[0], /aria-label="[^"]+"/, 'title= is not a reliable accessible name once the <span> is display:none');
  });

  test('every header button the tiers reduce is still named for assistive tech', () => {
    const html = read('index.html');
    for (const id of ['btnSyncSheets', 'btnScrapeNow', 'btnThemeToggle', 'btnSignOut']) {
      const tag = html.match(new RegExp(`<button[^>]*id="${id}"[^>]*>`));
      assert.ok(tag, `no #${id} in index.html`);
      assert.match(tag[0], /aria-label="[^"]+"/, `#${id} loses its accessible name when a tier hides its label`);
    }
  });

  test('#btnSyncSheets has exactly one wiring owner — js/app.js (B1 guard)', () => {
    // navigation.js once wired a second handler that faked a success toast
    // from its own setTimeout (audit 2026-10-18, B1). Only app.js may
    // subscribe to this button, and only to the real /api/jobs/refresh.
    const nav = read('js/components/navigation.js');
    assert.doesNotMatch(nav, /btnSyncSheets[^\n]*addEventListener/, 'navigation.js must never attach a listener to btnSyncSheets');
    const app = read('js/app.js');
    assert.match(app, /getElementById\('btnSyncSheets'\)/, 'app.js must remain the wiring owner');
    assert.match(app, /refreshJobs/, 'the owner handler must call the live refresh');
  });

  test('#btnSignOut is the last item in .header-right', () => {
    // Documented because it is the reason this button was the one that vanished:
    // overflow ejects the LAST flex item first. Reordering the region changes
    // which control gets sacrificed, so the order is part of the contract.
    const html = read('index.html');
    const region = html.match(/<div class="header-right">([\s\S]*?)<\/header>/);
    assert.ok(region, 'no .header-right region before </header>');
    const ids = [...region[1].matchAll(/id="(btn[A-Za-z]+|sessionChip)"/g)].map((m) => m[1]);
    assert.ok(ids.length >= 4, `expected the full control set, found: ${ids.join(', ')}`);
    assert.equal(ids[ids.length - 1], 'btnSignOut', `order is: ${ids.join(', ')}`);
  });

  test('the responsive ladder is present and descending', () => {
    const css = stripComments(read('css/layout.css'));
    const widths = [...css.matchAll(/@media \(max-width:\s*(\d+)px\)/g)].map((m) => Number(m[1]));
    assert.ok(widths.length >= 4, `expected the graded ladder, found only: ${widths.join(', ')}`);
    for (let i = 1; i < widths.length; i += 1) {
      assert.ok(widths[i] < widths[i - 1], `breakpoints out of order: ${widths.join(', ')}`);
    }
    assert.ok(widths.includes(768), 'the sidebar-hiding 768px breakpoint must survive');
  });

  test('the collapsed sidebar is a scoped mode, never a second layout', () => {
    // The rail rules are keyed off <html data-sidebar="collapsed"> inside the
    // >=769px tier, so a phone drawer can never inherit the icon rail and the
    // expanded column stays the base styling.
    const css = stripComments(read('css/layout.css'));
    const vars = stripComments(read('css/variables.css'));
    assert.match(
      css,
      /\[data-sidebar="collapsed"\]\s+\.app-sidebar\s*\{/,
      'collapsed rail rules must be scoped to [data-sidebar="collapsed"]',
    );
    assert.match(vars, /--sidebar-width:\s*252px/, 'the expanded sidebar width is missing');
    assert.match(vars, /--rail-width:\s*56px/, 'the collapsed rail width is missing');
  });

  test('every local script and stylesheet is cache-stamped', () => {
    // A versioned <link> next to an unversioned <script> is how a new button
    // ships into a page still running the old handler: the markup updates and
    // the click does nothing. Both halves of the bundle must carry ?v=.
    for (const name of ['index.html', 'login.html']) {
      const bare = [...read(name).matchAll(/(?:src|href)="((?:js|css)\/[^"?]+)"/g)].map((m) => m[1]);
      assert.deepEqual(bare, [], `${name} has unversioned assets: ${bare.join(', ')}`);
    }
  });
});
