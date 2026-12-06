with open(r'C:\Users\Mubashir1\remote-job-agent\frontend\js\user-onboarding.js', 'r', encoding='utf-8') as f:
    content = f.read()

old = '''  var currentStep = 0;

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
  function showStep(index, moveFocus) {'''

new = '''  var currentStep = 0;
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
  function showStep(index, moveFocus) {'''

if old in content:
    content = content.replace(old, new)
    with open(r'C:\Users\Mubashir1\remote-job-agent\frontend\js\user-onboarding.js', 'w', encoding='utf-8') as f:
        f.write(content)
    print('Success')
else:
    print('Not found')
    idx = content.find('var currentStep = 0;')
    if idx >= 0:
        print('Found at:', idx)
        print(repr(content[idx:idx+300]))