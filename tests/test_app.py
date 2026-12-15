from datetime import datetime, timedelta, timezone

import pytest

from tests.conftest import BROWSER_UA, ORIGIN, load_app

BRT = timezone(timedelta(hours=-3))


def today_keys():
    date = datetime.now(timezone.utc).astimezone(BRT).strftime("%Y-%m-%d")
    return f"portfolio:count:{date}", f"portfolio:log:{date}"


def yesterday_str():
    return (datetime.now(timezone.utc).astimezone(BRT) - timedelta(days=1)).strftime("%Y-%m-%d")


# ---------- helpers ----------


class TestIsValidOrigin:
    def test_accepts_the_allowed_domain(self, app_module):
        assert app_module.is_valid_origin(ORIGIN)
        assert app_module.is_valid_origin(f"{ORIGIN}/projects?x=1")

    @pytest.mark.parametrize(
        "origin",
        [
            None,
            "",
            "https://evil.test",
            "https://portfolio.example.test.evil.test",
            "https://evilportfolio.example.test",
            "not a url",
        ],
    )
    def test_rejects_other_origins(self, app_module, origin):
        assert not app_module.is_valid_origin(origin)


class TestIdentificarBot:
    def test_real_browser_is_not_a_bot(self, app_module):
        assert not app_module.identificar_bot(BROWSER_UA)

    @pytest.mark.parametrize(
        "ua",
        [
            "",
            None,
            "Googlebot/2.1 (+http://www.google.com/bot.html)",
            "curl/8.4.0",
            "python-requests/2.32",
            "Mozilla/5.0 (X11; Linux x86_64) HeadlessChrome/120.0 Safari/537.36",
            "Mozilla/5.0 Chrome-Lighthouse",
        ],
    )
    def test_detects_bots(self, app_module, ua):
        assert app_module.identificar_bot(ua)


class TestRateLimit:
    def test_blocks_after_the_limit(self, app_module):
        results = [app_module.is_rate_limited("1.1.1.1", max_requests=3) for _ in range(4)]
        assert results == [False, False, False, True]

    def test_limits_are_per_ip(self, app_module):
        for _ in range(3):
            app_module.is_rate_limited("1.1.1.1", max_requests=3)
        assert not app_module.is_rate_limited("2.2.2.2", max_requests=3)

    def test_sets_expiration_on_the_key(self, app_module):
        app_module.is_rate_limited("1.1.1.1", window_seconds=60)
        assert 0 < app_module.redis_client.ttl("ratelimit:1.1.1.1") <= 60

    def test_does_not_extend_the_window(self, app_module):
        app_module.is_rate_limited("1.1.1.1", window_seconds=60)
        app_module.redis_client.expire("ratelimit:1.1.1.1", 10)
        app_module.is_rate_limited("1.1.1.1", window_seconds=60)
        assert app_module.redis_client.ttl("ratelimit:1.1.1.1") <= 10

    def test_fails_open_without_redis(self, app_module):
        app_module.redis_client = None
        assert not app_module.is_rate_limited("1.1.1.1")


# ---------- POST /track-visit ----------


class TestTrackVisit:
    def test_registers_a_visit(self, client, app_module, visit_headers):
        response = client.post("/track-visit", headers=visit_headers)
        assert response.status_code == 204

        count_key, log_key = today_keys()
        assert app_module.redis_client.get(count_key) == "1"
        assert sum(int(v) for v in app_module.redis_client.hgetall(log_key).values()) == 1
        assert app_module.redis_client.ttl(count_key) > 0
        assert app_module.redis_client.ttl(log_key) > 0

    def test_accepts_referer_when_origin_is_missing(self, client, visit_headers):
        headers = {**visit_headers, "Referer": f"{ORIGIN}/about"}
        del headers["Origin"]
        assert client.post("/track-visit", headers=headers).status_code == 204

    def test_rejects_unknown_origin(self, client, app_module, visit_headers):
        response = client.post("/track-visit", headers={**visit_headers, "Origin": "https://evil.test"})
        assert response.status_code == 403
        assert app_module.redis_client.get(today_keys()[0]) is None

    @pytest.mark.parametrize("token", [None, "", "wrong"])
    def test_rejects_invalid_token(self, client, visit_headers, token):
        headers = dict(visit_headers)
        if token is None:
            del headers["X-Track-Token"]
        else:
            headers["X-Track-Token"] = token
        assert client.post("/track-visit", headers=headers).status_code == 401

    def test_disabled_when_track_token_is_missing(self, monkeypatch, visit_headers):
        module = load_app(monkeypatch, TRACK_TOKEN="")
        client = module.app.test_client()
        assert client.post("/track-visit", headers=visit_headers).status_code == 503

    def test_ignores_bots_without_counting(self, client, app_module, visit_headers):
        response = client.post("/track-visit", headers={**visit_headers, "User-Agent": "Googlebot/2.1"})
        assert response.status_code == 200
        assert app_module.redis_client.get(today_keys()[0]) is None

    def test_returns_503_without_redis(self, client, app_module, visit_headers):
        app_module.redis_client = None
        assert client.post("/track-visit", headers=visit_headers).status_code == 503

    def test_rate_limited_visits_are_not_counted(self, client, app_module, visit_headers):
        headers = {**visit_headers, "X-Forwarded-For": "9.9.9.9, 10.0.0.1"}
        for _ in range(12):
            client.post("/track-visit", headers=headers)
        assert app_module.redis_client.get(today_keys()[0]) == "10"
        assert app_module.redis_client.get("ratelimit:9.9.9.9") == "12"

    def test_only_post_is_allowed(self, client):
        assert client.get("/track-visit").status_code == 405


# ---------- POST /send-report ----------


class TestSendReport:
    AUTH = {"Authorization": "Bearer cron-secret"}

    @pytest.fixture
    def sent(self, monkeypatch, app_module):
        emails = []
        monkeypatch.setattr(app_module.resend.Emails, "send", lambda params: emails.append(params))
        return emails

    def test_sends_yesterdays_report(self, client, app_module, sent):
        date = yesterday_str()
        app_module.redis_client.set(f"portfolio:count:{date}", 3)
        app_module.redis_client.hset(f"portfolio:log:{date}", mapping={"18:30": 2, "09:15": 1})

        response = client.post("/send-report", headers=self.AUTH)

        assert response.status_code == 200
        assert len(sent) == 1
        email = sent[0]
        report_date = datetime.strptime(date, "%Y-%m-%d").strftime("%d/%m/%Y")
        assert email["to"] == ["owner@example.test"]
        assert email["subject"] == f"[Portfolio] Relatório de Acessos - {report_date}"
        html = email["html"]
        assert "09:15" in html and "18:30" in html
        assert html.index("09:15") < html.index("18:30")

    def test_sends_an_empty_report_when_there_were_no_visits(self, client, sent):
        assert client.post("/send-report", headers=self.AUTH).status_code == 200
        assert len(sent) == 1

    @pytest.mark.parametrize("header", [None, "Bearer wrong", "cron-secret", "Bearer "])
    def test_rejects_invalid_secret(self, client, sent, header):
        headers = {} if header is None else {"Authorization": header}
        assert client.post("/send-report", headers=headers).status_code == 401
        assert sent == []

    def test_disabled_when_cron_secret_is_missing(self, monkeypatch):
        module = load_app(monkeypatch, CRON_SECRET="")
        emails = []
        monkeypatch.setattr(module.resend.Emails, "send", lambda params: emails.append(params))
        response = module.app.test_client().post("/send-report")
        assert response.status_code == 503
        assert emails == []

    def test_returns_500_when_resend_fails(self, client, monkeypatch, app_module):
        def boom(params):
            raise RuntimeError("resend down")

        monkeypatch.setattr(app_module.resend.Emails, "send", boom)
        assert client.post("/send-report", headers=self.AUTH).status_code == 500

    def test_returns_500_when_resend_is_not_configured(self, monkeypatch):
        module = load_app(monkeypatch, RESEND_API_KEY="")
        response = module.app.test_client().post("/send-report", headers=self.AUTH)
        assert response.status_code == 500

    def test_returns_503_without_redis(self, client, app_module, sent):
        app_module.redis_client = None
        assert client.post("/send-report", headers=self.AUTH).status_code == 503
