"""Main Agent（決定論的な自然言語ルーティング）。

外部 API を使わず、日本語・英語のキーワードとスロット抽出で既存 Skill に振り分ける。
読み取りは即時実行し、書き込みは明示的な execute=True を要求する。
"""

from __future__ import annotations

import logging
import re
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date, timedelta

from core.agent_log import record_execution
from core.config import Settings
from core.registry import SkillRegistry
from core.skill import SkillContext, SkillResult
from core.skill_validation import validate_skill_payload

LOGGER = logging.getLogger("ryotaos.agent")

Builder = Callable[[re.Match[str], str, date, dict], tuple[dict, list[str], list[str]]]


@dataclass(frozen=True)
class Rule:
    intent: str
    pattern: re.Pattern[str]
    skill: str
    read_only: bool
    description: str
    builder: Builder


@dataclass
class RoutePlan:
    text: str
    intent: str | None = None
    skill: str | None = None
    payload: dict = field(default_factory=dict)
    read_only: bool = True
    description: str = ""
    missing: list[str] = field(default_factory=list)
    questions: list[str] = field(default_factory=list)
    confidence: float = 0.0

    def to_dict(self) -> dict:
        return {
            "text": self.text,
            "intent": self.intent,
            "skill": self.skill,
            "payload": self.payload,
            "read_only": self.read_only,
            "description": self.description,
            "missing": list(self.missing),
            "questions": list(self.questions),
            "confidence": self.confidence,
        }


@dataclass
class AgentResult:
    status: str
    plan: RoutePlan
    message: str = ""
    output: dict | None = None
    errors: list[str] = field(default_factory=list)

    def to_dict(self) -> dict:
        return {
            "status": self.status,
            "message": self.message,
            "plan": self.plan.to_dict(),
            "output": self.output,
            "errors": list(self.errors),
        }


def _clean(text: str) -> str:
    return text.strip().strip("「」『』\"'").strip()


def _quoted(text: str) -> str | None:
    match = re.search(r"[「『\"]([^」』\"]+)[」』\"]", text)
    return _clean(match.group(1)) if match else None


def _extract_date(text: str, today: date) -> date:
    match = re.search(r"(\d{4})[-/](\d{1,2})[-/](\d{1,2})", text)
    if match:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))

    if "明後日" in text:
        return today + timedelta(days=2)
    if "明日" in text or "あした" in text:
        return today + timedelta(days=1)
    if "昨日" in text or "きのう" in text:
        return today - timedelta(days=1)
    if "今日" in text or "きょう" in text or "本日" in text:
        return today

    match = re.search(r"(\d{1,2})月(\d{1,2})日", text)
    if match:
        return date(today.year, int(match.group(1)), int(match.group(2)))

    match = re.search(r"(?<!\d)(\d{1,2})/(\d{1,2})(?!\d)", text)
    if match:
        return date(today.year, int(match.group(1)), int(match.group(2)))

    return today


def _base_date(text: str, today: date, overrides: dict) -> date:
    override = overrides.get("date")
    if override:
        if isinstance(override, date):
            return override
        return date.fromisoformat(str(override))
    return _extract_date(text, today)


def _extract_minutes(text: str) -> int | None:
    match = re.search(r"(\d+)\s*(?:分|minutes?|min)", text, re.IGNORECASE)
    return int(match.group(1)) if match else None


def _extract_days(text: str, default: int) -> int:
    match = re.search(r"(\d+)\s*週間", text)
    if match:
        return int(match.group(1)) * 7
    match = re.search(r"(?<![月\d])(\d+)\s*日", text)
    return int(match.group(1)) if match else default


def _extract_pages(text: str) -> tuple[int, int] | None:
    match = re.search(r"[pP]\s*(\d+)\s*[-〜~ー]\s*[pP]?\s*(\d+)", text)
    if match:
        return int(match.group(1)), int(match.group(2))
    match = re.search(r"(\d+)\s*[-〜~ー]\s*(\d+)\s*ページ", text)
    if match:
        return int(match.group(1)), int(match.group(2))
    match = re.search(r"(\d+)\s*ページ", text)
    if match:
        return int(match.group(1)), int(match.group(1))
    return None


def _extract_exercise(text: str, overrides: dict) -> str | None:
    if overrides.get("exercise"):
        return str(overrides["exercise"])
    quoted = _quoted(text)
    if quoted:
        return quoted
    match = re.search(r"([^\s、。]+?)の(?:目安|次の重量|重量|次の)", text)
    if match:
        return _clean(match.group(1))
    match = re.search(
        r"([\w\u3040-\u30ff\u4e00-\u9fff]+?)(?:を)?\s*(?:\d+(?:\.\d+)?\s*(?:kg|キロ)|\d+\s*回)",
        text,
        re.IGNORECASE,
    )
    return _clean(match.group(1)) if match else None


def _extract_priority(text: str) -> str | None:
    match = re.search(r"(?:優先度|priority)\s*[:：]?\s*(high|normal|low|高|通常|低)", text, re.IGNORECASE)
    if not match:
        return None
    value = match.group(1).lower()
    return {"高": "high", "通常": "normal", "低": "low"}.get(value, value)


def _build_study_log(match: re.Match[str], text: str, today: date, overrides: dict):
    course = overrides.get("course") or _quoted(text)
    if not course:
        found = re.search(r"([\w\u3040-\u30ff\u4e00-\u9fff]+?)を.*?(?:勉強|学習)", text)
        if found:
            course = _clean(found.group(1))
    minutes = overrides.get("minutes") or _extract_minutes(text)
    payload: dict = {"action": "log", "studied_on": _base_date(text, today, overrides).isoformat()}
    if course:
        payload["course"] = course
    if minutes:
        payload["minutes"] = int(minutes)
    pages = _extract_pages(text)
    if pages:
        payload["start_page"], payload["end_page"] = pages
    missing = []
    if not course:
        missing.append("course")
    if not minutes:
        missing.append("minutes")
    questions = []
    if not course:
        questions.append("科目名を「数学」のように引用符で指定してください。")
    if not minutes:
        questions.append("学習時間を「45分」のように指定してください。")
    return payload, missing, questions


def _build_study_status(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {"action": "status"}
    course = overrides.get("course") or _quoted(text)
    if course:
        payload["course"] = course
    return payload, [], []


def _build_study_analytics(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "analytics",
        "days": _extract_days(text, 7),
        "today": _base_date(text, today, overrides).isoformat(),
    }
    course = overrides.get("course") or _quoted(text)
    if course:
        payload["course"] = course
    return payload, [], []


def _build_daily_summary(match: re.Match[str], text: str, today: date, overrides: dict):
    return {
        "action": "summary",
        "today": _base_date(text, today, overrides).isoformat(),
    }, [], []


def _build_notifications(match: re.Match[str], text: str, today: date, overrides: dict):
    payload: dict = {
        "action": "list",
        "today": _base_date(text, today, overrides).isoformat(),
    }
    days = re.search(r"(\d+)\s*日以内", text)
    if days:
        payload["days"] = int(days.group(1))
    limit = re.search(r"(\d+)\s*件", text)
    if limit:
        payload["limit"] = int(limit.group(1))
    return payload, [], []


def _build_exam_generate(match: re.Match[str], text: str, today: date, overrides: dict):
    course = overrides.get("course") or _quoted(text)
    if not course:
        found = re.search(
            r"([\w\u3040-\u30ff\u4e00-\u9fff]+?)の(?:試験|過去問|テスト)",
            text,
        )
        if found:
            course = _clean(found.group(1))
    if not course:
        found = re.search(
            r"(?:試験|過去問|テスト).*?([\w\u3040-\u30ff\u4e00-\u9fff]+?)の問題",
            text,
        )
        if found:
            course = _clean(found.group(1))
    payload: dict = {"action": "generate"}
    if course:
        payload["course"] = course
    limit = re.search(r"(\d+)\s*(?:問|questions?)", text)
    if limit:
        payload["limit"] = int(limit.group(1))
    missing = []
    questions = []
    if not course:
        missing.append("course")
        questions.append("科目名を「OS」のように引用符で指定してください。")
    return payload, missing, questions


def _build_planning_today(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "today",
        "today": _base_date(text, today, overrides).isoformat(),
    }
    return payload, [], []


def _build_planning_week(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "week",
        "days": _extract_days(text, 7),
        "today": _base_date(text, today, overrides).isoformat(),
    }
    return payload, [], []


def _build_planning_review(match: re.Match[str], text: str, today: date, overrides: dict):
    weekly = "週" in text
    payload = {
        "action": "review_weekly" if weekly else "review_daily",
        "today": _base_date(text, today, overrides).isoformat(),
        "save": True,
    }
    if weekly:
        payload["week_start"] = _base_date(text, today, overrides).isoformat()
    return payload, [], []


def _build_planning_reviews(match: re.Match[str], text: str, today: date, overrides: dict):
    return {"action": "reviews", "limit": 20}, [], []


def _build_planning_carry(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "carry",
        "today": _base_date(text, today, overrides).isoformat(),
        "days": 7,
    }
    return payload, [], []


def _build_planning_add_task(match: re.Match[str], text: str, today: date, overrides: dict):
    title = overrides.get("title") or _quoted(text)
    course = overrides.get("course")
    payload: dict = {
        "action": "add_task",
        "due_on": _base_date(text, today, overrides).isoformat(),
        "priority": _extract_priority(text) or "normal",
    }
    if title:
        payload["title"] = title
    if course:
        payload["course"] = course
    minutes = _extract_minutes(text)
    if minutes:
        payload["estimated_minutes"] = minutes
    missing = []
    if not title:
        missing.append("title")
    if not course:
        missing.append("course")
    questions = []
    if not title:
        questions.append("タスク内容を「レポートを書く」のように引用符で指定してください。")
    if not course:
        questions.append("科目名を --course で指定してください。")
    return payload, missing, questions


def _build_fitness_log(match: re.Match[str], text: str, today: date, overrides: dict):
    exercise = _extract_exercise(text, overrides)
    reps = overrides.get("reps")
    if reps is None:
        found = re.search(r"(\d+)\s*回", text)
        reps = int(found.group(1)) if found else None
    payload: dict = {
        "action": "log",
        "performed_on": _base_date(text, today, overrides).isoformat(),
    }
    if exercise:
        payload["exercise"] = exercise
    if reps is not None:
        payload["reps"] = int(reps)
    weight = overrides.get("weight")
    if weight is None:
        found = re.search(r"(\d+(?:\.\d+)?)\s*(?:kg|キロ)", text, re.IGNORECASE)
        weight = found.group(1) if found else None
    if weight is not None:
        payload["weight_kg"] = float(weight)
    rpe = re.search(r"RPE\s*[:：=]?\s*(\d+(?:\.\d+)?)", text, re.IGNORECASE)
    if rpe:
        payload["rpe"] = float(rpe.group(1))
    missing = []
    if not exercise:
        missing.append("exercise")
    if reps is None or int(reps) <= 0:
        missing.append("reps")
    questions = []
    if not exercise:
        questions.append("種目名を「ベンチプレス」のように指定してください。")
    if reps is None or int(reps) <= 0:
        questions.append("回数を「8回」のように指定してください。")
    return payload, missing, questions


def _build_fitness_suggest(match: re.Match[str], text: str, today: date, overrides: dict):
    exercise = _extract_exercise(text, overrides)
    payload = {"action": "suggest"}
    if exercise:
        payload["exercise"] = exercise
    missing = [] if exercise else ["exercise"]
    questions = [] if exercise else ["種目名を「ベンチプレス」のように指定してください。"]
    return payload, missing, questions


def _build_fitness_exercise_list(match: re.Match[str], text: str, today: date, overrides: dict):
    return {"action": "exercise_list"}, [], []


def _build_fitness_analytics(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "analytics",
        "days": _extract_days(text, 28),
        "today": _base_date(text, today, overrides).isoformat(),
    }
    return payload, [], []


def _build_fitness_status(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "status",
        "days": _extract_days(text, 7),
        "today": _base_date(text, today, overrides).isoformat(),
    }
    return payload, [], []


def _build_career_deadlines(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "deadlines",
        "days": _extract_days(text, 14),
        "today": _base_date(text, today, overrides).isoformat(),
    }
    company = overrides.get("company") or _quoted(text)
    if company:
        payload["company"] = company
    return payload, [], []


def _build_career_summary(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "summary",
        "days": _extract_days(text, 30),
        "today": _base_date(text, today, overrides).isoformat(),
    }
    return payload, [], []


def _build_career_applications_list(match: re.Match[str], text: str, today: date, overrides: dict):
    payload: dict = {"action": "application_list"}
    company = overrides.get("company") or _quoted(text)
    if company:
        payload["company"] = company
    return payload, [], []


def _build_career_company_list(match: re.Match[str], text: str, today: date, overrides: dict):
    payload: dict = {"action": "company_list"}
    query = overrides.get("company") or _quoted(text)
    if query:
        payload["query"] = query
    return payload, [], []


def _build_career_interview_list(match: re.Match[str], text: str, today: date, overrides: dict):
    payload = {
        "action": "interview_list",
        "upcoming": "予定" in text or "これから" in text,
        "today": _base_date(text, today, overrides).isoformat(),
    }
    return payload, [], []


def _build_career_task_list(match: re.Match[str], text: str, today: date, overrides: dict):
    return {
        "action": "task_list",
        "today": _base_date(text, today, overrides).isoformat(),
    }, [], []


def _build_career_task_add(match: re.Match[str], text: str, today: date, overrides: dict):
    title = overrides.get("title") or _quoted(text)
    payload: dict = {
        "action": "task_add",
        "due_on": _base_date(text, today, overrides).isoformat(),
        "priority": _extract_priority(text) or "normal",
    }
    if title:
        payload["title"] = title
    application = overrides.get("application")
    if application:
        payload["application"] = application
    minutes = _extract_minutes(text)
    if minutes:
        payload["estimated_minutes"] = minutes
    missing = [] if title else ["title"]
    questions = [] if title else ["TODO内容を「ESを添削する」のように引用符で指定してください。"]
    return payload, missing, questions


def _build_knowledge_ask(match: re.Match[str], text: str, today: date, overrides: dict):
    query = _quoted(text)
    payload = {"action": "ask"}
    if query:
        payload["query"] = query
    missing = [] if query else ["query"]
    questions = (
        []
        if query
        else ["質問を「機械学習とは」のように引用符で指定してください。"]
    )
    return payload, missing, questions


def _build_knowledge_search(match: re.Match[str], text: str, today: date, overrides: dict):
    query = _quoted(text)
    payload = {"action": "search"}
    if query:
        payload["query"] = query
    missing = [] if query else ["query"]
    questions = [] if query else ["検索語を「機械学習」のように引用符で指定してください。"]
    return payload, missing, questions


def _build_knowledge_list(match: re.Match[str], text: str, today: date, overrides: dict):
    return {"action": "list"}, [], []


def _build_knowledge_stats(match: re.Match[str], text: str, today: date, overrides: dict):
    return {"action": "stats"}, [], []


PROPOSAL_ID_PATTERN = re.compile(r"imp-[a-z0-9]+", re.IGNORECASE)
EXPERIMENT_ID_PATTERN = re.compile(
    r"exp-[a-z0-9]+|(?<![0-9a-zA-Z])[0-9a-f]{12,32}(?![0-9a-zA-Z])",
    re.IGNORECASE,
)
ADJUSTMENT_ID_PATTERN = re.compile(r"adj-[a-z0-9]+", re.IGNORECASE)


def _improvement_days(text: str) -> int:
    if re.search(r"\d+\s*(?:日|日間|週間)", text):
        return _extract_days(text, 14)
    if "今週" in text:
        return 7
    return 14


def _improvement_status(text: str, allowed: tuple[str, ...]) -> str | None:
    match = re.search(r"\b(" + "|".join(allowed) + r")\b", text, re.IGNORECASE)
    return match.group(1).upper() if match else None


def _build_improvement_insights(
    match: re.Match[str], text: str, today: date, overrides: dict
):
    payload = {
        "action": "insights",
        "days": _improvement_days(text),
        "today": _base_date(text, today, overrides).isoformat(),
    }
    return payload, [], []


def _build_improvement_behavior(
    match: re.Match[str], text: str, today: date, overrides: dict
):
    payload = {
        "action": "behavior",
        "days": _improvement_days(text),
        "today": _base_date(text, today, overrides).isoformat(),
    }
    return payload, [], []


def _build_improvement_proposals(
    match: re.Match[str], text: str, today: date, overrides: dict
):
    payload: dict = {"action": "proposals"}
    status = _improvement_status(
        text, ("PROPOSED", "ACCEPTED", "REJECTED", "ACTIVE", "COMPLETED", "EVALUATED")
    )
    if status:
        payload["status"] = status
    return payload, [], []


def _build_improvement_experiments(
    match: re.Match[str], text: str, today: date, overrides: dict
):
    payload: dict = {"action": "experiments"}
    proposal = PROPOSAL_ID_PATTERN.search(text)
    if proposal:
        payload["proposal_id"] = proposal.group(0)
    status = _improvement_status(text, ("RUNNING", "COMPLETED", "EVALUATED"))
    if status:
        payload["status"] = status
    return payload, [], []


def _build_improvement_experiment(
    match: re.Match[str], text: str, today: date, overrides: dict
):
    found = EXPERIMENT_ID_PATTERN.search(text)
    payload: dict = {"action": "experiment"}
    if found:
        payload["experiment_id"] = found.group(0)
    missing = [] if found else ["experiment_id"]
    questions = (
        [] if found else ["対象の実験ID（experiment_id）を指定してください。"]
    )
    return payload, missing, questions


def _build_improvement_plan_adjustments(
    match: re.Match[str], text: str, today: date, overrides: dict
):
    payload: dict = {"action": "plan_adjustments"}
    status = _improvement_status(text, ("PROPOSED", "APPLIED", "REJECTED"))
    if status:
        payload["status"] = status
    return payload, [], []


def _rule(
    intent: str,
    pattern: str,
    skill: str,
    read_only: bool,
    description: str,
    builder: Builder,
) -> Rule:
    return Rule(intent, re.compile(pattern), skill, read_only, description, builder)


RULES: tuple[Rule, ...] = (
    _rule(
        "improvement.experiment",
        r"(?:exp-[a-z0-9]+)|実験.*(?:詳細|内容)|[0-9a-f]{12,32}.*実験|実験.*[0-9a-f]{12,32}",
        "personal.improvement",
        True,
        "指定した改善実験の詳細を表示する",
        _build_improvement_experiment,
    ),
    _rule(
        "improvement.experiments",
        r"実験.*(結果|一覧|履歴|状況|記録)|(結果|一覧).*実験",
        "personal.improvement",
        True,
        "改善実験の一覧・結果を表示する",
        _build_improvement_experiments,
    ),
    _rule(
        "improvement.proposals",
        r"改善提案|提案.*(一覧|リスト|状況|見せて|確認|教えて|どう)",
        "personal.improvement",
        True,
        "改善提案の一覧を表示する",
        _build_improvement_proposals,
    ),
    _rule(
        "improvement.plan_adjustments",
        r"適応計画|計画.*調整案|調整案.*(一覧|リスト|確認|見せて)|計画.*(調整|適応)",
        "personal.improvement",
        True,
        "実験結果を反映した計画調整案を表示する",
        _build_improvement_plan_adjustments,
    ),
    _rule(
        "improvement.compare",
        r"先週と(?:の)?比較|先週.*比べ|前期間.*比較|前の週.*比較",
        "personal.improvement",
        True,
        "先週と比較した行動パターンを表示する",
        _build_improvement_behavior,
    ),
    _rule(
        "improvement.behavior",
        r"行動パターン|行動分析|行動.*傾向|時間帯.*集中.*傾向",
        "personal.improvement",
        True,
        "行動パターンの分析を表示する",
        _build_improvement_behavior,
    ),
    _rule(
        "improvement.insights",
        r"今週の(勉強|学習).*(どう|調子|具合|状況|進捗)"
        r"|(勉強|学習).*(進まない|進んでいない|はかどらない).*(原因|分析)"
        r"|個人.*インサイト|横断.*分析|インサイト",
        "personal.improvement",
        True,
        "個人改善の横断分析を表示する",
        _build_improvement_insights,
    ),
    _rule(
        "study.log",
        r"(学習|勉強|講義).*(記録|ログ|した)|(記録|ログ).*(学習|勉強)|勉強した|学習した",
        "university.study",
        False,
        "学習時間を記録する",
        _build_study_log,
    ),
    _rule(
        "study.analytics",
        r"(学習|勉強).*(分析|振り返り|レポート|統計)",
        "university.analytics",
        True,
        "期間別の学習分析を表示する",
        _build_study_analytics,
    ),
    _rule(
        "study.status",
        r"(学習|勉強).*(状況|進捗|どれくらい|合計|ステータス)|学習状況|勉強状況",
        "university.study",
        True,
        "学習の進捗を表示する",
        _build_study_status,
    ),
    _rule(
        "planning.reviews",
        r"(レビュー|振り返り).*(履歴|一覧)",
        "university.planning",
        True,
        "日次・週次レビューの履歴を表示する",
        _build_planning_reviews,
    ),
    _rule(
        "planning.review",
        r"(振り返り|レビュー)",
        "university.planning",
        False,
        "日次・週次レビューを実行する",
        _build_planning_review,
    ),
    _rule(
        "planning.week",
        r"(今週|来週|今後\s*\d+\s*日|\d+\s*日分).*(予定|タスク|TODO|やること|やる事|計画)|週間計画",
        "university.planning",
        True,
        "今後7日（指定日数）の計画を表示する",
        _build_planning_week,
    ),
    _rule(
        "daily.summary",
        r"今日の(まとめ|全体|全体像|ブリーフィング|優先)|日次(サマリ|サマリー)|今日やること全部",
        "daily.summary",
        True,
        "今日の学習・課題・就活などを横断して優先事項をまとめる",
        _build_daily_summary,
    ),
    _rule(
        "exam.generate",
        r"(試験|過去問|テスト).*(問題|作|生成|対策)|(問題|作|生成).*(試験|過去問)",
        "university.exam",
        True,
        "ノート・過去問から解答と解説付きの試験問題を生成する",
        _build_exam_generate,
    ),
    _rule(
        "planning.today",
        r"(今日|きょう|本日).*(TODO|タスク|予定|やること|やる事|計画)|^(TODO|タスク|予定)$",
        "university.planning",
        True,
        "今日の計画を表示する",
        _build_planning_today,
    ),
    _rule(
        "planning.carry",
        r"繰越|キャリーオーバー",
        "university.planning",
        True,
        "未完了タスクの繰越案を表示する",
        _build_planning_carry,
    ),
    _rule(
        "fitness.log",
        r"(筋トレ|トレーニング|ワークアウト|運動).*(記録|ログ)|(記録|ログ).*(筋トレ|トレーニング)"
        r"|(記録|ログ).*\d+\s*(?:kg|キロ|回)|\d+\s*(?:kg|キロ|回).*(記録|ログ)",
        "health.fitness",
        False,
        "筋トレのセットを記録する",
        _build_fitness_log,
    ),
    _rule(
        "fitness.suggest",
        r"(筋トレ|トレーニング|種目|重量|kg|キロ).*(目安|次の|漸進)|[^\s、。]+の(目安|次の重量|重量)",
        "health.fitness",
        True,
        "漸進的負荷の目安を表示する",
        _build_fitness_suggest,
    ),
    _rule(
        "fitness.exercise_list",
        r"種目.*(一覧|リスト)|(一覧|リスト).*種目",
        "health.fitness",
        True,
        "登録済みの種目一覧を表示する",
        _build_fitness_exercise_list,
    ),
    _rule(
        "fitness.analytics",
        r"(筋トレ|トレーニング|フィットネス|身体).*(分析|振り返り|推移|傾向)|フィットネス分析",
        "health.fitness",
        True,
        "期間別のトレーニング・身体・体調の分析を表示する",
        _build_fitness_analytics,
    ),
    _rule(
        "fitness.status",
        r"(筋トレ|トレーニング|フィットネス|運動).*(状況|進捗|サマリ|まとめ|集計)|フィットネス",
        "health.fitness",
        True,
        "筋トレ・体調のサマリを表示する",
        _build_fitness_status,
    ),
    _rule(
        "career.task_add",
        r"(就活|応募|選考).*(TODO|タスク).*(追加|登録|作成)|(TODO|タスク).*(追加|登録).*(就活|応募)",
        "career.applications",
        False,
        "就活TODOを追加する",
        _build_career_task_add,
    ),
    _rule(
        "career.task_list",
        r"(就活|応募|選考).*(TODO|タスク)|(TODO|タスク).*(就活|応募)",
        "career.applications",
        True,
        "就活TODOの一覧を表示する",
        _build_career_task_list,
    ),
    _rule(
        "career.interview_list",
        r"面接.*(一覧|予定|リスト|確認)|(予定|一覧).*面接",
        "career.interviews",
        True,
        "面接予定の一覧を表示する",
        _build_career_interview_list,
    ),
    _rule(
        "career.deadlines",
        r"(就活|応募|ES|選考|面接).*(期限|締切|しめきり)|(期限|締切).*(就活|応募|ES|選考)",
        "career.analytics",
        True,
        "就活の期限一覧を表示する",
        _build_career_deadlines,
    ),
    _rule(
        "career.summary",
        r"(就活|応募|選考).*(状況|分析|まとめ|サマリ|進捗|レポート)",
        "career.analytics",
        True,
        "就活の活動サマリを表示する",
        _build_career_summary,
    ),
    _rule(
        "career.applications_list",
        r"応募.*(一覧|リスト)|応募企業",
        "career.applications",
        True,
        "応募一覧を表示する",
        _build_career_applications_list,
    ),
    _rule(
        "career.company_list",
        r"(企業|会社).*(一覧|検索|リスト|教えて)",
        "career.applications",
        True,
        "企業一覧・検索を表示する",
        _build_career_company_list,
    ),
    _rule(
        "knowledge.ask",
        r"(知識|ナレッジ|メモ).*(質問|教えて|答えて|答え)|(質問|答え).*(知識|ナレッジ)",
        "knowledge.base",
        True,
        "ローカルの知識ソースから出典付きの抜粋回答を返す",
        _build_knowledge_ask,
    ),
    _rule(
        "knowledge.search",
        r"(知識|ナレッジ|メモ).*(検索|探す|調べる)|検索.*(知識|ナレッジ)",
        "knowledge.base",
        True,
        "ローカルの知識ソースを検索する",
        _build_knowledge_search,
    ),
    _rule(
        "knowledge.list",
        r"(知識|ナレッジ|メモ).*(一覧|リスト)",
        "knowledge.base",
        True,
        "知識ソースの一覧を表示する",
        _build_knowledge_list,
    ),
    _rule(
        "knowledge.stats",
        r"(知識|ナレッジ).*(統計|件数|状況|サマリ)",
        "knowledge.base",
        True,
        "知識ソースの統計を表示する",
        _build_knowledge_stats,
    ),
    _rule(
        "notifications.list",
        r"通知|アラート|リマインダー|通知候補",
        "personal.notifications",
        True,
        "期限・面接・試験の通知候補を重大度付きで表示する",
        _build_notifications,
    ),
    _rule(
        "planning.add_task",
        r"(タスク|TODO).*(追加|登録|作成)",
        "university.planning",
        False,
        "学習タスクを追加する",
        _build_planning_add_task,
    ),
)

EXAMPLES = (
    "今日のまとめ",
    "今日のTODO",
    "今週の予定",
    "学習状況",
    "「数学」を45分勉強した",
    "学習の振り返り",
    "筋トレ状況",
    "フィットネス分析",
    "ベンチプレスの目安",
    "「ベンチプレス」を60kgで8回記録",
    "就活の期限",
    "就活の状況",
    "面接予定",
    "企業一覧",
    "就活TODOを「ESを添削する」で追加",
    "知識を検索「機械学習」",
    "知識に質問「機械学習とは」",
    "ナレッジ一覧",
    "「OS」の試験問題を作って",
    "通知",
    "今週の勉強どう？",
    "行動パターン",
    "先週と比較",
    "改善提案",
    "実験結果",
    "適応計画",
)


class MainAgent:
    def __init__(self, registry: SkillRegistry, settings: Settings | None = None) -> None:
        self.registry = registry
        self.settings = settings

    def propose_write(self, text: str, *, today: date | None = None) -> dict:
        from agents.natural_actions import propose_action

        data_root = self.settings.data_root if self.settings is not None else None
        return propose_action(text, today=today, data_root=data_root).to_dict()

    def route(self, text: str, *, today: date | None = None, overrides: dict | None = None) -> RoutePlan:
        base = today or date.today()
        overrides = overrides or {}
        cleaned = text.strip()
        for rule in RULES:
            match = rule.pattern.search(cleaned)
            if not match:
                continue
            payload, missing, questions = rule.builder(match, cleaned, base, overrides)
            return RoutePlan(
                text=cleaned,
                intent=rule.intent,
                skill=rule.skill,
                payload=payload,
                read_only=rule.read_only,
                description=rule.description,
                missing=missing,
                questions=questions,
                confidence=0.9 if not missing else 0.6,
            )
        return RoutePlan(text=cleaned)

    def handle(
        self,
        text: str,
        *,
        execute: bool = False,
        today: date | None = None,
        overrides: dict | None = None,
        readonly_only: bool = False,
        log_execution: bool = False,
    ) -> AgentResult:
        started = time.perf_counter()
        plan = self.route(text, today=today, overrides=overrides)
        result = self._handle_plan(
            plan,
            execute=execute,
            readonly_only=readonly_only,
        )
        if log_execution and self.settings is not None:
            entry = self.registry.get(plan.skill) if plan.skill else None
            spec = entry[0] if entry else None
            output = result.output or {}
            try:
                record_execution(
                    self.settings,
                    query=text,
                    intent=plan.intent,
                    skill=plan.skill,
                    read_only=plan.read_only,
                    status=result.status,
                    message=result.message,
                    errors=result.errors,
                    trace_id=str(output.get("trace_id", "")),
                    spec=spec,
                    agent="main_agent",
                    duration_ms=int((time.perf_counter() - started) * 1000),
                )
            except OSError:
                LOGGER.exception("Main Agent の実行ログを書き込めませんでした")
        return result

    def _handle_plan(
        self,
        plan: RoutePlan,
        *,
        execute: bool,
        readonly_only: bool,
    ) -> AgentResult:
        if plan.intent is None or plan.skill is None:
            return AgentResult(
                status="unknown",
                plan=plan,
                message="意図を特定できませんでした。例: " + " / ".join(EXAMPLES[:5]),
            )
        if plan.missing:
            return AgentResult(
                status="needs_input",
                plan=plan,
                message="実行に必要な情報が不足しています。",
            )
        entry = self.registry.get(plan.skill)
        if entry is None:
            return AgentResult(
                status="error",
                plan=plan,
                message="選択された Skill は実行できません。",
                errors=[f"Skill が見つかりません: {plan.skill}"],
            )
        spec, _ = entry
        schema_errors = validate_skill_payload(spec, plan.payload)
        if schema_errors:
            return AgentResult(
                status="error",
                plan=plan,
                message="入力内容が Skill のスキーマに合いません。",
                errors=schema_errors,
            )
        if not plan.read_only and (readonly_only or not execute):
            message = (
                "この画面は読み取り専用です。書き込み操作は実行できません。"
                if readonly_only
                else "書き込み操作です。実行するには --execute を付けてください。"
            )
            return AgentResult(
                status="needs_confirmation",
                plan=plan,
                message=message,
            )
        result: SkillResult = self.registry.run(
            plan.skill,
            plan.payload,
            SkillContext(settings=self.settings),
        )
        if result.status == "error":
            return AgentResult(
                status="error",
                plan=plan,
                message="Skill の実行に失敗しました。",
                output=result.to_dict(),
                errors=list(result.errors),
            )
        return AgentResult(
            status="ok",
            plan=plan,
            message=f"{plan.skill} を実行しました。",
            output=result.to_dict(),
        )
