"""Тесты HTTP-API с подменёнными БД и очередью (без реального Postgres)."""

from __future__ import annotations

from datetime import UTC, datetime

import pytest
from fastapi.testclient import TestClient

from service import api


class FakeDB:
    def __init__(self) -> None:
        self.jobs: dict[str, dict] = {}

    def ensure_schema(self) -> None:  # noqa: D401
        pass

    def create_job(self, job_id: str, url: str) -> None:
        now = datetime.now(UTC)
        self.jobs[job_id] = {
            "job_id": job_id,
            "url": url,
            "status": "queued",
            "attempts": 0,
            "error": None,
            "result": None,
            "created_at": now,
            "updated_at": now,
            "started_at": None,
            "finished_at": None,
        }

    def get_job(self, job_id: str):
        return self.jobs.get(job_id)


class FakeQueue:
    def __init__(self) -> None:
        self.sent: list[dict] = []
        self.traces: list[dict] = []

    def ensure_queue(self) -> None:
        pass

    def enqueue(self, payload: dict, trace: dict | None = None):
        self.sent.append(payload)
        self.traces.append(trace or {})
        return len(self.sent)


@pytest.fixture()
def client(monkeypatch):
    fake_db = FakeDB()
    fake_queue = FakeQueue()
    monkeypatch.setattr(api, "db", fake_db)
    monkeypatch.setattr(api, "queue", fake_queue)
    monkeypatch.setattr(api, "_poke_worker", lambda: None)
    with TestClient(api.app) as test_client:
        test_client.fake_db = fake_db  # type: ignore[attr-defined]
        test_client.fake_queue = fake_queue  # type: ignore[attr-defined]
        yield test_client


def test_post_jobs_returns_202_and_enqueues(client):
    response = client.post("/jobs", json={"url": "https://example.com"})

    assert response.status_code == 202
    body = response.json()
    assert body["status"] == "queued"
    assert body["job_id"]
    assert client.fake_queue.sent[0] == {"job_id": body["job_id"], "url": "https://example.com"}


def test_get_job_returns_status(client):
    job_id = client.post("/jobs", json={"url": "https://example.com"}).json()["job_id"]

    response = client.get(f"/jobs/{job_id}")

    assert response.status_code == 200
    assert response.json()["status"] == "queued"


def test_get_job_missing_returns_404(client):
    assert client.get("/jobs/does-not-exist").status_code == 404


def test_result_before_done_returns_409(client):
    job_id = client.post("/jobs", json={"url": "https://example.com"}).json()["job_id"]

    response = client.get(f"/jobs/{job_id}/result")

    assert response.status_code == 409
    assert response.json()["detail"]["status"] == "queued"


def test_result_when_done_returns_payload(client):
    job_id = client.post("/jobs", json={"url": "https://example.com"}).json()["job_id"]
    client.fake_db.jobs[job_id]["status"] = "done"
    client.fake_db.jobs[job_id]["result"] = {"title": "Example"}

    response = client.get(f"/jobs/{job_id}/result")

    assert response.status_code == 200
    assert response.json()["result"] == {"title": "Example"}


def test_result_when_failed_is_conflict_with_error(client):
    job_id = client.post("/jobs", json={"url": "https://example.com"}).json()["job_id"]
    client.fake_db.jobs[job_id]["status"] = "failed"
    client.fake_db.jobs[job_id]["error"] = "boom"

    response = client.get(f"/jobs/{job_id}/result")

    assert response.status_code == 409
    assert response.json()["detail"]["error"] == "boom"


def test_invalid_url_rejected(client):
    assert client.post("/jobs", json={"url": "not-a-url"}).status_code == 422


def test_health(client):
    assert client.get("/health").json() == {"status": "ok"}
