import asyncio
import json
import os
import sys
from unittest.mock import MagicMock

sys.path.insert(0, os.path.abspath(os.path.join(os.path.dirname(__file__), "../..")))

from codesentinel.api.database import (
    FindingRecord,
    IssueState,
    PRState,
    SessionLocal,
    get_active_repo,
    set_active_repo,
)
from codesentinel.api.main import app, rate_limiter


async def _req(method: str, path: str, body: bytes = b""):
    status = [200]
    chunks = []
    headers = [(b"content-type", b"application/json")] if body else []

    async def receive():
        return {"type": "http.request", "body": body, "more_body": False}

    async def send(msg):
        if msg["type"] == "http.response.start":
            status[0] = msg["status"]
        elif msg["type"] == "http.response.body":
            chunks.append(msg.get("body", b""))

    scope = {
        "type": "http",
        "http_version": "1.1",
        "method": method,
        "path": path,
        "raw_path": path.encode(),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 8080),
        "app": app,
    }
    await app(scope, receive, send)
    return status[0], b"".join(chunks)


def test_repo_switch_api_and_daemon_poll(monkeypatch):
    monkeypatch.setattr(rate_limiter, "rpm", 120)
    rate_limiter.reset()
    set_active_repo("kushmunjal/codesentinel-test")

    db = SessionLocal()
    try:
        db.query(PRState).filter(PRState.number == 999).delete()
        db.query(IssueState).filter(IssueState.number == 999).delete()
        db.add(PRState(number=999, title="old", author="a", repo="codesentinel-test", status="Ready to merge", risk_level="LOW"))
        db.add(IssueState(number=999, title="old issue", status="Triaged", auto_type="bug", priority="Low"))
        db.commit()
    finally:
        db.close()

    # 1. GET /api/repos returns GitHub repos + current active_repo
    monkeypatch.setattr(
        "codesentinel.api.main.GitHubClient",
        lambda: MagicMock(token="tok", get_repos=lambda: ["kushmunjal/codesentinel-ai", "kushmunjal/other-repo"]),
    )
    status, body = asyncio.run(_req("GET", "/api/repos"))
    assert status == 200
    data = json.loads(body)
    assert data["active_repo"] == "kushmunjal/codesentinel-test"
    assert "kushmunjal/codesentinel-ai" in data["repos"]
    assert "kushmunjal/codesentinel-test" in data["repos"]

    # 2. Reject invalid / traversal repo format
    for bad in ("../invalid", "onlyone", "a/b c"):
        status, _ = asyncio.run(_req("PUT", "/api/repo", json.dumps({"repo": bad}).encode()))
        assert status == 400

    # 3. Switch repo -> persists active_repo and clears stale PR/issue rows
    status, body = asyncio.run(_req("PUT", "/api/repo", json.dumps({"repo": "kushmunjal/other-repo"}).encode()))
    assert status == 200
    assert json.loads(body)["active_repo"] == "kushmunjal/other-repo"
    assert get_active_repo() == "kushmunjal/other-repo"

    db = SessionLocal()
    try:
        assert db.query(PRState).count() == 0
        assert db.query(IssueState).count() == 0
        assert db.query(FindingRecord).count() == 0
    finally:
        db.close()

    # 4. Daemon poll_once() picks up the new active repo dynamically
    import daemon

    called = []
    monkeypatch.setattr(
        daemon,
        "GitHubClient",
        lambda: MagicMock(get_issues=lambda owner, repo: called.append((owner, repo)) or []),
    )
    daemon.poll_once()
    assert called == [("kushmunjal", "other-repo")]

    set_active_repo("kushmunjal/codesentinel-test")
