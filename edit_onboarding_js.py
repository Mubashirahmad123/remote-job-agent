with open(r'C:\Users\Mubashir1\remote-job-agent\frontend\js\user-onboarding.js', 'r', encoding='utf-8') as f:
    content = f.read()

old = '''  form.addEventListener('submit', async function (event) {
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
  });'''

new = '''  async function uploadCv(file) {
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
  });'''

if old in content:
    content = content.replace(old, new)
    with open(r'C:\Users\Mubashir1\remote-job-agent\frontend\js\user-onboarding.js', 'w', encoding='utf-8') as f:
        f.write(content)
    print('Success')
else:
    print('Not found')
    idx = content.find("form.addEventListener('submit'")
    if idx >= 0:
        print('Found at:', idx)
        print(repr(content[idx:idx+200]))