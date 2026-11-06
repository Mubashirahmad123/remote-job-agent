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
