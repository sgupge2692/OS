"""SQLite ジョブ状態。

講義処理の進行状況・出力・エラーを保存する。重複イベントで二重実行しないよう、
同じ fingerprint の既存ジョブを再利用する。
"""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path

STATUSES = (
    "DISCOVERED",
    "WAITING_FOR_DOWNLOAD",
    "READY",
    "CONVERTING",
    "TRANSCRIBING",
    "ORGANIZING",
    "DONE",
    "FAILED",
    "NEEDS_REVIEW",
)
ACTIVE_STATUSES = (
    "DISCOVERED",
    "WAITING_FOR_DOWNLOAD",
    "READY",
    "CONVERTING",
    "TRANSCRIBING",
    "ORGANIZING",
)
TERMINAL_STATUSES = ("DONE", "FAILED", "NEEDS_REVIEW")

SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs (
    id TEXT PRIMARY KEY,
    source_path TEXT NOT NULL,
    fingerprint TEXT NOT NULL,
    course_id TEXT,
    status TEXT NOT NULL,
    outputs TEXT NOT NULL DEFAULT '{}',
    warnings TEXT NOT NULL DEFAULT '[]',
    error TEXT,
    attempts INTEGER NOT NULL DEFAULT 0,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_jobs_fingerprint ON jobs(fingerprint);
CREATE INDEX IF NOT EXISTS idx_jobs_status ON jobs(status);
"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


@dataclass
class Job:
    id: str
    source_path: str
    fingerprint: str
    status: str
    course_id: str | None = None
    outputs: dict = field(default_factory=dict)
    warnings: list[str] = field(default_factory=list)
    error: str | None = None
    attempts: int = 0
    created_at: str = ""
    updated_at: str = ""

    @classmethod
    def from_row(cls, row: sqlite3.Row) -> Job:
        return cls(
            id=row["id"],
            source_path=row["source_path"],
            fingerprint=row["fingerprint"],
            status=row["status"],
            course_id=row["course_id"],
            outputs=json.loads(row["outputs"] or "{}"),
            warnings=json.loads(row["warnings"] or "[]"),
            error=row["error"],
            attempts=row["attempts"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source_path": self.source_path,
            "fingerprint": self.fingerprint,
            "status": self.status,
            "course_id": self.course_id,
            "outputs": self.outputs,
            "warnings": self.warnings,
            "error": self.error,
            "attempts": self.attempts,
            "created_at": self.created_at,
            "updated_at": self.updated_at,
        }


class JobStore:
    def __init__(self, database: str | Path):
        self.database = Path(database).expanduser()
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            conn.executescript(SCHEMA)

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.database), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        """commit/rollback し、必ず close する接続。"""
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def create_job(
        self,
        source_path: str | Path,
        fingerprint: str,
        course_id: str | None = None,
        status: str = "DISCOVERED",
        force_new: bool = False,
    ) -> tuple[Job, bool]:
        """ジョブを作成する。同じ fingerprint があれば再利用する。"""
        if not force_new:
            existing = self.find_by_fingerprint(fingerprint)
            if existing is not None:
                return existing, False

        job_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            conn.execute(
                """
                INSERT INTO jobs
                    (id, source_path, fingerprint, course_id, status, outputs, warnings,
                     error, attempts, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, '{}', '[]', NULL, 0, ?, ?)
                """,
                (job_id, str(source_path), fingerprint, course_id, status, now, now),
            )
        job = self.get(job_id)
        assert job is not None
        return job, True

    def get(self, job_id: str) -> Job | None:
        with self._connection() as conn:
            row = conn.execute("SELECT * FROM jobs WHERE id = ?", (job_id,)).fetchone()
        return Job.from_row(row) if row else None

    def find_by_fingerprint(self, fingerprint: str) -> Job | None:
        with self._connection() as conn:
            row = conn.execute(
                "SELECT * FROM jobs WHERE fingerprint = ? ORDER BY created_at DESC, rowid DESC LIMIT 1",
                (fingerprint,),
            ).fetchone()
        return Job.from_row(row) if row else None

    def update(self, job_id: str, **fields) -> Job:
        allowed = {
            "source_path",
            "fingerprint",
            "course_id",
            "status",
            "outputs",
            "warnings",
            "error",
            "attempts",
        }
        unknown = set(fields) - allowed
        if unknown:
            raise ValueError(f"更新できない項目です: {', '.join(sorted(unknown))}")

        if "status" in fields and fields["status"] not in STATUSES:
            raise ValueError(f"不正なステータスです: {fields['status']}")
        if "outputs" in fields:
            fields["outputs"] = json.dumps(fields["outputs"], ensure_ascii=False)
        if "warnings" in fields:
            fields["warnings"] = json.dumps(fields["warnings"], ensure_ascii=False)

        fields["updated_at"] = _now()
        assignments = ", ".join(f"{key} = ?" for key in fields)
        values = list(fields.values()) + [job_id]
        with self._connection() as conn:
            cur = conn.execute(f"UPDATE jobs SET {assignments} WHERE id = ?", values)
            if cur.rowcount == 0:
                raise KeyError(f"ジョブが見つかりません: {job_id}")
        job = self.get(job_id)
        assert job is not None
        return job

    def retry(self, job_id: str) -> Job:
        """FAILED / NEEDS_REVIEW のジョブを再実行待ちにする。"""
        job = self.get(job_id)
        if job is None:
            raise KeyError(f"ジョブが見つかりません: {job_id}")
        if job.status not in ("FAILED", "NEEDS_REVIEW"):
            raise ValueError(f"{job.status} のジョブは retry できません: {job_id}")
        return self.update(
            job_id,
            status="READY",
            error=None,
            attempts=job.attempts + 1,
        )

    def list_jobs(self, status: str | None = None, limit: int = 50) -> list[Job]:
        query = "SELECT * FROM jobs"
        params: list = []
        if status:
            query += " WHERE status = ?"
            params.append(status)
        query += " ORDER BY updated_at DESC, created_at DESC, rowid DESC LIMIT ?"
        params.append(limit)
        with self._connection() as conn:
            rows = conn.execute(query, params).fetchall()
        return [Job.from_row(row) for row in rows]
