"""Тесты логики воркера: идемпотентность, ретраи, перевод в failed (DLQ)."""

from __future__ import annotations

import pytest

from service import worker
from service.common import config


class FakeDB:
    def __init__(self, status: str = "queued") -> None:
        self.job = {"job_id": "j1", "status": status, "result": None}
        self.calls: list[tuple] = []

    def get_job(self, job_id):
        return self.job if job_id == "j1" else None

    def mark_running(self, job_id, attempts):
        self.calls.append(("running", attempts))
        self.job["status"] = "running"

    def mark_done(self, job_id, result):
        self.calls.append(("done", result))
        self.job["status"] = "done"
        self.job["result"] = result

    def mark_failed(self, job_id, error):
        self.calls.append(("failed", error))
        self.job["status"] = "failed"

    def requeue(self, job_id, error):
        self.calls.append(("requeue", error))
        self.job["status"] = "queued"


class FakeQueue:
    def __init__(self) -> None:
        self.deleted: list[int] = []
        self.archived: list[int] = []

    def parse_message(self, row):
        return row["message"]

    def trace_from_message(self, payload):
        return payload.get("trace", {})

    def delete(self, msg_id):
        self.deleted.append(msg_id)

    def archive(self, msg_id):
        self.archived.append(msg_id)


def _row(read_ct: int = 1, job_id: str = "j1"):
    return {"msg_id": 10, "read_ct": read_ct, "message": {"job_id": job_id, "url": "https://x/"}}


@pytest.fixture()
def fakes(monkeypatch):
    fake_db = FakeDB()
    fake_queue = FakeQueue()
    monkeypatch.setattr(worker, "db", fake_db)
    monkeypatch.setattr(worker, "queue", fake_queue)
    monkeypatch.setattr(config.settings, "max_attempts", 3)
    return fake_db, fake_queue


def test_success_marks_done_and_deletes(fakes, monkeypatch):
    fake_db, fake_queue = fakes
    monkeypatch.setattr(worker, "scrape", lambda url: {"title": "ok"})

    outcome = worker.process_message(_row())

    assert outcome["outcome"] == "done"
    assert ("done", {"title": "ok"}) in fake_db.calls
    assert fake_queue.deleted == [10]
    assert fake_queue.archived == []


def test_already_done_is_idempotent(fakes, monkeypatch):
    fake_db, fake_queue = fakes
    fake_db.job["status"] = "done"
    monkeypatch.setattr(worker, "scrape", lambda url: pytest.fail("scrape must not run"))

    outcome = worker.process_message(_row())

    assert outcome["outcome"] == "already-done"
    assert fake_queue.deleted == [10]
    assert fake_queue.archived == []


def test_failure_below_limit_requeues(fakes, monkeypatch):
    fake_db, fake_queue = fakes

    def boom(url):
        raise RuntimeError("network down")

    monkeypatch.setattr(worker, "scrape", boom)

    outcome = worker.process_message(_row(read_ct=1))

    assert outcome["outcome"] == "retry"
    assert fake_db.job["status"] == "queued"
    assert fake_queue.deleted == []  # сообщение остаётся, доставится после vt
    assert fake_queue.archived == []


def test_failure_at_max_attempts_goes_to_dlq(fakes, monkeypatch):
    fake_db, fake_queue = fakes

    def boom(url):
        raise RuntimeError("still down")

    monkeypatch.setattr(worker, "scrape", boom)

    outcome = worker.process_message(_row(read_ct=3))

    assert outcome["outcome"] == "failed"
    assert fake_db.job["status"] == "failed"
    assert fake_queue.archived == [10]
    assert fake_queue.deleted == []


def test_missing_job_is_archived(fakes, monkeypatch):
    _fake_db, fake_queue = fakes
    monkeypatch.setattr(worker, "scrape", lambda url: pytest.fail("scrape must not run"))

    outcome = worker.process_message(_row(job_id="unknown"))

    assert outcome["outcome"] == "missing"
    assert fake_queue.archived == [10]
