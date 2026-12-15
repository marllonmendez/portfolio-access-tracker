import importlib
import sys
from pathlib import Path

import fakeredis
import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

TEST_ENV = {
    "RESEND_API_KEY": "re_test",
    "EMAIL_TO": "owner@example.test",
    "RESEND_FROM": "tracker@example.test",
    "UPSTASH_REDIS_REST_URL": "",  # impede conexão real; o Redis é substituído pelo fakeredis
    "CRON_SECRET": "cron-secret",
    "TRACK_TOKEN": "track-token",
    "ALLOWED_DOMAIN": "portfolio.example.test",
}

ORIGIN = f"https://{TEST_ENV['ALLOWED_DOMAIN']}"
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def load_app(monkeypatch, **overrides):
    """Recarrega o módulo com as variáveis de ambiente de teste (lidas no import)."""
    for key, value in {**TEST_ENV, **overrides}.items():
        monkeypatch.setenv(key, value)
    monkeypatch.setattr("dotenv.load_dotenv", lambda *args, **kwargs: False)
    import app as app_module

    app_module = importlib.reload(app_module)
    app_module.redis_client = fakeredis.FakeRedis(decode_responses=True)
    return app_module


@pytest.fixture
def app_module(monkeypatch):
    return load_app(monkeypatch)


@pytest.fixture
def client(app_module):
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


@pytest.fixture
def visit_headers():
    return {"Origin": ORIGIN, "X-Track-Token": TEST_ENV["TRACK_TOKEN"], "User-Agent": BROWSER_UA}
