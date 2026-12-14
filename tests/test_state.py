import pytest

from core.state import JobStore


@pytest.fixture
def store(tmp_path):
    return JobStore(tmp_path / "jobs.db")


def test_create_and_get(store):
    job, created = store.create_job("/tmp/a.mp4", "fp1", course_id="os")
    assert created is True
    assert job.status == "DISCOVERED"
    assert job.outputs == {}
    assert job.warnings == []

    loaded = store.get(job.id)
    assert loaded is not None
    assert loaded.source_path == "/tmp/a.mp4"
    assert loaded.course_id == "os"


def test_same_fingerprint_is_reused(store):
    job1, created1 = store.create_job("/tmp/a.mp4", "fp1")
    job2, created2 = store.create_job("/tmp/a.mp4", "fp1")
    assert created1 is True
    assert created2 is False
    assert job1.id == job2.id


def test_force_new_creates_another_job(store):
    job1, _ = store.create_job("/tmp/a.mp4", "fp1")
    job2, created = store.create_job("/tmp/a.mp4", "fp1", force_new=True)
    assert created is True
    assert job1.id != job2.id
    assert store.find_by_fingerprint("fp1").id == job2.id


def test_update_outputs_and_warnings(store):
    job, _ = store.create_job("/tmp/a.mp4", "fp1")
    updated = store.update(
        job.id,
        status="DONE",
        outputs={"audio": "/tmp/a.m4a"},
        warnings=["note"],
        error=None,
        attempts=1,
    )
    assert updated.status == "DONE"
    assert updated.outputs == {"audio": "/tmp/a.m4a"}
    assert updated.warnings == ["note"]
    assert updated.attempts == 1


def test_update_rejects_invalid_status_and_field(store):
    job, _ = store.create_job("/tmp/a.mp4", "fp1")
    with pytest.raises(ValueError):
        store.update(job.id, status="NOPE")
    with pytest.raises(ValueError):
        store.update(job.id, nope=1)


def test_update_missing_job_raises(store):
    with pytest.raises(KeyError):
        store.update("missing", status="DONE")


def test_list_jobs_filters_and_limits(store):
    a, _ = store.create_job("/tmp/a.mp4", "fp1")
    b, _ = store.create_job("/tmp/b.mp4", "fp2")
    store.update(b.id, status="FAILED")
    assert {j.id for j in store.list_jobs()} == {a.id, b.id}
    assert [j.id for j in store.list_jobs(status="FAILED")] == [b.id]
    assert len(store.list_jobs(limit=1)) == 1


def test_retry_failed_job(store):
    job, _ = store.create_job("/tmp/a.mp4", "fp1")
    store.update(job.id, status="FAILED", error="boom")
    retried = store.retry(job.id)
    assert retried.status == "READY"
    assert retried.error is None
    assert retried.attempts == 1


def test_retry_done_job_is_rejected(store):
    job, _ = store.create_job("/tmp/a.mp4", "fp1")
    store.update(job.id, status="DONE")
    with pytest.raises(ValueError):
        store.retry(job.id)


def test_retry_missing_job_raises(store):
    with pytest.raises(KeyError):
        store.retry("missing")


def test_connections_are_closed(tmp_path, monkeypatch):
    import sqlite3

    opened = []
    original = JobStore._connect

    def track(self):
        conn = original(self)
        opened.append(conn)
        return conn

    monkeypatch.setattr(JobStore, "_connect", track)
    store = JobStore(tmp_path / "jobs.db")
    job, _ = store.create_job("/tmp/a.mp4", "fp1")
    store.get(job.id)
    store.find_by_fingerprint("fp1")
    store.update(job.id, status="DONE")
    store.list_jobs()

    assert len(opened) >= 6
    for conn in opened:
        with pytest.raises(sqlite3.ProgrammingError, match="closed"):
            conn.execute("SELECT 1")
