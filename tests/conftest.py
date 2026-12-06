import glob
import os
import sys

import pytest
import yaml

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from jobbot.config import load_profile  # noqa: E402
from jobbot.models import Job  # noqa: E402


@pytest.fixture(autouse=True)
def _no_ambient_ai_keys(monkeypatch):
    """Keys in the machine's environment (a CI GITHUB_TOKEN, a developer's GEMINI_API_KEY) add free
    AI providers to the chain; tests that care set them explicitly."""
    for var in ("GITHUB_TOKEN", "GEMINI_API_KEY", "GROQ_API_KEY", "OPENROUTER_API_KEY", "JOBBOT_LLM",
                "JOBBOT_IMAP_USER", "JOBBOT_IMAP_PASSWORD"):
        monkeypatch.delenv(var, raising=False)


@pytest.fixture
def profile():
    return load_profile(demo=True)


@pytest.fixture
def job():
    return Job("greenhouse", "123", "Initech", "Senior Backend Engineer", "Remote - United States",
               "https://boards.greenhouse.io/initech/jobs/123",
               "We need a backend engineer fluent in Python, PostgreSQL, Kafka and Kubernetes. Rust and Elixir are a plus.",
               remote=True, board="initech")


@pytest.fixture(scope="session")
def browser():
    from playwright.sync_api import sync_playwright
    exe = os.environ.get("JOBBOT_CHROMIUM")
    if not exe:  # sandbox images ship the browser outside Playwright's default cache
        found = glob.glob("/opt/pw-browsers/chromium-*/chrome-linux*/chrome")
        exe = found[0] if found and not glob.glob(os.path.expanduser("~/.cache/ms-playwright/chromium*")) else None
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=exe)
        yield b
        b.close()
