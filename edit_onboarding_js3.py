with open(r'C:\Users\Mubashir1\remote-job-agent\frontend\js\user-onboarding.js', 'r', encoding='utf-8') as f:
    content = f.read()

old = '''  nextButton.addEventListener('click', function () {
    if (validateStep(currentStep)) showStep(currentStep + 1, true);
  });
  backButton.addEventListener('click', function () {
    if (currentStep > 0) showStep(currentStep - 1, true);
  });

  showStep(0, false);
  load();
}());'''

new = '''  nextButton.addEventListener('click', function () {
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
}());'''

if old in content:
    content = content.replace(old, new)
    with open(r'C:\Users\Mubashir1\remote-job-agent\frontend\js\user-onboarding.js', 'w', encoding='utf-8') as f:
        f.write(content)
    print('Success')
else:
    print('Not found')
    idx = content.find("backButton.addEventListener('click'")
    if idx >= 0:
        print('Found at:', idx)
        print(repr(content[idx:idx+300]))