"""Shared pytest fixtures.

Matplotlib's config and cache directory is pointed at a temporary directory for the whole
session, so the tests never read or write the user's real font cache and do not depend on
whether that cache already exists.
"""
from __future__ import annotations

import os

import pytest


@pytest.fixture(scope="session", autouse=True)
def isolated_mplconfig(tmp_path_factory):
    cfg = tmp_path_factory.mktemp("mplconfig")
    old = os.environ.get("MPLCONFIGDIR")
    os.environ["MPLCONFIGDIR"] = str(cfg)
    yield cfg
    if old is None:
        os.environ.pop("MPLCONFIGDIR", None)
    else:
        os.environ["MPLCONFIGDIR"] = old
