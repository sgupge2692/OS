"""横断データから通知候補を生成する読み取り専用エンジン。

外部通知の送信や DB への既読・スヌーズ保存は行わない。学習・就活の
期限情報を読み取り、重大度・理由・推奨アクション付きで並べる。
"""

from __future__ import annotations

import hashlib
from datetime import date

from agents.daily_assistant import DailyAssistant
from core.config import Settings
from core.planning import today_tokyo

SEVERITY_RANK = {"critical": 0, "high": 1, "medium": 2, "low": 3}
SEVERITY_LABELS = {
    "critical": "緊急",
    "high": "高",
    "medium": "中",
    "low": "低",
}
KIND_LABELS = {
    "assignment": "課題",
    "task": "タスク",
    "exam": "試験",
    "interview": "面接",
    "career_deadline": "ES期限",
    "review": "復習",
}
ACTIONS = {
    "assignment": "期限と次の作業を確認する",
    "task": "期限と次の作業を確認する",
    "exam": "学習計画と残りの範囲を確認する",
    "interview": "日時・場所・準備物を確認する",
    "career_deadline": "提出物と期限を確認する",
    "review": "復習を実施する",
}
MAX_LIMIT = 200


class NotificationError(Exception):
    """通知候補の生成失敗。"""


def _parse_day(value: str | date | None) -> date:
    if isinstance(value, date):
        return value
    if value:
        return date.fromisoformat(str(value))
    return today_tokyo()


def _days_left(item: dict, today: date) -> int | None:
    raw = item.get("due_on") or item.get("date")
    if not raw:
        return None
    try:
        return (date.fromisoformat(str(raw)[:10]) - today).days
    except ValueError:
        return None


def _severity(kind: str, days: int | None, overdue: bool) -> str:
    if overdue or (days is not None and days < 0):
        return "critical"
    if days is None:
        return "low"
    if days == 0:
        return "high"
    if kind in {"exam", "interview"}:
        if days <= 7:
            return "high"
        if days <= 14:
            return "medium"
        return "low"
    if kind in {"assignment", "task", "career_deadline", "review"}:
        if days <= 3:
            return "high"
        if days <= 7:
            return "medium"
        return "low"
    return "medium" if days <= 7 else "low"


def _reason(days: int | None, overdue: bool) -> str:
    if overdue or (days is not None and days < 0):
        if days is None:
            return "期限切れ"
        return f"期限切れ（{-days}日経過）"
    if days is None:
        return "期限なし"
    if days == 0:
        return "今日が期限"
    if days == 1:
        return "明日が期限"
    return f"あと{days}日"


KIND_PRIORITY = {
    "task": 0,
    "review": 1,
    "assignment": 2,
    "career_deadline": 3,
    "exam": 4,
    "interview": 5,
}


def _alert_id(source: str, title: str, due: str) -> str:
    raw = f"{source}|{title}|{due}"
    return hashlib.sha256(raw.encode()).hexdigest()[:12]


def _items_from_sections(data: dict) -> list[dict]:
    items: list[dict] = []
    for section in data.get("sections") or []:
        if not section.get("available"):
            continue
        for item in section.get("items") or []:
            if not isinstance(item, dict):
                continue
            items.append(item)
    return items


class NotificationEngine:
    def __init__(self, settings: Settings) -> None:
        self.settings = settings

    def build(
        self,
        *,
        today: str | date | None = None,
        days: int = 14,
        limit: int = 50,
    ) -> dict:
        try:
            day = _parse_day(today)
        except ValueError as e:
            raise NotificationError("today は YYYY-MM-DD で指定してください") from e
        try:
            horizon = int(days)
            max_items = int(limit)
        except (TypeError, ValueError) as e:
            raise NotificationError("days と limit は整数で指定してください") from e
        if horizon < 0 or horizon > 365:
            raise NotificationError("days は 0-365 で指定してください")
        if not 1 <= max_items <= MAX_LIMIT:
            raise NotificationError(f"limit は 1-{MAX_LIMIT} で指定してください")

        daily = DailyAssistant(self.settings).build(today=day)
        sections = {section.get("key"): section for section in daily.get("sections") or []}
        seen: dict[str, int] = {}
        alerts: list[dict] = []
        for item in _items_from_sections(daily):
            due = item.get("due_on") or item.get("date")
            due_text = str(due)[:10] if due else None
            if not due_text:
                continue
            left = _days_left(item, day)
            if not item.get("overdue") and left is not None and left > horizon:
                continue
            kind = str(item.get("kind") or "task")
            title = str(item.get("title") or "").strip()
            if not title:
                continue
            source = str(item.get("source") or "study")
            dedupe_key = f"{source}|{title}|{due_text}"
            alert_id = _alert_id(source, title, due_text)
            existing_index = seen.get(dedupe_key)
            if existing_index is not None:
                existing = alerts[existing_index]
                if KIND_PRIORITY.get(kind, 0) <= KIND_PRIORITY.get(existing["kind"], 0):
                    continue
            overdue = bool(item.get("overdue")) or (left is not None and left < 0)
            severity = _severity(kind, left, overdue)
            alert = {
                "id": alert_id,
                "severity": severity,
                "severity_label": SEVERITY_LABELS[severity],
                "kind": kind,
                "kind_label": KIND_LABELS.get(kind, kind),
                "title": title,
                "course": item.get("course"),
                "company": item.get("company"),
                "due_on": due_text,
                "time": item.get("time"),
                "days_left": left,
                "overdue": overdue,
                "reason": _reason(left, overdue),
                "action": ACTIONS.get(kind, "内容を確認する"),
                "source": source,
            }
            if existing_index is None:
                seen[dedupe_key] = len(alerts)
                alerts.append(alert)
            else:
                alerts[existing_index] = alert

        alerts.sort(
            key=lambda item: (
                SEVERITY_RANK.get(item["severity"], 9),
                item["days_left"] if item["days_left"] is not None else 9999,
                item["title"],
            )
        )
        counts_severity = {key: 0 for key in SEVERITY_LABELS}
        counts_kind: dict[str, int] = {}
        for alert in alerts:
            counts_severity[alert["severity"]] += 1
            counts_kind[alert["kind"]] = counts_kind.get(alert["kind"], 0) + 1

        warnings = list(daily.get("warnings") or [])
        if not any(section.get("available") for section in sections.values()):
            warnings.append("通知候補の元になる学習・就活データがありません。")

        return {
            "date": day.isoformat(),
            "timezone": "Asia/Tokyo",
            "horizon_days": horizon,
            "counts": {
                "total": len(alerts),
                "by_severity": counts_severity,
                "by_kind": dict(sorted(counts_kind.items())),
            },
            "alerts": alerts[:max_items],
            "sources": {
                **{
                    key: bool(section.get("available"))
                    for key, section in sections.items()
                },
                "study": any(
                    bool((sections.get(name) or {}).get("available"))
                    for name in ("today", "reviews", "exams", "assignments")
                ),
                "career": bool((sections.get("career") or {}).get("available")),
            },
            "warnings": list(dict.fromkeys(warnings)),
        }


def format_notifications(data: dict) -> str:
    counts = data.get("counts") or {}
    severity = counts.get("by_severity") or {}
    lines = [
        f"通知候補 {data.get('date')}（{data.get('horizon_days')}日以内）",
        f"合計 {counts.get('total', 0)} 件 / 緊急 {severity.get('critical', 0)} / "
        f"高 {severity.get('high', 0)} / 中 {severity.get('medium', 0)} / "
        f"低 {severity.get('low', 0)}",
    ]
    alerts = data.get("alerts") or []
    if not alerts:
        lines.append("期限の近い通知候補はありません。")
    for alert in alerts:
        due = alert.get("due_on") or "期限なし"
        time = f" {alert.get('time')}" if alert.get("time") else ""
        lines.append(
            f"[{alert.get('severity_label')}] {alert.get('kind_label')}: "
            f"{alert.get('title')} / {due}{time}（{alert.get('reason')}）"
        )
        lines.append(f"  - {alert.get('action')}")
    for warning in data.get("warnings") or []:
        lines.append(f"注意: {warning}")
    return "\n".join(lines)
