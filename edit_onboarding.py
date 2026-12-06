import re

with open(r'C:\Users\Mubashir1\remote-job-agent\frontend\user-onboarding.html', 'r', encoding='utf-8') as f:
    content = f.read()

old = '''            <label class="ua-field"><span>Skills you confirm</span>
              <input name="confirmedSkills" placeholder="e.g. SQL, lifecycle campaigns">
              <small>Only skills you confirm are used; CV content is not imported as policy.</small>
            </label>
          </fieldset>'''

new = '''            <label class="ua-field"><span>Skills you confirm</span>
              <input name="confirmedSkills" placeholder="e.g. SQL, lifecycle campaigns">
              <small>Only skills you confirm are used; CV content is not imported as policy.</small>
            </label>
            <label class="ua-field"><span>Upload your CV (PDF or DOCX)</span>
              <input type="file" name="cvFile" accept=".pdf,.docx" id="cvFileInput">
              <small>Max 10 MB. Your CV is stored securely and used for matching. Tags are extracted from the filename.</small>
              <div id="cvUploadStatus" class="ua-cv-upload-status" hidden></div>
            </label>
          </fieldset>'''

if old in content:
    content = content.replace(old, new)
    with open(r'C:\Users\Mubashir1\remote-job-agent\frontend\user-onboarding.html', 'w', encoding='utf-8') as f:
        f.write(content)
    print('Success')
else:
    print('Not found')
    idx = content.find('Skills you confirm')
    if idx >= 0:
        print('Found at:', idx)
        print(repr(content[idx:idx+300]))