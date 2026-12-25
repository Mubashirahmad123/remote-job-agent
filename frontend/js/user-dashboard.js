(function () {
  'use strict';
  var profileState = document.getElementById('profileState');
  if (!profileState) return;

  var profilePanel = profileState.closest('.ud-profile-state');
  var jobsProfileState = document.getElementById('jobsProfileState');
  var jobsProfilePanel = jobsProfileState.closest('.ud-profile-state');
  var jobsStatus = document.getElementById('jobsStatus');
  var jobsList = document.getElementById('jobsList');
  var jobForm = document.getElementById('jobForm');
  var jobFormStatus = document.getElementById('jobFormStatus');
  var evaluateButton = document.getElementById('evaluateJobs');
  var runPicker = document.getElementById('runPicker');
  var runsStatus = document.getElementById('runsStatus');
  var matchesList = document.getElementById('matchesList');
  var scrapeProfileState = document.getElementById('scrapeProfileState');
  var scrapeProfilePanel = document.getElementById('scrapeProfilePanel');
  var startScrapeButton = document.getElementById('startScrape');
  var scrapeStatus = document.getElementById('scrapeStatus');
  var scrapeHistory = document.getElementById('scrapeHistory');
  var sidebar = document.getElementById('userSidebar');
  var sidebarBrand = document.getElementById('userSidebarBrand');
  var sidebarScrim = document.getElementById('userSidebarScrim');
  var mobileNavButton = document.getElementById('userMobileNav');
  var viewTitle = document.getElementById('userViewTitle');
  var views = Array.prototype.slice.call(document.querySelectorAll('.ud-view'));
  var navItems = Array.prototype.slice.call(document.querySelectorAll('[data-user-view]'));
  var profile = null;
  var jobs = [];
  var runs = [];
  var selectedRunId = '';
  var scrapeRuns = [];
  var scrapeActive = false;
  var scrapePollTimer = null;
  var selectedScrapeRunId = '';
  var mobileNavOpen = false;
  var viewTitles = {'command-deck': 'Command Deck', 'curated-jobs': 'Curated Jobs', 'scrape-monitor': 'Scrape Monitor', 'resume-studio': 'CV & Resume Studio', 'auto-apply': 'Auto-Apply Cockpit', 'pipeline-tracker': 'Pipeline Tracker'};

  function csrf() {
    var match = document.cookie.match(/(?:^|; )rja_user_csrf=([^;]*)/);
    return match ? decodeURIComponent(match[1]) : '';
  }
  function setStatus(element, message, kind) {
    element.textContent = message;
    element.dataset.kind = kind || 'error';
  }
  function element(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function list(value) {
    return value.split(',').map(function (item) { return item.trim(); }).filter(Boolean);
  }
  function nullable(value) {
    var clean = value.trim();
    return clean || null;
  }
  function redirectIfUnauthorized(response) {
    if (response.status !== 401) return false;
    window.location.replace('/user-login.html');
    return true;
  }
  async function errorMessage(response, fallback) {
    try {
      var body = await response.json();
      return typeof body.detail === 'string' ? body.detail : fallback;
    } catch (_) {
      return fallback;
    }
  }
  function canEvaluate() {
    evaluateButton.disabled = !profile || jobs.length === 0;
  }
  function canStartScrape() {
    startScrapeButton.disabled = !profile || scrapeActive;
  }
  function isMobile() {
    return window.matchMedia && window.matchMedia('(max-width: 768px)').matches;
  }
  function currentSidebarMode() {
    return document.documentElement.getAttribute('data-user-sidebar') === 'collapsed'
      ? 'collapsed'
      : 'expanded';
  }
  function syncSidebarAffordance() {
    if (isMobile()) {
      sidebarBrand.removeAttribute('role');
      sidebarBrand.removeAttribute('tabindex');
      sidebarBrand.removeAttribute('aria-controls');
      sidebarBrand.removeAttribute('aria-expanded');
      sidebarBrand.removeAttribute('aria-label');
      sidebarBrand.removeAttribute('title');
      return;
    }
    sidebarBrand.setAttribute('role', 'button');
    sidebarBrand.setAttribute('tabindex', '0');
    sidebarBrand.setAttribute('aria-controls', 'userSidebar');
    syncSidebarToggle();
  }
  function syncSidebarToggle() {
    if (isMobile()) return;
    var collapsed = currentSidebarMode() === 'collapsed';
    var label = collapsed ? 'Expand sidebar' : 'Collapse sidebar';
    sidebarBrand.setAttribute('aria-expanded', collapsed ? 'false' : 'true');
    sidebarBrand.setAttribute('aria-label', label);
    sidebarBrand.setAttribute('title', label);
  }
  function setSidebarMode(mode) {
    var next = mode === 'collapsed' ? 'collapsed' : 'expanded';
    document.documentElement.setAttribute('data-user-sidebar', next);
    try {
      window.localStorage.setItem('rja-user-sidebar', next);
    } catch (_) {
      // Storage can be disabled; the current page still reflects the choice.
    }
    syncSidebarToggle();
  }
  function toggleSidebar() {
    if (isMobile()) return;
    setSidebarMode(currentSidebarMode() === 'collapsed' ? 'expanded' : 'collapsed');
  }
  function closeMobileNav() {
    if (!mobileNavOpen) return;
    mobileNavOpen = false;
    sidebar.classList.remove('is-open');
    sidebarScrim.classList.remove('is-open');
    document.body.classList.remove('ud-nav-open');
    mobileNavButton.setAttribute('aria-expanded', 'false');
    mobileNavButton.setAttribute('aria-label', 'Open navigation menu');
    if (isMobile()) mobileNavButton.focus();
  }
  function openMobileNav() {
    mobileNavOpen = true;
    sidebar.classList.add('is-open');
    sidebarScrim.classList.add('is-open');
    document.body.classList.add('ud-nav-open');
    mobileNavButton.setAttribute('aria-expanded', 'true');
    mobileNavButton.setAttribute('aria-label', 'Close navigation menu');
    var firstItem = sidebar.querySelector('[data-user-view]:not(:disabled)');
    if (firstItem) firstItem.focus();
  }
  function switchView(viewId) {
    if (!viewTitles[viewId]) return;
    views.forEach(function (view) { view.hidden = view.id !== viewId; });
    navItems.forEach(function (item) {
      if (item.dataset.userView === viewId) item.setAttribute('aria-current', 'page');
      else item.removeAttribute('aria-current');
    });
    viewTitle.textContent = viewTitles[viewId];
    if (window.history && window.history.replaceState) {
      window.history.replaceState(null, '', '#' + viewId);
    }
    if (document.scrollingElement) document.scrollingElement.scrollTop = 0;
    document.dispatchEvent(new window.CustomEvent('user-view', {detail: viewId}));
    closeMobileNav();
  }
  function formatDate(value) {
    if (!value) return 'Date unavailable';
    var date = new Date(value);
    return Number.isNaN(date.getTime()) ? 'Date unavailable' : date.toLocaleDateString();
  }
  // Whole calendar days since a timestamp, or null when it is missing or unreadable.
  function daysSince(value) {
    var then = new Date(value || NaN);
    if (Number.isNaN(then.getTime())) return null;
    return Math.max(0, Math.round((new Date().setHours(0, 0, 0, 0) - then.setHours(0, 0, 0, 0)) / 864e5));
  }
  function openNote(job) {
    var notes = [];
    var checked = daysSince(job.open_checked_at);
    var seen = daysSince(job.observed_at);
    if (job.open_state === 'closed') notes.push('No longer listed');
    if (job.open_state === 'open' && checked !== null) {
      notes.push('Open, checked ' + (checked === 0 ? 'today' : checked === 1 ? 'yesterday' : checked + ' days ago'));
    }
    if (seen > 30) notes.push('First seen ' + seen + ' days ago');
    return notes.join(' · ');
  }
  function updateProfileState() {
    profilePanel.dataset.state = profile ? 'ready' : 'missing';
    jobsProfilePanel.dataset.state = profile ? 'ready' : 'missing';
    if (profile) {
      var readyMessage = 'Version ' + profile.version + ' is ready. Saving a new version will not change existing evaluations.';
      profileState.textContent = readyMessage;
      jobsProfileState.textContent = readyMessage;
      scrapeProfilePanel.dataset.state = 'ready';
      scrapeProfileState.textContent = 'Version ' + profile.version + ' will be used for this run.';
      canStartScrape();
      document.getElementById('summaryNextStep').textContent = jobs.length
        ? 'Evaluate your saved jobs against profile version ' + profile.version + '.'
        : 'Add a posting you find, then evaluate it against profile version ' + profile.version + '.';
      return;
    }
    var missingMessage = 'Set up a search profile before evaluating jobs. Your saved postings remain here.';
    profileState.textContent = missingMessage;
    jobsProfileState.textContent = missingMessage;
    scrapeProfilePanel.dataset.state = 'missing';
    scrapeProfileState.textContent = 'Create a search profile before starting a scrape.';
    canStartScrape();
    document.getElementById('summaryNextStep').textContent = 'Create your search profile, then add postings you want to review.';
  }
  function renderJobs() {
    document.getElementById('summaryJobs').textContent = String(jobs.length);
    document.getElementById('jobsNavCount').textContent = String(jobs.length);
    jobsList.replaceChildren();
    if (!jobs.length) {
      setStatus(jobsStatus, 'No saved jobs yet. Add a posting you found to start your ledger.', 'info');
      canEvaluate();
      return;
    }
    setStatus(jobsStatus, jobs.length + (jobs.length === 1 ? ' saved posting.' : ' saved postings.'), 'success');
    jobs.forEach(function (job) {
      var row = element('article', 'ud-job-row');
      var titleBlock = element('div', 'ud-job-title');
      var title = element('strong');
      if (job.url && /^https?:\/\//i.test(job.url)) {
        var link = element('a', '', job.title);
        link.href = job.url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        title.appendChild(link);
      } else {
        title.textContent = job.title;
      }
      titleBlock.appendChild(title);
      var note = openNote(job);
      if (note) titleBlock.appendChild(element('span', 'ud-job-company ud-job-check', note));
      row.appendChild(titleBlock);
      row.appendChild(element('span', 'ud-job-company', job.company));
      var observed = element('time', 'ud-job-observed', 'Saved ' + formatDate(job.observed_at));
      if (job.observed_at) observed.dateTime = job.observed_at;
      row.appendChild(observed);
      if (job.description) {
        var description = element('p', 'ud-job-description', job.description);
        row.appendChild(description);
      }
      jobsList.appendChild(row);
    });
    canEvaluate();
  }
  function renderRuns() {
    document.getElementById('summaryRuns').textContent = String(runs.length);
    var latestRun = runs[0];
    document.getElementById('summaryLatestRun').textContent = latestRun
      ? 'Latest evaluation: ' + latestRun.status + ' on ' + formatDate(latestRun.created_at) + '.'
      : 'No evaluations yet.';
    runPicker.replaceChildren();
    if (!runs.length) {
      var emptyOption = element('option', '', 'No evaluations yet');
      emptyOption.value = '';
      runPicker.appendChild(emptyOption);
      runPicker.disabled = true;
      setStatus(runsStatus, 'Evaluate your saved jobs to create an evidence-backed run.', 'info');
      matchesList.replaceChildren();
      return;
    }
    runs.forEach(function (run) {
      var option = element('option', '', formatDate(run.created_at) + ' · ' + run.status);
      option.value = run.id;
      runPicker.appendChild(option);
    });
    runPicker.disabled = false;
    if (!runs.some(function (run) { return run.id === selectedRunId; })) {
      selectedRunId = runs[0].id;
    }
    runPicker.value = selectedRunId;
    loadMatches(selectedRunId);
  }
  function appendEvidenceList(container, title, values) {
    var section = element('section');
    section.appendChild(element('h3', '', title));
    if (!values || !values.length) {
      section.appendChild(element('p', 'ud-empty', 'No evidence recorded.'));
      container.appendChild(section);
      return;
    }
    var listNode = element('ul');
    values.forEach(function (value) {
      listNode.appendChild(element('li', '', value));
    });
    section.appendChild(listNode);
    container.appendChild(section);
  }
  function renderMatches(matches) {
    matchesList.replaceChildren();
    if (!matches.length) {
      matchesList.appendChild(element('p', 'ud-empty', 'This run has no result evidence.'));
      return;
    }
    matches.forEach(function (match) {
      var details = element('details', 'ud-match');
      var summary = element('summary');
      var identity = element('span', 'ud-match-title', match.job_title || 'Untitled job');
      identity.appendChild(element('span', 'ud-match-company', match.company || 'Company not listed'));
      var gap = match.skill_gap || {};
      [['You have: ', gap.matched], ['Not in your profile: ', gap.missing]].forEach(function (line) {
        if (line[1] && line[1].length) {
          identity.appendChild(element('span', 'ud-match-company', line[0] + line[1].join(', ')));
        }
      });
      summary.appendChild(identity);
      var outcome = element('span', 'ud-badge', match.eligibility || 'unknown');
      outcome.dataset.outcome = match.eligibility || 'unknown';
      summary.appendChild(outcome);
      summary.appendChild(element('span', 'ud-score', match.fit_score + ' fit'));
      details.appendChild(summary);
      var evidence = element('div', 'ud-evidence');
      appendEvidenceList(evidence, 'Eligibility evidence', match.eligibility_reasons);
      appendEvidenceList(evidence, 'Fit evidence', match.fit_reasons);
      details.appendChild(evidence);
      matchesList.appendChild(details);
    });
  }
  async function loadMatches(runId) {
    if (!runId) return;
    setStatus(runsStatus, 'Loading evaluation evidence…', 'info');
    try {
      var response = await fetch('/api/user/v1/runs/' + encodeURIComponent(runId) + '/matches', {credentials: 'same-origin'});
      if (redirectIfUnauthorized(response)) return;
      if (!response.ok) {
        setStatus(runsStatus, await errorMessage(response, 'Evaluation evidence could not be loaded.'), 'error');
        matchesList.replaceChildren();
        return;
      }
      var data = (await response.json()).data;
      renderMatches(Array.isArray(data) ? data : []);
      setStatus(runsStatus, 'Showing evidence from this saved evaluation.', 'success');
    } catch (_) {
      setStatus(runsStatus, 'Cannot reach the server to load evaluation evidence.', 'error');
      matchesList.replaceChildren();
    }
  }
  async function loadProfile() {
    try {
      var response = await fetch('/api/user/v1/profile', {credentials: 'same-origin'});
      if (redirectIfUnauthorized(response)) return;
      if (!response.ok) {
        var message = await errorMessage(response, 'Your search profile could not be checked.');
        setStatus(profileState, message, 'error');
        setStatus(jobsProfileState, message, 'error');
        setStatus(scrapeProfileState, message, 'error');
        scrapeProfilePanel.dataset.state = 'missing';
        document.getElementById('summaryNextStep').textContent = 'Your profile could not be checked. Retry by refreshing this page.';
        return;
      }
      profile = (await response.json()).data;
      updateProfileState();
      canEvaluate();
    } catch (_) {
      var message = 'Cannot reach the server to check your search profile.';
      setStatus(profileState, message, 'error');
      setStatus(jobsProfileState, message, 'error');
      setStatus(scrapeProfileState, message, 'error');
      document.getElementById('summaryNextStep').textContent = message;
    }
  }
  async function loadJobs() {
    setStatus(jobsStatus, 'Loading saved jobs…', 'info');
    try {
      var response = await fetch('/api/user/v1/jobs', {credentials: 'same-origin'});
      if (redirectIfUnauthorized(response)) return;
      if (!response.ok) {
        setStatus(jobsStatus, await errorMessage(response, 'Saved jobs could not be loaded.'), 'error');
        document.getElementById('summaryJobs').textContent = '—';
        document.getElementById('jobsNavCount').textContent = '—';
        return;
      }
      var data = (await response.json()).data;
      jobs = Array.isArray(data) ? data : [];
      renderJobs();
      if (profile !== null) updateProfileState();
    } catch (_) {
      setStatus(jobsStatus, 'Cannot reach the server to load saved jobs.', 'error');
      document.getElementById('summaryJobs').textContent = '—';
      document.getElementById('jobsNavCount').textContent = '—';
    }
  }
  async function loadRuns() {
    try {
      var response = await fetch('/api/user/v1/runs', {credentials: 'same-origin'});
      if (redirectIfUnauthorized(response)) return;
      if (!response.ok) {
        setStatus(runsStatus, await errorMessage(response, 'Evaluations could not be loaded.'), 'error');
        document.getElementById('summaryRuns').textContent = '—';
        document.getElementById('summaryLatestRun').textContent = 'Evaluation history is unavailable.';
        return;
      }
      var data = (await response.json()).data;
      runs = Array.isArray(data) ? data.slice() : [];
      runs.sort(function (left, right) {
        return new Date(right.created_at).getTime() - new Date(left.created_at).getTime();
      });
      renderRuns();
    } catch (_) {
      setStatus(runsStatus, 'Cannot reach the server to load evaluations.', 'error');
      document.getElementById('summaryRuns').textContent = '—';
      document.getElementById('summaryLatestRun').textContent = 'Evaluation history is unavailable.';
    }
  }
  function scrapeStatusLabel(status) {
    var labels = {
      pending: 'Waiting to start',
      running: 'Running',
      completed: 'Completed',
      partial: 'Partially completed',
      failed: 'Failed',
      empty: 'No matching postings'
    };
    return labels[status] || 'Status unavailable';
  }
  function scrapeErrorLabel(code) {
    var labels = {
      source_unavailable: 'The board could not be reached.',
      invalid_source_response: 'The board returned an unexpected response.',
      custom_domain: 'This company uses its own web address for jobs, which we cannot search.',
      response_too_large: 'The board response exceeded the size limit.',
      profile_roles_missing: 'Add target roles to your profile.',
      time_limit: 'Skipped because this run took too long.',
      run_interrupted: 'The server stopped during this run. Start another.',
      all_sources_failed: 'No supported board completed this run.',
      scrape_run_failed: 'The run could not be completed.'
    };
    return labels[code] || 'This source did not complete.';
  }
  function sourceLabel(source) {
    return source === 'remoteok' ? 'RemoteOK' : source === 'remotive' ? 'Remotive' : source;
  }
  function renderScrapeDetail(run) {
    var status = document.getElementById('scrapeMonitorStatus');
    var runMeta = document.getElementById('scrapeRunMeta');
    var progress = document.getElementById('scrapeMonitorProgress');
    var progressTrack = progress.parentElement;
    var summary = document.getElementById('scrapeMonitorSummary');
    var boards = document.getElementById('scrapeMonitorBoards');
    var events = document.getElementById('scrapeMonitorEvents');
    var state = run ? run.status : 'idle';
    var sources = run && Array.isArray(run.source_results) ? run.source_results : [];
    var finished = sources.filter(function (source) {
      return ['completed', 'empty', 'failed'].indexOf(source.status) !== -1;
    }).length;
    var running = sources.some(function (source) { return source.status === 'running'; });
    var percent = state === 'completed' || state === 'partial' || state === 'failed'
      ? 100
      : sources.length ? Math.round(((finished + (running ? 0.5 : 0)) / sources.length) * 100) : 0;
    var statusText = !run ? 'Ready' : state === 'completed' ? 'Complete'
      : state === 'partial' ? 'Complete with source failures'
        : state === 'failed' ? 'Failed'
          : state === 'running' ? 'Scanning boards' : 'Queued';
    status.textContent = statusText;
    status.dataset.status = state;
    runMeta.textContent = run ? state + ' · ' + run.id : 'Waiting for a scrape';
    progress.style.transform = 'scaleX(' + (percent / 100) + ')';
    progressTrack.setAttribute('aria-valuenow', String(percent));
    summary.replaceChildren();
    boards.replaceChildren();
    events.replaceChildren();

    if (run) {
      [
        ['Fetched', run.fetched_jobs],
        ['Saved', run.saved_jobs],
        ['Boards', finished + '/' + sources.length],
        ['Failures', sources.filter(function (source) { return source.status === 'failed'; }).length]
      ].forEach(function (stat) {
        var item = element('div', 'ud-scrape-stat');
        item.appendChild(element('span', '', stat[0]));
        item.appendChild(element('strong', '', String(stat[1])));
        summary.appendChild(item);
      });
    }

    if (!sources.length) {
      boards.appendChild(element('p', 'ud-scrape-empty', 'Board diagnostics will appear as the run progresses.'));
    } else {
      sources.forEach(function (source) {
        var row = element('div', 'ud-scrape-board-row');
        row.dataset.status = source.status;
        row.appendChild(element('span', 'ud-scrape-board-dot'));
        row.appendChild(element('strong', '', sourceLabel(source.source)));
        row.appendChild(element('span', '', scrapeStatusLabel(source.status)));
        row.appendChild(element('b', '', String(source.fetched_jobs || 0)));
        if (source.status === 'failed') {
          row.title = scrapeErrorLabel(source.error_code);
          row.setAttribute('aria-label', sourceLabel(source.source) + ': ' + scrapeErrorLabel(source.error_code));
        }
        boards.appendChild(row);
      });
    }

    var runEvents = run && Array.isArray(run.events) ? run.events : [];
    if (!runEvents.length) {
      events.appendChild(element('p', 'ud-scrape-empty', 'Waiting for structured scraper events…'));
    } else {
      runEvents.forEach(function (entry) {
        var line = element('div', 'ud-scrape-event');
        line.dataset.level = entry.level || 'info';
        var date = new Date(entry.timestamp);
        line.appendChild(element('time', '', Number.isNaN(date.getTime())
          ? '--:--:--'
          : date.toLocaleTimeString([], {hour12: false})));
        line.appendChild(element('span', 'ud-scrape-event-prefix',
          entry.source ? '[' + sourceLabel(entry.source) + ']' : '[RUN]'));
        line.appendChild(element('span', '', entry.message || ''));
        events.appendChild(line);
      });
      events.scrollTop = events.scrollHeight;
    }
  }
  function renderScrapeRuns() {
    scrapeHistory.replaceChildren();
    if (!scrapeRuns.length) {
      setStatus(scrapeStatus, 'No scrape runs yet. Start one to search the supported public boards.', 'info');
      renderScrapeDetail(null);
      return;
    }
    setStatus(scrapeStatus, scrapeRuns.length + (scrapeRuns.length === 1 ? ' run recorded.' : ' runs recorded.'), 'success');
    scrapeRuns.forEach(function (run) {
      var button = element('button', 'ud-scrape-history-item');
      button.type = 'button';
      button.dataset.runId = run.id;
      button.setAttribute('aria-pressed', run.id === selectedScrapeRunId ? 'true' : 'false');
      if (run.id === selectedScrapeRunId) button.classList.add('is-active');
      var identity = element('span');
      identity.appendChild(element('strong', '', scrapeStatusLabel(run.status)));
      identity.appendChild(element('small', '', formatDate(run.created_at)));
      button.appendChild(identity);
      button.appendChild(element('span', 'ud-scrape-history-count', String(run.saved_jobs || 0) + ' jobs'));
      scrapeHistory.appendChild(button);
    });
    var selectedRun = scrapeRuns.find(function (run) { return run.id === selectedScrapeRunId; });
    if (!selectedRun) {
      selectedRun = scrapeRuns[0];
      selectedScrapeRunId = selectedRun.id;
    }
    renderScrapeDetail(selectedRun);
  }
  function scheduleScrapePoll() {
    if (scrapePollTimer !== null) window.clearTimeout(scrapePollTimer);
    scrapePollTimer = window.setTimeout(function () {
      scrapePollTimer = null;
      loadScrapes();
    }, 2000);
  }
  async function loadScrapes() {
    var wasActive = scrapeActive;
    try {
      var response = await fetch('/api/user/v1/scrapes?limit=20', {credentials: 'same-origin'});
      if (redirectIfUnauthorized(response)) return;
      if (!response.ok) {
        setStatus(scrapeStatus, await errorMessage(response, 'Scrape history could not be loaded.'), 'error');
        return;
      }
      var data = (await response.json()).data;
      scrapeRuns = Array.isArray(data) ? data : [];
      if (!scrapeRuns.some(function (run) { return run.id === selectedScrapeRunId; })) {
        selectedScrapeRunId = '';
      }
      scrapeActive = scrapeRuns.some(function (run) {
        return run.status === 'pending' || run.status === 'running';
      });
      if (scrapeActive && !selectedScrapeRunId) {
        selectedScrapeRunId = scrapeRuns.find(function (run) {
          return run.status === 'pending' || run.status === 'running';
        }).id;
      }
      renderScrapeRuns();
      canStartScrape();
      if (scrapeActive) {
        setStatus(scrapeStatus, 'A scrape is running. This page checks for updates automatically.', 'info');
        scheduleScrapePoll();
      } else {
        if (scrapePollTimer !== null) window.clearTimeout(scrapePollTimer);
        scrapePollTimer = null;
        if (wasActive) {
          await Promise.all([loadJobs(), loadRuns()]);
        }
      }
    } catch (_) {
      setStatus(scrapeStatus, 'Cannot reach the server to load scrape history.', 'error');
      if (scrapeActive) scheduleScrapePoll();
    }
  }
  renderScrapeDetail(null);
  function jobFacts() {
    var form = jobForm.elements;
    var remoteCountries = list(form.remoteCountries.value);
    return {
      is_remote: form.isRemote.value === '' ? null : form.isRemote.value === 'true',
      work_country: nullable(form.workCountry.value),
      remote_work_countries: remoteCountries.length ? remoteCountries : null,
      sponsorship_available: form.sponsorshipAvailable.value === '' ? null : form.sponsorshipAvailable.value === 'true',
      seniority: nullable(form.seniority.value),
      skills: list(form.skills.value),
      industry: nullable(form.industry.value),
      timezone: nullable(form.timezone.value)
    };
  }
  jobForm.addEventListener('submit', async function (event) {
    event.preventDefault();
    if (!jobForm.reportValidity()) return;
    var csrfToken = csrf();
    if (!csrfToken) {
      setStatus(jobFormStatus, 'Your session security token is missing. Sign in again before saving.', 'error');
      return;
    }
    var submitButton = jobForm.querySelector('button[type="submit"]');
    submitButton.disabled = true;
    setStatus(jobFormStatus, 'Saving this posting to your workspace…', 'info');
    try {
      var response = await fetch('/api/user/v1/jobs', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken},
        body: JSON.stringify({
          title: jobForm.elements.title.value.trim(),
          company: jobForm.elements.company.value.trim(),
          url: nullable(jobForm.elements.url.value),
          description: nullable(jobForm.elements.description.value),
          facts: jobFacts()
        })
      });
      if (redirectIfUnauthorized(response)) return;
      if (!response.ok) {
        setStatus(jobFormStatus, await errorMessage(response, 'This posting was not saved. Check the fields and try again.'), 'error');
        return;
      }
      jobForm.reset();
      setStatus(jobFormStatus, 'Job saved to your workspace.', 'success');
      await loadJobs();
    } catch (_) {
      setStatus(jobFormStatus, 'Cannot reach the server. This posting was not saved.', 'error');
    } finally {
      submitButton.disabled = false;
    }
  });
  evaluateButton.addEventListener('click', async function () {
    if (!profile || !jobs.length) return;
    var csrfToken = csrf();
    if (!csrfToken) {
      setStatus(runsStatus, 'Your session security token is missing. Sign in again before evaluating.', 'error');
      return;
    }
    evaluateButton.disabled = true;
    setStatus(runsStatus, 'Evaluating your saved postings against profile version ' + profile.version + '…', 'info');
    try {
      var response = await fetch('/api/user/v1/runs/evaluate', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrfToken},
        body: JSON.stringify({})
      });
      if (redirectIfUnauthorized(response)) return;
      if (!response.ok) {
        setStatus(runsStatus, await errorMessage(response, 'The evaluation did not complete.'), 'error');
        return;
      }
      var run = (await response.json()).data;
      selectedRunId = run.id;
      setStatus(runsStatus, 'Evaluation complete. Loading its evidence…', 'success');
      await loadRuns();
      if (selectedRunId) await loadMatches(selectedRunId);
    } catch (_) {
      setStatus(runsStatus, 'Cannot reach the server. The evaluation could not be confirmed.', 'error');
    } finally {
      canEvaluate();
    }
  });
  startScrapeButton.addEventListener('click', async function () {
    if (!profile || scrapeActive) return;
    var csrfToken = csrf();
    if (!csrfToken) {
      setStatus(scrapeStatus, 'Your session security token is missing. Sign in again before starting a scrape.', 'error');
      return;
    }
    startScrapeButton.disabled = true;
    setStatus(scrapeStatus, 'Starting a manual search with your saved profile…', 'info');
    try {
      var response = await fetch('/api/user/v1/scrapes', {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'X-CSRF-Token': csrfToken}
      });
      if (redirectIfUnauthorized(response)) return;
      if (!response.ok) {
        setStatus(scrapeStatus, await errorMessage(response, 'The scrape could not be started.'), 'error');
        await loadScrapes();
        return;
      }
      var startedRun = await response.json();
      selectedScrapeRunId = startedRun.id;
      scrapeActive = true;
      await loadScrapes();
    } catch (_) {
      setStatus(scrapeStatus, 'Cannot reach the server. The scrape could not be confirmed.', 'error');
    } finally {
      canStartScrape();
    }
  });
  runPicker.addEventListener('change', function () {
    selectedRunId = runPicker.value;
    loadMatches(selectedRunId);
  });
  scrapeHistory.addEventListener('click', function (event) {
    var button = event.target.closest('[data-run-id]');
    if (!button) return;
    selectedScrapeRunId = button.dataset.runId;
    renderScrapeRuns();
  });

  navItems.forEach(function (item) {
    item.addEventListener('click', function () {
      switchView(item.dataset.userView);
    });
  });
  document.querySelectorAll('[data-open-user-view]').forEach(function (button) {
    button.addEventListener('click', function () {
      switchView(button.dataset.openUserView);
    });
  });
  sidebarBrand.addEventListener('click', toggleSidebar);
  sidebarBrand.addEventListener('keydown', function (event) {
    if (isMobile()) return;
    if (event.key !== 'Enter' && event.key !== ' ') return;
    event.preventDefault();
    toggleSidebar();
  });
  sidebar.addEventListener('click', function (event) {
    if (event.target.closest('.ud-brand, .ud-nav-link, button, a, input, select, textarea')) return;
    toggleSidebar();
  });
  mobileNavButton.addEventListener('click', function () {
    if (mobileNavOpen) closeMobileNav();
    else openMobileNav();
  });
  sidebarScrim.addEventListener('click', closeMobileNav);
  sidebar.querySelectorAll('a').forEach(function (link) {
    link.addEventListener('click', closeMobileNav);
  });
  window.addEventListener('keydown', function (event) {
    if (event.key === 'Escape') closeMobileNav();
  });
  try {
    if (window.localStorage.getItem('rja-user-sidebar') === 'collapsed') {
      document.documentElement.setAttribute('data-user-sidebar', 'collapsed');
    }
  } catch (_) {
    // The expanded sidebar is the default when persistent storage is blocked.
  }
  syncSidebarAffordance();
  if (window.matchMedia) {
    var desktop = window.matchMedia('(min-width: 769px)');
    var onViewportChange = function (event) {
      if (event.matches) closeMobileNav();
      syncSidebarAffordance();
    };
    if (desktop.addEventListener) desktop.addEventListener('change', onViewportChange);
    else if (desktop.addListener) desktop.addListener(onViewportChange);
  }
  var initialView = window.location.hash.slice(1);
  if (viewTitles[initialView]) switchView(initialView);
  Promise.all([loadProfile(), loadJobs(), loadRuns(), loadScrapes()]);
}());
