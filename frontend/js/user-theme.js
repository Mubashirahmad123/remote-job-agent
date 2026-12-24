(function () {
  'use strict';

  var KEY = 'rja-user-theme';
  var DEFAULT_THEME = 'light';
  var root = document.documentElement;

  function readStored() {
    try {
      var value = window.localStorage.getItem(KEY);
      return value === 'dark' || value === 'light' ? value : null;
    } catch (_) {
      return null;
    }
  }

  function current() {
    return root.getAttribute('data-user-theme') === 'dark' ? 'dark' : 'light';
  }

  function updateThemeColor(theme) {
    var meta = document.querySelector('meta[name="theme-color"]');
    if (!meta) return;
    var canvas = getComputedStyle(root).getPropertyValue('--ua-canvas').trim();
    meta.setAttribute('content', canvas || (theme === 'dark' ? '#101914' : '#eef3ef'));
  }

  function apply(theme) {
    root.setAttribute('data-user-theme', theme);
    var nextLabel = theme === 'dark' ? 'Use light mode' : 'Use dark mode';
    var buttons = document.querySelectorAll('[data-user-theme-toggle]');
    buttons.forEach(function (button) {
      button.setAttribute('aria-label', nextLabel);
      button.setAttribute('title', nextLabel);
      button.setAttribute('aria-pressed', theme === 'dark' ? 'true' : 'false');
      var label = button.querySelector('[data-user-theme-label]');
      if (label) label.textContent = nextLabel;
      var lightIcon = button.querySelector('[data-theme-icon="light"]');
      var darkIcon = button.querySelector('[data-theme-icon="dark"]');
      if (lightIcon) {
        if (theme === 'dark') lightIcon.removeAttribute('hidden');
        else lightIcon.setAttribute('hidden', '');
      }
      if (darkIcon) {
        if (theme === 'dark') darkIcon.setAttribute('hidden', '');
        else darkIcon.removeAttribute('hidden');
      }
    });
    updateThemeColor(theme);
  }

  function set(theme) {
    apply(theme);
    try {
      window.localStorage.setItem(KEY, theme);
    } catch (_) {
      // The current page still reflects the choice when storage is disabled.
    }
  }

  function wireToggles() {
    apply(current());
    document.querySelectorAll('[data-user-theme-toggle]').forEach(function (button) {
      if (button.dataset.wired) return;
      button.dataset.wired = 'true';
      button.addEventListener('click', function () {
        set(current() === 'dark' ? 'light' : 'dark');
      });
    });
  }

  apply(readStored() || DEFAULT_THEME);
  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', wireToggles, { once: true });
  } else {
    wireToggles();
  }
})();
