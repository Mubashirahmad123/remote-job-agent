"""Fill and submit one public application form in a server-side browser.

Every value comes from the user's own saved details or answers. A required
field with no answer, a CAPTCHA, or a value that did not stick stops the attempt
before the submit click and is handed back to the user. Nothing here tries to
solve or avoid bot detection.
"""

from __future__ import annotations

import re
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin, urlsplit

import requests

from api.user_product.ats import APPLY_HOSTS, application_url, detect_platform
from tools.url_guard import UrlRejected, assert_navigable_url, check_navigable_url

_SUBMIT = re.compile(r"^\s*submit( your)?( application)?\s*$", re.I)
_DECLINE = re.compile(r"^\s*(decline|reject|deny)( all| non-essential)?\s*$", re.I)
_CONFIRMED_URL = re.compile(r"/(confirmation|thanks|thank-you)(/|$)", re.I)
_CONFIRMED_TEXT = re.compile(
    r"thank you for applying|application (has been |was )?(successfully )?(submitted|received)"
    r"|we('ve| have) received your application",
    re.I,
)
# Label pattern -> applicant detail. Order matters: specific names come first.
_DETAILS = (
    (re.compile(r"^(legal )?first name|^given name", re.I), "first_name"),
    (re.compile(r"^(legal )?last name|^surname|^family name", re.I), "last_name"),
    (re.compile(r"^(full |your |legal )?name$|^full (legal )?name", re.I), "full_name"),
    (re.compile(r"^e-?mail( address)?$|^your e-?mail", re.I), "email"),
    (re.compile(r"^(mobile |cell )?(phone|telephone)( number)?$|^mobile( number)?$", re.I), "phone"),
    (re.compile(r"linkedin", re.I), "linkedin"),
    (re.compile(r"github", re.I), "github"),
    (re.compile(r"^(personal )?(website|portfolio)( url)?$", re.I), "website"),
    (re.compile(r"^(current )?location( \(city\))?$|^city$", re.I), "location"),
    (re.compile(r"^country$", re.I), "country"),
)
_CONFIRM_SECONDS = 25
# Often enforced only after submit, so an unanswered one is always asked.
_CONSENT = re.compile(r"\b(consent|agree|privacy|terms|acknowledge|certify)\b", re.I)
_COVER = re.compile(r"cover letter", re.I)
_LETTER_TYPES = ("text", "textarea")  # a "Yes/No" question about a letter is not one
_RESUME = re.compile(r"resume|résumé|\bcv\b", re.I)

_FIELDS_JS = r"""() => {
  const clean = v => (v || '').replace(/\s+/g, ' ').trim();
  const byIds = v => clean((v || '').split(' ').map(i => document.getElementById(i)?.innerText || '').join(' '));
  const own = e => clean(e.labels && e.labels[0] ? e.labels[0].innerText : '')
    || byIds(e.getAttribute('aria-labelledby')) || clean(e.getAttribute('aria-label'));
  const group = e => {
    const box = e.closest('fieldset,[role=radiogroup],[role=group],.application-question,.custom-question');
    const named = box && (clean(box.querySelector('legend,.application-label,.text')?.innerText)
      || byIds(box.getAttribute('aria-labelledby')) || clean(box.getAttribute('aria-label')));
    if (named) return named;
    // No marked-up title: use the nearest text around the whole group, less its options.
    const peers = e.name ? [...document.getElementsByName(e.name)] : [e];
    const options = peers.flatMap(p => [...(p.labels || [])].map(l => clean(l.innerText)));
    for (let node = e.parentElement, up = 0; node && node.tagName !== 'FORM' && up < 6; node = node.parentElement, up++) {
      if (!peers.every(p => node.contains(p))) continue;
      const rest = (node.innerText || '').split('\n').map(clean)
        .filter(line => line && !options.includes(line)
          && line.replace(/\s/g, '') !== options.join('').replace(/\s/g, '') && !/^(yes|no|yes\s*no)$/i.test(line));
      if (rest.length) return rest[0];
    }
    return '';
  };
  // Some forms draw a Yes/No question as two buttons over a hidden checkbox.
  const yesNo = e => {
    if (e.type !== 'checkbox' || !e.parentElement) return false;
    const names = [...e.parentElement.querySelectorAll('button')].map(b => clean(b.innerText).toLowerCase());
    return names.length === 2 && names.includes('yes') && names.includes('no');
  };
  const out = [];
  document.querySelectorAll('input,select,textarea').forEach((e, i) => {
    const type = e.tagName === 'INPUT' ? (e.type || 'text') : e.tagName.toLowerCase();
    if (['hidden', 'submit', 'button', 'search', 'image', 'reset'].includes(type) || e.disabled) return;
    const shown = !!(e.offsetWidth || e.offsetHeight || e.getClientRects().length);
    if (yesNo(e)) {
      e.parentElement.setAttribute('data-rja-field', String(i));
      out.push({id: String(i), type: 'yesno', label: group(e), group: '', name: '', key: e.name || '',
        combobox: false, required: true, options: ['Yes', 'No']});
      return;
    }
    const choice = type === 'radio' || type === 'checkbox';
    if (!shown && type !== 'file' && !choice) return;
    const label = own(e), title = choice ? group(e) : '';
    const required = e.required || e.getAttribute('aria-required') === 'true'
      || /[*\u2731]\s*$|^\s*[*\u2731]/.test(title || label);
    // React-select renders an unlabelled twin only to trigger native validation.
    if (!label && !choice && type !== 'file') return;
    e.setAttribute('data-rja-field', String(i));
    out.push({id: String(i), type, label, group: title, name: e.name || '', key: e.name || e.id || '',
      combobox: e.getAttribute('role') === 'combobox', required,
      options: type === 'select' ? [...e.options].map(o => clean(o.text)).filter(Boolean) : []});
  });
  return out;
}"""
_CHALLENGE_JS = r"""() => [...document.querySelectorAll('iframe')].some(f => {
  const about = (f.title + ' ' + f.src).toLowerCase(), box = f.getBoundingClientRect();
  const seen = box.width > 150 && box.height > 150 && box.bottom > 0 && getComputedStyle(f).visibility !== 'hidden';
  return seen && /captcha|challenge|turnstile/.test(about);
})"""


@dataclass
class ApplyResult:
    status: str  # submitted | needs_user | failed | unconfirmed
    reason: str | None = None
    questions: list[dict[str, Any]] = field(default_factory=list)


def question_key(label: str) -> str:
    """Normalise a label so one saved answer works on every form that asks it."""
    text = re.sub(r"[*\u2731]|\((optional|required)\)", " ", label[:300], flags=re.I)
    return re.sub(r"\s+", " ", text).strip(" :?").casefold()


def asks_for_letter(label: str, kind: str = "textarea") -> bool:
    """Whether this is a field to write the cover letter itself in."""
    return kind in _LETTER_TYPES and bool(_COVER.search(label))


def without_letters(answers: dict[str, str]) -> dict[str, str]:
    """Drop letters saved as answers: each was written for one employer. "Yes" and "no" stay."""
    return {key: text for key, text in answers.items()
            if not asks_for_letter(key) or text.casefold() in ("yes", "no")}


class _Stop(Exception):
    def __init__(self, result: ApplyResult) -> None:
        self.result = result


def _detail(label: str, applicant: dict[str, str]) -> str:
    text = re.sub(r"[*\u2731]", "", label).strip()
    for pattern, key in _DETAILS:
        if pattern.search(text):
            if key == "full_name":
                parts = (applicant.get("first_name"), applicant.get("last_name"))
                return " ".join(part.strip() for part in parts if part and part.strip())
            return (applicant.get(key) or "").strip()
    return ""


def _option_texts(page, locator) -> list[str]:
    """Open a combobox and list what it offers, leaving it closed and unchanged."""
    locator.click()
    options = page.locator("[role=option]:visible")
    try:
        options.first.wait_for(timeout=3000)
        texts = [text.strip() for text in options.all_inner_texts()[:60]]
    except Exception:
        texts = []
    locator.press("Escape")
    return [text for text in texts if text]


def _choose_option(page, locator, value: str) -> bool:
    locator.click()
    locator.fill(value)
    options = page.locator("[role=option]:visible")
    wanted = value.strip().casefold()
    try:
        options.first.wait_for(timeout=4000)
        texts = [text.strip().casefold() for text in options.all_inner_texts()[:60]]
    except Exception:
        texts = []
    matches = [i for i, text in enumerate(texts) if text == wanted] or [
        # "India" also means the country picker's "India +91", if nothing else fits.
        i for i, text in enumerate(texts) if re.fullmatch(re.escape(wanted) + r"\s*\(?\+\d+\)?", text)
    ]
    if len(matches) != 1:
        locator.fill("")
        locator.press("Escape")
        return False
    options.nth(matches[0]).click()
    return True


def _decline_cookies(page) -> None:
    """Refuse optional cookies when a banner could cover the form."""
    button = page.get_by_role("button", name=_DECLINE)
    if button.count() and button.first.is_visible():
        button.first.click()


def _fill_form(page, *, applicant, answers, cv_path: Path, cover_letter: str, written: dict[str, Any]) -> None:
    """Fill everything that is known; raise _Stop when the user must answer.

    ``written`` collects each value put on the form, under the form's own label.
    """
    fields = page.evaluate(_FIELDS_JS)
    locate = lambda item: page.locator(f"[data-rja-field='{item['id']}']")

    # The CV goes first: several platforms parse it and overwrite other fields.
    files = [item for item in fields if item["type"] == "file"]
    named = [f for f in files if _RESUME.search(f"{f['label']} {f['key']}") and not _COVER.search(f["key"])]
    resume = named or (files if len(files) == 1 else [])
    if not resume:
        raise _Stop(ApplyResult("needs_user", "cv_field_not_found"))
    locate(resume[0]).set_input_files(str(cv_path))
    page.wait_for_timeout(2500)
    upload = locate(resume[0])
    if cv_path.name not in page.content() and not (
        upload.count() and upload.evaluate("e => !!(e.files && e.files.length)")
    ):
        raise _Stop(ApplyResult("needs_user", "cv_not_accepted"))

    # Re-read: attaching a file can redraw the form.
    fields = [item for item in page.evaluate(_FIELDS_JS) if item["type"] != "file"]
    questions: dict[str, dict[str, Any]] = {}

    def ask(label: str, kind: str, options: list[str]) -> None:
        if not question_key(label):
            raise _Stop(ApplyResult("needs_user", "unreadable_question"))
        questions.setdefault(question_key(label), {"label": label[:300], "type": kind, "options": options[:60]})

    def took(label: str, value: str) -> None:
        if cover_letter and value == cover_letter and _COVER.search(label):
            written["cover_letter"] = value
        elif answers.get(question_key(label)):
            written["answers"][label[:300]] = value
        elif _detail(label, applicant):
            written["applicant"][label[:300]] = value

    groups: dict[str, list[dict[str, Any]]] = {}
    filled: list[tuple[Any, str]] = []
    for item in fields:
        if item["type"] in ("radio", "checkbox"):
            groups.setdefault(item["name"] or item["id"], []).append(item)
            continue
        label = item["label"]
        # This job's own letter comes before an answer saved from another form.
        letter = cover_letter if asks_for_letter(label, "" if item["combobox"] else item["type"]) else ""
        value = letter or answers.get(question_key(label)) or _detail(label, applicant)
        if not value and _COVER.search(label):
            value = cover_letter
        if not value:
            if item["required"]:
                options = _option_texts(page, locate(item)) if item["combobox"] else item["options"]
                kind = "select" if item["combobox"] or item["type"] == "select" else item["type"]
                ask(label, kind, options)
            continue
        locator = locate(item)
        if item["type"] == "yesno":
            if value.casefold() in ("yes", "no"):
                locator.get_by_role("button", name=value, exact=False).click()
                took(label, value)
            else:
                ask(label, "yesno", item["options"])
            continue
        if item["type"] == "select":
            option = next((o for o in item["options"] if o.casefold() == value.strip().casefold()), None)
            if option is not None:
                locator.select_option(label=option)
                took(label, option)
            elif item["required"]:
                ask(label, "select", item["options"])
        elif item["combobox"]:
            if _choose_option(page, locator, value):
                took(label, value)
            elif item["required"]:
                ask(label, "select", _option_texts(page, locator))
        else:
            try:
                locator.fill(value)
            except Exception:
                # For example "5 years" in a number field: ask again, never guess.
                if item["required"]:
                    ask(label, item["type"], [])
                continue
            filled.append((locator, value))
            took(label, value)

    for members in groups.values():
        title = members[0]["group"] or (members[0]["label"] if len(members) == 1 else "")
        single = len(members) == 1 and members[0]["type"] == "checkbox"
        options = ["Yes", "No"] if single else [item["label"] for item in members]
        answer = answers.get(question_key(title), "")
        wanted = {part.strip().casefold() for part in answer.split("|") if part.strip()}
        if single:
            if wanted == {"yes"}:
                locate(members[0]).check(force=True)
                took(title, "Yes")
            elif members[0]["required"] or (not wanted and _CONSENT.search(title)):
                ask(title, "choice", options)
            continue
        chosen = [item for item in members if item["label"].casefold() in wanted]
        for item in chosen:
            locate(item).check(force=True)
        if chosen:
            took(title, ", ".join(item["label"] for item in chosen))
        if not chosen and any(item["required"] for item in members):
            kind = "choices" if members[0]["type"] == "checkbox" else "choice"
            ask(title, kind, options)

    if questions:
        raise _Stop(ApplyResult("needs_user", "questions", list(questions.values())))
    for locator, value in filled:
        digits = re.sub(r"\D", "", value)
        seen = locator.input_value()
        same = seen.strip() == value.strip() or (
            len(digits) >= 7 and digits[-7:] in re.sub(r"\D", "", seen)
        )
        if not same and " ".join(seen.split()) != " ".join(value.split()):
            raise _Stop(ApplyResult("needs_user", "value_not_kept"))


def _says_received(page) -> bool:
    return bool(_CONFIRMED_TEXT.search(page.locator("body").inner_text(timeout=2000)))


def _confirmed(page, *, text_counts: bool) -> bool:
    """Whether the site itself now says the application arrived.

    A job description may contain the same words, so text counts only if it was
    absent before the click and the form is gone.
    """
    if _CONFIRMED_URL.search(urlsplit(page.url).path):
        return True
    return text_counts and _says_received(page) and not page.get_by_role("button", name=_SUBMIT).count()


def _on_apply_host(url: str) -> bool:
    return (urlsplit(url).hostname or "").lower() in APPLY_HOSTS


def _final_url(url: str) -> str | None:
    """Follow redirects by hand, so the browser is never sent to an unchecked host."""
    for _ in range(5):
        if detect_platform(url) is None:
            return None
        assert_navigable_url(url, resolve=True)
        response = requests.get(url, allow_redirects=False, timeout=15, stream=True)
        response.close()
        if not response.is_redirect:
            return url
        url = urljoin(url, response.headers["location"])
    return None


def submit_application(
    url: str,
    *,
    applicant: dict[str, str],
    answers: dict[str, str],
    cv_path: Path,
    cover_letter: str,
    before_click: Callable[[], bool],
    written: dict[str, Any] | None = None,
    prepare_context: Callable[[Any], None] | None = None,
) -> ApplyResult:
    """Run one attempt. ``before_click`` must durably record that a click follows.

    ``written``, when given, holds the values on the form by the time it is called.
    Once it has returned True the application may have been sent, so every
    outcome that is not a visible confirmation is ``unconfirmed``.
    """
    if detect_platform(url) is None:
        return ApplyResult("needs_user", "manual_site")
    clicked = False

    def guard(route) -> None:
        """Keep the page on the hiring site, and every request off internal addresses."""
        request = route.request
        leaving = request.is_navigation_request() and request.frame.parent_frame is None
        if (leaving and not clicked and not _on_apply_host(request.url)) or (
            request.url.startswith("http") and check_navigable_url(request.url)
        ):
            route.abort()
        else:
            route.fallback()

    from playwright.sync_api import sync_playwright

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                context = browser.new_context(service_workers="block")
                if prepare_context is not None:
                    prepare_context(context)
                context.route("**/*", guard)
                page = context.new_page()
                page.set_default_timeout(15000)
                target = _final_url(application_url(url))
                if target is None:
                    return ApplyResult("needs_user", "manual_site")
                assert_navigable_url(target, resolve=True)
                response = page.goto(target, wait_until="domcontentloaded", timeout=30000)
                if response is None or response.status in (404, 410):
                    return ApplyResult("failed", "job_closed")
                if response.status >= 400:
                    return ApplyResult("failed", "site_error")
                try:
                    page.locator("input[type=file]").first.wait_for(state="attached", timeout=15000)
                except Exception:
                    return ApplyResult("failed", "form_not_found")
                page.wait_for_timeout(1000)
                _decline_cookies(page)
                if not _on_apply_host(page.url):
                    return ApplyResult("needs_user", "manual_site")
                on_form: dict[str, Any] = {"applicant": {}, "answers": {}, "cover_letter": ""}
                _fill_form(page, applicant=applicant, answers=answers,
                           cv_path=cv_path, cover_letter=cover_letter, written=on_form)
                if written is not None:
                    written.update(on_form)
                if page.evaluate(_CHALLENGE_JS):
                    return ApplyResult("needs_user", "captcha")
                button = page.get_by_role("button", name=_SUBMIT)
                if button.count() != 1 or not button.is_enabled():
                    return ApplyResult("needs_user", "submit_not_found")
                if not _on_apply_host(page.url):
                    return ApplyResult("needs_user", "manual_site")
                # Prove the button can be clicked before recording that it was.
                button.click(trial=True)
                text_counts = not _says_received(page)
                if not before_click():
                    return ApplyResult("failed", "cancelled")
                clicked = True
                button.click()
                for _ in range(_CONFIRM_SECONDS):
                    page.wait_for_timeout(1000)
                    if _confirmed(page, text_counts=text_counts):
                        return ApplyResult("submitted")
                    if page.evaluate(_CHALLENGE_JS):
                        return ApplyResult("unconfirmed", "captcha")
                return ApplyResult("unconfirmed", "no_confirmation")
            finally:
                browser.close()
    except _Stop as stop:
        return stop.result
    except UrlRejected:
        return ApplyResult("failed", "unsafe_url")
    except Exception as exc:
        print(f"[user-apply] browser attempt failed: {type(exc).__name__}", flush=True)
        return ApplyResult("unconfirmed" if clicked else "failed", "browser_error")
