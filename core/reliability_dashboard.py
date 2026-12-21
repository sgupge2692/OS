"""Agent Control Center 向けの Reliability Dashboard データを読み取り専用で集約する。"""

from __future__ import annotations

import json
from datetime import UTC, datetime

from core.config import Settings
from core.failure_patterns import detect_failure_patterns
from core.improvement_issues import generate_improvement_issues
from core.reliability_analytics import reliability_overview

IMPROVEMENT_RESULTS_LOG_NAME = "improvement_verifications.jsonl"
RESULT_LIMIT = 20


def _load_improvement_results(settings: Settings) -> list[dict]:
    path = settings.data_root / "logs" / IMPROVEMENT_RESULTS_LOG_NAME
    if not path.is_file():
        return []
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        return []
    results: list[dict] = []
    for line in lines[-RESULT_LIMIT:]:
        if not line.strip():
            continue
        try:
            item = json.loads(line)
        except ValueError:
            continue
        if not isinstance(item, dict):
            continue
        results.append(
            {
                "generated_at": str(item.get("generated_at") or "")[:40],
                "improvement_id": str(item.get("improvement_id") or "")[:120],
                "title": str(item.get("title") or "")[:200],
                "effect": str(item.get("effect") or "unknown")[:40],
                "conditions_match": bool(item.get("conditions_match")),
                "benchmark_version": str(item.get("benchmark_version") or "")[:40],
                "summary": str(item.get("summary") or "")[:300],
                "pre": item.get("pre") if isinstance(item.get("pre"), dict) else {},
                "post": item.get("post") if isinstance(item.get("post"), dict) else {},
                "delta": item.get("delta") if isinstance(item.get("delta"), dict) else {},
            }
        )
    return list(reversed(results))


def build_reliability_dashboard(
    settings: Settings,
    *,
    now: datetime | None = None,
) -> dict:
    moment = (now or datetime.now(UTC)).astimezone(UTC)
    windows = reliability_overview(settings, now=moment).get("windows") or {}
    report = windows.get("30") or {}
    pattern_result = detect_failure_patterns(
        settings, window_days=30, now=moment
    )
    issue_result = generate_improvement_issues(
        settings, window_days=30, now=moment
    )
    candidates = [
        item for item in issue_result.get("issues") or [] if not item.get("is_duplicate")
    ]
    return {
        "available": True,
        "generated_at": moment.isoformat(),
        "read_only": True,
        "period_days": 30,
        "report": report,
        "report_7d": windows.get("7") or {},
        "report_30d": report,
        "windows": windows,
        "patterns": list(pattern_result.get("patterns") or []),
        "pattern_meta": {
            "total_patterns": pattern_result.get("total_patterns", 0),
            "total_occurrences": pattern_result.get("total_occurrences", 0),
        },
        "improvement_candidates": candidates,
        "improvement_duplicates": list(issue_result.get("duplicates") or []),
        "improvement_results": _load_improvement_results(settings),
        "github_creation_enabled": False,
    }
