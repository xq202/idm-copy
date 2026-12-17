"""Tests for the loopback HTTP browser extension bridge server."""

from __future__ import annotations

import requests

from idm.core.bridge import LocalBridgeServer


def test_bridge_health_add_and_batch() -> None:
    added: list[dict] = []
    batched: list[dict] = []

    srv = LocalBridgeServer(
        port=0,
        on_add=added.append,
        on_batch=batched.append,
        active_count_fn=lambda: 3,
    )
    assert srv.start(0)
    try:
        base = f"http://127.0.0.1:{srv.bound_port}"

        r_health = requests.get(f"{base}/health", timeout=2)
        assert r_health.status_code == 200
        h = r_health.json()
        assert h["ok"] is True
        assert h["active_downloads"] == 3

        r_bad = requests.post(f"{base}/add", json={"url": "ftp://invalid"}, timeout=2)
        assert r_bad.status_code == 400

        r_add = requests.post(
            f"{base}/add",
            json={"url": "https://example.com/archive.zip", "referer": "https://example.com/"},
            timeout=2,
        )
        assert r_add.status_code == 200
        assert len(added) == 1
        assert added[0]["url"] == "https://example.com/archive.zip"

        r_batch = requests.post(
            f"{base}/batch",
            json={"urls": ["https://example.com/1.jpg", "not-a-url", "https://example.com/2.jpg"]},
            timeout=2,
        )
        assert r_batch.status_code == 200
        assert r_batch.json()["count"] == 2
        assert len(batched) == 1
        assert len(batched[0]["urls"]) == 2
    finally:
        srv.stop()
