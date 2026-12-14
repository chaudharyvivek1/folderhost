"""FOLDERHOST_BROWSER: the path an agent drives for a screenshot.

A wrong path stays visible rather than being quietly replaced by a different
browser - "it used the one I did not choose" is a worse surprise than "it says
my path is wrong".
"""
from __future__ import annotations

import os
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from folderhost.api import create_app
from folderhost.config import Config, resolve_browser


def test_a_configured_path_is_returned_even_if_it_does_not_exist(tmp_path):
    missing = str(tmp_path / "msedge.exe")
    assert resolve_browser(missing) == missing


def test_quotes_around_the_path_are_trimmed(tmp_path):
    exe = tmp_path / "chrome.exe"
    exe.write_text("", encoding="utf-8")
    assert resolve_browser(f'"{exe}"') == str(exe)


def test_an_empty_setting_falls_back_to_detection():
    found = resolve_browser(None)
    # either a real browser on this machine, or nothing - never a guess
    assert found == "" or Path(found).exists()


def test_info_reports_the_browser_and_whether_it_is_usable(tmp_path):
    box = tmp_path / "box"
    box.mkdir()
    exe = tmp_path / "msedge.exe"
    exe.write_text("", encoding="utf-8")
    client = TestClient(create_app(Config(root=box, token="t" * 16,
                                          approvals=False, browser=str(exe))))
    body = client.post("/info", json={},
                       headers={"Authorization": "Bearer " + "t" * 16}).json()
    assert body["browser"]["path"] == str(exe)
    assert body["browser"]["source"] == "FOLDERHOST_BROWSER"
    assert body["browser"]["usable"] is True


def test_a_wrong_path_is_reported_as_unusable_with_a_hint(tmp_path):
    box = tmp_path / "box"
    box.mkdir()
    client = TestClient(create_app(Config(root=box, token="t" * 16,
                                          approvals=False,
                                          browser=str(tmp_path / "nope.exe"))))
    body = client.post("/info", json={},
                       headers={"Authorization": "Bearer " + "t" * 16}).json()
    assert body["browser"]["usable"] is False
    assert "not there" in body["browser"]["hint"]


def test_no_browser_anywhere_says_so(tmp_path, monkeypatch):
    import folderhost.config as config_module
    monkeypatch.setattr(config_module, "BROWSER_CANDIDATES", ())
    monkeypatch.setattr(config_module.shutil, "which", lambda name: None)
    box = tmp_path / "box"
    box.mkdir()
    client = TestClient(create_app(Config(root=box, token="t" * 16,
                                          approvals=False)))
    body = client.post("/info", json={},
                       headers={"Authorization": "Bearer " + "t" * 16}).json()
    assert body["browser"]["path"] == ""
    assert body["browser"]["source"] == "none"
    assert "FOLDERHOST_BROWSER" in body["browser"]["hint"]
