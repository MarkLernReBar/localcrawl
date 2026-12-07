"""Tests for token-bucket headroom routing in SearchRouter.

The router must spread queries across ALL healthy backends in proportion
to their remaining per-minute budget — not send everything to the single
fastest backend until it trips a rate limit.
"""

import asyncio
import random

import localcrawl.core.searcher as searcher_mod
from localcrawl.core.searcher import SearchResult, SearchRouter, _BackendHealth

# ── _BackendHealth token bucket ──────────────────────────────────────────


def test_bucket_fills_to_capacity_on_first_refill():
    health = _BackendHealth(budget_per_min=20.0)
    health.refill()
    assert health.tokens == 20.0


def test_spend_token_decrements():
    health = _BackendHealth(budget_per_min=12.0)
    health.spend_token()
    health.spend_token()
    assert 9.9 <= health.tokens <= 10.1


def test_bucket_refills_over_time():
    health = _BackendHealth(budget_per_min=60.0)  # 1 token/second
    health.refill()
    health.tokens = 0.0
    # Simulate 5 seconds elapsed since last refill.
    health.last_refill -= 5.0
    health.refill()
    assert 4.5 <= health.tokens <= 5.5


def test_bucket_never_exceeds_capacity():
    health = _BackendHealth(budget_per_min=12.0)
    health.refill()
    health.last_refill -= 600.0  # ten minutes "elapsed"
    health.refill()
    assert health.tokens == 12.0


def test_bucket_never_goes_negative():
    health = _BackendHealth(budget_per_min=1.0)
    for _ in range(5):
        health.spend_token()
    assert health.tokens >= 0.0


# ── distribution across backends ─────────────────────────────────────────


class _FakeSearcher:
    """Stand-in for Searcher that always returns a relevant result."""

    def __init__(self, backend=None):
        self.backend = backend

    async def search(self, query, limit=10, **kwargs):
        return [
            SearchResult(
                title=query,
                url="https://example.com/hit",
                snippet=query,
                metadata={"source": self.backend},
            )
        ]


def test_router_distributes_by_headroom(monkeypatch):
    monkeypatch.setattr(searcher_mod, "Searcher", _FakeSearcher)
    random.seed(42)

    router = SearchRouter()
    total = 24

    async def run():
        for i in range(total):
            await router.search(f"headroom distribution zebra{i} quartz", limit=3)

    asyncio.run(run())

    status = router.health_status()
    counts = {b: s["total_requests"] for b, s in status.items()}
    # Every backend must participate — the old latency-first policy sent
    # 100% of traffic to one backend.
    assert all(count >= 2 for count in counts.values()), counts
    # And no backend may hog the pool.
    assert max(counts.values()) <= 15, counts
    assert sum(counts.values()) == total, counts


def test_ddg_proxy_lane_requires_proxy_config(monkeypatch):
    """duckduckgo_proxy only enters the rotation when a proxy is configured."""
    monkeypatch.setattr(searcher_mod, "_get_proxy_urls", lambda: [])
    router = SearchRouter()
    assert "duckduckgo_proxy" not in router._backends

    monkeypatch.setattr(
        searcher_mod, "_get_proxy_urls", lambda: ["https://proxy.example"]
    )
    router = SearchRouter()
    assert "duckduckgo_proxy" in router._backends
    assert router._health["duckduckgo_proxy"].budget_per_min > 0


def test_health_status_exposes_budget_fields():
    router = SearchRouter()
    status = router.health_status()
    for backend_status in status.values():
        assert "budget_per_min" in backend_status
        assert "tokens_remaining" in backend_status
        assert backend_status["tokens_remaining"] <= backend_status["budget_per_min"]
