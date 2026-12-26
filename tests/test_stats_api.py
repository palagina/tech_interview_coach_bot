"""Tests for GET /api/stats (admin/app.py) — auth and response shape.

The DB aggregate query (admin.queries.api_stats) is monkeypatched; these
tests cover the endpoint contract: fail-closed auth and aggregate-only
shape with no user-identifying fields.
"""

import os

# admin.app asserts secure secrets at import time; bypass for tests only.
os.environ.setdefault("ALLOW_INSECURE_SECRETS", "1")

import pytest
from fastapi.testclient import TestClient

import admin.app as admin_app

SAMPLE_STATS = {
    "generated_at": "2026-12-26T08:00:00+00:00",
    "totals": {
        "users": 10,
        "sessions": 12,
        "answers": 40,
        "subscribers": 2,
        "paywall_hits": 5,
        "users_with_answer": 8,
        "users_completed_session": 6,
        "referred_users": 0,
    },
    "last_7d": {
        "new_users": 3,
        "sessions": 4,
        "answers": 15,
        "active_users": 3,
    },
    "last_30d": {
        "new_users": 9,
        "sessions": 11,
        "answers": 38,
        "active_users": 8,
        "users_with_answer": 7,
        "users_completed_session": 5,
        "referred_users": 0,
        "website_starts": 20,
        "feedback_count": 1,
        "research_surveys": 2,
    },
    "events_30d": {"new_user": 9, "website_start": 20, "paywall_hit": 5},
    "website_sources_30d": [{"source": "web_nav", "starts": 20}],
}

FORBIDDEN_KEYS = {
    "id",
    "user_id",
    "telegram_id",
    "username",
    "first_name",
    "transcript",
    "feedback",
    "payload",
    "vacancy",
    "position",
    "text",
}


@pytest.fixture
def client(monkeypatch):
    async def fake_api_stats():
        return SAMPLE_STATS

    monkeypatch.setattr(admin_app, "api_stats", fake_api_stats)
    # No context manager: lifespan (init_db) must not run in tests.
    return TestClient(admin_app.app, raise_server_exceptions=False)


def test_stats_503_when_key_unset(client, monkeypatch):
    monkeypatch.delenv("STATS_API_KEY", raising=False)
    resp = client.get("/api/stats", headers={"X-API-Key": "anything"})
    assert resp.status_code == 503


def test_stats_503_when_key_empty(client, monkeypatch):
    monkeypatch.setenv("STATS_API_KEY", "")
    resp = client.get("/api/stats", headers={"X-API-Key": "anything"})
    assert resp.status_code == 503


def test_stats_401_without_header(client, monkeypatch):
    monkeypatch.setenv("STATS_API_KEY", "test-key-123")
    resp = client.get("/api/stats")
    assert resp.status_code == 401


def test_stats_401_with_wrong_key(client, monkeypatch):
    monkeypatch.setenv("STATS_API_KEY", "test-key-123")
    resp = client.get("/api/stats", headers={"X-API-Key": "wrong"})
    assert resp.status_code == 401


def test_stats_200_exact_shape(client, monkeypatch):
    monkeypatch.setenv("STATS_API_KEY", "test-key-123")
    resp = client.get("/api/stats", headers={"X-API-Key": "test-key-123"})
    assert resp.status_code == 200
    data = resp.json()
    assert data == SAMPLE_STATS
    assert set(data) == {
        "generated_at",
        "totals",
        "last_7d",
        "last_30d",
        "events_30d",
        "website_sources_30d",
    }
    assert set(data["totals"]) == {
        "users",
        "sessions",
        "answers",
        "subscribers",
        "paywall_hits",
        "users_with_answer",
        "users_completed_session",
        "referred_users",
    }
    assert set(data["last_7d"]) == {
        "new_users",
        "sessions",
        "answers",
        "active_users",
    }
    assert set(data["last_30d"]) == {
        "new_users",
        "sessions",
        "answers",
        "active_users",
        "users_with_answer",
        "users_completed_session",
        "referred_users",
        "website_starts",
        "feedback_count",
        "research_surveys",
    }


def _all_keys(obj):
    if isinstance(obj, dict):
        for key, value in obj.items():
            yield key
            yield from _all_keys(value)
    elif isinstance(obj, list):
        for item in obj:
            yield from _all_keys(item)


def test_stats_no_user_identifying_fields(client, monkeypatch):
    monkeypatch.setenv("STATS_API_KEY", "test-key-123")
    resp = client.get("/api/stats", headers={"X-API-Key": "test-key-123"})
    assert resp.status_code == 200
    assert not (set(_all_keys(resp.json())) & FORBIDDEN_KEYS)


def test_website_source_sanitization():
    from admin.queries import sanitize_website_source

    # Normal slug-like sources pass through unchanged.
    assert sanitize_website_source("web_nav") == "web_nav"
    assert sanitize_website_source("product-hunt") == "product-hunt"
    # Untrusted payloads with spaces / email-like / personal text collapse.
    assert sanitize_website_source("my email is a@b.com") == "other"
    assert sanitize_website_source("John Smith") == "other"
    assert sanitize_website_source("") == "other"
    assert sanitize_website_source(None) == "other"
    assert sanitize_website_source("x" * 65) == "other"
    # Referral codes are never returned verbatim.
    assert sanitize_website_source("ref_abc123") == "referral"


def test_website_sources_counts_merged_after_collapsing():
    from admin.queries import collapse_website_sources

    rows = [
        ("web_nav", 20),
        ("ref_abc123", 3),
        ("ref_xyz789", 2),
        ("some personal text", 4),
        ("a@b.com", 1),
    ]
    assert collapse_website_sources(rows) == [
        {"source": "web_nav", "starts": 20},
        {"source": "referral", "starts": 5},
        {"source": "other", "starts": 5},
    ]
