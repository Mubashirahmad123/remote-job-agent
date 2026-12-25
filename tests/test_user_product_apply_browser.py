"""Auto-Apply form filling in real Chromium against synthetic, offline pages.

Opt in with RUN_OFFLINE_BROWSER_TESTS=1. Every request is answered by the test,
so no employer site is ever contacted.
"""

import os
import types

import pytest

from api.user_product import apply_browser
from api.user_product.apply_browser import question_key, submit_application

pytestmark = pytest.mark.skipif(
    os.getenv("RUN_OFFLINE_BROWSER_TESTS") != "1", reason="opt-in Chromium test"
)

URL = "https://job-boards.greenhouse.io/acme/jobs/1"
APPLICANT = {
    "first_name": "Asha", "last_name": "Rao",
    "email": "asha@example.test", "phone": "+91 98765 43210", "linkedin": "", "github": "",
    "website": "", "location": "Pune", "country": "India",
}
FORM = """<!doctype html><title>Job</title><form id=f onsubmit="return done()">
<label for=first_name>First Name*</label><input id=first_name required>
<label for=last_name>Last Name*</label><input id=last_name required>
<label for=email>Email*</label><input id=email required>
<label for=phone>Phone*</label><input id=phone required>
<label for=resume>Attach</label><input type=file id=resume>
{extra}
<button type=submit>Submit application</button></form>
<script>
function done() {{
  window.sent = Object.fromEntries([...document.querySelectorAll('input,select,textarea')]
    .map(e => [e.id, e.type === 'checkbox' || e.type === 'radio' ? e.checked : e.value]));
  fetch('/record', {{method: 'POST', body: JSON.stringify(window.sent)}});
  {after}
  return false;
}}
</script>"""
CONFIRM = "document.body.innerHTML = '<h1>Thank you for applying</h1>';"


@pytest.fixture
def run(tmp_path, monkeypatch):
    cv = tmp_path / "Asha CV.pdf"
    cv.write_bytes(b"%PDF-1.4 synthetic")
    monkeypatch.setattr(apply_browser, "_final_url", lambda url: url)
    monkeypatch.setattr(apply_browser, "assert_navigable_url", lambda *a, **k: None)

    def attempt(extra="", after=CONFIRM, answers=None, allow=True, status=200, url=URL, written=None,
                cover_letter="Dear team"):
        log = {"clicks": 0, "sent": [], "elsewhere": []}

        def answer(route):
            if not route.request.url.startswith("https://job-boards.greenhouse.io/") and url == URL:
                log["elsewhere"].append(route.request.url)
            if route.request.url.endswith("/record"):
                log["sent"].append(route.request.post_data)
                route.fulfill(status=200, body="ok")
            else:
                route.fulfill(status=status, content_type="text/html",
                              body=FORM.format(extra=extra, after=after))

        def before_click():
            log["clicks"] += 1
            return allow

        result = submit_application(
            url, applicant=APPLICANT, answers=answers or {}, cv_path=cv,
            cover_letter=cover_letter, before_click=before_click, written=written,
            prepare_context=lambda context: context.route("**/*", answer),
        )
        return result, log

    return attempt


def test_complete_form_is_filled_and_submitted_once(run):
    result, log = run('<label for=c>Cover Letter</label><textarea id=c></textarea>')
    assert result.status == "submitted"
    assert log["clicks"] == 1 and len(log["sent"]) == 1
    assert '"first_name":"Asha"' in log["sent"][0]
    assert "Asha CV.pdf" in log["sent"][0]
    assert '"c":"Dear team"' in log["sent"][0]


VISA = (
    "<label for=v>Will you require sponsorship?*</label>"
    "<select id=v required><option value=''></option><option>Yes</option><option>No</option></select>"
)


@pytest.mark.parametrize("label", ["Full name", "Legal Name"])
def test_full_name_is_built_from_the_saved_first_and_last_name(run, label):
    result, log = run(f"<label for=n>{label} &#10033;</label><input id=n required>")
    assert result.status == "submitted" and '"n":"Asha Rao"' in log["sent"][0]


def test_failed_cv_upload_is_reported_as_the_cv_not_as_a_browser_error(run):
    # Greenhouse redraws the upload box when its file storage refuses the CV.
    result, log = run("<script>document.getElementById('resume').onchange = "
                      "e => e.target.replaceWith('Upload failed')</script>")
    assert (result.status, result.reason) == ("needs_user", "cv_not_accepted")
    assert log["clicks"] == 0


def test_unknown_required_question_is_asked_not_guessed(run):
    result, log = run(VISA)
    assert (result.status, result.reason) == ("needs_user", "questions")
    assert result.questions == [
        {"label": "Will you require sponsorship?*", "type": "select", "options": ["Yes", "No"]}
    ]
    assert log["clicks"] == 0 and log["sent"] == []


def test_saved_answer_is_reused(run):
    result, log = run(VISA, answers={question_key("Will you require sponsorship? *"): "No"})
    assert result.status == "submitted"
    assert '"v":"No"' in log["sent"][0]


def test_consent_is_always_asked_and_other_optional_boxes_stay_empty(run):
    box = "<label><input type=checkbox id=k> {}</label>"
    consent = box.format("I consent to the processing of my personal data")
    result, _ = run(consent)
    assert result.questions[0]["label"].startswith("I consent")
    key = question_key("I consent to the processing of my personal data")
    result, log = run(consent, answers={key: "Yes"})
    assert result.status == "submitted" and '"k":true' in log["sent"][0]
    result, log = run(box.format("Send me your newsletter"))
    assert result.status == "submitted" and '"k":false' in log["sent"][0]


def test_radio_group_uses_the_saved_answer(run):
    group = (
        "<fieldset><legend>Can you work from India?*</legend>"
        "<label><input type=radio name=q id=y required>Yes</label>"
        "<label><input type=radio name=q id=n required>No</label></fieldset>"
    )
    result, _ = run(group)
    assert result.questions == [
        {"label": "Can you work from India?*", "type": "choice", "options": ["Yes", "No"]}
    ]
    result, log = run(group, answers={question_key("Can you work from India?"): "Yes"})
    assert result.status == "submitted"
    assert '"y":true' in log["sent"][0] and '"n":false' in log["sent"][0]


def test_yes_no_buttons_are_asked_then_pressed(run):
    pair = (
        "<div><label>Do you have a visa?</label><div><button type=button onclick='w.checked=true'>Yes"
        "</button><button type=button onclick='w.checked=false;n0.value=1'>No</button>"
        "<input type=checkbox id=w name=w style='display:none'></div></div><input type=hidden id=n0>"
    )
    result, _ = run(pair)
    assert result.questions == [
        {"label": "Do you have a visa?", "type": "yesno", "options": ["Yes", "No"]}
    ]
    result, log = run(pair, answers={question_key("Do you have a visa?"): "No"})
    assert result.status == "submitted" and '"n0":"1"' in log["sent"][0]


COMBO = """<label for=cb>Notice period*</label><input id=cb role=combobox required
 onfocus="l.hidden=false" oninput="[...l.children].forEach(o=>o.hidden=!o.innerText.toLowerCase().includes(this.value.toLowerCase()))"
 onkeydown="if(event.key=='Escape')l.hidden=true"><div id=l hidden>
 <div role=option onmousedown="cb.value='30 days';l.hidden=true">30 days</div>
 <div role=option onmousedown="cb.value='60 days';l.hidden=true">60 days</div></div>"""


def test_dropdown_shows_its_options_then_picks_the_answer(run):
    result, _ = run(COMBO)
    assert result.questions == [
        {"label": "Notice period*", "type": "select", "options": ["30 days", "60 days"]}
    ]
    result, log = run(COMBO, answers={question_key("Notice period"): "60 days"})
    assert result.status == "submitted" and '"cb":"60 days"' in log["sent"][0]
    result, log = run(COMBO, answers={question_key("Notice period"): "90 days"})
    assert result.reason == "questions" and log["sent"] == []


def test_untitled_radio_groups_stay_separate_questions(run):
    group = (
        "<div><p>{0}</p><div><label><input type=radio name={1} required>YES</label>"
        "<label><input type=radio name={1} required>NO</label></div></div>"
    )
    result, _ = run(group.format("Right to work?", "q1") + group.format("Over 18?", "q2"))
    assert [q["label"] for q in result.questions] == ["Right to work?", "Over 18?"]


def test_covering_cookie_banner_is_declined(run):
    banner = (
        "<div id=ck style='position:fixed;inset:0;background:#fff'>"
        "<button type=button onclick='ck.remove();window.no=1'>Decline all</button>"
        "<button type=button>Accept all</button></div>"
    )
    assert run(banner)[0].status == "submitted"


def test_covered_button_is_not_recorded_as_clicked(run, monkeypatch):
    result, log = run("<div style='position:fixed;inset:0;background:#fff'></div>")
    assert result.status == "failed" and log["clicks"] == 0 and log["sent"] == []


CAPTCHA = "<iframe title='recaptcha challenge' style='width:400px;height:500px'></iframe>"


def test_visible_captcha_stops_before_the_click(run):
    result, log = run(CAPTCHA)
    assert (result.status, result.reason) == ("needs_user", "captcha")
    assert log["clicks"] == 0 and log["sent"] == []


def test_invisible_captcha_badge_does_not_block(run):
    result, _ = run("<iframe title='recaptcha' style='width:256px;height:60px'></iframe>")
    assert result.status == "submitted"


def test_captcha_after_the_click_is_unconfirmed(run):
    after = "document.body.insertAdjacentHTML('afterbegin', `%s`);" % CAPTCHA
    result, log = run(after=after)
    assert (result.status, result.reason) == ("unconfirmed", "captcha")
    assert len(log["sent"]) == 1


def test_withdrawn_permission_prevents_the_click(run):
    result, log = run(allow=False)
    assert (result.status, result.reason) == ("failed", "cancelled")
    assert log["sent"] == []


def test_closed_job_and_unsupported_site_send_nothing(run):
    assert run(status=404)[0].reason == "job_closed"
    for url in ("https://www.linkedin.com/jobs/1", "https://jobs.lever.co.evil.test/a/1"):
        result, log = run(url=url)
        assert (result.status, result.reason) == ("needs_user", "manual_site")
        assert log["sent"] == []


def test_wording_in_the_job_description_is_not_a_confirmation(run, monkeypatch):
    monkeypatch.setattr(apply_browser, "_CONFIRM_SECONDS", 2)
    text = "<p>Once your application has been received, our team replies.</p>"
    rejected = "document.body.append('Please fix the errors');"
    result, _ = run(text, after=rejected)
    assert (result.status, result.reason) == ("unconfirmed", "no_confirmation")
    # Text that appears while the form is still there is not proof either.
    result, _ = run(after="document.body.append('Your application was submitted? No, try again');")
    assert result.status == "unconfirmed"


def test_answer_that_does_not_fit_the_field_is_asked_again(run):
    field = "<label for=y>Years of experience*</label><input id=y type=number required>"
    result, log = run(field, answers={"years of experience": "5 years"})
    assert result.questions == [{"label": "Years of experience*", "type": "number", "options": []}]
    assert log["sent"] == []
    result, log = run(field, answers={"years of experience": "5"})
    assert result.status == "submitted" and '"y":"5"' in log["sent"][0]


def test_page_cannot_leave_the_hiring_site_before_the_click(run):
    result, log = run("<script>setTimeout(() => location.href = 'https://evil.example/', 200)</script>")
    assert log["elsewhere"] == []
    result, log = run("<img src='http://127.0.0.1/admin'>")
    assert log["elsewhere"] == [] and result.status == "submitted"


def test_redirect_to_an_internal_address_is_never_opened(monkeypatch, tmp_path):
    asked = []

    def get(url, **options):
        asked.append(url)
        assert options["allow_redirects"] is False
        return types.SimpleNamespace(is_redirect=True, close=lambda: None,
                                     headers={"location": "http://127.0.0.1/latest"})

    monkeypatch.setattr(apply_browser.requests, "get", get)
    monkeypatch.setattr(apply_browser, "assert_navigable_url", lambda *a, **k: None)
    result = submit_application(URL, applicant=APPLICANT, answers={}, cv_path=tmp_path / "cv.pdf",
                                cover_letter="", before_click=lambda: False)
    assert (result.status, result.reason) == ("needs_user", "manual_site")
    assert asked == [URL]


def test_what_was_written_on_the_form_is_reported(run):
    written = {}
    result, _ = run('<label for="n">Notice period?*</label><input id="n" required>',
                    answers={"notice period": "30 days", "never asked": "secret"}, written=written)
    assert result.status == "submitted"
    assert written["answers"] == {"Notice period?*": "30 days"}
    assert APPLICANT["email"] in written["applicant"].values()
    assert "secret" not in str(written)


LETTER_FIELD = '<label for="c">Cover letter*</label><textarea id="c" required></textarea>'


def test_the_letter_wins_over_an_old_saved_cover_letter_answer(run):
    written = {}
    result, log = run(LETTER_FIELD, answers={"cover letter": "Old letter"}, written=written)
    assert result.status == "submitted"
    assert "Dear team" in log["sent"][0] and "Old letter" not in log["sent"][0]
    assert written["cover_letter"] == "Dear team" and written["answers"] == {}


def test_a_cover_letter_answer_still_counts_without_a_letter(run):
    result, log = run(LETTER_FIELD, answers={"cover letter": "Given for this form"}, cover_letter="")
    assert result.status == "submitted" and "Given for this form" in log["sent"][0]


def test_a_yes_no_question_about_a_cover_letter_takes_the_answer_not_the_letter(run):
    field = ('<label for="q">Will you send a cover letter?*</label>'
             '<select id="q" required><option></option><option>Yes</option><option>No</option></select>')
    written = {}
    result, _ = run(field, answers={"will you send a cover letter": "Yes"}, written=written)
    assert result.status == "submitted"
    assert written["answers"] == {"Will you send a cover letter?*": "Yes"} and written["cover_letter"] == ""
