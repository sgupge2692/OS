"""期限・面接・試験の通知候補を生成する Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import load_settings  # noqa: E402
from core.notifications import (  # noqa: E402
    NotificationEngine,
    NotificationError,
    format_notifications,
)
from core.skill import SkillContext, SkillResult, skill  # noqa: E402


@skill(
    "personal.notifications",
    "0.1.0",
    "学習・就活の期限、試験、面接から通知候補を重大度付きで生成する",
    capabilities=("notifications", "alerts", "deadlines", "study", "career"),
    risk_level="low",
    input_schema={
        "action": "list",
        "today": "基準日 YYYY-MM-DD（任意）",
        "days": "先読み日数（任意、既定 14）",
        "limit": "最大件数（任意、既定 50）",
    },
    output_schema={
        "notifications": "通知候補と集計",
        "briefing": "日本語の要約",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    settings = context.settings or load_settings()
    try:
        data = NotificationEngine(settings).build(
            today=payload.get("today"),
            days=int(payload.get("days", 14)),
            limit=int(payload.get("limit", 50)),
        )
    except (NotificationError, ValueError) as e:
        return SkillResult(status="error", errors=[str(e)])
    return SkillResult(
        outputs={
            "notifications": data,
            "briefing": format_notifications(data),
        },
        warnings=list(data.get("warnings") or []),
    )


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]
