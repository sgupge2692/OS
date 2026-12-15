"""筋トレ・体重・体調の Skill。"""

from __future__ import annotations

import sys
from datetime import date
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import load_settings  # noqa: E402
from core.fitness import FitnessError, FitnessStore, fitness_analytics  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402

ACTIONS = (
    "exercise_add",
    "exercise_list",
    "log",
    "sets",
    "body_log",
    "body_list",
    "wellness_log",
    "status",
    "suggest",
    "analytics",
)


def _store(context: SkillContext) -> FitnessStore:
    settings = context.settings or load_settings()
    return FitnessStore(settings.data_root / "fitness.db")


@skill(
    "health.fitness",
    "0.1.0",
    "筋トレ・体重・体調を記録し、漸進的負荷の目安を返す",
    capabilities=("health", "fitness", "workout", "body", "progressive_overload"),
    risk_level="low",
    input_schema={
        "action": "exercise_add/exercise_list/log/sets/body_log/body_list/wellness_log/status/suggest/analytics",
        "exercise": "種目名 / 種目ID（log・sets・suggest）",
        "reps": "回数（log）",
        "weight_kg": "重量 kg（log・body_log）",
        "rpe": "RPE 1〜10（log）",
        "kind": "push/pull/legs/upper/lower/full/cardio/other（log）",
        "performed_on": "実施日 YYYY-MM-DD（log）",
        "measured_on": "測定日 YYYY-MM-DD（body_log）",
        "fatigue": "疲労度 1〜10（wellness_log）",
        "sleep_hours": "睡眠時間（wellness_log）",
        "days": "集計日数（status）",
    },
    output_schema={
        "exercise": "種目",
        "exercises": "種目一覧",
        "set": "セット記録",
        "sets": "セット履歴",
        "body": "身体記録",
        "wellness": "体調記録",
        "summary": "期間サマリ",
        "suggestion": "漸進的負荷の目安",
        "analytics": "期間別のトレーニング分析",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action")
    if action not in ACTIONS:
        raise FitnessError(f"不正な action です: {action}")
    if action == "analytics":
        settings = context.settings or load_settings()
        report = fitness_analytics(
            settings.data_root / "fitness.db",
            days=int(payload.get("days", 28)),
            today=payload.get("today"),
        )
        return SkillResult(outputs=report, warnings=list(report.get("warnings") or []))
    store = _store(context)

    if action == "exercise_add":
        exercise = store.add_exercise(
            name=payload.get("name", ""),
            muscle_group=payload.get("muscle_group"),
            unit=payload.get("unit", "kg"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=exercise.to_dict())

    if action == "exercise_list":
        exercises = store.list_exercises(muscle_group=payload.get("muscle_group"))
        return SkillResult(outputs={"exercises": [exercise.to_dict() for exercise in exercises]})

    if action == "log":
        workout_set = store.log_set(
            exercise=payload.get("exercise", ""),
            performed_on=payload.get("performed_on", date.today()),
            reps=payload.get("reps", 0),
            weight_kg=payload.get("weight_kg"),
            rpe=payload.get("rpe"),
            kind=payload.get("kind"),
            is_warmup=bool(payload.get("is_warmup", False)),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=workout_set.to_dict())

    if action == "sets":
        sets = store.list_sets(
            exercise=payload.get("exercise"),
            since=payload.get("since"),
            limit=int(payload.get("limit", 50)),
        )
        return SkillResult(outputs={"sets": [workout_set.to_dict() for workout_set in sets]})

    if action == "body_log":
        metric = store.log_body(
            measured_on=payload.get("measured_on", date.today()),
            weight_kg=payload.get("weight_kg"),
            body_fat_pct=payload.get("body_fat_pct"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=metric.to_dict())

    if action == "body_list":
        metrics = store.list_body_metrics(limit=int(payload.get("limit", 50)))
        return SkillResult(outputs={"metrics": [metric.to_dict() for metric in metrics]})

    if action == "wellness_log":
        log = store.log_wellness(
            logged_on=payload.get("logged_on", date.today()),
            sleep_hours=payload.get("sleep_hours"),
            fatigue=payload.get("fatigue"),
            notes=payload.get("notes"),
        )
        return SkillResult(outputs=log.to_dict())

    if action == "status":
        summary = store.summary(
            days=int(payload.get("days", 7)),
            today=payload.get("today"),
        )
        return SkillResult(outputs=summary, warnings=list(summary["warnings"]))

    return SkillResult(outputs=store.suggest(exercise=payload.get("exercise", "")))


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]
