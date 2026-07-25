"""Tests for worktracker.mac.browser_url.

The module shells out to `osascript`; we never want to do that under test, so
every case monkeypatches `subprocess.run` to return a fake CompletedProcess
(or raise) and asserts URL parsing + graceful None handling. No real browser or
macOS framework is involved, so these run anywhere.
"""
from __future__ import annotations

import subprocess

import pytest

from worktracker.mac import browser_url


def _fake_run(stdout="", returncode=0):
    """Build a stand-in for subprocess.run that records its argv and returns a
    CompletedProcess with the given stdout / returncode."""
    calls = []

    def run(cmd, *args, **kwargs):
        calls.append((cmd, kwargs))
        return subprocess.CompletedProcess(
            args=cmd, returncode=returncode, stdout=stdout, stderr=""
        )

    run.calls = calls
    return run


def test_chrome_url_parsed(monkeypatch):
    run = _fake_run(stdout="https://example.com/page\n")
    monkeypatch.setattr(browser_url.subprocess, "run", run)
    assert browser_url.active_tab_url("com.google.Chrome") == "https://example.com/page"
    # invoked osascript with timeout=2 and capture, and the Chrome script
    cmd, kwargs = run.calls[0]
    assert cmd[0] == "osascript"
    assert kwargs.get("timeout") == 2
    assert kwargs.get("capture_output") is True
    assert kwargs.get("text") is True
    assert "Google Chrome" in cmd[-1]


def test_safari_url_parsed(monkeypatch):
    run = _fake_run(stdout="https://apple.com\n")
    monkeypatch.setattr(browser_url.subprocess, "run", run)
    assert browser_url.active_tab_url("com.apple.Safari") == "https://apple.com"
    cmd, _ = run.calls[0]
    assert "Safari" in cmd[-1]


@pytest.mark.parametrize(
    "bundle_id",
    ["company.thebrowser.Browser", "com.brave.Browser", "com.microsoft.edgemac"],
)
def test_other_chromium_browsers_parsed(monkeypatch, bundle_id):
    run = _fake_run(stdout="https://docs.example/\n")
    monkeypatch.setattr(browser_url.subprocess, "run", run)
    assert browser_url.active_tab_url(bundle_id) == "https://docs.example/"


def test_non_browser_returns_none_without_subprocess(monkeypatch):
    # An unmapped bundle id must short-circuit and never invoke subprocess.
    def boom(*a, **k):  # pragma: no cover - must not be called
        raise AssertionError("subprocess.run should not run for non-browsers")

    monkeypatch.setattr(browser_url.subprocess, "run", boom)
    assert browser_url.active_tab_url("com.apple.Terminal") is None
    assert browser_url.active_tab_url("") is None


def test_nonzero_returncode_returns_none(monkeypatch):
    run = _fake_run(stdout="https://should-be-ignored", returncode=1)
    monkeypatch.setattr(browser_url.subprocess, "run", run)
    assert browser_url.active_tab_url("com.google.Chrome") is None


def test_empty_stdout_returns_none(monkeypatch):
    run = _fake_run(stdout="   \n")
    monkeypatch.setattr(browser_url.subprocess, "run", run)
    assert browser_url.active_tab_url("com.apple.Safari") is None


def test_timeout_returns_none(monkeypatch):
    def run(cmd, *a, **k):
        raise subprocess.TimeoutExpired(cmd=cmd, timeout=2)

    monkeypatch.setattr(browser_url.subprocess, "run", run)
    assert browser_url.active_tab_url("com.google.Chrome") is None


def test_osascript_missing_returns_none(monkeypatch):
    # e.g. running off-macOS: the binary isn't there.
    def run(cmd, *a, **k):
        raise FileNotFoundError("osascript")

    monkeypatch.setattr(browser_url.subprocess, "run", run)
    assert browser_url.active_tab_url("com.apple.Safari") is None


def test_generic_exception_returns_none(monkeypatch):
    def run(cmd, *a, **k):
        raise OSError("boom")

    monkeypatch.setattr(browser_url.subprocess, "run", run)
    assert browser_url.active_tab_url("com.google.Chrome") is None


def test_module_imports_on_any_os():
    # No top-level framework import; importable and callable everywhere.
    assert callable(browser_url.active_tab_url)
