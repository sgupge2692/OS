"""学習・集中行動の詳細分析（読み取り専用）。

Focus / Study の既存ログを集計し、時間帯・アプリ利用・切替・中断・再開・
計画達成・進捗・休憩・曜日・予定差を返す。アプリ利用時間を無駄と断定せず、
サンプル不足時は傾向を断定しない。既存 DB は変更しない。
"""

from __future__ import annotations

import sqlite3
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

from core.focus import FocusError, FocusStore
from core.study import StudyError, StudyStore
from core.study_analytics import analyze as analyze_study

LOCAL_TIMEZONE = ZoneInfo("Asia/Tokyo")
MIN_TREND_SESSIONS = 5
MIN_PROGRESS_SESSIONS = 3
WEEKDAY_LABELS = ("月", "火", "水", "木", "金", "土", "日")


class BehaviorAnalysisError(ValueError):
    """入力検証の失敗。"""


def _parse_today(value: str | date | None) -> date:
    if value is None:
        return datetime.now(LOCAL_TIMEZONE).date()
    if isinstance(value, date):
        return value
    try:
        return date.fromisoformat(str(value))
    except ValueError as exc:
        raise BehaviorAnalysisError("today は YYYY-MM-DD で指定してください") from exc


def _pages(session) -> int:
    if session.start_page is None or session.end_page is None:
        return 0
    return max(0, int(session.end_page) - int(session.start_page) + 1)


def _empty(status: str, reason: str) -> dict:
    return {"status": status, "reason": reason}


def _unavailable(reason: str) -> dict:
    return {"status": "unavailable", "reason": reason}


def _duration_bucket(minutes: int) -> str:
    if minutes < 30:
        return "under_30"
    if minutes < 60:
        return "30_59"
    if minutes < 90:
        return "60_89"
    return "90_plus"


def _duration_progress(study: StudyStore | None, start: date, end: date) -> dict:
    if study is None:
        return _unavailable("study.db がありません")
    try:
        sessions = [
            item
            for item in study.list_sessions(since=start.isoformat(), limit=10000)
            if start.isoformat() <= item.studied_on <= end.isoformat()
        ]
    except (StudyError, sqlite3.Error, ValueError) as exc:
        return _unavailable(f"学習データを読み取れませんでした: {exc}")
    labels = {
        "under_30": "30分未満",
        "30_59": "30〜59分",
        "60_89": "60〜89分",
        "90_plus": "90分以上",
    }
    buckets = {
        key: {
            "bucket": key,
            "label": label,
            "sessions": 0,
            "minutes": 0,
            "pages": 0,
        }
        for key, label in labels.items()
    }
    total_pages = 0
    for session in sessions:
        bucket = buckets[_duration_bucket(int(session.minutes))]
        pages = _pages(session)
        total_pages += pages
        bucket["sessions"] += 1
        bucket["minutes"] += int(session.minutes)
        bucket["pages"] += pages
    for bucket in buckets.values():
        bucket["avg_pages_per_session"] = (
            round(bucket["pages"] / bucket["sessions"], 1)
            if bucket["sessions"]
            else None
        )
        bucket["pages_per_minute"] = (
            round(bucket["pages"] / bucket["minutes"], 2)
            if bucket["minutes"]
            else None
        )
    items = [buckets[key] for key in labels]
    if not sessions:
        return {
            "status": "insufficient",
            "reason": "期間内の学習セッションがありません",
            "sessions": 0,
            "pages": 0,
            "buckets": items,
        }
    if total_pages == 0:
        return {
            "status": "insufficient",
            "reason": "ページ進捗の記録がありません",
            "sessions": len(sessions),
            "pages": 0,
            "buckets": items,
        }
    if len(sessions) < MIN_PROGRESS_SESSIONS:
        return {
            "status": "insufficient",
            "reason": f"傾向判断には{MIN_PROGRESS_SESSIONS}件以上の学習セッションが必要です",
            "sessions": len(sessions),
            "pages": total_pages,
            "buckets": items,
        }
    return {
        "status": "ok",
        "reason": None,
        "sessions": len(sessions),
        "pages": total_pages,
        "buckets": items,
        "note": "セッション時間とページ進捗の関係であり、因果関係や学習効率の優劣は断定しません。",
    }


def _weekday_trends(focus_sessions: list, study_sessions: list) -> dict:
    rows = [
        {
            "weekday": index,
            "label": WEEKDAY_LABELS[index],
            "study_sessions": 0,
            "study_minutes": 0,
            "pages": 0,
            "focus_sessions": 0,
            "focus_minutes": 0,
            "interruptions": 0,
        }
        for index in range(7)
    ]
    study_count = 0
    for session in study_sessions:
        try:
            index = date.fromisoformat(session.studied_on).weekday()
        except ValueError:
            continue
        row = rows[index]
        row["study_sessions"] += 1
        row["study_minutes"] += int(session.minutes)
        row["pages"] += _pages(session)
        study_count += 1
    focus_count = 0
    for session in focus_sessions:
        if session.status not in ("completed", "abandoned"):
            continue
        try:
            index = date.fromisoformat(session.started_on).weekday()
        except ValueError:
            continue
        row = rows[index]
        row["focus_sessions"] += 1
        if session.status == "completed":
            row["focus_minutes"] += int(session.actual_minutes or 0)
        row["interruptions"] += int(session.interruption_count or 0)
        focus_count += 1
    if study_count + focus_count == 0:
        return {"status": "insufficient", "reason": "曜日別の記録がありません", "days": rows}
    return {
        "status": "ok",
        "reason": None,
        "days": rows,
        "note": "記録のある曜日のみ集計しています。曜日差は生活リズムなど他の要因と分離できません。",
    }


def _plan_metrics(tasks: list, start: date, end: date, actual_minutes: int) -> tuple[dict, dict]:
    start_text, end_text = start.isoformat(), end.isoformat()
    planned_tasks = [
        task
        for task in tasks
        if task.status in ("open", "done")
        and (
            (task.due_on and start_text <= task.due_on <= end_text)
            or (task.plan_date and start_text <= task.plan_date <= end_text)
        )
    ]
    completed_tasks = [task for task in planned_tasks if task.status == "done"]
    open_tasks = [task for task in planned_tasks if task.status == "open"]
    cancelled_tasks = [
        task
        for task in tasks
        if task.status == "cancelled"
        and (
            (task.due_on and start_text <= task.due_on <= end_text)
            or (task.plan_date and start_text <= task.plan_date <= end_text)
        )
    ]
    if not planned_tasks:
        achievement = {
            "status": "insufficient",
            "reason": "期間内に予定タスクがありません",
            "planned_tasks": 0,
            "completed_tasks": 0,
            "open_tasks": 0,
            "cancelled_tasks": len(cancelled_tasks),
            "rate_pct": None,
        }
    else:
        achievement = {
            "status": "ok",
            "reason": None,
            "planned_tasks": len(planned_tasks),
            "completed_tasks": len(completed_tasks),
            "open_tasks": len(open_tasks),
            "cancelled_tasks": len(cancelled_tasks),
            "rate_pct": round(len(completed_tasks) / len(planned_tasks) * 100, 1),
        }
    estimated = sum(int(task.estimated_minutes or 0) for task in planned_tasks)
    missing_estimates = sum(1 for task in planned_tasks if not task.estimated_minutes)
    if estimated == 0:
        plan_vs_actual = {
            "status": "insufficient",
            "reason": "予定工数の記録がありません",
            "planned_minutes": 0,
            "actual_minutes": actual_minutes,
            "difference_minutes": None,
            "ratio": None,
            "planned_tasks": len(planned_tasks),
            "tasks_without_estimate": missing_estimates,
        }
    else:
        plan_vs_actual = {
            "status": "ok",
            "reason": None,
            "planned_minutes": estimated,
            "actual_minutes": actual_minutes,
            "difference_minutes": actual_minutes - estimated,
            "ratio": round(actual_minutes / estimated, 2),
            "planned_tasks": len(planned_tasks),
            "tasks_without_estimate": missing_estimates,
        }
    return achievement, plan_vs_actual


def analyze_behavior(
    data_root: str | Path,
    *,
    days: int = 14,
    today: str | date | None = None,
) -> dict:
    try:
        days_value = int(days)
    except (TypeError, ValueError) as exc:
        raise BehaviorAnalysisError("days は整数で指定してください") from exc
    if not 1 <= days_value <= 366:
        raise BehaviorAnalysisError("days は 1〜366 で指定してください")
    end = _parse_today(today)
    start = end - timedelta(days=days_value - 1)
    root = Path(data_root).expanduser()
    focus_path = root / "focus.db"
    study_path = root / "study.db"

    limitations = [
        "既存ログの実測集計であり、因果関係や心理状態は推定しません。",
        "アプリ使用時間は学習・娯楽などの目的を自動判定しません。分類は記録時の入力に依存します。",
    ]
    data_gaps: list[dict] = []
    questions: list[str] = []
    findings: list[dict] = []

    focus = None
    focus_error = None
    consent_enabled = False
    if not focus_path.exists():
        focus_error = "focus.db がありません"
    else:
        try:
            focus = FocusStore(focus_path, readonly=True)
            consent_enabled = bool(focus.consent_status().enabled)
        except (FocusError, sqlite3.Error, ValueError) as exc:
            focus_error = f"集中データを読み取れませんでした: {exc}"

    focus_sessions: list = []
    focus_analysis: dict | None = None
    if focus is not None:
        try:
            focus_analysis = focus.analyze(days=days_value, today=end.isoformat())
            focus_sessions = [
                item
                for item in focus.list_sessions(limit=10000, since=start.isoformat())
                if start.isoformat() <= item.started_on <= end.isoformat()
            ]
        except (FocusError, sqlite3.Error, ValueError) as exc:
            focus_error = f"集中分析に失敗しました: {exc}"
            focus = None

    study = None
    study_error = None
    study_sessions: list = []
    study_totals = {"sessions": 0, "minutes": 0, "pages": 0}
    study_tasks: list = []
    if not study_path.exists():
        study_error = "study.db がありません"
    else:
        try:
            study = StudyStore(study_path, readonly=True)
            study_analysis = analyze_study(study, days=days_value, today=end.isoformat())
            study_totals = {
                "sessions": int(study_analysis["totals"]["sessions"]),
                "minutes": int(study_analysis["totals"]["minutes"]),
                "pages": int(study_analysis["totals"]["pages"]),
            }
            study_sessions = [
                item
                for item in study.list_sessions(since=start.isoformat(), limit=10000)
                if start.isoformat() <= item.studied_on <= end.isoformat()
            ]
            study_tasks = study.list_tasks(limit=10000)
        except (StudyError, sqlite3.Error, ValueError) as exc:
            study_error = f"学習データを読み取れませんでした: {exc}"
            study = None

    if focus_error:
        data_gaps.append({"domain": "focus", "reason": focus_error})
    if study_error:
        data_gaps.append({"domain": "study", "reason": study_error})

    ended_sessions = 0
    if focus_analysis is not None:
        ended_sessions = int(focus_analysis["sessions"]) + int(
            focus_analysis["abandoned_sessions"]
        )

    time_of_day = _unavailable(focus_error or "集中データがありません")
    if focus_analysis is not None:
        buckets = [
            {
                "window": item["window"],
                "label": item["label"],
                "sessions": item["sessions"],
                "focus_minutes": item["focus_minutes"],
                "interruptions": item["interruptions"],
                "avg_session_minutes": item["avg_session_minutes"],
            }
            for item in focus_analysis["time_of_day"]
        ]
        if ended_sessions == 0:
            time_of_day = {
                "status": "insufficient",
                "reason": "期間内の集中セッションがありません",
                "required_sessions": MIN_TREND_SESSIONS,
                "sessions": 0,
                "best_window": None,
                "buckets": buckets,
            }
        else:
            sufficient = ended_sessions >= MIN_TREND_SESSIONS
            best = None
            if sufficient:
                best_bucket = max(buckets, key=lambda item: (item["focus_minutes"], item["sessions"]))
                if best_bucket["sessions"] > 0:
                    best = {
                        "window": best_bucket["window"],
                        "label": best_bucket["label"],
                        "focus_minutes": best_bucket["focus_minutes"],
                        "sessions": best_bucket["sessions"],
                    }
            time_of_day = {
                "status": "ok" if sufficient else "insufficient",
                "reason": (
                    None
                    if sufficient
                    else f"傾向判断には{MIN_TREND_SESSIONS}件以上の集中セッションが必要です"
                ),
                "required_sessions": MIN_TREND_SESSIONS,
                "sessions": ended_sessions,
                "best_window": best,
                "buckets": buckets,
                "note": "集中時間の合計が最も多い時間帯であり、時間帯の優劣を証明するものではありません。",
            }
            if best is not None:
                findings.append(
                    {
                        "key": "focus_time_of_day",
                        "title": f"集中時間が最も長い時間帯は{best['label']}",
                        "evidence": [
                            f"{best['label']}: 完了セッション{best['sessions']}件 / "
                            f"{best['focus_minutes']}分（期間内 {ended_sessions}セッション）"
                        ],
                    }
                )
    app_usage: dict
    app_switches: dict
    if focus is None or focus_analysis is None:
        reason = focus_error or "集中データがありません"
        app_usage = _unavailable(reason)
        app_switches = _unavailable(reason)
    elif not consent_enabled:
        reason = "アプリ使用ログの収集同意が無効です"
        app_usage = {
            "status": "disabled",
            "reason": reason,
            "total_minutes": 0,
            "by_app": [],
            "by_category": [],
        }
        app_switches = {
            "status": "disabled",
            "reason": reason,
            "count": 0,
            "per_session": None,
            "top_pairs": [],
        }
        data_gaps.append({"domain": "app_usage", "reason": reason})
    else:
        try:
            usage_items = [
                item
                for item in focus.list_app_usage(since=start.isoformat(), limit=10000)
                if start.isoformat() <= item.used_on <= end.isoformat()
            ]
        except (FocusError, sqlite3.Error, ValueError):
            usage_items = []
        by_app: dict[str, dict] = {}
        by_category: dict[str, int] = {}
        for item in usage_items:
            entry = by_app.setdefault(
                item.app_name,
                {"app_name": item.app_name, "minutes": 0, "categories": []},
            )
            entry["minutes"] += int(item.minutes)
            if item.category not in entry["categories"]:
                entry["categories"].append(item.category)
            by_category[item.category] = by_category.get(item.category, 0) + int(item.minutes)
        apps = sorted(by_app.values(), key=lambda item: (-item["minutes"], item["app_name"]))
        total_usage = sum(int(item.minutes) for item in usage_items)
        confirm_apps = [
            item for item in apps if set(item["categories"]) & {"entertainment", "other"}
        ]
        for item in confirm_apps:
            questions.append(f"{item['app_name']} の利用は学習目的でしたか？")
        app_usage = {
            "status": "ok" if usage_items else "insufficient",
            "reason": None if usage_items else "期間内のアプリ使用ログがありません",
            "total_minutes": total_usage,
            "by_app": apps,
            "by_category": [
                {"category": category, "minutes": minutes}
                for category, minutes in sorted(
                    by_category.items(), key=lambda pair: (-pair[1], pair[0])
                )
            ],
            "purpose_confirmation_required": bool(confirm_apps),
            "questions": [
                f"{item['app_name']} の利用は学習目的でしたか？" for item in confirm_apps
            ],
            "note": "アプリ使用時間だけでは無駄な時間と断定しません。学習目的だったか確認が必要です。",
        }
        switches = focus_analysis["app_switches"]
        switch_count = int(switches["count"])
        app_switches = {
            "status": "ok" if switch_count > 0 else "insufficient",
            "reason": None if switch_count > 0 else "期間内のアプリ切り替えログがありません",
            "count": switch_count,
            "per_session": (
                round(switch_count / ended_sessions, 2) if ended_sessions else None
            ),
            "top_pairs": list(switches.get("by_pair") or [])[:10],
        }
        if switch_count:
            findings.append(
                {
                    "key": "app_switch_count",
                    "title": "アプリ切り替えが記録されています",
                    "evidence": [
                        f"切り替え {switch_count}回 / 集中セッション {ended_sessions}件"
                    ],
                }
            )

    interruptions = _unavailable(focus_error or "集中データがありません")
    recovery = _unavailable(focus_error or "集中データがありません")
    breaks = _unavailable(focus_error or "集中データがありません")
    if focus_analysis is not None:
        interruption_total = int(focus_analysis["interruptions"])
        interruptions = {
            "status": "ok" if ended_sessions else "insufficient",
            "reason": None if ended_sessions else "期間内の集中セッションがありません",
            "total": interruption_total,
            "per_session": focus_analysis["interruptions_per_session"],
            "by_reason": list(focus_analysis["interruptions_by_reason"]),
            "by_category": list(focus_analysis["interruptions_by_category"]),
        }
        if ended_sessions and focus_analysis["interruptions_per_session"] >= 1.0:
            findings.append(
                {
                    "key": "interruption_rate",
                    "title": "1セッションあたりの中断回数が多めです",
                    "evidence": [
                        f"中断 {interruption_total}回 / セッション {ended_sessions}件 "
                        f"（平均 {focus_analysis['interruptions_per_session']}回）"
                    ],
                }
            )
        break_return = focus_analysis["break_return"]
        recovery = {
            "status": "ok" if break_return["count"] else "insufficient",
            "reason": None if break_return["count"] else "一時停止・再開の記録がありません",
            "metric": "pause_resume_proxy",
            "count": break_return["count"],
            "avg_minutes": break_return["avg_minutes"],
            "median_minutes": break_return["median_minutes"],
            "min_minutes": break_return["min_minutes"],
            "max_minutes": break_return["max_minutes"],
            "note": (
                "中断ログと再開ログが直接対応していないため、"
                "一時停止から再開までの時間を代理指標として表示します。"
            ),
        }
        breaks = {
            "status": "ok" if break_return["count"] else "insufficient",
            "reason": None if break_return["count"] else "休憩記録がありません",
            "count": break_return["count"],
            "per_session": (
                round(break_return["count"] / ended_sessions, 2) if ended_sessions else None
            ),
            "avg_minutes": break_return["avg_minutes"],
        }

    if study is not None:
        plan_achievement, study_plan_vs_actual = _plan_metrics(
            study_tasks, start, end, study_totals["minutes"]
        )
    else:
        plan_achievement = _unavailable(study_error or "study.db がありません")
        study_plan_vs_actual = _unavailable(study_error or "study.db がありません")
    if plan_achievement.get("status") == "ok":
        findings.append(
            {
                "key": "plan_achievement",
                "title": f"期間内の計画達成率は {plan_achievement['rate_pct']}%",
                "evidence": [
                    f"完了 {plan_achievement['completed_tasks']}件 / "
                    f"予定 {plan_achievement['planned_tasks']}件"
                ],
            }
        )
    duration_progress = _duration_progress(study, start, end)
    weekday = _weekday_trends(focus_sessions, study_sessions)

    focus_plan_vs_actual: dict
    if focus_analysis is None:
        focus_plan_vs_actual = _unavailable(focus_error or "集中データがありません")
    else:
        ended = [item for item in focus_sessions if item.status in ("completed", "abandoned")]
        planned_minutes = sum(int(item.planned_minutes) for item in ended)
        actual_focus = sum(
            int(item.actual_minutes or 0)
            for item in ended
            if item.status == "completed"
        )
        if not ended:
            focus_plan_vs_actual = {
                "status": "insufficient",
                "reason": "期間内の集中セッションがありません",
                "planned_minutes": 0,
                "actual_minutes": 0,
                "difference_minutes": None,
                "ratio": None,
            }
        else:
            focus_plan_vs_actual = {
                "status": "ok",
                "reason": None,
                "planned_minutes": planned_minutes,
                "actual_minutes": actual_focus,
                "difference_minutes": actual_focus - planned_minutes,
                "ratio": (
                    round(actual_focus / planned_minutes, 2) if planned_minutes else None
                ),
            }

    if study_error:
        limitations.append(f"学習データ: {study_error}")
    if focus_error:
        limitations.append(f"集中データ: {focus_error}")
    if not consent_enabled and focus is not None:
        limitations.append("アプリ使用・切り替えログは同意が無効なため分析に含めていません。")
    limitations.append("記録がない項目は推測で補完せず、データ不足として扱います。")

    return {
        "period": {
            "start": start.isoformat(),
            "end": end.isoformat(),
            "days": days_value,
            "timezone": "Asia/Tokyo",
        },
        "readonly": True,
        "sample": {
            "focus_ended_sessions": ended_sessions,
            "study_sessions": study_totals["sessions"],
            "min_trend_sessions": MIN_TREND_SESSIONS,
        },
        "time_of_day": time_of_day,
        "app_usage": app_usage,
        "app_switches": app_switches,
        "interruptions": interruptions,
        "interruption_recovery": recovery,
        "plan_achievement": plan_achievement,
        "duration_progress": duration_progress,
        "breaks": breaks,
        "weekday": weekday,
        "plan_vs_actual": {
            "study": study_plan_vs_actual,
            "focus": focus_plan_vs_actual,
        },
        "findings": findings,
        "questions": list(dict.fromkeys(questions)),
        "data_gaps": data_gaps,
        "limitations": limitations,
    }
