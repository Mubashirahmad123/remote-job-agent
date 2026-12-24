from pathlib import Path


def test_user_auth_pages_only_call_the_versioned_user_api():
    root = Path(__file__).resolve().parents[1] / "frontend"
    script = (root / "js" / "user-auth.js").read_text(encoding="utf-8")
    assert "/api/user/v1/auth/" in script
    assert "/api/auth/login" not in script
    assert "credentials: 'same-origin'" in script
    assert "localStorage" not in script

    for filename in ("user-login.html", "user-signup.html"):
        page = (root / filename).read_text(encoding="utf-8")
        assert 'js/user-auth.js' in page
        assert 'css/user-auth.css' in page
        assert 'aria-live="polite"' in page

    verify_page = (root / "user-verify-email.html").read_text(encoding="utf-8")
    verify_script = (root / "js" / "user-verify-email.js").read_text(encoding="utf-8")
    assert 'js/user-verify-email.js' in verify_page
    assert 'name="referrer" content="no-referrer"' in verify_page
    assert "fonts.googleapis.com" not in verify_page
    assert "/api/user/v1/auth/verify-email" in verify_script
    assert "localStorage" not in verify_script

    reset_page = (root / "user-password-reset.html").read_text(encoding="utf-8")
    reset_script = (root / "js" / "user-password-reset.js").read_text(encoding="utf-8")
    assert 'js/user-password-reset.js' in reset_page
    assert 'name="referrer" content="no-referrer"' in reset_page
    assert "fonts.googleapis.com" not in reset_page
    assert "/api/user/v1/auth/password-reset" in reset_script
    assert "/api/user/v1/auth/password-reset/confirm" in reset_script
    assert "localStorage" not in reset_script
    login = (root / "user-login.html").read_text(encoding="utf-8")
    assert 'href="/user-password-reset.html"' in login

    onboarding = (root / "user-onboarding.html").read_text(encoding="utf-8")
    onboarding_script = (root / "js" / "user-onboarding.js").read_text(encoding="utf-8")
    assert 'js/user-onboarding.js' in onboarding
    assert "/api/user/v1/profile" in onboarding_script
    assert "X-CSRF-Token" in onboarding_script
    assert "localStorage" not in onboarding_script

    settings = (root / "user-settings.html").read_text(encoding="utf-8")
    settings_script = (root / "js" / "user-settings.js").read_text(encoding="utf-8")
    assert 'type="password"' in settings
    assert "/api/user/v1/settings/integrations" in settings_script
    assert "/api/user/v1/settings/sessions" in settings_script
    assert "X-CSRF-Token" in settings_script
    assert "localStorage" not in settings_script
