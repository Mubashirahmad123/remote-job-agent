(function () {
  'use strict';
  var form = document.getElementById('profileForm');
  if (!form) return;
  var status = form.querySelector('.ua-status');
  var steps = Array.prototype.slice.call(form.querySelectorAll('[data-profile-step]'));
  var stepLabel = document.getElementById('profileStepLabel');
  var progress = document.getElementById('profileProgress');
  var backButton = form.querySelector('[data-profile-back]');
  var nextButton = form.querySelector('[data-profile-next]');
  var saveButton = form.querySelector('[data-profile-save]');
  var currentStep = 0;
  var cvFileInput = form.querySelector('#cvFileInput');
  var cvUploadStatus = document.getElementById('cvUploadStatus');
  var uploadedCvId = null;

  function list(value) {
    return value.split(',').map(function (item) { return item.trim(); }).filter(Boolean);
  }
  function join(values) { return Array.isArray(values) ? values.join(', ') : ''; }
  function csrf() {
    var match = document.cookie.match(/(?:^|; )rja_user_csrf=([^;]*)/);
    return match ? decodeURIComponent(match[1]) : '';
  }
  function show(message, kind) {
    status.textContent = message;
    status.dataset.kind = kind || 'error';
  }
  function showCvStatus(message, kind) {
    cvUploadStatus.textContent = message;
    cvUploadStatus.dataset.kind = kind || 'info';
    cvUploadStatus.hidden = false;
  }
  function clearCvStatus() {
    cvUploadStatus.textContent = '';
    cvUploadStatus.hidden = true;
  }
  function show(message, kind) {
    status.textContent = message;
    status.dataset.kind = kind || 'error';
  }
  function showStep(index, moveFocus) {
    currentStep = index;
    steps.forEach(function (step, stepIndex) {
      step.hidden = stepIndex !== currentStep;
    });
    backButton.hidden = currentStep === 0;
    nextButton.hidden = currentStep === steps.length - 1;
    saveButton.hidden = currentStep !== steps.length - 1;
    stepLabel.textContent = 'Step ' + (currentStep + 1) + ' of ' + steps.length + ': ' +
      steps[currentStep].querySelector('legend').textContent.trim();
    progress.value = currentStep + 1;
    if (moveFocus) {
      var firstField = steps[currentStep].querySelector('input, select, textarea');
      if (firstField) firstField.focus();
    }
  }
  function invalidField(stepIndex) {
    var fields = steps[stepIndex].querySelectorAll('input, select, textarea');
    for (var index = 0; index < fields.length; index += 1) {
      if (!fields[index].checkValidity()) return fields[index];
    }
    return null;
  }
  function validateStep(stepIndex) {
    var invalid = invalidField(stepIndex);
    if (!invalid) return true;
    invalid.reportValidity();
    invalid.focus();
    return false;
  }
  function setFields(policy) {
    var eligibility = policy.eligibility_requirements;
    var preferences = policy.preferences;
    form.elements.profession.value = policy.profession;
    form.elements.targetRoles.value = join(policy.target_roles);
    form.elements.experienceYears.value = policy.experience_years;
    form.elements.confirmedSkills.value = join(policy.confirmed_skills);
    form.elements.residenceCountry.value = eligibility.residence_country;
    form.elements.authorizedCountries.value = join(eligibility.work_authorized_countries);
    form.elements.remoteCountries.value = join(eligibility.remote_work_countries);
    form.elements.relocationCountries.value = join(eligibility.relocation_countries);
    form.elements.sponsorshipRequired.value = String(eligibility.sponsorship_required);
    form.elements.seniority.value = preferences.seniority;
    form.elements.constraints.value = join(preferences.constraints);
    form.elements.learnableGaps.value = join(preferences.learnable_gaps);
    form.elements.avoidedStacks.value = join(preferences.avoided_stacks);
    form.elements.preferredEmployers.value = join(preferences.preferred_employers);
    form.elements.avoidedEmployers.value = join(preferences.avoided_employers);
    form.elements.preferredIndustries.value = join(preferences.preferred_industries);
    form.elements.avoidedIndustries.value = join(preferences.avoided_industries);
    form.elements.preferredTimezones.value = join(preferences.preferred_timezones);
    form.elements.shortlistLimit.value = preferences.daily_shortlist_limit;
  }
  function formPolicy() {
    return {
      profession: form.elements.profession.value,
      target_roles: list(form.elements.targetRoles.value),
      experience_years: Number(form.elements.experienceYears.value),
      confirmed_skills: list(form.elements.confirmedSkills.value),
      eligibility_requirements: {
        residence_country: form.elements.residenceCountry.value.trim(),
        work_authorized_countries: list(form.elements.authorizedCountries.value),
        remote_work_countries: list(form.elements.remoteCountries.value),
        relocation_countries: list(form.elements.relocationCountries.value),
        sponsorship_required: form.elements.sponsorshipRequired.value === 'true'
      },
      preferences: {
        seniority: form.elements.seniority.value,
        constraints: list(form.elements.constraints.value),
        learnable_gaps: list(form.elements.learnableGaps.value),
        avoided_stacks: list(form.elements.avoidedStacks.value),
        preferred_employers: list(form.elements.preferredEmployers.value),
        avoided_employers: list(form.elements.avoidedEmployers.value),
        preferred_industries: list(form.elements.preferredIndustries.value),
        avoided_industries: list(form.elements.avoidedIndustries.value),
        preferred_timezones: list(form.elements.preferredTimezones.value),
        daily_shortlist_limit: Number(form.elements.shortlistLimit.value)
      }
    };
  }

  async function load() {
    show('Loading your saved profile…', 'info');
    try {
      var response = await fetch('/api/user/v1/profile', {credentials: 'same-origin'});
      if (response.status === 401) {
        window.location.replace('/user-login.html');
        return;
      }
      if (!response.ok) {
        show('We could not load your saved profile. You can retry by refreshing this page.');
        return;
      }
      var data = (await response.json()).data;
      if (!data) {
        show('No saved profile yet. Your first save will create version 1.', 'info');
        return;
      }
      setFields(data.policy);
      show('Loaded profile version ' + data.version + '.', 'success');
    } catch (_) {
      show('We could not reach the server to load your profile.');
    }
  }

  async function uploadCv(file) {
    if (!file) return null;
    clearCvStatus();
    showCvStatus('Uploading CV...', 'info');
    var formData = new FormData();
    formData.append('file', file);
    try {
      var response = await fetch('/api/user/v1/cv/upload?filename=' + encodeURIComponent(file.name), {
        method: 'POST',
        credentials: 'same-origin',
        headers: {'X-CSRF-Token': csrf()},
        body: file
      });
      if (response.status === 401) {
        window.location.replace('/user-login.html');
        return null;
      }
      if (!response.ok) {
        var body = {};
        try { body = await response.json(); } catch (_) {}
        throw new Error(body.detail || 'CV upload failed');
      }
      var data = await response.json();
      showCvStatus('CV uploaded: ' + data.filename + ' (' + data.status + ')', 'success');
      return data.id;
    } catch (err) {
      showCvStatus('CV upload failed: ' + err.message, 'error');
      return null;
    }
  }

  form.addEventListener('submit', async function (event) {
    event.preventDefault();
    if (currentStep < steps.length - 1) {
      if (validateStep(currentStep)) showStep(currentStep + 1, true);
      return;
    }
    for (var stepIndex = 0; stepIndex < steps.length; stepIndex += 1) {
      var invalid = invalidField(stepIndex);
      if (invalid) {
        showStep(stepIndex, false);
        invalid.reportValidity();
        invalid.focus();
        return;
      }
    }
    saveButton.disabled = true;
    show('Saving your profile...', 'info');
    try {
      // Upload CV if selected
      var cvFile = cvFileInput.files[0];
      if (cvFile) {
        var cvId = await uploadCv(cvFile);
        if (!cvId) {
          saveButton.disabled = false;
          return;
        }
        uploadedCvId = cvId;
      }
      var response = await fetch('/api/user/v1/profile', {
        method: 'PUT',
        credentials: 'same-origin',
        headers: {'Content-Type': 'application/json', 'X-CSRF-Token': csrf()},
        body: JSON.stringify(formPolicy())
      });
      if (response.status === 401) {
        window.location.replace('/user-login.html');
        return;
      }
      if (!response.ok) {
        var body = {};
        try { body = await response.json(); } catch (_) {}
        show(body.detail || 'Your profile was not saved. Please correct any errors and retry.');
        return;
      }
      var data = (await response.json()).data;
      show(
        'Profile version ' + data.version +
          ' saved. Existing match results still reflect the profile version they were evaluated with.',
        'success'
      );
    } catch (_) {
      show('Cannot reach the server. Your profile was not saved; please try again.');
    } finally {
      saveButton.disabled = false;
    }
  });

  nextButton.addEventListener('click', function () {
    if (validateStep(currentStep)) showStep(currentStep + 1, true);
  });
  backButton.addEventListener('click', function () {
    if (currentStep > 0) showStep(currentStep - 1, true);
  });

  // Handle CV file selection - upload immediately for feedback
  if (cvFileInput) {
    cvFileInput.addEventListener('change', async function () {
      var file = cvFileInput.files[0];
      if (file) {
        await uploadCv(file);
      }
    });
  }

  showStep(0, false);
  load();
}());
