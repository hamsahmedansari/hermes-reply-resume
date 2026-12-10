"""Load the plugin module from the repo root without any Hermes install."""
import importlib.util
import pathlib
import sys

import pytest

ROOT = pathlib.Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def rr():
    spec = importlib.util.spec_from_file_location("hermes_reply_resume", ROOT / "__init__.py")
    mod = importlib.util.module_from_spec(spec)
    sys.modules["hermes_reply_resume"] = mod
    spec.loader.exec_module(mod)
    return mod
