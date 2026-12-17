"""学習・集中・筋トレ・就活の横断分析（読み取り専用）。

既存の Study / Fitness / Focus / Career Analytics を再利用し、実データの数値を
根拠にした提案だけを生成する。推測・因果断定は行わず、データ不足を明示する。
DB の作成・更新は行わない。
"""

from __future__ import annotations

import sqlite3
from datetime import date, timedelta
from pathlib import Path

from core.career import CareerError, CareerStore
from core.fitness import FitnessError, fitness_analytics
from core.focus import FocusError, FocusStore
from core.study import StudyError, StudyStore
from core.study_analytics import analyze as analyze_study

MAX_DAYS = 365


class PersonalInsightsError(ValueError):
    """入力・分析の検証失敗。"""


def _parse_date(value: str | date | None) -> str:
    if value is None:
        return date.today().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    try:
        return date.fromisoformat(str(value)).isoformat()
    except ValueError as exc:
        raise PersonalInsightsError("today は YYYY-MM-DD で指定してください") from exc


def _unavailable(source: str, reason: str) -> dict:
    return {
        "available": False,
        "status": "unavailable",
        "source": source,
        "metrics": {},
        "evidence": [],
        "warnings": [reason],
    }


def _status(available: bool, record_count: int) -> str:
    if not available:
        return "unavailable"
    return "ok" if record_count > 0 else "insufficient"


def _study_domain(path: Path, days: int, today: str) -> dict:
    if not path.exists():
        return _unavailable("core.study_analytics.analyze", "学習DBがありません（study.db）")
    try:
        result = analyze_study(StudyStore(path, readonly=True), days=days, today=today)
    except (StudyError, sqlite3.Error, ValueError) as exc:
        return _unavailable("core.study_analytics.analyze", f"学習分析エラー: {exc}")
    totals = result["totals"]
    tasks = result["tasks"]
    metrics = {
        "sessions": totals["sessions"],
        "minutes": totals["minutes"],
        "study_days": totals["study_days"],
        "streak_days": totals["streak_days"],
        "open_tasks": tasks["open"],
        "overdue_tasks": len(tasks["overdue"]),
        "due_today_tasks": len(tasks["due_today"]),
        "upcoming_tasks_7d": len(tasks["upcoming"]),
        "exams_within_30d": [
            {
                "course": item["course"],
                "days_left": item["days_left"],
                "shortfall_pages": item["shortfall_pages"],
            }
            for item in result["exams"]
        ],
    }
    record_count = int(totals["sessions"]) + int(tasks["open"])
    evidence = []
    if totals["sessions"]:
        evidence.append(
            f"学習セッション {totals['sessions']}件 / {totals['minutes']}分 / {totals['study_days']}日"
        )
    if tasks["open"]:
        evidence.append(
            f"未完了タスク {tasks['open']}件（期限切れ {len(tasks['overdue'])}件、"
            f"今日期限 {len(tasks['due_today'])}件）"
        )
    return {
        "available": True,
        "status": _status(True, record_count),
        "source": "core.study_analytics.analyze",
        "metrics": metrics,
        "evidence": evidence,
        "warnings": list(result.get("warnings", [])),
    }


def _focus_domain(path: Path, days: int, today: str) -> dict:
    if not path.exists():
        return _unavailable("core.focus.FocusStore.analyze", "集中DBがありません（focus.db）")
    try:
        result = FocusStore(path, readonly=True).analyze(days=days, today=today)
    except (FocusError, sqlite3.Error, ValueError) as exc:
        return _unavailable("core.focus.FocusStore.analyze", f"集中分析エラー: {exc}")
    completed = int(result["sessions"])
    abandoned = int(result["abandoned_sessions"])
    metrics = {
        "completed_sessions": completed,
        "abandoned_sessions": abandoned,
        "focus_minutes": int(result["focus_minutes"]),
        "avg_session_minutes": result["avg_session_minutes"],
        "interruptions_per_session": result["interruptions_per_session"],
        "completion_rate": result["completion_rate"],
    }
    record_count = completed + abandoned
    evidence = []
    if record_count:
        evidence.append(
            f"集中セッション 完了{completed}件 / 中断{abandoned}件 / "
            f"{result['focus_minutes']}分 / 完了率{result['completion_rate']}"
        )
        evidence.append(
            f"1セッションあたり中断 {result['interruptions_per_session']}回 / "
            f"平均 {result['avg_session_minutes']}分"
        )
    return {
        "available": True,
        "status": _status(True, record_count),
        "source": "core.focus.FocusStore.analyze",
        "metrics": metrics,
        "evidence": evidence,
        "warnings": [],
    }


def _fitness_domain(path: Path, days: int, today: str) -> dict:
    if not path.exists():
        return _unavailable(
            "core.fitness.fitness_analytics", "フィットネスDBがありません（fitness.db）"
        )
    try:
        result = fitness_analytics(path, days=days, today=today)
    except (FitnessError, sqlite3.Error, ValueError) as exc:
        return _unavailable("core.fitness.fitness_analytics", f"フィットネス分析エラー: {exc}")
    if not result.get("available"):
        return _unavailable("core.fitness.fitness_analytics", "フィットネス記録がありません")
    totals = result["totals"]
    wellness = result["wellness"]
    metrics = {
        "sessions": totals["sessions"],
        "working_sets": totals["working_sets"],
        "training_days": totals["training_days"],
        "training_days_per_week": totals["training_days_per_week"],
        "wellness_entries": wellness["entries"],
        "avg_sleep_hours": wellness["avg_sleep_hours"],
        "avg_fatigue": wellness["avg_fatigue"],
        "high_fatigue_days": wellness["high_fatigue_days"],
    }
    record_count = int(totals["sessions"])
    evidence = []
    if record_count:
        evidence.append(
            f"トレーニング {totals['sessions']}回 / {totals['training_days']}日 / "
            f"{totals['working_sets']}セット"
        )
    if wellness["entries"]:
        evidence.append(
            f"体調記録 {wellness['entries']}件 / 平均睡眠 {wellness['avg_sleep_hours']}時間 / "
            f"平均疲労度 {wellness['avg_fatigue']}"
        )
    return {
        "available": True,
        "status": _status(True, record_count),
        "source": "core.fitness.fitness_analytics",
        "metrics": metrics,
        "evidence": evidence,
        "warnings": list(result.get("warnings", [])),
    }


def _career_domain(path: Path, days: int, today: str) -> dict:
    if not path.exists():
        return _unavailable("core.career.CareerStore.summary", "就活DBがありません（career.db）")
    try:
        result = CareerStore(path, readonly=True).summary(days=days, today=today)
    except (CareerError, sqlite3.Error, ValueError) as exc:
        return _unavailable("core.career.CareerStore.summary", f"就活分析エラー: {exc}")
    applications = result["applications"]
    tasks = result["tasks"]
    interviews = result["interviews"]
    deadlines = result["deadlines"]
    metrics = {
        "applications_total": applications["total"],
        "applications_active": applications["active"],
        "interviews_upcoming_7d": interviews["upcoming_7d"],
        "interviews_done_in_period": interviews["done_in_period"],
        "open_tasks": tasks["open"],
        "overdue_tasks": tasks["overdue"],
        "due_today_tasks": tasks["due_today"],
        "upcoming_tasks_7d": tasks["next_7d"],
        "overdue_deadlines": len(deadlines["overdue"]),
        "upcoming_deadlines": len(deadlines["upcoming"]),
        "stale_applications": len(result["stale_applications"]),
    }
    record_count = (
        int(applications["total"])
        + int(tasks["open"])
        + int(interviews["upcoming_7d"])
        + int(interviews["done_in_period"])
        + int(result["status_events_in_period"])
    )
    evidence = []
    if applications["total"]:
        evidence.append(
            f"応募 {applications['total']}件（進行中 {applications['active']}件）"
        )
    if tasks["open"] or deadlines["upcoming"] or deadlines["overdue"]:
        evidence.append(
            f"就活TODO 未完了{tasks['open']}件 / 期限切れ{tasks['overdue']}件 / "
            f"14日以内の期限 {len(deadlines['upcoming'])}件"
        )
    if interviews["upcoming_7d"] or interviews["done_in_period"]:
        evidence.append(
            f"面接 7日以内{interviews['upcoming_7d']}件 / 期間内実施{interviews['done_in_period']}件"
        )
    return {
        "available": True,
        "status": _status(True, record_count),
        "source": "core.career.CareerStore.summary",
        "metrics": metrics,
        "evidence": evidence,
        "warnings": list(result.get("warnings", [])),
    }


def _suggestion(
    *,
    key: str,
    priority: str,
    title: str,
    domains: list[str],
    evidence: list[str],
    action: str,
) -> dict:
    if not evidence:
        raise PersonalInsightsError(f"提案 {key} に根拠がありません")
    return {
        "key": key,
        "priority": priority,
        "title": title,
        "domains": domains,
        "evidence": evidence,
        "action": action,
    }


def _build_suggestions(domains: dict) -> list[dict]:
    study = domains["study"]
    focus = domains["focus"]
    fitness = domains["fitness"]
    career = domains["career"]
    sm = study["metrics"]
    fm = focus["metrics"]
    gm = fitness["metrics"]
    cm = career["metrics"]
    suggestions: list[dict] = []

    study_overdue = int(sm.get("overdue_tasks", 0))
    study_today = int(sm.get("due_today_tasks", 0))
    career_overdue = int(cm.get("overdue_tasks", 0))
    career_due = int(cm.get("due_today_tasks", 0))

    if study["status"] == "ok" and career["status"] == "ok" and (
        study_overdue or study_today
    ) and (career_overdue or career_due):
        suggestions.append(
            _suggestion(
                key="deadlines_both",
                priority="high",
                title="学習と就活の期限切れ・今日期限を先に整理する",
                domains=["study", "career"],
                evidence=[
                    f"学習: 期限切れ{study_overdue}件 / 今日期限{study_today}件",
                    f"就活: 期限切れ{career_overdue}件 / 今日期限{career_due}件",
                ],
                action="今日のうちに各1件ずつ完了または期限変更し、残件数を翌日確認する",
            )
        )
    elif study["status"] == "ok" and (study_overdue or study_today):
        suggestions.append(
            _suggestion(
                key="study_deadlines",
                priority="medium" if study_overdue else "low",
                title="学習タスクの期限を確認する",
                domains=["study"],
                evidence=[
                    f"学習: 期限切れ{study_overdue}件 / 今日期限{study_today}件"
                ],
                action="期限切れ・今日期限のタスクを完了するか繰り越す",
            )
        )
    elif career["status"] == "ok" and (career_overdue or career_due):
        suggestions.append(
            _suggestion(
                key="career_deadlines",
                priority="medium" if career_overdue else "low",
                title="就活の期限を確認する",
                domains=["career"],
                evidence=[
                    f"就活: 期限切れ{career_overdue}件 / 今日期限{career_due}件"
                ],
                action="期限切れ・今日期限のES/TODOを完了するか日程を調整する",
            )
        )

    if study["status"] == "ok" and career["status"] == "ok" and (
        int(cm.get("interviews_upcoming_7d", 0))
        or int(cm.get("upcoming_deadlines", 0))
    ) and (int(sm.get("open_tasks", 0)) or int(sm.get("upcoming_tasks_7d", 0))):
        suggestions.append(
            _suggestion(
                key="career_study_load",
                priority="medium",
                title="面接・ES期限と学習タスクを同じ週で調整する",
                domains=["study", "career"],
                evidence=[
                    f"就活: 7日以内の面接{cm.get('interviews_upcoming_7d', 0)}件 / "
                    f"14日以内の期限{cm.get('upcoming_deadlines', 0)}件",
                    f"学習: 未完了タスク{sm.get('open_tasks', 0)}件 / "
                    f"7日以内の期限{sm.get('upcoming_tasks_7d', 0)}件",
                ],
                action="週次計画で面接・ES期限を先に固定し、空いた時間に学習タスクを配置する",
            )
        )

    if focus["status"] == "ok":
        completion = float(fm.get("completion_rate", 0.0))
        interruptions = float(fm.get("interruptions_per_session", 0.0))
        if completion < 0.7 or interruptions >= 1.0:
            suggestions.append(
                _suggestion(
                    key="focus_quality",
                    priority="medium",
                    title="集中セッションの中断要因を減らす",
                    domains=["focus"],
                    evidence=[
                        f"完了率 {completion} / 1セッションあたり中断 {interruptions}回",
                        f"平均集中時間 {fm.get('avg_session_minutes', 0)}分",
                    ],
                    action="短めのセッションで開始し、通知やアプリ切り替えの要因を1つずつ確認する",
                )
            )
        else:
            suggestions.append(
                _suggestion(
                    key="focus_maintain",
                    priority="low",
                    title="現在の集中ペースを維持する",
                    domains=["focus"],
                    evidence=[
                        f"完了率 {completion} / 中断 {interruptions}回/セッション",
                        f"平均集中時間 {fm.get('avg_session_minutes', 0)}分",
                    ],
                    action="同じ長さ・時間帯で記録を継続し、崩れた日だけ振り返りを追加する",
                )
            )

    if study["status"] == "ok" and focus["status"] == "insufficient":
        suggestions.append(
            _suggestion(
                key="study_focus_link",
                priority="low",
                title="学習時に集中セッションも記録する",
                domains=["study", "focus"],
                evidence=[
                    f"学習セッション {sm.get('sessions', 0)}件",
                    "期間内の集中セッション記録 0件",
                ],
                action="学習を始めるときに Focus セッションを開始し、終了後に振り返りを記録する",
            )
        )

    if fitness["status"] == "ok":
        sessions = int(gm.get("sessions", 0))
        wellness_entries = int(gm.get("wellness_entries", 0))
        sleep = gm.get("avg_sleep_hours")
        fatigue = gm.get("avg_fatigue")
        high_fatigue = int(gm.get("high_fatigue_days", 0))
        if wellness_entries == 0:
            suggestions.append(
                _suggestion(
                    key="fitness_recovery_log",
                    priority="low",
                    title="トレーニングと体調記録をセットで残す",
                    domains=["fitness"],
                    evidence=[
                        f"トレーニング {sessions}回 / 体調記録 0件"
                    ],
                    action="睡眠時間と疲労度を記録し、次回の強度判断に使う",
                )
            )
        elif (sleep is not None and float(sleep) < 7.0) or (
            fatigue is not None and float(fatigue) >= 6.5
        ) or high_fatigue:
            evidence = []
            if sleep is not None:
                evidence.append(f"平均睡眠時間 {sleep}時間")
            if fatigue is not None:
                evidence.append(f"平均疲労度 {fatigue}（10段階）")
            if high_fatigue:
                evidence.append(f"疲労度8以上の日 {high_fatigue}日")
            suggestions.append(
                _suggestion(
                    key="fitness_recovery",
                    priority="medium",
                    title="睡眠・疲労度に合わせてトレーニング強度を調整する",
                    domains=["fitness"],
                    evidence=evidence,
                    action="睡眠確保を優先し、高疲労日は強度を下げるか休養に置き換える",
                )
            )

    return suggestions


def generate_personal_insights(
    data_root: str | Path,
    *,
    days: int = 14,
    today: str | date | None = None,
) -> dict:
    try:
        days_value = int(days)
    except (TypeError, ValueError) as exc:
        raise PersonalInsightsError("days は整数で指定してください") from exc
    if not 1 <= days_value <= MAX_DAYS:
        raise PersonalInsightsError(f"days は 1〜{MAX_DAYS} で指定してください")
    today_value = _parse_date(today)
    start = (date.fromisoformat(today_value) - timedelta(days=days_value - 1)).isoformat()
    root = Path(data_root).expanduser()

    domains = {
        "study": _study_domain(root / "study.db", days_value, today_value),
        "focus": _focus_domain(root / "focus.db", days_value, today_value),
        "fitness": _fitness_domain(root / "fitness.db", days_value, today_value),
        "career": _career_domain(root / "career.db", days_value, today_value),
    }
    gaps = [
        {
            "domain": name,
            "status": item["status"],
            "reason": (
                "DBが未作成または分析不可"
                if item["status"] == "unavailable"
                else "期間内の記録が0件"
            ),
        }
        for name, item in domains.items()
        if item["status"] != "ok"
    ]
    suggestions = _build_suggestions(domains)
    limitations = [
        "既存DBの実測値のみを根拠にした決定論的分析で、因果関係や心理状態は推定しません。",
        "記録がないドメインは提案の対象外とし、データ不足として表示します。",
    ]
    if gaps:
        limitations.append(
            "データ不足のドメイン: "
            + ", ".join(f"{gap['domain']}({gap['reason']})" for gap in gaps)
        )
    if not suggestions:
        suggestions.append(
            {
                "key": "insufficient_data",
                "priority": "info",
                "title": "データ不足のため生活改善の判断を保留する",
                "domains": [gap["domain"] for gap in gaps],
                "evidence": [
                    f"{gap['domain']}: {gap['reason']}" for gap in gaps
                ]
                or ["全ドメインの期間内記録が0件"],
                "action": "学習・集中・筋トレ・就活のいずれかを1件以上記録してから再分析する",
            }
        )
    return {
        "period": {"start": start, "end": today_value, "days": days_value},
        "readonly": True,
        "domains": domains,
        "data_gaps": gaps,
        "suggestions": suggestions,
        "limitations": limitations,
    }
