/** CV studio, Auto-Apply and tracker for the user dashboard. Uses only /api/user/v1/*. */
(function () {
  'use strict';
  var byId = function (id) { return document.getElementById(id); };
  if (!byId('auto-apply')) return;
  var API = '/api/user/v1';
  var STAGES = [['saved', 'Saved'], ['applied', 'Applied'], ['interview', 'Interview'], ['offer', 'Offer'], ['rejected', 'Rejected'], ['withdrawn', 'Withdrawn']];
  var MISSING = {first_name: 'first name', last_name: 'last name', email: 'email', phone: 'phone', active_cv: 'an active CV'};
  var REASONS = {
    questions: 'Answer the questions below to continue.',
    captcha: 'The site showed a CAPTCHA. Open the job and apply there.',
    manual_site: 'This site cannot be automated. Open the job and apply there.',
    setup_incomplete: 'Your details or active CV are missing. Complete the settings, then try again.',
    cv_field_not_found: 'No place to attach a CV was found. Open the job and apply there.',
    cv_not_accepted: 'The form did not accept your CV file.',
    value_not_kept: 'The form changed one of your answers. Open the job and apply there.',
    unreadable_question: 'The form has a question that could not be read. Open the job and apply there.',
    submit_not_found: 'The submit button could not be used. Open the job and apply there.',
    job_closed: 'This job is closed.',
    site_error: 'The job site returned an error.',
    form_not_found: 'No application form was found.',
    cancelled: 'Stopped before anything was sent.',
    skipped: 'You skipped this job. It will not be sent.',
    cv_deleted: 'Not sent: the CV you approved was deleted. Check the CV shown now, then approve again.',
    match_changed: 'Not sent: this job no longer matches your profile or settings. Skip it, or evaluate it again.',
    already_applied: 'You marked this job as applied, so nothing was sent.',
    unsafe_url: 'This link is not safe to open.'
  };
  var LETTERS = {
    letter_unsupported: 'The AI cover letter was not used because it states something your CV does not show, or it could not be checked. See the draft in CV & Resume Studio.',
    letter_key: 'No AI cover letter was written because your AI key is missing, was rejected or needs credit. Check it in Settings.',
    letter_quota: 'No AI cover letter was written because your AI provider quota is used up.',
    letter_failed: 'No AI cover letter was written because your AI provider did not return a usable one.'
  };
  var DETAILS = {first_name: 'First name', last_name: 'Last name', full_name: 'Full name', email: 'Email', phone: 'Phone', location: 'City', country: 'Country', linkedin: 'LinkedIn', github: 'GitHub', website: 'Website'};
  var LABELS = {awaiting_review: 'Needs your review', queued: 'Waiting', running: 'Filling the form', submitting: 'Sending', submitted: 'Sent', needs_user: 'Needs you', failed: 'Not sent', unconfirmed: 'Not confirmed', cancelled: 'Cancelled'};
  var jobs = [];
  var settings = null;
  var pollTimer = null;
  var attemptsKey = '';
  var answersKey = '{}';

  function csrf() {
    var match = document.cookie.match(/(?:^|; )rja_user_csrf=([^;]*)/);
    return match ? decodeURIComponent(match[1]) : '';
  }
  function say(node, message, kind) {
    node.textContent = message;
    node.dataset.kind = kind || 'error';
  }
  function make(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }
  function button(text, label, action, tone) {
    var node = make('button', 'ud-text-button', text);
    node.type = 'button';
    node.setAttribute('aria-label', label);
    if (tone) node.dataset.tone = tone;
    node.addEventListener('click', action);
    return node;
  }
  /** Returns the response body, or throws an Error whose message can be shown. */
  async function call(path, method, body, raw, asFile) {
    var options = {method: method || 'GET', credentials: 'same-origin', headers: {}};
    if (method) options.headers['X-CSRF-Token'] = csrf();
    if (raw) options.body = raw;
    else if (body !== undefined) {
      options.headers['Content-Type'] = 'application/json';
      options.body = JSON.stringify(body);
    }
    var response;
    try {
      response = await fetch(API + path, options);
    } catch (_) {
      throw new Error('Cannot reach the server. Try again.');
    }
    if (response.status === 401) {
      window.location.replace('/user-login.html');
      throw new Error('Sign in again.');
    }
    if (response.status === 204) return null;
    if (asFile && response.ok) return response;
    var data = null;
    try { data = await response.json(); } catch (_) { /* handled below */ }
    if (response.ok) return data;
    var detail = data && data.detail;
    if (Array.isArray(detail) && detail[0]) detail = String(detail[0].msg || '').replace(/^Value error, /, '');
    throw new Error(typeof detail === 'string' && detail ? detail : 'That did not work. Try again.');
  }
  /** Runs one action with its button disabled and any failure shown in `status`. */
  async function during(control, status, message, action) {
    control.disabled = true;
    if (message) say(status, message, 'info');
    try {
      await action();
    } catch (error) {
      say(status, error.message);
    } finally {
      control.disabled = false;
    }
  }
  function onSubmit(form, status, message, action) {
    form.addEventListener('submit', function (event) {
      event.preventDefault();
      if (!form.reportValidity()) return;
      during(form.querySelector('[type="submit"]'), status, message, action);
    });
  }
  function fillSelect(select, items, empty) {
    var previous = select.value;
    select.replaceChildren();
    if (!items.length) items = [['', empty]];
    items.forEach(function (item) {
      var option = make('option', '', item[1]);
      option.value = item[0];
      select.appendChild(option);
    });
    if (items.some(function (item) { return item[0] === previous; })) select.value = previous;
    select.disabled = items[0][0] === '';
    select.form.querySelector('[type="submit"]').disabled = select.disabled;
  }
  function jobName(job) { return job.title + ' at ' + job.company; }
  function heading(item) {
    var main = make('div', 'ud-row-main');
    var title = make('strong');
    if (item.url && /^https?:\/\//i.test(item.url)) {
      var link = make('a', '', jobName(item));
      link.href = item.url;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      title.appendChild(link);
    } else title.textContent = jobName(item);
    main.appendChild(title);
    return main;
  }

  // ---- CV studio
  async function loadCvs() {
    var status = byId('cvStatus');
    try {
      var body = await call('/cv');
      var cvs = Array.isArray(body) ? body : body.data;
      var active = cvs.find(function (cv) { return cv.is_active; });
      byId('summaryCv').textContent = active ? active.filename : 'None yet';
      var rows = byId('cvList');
      rows.replaceChildren();
      cvs.forEach(function (cv) { rows.appendChild(cvRow(cv, status)); });
      say(status, cvs.length ? '' : 'No CV yet. Upload one to write drafts and apply.', 'info');
    } catch (error) {
      byId('summaryCv').textContent = 'Unavailable';
      say(status, error.message);
    }
  }
  function cvRow(cv, status) {
    var row = make('li', 'ud-row');
    var main = make('div', 'ud-row-main');
    main.appendChild(make('strong', '', cv.filename));
    row.appendChild(main);
    var actions = make('div', 'ud-row-actions');
    if (cv.is_active) {
      var badge = make('span', 'ud-badge', 'Active');
      badge.dataset.outcome = 'pass';
      actions.appendChild(badge);
    } else {
      actions.appendChild(button('Use this CV', 'Use ' + cv.filename, function (event) {
        during(event.currentTarget, status, '', async function () {
          await call('/cv/' + encodeURIComponent(cv.id) + '/active', 'PUT');
          await loadCvs();
          loadApply();
        });
      }));
    }
    actions.appendChild(button('Delete', 'Delete ' + cv.filename, function (event) {
      if (!window.confirm('Delete ' + cv.filename + '? This cannot be undone.')) return;
      during(event.currentTarget, status, '', async function () {
        await call('/cv/' + encodeURIComponent(cv.id), 'DELETE');
        await loadCvs();
        loadApply();
      });
    }, 'danger'));
    row.appendChild(actions);
    return row;
  }
  onSubmit(byId('cvForm'), byId('cvStatus'), 'Uploading and reading your CV…', async function () {
    var file = byId('cvFile').files[0];
    await call('/cv/upload?filename=' + encodeURIComponent(file.name), 'POST', undefined, file);
    byId('cvForm').reset();
    await loadCvs();
    loadApply();
  });

  function downloadButton(draft, format, text) {
    return button(text, text + ': ' + draft.title, function (event) {
      during(event.currentTarget, byId('draftStatus'), 'Preparing your file…', async function () {
        var response = await call('/materials/' + encodeURIComponent(draft.id) + '/download?format=' + format, undefined, undefined, undefined, true);
        var name = /filename="([^"]+)"/.exec(response.headers.get('Content-Disposition') || '');
        var link = make('a');
        link.href = window.URL.createObjectURL(await response.blob());
        link.download = name ? name[1] : 'draft.' + format;
        link.click();
        window.setTimeout(function () { window.URL.revokeObjectURL(link.href); }, 60000);
        say(byId('draftStatus'), 'Your download has started. Check every fact before you send it.', 'success');
      });
    });
  }
  async function loadDrafts() {
    var body = await call('/materials');
    var container = byId('draftList');
    container.replaceChildren();
    body.data.forEach(function (draft) {
      var details = make('details', 'ud-match');
      details.appendChild(make('summary', 'ud-match-title', draft.title));
      var content = make('div', 'ud-draft');
      if (draft.match_id && !draft.warnings) {
        content.appendChild(make('p', 'ud-status', 'This draft was not checked against your CV, so read it carefully. A check needs an active CV and a draft of normal length, and it stops if it takes too long.'));
      } else if (draft.warnings && draft.warnings.length) {
        content.appendChild(make('p', 'ud-status', 'Check these before you use this draft:'));
        var checks = make('ul');
        draft.warnings.forEach(function (item) { checks.appendChild(make('li', '', item.message + ' Draft: “' + item.quote + '”')); });
        content.appendChild(checks);
      } else if (draft.warnings) {
        var clear = make('p', 'ud-status', 'The check against your CV found nothing. It cannot prove every fact, so read the draft before you use it.');
        clear.dataset.kind = 'info';
        content.appendChild(clear);
      }
      content.appendChild(make('pre', '', draft.content));
      content.appendChild(button('Copy text', 'Copy ' + draft.title, async function () {
        try {
          await window.navigator.clipboard.writeText(draft.content);
          say(byId('draftStatus'), 'Copied.', 'success');
        } catch (_) {
          say(byId('draftStatus'), 'Your browser blocked copying. Select the text instead.');
        }
      }));
      content.appendChild(downloadButton(draft, 'pdf', 'Download PDF'));
      content.appendChild(downloadButton(draft, 'docx', 'Download Word'));
      details.appendChild(content);
      container.appendChild(details);
    });
  }
  async function loadMatches() {
    var runs = (await call('/runs')).data.filter(function (run) { return run.status === 'completed'; });
    runs.sort(function (a, b) { return new Date(b.created_at) - new Date(a.created_at); });
    var lists = await Promise.all(runs.slice(0, 5).map(function (run) {
      return call('/runs/' + encodeURIComponent(run.id) + '/matches');
    }));
    var seen = {};
    var items = [];
    lists.forEach(function (body) {
      body.data.forEach(function (match) {
        if (seen[match.job_observation_id]) return;
        seen[match.job_observation_id] = true;
        items.push([match.id, match.job_title + ' at ' + match.company]);
      });
    });
    fillSelect(byId('draftMatch'), items, 'Evaluate a saved job first');
  }
  async function loadStudio() {
    loadCvs();
    try {
      await Promise.all([loadMatches(), loadDrafts()]);
    } catch (error) {
      say(byId('draftStatus'), error.message);
    }
  }
  onSubmit(byId('draftForm'), byId('draftStatus'), 'Writing your draft. This can take a minute…', async function () {
    await call('/materials/generate', 'POST', {match_id: byId('draftMatch').value, kind: byId('draftKind').value});
    await loadDrafts();
    var first = byId('draftList').querySelector('details');
    if (first) first.open = true;
    say(byId('draftStatus'), 'Draft ready. Check every fact before you use it.', 'success');
  });

  // ---- Auto-Apply
  function applySummary(data) {
    if (!data.auto_apply_enabled) {
      return data.missing.length
        ? 'Off. To turn it on, add ' + data.missing.map(function (name) { return MISSING[name] || name; }).join(', ') + '.'
        : 'Off. Turn it on in the settings below.';
    }
    if (!data.server_enabled) return 'On for your account, but applications are paused on this server. Nothing will be sent.';
    return 'On. ' + (data.review_before_send ? 'Nothing is sent until you approve it. ' : '') + data.sent_today + ' of ' + data.daily_limit + ' applications used today.';
  }
  function fillSettings(data) {
    var form = byId('applyForm').elements;
    Object.keys(data.applicant).forEach(function (name) { if (form[name]) form[name].value = data.applicant[name]; });
    ['daily_limit', 'min_fit_score'].forEach(function (name) { form[name].value = data[name]; });
    ['daily_scrape_enabled', 'include_unknown', 'auto_apply_enabled', 'review_before_send', 'match_digest_enabled'].forEach(function (name) { form[name].checked = Boolean(data[name]); });
    byId('digestNote').hidden = data.email_ready !== false;
    form.company_boards.value = data.company_boards.join('\n');
    syncConsent();
  }
  function fillAnswers(answers) {
    var list = byId('answersList');
    list.replaceChildren();
    Object.keys(answers).sort().forEach(function (question) {
      var field = make('label', 'ua-field');
      var input = make('textarea');
      field.appendChild(make('span', '', question));
      input.rows = 1;
      input.maxLength = 5000;
      input.value = answers[question];
      input.dataset.question = question;
      field.appendChild(input);
      list.appendChild(field);
    });
    byId('answersSection').hidden = !list.children.length;
  }
  function syncConsent() {
    var form = byId('applyForm').elements;
    var needed = form.auto_apply_enabled.checked && !(settings && settings.auto_apply_enabled);
    byId('authorizeRow').hidden = !needed;
    form.authorize_submission.required = needed;
    if (!needed) form.authorize_submission.checked = false;
  }
  function questionField(question, index, id) {
    var choices = question.options.length > 0;
    var many = question.type === 'choices';
    if (choices && (many || question.options.length <= 6)) {
      var group = make('fieldset');
      group.appendChild(make('legend', '', question.label));
      question.options.forEach(function (option) {
        var label = make('label');
        var input = make('input');
        input.type = many ? 'checkbox' : 'radio';
        input.name = id + index;
        input.value = option;
        label.append(input, document.createTextNode(option));
        group.appendChild(label);
      });
      group.answer = function () {
        return Array.from(group.querySelectorAll('input:checked')).map(function (input) { return input.value; }).join('|');
      };
      return group;
    }
    var field = make('label', 'ua-field');
    field.appendChild(make('span', '', question.label));
    var control = make(choices ? 'select' : question.type === 'textarea' ? 'textarea' : 'input');
    if (choices) [''].concat(question.options).forEach(function (option) { control.appendChild(make('option', '', option)); });
    if (question.type === 'textarea') control.rows = 4;
    if (['number', 'date', 'email', 'tel', 'url'].indexOf(question.type) !== -1) control.type = question.type;
    if (question.type === 'number') control.step = 'any';
    field.appendChild(control);
    field.answer = function () { return control.value.trim(); };
    return field;
  }
  function questionForm(attempt, status) {
    var form = make('form', 'ud-row-wide ud-questions');
    var fields = attempt.questions.map(function (question, index) {
      var field = questionField(question, index, attempt.id);
      form.appendChild(field);
      return field;
    });
    var send = make('button', 'ud-primary', 'Save answers and apply');
    send.type = 'submit';
    form.appendChild(send);
    onSubmit(form, status, 'Saving your answers…', async function () {
      var answers = {};
      fields.forEach(function (field, index) { answers[attempt.questions[index].label] = field.answer(); });
      if (Object.keys(answers).some(function (label) { return !answers[label]; })) {
        throw new Error('Answer every question first.');
      }
      await call('/auto-apply/attempts/' + encodeURIComponent(attempt.id) + '/retry', 'POST', {answers: answers});
      say(status, 'Answers saved. They will be reused when another form asks the same question.', 'success');
      await loadApply();
    });
    return form;
  }
  function facts(title, values, empty) {
    var section = make('div');
    section.appendChild(make('h3', '', title));
    var names = Object.keys(values).filter(function (name) { return values[name]; });
    var list = make('dl');
    names.forEach(function (name) { list.append(make('dt', '', DETAILS[name] || name), make('dd', '', values[name])); });
    section.appendChild(names.length ? list : make('p', '', empty));
    return section;
  }
  var LETTER_STATES = {
    ready: 'Read every line and correct anything that is not true. ',
    preparing: 'Your letter is not written yet. Check again in a minute, or write your own. ',
    paused: 'No letter is being written while applications are paused. Write your own, or send none. ',
    failed: 'The letter could not be written. Write your own, or send none. ',
    no_key: 'No letter was written because you have no AI key. Add one in Settings, or write your own. ',
    no_evaluation: 'No letter was written because this job has not been evaluated. Write your own, or send none. '
  };
  /** Everything the user should know about the letter before approving it. */
  function letterNotice(data) {
    var letter = data.letter;
    var notice = make('div');
    if (LETTERS[data.letter_code]) notice.appendChild(make('p', '', LETTERS[data.letter_code]));
    notice.appendChild(make('p', '', (LETTER_STATES[letter.state] || '') + 'It is sent only if the form asks for one. Leave it empty to send none.'));
    if (!letter.warnings) {
      notice.appendChild(make('p', '', 'This letter was not checked against your CV, so read it carefully.'));
    } else if (letter.warnings.length) {
      var list = make('ul');
      letter.warnings.forEach(function (item) { list.appendChild(make('li', '', item.message + ' Letter: “' + item.quote + '”')); });
      notice.append(make('h3', '', 'Check these before you approve'), list,
        make('p', '', 'If you approve, the letter is sent as it is in the box above. Your changes are not checked.'));
    } else if (letter.state === 'ready') {
      notice.appendChild(make('p', '', 'The check against your CV found nothing. It cannot prove every fact, and it does not cover your changes.'));
    }
    return notice;
  }
  function reviewBody(attempt, data, letterText, status, reload) {
    var path = '/auto-apply/attempts/' + encodeURIComponent(attempt.id);
    var body = make('div');
    var why = make('div');
    why.appendChild(make('h3', '', 'Why this job'));
    why.appendChild(make('p', '', data.fit_score === null
      ? 'This job has not been evaluated.' : 'Fit score ' + data.fit_score + '. Eligibility: ' + data.eligibility + '.'));
    var reasons = make('ul');
    data.fit_reasons.concat(data.eligibility_reasons).forEach(function (reason) { reasons.appendChild(make('li', '', reason)); });
    if (reasons.children.length) why.appendChild(reasons);
    body.append(why,
      facts('CV', {File: data.cv && data.cv.filename}, 'No active CV. Choose one in the CV & Resume Studio.'),
      facts('Your details', data.applicant, 'No details saved. Add them in the settings below.'),
      facts('Saved answers', data.answers, 'None yet. If the form asks something new, it stops and asks you.'));
    if (Object.keys(data.answers).length) body.appendChild(make('p', '', 'Only answers to questions the form asks are sent.'));
    var field = make('label', 'ua-field');
    var letter = make('textarea');
    letter.rows = 8;
    letter.maxLength = 50000;
    letter.value = letterText === undefined ? data.cover_letter : letterText;
    field.append(make('span', '', 'Cover letter'), letter);
    body.append(field, letterNotice(data));
    if (data.letter.state === 'preparing') {
      body.appendChild(button('Check again', 'Check again for the letter to ' + jobName(attempt), function (event) {
        during(event.currentTarget, status, '', function () { return reload(letter.value || undefined); });
      }));
    }
    var approve = make('button', 'ud-primary', 'Approve and send');
    approve.type = 'button';
    approve.setAttribute('aria-label', 'Approve and send: ' + jobName(attempt));
    approve.disabled = !data.cv;
    approve.addEventListener('click', function () {
      during(approve, status, 'Approving…', async function () {
        try {
          await call(path + '/approve', 'POST', {
            cv_id: data.cv.id, cover_letter: letter.value, applicant: data.applicant, answers: data.answers
          });
        } catch (error) {
          // Show what is current now, but keep the letter as typed.
          await reload(letter.value).catch(loadApply);
          throw error;
        }
        say(byId('attemptsStatus'), 'Approved. ' + jobName(attempt) + ' is waiting to be sent.', 'success');
        await loadApply();
      });
    });
    var actions = make('div', 'ud-row-actions');
    actions.append(approve, button('Skip', 'Skip ' + jobName(attempt), function (event) {
      if (!window.confirm('Skip ' + jobName(attempt) + '? Auto-Apply will never send this one.')) return;
      during(event.currentTarget, status, '', async function () { await call(path + '/skip', 'POST'); await loadApply(); });
    }, 'danger'));
    body.appendChild(actions);
    return body;
  }
  function reviewRow(attempt) {
    var row = make('article', 'ud-row');
    var main = heading(attempt);
    if (REASONS[attempt.reason_code]) main.appendChild(make('p', '', REASONS[attempt.reason_code]));
    var badge = make('span', 'ud-badge', LABELS.awaiting_review);
    badge.dataset.outcome = 'unknown';
    var status = make('p', 'ud-status ud-row-wide');
    status.setAttribute('role', 'status');
    var panel = make('div', 'ud-row-wide ud-questions ud-facts');
    panel.hidden = true;
    async function load(letterText) {
      var data = (await call('/auto-apply/attempts/' + encodeURIComponent(attempt.id) + '/review')).data;
      panel.replaceChildren(reviewBody(attempt, data, letterText, status, load));
    }
    var actions = make('div', 'ud-row-actions');
    actions.append(badge, toggle('Review', 'Review ' + jobName(attempt), panel, status, load));
    row.append(main, actions, panel, status);
    return row;
  }
  /** A button that opens `panel`, filling it the first time. */
  function toggle(text, label, panel, status, load) {
    var control = button(text, label, function () {
      if (panel.children.length) {
        panel.hidden = !panel.hidden;
        control.setAttribute('aria-expanded', String(!panel.hidden));
        return;
      }
      during(control, status, '', async function () {
        await load();
        panel.hidden = false;
        control.setAttribute('aria-expanded', 'true');
      });
    });
    control.setAttribute('aria-expanded', 'false');
    return control;
  }
  /** Adds and removes single cards, so a letter being edited is never rebuilt. */
  function renderReviews(attempts) {
    var container = byId('reviewList');
    var wanted = {};
    // Not updated_at: it changes while the letter is being written.
    attempts.forEach(function (attempt) { wanted[attempt.id + ':' + attempt.reason_code] = attempt; });
    Array.from(container.children).forEach(function (row) {
      if (wanted[row.reviewKey]) delete wanted[row.reviewKey];
      else row.remove();
    });
    Object.keys(wanted).forEach(function (key) {
      var row = reviewRow(wanted[key]);
      row.reviewKey = key;
      container.appendChild(row);
    });
  }
  function attemptRow(attempt) {
    var status = byId('attemptsStatus');
    var row = make('article', 'ud-row');
    var main = heading(attempt);
    var reason = attempt.status === 'unconfirmed'
      ? 'It may have been sent. Check your email or the job page before applying again.'
      : REASONS[attempt.reason_code] || (attempt.status === 'failed' ? 'Something went wrong before it was sent.' : '');
    if (reason) main.appendChild(make('p', '', reason));
    if (LETTERS[attempt.letter_code]) main.appendChild(make('p', '', LETTERS[attempt.letter_code]));
    row.appendChild(main);
    var actions = make('div', 'ud-row-actions');
    var badge = make('span', 'ud-badge', LABELS[attempt.status] || attempt.status);
    badge.dataset.outcome = attempt.status === 'submitted' ? 'pass' : attempt.status === 'failed' ? 'fail' : 'unknown';
    actions.appendChild(badge);
    var path = '/auto-apply/attempts/' + encodeURIComponent(attempt.id);
    function act(text, label, action, tone) {
      actions.appendChild(button(text, label + ' ' + jobName(attempt), function (event) {
        during(event.currentTarget, status, '', async function () { await action(); await loadApply(); });
      }, tone));
    }
    var hasQuestions = attempt.status === 'needs_user' && attempt.questions.length > 0;
    if (['needs_user', 'failed', 'cancelled'].indexOf(attempt.status) !== -1 && !hasQuestions && ['manual_site', 'skipped'].indexOf(attempt.reason_code) === -1) {
      act('Try again', 'Try again:', function () { return call(path + '/retry', 'POST', {answers: {}}); });
    }
    if (['needs_user', 'failed', 'unconfirmed'].indexOf(attempt.status) !== -1) {
      act('I applied', 'Mark as applied:', async function () {
        await call('/tracker/' + encodeURIComponent(attempt.job_id), 'PUT', {stage: 'applied'});
        if (attempt.status !== 'unconfirmed') await call(path + '/cancel', 'POST');
        loadTracker();
      });
    }
    if (['queued', 'running', 'needs_user'].indexOf(attempt.status) !== -1) {
      act('Cancel', 'Cancel', function () { return call(path + '/cancel', 'POST'); }, 'danger');
    }
    row.appendChild(actions);
    if (hasQuestions) row.appendChild(questionForm(attempt, status));
    if (attempt.has_sent_record) {
      var record = make('div', 'ud-row-wide ud-facts');
      record.hidden = true;
      actions.appendChild(toggle('What was sent', 'What was sent to ' + jobName(attempt), record, status, async function () {
        var sent = (await call(path + '/sent')).data;
        record.append(
          facts('Submit clicked', {Time: new Date(sent.sent_at).toLocaleString(), CV: sent.cv_name}, ''),
          facts('Your details', sent.applicant, 'None.'), facts('Answers', sent.answers, 'None.'),
          facts('Cover letter', {Text: sent.cover_letter}, 'No cover letter was sent.'));
      }));
      row.appendChild(record);
    }
    return row;
  }
  function renderAttempts(all) {
    var reviews = all.filter(function (item) { return item.status === 'awaiting_review'; });
    var attempts = all.filter(function (item) { return item.status !== 'awaiting_review'; });
    var waiting = attempts.filter(function (item) { return item.status === 'needs_user'; });
    byId('applyNavCount').hidden = !(waiting.length + reviews.length);
    byId('applyNavCount').textContent = String(waiting.length + reviews.length);
    renderReviews(reviews);
    // Rebuilding on every poll would erase an answer being typed.
    var key = JSON.stringify([attempts, !all.length]);
    if (key === attemptsKey) return;
    attemptsKey = key;
    var others = attempts.filter(function (item) { return item.status !== 'needs_user'; });
    var container = byId('attemptsList');
    container.replaceChildren();
    waiting.concat(others).forEach(function (attempt) { container.appendChild(attemptRow(attempt)); });
    if (!all.length) container.appendChild(make('p', 'ud-empty', 'No applications yet. Matching jobs appear here once Auto-Apply is on.'));
  }
  async function loadApply() {
    if (pollTimer !== null) window.clearTimeout(pollTimer);
    pollTimer = null;
    try {
      var data = (await call('/auto-apply')).data;
      var first = settings === null;
      settings = data;
      if (first) fillSettings(data);
      // Keep edits in progress: refill only when the saved answers changed.
      var saved = JSON.stringify(data.answers || {});
      if (saved !== answersKey) fillAnswers(data.answers || {});
      answersKey = saved;
      byId('applyState').textContent = applySummary(data);
      byId('applyPanel').dataset.state = data.auto_apply_enabled && data.server_enabled ? 'ready' : 'missing';
      byId('summaryApply').textContent = data.auto_apply_enabled ? (data.server_enabled ? 'On' : 'Paused') : 'Off';
      byId('summaryScraping').textContent = data.daily_scrape_enabled ? 'Daily' : 'Manual runs';
      renderAttempts(data.attempts);
      renderJobChoices();
      if (data.attempts.some(function (item) { return ['queued', 'running', 'submitting'].indexOf(item.status) !== -1; })) {
        pollTimer = window.setTimeout(loadApply, 10000);
      }
    } catch (error) {
      byId('summaryApply').textContent = 'Unavailable';
      byId('applyState').textContent = error.message;
    }
  }
  byId('applyForm').elements.auto_apply_enabled.addEventListener('change', syncConsent);
  onSubmit(byId('applyForm'), byId('applyFormStatus'), 'Saving…', async function () {
    var form = byId('applyForm').elements;
    if (!settings) throw new Error('Your settings have not loaded. Refresh this page first.');
    var applicant = {};
    Object.keys(settings.applicant).concat(['first_name', 'last_name', 'email', 'phone', 'location', 'country', 'linkedin', 'github', 'website'])
      .forEach(function (name) { if (form[name]) applicant[name] = form[name].value.trim(); });
    await call('/auto-apply/settings', 'PUT', {
      auto_apply_enabled: form.auto_apply_enabled.checked,
      daily_scrape_enabled: form.daily_scrape_enabled.checked,
      include_unknown: form.include_unknown.checked,
      review_before_send: form.review_before_send.checked,
      // Sent only when changed: the user may have stopped the emails from their inbox.
      match_digest_enabled: form.match_digest_enabled.checked === Boolean(settings.match_digest_enabled) ? undefined : form.match_digest_enabled.checked,
      daily_limit: Number(form.daily_limit.value),
      min_fit_score: Number(form.min_fit_score.value),
      applicant: applicant,
      company_boards: form.company_boards.value.split('\n').map(function (line) { return line.trim(); }).filter(Boolean),
      authorize_submission: form.authorize_submission.checked
    });
    settings = null;
    await loadApply();
    say(byId('applyFormStatus'), 'Settings saved.', 'success');
  });
  onSubmit(byId('answersForm'), byId('answersStatus'), 'Saving…', async function () {
    var answers = {};
    byId('answersList').querySelectorAll('textarea').forEach(function (input) {
      if (input.value.trim()) answers[input.dataset.question] = input.value.trim();
    });
    await call('/auto-apply/answers', 'PUT', {answers: answers});
    await loadApply();
    say(byId('answersStatus'), 'Answers saved.', 'success');
  });
  onSubmit(byId('queueForm'), byId('attemptsStatus'), 'Adding to the queue…', async function () {
    var added = await call('/auto-apply/jobs/' + encodeURIComponent(byId('queueJob').value), 'POST');
    say(byId('attemptsStatus'), added.data.status === 'awaiting_review' ? 'Added. Review it below before it is sent.' : 'Added to the queue.', 'success');
    await loadApply();
  });

  // ---- Tracker
  var tracked = [];
  var NOTES_LIMIT = 5000;
  function renderFollowUpCount() {
    var node = byId('followUpCount');
    var due = tracked.filter(function (entry) { return entry.follow_up_due; }).length;
    node.hidden = !due;
    node.textContent = !due ? '' : due === 1 ? '1 application is due for a follow-up' : due + ' applications are due for a follow-up';
  }
  /** The notes with today's follow-up added as the last line. */
  function withFollowUp(text) {
    var now = new Date();
    var day = [now.getFullYear(), String(now.getMonth() + 1).padStart(2, '0'), String(now.getDate()).padStart(2, '0')].join('-');
    return (text.trim() ? text.trimEnd() + '\n' : '') + 'Followed up on ' + day;
  }
  function trackerRow(entry) {
    var status = byId('trackerStatus');
    var path = '/tracker/' + encodeURIComponent(entry.job_id);
    var row = make('article', 'ud-row');
    var main = heading(entry);
    if (entry.applied_at) main.appendChild(make('p', '', 'Applied ' + new Date(entry.applied_at).toLocaleDateString()));
    var reminder = main.appendChild(make('p'));
    row.appendChild(main);
    var stage = make('select');
    stage.setAttribute('aria-label', 'Stage for ' + jobName(entry));
    STAGES.forEach(function (item) {
      var option = make('option', '', item[1]);
      option.value = item[0];
      stage.appendChild(option);
    });
    stage.value = entry.stage;
    var notes = make('textarea');
    notes.rows = 2;
    notes.maxLength = NOTES_LIMIT;
    notes.value = entry.notes || '';
    notes.setAttribute('aria-label', 'Notes for ' + jobName(entry));
    notes.placeholder = 'Notes';
    function showFollowUp() {
      // The server sends a UTC date, so it is not shifted to the local zone.
      var day = entry.follow_up_on && new Date(entry.follow_up_on).toLocaleDateString(undefined, {timeZone: 'UTC'});
      reminder.hidden = !day;
      reminder.replaceChildren();
      if (day) {
        reminder.appendChild(make('span', entry.follow_up_due ? 'ud-badge' : '',
          entry.follow_up_due ? 'Follow-up due since ' + day : 'Follow up on ' + day + ' if you hear nothing'));
      }
      followed.hidden = !entry.follow_up_due;
    }
    async function put(text) {
      var saved = (await call(path, 'PUT', {stage: stage.value, notes: text})).data;
      entry.follow_up_due = saved.follow_up_due;
      entry.follow_up_on = saved.follow_up_on;
      showFollowUp();
      renderFollowUpCount();
    }
    // One save at a time: leaving the notes field to press a button starts a save too.
    var saving = Promise.resolve();
    function inTurn(action) {
      var result = saving.then(action);
      saving = result.catch(function () { /* the caller reports it */ });
      return result;
    }
    function save() {
      inTurn(async function () {
        try {
          await put(notes.value);
          say(status, 'Saved ' + jobName(entry) + '.', 'success');
        } catch (error) {
          say(status, 'Not saved: ' + error.message);
        }
      });
    }
    async function followUp() {
      notes.readOnly = true;
      try {
        var text = withFollowUp(notes.value);
        if (text.length > NOTES_LIMIT) {
          throw new Error('Notes can hold ' + NOTES_LIMIT + ' characters. Shorten them, then select "I followed up" again.');
        }
        await put(text);
        notes.value = text;
        // The button is now hidden; keep keyboard users in this row unless they moved on.
        if (document.activeElement === document.body || document.activeElement === followed) notes.focus();
        say(status, 'Follow-up saved for ' + jobName(entry) + '.', 'success');
      } finally {
        notes.readOnly = false;
      }
    }
    var followed = button('I followed up', 'I followed up on ' + jobName(entry), function (event) {
      during(event.currentTarget, status, 'Saving…', function () { return inTurn(followUp); });
    });
    stage.addEventListener('change', save);
    notes.addEventListener('change', save);
    var actions = make('div', 'ud-row-actions');
    actions.append(followed, stage, button('Remove', 'Stop tracking ' + jobName(entry), function (event) {
      if (!window.confirm('Stop tracking ' + jobName(entry) + '? Its notes are deleted.')) return;
      during(event.currentTarget, status, '', function () {
        // After any queued save, which would otherwise create the entry again.
        return inTurn(async function () { await call(path, 'DELETE'); await loadTracker(); });
      });
    }, 'danger'));
    var wide = make('div', 'ud-row-wide');
    wide.appendChild(notes);
    row.append(actions, wide);
    showFollowUp();
    return row;
  }
  async function loadTracker() {
    var status = byId('trackerStatus');
    try {
      tracked = (await call('/tracker')).data;
      byId('summaryTracker').textContent = String(tracked.length);
      var container = byId('trackerList');
      container.replaceChildren();
      tracked.forEach(function (entry) { container.appendChild(trackerRow(entry)); });
      renderFollowUpCount();
      say(status, tracked.length ? '' : 'Nothing tracked yet. Applications appear here once they are sent.', 'info');
      renderJobChoices();
    } catch (error) {
      byId('summaryTracker').textContent = 'Unavailable';
      say(status, error.message);
    }
  }
  onSubmit(byId('trackForm'), byId('trackerStatus'), 'Saving…', async function () {
    await call('/tracker/' + encodeURIComponent(byId('trackJob').value), 'PUT', {stage: 'applied'});
    await loadTracker();
  });

  function renderJobChoices() {
    var done = {};
    tracked.forEach(function (entry) { done[entry.job_id] = true; });
    var untracked = jobs.filter(function (job) { return !done[job.id]; });
    fillSelect(byId('trackJob'), untracked.map(function (job) { return [job.id, jobName(job)]; }), 'No saved jobs left to track');
    var attempted = {};
    if (settings) settings.attempts.forEach(function (item) { attempted[item.job_id] = true; });
    var ready = untracked.filter(function (job) { return job.apply_platform && !attempted[job.id]; });
    fillSelect(byId('queueJob'), ready.map(function (job) { return [job.id, jobName(job)]; }), 'No saved jobs on a supported site');
  }
  async function loadJobs() {
    try {
      jobs = (await call('/jobs')).data;
      renderJobChoices();
    } catch (_) { /* the jobs section reports this failure */ }
  }
  document.addEventListener('user-view', function (event) {
    if (event.detail === 'resume-studio') loadStudio();
    if (event.detail === 'auto-apply') { loadJobs(); loadApply(); }
    if (event.detail === 'pipeline-tracker') { loadJobs(); loadTracker(); }
  });
  Promise.all([loadJobs(), loadStudio(), loadApply(), loadTracker()]);
}());
