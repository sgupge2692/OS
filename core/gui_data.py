"""GUI 用の読み取り専用データ集計。

既存の SQLite を `mode=ro` で開き、HTML 表示に必要な一覧・集計だけを返す。
DB が無い場合は作成せず `available: False` を返す。書き込みは行わない。
"""

from __future__ import annotations

import sqlite3
import unicodedata
from contextlib import contextmanager
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from core.career import STATUSES as CAREER_STATUSES
from core.config import Settings
from core.fitness import FitnessError, fitness_analytics
from core.focus import FocusError, FocusStore
from core.focus_study import candidate_tasks
from core.planning import build_agenda
from core.state import ACTIVE_STATUSES
from core.state import STATUSES as JOB_STATUSES
from core.study import StudyError, StudyStore
from core.study_analytics import analyze
from core.version import __version__
from services.downloads_watcher import watcher_status

TIMEZONE = ZoneInfo("Asia/Tokyo")
DATABASES = ("study", "fitness", "career", "knowledge", "focus")


@contextmanager
def _readonly(path: Path):
    if not path.exists():
        yield None
        return
    connection = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True, timeout=5)
    connection.row_factory = sqlite3.Row
    connection.execute("PRAGMA query_only=ON")
    try:
        yield connection
    finally:
        connection.close()


def _rows(connection: sqlite3.Connection | None, query: str, params: tuple = ()) -> list[dict]:
    if connection is None:
        return []
    return [dict(row) for row in connection.execute(query, params).fetchall()]


def _one(connection: sqlite3.Connection | None, query: str, params: tuple = ()) -> dict:
    if connection is None:
        return {}
    row = connection.execute(query, params).fetchone()
    return dict(row) if row is not None else {}


def _version(connection: sqlite3.Connection | None) -> int | None:
    if connection is None:
        return None
    return int(connection.execute("PRAGMA user_version").fetchone()[0])


def _today() -> str:
    return datetime.now(TIMEZONE).date().isoformat()


def _tag_filter(value: str) -> str:
    return unicodedata.normalize("NFKC", value).strip().lstrip("#").strip().casefold()


def _like_pattern(value: str) -> str:
    escaped = value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _availability(settings: Settings) -> dict:
    result = {}
    for name in DATABASES:
        path = settings.data_root / f"{name}.db"
        result[name] = {"path": str(path), "available": path.exists()}
    return result


def _study_sections(settings: Settings, day: date) -> dict:
    path = settings.data_root / "study.db"
    result = {
        "available": False,
        "error": None,
        "agenda": None,
        "analytics": None,
        "plans": [],
    }
    if not path.exists():
        return result
    result["available"] = True
    try:
        store = StudyStore(path, readonly=True)
        agenda = build_agenda(store, today=day.isoformat(), days=1)
        analytics = analyze(store, days=7, today=day)
        plans = []
        for plan in store.list_plans(active_only=True, limit=20):
            data = plan.plan
            total_pages = int(
                data.get("total_pages") or (plan.end_page - plan.start_page + 1)
            )
            current_page = data.get("current_page")
            progress_pct = None
            if current_page is not None and total_pages > 0:
                completed = min(
                    max(int(current_page) - plan.start_page + 1, 0), total_pages
                )
                progress_pct = round(completed / total_pages * 100, 1)
            plans.append(
                {
                    "id": plan.id,
                    "course": plan.course,
                    "material": plan.material,
                    "start_page": plan.start_page,
                    "end_page": plan.end_page,
                    "exam_on": plan.exam_on,
                    "days_left": (date.fromisoformat(plan.exam_on) - day).days,
                    "current_page": current_page,
                    "total_pages": total_pages,
                    "remaining_pages": int(data.get("remaining_pages", 0) or 0),
                    "scheduled_pages": int(data.get("scheduled_pages", 0) or 0),
                    "shortfall_pages": int(data.get("shortfall_pages", 0) or 0),
                    "study_days": int(data.get("study_days", 0) or 0),
                    "review_days": int(data.get("review_days", 0) or 0),
                    "progress_pct": progress_pct,
                }
            )
        plans.sort(key=lambda item: (item["exam_on"], item["course"], item["material"] or ""))
        result.update(agenda=agenda, analytics=analytics, plans=plans)
    except (StudyError, sqlite3.Error, ValueError) as exc:
        result["error"] = str(exc)
    return result


def _jobs(settings: Settings) -> dict:
    path = settings.database
    result = {
        "available": False,
        "error": None,
        "counts": {status: 0 for status in JOB_STATUSES},
        "active": 0,
        "attention": 0,
        "recent": [],
    }
    if not path.exists():
        return result
    result["available"] = True
    try:
        with _readonly(path) as connection:
            for row in _rows(
                connection,
                "SELECT status, COUNT(*) AS count FROM jobs GROUP BY status",
            ):
                if row["status"] in result["counts"]:
                    result["counts"][row["status"]] = int(row["count"])
            result["recent"] = [
                {
                    "id": row["id"],
                    "status": row["status"],
                    "course_id": row["course_id"],
                    "source_name": Path(row["source_path"]).name,
                    "updated_at": row["updated_at"],
                    "attempts": row["attempts"],
                    "error": row["error"],
                }
                for row in _rows(
                    connection,
                    """
                    SELECT id, status, course_id, source_path, updated_at, attempts, error
                    FROM jobs ORDER BY updated_at DESC, created_at DESC, rowid DESC
                    LIMIT 6
                    """,
                )
            ]
    except sqlite3.Error as exc:
        result["error"] = str(exc)
    result["active"] = sum(result["counts"][status] for status in ACTIVE_STATUSES)
    result["attention"] = result["counts"]["FAILED"] + result["counts"]["NEEDS_REVIEW"]
    return result


def dashboard(settings: Settings, *, today: str | None = None) -> dict:
    day = date.fromisoformat(today) if today else date.fromisoformat(_today())
    day_text = day.isoformat()
    start7 = (day - timedelta(days=6)).isoformat()
    end14 = (day + timedelta(days=14)).isoformat()
    data: dict = {
        "today": day_text,
        "version": __version__,
        "databases": _availability(settings),
        "errors": [],
    }

    try:
        with _readonly(settings.data_root / "study.db") as study:
            data["study"] = {
                "available": (settings.data_root / "study.db").exists(),
                "sessions_7d": _one(
                    study,
                    """
                    SELECT COUNT(*) AS count, COALESCE(SUM(minutes), 0) AS minutes
                    FROM study_sessions WHERE studied_on >= ?
                    """,
                    (start7,),
                ),
                "tasks_open": _one(
                    study, "SELECT COUNT(*) AS count FROM tasks WHERE status = 'open'"
                ),
                "exams_upcoming": _one(
                    study,
                    """
                    SELECT COUNT(*) AS count FROM exams
                    WHERE exam_on >= ? AND exam_on <= ?
                    """,
                    (day_text, end14),
                ),
                "plans_active": _one(
                    study,
                    "SELECT COUNT(*) AS count FROM study_plans WHERE status = 'active'",
                ),
                "version": _version(study),
            }
    except sqlite3.Error as exc:
        data["study"] = {"error": str(exc)}
        data["errors"].append(f"study.db: {exc}")

    try:
        with _readonly(settings.data_root / "fitness.db") as fitness:
            data["fitness"] = {
                "available": (settings.data_root / "fitness.db").exists(),
                "exercises": _one(fitness, "SELECT COUNT(*) AS count FROM exercises"),
                "sets_7d": _one(
                    fitness,
                    """
                    SELECT COUNT(*) AS count, COALESCE(SUM(reps), 0) AS reps
                    FROM workout_sets s
                    JOIN workout_sessions w ON w.id = s.session_id
                    WHERE w.performed_on >= ?
                    """,
                    (start7,),
                ),
                "latest_body": _one(
                    fitness,
                    """
                    SELECT measured_on, weight_kg, body_fat_pct FROM body_metrics
                    ORDER BY measured_on DESC, created_at DESC LIMIT 1
                    """,
                ),
                "latest_wellness": _one(
                    fitness,
                    """
                    SELECT logged_on, sleep_hours, fatigue FROM wellness_logs
                    ORDER BY logged_on DESC, created_at DESC LIMIT 1
                    """,
                ),
                "recent_sets": _rows(
                    fitness,
                    """
                    SELECT w.performed_on, e.name AS exercise, s.weight_kg,
                           s.reps, s.rpe, s.set_index
                    FROM workout_sets s
                    JOIN workout_sessions w ON w.id = s.session_id
                    JOIN exercises e ON e.id = s.exercise_id
                    ORDER BY w.performed_on DESC, s.created_at DESC LIMIT 6
                    """,
                ),
                "version": _version(fitness),
            }
    except sqlite3.Error as exc:
        data["fitness"] = {"error": str(exc)}
        data["errors"].append(f"fitness.db: {exc}")

    try:
        with _readonly(settings.data_root / "career.db") as career:
            data["career"] = {
                "available": (settings.data_root / "career.db").exists(),
                "companies": _one(career, "SELECT COUNT(*) AS count FROM companies"),
                "applications": _one(
                    career,
                    """
                    SELECT COUNT(*) AS total,
                           COALESCE(SUM(
                               CASE WHEN status NOT IN ('OFFER','REJECTED','WITHDRAWN')
                                    THEN 1 ELSE 0 END
                           ), 0) AS active
                    FROM applications
                    """,
                ),
                "deadlines_14d": _one(
                    career,
                    """
                    SELECT COUNT(*) AS count FROM applications
                    WHERE es_deadline IS NOT NULL
                      AND es_deadline >= ? AND es_deadline <= ?
                    """,
                    (day_text, end14),
                ),
                "interviews_14d": _one(
                    career,
                    """
                    SELECT COUNT(*) AS count FROM interviews
                    WHERE status = 'scheduled'
                      AND substr(scheduled_at, 1, 10) >= ?
                      AND substr(scheduled_at, 1, 10) <= ?
                    """,
                    (day_text, end14),
                ),
                "tasks_open": _one(
                    career,
                    "SELECT COUNT(*) AS count FROM career_tasks WHERE status = 'open'",
                ),
                "status_counts": [],
                "upcoming_deadlines": _rows(
                    career,
                    """
                    SELECT a.es_deadline, c.name AS company, a.role, a.status
                    FROM applications a JOIN companies c ON c.id = a.company_id
                    WHERE a.es_deadline IS NOT NULL AND a.es_deadline >= ?
                    ORDER BY a.es_deadline LIMIT 6
                    """,
                    (day_text,),
                ),
                "upcoming_interviews": _rows(
                    career,
                    """
                    SELECT i.scheduled_at, i.round, i.format,
                           c.name AS company, a.role
                    FROM interviews i
                    JOIN applications a ON a.id = i.application_id
                    JOIN companies c ON c.id = a.company_id
                    WHERE i.status = 'scheduled'
                      AND substr(i.scheduled_at, 1, 10) >= ?
                    ORDER BY i.scheduled_at LIMIT 6
                    """,
                    (day_text,),
                ),
                "version": _version(career),
            }
            counts = {
                row["status"]: int(row["count"])
                for row in _rows(
                    career,
                    "SELECT status, COUNT(*) AS count FROM applications GROUP BY status",
                )
            }
            data["career"]["status_counts"] = [
                {"status": status, "count": counts.get(status, 0)}
                for status in CAREER_STATUSES
            ]
    except sqlite3.Error as exc:
        data["career"] = {"error": str(exc)}
        data["errors"].append(f"career.db: {exc}")

    try:
        with _readonly(settings.data_root / "knowledge.db") as knowledge:
            data["knowledge"] = {
                "available": (settings.data_root / "knowledge.db").exists(),
                "sources": _one(
                    knowledge,
                    """
                    SELECT COUNT(*) AS count,
                           COALESCE(SUM(LENGTH(content)), 0) AS chars
                    FROM knowledge_sources
                    """,
                ),
                "tags": _one(
                    knowledge, "SELECT COUNT(DISTINCT tag) AS count FROM knowledge_tags"
                ),
                "with_summary": _one(
                    knowledge,
                    """
                    SELECT COUNT(*) AS count FROM knowledge_sources
                    WHERE summary != ''
                    """,
                ),
                "version": _version(knowledge),
            }
    except sqlite3.Error as exc:
        data["knowledge"] = {"error": str(exc)}
        data["errors"].append(f"knowledge.db: {exc}")

    upcoming: list[dict] = []
    try:
        with _readonly(settings.data_root / "study.db") as study:
            for row in _rows(
                study,
                """
                SELECT id, course, title, due_on, priority FROM tasks
                WHERE status = 'open' AND due_on IS NOT NULL AND due_on <= ?
                ORDER BY due_on LIMIT 10
                """,
                (end14,),
            ):
                upcoming.append(
                    {
                        "date": row["due_on"],
                        "time": "",
                        "kind": "学習TODO",
                        "title": f"{row['course']}: {row['title']}",
                        "source": "study",
                    }
                )
            for row in _rows(
                study,
                """
                SELECT id, course, title, exam_on FROM exams
                WHERE exam_on >= ? AND exam_on <= ? ORDER BY exam_on LIMIT 10
                """,
                (day_text, end14),
            ):
                upcoming.append(
                    {
                        "date": row["exam_on"],
                        "time": "",
                        "kind": "試験",
                        "title": f"{row['course']}: {row['title'] or '試験'}",
                        "source": "study",
                    }
                )
        with _readonly(settings.data_root / "career.db") as career:
            for row in _rows(
                career,
                """
                SELECT a.id, c.name AS company, a.role, a.es_deadline
                FROM applications a JOIN companies c ON c.id = a.company_id
                WHERE a.es_deadline IS NOT NULL
                  AND a.es_deadline >= ? AND a.es_deadline <= ?
                ORDER BY a.es_deadline LIMIT 10
                """,
                (day_text, end14),
            ):
                upcoming.append(
                    {
                        "date": row["es_deadline"],
                        "time": "",
                        "kind": "ES期限",
                        "title": f"{row['company']} / {row['role']}",
                        "source": "career",
                    }
                )
            for row in _rows(
                career,
                """
                SELECT i.id, c.name AS company, a.role, i.round, i.scheduled_at
                FROM interviews i
                JOIN applications a ON a.id = i.application_id
                JOIN companies c ON c.id = a.company_id
                WHERE i.status = 'scheduled'
                  AND substr(i.scheduled_at, 1, 10) >= ?
                ORDER BY i.scheduled_at LIMIT 10
                """,
                (day_text,),
            ):
                scheduled = row["scheduled_at"] or ""
                title = f"{row['company']} / {row['role']} {row['round'] or ''}"
                upcoming.append(
                    {
                        "date": scheduled[:10],
                        "time": scheduled[11:16],
                        "kind": "面接",
                        "title": title.strip(),
                        "source": "career",
                    }
                )
            for row in _rows(
                career,
                """
                SELECT id, title, due_on FROM career_tasks
                WHERE status = 'open' AND due_on IS NOT NULL AND due_on <= ?
                ORDER BY due_on LIMIT 10
                """,
                (end14,),
            ):
                upcoming.append(
                    {
                        "date": row["due_on"],
                        "time": "",
                        "kind": "就活TODO",
                        "title": row["title"],
                        "source": "career",
                    }
                )
    except sqlite3.Error as exc:
        data["errors"].append(f"upcoming: {exc}")
    upcoming.sort(key=lambda item: (item["date"], item["time"], item["title"]))
    data["upcoming"] = upcoming[:12]

    study_sections = _study_sections(settings, day)
    agenda = study_sections.get("agenda") or {}
    agenda_day = (agenda.get("days") or [{}])[0]
    data["today_todos"] = {
        "available": study_sections["available"],
        "error": study_sections["error"],
        "items": agenda.get("today_items", []),
        "planned_minutes": agenda_day.get("planned_minutes", 0),
        "completed_minutes": agenda_day.get("completed_minutes", 0),
        "available_minutes": agenda_day.get("available_minutes", 0),
        "overbooked": agenda_day.get("overbooked", False),
        "unscheduled_count": len(agenda.get("unscheduled", [])),
        "warnings": agenda.get("warnings", []),
    }
    data["study_analytics"] = (
        {"available": True, **study_sections["analytics"]}
        if study_sections.get("analytics")
        else {"available": False, "error": study_sections["error"]}
    )
    data["study_plans"] = {
        "available": study_sections["available"],
        "error": study_sections["error"],
        "items": study_sections.get("plans", []),
    }
    if study_sections["error"]:
        data["errors"].append(f"study dashboard: {study_sections['error']}")

    data["jobs"] = _jobs(settings)
    if data["jobs"].get("error"):
        data["errors"].append(f"jobs.db: {data['jobs']['error']}")
    data["watcher"] = watcher_status(settings)
    return data


def study_page(settings: Settings, *, today: str | None = None) -> dict:
    day_text = today or _today()
    data = {"today": day_text, "version": None, "available": False, "error": None}
    path = settings.data_root / "study.db"
    if not path.exists():
        return data
    data["available"] = True
    try:
        with _readonly(path) as connection:
            data["version"] = _version(connection)
            data["sessions"] = _rows(
                connection,
                """
                SELECT studied_on, course, material, start_page, end_page, minutes, notes
                FROM study_sessions ORDER BY studied_on DESC, created_at DESC LIMIT 50
                """,
            )
            data["tasks"] = _rows(
                connection,
                """
                SELECT course, title, due_on, priority, status, estimated_minutes
                FROM tasks
                ORDER BY CASE WHEN status = 'open' THEN 0 ELSE 1 END,
                         due_on IS NULL, due_on, created_at DESC
                LIMIT 50
                """,
            )
            data["exams"] = _rows(
                connection,
                """
                SELECT course, title, exam_on, exam_range, location
                FROM exams ORDER BY exam_on DESC LIMIT 30
                """,
            )
            data["plans"] = _rows(
                connection,
                """
                SELECT course, material, start_page, end_page, exam_on, daily_minutes, status
                FROM study_plans ORDER BY created_at DESC LIMIT 20
                """,
            )
            data["summary"] = _one(
                connection,
                """
                SELECT COUNT(*) AS sessions, COALESCE(SUM(minutes), 0) AS minutes
                FROM study_sessions
                """,
            )
    except sqlite3.Error as exc:
        data["error"] = str(exc)
    return data


def fitness_page(settings: Settings, *, today: str | None = None) -> dict:
    day_text = today or _today()
    data = {"today": day_text, "version": None, "available": False, "error": None}
    path = settings.data_root / "fitness.db"
    if not path.exists():
        return data
    data["available"] = True
    try:
        with _readonly(path) as connection:
            data["version"] = _version(connection)
            data["exercises"] = _rows(
                connection, "SELECT name, muscle_group, unit FROM exercises ORDER BY name"
            )
            data["sets"] = _rows(
                connection,
                """
                SELECT w.performed_on, e.name AS exercise,
                       s.weight_kg, s.reps, s.rpe, s.set_index
                FROM workout_sets s
                JOIN workout_sessions w ON w.id = s.session_id
                JOIN exercises e ON e.id = s.exercise_id
                ORDER BY w.performed_on DESC, s.created_at DESC LIMIT 50
                """,
            )
            data["body"] = _rows(
                connection,
                """
                SELECT measured_on, weight_kg, body_fat_pct FROM body_metrics
                ORDER BY measured_on DESC, created_at DESC LIMIT 30
                """,
            )
            data["wellness"] = _rows(
                connection,
                """
                SELECT logged_on, sleep_hours, fatigue FROM wellness_logs
                ORDER BY logged_on DESC, created_at DESC LIMIT 30
                """,
            )
            data["summary"] = _one(
                connection,
                """
                SELECT (SELECT COUNT(*) FROM workout_sessions) AS sessions,
                       (SELECT COUNT(*) FROM workout_sets) AS sets,
                       (SELECT COUNT(*) FROM exercises) AS exercises
                """,
            )
        data["analytics"] = fitness_analytics(path, days=28, today=day_text)
    except (sqlite3.Error, FitnessError) as exc:
        data["error"] = str(exc)
    return data


def career_page(settings: Settings, *, today: str | None = None) -> dict:
    day = date.fromisoformat(today) if today else date.fromisoformat(_today())
    day_text = day.isoformat()
    data = {"today": day_text, "version": None, "available": False, "error": None}
    path = settings.data_root / "career.db"
    if not path.exists():
        return data
    data["available"] = True
    try:
        with _readonly(path) as connection:
            data["version"] = _version(connection)
            data["companies"] = _rows(
                connection,
                """
                SELECT name, industry, location, website, notes FROM companies
                ORDER BY updated_at DESC LIMIT 50
                """,
            )
            data["applications"] = _rows(
                connection,
                """
                SELECT a.id, c.name AS company, a.role, a.status,
                       a.applied_on, a.es_deadline, a.notes
                FROM applications a JOIN companies c ON c.id = a.company_id
                ORDER BY a.es_deadline IS NULL, a.es_deadline, c.name LIMIT 50
                """,
            )
            data["events"] = _rows(
                connection,
                """
                SELECT e.occurred_on, c.name AS company, a.role, e.status, e.note
                FROM status_events e
                JOIN applications a ON a.id = e.application_id
                JOIN companies c ON c.id = a.company_id
                ORDER BY e.occurred_on DESC, e.created_at DESC LIMIT 50
                """,
            )
            data["interviews"] = _rows(
                connection,
                """
                SELECT i.scheduled_at, i.status, i.round, i.format,
                       c.name AS company, a.role
                FROM interviews i
                JOIN applications a ON a.id = i.application_id
                JOIN companies c ON c.id = a.company_id
                WHERE i.status = 'scheduled' AND substr(i.scheduled_at, 1, 10) >= ?
                ORDER BY i.scheduled_at LIMIT 30
                """,
                (day_text,),
            )
            data["questions"] = _rows(
                connection,
                """
                SELECT q.kind, q.question, q.answer, q.status,
                       c.name AS company, a.role
                FROM questions q
                JOIN applications a ON a.id = q.application_id
                JOIN companies c ON c.id = a.company_id
                WHERE q.status != 'answered'
                ORDER BY q.created_at DESC LIMIT 30
                """,
            )
            data["tasks"] = _rows(
                connection,
                """
                SELECT title, due_on, priority, status, estimated_minutes
                FROM career_tasks
                ORDER BY CASE WHEN status = 'open' THEN 0 ELSE 1 END,
                         due_on IS NULL, due_on
                LIMIT 50
                """,
            )
            data["deadlines"] = _rows(
                connection,
                """
                SELECT a.es_deadline, c.name AS company, a.role, a.status
                FROM applications a JOIN companies c ON c.id = a.company_id
                WHERE a.es_deadline IS NOT NULL AND a.es_deadline >= ?
                ORDER BY a.es_deadline LIMIT 30
                """,
                (day_text,),
            )
    except sqlite3.Error as exc:
        data["error"] = str(exc)
    return data


def knowledge_page(settings: Settings, *, query: str = "", tag: str = "") -> dict:
    tag = _tag_filter(tag)
    data = {"query": query, "tag": tag, "version": None, "available": False, "error": None}
    path = settings.data_root / "knowledge.db"
    if not path.exists():
        return data
    data["available"] = True
    try:
        with _readonly(path) as connection:
            data["version"] = _version(connection)
            data["stats"] = _one(
                connection,
                """
                SELECT COUNT(*) AS total,
                       COALESCE(SUM(LENGTH(content)), 0) AS chars,
                       SUM(CASE WHEN summary != '' THEN 1 ELSE 0 END) AS summarized
                FROM knowledge_sources
                """,
            )
            data["tags"] = _rows(
                connection,
                """
                SELECT tag, COUNT(*) AS count FROM knowledge_tags
                GROUP BY tag ORDER BY count DESC, tag
                """,
            )
            clauses: list[str] = []
            params: list = []
            if tag:
                clauses.append(
                    """
                    EXISTS (SELECT 1 FROM knowledge_tags kt
                            WHERE kt.source_id = s.id AND kt.tag = ?)
                    """
                )
                params.append(tag)
            use_fts = False
            if query:
                terms = [term for term in query.split() if term]
                if terms and all(len(term) >= 3 for term in terms):
                    use_fts = True
                    match_query = " AND ".join(
                        '"' + term.replace('"', '""') + '"' for term in terms
                    )
                    params = [match_query, *params]
                else:
                    for term in terms:
                        clauses.append(
                            "(s.title LIKE ? ESCAPE '\\' OR s.content LIKE ? ESCAPE '\\' "
                            "OR s.summary LIKE ? ESCAPE '\\')"
                        )
                        like = _like_pattern(term)
                        params.extend([like, like, like])
            filter_sql = f" AND {' AND '.join(clauses)}" if clauses else ""
            if use_fts:
                rows = _rows(
                    connection,
                    f"""
                    SELECT s.id, s.title, s.kind, s.summary, s.updated_at,
                           (SELECT GROUP_CONCAT(kt.tag, ', ')
                            FROM knowledge_tags kt
                            WHERE kt.source_id = s.id) AS tags,
                           snippet(knowledge_fts, 2, '【', '】', '…', 12) AS snippet
                    FROM knowledge_fts
                    JOIN knowledge_sources s ON s.id = knowledge_fts.source_id
                    WHERE knowledge_fts MATCH ?{filter_sql}
                    ORDER BY bm25(knowledge_fts) LIMIT 50
                    """,
                    tuple(params),
                )
            else:
                where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
                rows = _rows(
                    connection,
                    f"""
                    SELECT s.id, s.title, s.kind, s.summary, s.updated_at,
                           (SELECT GROUP_CONCAT(kt.tag, ', ')
                            FROM knowledge_tags kt
                            WHERE kt.source_id = s.id) AS tags,
                           substr(s.content, 1, 180) AS snippet
                    FROM knowledge_sources s{where}
                    ORDER BY updated_at DESC LIMIT 50
                    """,
                    tuple(params),
                )
            data["sources"] = rows
    except sqlite3.Error as exc:
        data["error"] = str(exc)
    return data


def knowledge_detail(settings: Settings, source_id: str) -> dict | None:
    if not source_id:
        return None
    path = settings.data_root / "knowledge.db"
    if not path.exists():
        return None
    try:
        with _readonly(path) as connection:
            rows = _rows(
                connection,
                """
                SELECT id, title, kind, content, summary, author,
                       source_path, source_url, created_at, updated_at
                FROM knowledge_sources WHERE id = ?
                """,
                (source_id,),
            )
            if not rows:
                return None
            source = rows[0]
            source["tags"] = [
                row["tag"]
                for row in _rows(
                    connection,
                    "SELECT tag FROM knowledge_tags WHERE source_id = ? ORDER BY tag",
                    (source_id,),
                )
            ]
            return source
    except sqlite3.Error:
        return None


def planning_page(settings: Settings, *, today: str | None = None) -> dict:
    day = date.fromisoformat(today) if today else date.fromisoformat(_today())
    day_text = day.isoformat()
    end7 = (day + timedelta(days=7)).isoformat()
    data = {"today": day_text, "available": False, "error": None}
    path = settings.data_root / "study.db"
    if not path.exists():
        return data
    data["available"] = True
    try:
        with _readonly(path) as connection:
            data["capacity"] = _one(
                connection,
                """
                SELECT date, available_minutes, note FROM planning_capacity
                WHERE date = ?
                """,
                (day_text,),
            )
            data["reviews"] = _rows(
                connection,
                """
                SELECT kind, review_date, period_start, period_end, created_at
                FROM planning_reviews ORDER BY created_at DESC LIMIT 10
                """,
            )
            data["tasks_today"] = _rows(
                connection,
                """
                SELECT course, title, due_on, priority, estimated_minutes, status
                FROM tasks
                WHERE status = 'open' AND due_on IS NOT NULL AND due_on <= ?
                ORDER BY due_on, priority LIMIT 50
                """,
                (day_text,),
            )
            data["tasks_week"] = _rows(
                connection,
                """
                SELECT course, title, due_on, priority, estimated_minutes, status
                FROM tasks
                WHERE status = 'open' AND due_on IS NOT NULL
                  AND due_on > ? AND due_on <= ?
                ORDER BY due_on LIMIT 50
                """,
                (day_text, end7),
            )
            data["exams"] = _rows(
                connection,
                """
                SELECT course, title, exam_on, exam_range, location FROM exams
                WHERE exam_on >= ? AND exam_on <= ? ORDER BY exam_on LIMIT 20
                """,
                (day_text, end7),
            )
            data["plans"] = _rows(
                connection,
                """
                SELECT course, material, start_page, end_page, exam_on, daily_minutes
                FROM study_plans WHERE status = 'active' ORDER BY exam_on LIMIT 20
                """,
            )
    except sqlite3.Error as exc:
        data["error"] = str(exc)
    return data


def focus_page(settings: Settings, *, today: str | None = None) -> dict:
    path = settings.data_root / "focus.db"
    result = {
        "available": False,
        "error": None,
        "status": None,
        "goal": None,
        "sessions": [],
        "analysis": None,
        "suggestions": None,
        "adaptive": None,
        "preferences": None,
        "experiments": [],
        "study_integration": {"tasks": [], "sessions": []},
    }
    if not path.exists():
        return result
    result["available"] = True
    day = today or _today()
    try:
        store = FocusStore(path, readonly=True)
        result["status"] = store.status(day=day)
        result["goal"] = store.get_goal().to_dict() if store.get_goal() else None
        result["sessions"] = [item.to_dict() for item in store.list_sessions(limit=50)]
        result["analysis"] = store.analyze(days=7, today=day)
        result["suggestions"] = store.suggest(days=7, today=day)
        result["adaptive"] = store.adaptive_suggest(days=7, today=day)
        result["preferences"] = store.get_settings()
        result["experiments"] = [
            {
                **experiment.to_dict(),
                "comparison": store.compare_experiment(experiment.id),
            }
            for experiment in store.list_experiments(limit=10)
        ]
        study_path = settings.data_root / "study.db"
        if study_path.exists():
            try:
                study = StudyStore(study_path, readonly=True)
                linked = []
                for item in store.list_sessions(limit=50):
                    if not item.study_task_id:
                        continue
                    task = study.get_task(item.study_task_id)
                    linked.append(
                        {
                            "session": item.to_dict(),
                            "task": task.to_dict() if task else None,
                        }
                    )
                result["study_integration"] = {
                    "tasks": candidate_tasks(study, store, limit=10),
                    "sessions": linked,
                }
            except (StudyError, sqlite3.Error):
                result["study_integration"] = {"tasks": [], "sessions": []}
    except (FocusError, sqlite3.Error) as exc:
        result["error"] = str(exc)
    return result


def snapshot(settings: Settings, *, today: str | None = None) -> dict:
    return {
        "dashboard": dashboard(settings, today=today),
        "study": study_page(settings, today=today),
        "focus": focus_page(settings, today=today),
        "fitness": fitness_page(settings, today=today),
        "career": career_page(settings, today=today),
        "knowledge": knowledge_page(settings),
        "planning": planning_page(settings, today=today),
    }
