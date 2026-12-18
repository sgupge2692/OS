"""Main Agent の実行結果を日本語の読みやすい文章に整形する。"""

from __future__ import annotations

from agents.main_agent import AgentResult


def _num(value) -> str:
    if value is None or value == "":
        return "未登録"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _agenda(outputs: dict) -> list[str]:
    lines: list[str] = []
    for day in outputs.get("days", []):
        items = day.get("items") or []
        lines.append(
            f"{day.get('date')}: 予定 {_num(day.get('planned_minutes'))} 分 / "
            f"可能 {_num(day.get('available_minutes'))} 分（{len(items)} 件）"
        )
        for item in items:
            overdue = " 期限切れ" if item.get("overdue") else ""
            lines.append(
                f"  - [{item.get('course') or '未分類'}] {item.get('title')}"
                f"（{_num(item.get('estimated_minutes'))} 分, 優先度 {item.get('priority')}{overdue}）"
            )
        if not items:
            lines.append("  - 予定はありません")
    warnings = outputs.get("warnings") or []
    lines.extend(f"注意: {warning}" for warning in warnings)
    return lines


def _study_analytics(outputs: dict) -> list[str]:
    totals = outputs.get("totals") or {}
    lines = [
        f"学習時間: {_num(totals.get('minutes'))} 分 / {_num(totals.get('sessions'))} セッション",
        f"学習日数: {_num(totals.get('study_days'))} 日（連続 {_num(totals.get('streak_days'))} 日）",
        f"読んだページ: {_num(totals.get('pages'))} ページ",
    ]
    courses = outputs.get("by_course") or []
    if courses:
        top = ", ".join(
            f"{item.get('course')} {_num(item.get('minutes'))}分" for item in courses[:3]
        )
        lines.append(f"主な科目: {top}")
    lines.extend(f"提案: {item}" for item in outputs.get("recommendations") or [])
    return lines


def _study_status(outputs: dict) -> list[str]:
    lines = [
        f"セッション: {_num(outputs.get('sessions'))} 回",
        f"学習時間: {_num(outputs.get('minutes'))} 分",
        f"読んだページ: {_num(outputs.get('pages'))} ページ",
    ]
    for item in (outputs.get("by_course") or [])[:5]:
        lines.append(
            f"- {item.get('course')}: {_num(item.get('minutes'))} 分 / "
            f"{_num(item.get('sessions'))} 回"
        )
    return lines


def _fitness_status(outputs: dict) -> list[str]:
    lines = [
        f"トレーニング: {_num(outputs.get('sessions'))} 回 / "
        f"{_num(outputs.get('working_sets'))} セット",
        f"トレーニング日数: {_num(outputs.get('training_days'))} 日",
        f"総ボリューム: {_num(outputs.get('volume_kg'))} kg",
        f"最終トレーニング: {_num(outputs.get('last_session'))}",
    ]
    lines.extend(f"注意: {warning}" for warning in outputs.get("warnings") or [])
    return lines


def _fitness_analytics(outputs: dict) -> list[str]:
    period = outputs.get("period") or {}
    totals = outputs.get("totals") or {}
    lines = [
        f"期間: {period.get('start')} 〜 {period.get('end')}（{_num(period.get('days'))}日）",
    ]
    if not outputs.get("available"):
        lines.extend(f"注意: {warning}" for warning in outputs.get("warnings") or [])
        return lines
    change = totals.get("volume_change_pct")
    change_text = f"（前期間比 {change:+.1f}%）" if change is not None else ""
    lines.append(
        f"セッション: {_num(totals.get('sessions'))} / "
        f"セット: {_num(totals.get('working_sets'))} / "
        f"ボリューム: {_num(totals.get('volume_kg'))}kg{change_text}"
    )
    lines.append(
        f"トレーニング日数: {_num(totals.get('training_days'))} 日"
        f"（週あたり {_num(totals.get('training_days_per_week'))} 日）"
    )
    for item in (outputs.get("by_muscle") or [])[:5]:
        lines.append(
            f"- {item.get('muscle_group')}: {_num(item.get('sets'))} セット / "
            f"{_num(item.get('volume_kg'))}kg"
        )
    for item in (outputs.get("personal_records") or [])[:3]:
        lines.append(
            f"最高記録: {item.get('exercise')} {_num(item.get('weight_kg'))}kg × "
            f"{_num(item.get('reps'))}回（推定1RM {_num(item.get('estimated_1rm_kg'))}kg）"
        )
    body = outputs.get("body") or {}
    if body.get("weight_latest_kg") is not None:
        change_kg = body.get("weight_change_kg")
        suffix = f"（変化 {change_kg:+.2f}kg）" if change_kg is not None else ""
        lines.append(f"体重: {_num(body.get('weight_latest_kg'))}kg{suffix}")
    wellness = outputs.get("wellness") or {}
    if wellness.get("avg_sleep_hours") is not None:
        lines.append(f"平均睡眠時間: {_num(wellness.get('avg_sleep_hours'))} 時間")
    if wellness.get("avg_fatigue") is not None:
        lines.append(f"平均疲労度: {_num(wellness.get('avg_fatigue'))}/10")
    lines.extend(f"- {item}" for item in outputs.get("highlights") or [])
    return lines


def _fitness_suggest(outputs: dict) -> list[str]:
    exercise = (outputs.get("exercise") or {}).get("name") or "種目"
    suggestion = outputs.get("suggestion") or {}
    lines = [f"{exercise} の目安: {suggestion.get('reason') or '履歴が不足しています'}"]
    if suggestion.get("weight_kg") is not None:
        lines.append(f"重量: {_num(suggestion.get('weight_kg'))} kg")
    if suggestion.get("reps") is not None:
        lines.append(f"回数: {_num(suggestion.get('reps'))} 回")
    lines.extend(f"注意: {warning}" for warning in outputs.get("warnings") or [])
    return lines


def _career_deadlines(outputs: dict) -> list[str]:
    items = outputs.get("deadlines") or []
    if not items:
        return ["期限のある就活項目はありません。"]
    lines = []
    for item in items:
        suffix = "（期限切れ）" if item.get("overdue") else f"（あと{_num(item.get('days_left'))}日）"
        lines.append(f"{item.get('date')} {item.get('title')}{suffix}")
    return lines


def _knowledge_rows(outputs: dict) -> list[str]:
    rows = outputs.get("results") or outputs.get("sources") or []
    if not rows:
        return ["該当する知識ソースはありません。"]
    lines = []
    for row in rows[:10]:
        snippet = row.get("snippet") or row.get("summary") or ""
        lines.append(f"- {row.get('title')}" + (f": {snippet}" if snippet else ""))
    if len(rows) > 10:
        lines.append(f"ほか {len(rows) - 10} 件")
    return lines


def _knowledge_answer(outputs: dict) -> list[str]:
    if not outputs.get("found"):
        return ["該当する知識ソースが見つかりませんでした。"]
    lines = [str(outputs.get("answer") or "")]
    for citation in outputs.get("citations") or []:
        tags = ", ".join(citation.get("tags") or [])
        suffix = f" [{citation.get('kind')}]" if citation.get("kind") else ""
        tail = f" / タグ: {tags}" if tags else ""
        lines.append(
            f"出典: {citation.get('title')}{suffix} "
            f"(ID: {str(citation.get('id') or '')[:8]}{tail})"
        )
    return lines


def _notifications(outputs: dict) -> list[str]:
    data = outputs.get("notifications") or {}
    counts = data.get("counts") or {}
    severity = counts.get("by_severity") or {}
    lines = [
        f"通知候補 {data.get('date')}（{data.get('horizon_days')}日以内）: "
        f"{counts.get('total', 0)} 件",
        f"緊急 {severity.get('critical', 0)} / 高 {severity.get('high', 0)} / "
        f"中 {severity.get('medium', 0)} / 低 {severity.get('low', 0)}",
    ]
    alerts = data.get("alerts") or []
    if not alerts:
        lines.append("期限の近い通知候補はありません。")
    for alert in alerts[:8]:
        due = alert.get("due_on") or "期限なし"
        lines.append(
            f"[{alert.get('severity_label')}] {alert.get('kind_label')}: "
            f"{alert.get('title')} / {due}（{alert.get('reason')}）"
        )
    if len(alerts) > 8:
        lines.append(f"ほか {len(alerts) - 8} 件。`notify` で全文を表示できます。")
    return lines


def _exam_generate(outputs: dict) -> list[str]:
    exam = outputs.get("exam") or {}
    questions = exam.get("questions") or []
    lines = [
        f"{exam.get('course') or '科目'}: 問題 {len(questions)} 件",
        f"内訳: {exam.get('counts', {}).get('by_kind') or {}}",
    ]
    for index, question in enumerate(questions[:3], start=1):
        lines.append(f"Q{index}. {question.get('question')}")
        lines.append(f"  解答: {question.get('answer')}")
        tags = question.get("tags") or []
        if tags:
            lines.append(f"  タグ: {', '.join(tags)}")
    if len(questions) > 3:
        lines.append(f"ほか {len(questions) - 3} 件。CLI の `exam generate` で全文を出力できます。")
    weakness = outputs.get("weakness") or {}
    for item in (weakness.get("items") or [])[:3]:
        lines.append(f"弱点候補: {item.get('area')} - {item.get('reason')}")
    return lines


def _improvement_insights(outputs: dict) -> list[str]:
    data = outputs.get("insights") or {}
    period = data.get("period") or {}
    lines = [
        f"Personal Insights（{period.get('start')} 〜 {period.get('end')} / "
        f"{_num(period.get('days'))}日）"
    ]
    for name, item in (data.get("domains") or {}).items():
        if item.get("status") == "ok":
            evidence = " / ".join(item.get("evidence") or []) or "実測値あり"
            lines.append(f"{name}: {evidence}")
        else:
            lines.append(
                f"{name}: データ不足（{item.get('reason') or item.get('status')}）"
            )
    suggestions = data.get("suggestions") or []
    lines.append("提案:")
    for suggestion in suggestions:
        lines.append(
            f"- [{suggestion.get('priority')}] {suggestion.get('title')}"
        )
        for evidence in suggestion.get("evidence") or []:
            lines.append(f"  根拠: {evidence}")
        if suggestion.get("action"):
            lines.append(f"  行動: {suggestion.get('action')}")
    return lines


def _improvement_behavior(outputs: dict) -> list[str]:
    data = outputs.get("behavior") or {}
    period = data.get("period") or {}
    lines = [
        f"行動分析（{period.get('start')} 〜 {period.get('end')} / "
        f"{_num(period.get('days'))}日）"
    ]
    best = (data.get("time_of_day") or {}).get("best_window")
    if best:
        lines.append(
            f"最も集中できる時間帯: {best.get('label')} "
            f"（{_num(best.get('focus_minutes'))}分）"
        )
    interruptions = data.get("interruptions") or {}
    if interruptions.get("status") == "ok":
        lines.append(
            f"中断: 合計{_num(interruptions.get('total'))}回 / "
            f"平均{_num(interruptions.get('per_session'))}回/セッション"
        )
    findings = data.get("findings") or []
    lines.append("根拠のある所見:")
    if not findings:
        lines.append("  なし（記録が不足している項目は推測しません）")
    for finding in findings:
        lines.append(f"- {finding.get('title')}")
        for evidence in finding.get("evidence") or []:
            lines.append(f"  根拠: {evidence}")
    return lines


def _improvement_proposals(outputs: dict) -> list[str]:
    items = outputs.get("proposals")
    if items is None:
        single = outputs.get("proposal")
        items = [single] if single else []
    if not items:
        return ["改善提案はありません。"]
    lines = [f"改善提案: {len(items)}件"]
    for item in items:
        lines.append(
            f"[{item.get('status')}] {item.get('title')} "
            f"({item.get('proposal_id')})"
        )
        lines.append(
            f"  対象: {item.get('target_metric')} / "
            f"基準値: {_num(item.get('baseline'))} / "
            f"期待方向: {item.get('expected_direction')}"
        )
        lines.append(f"  変更案: {item.get('proposed_change')}")
        for evidence in item.get("evidence") or []:
            lines.append(f"  根拠: {evidence}")
        lines.append(
            f"  信頼度: {item.get('confidence')} / "
            f"採用・拒否は承認後に実行されます"
        )
    return lines


def _experiment_detail(item: dict) -> list[str]:
    lines = [
        f"[{item.get('status')}] {item.get('title')} "
        f"({item.get('experiment_id')})",
        f"  期間: {item.get('started_on')} 〜 {item.get('ends_on')}"
        f"（{_num(item.get('duration_days'))}日）",
    ]
    if item.get("ended_on"):
        lines.append(f"  終了日: {item.get('ended_on')}")
    if item.get("variant_a") or item.get("variant_b"):
        lines.append(
            f"  比較: A={item.get('variant_a') or '通常'} / "
            f"B={item.get('variant_b') or '未設定'}"
        )
    result = item.get("result")
    if result:
        target = result.get("target_metric")
        comparison = (result.get("comparison") or {}).get(target) or {}
        lines.append(
            f"  判定: {result.get('effect')} / 信頼度: {result.get('confidence')}"
        )
        lines.append(f"  理由: {result.get('reason')}")
        if comparison.get("status") == "ok":
            lines.append(
                f"  根拠: {target} {_num(comparison.get('baseline'))} → "
                f"{_num(comparison.get('current'))} "
                f"（差分 {comparison.get('delta'):+g}）"
            )
        if result.get("causality_claimed") is False:
            lines.append("  注意: 因果関係は主張しません")
    return lines


def _improvement_experiments(outputs: dict) -> list[str]:
    items = outputs.get("experiments")
    if items is None:
        single = outputs.get("experiment")
        items = [single] if single else []
    if not items:
        return ["改善実験はありません。"]
    lines = [f"改善実験: {len(items)}件"]
    for item in items:
        lines.extend(_experiment_detail(item))
    return lines


def _improvement_plans(outputs: dict) -> list[str]:
    items = outputs.get("plan_adjustments") or []
    if not items:
        return ["計画調整案はありません。"]
    lines = [f"計画調整案: {len(items)}件"]
    for item in items:
        before = (item.get("before") or {}).get("daily_minutes")
        after = (item.get("after") or {}).get("daily_minutes")
        lines.append(
            f"[{item.get('status')}] {item.get('adjustment_id')} "
            f"（計画 {item.get('plan_id')}）"
        )
        lines.append(f"  変更案: 1日の学習時間 {_num(before)}分 → {_num(after)}分")
        lines.append(f"  根拠: {item.get('reason')}")
        lines.append("  注意: 適用は承認後に実行され、それまで計画は変更されません")
    return lines


def explain_result(result: AgentResult) -> str:
    if result.status == "unknown":
        return result.message
    if result.status == "needs_input":
        lines = [result.message]
        lines.extend(f"- {question}" for question in result.plan.questions)
        return "\n".join(lines)
    if result.status == "needs_confirmation":
        return result.message
    if result.status == "error":
        lines = [result.message]
        lines.extend(f"- {error}" for error in result.errors)
        return "\n".join(lines)

    outputs = (result.output or {}).get("outputs") or {}
    intent = result.plan.intent
    if intent in ("planning.today", "planning.week"):
        lines = _agenda(outputs)
    elif intent == "study.analytics":
        lines = _study_analytics(outputs)
    elif intent == "study.status":
        lines = _study_status(outputs)
    elif intent == "fitness.analytics":
        lines = _fitness_analytics(outputs)
    elif intent == "fitness.status":
        lines = _fitness_status(outputs)
    elif intent == "fitness.suggest":
        lines = _fitness_suggest(outputs)
    elif intent == "fitness.exercise_list":
        exercises = outputs.get("exercises") or []
        lines = [f"- {item.get('name')}" for item in exercises] or ["種目は登録されていません。"]
    elif intent == "career.deadlines":
        lines = _career_deadlines(outputs)
    elif intent == "career.interview_list":
        interviews = outputs.get("interviews") or []
        lines = [
            f"{item.get('scheduled_at')} {item.get('company')} / {item.get('role')}"
            for item in interviews
        ] or ["面接予定はありません。"]
    elif intent == "knowledge.ask":
        lines = _knowledge_answer(outputs)
    elif intent in ("knowledge.search", "knowledge.list"):
        lines = _knowledge_rows(outputs)
    elif intent == "daily.summary":
        briefing = outputs.get("briefing")
        if briefing:
            lines = [briefing]
        else:
            lines = ["今日の横断サマリを取得しました。"]
    elif intent == "exam.generate":
        lines = _exam_generate(outputs)
    elif intent == "notifications.list":
        lines = _notifications(outputs)
    elif intent == "improvement.insights":
        lines = _improvement_insights(outputs)
    elif intent in ("improvement.behavior", "improvement.compare"):
        lines = _improvement_behavior(outputs)
    elif intent == "improvement.proposals":
        lines = _improvement_proposals(outputs)
    elif intent in ("improvement.experiments", "improvement.experiment"):
        lines = _improvement_experiments(outputs)
    elif intent == "improvement.plan_adjustments":
        lines = _improvement_plans(outputs)
    elif intent == "planning.carry":
        lines = [f"繰越: {len(outputs.get('moved') or [])} 件"]
        lines.extend(
            f"- {item.get('title')}: {item.get('from_due')} → {item.get('to_due')}"
            for item in (outputs.get("moved") or [])[:10]
        )
        lines.extend(f"注意: {warning}" for warning in outputs.get("warnings") or [])
    else:
        lines = [result.message]

    if intent not in ("fitness.analytics", "fitness.status", "fitness.suggest", "planning.carry"):
        warnings = (result.output or {}).get("warnings") or []
        lines.extend(f"注意: {warning}" for warning in warnings)
    return "\n".join(lines)
