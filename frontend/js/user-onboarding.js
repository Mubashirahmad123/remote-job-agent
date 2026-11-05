(function () {
  'use strict';
  var form = document.getElementById('profileForm');
  if (!form) return;
  var status = form.querySelector('.ua-status');
  var button = form.querySelector('button[type="submit"]');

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

  form.addEventListener('submit', async function (event) {
    event.preventDefault();
    if (!form.reportValidity()) return;
    button.disabled = true;
    show('Saving your profile…', 'info');
    try {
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
      show('Profile version ' + data.version + ' saved.', 'success');
    } catch (_) {
      show('Cannot reach the server. Your profile was not saved; please try again.');
    } finally {
      button.disabled = false;
    }
  });

  load();
}());
