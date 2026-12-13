# -*- coding: utf-8 -*-
"""Version consistency check across pyproject.toml, hippo.__version__, and CHANGELOG.md."""
from __future__ import annotations

import tomllib
from pathlib import Path

import hippo

ROOT = Path(__file__).resolve().parent.parent


def test_pyproject_and_package_version_match():
    data = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    assert data["project"]["name"] == "hippo-proxy"
    assert data["project"]["version"] == hippo.__version__


def test_changelog_mentions_current_version():
    changelog = (ROOT / "CHANGELOG.md").read_text(encoding="utf-8")
    assert f"## {hippo.__version__}" in changelog
