"""個人改善システムの読み取り専用 Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.adaptive_planning import (  # noqa: E402
    AdaptivePlanningError,
    list_plan_adjustments,
)
from core.behavior_analysis import BehaviorAnalysisError, analyze_behavior  # noqa: E402
from core.config import load_settings  # noqa: E402
from core.improvement_loop import (  # noqa: E402
    ImprovementError,
    get_experiment,
    list_experiments,
    list_proposals,
)
from core.personal_insights import (  # noqa: E402
    PersonalInsightsError,
    generate_personal_insights,
)
from core.skill import SkillContext, SkillResult, skill  # noqa: E402

ACTIONS = (
    "insights",
    "behavior",
    "proposals",
    "experiments",
    "experiment",
    "plan_adjustments",
)


def _limit(payload: dict) -> int:
    value = payload.get("limit", 50)
    try:
        limit = int(value)
    except (TypeError, ValueError) as exc:
        raise ImprovementError("limit は整数で指定してください") from exc
    if limit < 1 or limit > 200:
        raise ImprovementError("limit は 1〜200 で指定してください")
    return limit


@skill(
    "personal.improvement",
    "0.1.0",
    "個人改善の横断分析・行動パターン・改善提案・実験結果・適応計画を読み取り専用で表示する",
    capabilities=(
        "improvement",
        "insights",
        "behavior",
        "proposals",
        "experiments",
        "adaptive_planning",
    ),
    risk_level="low",
    input_schema={
        "action": "insights/behavior/proposals/experiments/experiment/plan_adjustments",
        "days": "分析日数（任意、既定 14）",
        "today": "基準日 YYYY-MM-DD（任意）",
        "status": "状態で絞り込む（任意）",
        "proposal_id": "提案IDで実験を絞り込む（任意）",
        "experiment_id": "実験ID（experiment）",
        "limit": "最大件数（任意、既定 50）",
    },
    output_schema={
        "insights": "横断分析",
        "behavior": "行動分析",
        "proposals": "改善提案一覧",
        "experiments": "実験一覧",
        "experiment": "実験詳細",
        "plan_adjustments": "計画調整案一覧",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action")
    if action not in ACTIONS:
        return SkillResult(status="error", errors=[f"不正な action です: {action}"])
    settings = context.settings or load_settings()
    root = settings.data_root
    try:
        days = int(payload.get("days", 14))
        limit = _limit(payload)
        if action == "insights":
            data = generate_personal_insights(
                root, days=days, today=payload.get("today")
            )
            return SkillResult(
                outputs={"insights": data},
                warnings=list(data.get("limitations") or []),
            )
        if action == "behavior":
            data = analyze_behavior(root, days=days, today=payload.get("today"))
            return SkillResult(
                outputs={"behavior": data},
                warnings=list(data.get("limitations") or []),
            )
        if action == "proposals":
            items = list_proposals(root, status=payload.get("status"))
            return SkillResult(outputs={"proposals": items[:limit]})
        if action == "experiments":
            items = list_experiments(
                root,
                status=payload.get("status"),
                proposal_id=payload.get("proposal_id"),
            )
            return SkillResult(outputs={"experiments": items[:limit]})
        if action == "experiment":
            experiment_id = str(payload.get("experiment_id") or "").strip()
            if not experiment_id:
                return SkillResult(
                    status="error", errors=["experiment_id は必須です"]
                )
            item = get_experiment(root, experiment_id)
            if item is None:
                return SkillResult(
                    status="error",
                    errors=[f"実験が見つかりません: {experiment_id}"],
                )
            return SkillResult(outputs={"experiment": item})
        items = list_plan_adjustments(root, status=payload.get("status"))
        return SkillResult(outputs={"plan_adjustments": items[:limit]})
    except (
        AdaptivePlanningError,
        BehaviorAnalysisError,
        ImprovementError,
        PersonalInsightsError,
        TypeError,
        ValueError,
    ) as exc:
        return SkillResult(status="error", errors=[str(exc)])


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]
