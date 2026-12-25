"""ローカル GUI。

標準ライブラリのみで HTML を生成し、127.0.0.1 からの GET/HEAD を受け付ける。
既存データは読み取り専用で、POST は `/builder` の専用ワークスペース生成のみ許可する。
更新・削除・外部公開・commit/push は行わない。
"""

from __future__ import annotations

import json
import logging
import socket
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

from agents.agent_company import DesignError, build_design_review
from agents.daily_assistant import DailyAssistant
from agents.explain import explain_result
from agents.main_agent import EXAMPLES, MainAgent
from core.agent_control import control_center
from core.config import Settings
from core.exam_generator import (
    ExamError,
    discover_sources,
    generate_exam,
    list_courses,
    read_source,
    weakness_analysis,
)
from core.execution_trace import (
    AUTO_FIX_ATTEMPTED,
    COMPLETION_VERIFIED,
    FILE_CHANGED,
    STEP_LIMIT_REACHED,
    TASK_COMPLETED,
    TASK_FAILED,
    TASK_STARTED,
    TEST_COMPLETED,
    TOOL_CALLED,
    TOOL_COMPLETED,
)
from core.gui_data import (
    TIMEZONE,
    career_page,
    dashboard,
    fitness_page,
    focus_page,
    knowledge_detail,
    knowledge_page,
    planning_page,
    study_page,
)
from core.notifications import NotificationEngine
from core.personal_insights import generate_personal_insights
from services.gui_builder import GuiBuilderError, latest_builder_report, run_gui_builder
from services.university_organization import (
    UniversityOrganizationError,
    build_university_report,
    load_saved_report,
)
from skills.registry import build_registry

LOGGER = logging.getLogger("ryotaos.gui")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
CONTAINER_BIND_HOSTS = {"0.0.0.0", "::"}
PWA_ASSETS_DIR = Path(__file__).resolve().parent / "gui_assets"
MAX_FORM_BYTES = 16384
PWA_ASSETS = {
    "/manifest.webmanifest": ("manifest.webmanifest", "application/manifest+json; charset=utf-8"),
    "/sw.js": ("sw.js", "text/javascript; charset=utf-8"),
    "/static/pwa.js": ("pwa.js", "text/javascript; charset=utf-8"),
    "/static/icon-192.png": ("icon-192.png", "image/png"),
    "/static/icon-512.png": ("icon-512.png", "image/png"),
    "/static/apple-touch-icon.png": ("apple-touch-icon.png", "image/png"),
}
PAGE_CSP = (
    "default-src 'none'; script-src 'self'; worker-src 'self'; manifest-src 'self'; "
    "img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; "
    "base-uri 'none'; frame-ancestors 'none'"
)
SERVICE_WORKER_CSP = "default-src 'none'; connect-src 'self'"

NAV = (
    ("/", "概要"),
    ("/control", "Agent"),
    ("/builder", "アプリ生成"),
    ("/daily", "今日"),
    ("/insights", "改善"),
    ("/notifications", "通知"),
    ("/assistant", "アシスタント"),
    ("/exam", "試験問題"),
    ("/university", "大学整理"),
    ("/study", "学習"),
    ("/focus", "集中"),
    ("/fitness", "フィットネス"),
    ("/career", "就活"),
    ("/knowledge", "知識"),
    ("/planning", "計画"),
)

BASE_CSS = """
:root {
  color-scheme: dark;
  --bg: #0f141b;
  --panel: #171f29;
  --panel-2: #1e2834;
  --text: #e6edf3;
  --muted: #8b98a5;
  --line: #2a3644;
  --accent: #4cc2ff;
  --accent-2: #7ee787;
  --warn: #ffd166;
  --danger: #ff7b72;
}
* { box-sizing: border-box; }
body {
  margin: 0; background: var(--bg); color: var(--text);
  font-family: -apple-system, BlinkMacSystemFont, "Hiragino Sans", "Noto Sans JP", sans-serif;
  line-height: 1.6;
}
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
header {
  border-bottom: 1px solid var(--line); background: rgba(15, 20, 27, .95);
  position: sticky; top: 0; z-index: 2;
}
.header-inner {
  max-width: 1180px; margin: 0 auto; padding: 14px 20px;
  display: flex; flex-wrap: wrap; align-items: center; gap: 18px;
}
.brand { font-weight: 700; font-size: 1.05rem; letter-spacing: .02em; }
.badge {
  display: inline-block; margin-left: 8px; padding: 2px 8px; border-radius: 999px;
  border: 1px solid var(--line); color: var(--muted); font-size: .72rem; font-weight: 500;
}
nav { display: flex; flex-wrap: wrap; gap: 4px; }
nav a { padding: 6px 10px; border-radius: 8px; color: var(--muted); }
nav a:hover { background: var(--panel-2); text-decoration: none; color: var(--text); }
nav a.active { background: var(--panel-2); color: var(--text); }
main { max-width: 1180px; margin: 0 auto; padding: 28px 20px 48px; }
h1 { margin: 0 0 4px; font-size: 1.55rem; }
h2 { margin: 30px 0 12px; font-size: 1.1rem; }
.sub { color: var(--muted); margin: 0 0 24px; font-size: .9rem; }
.grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; }
.card {
  background: var(--panel); border: 1px solid var(--line); border-radius: 14px;
  padding: 16px 18px;
}
.card .label { color: var(--muted); font-size: .82rem; }
.card .value { font-size: 1.7rem; font-weight: 700; margin-top: 2px; }
.card .note { color: var(--muted); font-size: .82rem; margin-top: 2px; }
.section { background: var(--panel); border: 1px solid var(--line); border-radius: 14px; padding: 16px 18px; }
.table-wrap { overflow-x: auto; }
table { width: 100%; border-collapse: collapse; font-size: .9rem; }
th, td { text-align: left; padding: 9px 10px; border-bottom: 1px solid var(--line); vertical-align: top; }
th { color: var(--muted); font-weight: 600; white-space: nowrap; }
tr:last-child td { border-bottom: none; }
td { word-break: break-word; }
.muted { color: var(--muted); }
.empty { color: var(--muted); padding: 8px 0; }
.error {
  border: 1px solid #5c2b2b; background: #2a1719; color: #ffb4ae;
  border-radius: 12px; padding: 12px 14px; margin: 14px 0;
}
.notice {
  border: 1px solid #3b4b2a; background: #1b2416; color: #c8e6a0;
  border-radius: 12px; padding: 12px 14px; margin: 14px 0;
}
.search { display: flex; flex-wrap: wrap; gap: 10px; align-items: end; margin: 18px 0; }
.search label { display: flex; flex-direction: column; gap: 4px; color: var(--muted); font-size: .82rem; }
.search input, .search select {
  background: var(--panel); color: var(--text); border: 1px solid var(--line);
  border-radius: 8px; padding: 8px 10px; min-width: 220px;
}
button {
  background: var(--accent); color: #061018; border: 0; border-radius: 8px;
  padding: 9px 14px; font-weight: 700; cursor: pointer;
}
.tags { display: flex; flex-wrap: wrap; gap: 6px; }
.tag {
  display: inline-block; padding: 2px 8px; border-radius: 999px;
  border: 1px solid var(--line); color: var(--muted); font-size: .78rem;
}
.tag.active { color: var(--accent-2); border-color: #375c42; }
pre.content {
  white-space: pre-wrap; word-break: break-word; background: var(--panel-2);
  border: 1px solid var(--line); border-radius: 12px; padding: 16px;
  font-family: ui-monospace, SFMono-Regular, Menlo, monospace; font-size: .88rem;
}
footer {
  max-width: 1180px; margin: 0 auto; padding: 18px 20px 36px;
  color: var(--muted); font-size: .8rem; border-top: 1px solid var(--line);
}
.split { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; align-items: baseline; }
.dash-hero {
  display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap;
  align-items: end; border-bottom: 1px solid var(--line); padding-bottom: 18px;
}
.dash-hero .sub { margin: 4px 0 0; }
.pill {
  display: inline-block; padding: 4px 10px; border-radius: 999px;
  border: 1px solid #375c42; color: var(--accent-2); font-size: .8rem;
}
.dash-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 16px; }
.dash-grid > .section { min-width: 0; }
.section-head { display: flex; justify-content: space-between; gap: 12px; flex-wrap: wrap; align-items: baseline; }
.section-head h2 { margin: 0; }
.metric-inline {
  display: flex; flex-wrap: wrap; gap: 10px; color: var(--muted);
  font-size: .84rem; margin-bottom: 12px;
}
.metric-inline strong { color: var(--text); }
.badge {
  display: inline-block; padding: 2px 8px; border-radius: 999px;
  border: 1px solid var(--line); color: var(--muted); font-size: .75rem; white-space: nowrap;
}
.badge.ok { color: var(--accent-2); border-color: #375c42; }
.badge.warn { color: var(--warn); border-color: #5c4a25; }
.badge.danger { color: var(--danger); border-color: #5c2b2b; }
.todo-item { border-bottom: 1px solid var(--line); padding: 10px 0; }
.todo-item:last-child { border-bottom: none; }
.todo-title { font-weight: 600; }
.todo-meta { color: var(--muted); font-size: .8rem; display: flex; gap: 10px; flex-wrap: wrap; margin-top: 2px; }
.overdue { color: var(--danger); }
.progress { height: 7px; background: var(--panel-2); border-radius: 999px; overflow: hidden; min-width: 110px; }
.progress > span { display: block; height: 100%; background: var(--accent); border-radius: 999px; }
.bars { display: grid; gap: 7px; }
.bar-row { display: grid; grid-template-columns: 54px 1fr 64px; gap: 8px; align-items: center; font-size: .8rem; }
.bar-track { height: 8px; background: var(--panel-2); border-radius: 999px; overflow: hidden; }
.bar-track > span { display: block; height: 100%; background: var(--accent-2); border-radius: 999px; }
.recommend { margin: 8px 0 0; padding-left: 20px; color: var(--muted); font-size: .86rem; }
.recommend li { margin: 4px 0; }
.version-box { display: flex; justify-content: space-between; gap: 16px; flex-wrap: wrap; align-items: center; }
.version-box .value { font-size: 1.4rem; font-weight: 700; }
.watcher-state { display: flex; gap: 12px; flex-wrap: wrap; align-items: center; }
details summary { cursor: pointer; color: var(--muted); }
.write-form { display: grid; gap: 10px; max-width: 680px; }
.write-form label { display: flex; flex-direction: column; gap: 4px; color: var(--muted); font-size: .84rem; }
.write-form input, .write-form select, .write-form textarea {
  background: var(--panel-2); color: var(--text); border: 1px solid var(--line);
  border-radius: 8px; padding: 8px 10px; width: 100%;
}
.write-form textarea { min-height: 120px; resize: vertical; }
.form-grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; }
.guide-list { margin: 8px 0 0; padding-left: 22px; }
.guide-list li { margin: 5px 0; }

@media (max-width: 720px) {
  main { padding: 20px 14px 36px; padding-bottom: max(36px, env(safe-area-inset-bottom)); }
  .header-inner { padding: 12px 14px; gap: 10px; }
  .dash-grid { grid-template-columns: 1fr; }
  .bar-row { grid-template-columns: 44px 1fr 54px; }
  th, td { padding: 8px 7px; }
  input, select, textarea, button { font-size: 16px; min-height: 44px; }
  nav a { padding: 8px 10px; }
  .table-wrap { -webkit-overflow-scrolling: touch; }
}
@media (max-width: 480px) {
  body { -webkit-text-size-adjust: 100%; }
  .header-inner { flex-direction: column; align-items: flex-start; }
  nav { width: 100%; }
  .grid { grid-template-columns: 1fr; }
  .section-head { flex-direction: column; }
  .search input, .search select { min-width: 0; width: 100%; }
  .search label { width: 100%; }
  .search button { width: 100%; }
  .form-grid { grid-template-columns: 1fr; }
  .write-form button { width: 100%; }
}
"""


class Html(str):
    """エスケープ済み HTML 断片。"""


def _text(value) -> str:
    if value is None or value == "":
        return "-"
    return escape(str(value))


def _cell(value) -> str:
    if isinstance(value, Html):
        return str(value)
    return _text(value)


def _short(value, limit: int = 140) -> str:
    if value is None:
        return "-"
    text = " ".join(str(value).split())
    return text if len(text) <= limit else text[:limit] + "…"


def _num(value) -> str:
    if value is None or value == "":
        return "-"
    if isinstance(value, float):
        return f"{value:g}"
    return str(value)


def _rate_text(value) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "-"
    return f"{value:.1%}"


def _ms_text(value) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "-"
    return f"{value:.0f} ms"


def _mb_text(value) -> str:
    if not isinstance(value, (int, float)) or isinstance(value, bool):
        return "-"
    return f"{value:.0f} MB"


def _table(headers: list[str], rows: list[list]) -> str:
    if not rows:
        return '<p class="empty">データはありません</p>'
    head = "".join(f"<th>{escape(header)}</th>" for header in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{_cell(cell)}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f'<div class="table-wrap"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def _card(label: str, value, note: str = "") -> str:
    note_html = f'<div class="note">{escape(note)}</div>' if note else ""
    return (
        '<div class="card">'
        f'<div class="label">{escape(label)}</div>'
        f'<div class="value">{_cell(value)}</div>'
        f"{note_html}</div>"
    )


def _error_box(message: str) -> str:
    return f'<div class="error">{escape(message)}</div>'


def _page(
    title: str,
    active: str,
    content: str,
    *,
    extra: str = "",
    badge: str = "読み取り専用",
) -> str:
    nav_items = []
    for href, label in NAV:
        css = ' class="active"' if href == active else ""
        nav_items.append(f'<a href="{href}"{css}>{escape(label)}</a>')
    nav = "".join(nav_items)
    now = datetime.now(TIMEZONE).strftime("%Y-%m-%d %H:%M")
    return f"""<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1, viewport-fit=cover">
<meta name="theme-color" content="#0f141b">
<meta name="apple-mobile-web-app-capable" content="yes">
<meta name="mobile-web-app-capable" content="yes">
<meta name="apple-mobile-web-app-status-bar-style" content="black-translucent">
<link rel="manifest" href="/manifest.webmanifest">
<link rel="icon" type="image/png" sizes="192x192" href="/static/icon-192.png">
<link rel="apple-touch-icon" href="/static/apple-touch-icon.png">
<title>{escape(title)} - RyotaOS</title>
<style>{BASE_CSS}</style>
<script src="/static/pwa.js" defer></script>
</head>
<body>
<header><div class="header-inner">
<div class="brand">RyotaOS<span class="badge">{escape(badge)}</span></div>
<nav>{nav}</nav>
</div></header>
<main>
<h1>{escape(title)}</h1>
{content}
</main>
<footer>ローカルデータのみ / 更新・削除・外部通信は行いません / 表示時刻 {now}（Asia/Tokyo）</footer>
{extra}
</body>
</html>"""


def _db_rows(data: dict) -> list[list]:
    versions = {
        name: data.get(name, {}).get("version")
        for name in ("study", "fitness", "career", "knowledge")
    }
    rows = []
    for name, info in data.get("databases", {}).items():
        rows.append(
            [
                f"{name}.db",
                "あり" if info.get("available") else "未作成",
                versions.get(name) if versions.get(name) is not None else "-",
                info.get("path", "-"),
            ]
        )
    return rows


JOB_STATUS_LABELS = {
    "DISCOVERED": "検出",
    "WAITING_FOR_DOWNLOAD": "ダウンロード待ち",
    "READY": "処理待ち",
    "CONVERTING": "変換中",
    "TRANSCRIBING": "文字起こし中",
    "ORGANIZING": "整理中",
    "DONE": "完了",
    "FAILED": "失敗",
    "NEEDS_REVIEW": "要確認",
}
CAREER_STATUS_LABELS = {
    "INTERESTED": "興味あり",
    "APPLIED": "応募済み",
    "DOCUMENT_SCREENING": "書類選考",
    "APTITUDE_TEST": "適性検査",
    "INTERVIEW": "面接",
    "OFFER": "内定",
    "REJECTED": "不採用",
    "WITHDRAWN": "辞退",
}
PRIORITY_LABELS = {"high": "高", "normal": "中", "low": "低"}
TODO_STATUS_LABELS = {
    "planned": "計画",
    "open": "未完了",
    "done": "完了",
    "cancelled": "取消",
}


def _badge(value, tone: str = "") -> Html:
    css = f"badge {tone}".strip()
    return Html(f'<span class="{css}">{escape(str(value))}</span>')


def _trace_event_detail(event: dict) -> str:
    name = str(event.get("event") or "")
    data = event.get("data") or {}
    step = data.get("step")
    prefix = f"step {step} / " if step not in (None, "") else ""
    if name == TASK_STARTED:
        return (
            f"model={data.get('model') or '-'} / task={data.get('task_type') or '-'} / "
            f"max_steps={data.get('max_steps') or '-'} / "
            f"max_fixes={data.get('max_fixes') or '-'}"
        )
    if name == TOOL_CALLED:
        return (
            f"tool={data.get('tool') or '-'}"
            + (" / 自動テスト" if data.get("auto") else "")
        )
    if name == TOOL_COMPLETED:
        text = f"tool={data.get('tool') or '-'} / {'成功' if data.get('ok') else '失敗'}"
        if data.get("error_code"):
            text += f" / {data.get('error_code')}"
        if data.get("error_category"):
            text += f" ({data.get('error_category')})"
        if data.get("security_violation"):
            text += " / Security違反"
        text += f" / {data.get('duration_ms') or 0}ms"
        return text
    if name == FILE_CHANGED:
        return (
            f"{data.get('path') or '-'} / tool={data.get('tool') or '-'} / "
            f"変更 {data.get('changed_files_count') or 0} 件"
        )
    if name == TEST_COMPLETED:
        return (
            f"{'自動' if data.get('auto') else '手動'}テスト / "
            f"{data.get('outcome') or '-'} / "
            f"{data.get('tests_passed') or 0}pass "
            f"{data.get('tests_failed') or 0}fail"
            + (
                f" / rc={data.get('returncode')}"
                if data.get("returncode") is not None
                else ""
            )
        )
    if name == AUTO_FIX_ATTEMPTED:
        return (
            f"attempt {data.get('attempt') or 0}/{data.get('max_fixes') or 0} / "
            f"failed_tests={data.get('failed_tests') or 0} / "
            f"{data.get('outcome') or '-'}"
        )
    if name == STEP_LIMIT_REACHED:
        return (
            f"reason={data.get('reason') or '-'} / "
            f"step {data.get('used_steps') or 0}/{data.get('max_steps') or 0} / "
            f"残り {data.get('remaining_steps') or 0}"
        )
    if name == COMPLETION_VERIFIED:
        reasons = (
            " / ".join(str(item) for item in data.get("reasons") or [])
            or "問題なし"
        )
        return (
            f"{'OK' if data.get('ok') else '未達'} / {reasons} / "
            f"却下 {data.get('rejection_count') or 0} 回"
        )
    if name in (TASK_COMPLETED, TASK_FAILED):
        return (
            f"status={data.get('status') or '-'} / model={data.get('model') or '-'} / "
            f"{data.get('duration_ms') or 0}ms / steps={data.get('steps') or 0} / "
            f"変更 {data.get('files_changed_count') or 0} / "
            f"{data.get('tests_passed') or 0}pass {data.get('tests_failed') or 0}fail / "
            f"fixes={data.get('fixes') or 0} / "
            f"failure={data.get('failure_category') or '-'} / "
            f"token {data.get('tokens_in') or 0}→{data.get('tokens_out') or 0} / "
            f"security={data.get('security_violations') or 0}"
        )
    return prefix + " / ".join(f"{key}={value}" for key, value in data.items())


def _progress(pct) -> Html:
    if pct is None:
        return Html('<span class="muted">未記録</span>')
    value = max(0.0, min(float(pct), 100.0))
    return Html(
        f'<div class="progress"><span style="width:{value:.1f}%"></span></div>'
        f'<span class="muted">{value:.1f}%</span>'
    )


def _watcher_tone(watcher: dict) -> str:
    if watcher.get("state") == "running":
        return "ok"
    if watcher.get("supported"):
        return "danger"
    return "warn"


def _days_left(value, days) -> str:
    if days is None:
        return "-"
    if days < 0:
        return "終了"
    if days == 0:
        return "今日"
    return f"{days}日後"


def _onboarding_guide() -> str:
    return (
        '<details class="section" open>'
        '<summary><strong>初回利用ガイド</strong></summary>'
        '<ol class="guide-list">'
        '<li>下のDB状況で study / fitness / career / knowledge / focus が「あり」か確認します。</li>'
        '<li>書き込みは既定で無効です。ローカルで '
        '<code>.venv/bin/python -m ryotaos gui --enable-domain-write</code> '
        'を起動し、<code>/write/login</code> で <code>data/gui_auth_token</code> のトークンを入力します。</li>'
        '<li><code>/write/personal</code> で学習記録・学習TODO・学習計画・筋トレ・就活TODO・知識を入力し、'
        'プレビュー→承認→実行の順に確定します。</li>'
        '<li><code>/write/focus</code> で集中セッションを開始・一時停止・終了できます。'
        'すべての書き込みは承認後にのみ反映され、<code>/write/audit</code> で監査できます。</li>'
        '<li>画面はスマートフォン幅でも操作できるようになっています。</li>'
        '</ol></details>'
    )


def render_dashboard(data: dict) -> str:
    todo = data.get("today_todos") or {}
    analytics = data.get("study_analytics") or {}
    plans = data.get("study_plans") or {}
    fitness = data.get("fitness") or {}
    career = data.get("career") or {}
    jobs = data.get("jobs") or {}
    watcher = data.get("watcher") or {}
    version = data.get("version") or "-"

    errors = data.get("errors") or []
    error_html = "".join(_error_box(f"読み取りエラー: {message}") for message in errors)

    todo_rows = []
    for item in todo.get("items", []):
        kind = "計画" if item.get("source") == "plan" else "タスク"
        if item.get("kind") == "review":
            kind = "計画・復習"
        due = item.get("due_on") or "-"
        if item.get("overdue"):
            due = Html(f'<span class="overdue">{escape(str(due))} 期限切れ</span>')
        status = TODO_STATUS_LABELS.get(item.get("status"), item.get("status"))
        todo_rows.append(
            [
                item.get("course"),
                kind,
                item.get("title"),
                due,
                PRIORITY_LABELS.get(item.get("priority"), item.get("priority")),
                _badge(status),
                _num(item.get("estimated_minutes")),
            ]
        )
    todo_note = (
        f'<div class="metric-inline">'
        f'予定 <strong>{_num(todo.get("planned_minutes"))} 分</strong>'
        f' / 完了 <strong>{_num(todo.get("completed_minutes"))} 分</strong>'
        f' / 可能 <strong>{_num(todo.get("available_minutes"))} 分</strong>'
        f'</div>'
    )
    if todo.get("overbooked"):
        todo_note += '<div class="error">今日の予定が学習可能時間を超えています。</div>'
    if todo.get("unscheduled_count"):
        todo_note += (
            f'<p class="muted">空き時間に収まらないタスク: '
            f'{todo.get("unscheduled_count")} 件</p>'
        )
    if todo.get("warnings"):
        todo_note += '<details><summary>計画の警告</summary><ul class="recommend">' + "".join(
            f"<li>{escape(str(warning))}</li>" for warning in todo["warnings"]
        ) + "</ul></details>"

    plan_rows = []
    for plan in plans.get("items", []):
        pages = f'{_num(plan.get("current_page"))} / {_num(plan.get("end_page"))}'
        shortfall = _num(plan.get("shortfall_pages"))
        if plan.get("shortfall_pages"):
            shortfall = Html(f'<span class="overdue">{escape(str(shortfall))}</span>')
        plan_rows.append(
            [
                plan.get("course"),
                plan.get("material"),
                plan.get("exam_on"),
                _days_left(plan.get("exam_on"), plan.get("days_left")),
                pages,
                _progress(plan.get("progress_pct")),
                shortfall,
            ]
        )

    totals = analytics.get("totals") or {}
    study_cards = [
        _card("学習時間（7日）", f"{_num(totals.get('minutes'))} 分", f"{_num(totals.get('sessions'))} セッション"),
        _card("学習日数", f"{_num(totals.get('study_days'))} 日", f"連続 {_num(totals.get('streak_days'))} 日"),
        _card("読んだページ", f"{_num(totals.get('pages'))} ページ", "7日間"),
        _card(
            "1日平均",
            f"{_num(totals.get('avg_minutes_per_study_day'))} 分",
            "学習した日のみ",
        ),
    ]
    daily = analytics.get("daily") or []
    max_minutes = max((int(item.get("minutes", 0)) for item in daily), default=0) or 1
    bars = []
    for item in daily:
        minutes = int(item.get("minutes", 0))
        width = max(0.0, min(minutes / max_minutes * 100, 100.0))
        bars.append(
            f'<div class="bar-row"><span>{escape(str(item.get("date", ""))[5:])}</span>'
            f'<div class="bar-track"><span style="width:{width:.1f}%"></span></div>'
            f'<span>{minutes} 分</span></div>'
        )
    course_rows = [
        [
            item.get("course"),
            f"{_num(item.get('minutes'))} 分",
            _num(item.get("sessions")),
            f"{_num(item.get('pages'))} p",
            f"{_num(item.get('share'))}%",
        ]
        for item in analytics.get("by_course", [])
    ]
    bars_html = "".join(bars) or '<p class="empty">記録はありません</p>'
    recommendations = analytics.get("recommendations") or []
    recommend_html = (
        '<ul class="recommend">'
        + "".join(f"<li>{escape(str(item))}</li>" for item in recommendations)
        + "</ul>"
        if recommendations
        else ""
    )

    fitness_cards = [
        _card(
            "トレーニング（7日）",
            f"{_num(fitness.get('sets_7d', {}).get('count'))} セット",
            f"{_num(fitness.get('sets_7d', {}).get('reps'))} レップ",
        ),
        _card(
            "最新の体重",
            f"{_num(fitness.get('latest_body', {}).get('weight_kg'))} kg",
            f"体脂肪 {_num(fitness.get('latest_body', {}).get('body_fat_pct'))}%",
        ),
        _card(
            "睡眠",
            f"{_num(fitness.get('latest_wellness', {}).get('sleep_hours'))} 時間",
            f"疲労度 {_num(fitness.get('latest_wellness', {}).get('fatigue'))}",
        ),
    ]
    set_rows = [
        [
            row.get("performed_on"),
            row.get("exercise"),
            _num(row.get("weight_kg")),
            _num(row.get("reps")),
            _num(row.get("rpe")),
        ]
        for row in fitness.get("recent_sets", [])
    ]

    applications = career.get("applications") or {}
    career_cards = [
        _card("応募", _num(applications.get("total")), f"進行中 {_num(applications.get('active'))}"),
        _card("ES期限（14日）", _num(career.get("deadlines_14d", {}).get("count")), "未提出を含む"),
        _card("面接（14日）", _num(career.get("interviews_14d", {}).get("count")), "予定のみ"),
        _card("就活TODO", _num(career.get("tasks_open", {}).get("count")), "未完了"),
    ]
    career_status_rows = [
        [CAREER_STATUS_LABELS.get(item.get("status"), item.get("status")), _num(item.get("count"))]
        for item in career.get("status_counts", [])
    ]
    career_deadline_rows = [
        [row.get("es_deadline"), row.get("company"), row.get("role"), row.get("status")]
        for row in career.get("upcoming_deadlines", [])
    ]
    career_interview_rows = [
        [
            row.get("scheduled_at"),
            row.get("company"),
            row.get("role"),
            row.get("round"),
            row.get("format"),
        ]
        for row in career.get("upcoming_interviews", [])
    ]

    job_counts = jobs.get("counts") or {}
    total_jobs = sum(int(value) for value in job_counts.values())
    job_cards = [
        _card("処理中", _num(jobs.get("active")), "実行待ちを含む"),
        _card("要対応", _num(jobs.get("attention")), "失敗・要確認"),
        _card("完了", _num(job_counts.get("DONE")), "全期間"),
        _card("全ジョブ", _num(total_jobs), "jobs.db"),
    ]
    job_rows = [
        [
            _badge(JOB_STATUS_LABELS.get(row.get("status"), row.get("status"))),
            row.get("course_id"),
            row.get("source_name"),
            _num(row.get("attempts")),
            row.get("updated_at"),
            _short(row.get("error"), 80),
        ]
        for row in jobs.get("recent", [])
    ]

    watcher_state = watcher.get("state") or "不明"
    watcher_html = f"""
<div class="watcher-state">
  {_badge(watcher_state, _watcher_tone(watcher))}
  <span class="muted">launchd: {escape(str(watcher.get('label') or '-'))}</span>
</div>
<div class="metric-inline">
  <span>PID <strong>{_num(watcher.get('pid'))}</strong></span>
  <span>最終終了コード <strong>{_num(watcher.get('last_exit'))}</strong></span>
  <span>最終ログ更新 <strong>{_text(watcher.get('log_updated_at'))}</strong></span>
</div>
<p class="muted">{escape(str(watcher.get('detail') or '状態を読み取りました。'))}</p>
"""

    plan_html = (
        _table(["科目", "教材", "試験日", "残り", "ページ", "進捗", "不足"], plan_rows)
        if plans.get("available")
        else '<p class="empty">study.db はまだありません。</p>'
    )
    analytics_html = (
        f'<div class="grid">{"".join(study_cards)}</div>'
        f'<h3>日別の学習時間</h3><div class="bars">{bars_html}</div>'
        f'<h3>科目別</h3>{_table(["科目", "時間", "回数", "ページ", "割合"], course_rows)}'
        f"{recommend_html}"
        if analytics.get("available")
        else '<p class="empty">study.db はまだありません。</p>'
    )
    fitness_html = (
        f'<div class="grid">{"".join(fitness_cards)}</div>'
        f'<h3>直近のセット</h3>{_table(["日付", "種目", "重量", "レップ", "RPE"], set_rows)}'
        if fitness.get("available", True) and not fitness.get("error")
        else '<p class="empty">fitness.db はまだありません。</p>'
    )
    career_html = (
        f'<div class="grid">{"".join(career_cards)}</div>'
        f'<h3>選考状況</h3>{_table(["状態", "件数"], career_status_rows)}'
        f'<h3>ES期限</h3>{_table(["期限", "企業", "職種", "状態"], career_deadline_rows)}'
        f'<h3>面接</h3>{_table(["日時", "企業", "職種", "回", "形式"], career_interview_rows)}'
        if career.get("available", True) and not career.get("error")
        else '<p class="empty">career.db はまだありません。</p>'
    )
    jobs_html = (
        f'<div class="grid">{"".join(job_cards)}</div>'
        f'<h3>直近のジョブ</h3>{_table(["状態", "科目", "ファイル", "試行", "更新", "エラー"], job_rows)}'
        if jobs.get("available")
        else '<p class="empty">jobs.db はまだありません。</p>'
    )
    db_summary = " / ".join(
        f"{escape(name)} {'あり' if info.get('available') else '未作成'}"
        for name, info in (data.get("databases") or {}).items()
    )

    content = f"""
{error_html}
<div class="dash-hero">
  <div>
    <p class="sub">今日の判断材料をローカルデータから集計しています。</p>
    <div class="metric-inline">
      <span>基準日 <strong>{escape(str(data.get('today')))}</strong></span>
      <span>DB: {db_summary}</span>
    </div>
  </div>
  <span class="pill">RyotaOS v{escape(str(version))}</span>
</div>

<h2>1. 今日のTODO</h2>
<div class="section">
  {todo_note}
  {_table(["科目", "種別", "内容", "期限", "優先度", "状態", "見積(分)"], todo_rows)}
</div>

<h2>2. 学習計画と進捗</h2>
<div class="section">{plan_html}</div>

<h2>3. Study Analytics</h2>
<div class="section">{analytics_html}</div>

<h2>4. Fitness記録</h2>
<div class="section">{fitness_html}</div>

<h2>5. Career選考状況</h2>
<div class="section">{career_html}</div>

<h2>6. 講義処理ジョブ</h2>
<div class="section">{jobs_html}</div>

<h2>7. Watcher稼働状態</h2>
<div class="section">{watcher_html}</div>

<h2>8. RyotaOSバージョン</h2>
<div class="section version-box">
  <div><div class="label muted">アプリケーション</div><div class="value">v{escape(str(version))}</div></div>
  <div class="muted">読み取り専用 / 個人データの外部送信なし</div>
</div>
"""
    content = _onboarding_guide() + content
    return _page("ダッシュボード", "/", content)


def render_study(data: dict) -> str:
    if not data.get("available"):
        return _page("学習", "/study", '<p class="empty">study.db はまだありません。</p>')
    if data.get("error"):
        return _page("学習", "/study", _error_box(f"読み取りエラー: {data['error']}"))
    summary = data.get("summary", {})
    cards = [
        _card("セッション", _num(summary.get("sessions")), "全期間"),
        _card("学習時間", f"{_num(summary.get('minutes'))} 分", "全期間"),
    ]
    sessions = [
        [
            row.get("studied_on"),
            row.get("course"),
            row.get("material"),
            f"{_num(row.get('start_page'))} - {_num(row.get('end_page'))}",
            f"{_num(row.get('minutes'))} 分",
            _short(row.get("notes")),
        ]
        for row in data.get("sessions", [])
    ]
    tasks = [
        [
            row.get("course"),
            row.get("title"),
            row.get("due_on"),
            row.get("priority"),
            row.get("status"),
            _num(row.get("estimated_minutes")),
        ]
        for row in data.get("tasks", [])
    ]
    exams = [
        [
            row.get("exam_on"),
            row.get("course"),
            row.get("title"),
            row.get("exam_range"),
            row.get("location"),
        ]
        for row in data.get("exams", [])
    ]
    plans = [
        [
            row.get("course"),
            row.get("material"),
            f"{_num(row.get('start_page'))} - {_num(row.get('end_page'))}",
            row.get("exam_on"),
            f"{_num(row.get('daily_minutes'))} 分/日",
            row.get("status"),
        ]
        for row in data.get("plans", [])
    ]
    content = f"""
<div class="grid">{''.join(cards)}</div>
<h2>直近の学習セッション</h2>
<div class="section">{_table(["日付", "科目", "教材", "ページ", "時間", "メモ"], sessions)}</div>
<h2>TODO</h2>
<div class="section">{_table(["科目", "内容", "期限", "優先度", "状態", "見積(分)"], tasks)}</div>
<h2>試験</h2>
<div class="section">{_table(["日付", "科目", "名称", "範囲", "場所"], exams)}</div>
<h2>学習計画</h2>
<div class="section">{_table(["科目", "教材", "ページ", "試験日", "目安", "状態"], plans)}</div>
"""
    return _page("学習", "/study", content)


def render_fitness(data: dict) -> str:
    if not data.get("available"):
        return _page("フィットネス", "/fitness", '<p class="empty">fitness.db はまだありません。</p>')
    if data.get("error"):
        return _page("フィットネス", "/fitness", _error_box(f"読み取りエラー: {data['error']}"))
    summary = data.get("summary", {})
    cards = [
        _card("セッション", _num(summary.get("sessions")), "全期間"),
        _card("セット", _num(summary.get("sets")), "全期間"),
        _card("種目", _num(summary.get("exercises")), "登録数"),
    ]
    analytics = data.get("analytics") or {}
    analytics_totals = analytics.get("totals") or {}
    change = analytics_totals.get("volume_change_pct")
    change_label = f"{change:+.1f}%" if change is not None else "-"
    cards.extend(
        [
            _card("28日ボリューム", f"{_num(analytics_totals.get('volume_kg'))} kg", f"前期間比 {change_label}"),
            _card("28日セッション", _num(analytics_totals.get("sessions")), "トレーニング"),
            _card(
                "28日トレーニング日数",
                _num(analytics_totals.get("training_days")),
                f"週あたり {_num(analytics_totals.get('training_days_per_week'))} 日",
            ),
        ]
    )
    highlights = "".join(f"<li>{escape(str(item))}</li>" for item in analytics.get("highlights") or [])
    if highlights:
        highlights = f"<ul>{highlights}</ul>"
    else:
        highlights = '<p class="empty">分析できる記録がまだありません。</p>'
    muscle = [
        [item.get("muscle_group"), _num(item.get("sets")), _num(item.get("volume_kg"))]
        for item in analytics.get("by_muscle") or []
    ]
    records = [
        [
            item.get("exercise"),
            _num(item.get("weight_kg")),
            _num(item.get("reps")),
            _num(item.get("estimated_1rm_kg")),
            item.get("performed_on"),
        ]
        for item in analytics.get("personal_records") or []
    ]
    sets = [
        [
            row.get("performed_on"),
            row.get("exercise"),
            _num(row.get("weight_kg")),
            _num(row.get("reps")),
            _num(row.get("rpe")),
            _num(row.get("set_index")),
        ]
        for row in data.get("sets", [])
    ]
    body = [
        [row.get("measured_on"), _num(row.get("weight_kg")), _num(row.get("body_fat_pct"))]
        for row in data.get("body", [])
    ]
    wellness = [
        [row.get("logged_on"), _num(row.get("sleep_hours")), _num(row.get("fatigue"))]
        for row in data.get("wellness", [])
    ]
    exercises = [
        [row.get("name"), row.get("muscle_group"), row.get("unit")]
        for row in data.get("exercises", [])
    ]
    content = f"""
<div class="grid">{''.join(cards)}</div>
<h2>直近28日の分析</h2>
<div class="section">{highlights}</div>
<div class="section">{_table(["部位", "セット", "ボリューム(kg)"], muscle)}</div>
<h2>推定1RMの最高記録</h2>
<div class="section">{_table(["種目", "重量(kg)", "レップ", "推定1RM(kg)", "日付"], records)}</div>
<h2>直近のセット</h2>
<div class="section">{_table(["日付", "種目", "重量", "レップ", "RPE", "セット"], sets)}</div>
<h2>身体測定</h2>
<div class="section">{_table(["日付", "体重(kg)", "体脂肪率(%)"], body)}</div>
<h2>体調</h2>
<div class="section">{_table(["日付", "睡眠(時間)", "疲労度"], wellness)}</div>
<h2>種目</h2>
<div class="section">{_table(["種目", "部位", "単位"], exercises)}</div>
"""
    return _page("フィットネス", "/fitness", content)


def render_career(data: dict) -> str:
    if not data.get("available"):
        return _page("就活", "/career", '<p class="empty">career.db はまだありません。</p>')
    if data.get("error"):
        return _page("就活", "/career", _error_box(f"読み取りエラー: {data['error']}"))
    deadlines = [
        [row.get("es_deadline"), row.get("company"), row.get("role"), row.get("status")]
        for row in data.get("deadlines", [])
    ]
    interviews = [
        [
            row.get("scheduled_at"),
            row.get("company"),
            row.get("role"),
            row.get("round"),
            row.get("format"),
        ]
        for row in data.get("interviews", [])
    ]
    applications = [
        [
            row.get("company"),
            row.get("role"),
            row.get("status"),
            row.get("applied_on"),
            row.get("es_deadline"),
            _short(row.get("notes")),
        ]
        for row in data.get("applications", [])
    ]
    tasks = [
        [
            row.get("title"),
            row.get("due_on"),
            row.get("priority"),
            row.get("status"),
            _num(row.get("estimated_minutes")),
        ]
        for row in data.get("tasks", [])
    ]
    questions = [
        [
            row.get("company"),
            row.get("role"),
            row.get("kind"),
            _short(row.get("question")),
            row.get("status"),
            _short(row.get("answer")),
        ]
        for row in data.get("questions", [])
    ]
    events = [
        [
            row.get("occurred_on"),
            row.get("company"),
            row.get("role"),
            row.get("status"),
            _short(row.get("note")),
        ]
        for row in data.get("events", [])
    ]
    companies = [
        [row.get("name"), row.get("industry"), row.get("location"), row.get("website")]
        for row in data.get("companies", [])
    ]
    content = f"""
<h2>ES期限</h2>
<div class="section">{_table(["期限", "企業", "職種", "状態"], deadlines)}</div>
<h2>面接（予定）</h2>
<div class="section">{_table(["日時", "企業", "職種", "回", "形式"], interviews)}</div>
<h2>応募</h2>
<div class="section">{_table(["企業", "職種", "状態", "応募日", "ES期限", "メモ"], applications)}</div>
<h2>就活TODO</h2>
<div class="section">{_table(["内容", "期限", "優先度", "状態", "見積(分)"], tasks)}</div>
<h2>質問・逆質問</h2>
<div class="section">{_table(["企業", "職種", "種別", "質問", "状態", "回答"], questions)}</div>
<h2>状態履歴</h2>
<div class="section">{_table(["日付", "企業", "職種", "状態", "メモ"], events)}</div>
<h2>企業</h2>
<div class="section">{_table(["企業", "業界", "所在地", "URL"], companies)}</div>
"""
    return _page("就活", "/career", content)


def _tag_link(tag: str, active: bool = False) -> Html:
    css = "tag active" if active else "tag"
    return Html(
        f'<a class="{css}" href="/knowledge?tag={quote(tag, safe="")}">{escape(tag)}</a>'
    )


def render_knowledge(data: dict) -> str:
    if not data.get("available"):
        return _page("知識", "/knowledge", '<p class="empty">knowledge.db はまだありません。</p>')
    query = data.get("query") or ""
    tag = data.get("tag") or ""
    stats = data.get("stats", {})
    cards = [
        _card("ソース", _num(stats.get("total")), "登録数"),
        _card("文字数", _num(stats.get("chars")), "本文の合計"),
        _card("要約あり", _num(stats.get("summarized")), "自動要約を含む"),
    ]
    tags = data.get("tags", [])
    tag_html = " ".join(
        _tag_link(item["tag"], item["tag"] == tag) + f' <span class="muted">{item["count"]}</span>'
        for item in tags
    ) or '<span class="muted">タグはありません</span>'
    form = f"""
<form class="search" method="get" action="/knowledge">
  <label>検索
    <input type="search" name="q" value="{escape(query, quote=True)}"
           maxlength="200" placeholder="語句（3文字以上は全文検索）">
  </label>
  <label>タグ
    <input type="text" name="tag" value="{escape(tag, quote=True)}" maxlength="100">
  </label>
  <button type="submit">検索</button>
  <a href="/knowledge">クリア</a>
</form>
"""
    rows = [
        [
            Html(
                f'<a href="/knowledge/source?id={quote(str(row.get("id", "")), safe="")}">'
                f'{escape(str(row.get("title", "")))}</a>'
            ),
            row.get("kind"),
            row.get("tags") or "-",
            _short(row.get("summary") or row.get("snippet"), 220),
            row.get("updated_at"),
        ]
        for row in data.get("sources", [])
    ]
    result_note = ""
    if query or tag:
        result_note = f'<p class="sub">検索結果: {len(rows)} 件 / 最大 50 件</p>'
    content = f"""
<div class="grid">{''.join(cards)}</div>
{form}
<h2>タグ</h2>
<div class="tags">{tag_html}</div>
{_error_box(f"読み取りエラー: {data['error']}") if data.get("error") else ""}
<h2>ソース</h2>
{result_note}
<div class="section">{_table(["タイトル", "種別", "タグ", "要約 / 抜粋", "更新"], rows)}</div>
"""
    return _page("知識", "/knowledge", content)


def render_knowledge_detail(source: dict) -> str:
    tags = " ".join(_tag_link(tag) for tag in source.get("tags", [])) or "-"
    url = source.get("source_url")
    if isinstance(url, str) and url.startswith(("http://", "https://")):
        url_html = Html(f'<a href="{escape(url, quote=True)}" rel="noreferrer">{escape(url)}</a>')
    else:
        url_html = _text(url)
    meta = _table(
        ["項目", "内容"],
        [
            ["種別", source.get("kind")],
            ["タグ", Html(tags)],
            ["著者", source.get("author")],
            ["URL", url_html],
            ["パス", source.get("source_path")],
            ["作成", source.get("created_at")],
            ["更新", source.get("updated_at")],
        ],
    )
    summary = source.get("summary")
    summary_html = f'<h2>要約</h2><div class="section">{escape(summary)}</div>' if summary else ""
    content = f"""
<p class="sub"><a href="/knowledge">← 知識一覧へ</a></p>
<div class="section">{meta}</div>
{summary_html}
<h2>本文</h2>
<pre class="content">{escape(source.get("content", ""))}</pre>
"""
    return _page(str(source.get("title", "知識")), "/knowledge", content)


def render_planning(data: dict) -> str:
    if not data.get("available"):
        return _page("計画", "/planning", '<p class="empty">study.db はまだありません。</p>')
    if data.get("error"):
        return _page("計画", "/planning", _error_box(f"読み取りエラー: {data['error']}"))
    capacity = data.get("capacity") or {}
    cards = [
        _card(
            "今日の学習可能時間",
            f"{_num(capacity.get('available_minutes'))} 分",
            capacity.get("note") or "未設定",
        ),
        _card("今日のTODO", len(data.get("tasks_today", [])), "期限切れを含む"),
        _card("今週のTODO", len(data.get("tasks_week", [])), "7日以内"),
        _card("試験", len(data.get("exams", [])), "7日以内"),
    ]
    today_rows = [
        [
            row.get("course"),
            row.get("title"),
            row.get("due_on"),
            row.get("priority"),
            _num(row.get("estimated_minutes")),
            row.get("status"),
        ]
        for row in data.get("tasks_today", [])
    ]
    week_rows = [
        [
            row.get("course"),
            row.get("title"),
            row.get("due_on"),
            row.get("priority"),
            _num(row.get("estimated_minutes")),
            row.get("status"),
        ]
        for row in data.get("tasks_week", [])
    ]
    exams = [
        [row.get("exam_on"), row.get("course"), row.get("title"), row.get("exam_range")]
        for row in data.get("exams", [])
    ]
    plans = [
        [
            row.get("course"),
            row.get("material"),
            f"{_num(row.get('start_page'))} - {_num(row.get('end_page'))}",
            row.get("exam_on"),
            f"{_num(row.get('daily_minutes'))} 分/日",
        ]
        for row in data.get("plans", [])
    ]
    reviews = [
        [row.get("review_date"), row.get("kind"), row.get("period_start"), row.get("period_end")]
        for row in data.get("reviews", [])
    ]
    content = f"""
<div class="grid">{''.join(cards)}</div>
<h2>今日のTODO（期限切れを含む）</h2>
<div class="section">{_table(["科目", "内容", "期限", "優先度", "見積(分)", "状態"], today_rows)}</div>
<h2>今週のTODO</h2>
<div class="section">{_table(["科目", "内容", "期限", "優先度", "見積(分)", "状態"], week_rows)}</div>
<h2>今週の試験</h2>
<div class="section">{_table(["日付", "科目", "名称", "範囲"], exams)}</div>
<h2>進行中の計画</h2>
<div class="section">{_table(["科目", "教材", "ページ", "試験日", "目安"], plans)}</div>
<h2>直近のレビュー</h2>
<div class="section">{_table(["日付", "種別", "開始", "終了"], reviews)}</div>
"""
    return _page("計画", "/planning", content)


AGENT_STATUS_LABELS = {
    "ok": "実行済み",
    "unknown": "意図不明",
    "needs_input": "入力不足",
    "needs_confirmation": "書き込み未実行",
    "error": "エラー",
}
AGENT_STATUS_TONES = {
    "ok": "ok",
    "unknown": "warn",
    "needs_input": "warn",
    "needs_confirmation": "warn",
    "error": "danger",
}


DAILY_KIND_LABELS = {
    "task": "タスク",
    "plan": "計画",
    "review": "復習",
    "exam": "試験",
    "assignment": "課題",
    "interview": "面接",
    "career_deadline": "ES期限",
}


def render_daily(settings: Settings) -> str:
    data = DailyAssistant(settings).build()
    metrics = data.get("metrics") or {}
    cards = [
        _card("優先項目", len(data.get("priority") or []), "期限・重要度で並べ替え"),
        _card("今日の学習", _num(metrics.get("today_items")), f"予定 {_num(metrics.get('planned_minutes'))} 分"),
        _card("課題締切", _num(metrics.get("open_assignments")), "7日以内"),
        _card("試験", _num(metrics.get("upcoming_exams")), "30日以内"),
        _card("面接", _num(metrics.get("upcoming_interviews")), "予定のみ"),
    ]
    improvement = data.get("improvement") or {}
    recommended_focus = improvement.get("recommended_focus_minutes")
    cards.append(
        _card(
            "推奨集中",
            f"{_num(recommended_focus)} 分" if recommended_focus else "-",
            "直近の集中記録の平均" if recommended_focus else "集中記録不足",
        )
    )
    priority_rows = [
        [
            DAILY_KIND_LABELS.get(item.get("kind"), item.get("kind")),
            item.get("title"),
            item.get("due_on") or item.get("date") or "-",
            "期限切れ" if item.get("overdue") else _days_left(None, item.get("days_left")),
            _num(item.get("score")),
        ]
        for item in data.get("priority") or []
    ]
    section_parts = []
    for section in data.get("sections") or []:
        if not section.get("available"):
            section_parts.append(
                f'<div class="section"><div class="split"><strong>{escape(str(section.get("label")))}</strong>'
                f'{_badge("未登録", "warn")}</div>'
                f'<p class="muted">{escape(str(section.get("reason") or "データがありません"))}</p></div>'
            )
            continue
        rows = [
            [
                DAILY_KIND_LABELS.get(item.get("kind"), item.get("kind")),
                item.get("title"),
                item.get("due_on") or item.get("date") or "-",
                _num(item.get("estimated_minutes")),
            ]
            for item in section.get("items") or []
        ]
        section_parts.append(
            f'<h3>{escape(str(section.get("label")))}</h3>'
            f'<div class="section">{_table(["種別", "内容", "期限", "見積(分)"], rows)}</div>'
        )
    recommendations = "".join(
        f"<li>{escape(str(item))}</li>" for item in data.get("recommendations") or []
    )
    warnings = "".join(
        f"<li>{escape(str(item))}</li>" for item in data.get("warnings") or []
    )
    improvement_parts = []
    if improvement.get("available"):
        for suggestion in improvement.get("suggestions") or []:
            evidence = "".join(
                f"<li>{escape(str(line))}</li>" for line in suggestion.get("evidence") or []
            )
            improvement_parts.append(
                f'<div class="section"><div class="split">'
                f'<strong>{escape(str(suggestion.get("title")))}</strong>'
                f'{_badge(str(suggestion.get("priority")), "info")}</div>'
                f'<p class="muted">対象: {escape(", ".join(suggestion.get("domains") or []))}</p>'
                f'<ul class="recommend">{evidence}</ul>'
                f'<p>{escape(str(suggestion.get("action")))}</p></div>'
            )
    gaps = "".join(
        f"<li>{escape(str(gap.get('domain')))}: {escape(str(gap.get('reason')))}</li>"
        for gap in improvement.get("data_gaps") or []
    )
    improvement_list = (
        "".join(improvement_parts)
        if improvement_parts
        else '<div class="section"><p class="empty">提案はありません。</p></div>'
    )
    gaps_html = (
        '<div class="section"><p class="muted">データ不足</p>'
        f'<ul class="recommend">{gaps}</ul></div>'
        if gaps
        else ""
    )
    improvement_html = (
        "<h2>改善提案（実測値の根拠付き）</h2>"
        + improvement_list
        + gaps_html
    )
    recommendations_html = (
        f'<h2>提案</h2><div class="section"><ul class="recommend">{recommendations}</ul></div>'
        if recommendations
        else ""
    )
    warnings_html = (
        f'<h2>注意</h2><div class="section"><ul class="recommend">{warnings}</ul></div>'
        if warnings
        else ""
    )
    daily_query = quote("今日のまとめ", safe="")
    content = f"""
<div class="dash-hero">
  <div>
    <p class="sub">学習・課題・試験・就活などを横断し、今日の優先事項をまとめています。</p>
    <div class="metric-inline">
      <span>基準日 <strong>{escape(str(data.get("date")))}</strong></span>
      <span>未登録の項目は生成せず、そのまま表示します。</span>
    </div>
  </div>
  <a class="pill" href="/assistant?q={daily_query}">アシスタントで聞く</a>
</div>
<div class="grid">{''.join(cards)}</div>
<h2>優先して確認すること</h2>
<div class="section">{_table(["種別", "内容", "期限", "残り", "スコア"], priority_rows)}</div>
{''.join(section_parts)}
{improvement_html}
{recommendations_html}
{warnings_html}
"""
    return _page("今日", "/daily", content)


def render_insights(settings: Settings) -> str:
    data = generate_personal_insights(settings.data_root)
    period = data.get("period") or {}
    domains = data.get("domains") or {}
    ok_count = sum(1 for item in domains.values() if item.get("status") == "ok")
    cards = [
        _card("対象ドメイン", f"{ok_count}/{len(domains)}", "期間内記録あり"),
        _card("改善提案", len(data.get("suggestions") or []), "実測値の根拠付き"),
        _card("データ不足", len(data.get("data_gaps") or []), "推測で補完しない"),
    ]
    domain_rows = []
    for name, item in domains.items():
        status_label = {
            "ok": "分析可能",
            "insufficient": "記録不足",
            "unavailable": "利用不可",
        }.get(item.get("status"), str(item.get("status")))
        evidence = " / ".join(str(line) for line in item.get("evidence") or [])
        if not evidence:
            evidence = " / ".join(str(line) for line in item.get("warnings") or [])
        domain_rows.append([name, status_label, evidence or "-"])
    suggestion_parts = []
    for item in data.get("suggestions") or []:
        evidence_html = "".join(
            f"<li>{escape(str(line))}</li>" for line in item.get("evidence") or []
        )
        suggestion_parts.append(
            f'<div class="section"><div class="split">'
            f'<strong>{escape(str(item.get("title")))}</strong>'
            f'{_badge(str(item.get("priority")), "info")}</div>'
            f'<p class="muted">対象: {escape(", ".join(item.get("domains") or []))}</p>'
            f'<ul class="recommend">{evidence_html}</ul>'
            f'<p>{escape(str(item.get("action")))}</p></div>'
        )
    limitations = "".join(
        f"<li>{escape(str(line))}</li>" for line in data.get("limitations") or []
    )
    suggestions_html = (
        "".join(suggestion_parts)
        if suggestion_parts
        else '<div class="section"><p class="empty">提案はありません。</p></div>'
    )
    content = f"""
<div class="dash-hero">
  <div>
    <p class="sub">学習・集中・筋トレ・就活の実測値を横断し、根拠のある改善提案だけを表示します。</p>
    <div class="metric-inline">
      <span>期間 <strong>{escape(str(period.get("start")))} 〜 {escape(str(period.get("end")))}</strong></span>
      <span>読み取り専用・外部送信なし</span>
    </div>
  </div>
</div>
<div class="grid">{''.join(cards)}</div>
<h2>ドメイン別の実測値</h2>
<div class="section">{_table(["ドメイン", "状態", "根拠"], domain_rows)}</div>
<h2>改善提案</h2>
{suggestions_html}
<h2>分析の制約</h2>
<div class="section"><ul class="recommend">{limitations}</ul></div>
"""
    return _page("改善", "/insights", content)


def render_notifications(settings: Settings) -> str:
    data = NotificationEngine(settings).build()
    counts = data.get("counts") or {}
    severity = counts.get("by_severity") or {}
    cards = [
        _card("通知候補", _num(counts.get("total")), f"{data.get('horizon_days')}日以内"),
        _card("緊急", _num(severity.get("critical")), "期限切れ"),
        _card("高", _num(severity.get("high")), "今日〜3日以内"),
        _card("中", _num(severity.get("medium")), "7日以内"),
    ]
    tones = {"critical": "danger", "high": "warn", "medium": "warn", "low": ""}
    rows = [
        [
            _badge(alert.get("severity_label"), tones.get(alert.get("severity"), "")),
            alert.get("kind_label"),
            alert.get("title"),
            alert.get("due_on"),
            alert.get("reason"),
            alert.get("action"),
        ]
        for alert in data.get("alerts") or []
    ]
    warnings = "".join(
        f"<li>{escape(str(warning))}</li>" for warning in data.get("warnings") or []
    )
    warnings_html = (
        f'<h2>注意</h2><div class="section"><ul class="recommend">{warnings}</ul></div>'
        if warnings
        else ""
    )
    content = f"""
<div class="dash-hero">
  <div>
    <p class="sub">学習・就活の期限、試験、面接を横断し、重大度順に通知候補を並べています。</p>
    <div class="metric-inline">
      <span>基準日 <strong>{escape(str(data.get('date')))}</strong></span>
      <span>読み取り専用・保存なし</span>
    </div>
  </div>
  <a class="pill" href="/daily">今日のまとめ</a>
</div>
<div class="grid">{''.join(cards)}</div>
<h2>通知候補</h2>
<div class="section">{_table(["重大度", "種別", "内容", "期限", "理由", "アクション"], rows)}</div>
{warnings_html}
"""
    return _page("通知", "/notifications", content)


def render_assistant(settings: Settings, query: str) -> str:
    query = query.strip()[:500]
    examples = " ".join(
        f'<a class="tag" href="/assistant?q={quote(example, safe="")}">{escape(example)}</a>'
        for example in EXAMPLES[:8]
    )
    form = f"""
<form class="search" method="get" action="/assistant">
  <label>自然言語の指示
    <input type="search" name="q" value="{escape(query, quote=True)}"
           maxlength="500" autocomplete="off"
           placeholder="例: 今日のTODO / 学習状況 / 筋トレの目安">
  </label>
  <button type="submit">実行</button>
  <a href="/assistant">クリア</a>
</form>
<div class="notice">この画面は読み取り専用です。書き込み操作は実行しません。</div>
<p class="muted">対応例: {examples}</p>
"""
    if not query:
        content = form + """
<h2>できること</h2>
<div class="section">
  <p>既存の Skill を決定論的に選び、ローカルデータだけを読み取って日本語で説明します。</p>
  <ul class="recommend">
    <li>今日・今週の計画、学習状況、学習分析</li>
    <li>個人改善の横断分析、行動パターン、改善提案、実験結果</li>
    <li>筋トレ状況、漸進的負荷の目安、種目一覧</li>
    <li>就活の期限、面接予定、応募・企業一覧</li>
    <li>ローカル知識の検索・一覧・統計</li>
  </ul>
  <p class="muted">書き込み・削除・外部通信・認証は行いません。</p>
</div>
"""
        return _page("アシスタント", "/assistant", content)

    agent = MainAgent(build_registry(), settings)
    result = agent.handle(query, readonly_only=True, log_execution=True)
    plan = result.plan
    status = AGENT_STATUS_LABELS.get(result.status, result.status)
    tone = AGENT_STATUS_TONES.get(result.status, "")
    explanation = explain_result(result)
    errors = "".join(_error_box(error) for error in result.errors)
    questions = "".join(f"<li>{escape(question)}</li>" for question in plan.questions)
    questions_html = (
        f'<h2>確認事項</h2><div class="section"><ul>{questions}</ul></div>'
        if questions
        else ""
    )
    plan_rows = [
        ["意図", plan.intent or "不明"],
        ["Skill", plan.skill or "未選択"],
        ["種別", "読み取り" if plan.read_only else "書き込み（未実行）"],
        ["説明", plan.description or "-"],
        ["確信度", f"{plan.confidence:.1f}"],
    ]
    payload_json = json.dumps(plan.payload, ensure_ascii=False, indent=2)
    output = result.output or {}
    raw_json = json.dumps(output, ensure_ascii=False, indent=2)
    raw_html = (
        f'<details><summary>実行結果の詳細（JSON）</summary>'
        f'<pre class="content">{escape(raw_json)}</pre></details>'
        if output
        else ""
    )
    content = f"""
{form}
<div class="split">
  <h2>実行結果</h2>
  {_badge(status, tone)}
</div>
<p class="sub">入力: {escape(query)}</p>
{errors}
<pre class="content">{escape(explanation)}</pre>
{questions_html}
<h2>実行計画</h2>
<div class="section">
  {_table(["項目", "内容"], plan_rows)}
  <details><summary>Skill に渡した入力</summary><pre class="content">{escape(payload_json)}</pre></details>
</div>
{raw_html}
"""
    return _page("アシスタント", "/assistant", content)


def render_university(settings: Settings) -> str:
    report = load_saved_report(settings)
    mode = "保存済み計画"
    if report is None:
        mode = "ライブ計画（未保存・読み取り専用）"
        try:
            report = build_university_report(settings)
        except UniversityOrganizationError as e:
            content = _error_box(str(e))
            return _page("大学整理", "/university", content)

    plan = report.get("plan", {})
    manifest = report.get("manifest", {})
    duplicates = report.get("duplicates", {})
    manifest_summary = manifest.get("summary", {}) if isinstance(manifest, dict) else {}
    dup_summary = duplicates.get("summary", {}) if isinstance(duplicates, dict) else {}
    counts = plan.get("counts", {}) if isinstance(plan, dict) else {}

    roots = f"""
<div class="section">
  <p>大学ルート: <code>{escape(str(manifest.get("university_root") or plan.get("university_root") or "-"))}</code></p>
  <p>Downloads: <code>{escape(str(manifest.get("downloads_dir") or plan.get("downloads_dir") or "-"))}</code></p>
  <p>旧保存: <code>{escape(str(manifest.get("legacy_root") or plan.get("legacy_root") or "-"))}</code></p>
  <p class="muted">表示: {escape(mode)}</p>
  <p class="muted">生成: {escape(str(plan.get("generated_at") or manifest.get("generated_at") or "-"))}</p>
  <p class="muted">JSON を更新するには <code>python -m ryotaos university scan</code> を実行してください。</p>
</div>
"""
    reclaim = dup_summary.get("potential_reclaim_bytes")
    reclaim_note = (
        f"潜在的削減 {reclaim / (1024 * 1024):.1f} MB"
        if isinstance(reclaim, (int, float)) and not isinstance(reclaim, bool)
        else ""
    )
    cards = (
        '<div class="grid">'
        + _card("移動候補", counts.get("move", 0))
        + _card("要確認", counts.get("review", 0))
        + _card("重複スキップ", counts.get("skip_duplicate", 0))
        + _card("スキャン済みファイル", manifest_summary.get("files", "-"))
        + _card("重複グループ", dup_summary.get("groups", "-"), note=reclaim_note)
        + "</div>"
    )

    actions = plan.get("actions", []) if isinstance(plan, dict) else []
    labels = {"move": "移動", "review": "要確認", "skip_duplicate": "重複スキップ"}
    artifact_labels = {
        "video": "動画",
        "audio": "音声",
        "transcript": "文字起こし",
        "subtitle": "字幕",
    }
    review_labels = {
        "course": "科目",
        "lecture_number": "講義回",
        "part_number": "Part",
        "academic_year": "年度",
        "artifact_type": "資料種類",
        "destination_conflict": "同名衝突",
        "structure": "構造・種別",
    }
    rows = []
    for action in actions[:300]:
        course_name = action.get("course_name")
        course_slug = action.get("course")
        if course_name and course_slug:
            course_text = f"{course_name} ({course_slug})"
        else:
            course_text = course_name or course_slug or "-"
        review_fields = action.get("review_fields") or []
        if action.get("review_required"):
            review_text = (
                "、".join(review_labels.get(str(field), str(field)) for field in review_fields)
                if review_fields
                else "判定理由を確認"
            )
        else:
            review_text = "-"
        rows.append(
            [
                labels.get(action.get("action"), action.get("action") or "-"),
                course_text,
                f"{action.get('source_root', '-')}:{action.get('relative_source', '-')}",
                action.get("original_filename") or "-",
                action.get("proposed_filename") or "-",
                action.get("academic_year") if action.get("academic_year") is not None else "-",
                action.get("lecture_number") if action.get("lecture_number") is not None else "-",
                action.get("part_number") if action.get("part_number") is not None else "-",
                artifact_labels.get(str(action.get("artifact_type")), action.get("artifact_type") or "-"),
                action.get("destination") or "-",
                action.get("reason") or "-",
                review_text,
            ]
        )
    limit_note = (
        f'<p class="muted">先頭 300 件を表示しています（全 {len(actions)} 件）。</p>'
        if len(actions) > 300
        else ""
    )
    table = _table(
        [
            "操作",
            "科目",
            "変更元",
            "元ファイル名",
            "提案ファイル名",
            "年度",
            "講義回",
            "Part",
            "資料種類",
            "保存先",
            "判定理由",
            "要確認項目",
        ],
        rows,
    )
    skipped = manifest_summary.get("skipped_git_repos") or []
    skipped_html = (
        f'<p class="muted">除外したネスト Git: {escape(", ".join(str(x) for x in skipped))}</p>'
        if skipped
        else ""
    )
    content = f"""
<div class="notice">この画面は読み取り専用です。移動計画の表示のみで、ファイルの移動・削除・リネームは
実行しません。</div>
{roots}
{cards}
<h2>移動計画プレビュー</h2>
<div class="section">
{table}
{limit_note}
{skipped_html}
</div>
"""
    return _page("大学整理", "/university", content)


def render_exam(settings: Settings, course: str) -> str:
    course = course.strip()[:100]
    courses = list_courses(settings)
    options = "".join(
        f'<option value="{escape(item["name"], quote=True)}"'
        f'{" selected" if item["name"] == course or item["slug"] == course else ""}>'
        f'{escape(item["name"])}（ノート {item["notes"]} / 過去問 {item["past_exams"]}）</option>'
        for item in courses
    )
    form = f"""
<form class="search" method="get" action="/exam">
  <label>科目
    <select name="course">
      <option value="">選択してください</option>
      {options}
    </select>
  </label>
  <button type="submit">問題を生成</button>
  <a href="/exam">クリア</a>
</form>
<div class="notice">この画面は読み取り専用です。生成結果は保存せず、既存ファイルも変更しません。</div>
"""
    if not courses:
        return _page(
            "試験問題",
            "/exam",
            form
            + (
                '<div class="section"><p class="empty">'
                "科目データがありません。先に講義ノートを作成してください。"
                "</p></div>"
            ),
        )
    if not course:
        rows = [
            [item["name"], item["slug"], item["notes"], item["past_exams"]]
            for item in courses
        ]
        content = form + (
            '<h2>利用できる科目</h2><div class="section">'
            + _table(["科目", "slug", "ノート", "過去問"], rows)
            + "</div>"
        )
        return _page("試験問題", "/exam", content)

    try:
        sources = discover_sources(settings, course)
        notes = [(path.name, read_source(path)) for path in sources["notes"]]
        past = [(path.name, read_source(path)) for path in sources["past_exams"]]
        exam = generate_exam(
            course=sources["course"],
            notes=notes,
            past_exams=past,
            limit=30,
        )
        weakness = weakness_analysis(settings, course=sources["course"], exam=exam)
    except ExamError as e:
        return _page(
            "試験問題",
            "/exam",
            form + _error_box(f"問題を生成できません: {e}"),
        )

    counts = exam.get("counts") or {}
    cards = [
        _card("問題数", _num(counts.get("questions")), "出典付き"),
        _card("過去問", _num((counts.get("by_kind") or {}).get("past_exam")), "Q/A 由来"),
        _card("定義", _num((counts.get("by_kind") or {}).get("definition")), "ノート由来"),
        _card("穴埋め・用語", _num(
            (counts.get("by_kind") or {}).get("cloze", 0)
            + (counts.get("by_kind") or {}).get("term", 0)
        ), "ノート由来"),
    ]
    question_parts = []
    for index, question in enumerate(exam.get("questions") or [], start=1):
        tags = " ".join(
            f'<span class="tag">{escape(str(tag))}</span>'
            for tag in question.get("tags") or []
        )
        question_parts.append(
            f'<div class="section" style="margin-bottom:12px">'
            f'<div class="split"><strong>Q{index}. {escape(str(question.get("question")))}</strong>'
            f'<span class="tag">{escape(str(question.get("kind")))}</span></div>'
            f'<div class="tags" style="margin-top:8px">{tags}</div>'
            f'<details style="margin-top:10px"><summary>解答・解説</summary>'
            f'<p><strong>解答:</strong> {escape(str(question.get("answer")))}</p>'
            f'<p><strong>解説:</strong> {escape(str(question.get("explanation")))}</p>'
            f'<p class="muted">出典: {escape(str(question.get("source")))}</p>'
            f'</details></div>'
        )
    items = "".join(
        f'<li>[{escape(str(item.get("severity")))}] '
        f'{escape(str(item.get("area")))}: {escape(str(item.get("reason")))}</li>'
        for item in (weakness or {}).get("items") or []
    ) or "<li>記録ベースの弱点候補はありません。</li>"
    warnings = "".join(
        f'<li>{escape(str(warning))}</li>'
        for warning in (exam.get("warnings") or []) + ((weakness or {}).get("warnings") or [])
    )
    warnings_html = (
        f'<h2>警告</h2><div class="section"><ul class="recommend">{warnings}</ul></div>'
        if warnings
        else ""
    )
    content = (
        form
        + f'<div class="grid">{"".join(cards)}</div>'
        + "<h2>問題</h2>"
        + ("".join(question_parts) or '<div class="section"><p class="empty">問題がありません。</p></div>')
        + f'<h2>弱点候補</h2><div class="section"><ul class="recommend">{items}</ul></div>'
        + warnings_html
    )
    return _page("試験問題", "/exam", content)


def _render_multi_agent_review(
    review_task: str, latest_tests: list[dict], pending_count: int
) -> str:
    form = f"""
<form class="search" method="get" action="/control">
  <label>設計レビューするタスク
    <input type="search" name="task" value="{escape(review_task, quote=True)}"
           maxlength="500" autocomplete="off"
           placeholder="例: ReactとFastAPIでTODO管理アプリを作って">
  </label>
  <button type="submit">レビューを表示</button>
  <a href="/control">クリア</a>
</form>
"""
    header = f"<h2>Multi-Agent 設計レビュー</h2>{form}"
    if not review_task:
        return header + (
            '<p class="empty">タスクを入力すると、8役職の意見・懸念・代替案・'
            "意見の相違・最終判断を表示します（決定論的レビュー・読み取り専用）。</p>"
        )
    try:
        review = build_design_review(review_task).to_dict()
    except DesignError as exc:
        return header + _error_box(f"設計レビューを生成できません: {exc}")

    opinions = review.get("opinions") or []
    disagreements = review.get("disagreements") or []
    verification = review.get("verification") or {}
    latest_outcome = latest_tests[-1].get("outcome") if latest_tests else None
    cards = [
        _card("最終判断", review.get("decision_label") or review.get("decision")),
        _card(
            "承認要不要",
            "必要" if review.get("requires_user_approval") else "不要",
            f"承認待ち {pending_count} 件 / Approval Center",
        ),
        _card(
            "独立検証",
            "はい" if verification.get("independent_verification") else "いいえ",
            "同一実行の8役職意見",
        ),
        _card(
            "テスト結果",
            latest_outcome or "-",
            "Local Coding Agent 最新実行",
        ),
    ]
    disagreement_rows = [
        [
            item.get("topic"),
            " / ".join(
                f"{position.get('label')}: {', '.join(position.get('role_names') or [])}"
                for position in item.get("positions") or []
            ),
            item.get("summary"),
            "必要" if item.get("requires_user_approval") else "不要",
        ]
        for item in disagreements
    ]
    opinion_rows = [
        [
            item.get("role_name"),
            item.get("evaluation"),
            item.get("recommendation"),
            item.get("risk"),
            item.get("confidence"),
            "必要" if item.get("requires_user_approval") else "不要",
            item.get("rationale"),
            " / ".join(item.get("concerns") or []),
            " / ".join(item.get("alternatives") or []),
        ]
        for item in opinions
    ]
    test_rows = [
        [item.get("command"), item.get("outcome"), item.get("returncode")]
        for item in latest_tests
    ]
    note = verification.get("note") or "8役職の意見は独立検証ではありません。"
    return (
        header
        + f'<div class="grid">{"".join(cards)}</div>'
        + f'<p class="muted">{escape(note)}</p>'
        + "<h3>意見の相違</h3>"
        + '<div class="section">'
        + _table(["観点", "役職別の立場", "要約", "承認"], disagreement_rows)
        + "</div>"
        + "<h3>各エージェントの意見</h3>"
        + '<div class="section">'
        + _table(
            [
                "エージェント",
                "評価",
                "推奨",
                "リスク",
                "確信度",
                "承認",
                "根拠",
                "懸念",
                "代替案",
            ],
            opinion_rows,
        )
        + "</div>"
        + "<h3>テスト結果（Local Coding Agent 最新実行）</h3>"
        + '<div class="section">'
        + _table(["コマンド", "結果", "終了コード"], test_rows)
        + "</div>"
        + f'<p class="muted">承認待ち {pending_count} 件。承認が必要な場合は '
        + '<a href="/write">Approval Center</a> で詳細を確認してください。</p>'
    )


def render_control(settings: Settings, review_task: str = "") -> str:
    data = control_center(settings)
    review_task = (review_task or "").strip()[:500]
    approvals = data.get("approvals") or {}
    jobs = data.get("jobs") or {}
    tools = data.get("tool_calling") or {}
    models = data.get("model_usage") or []
    benchmark_latest = data.get("benchmark_latest") or {}
    benchmark_reports = data.get("benchmark_reports") or []
    review_comparisons = data.get("review_comparisons") or []
    review_latest = data.get("review_comparison_latest") or {}
    agent_tones = {"要確認": "danger", "最近実行": "ok", "実行中": "ok", "待機中": ""}
    tool_rate = tools.get("success_rate")
    cards = [
        _card("承認待ち", _num(len(approvals.get("pending") or [])), "Approval Center / dry-run"),
        _card("実行中ジョブ", _num(jobs.get("active")), "講義パイプライン"),
        _card("要対応", _num(jobs.get("attention")), "FAILED / NEEDS_REVIEW"),
        _card("エラー", _num(len(data.get("errors") or [])), "Agent / Job / Approval"),
        _card(
            "Tool Calling 成功率",
            f"{tool_rate:.1%}" if tool_rate is not None else "-",
            f"{tools.get('ok', 0)}/{tools.get('total', 0)} 回",
        ),
        _card("使用モデル", _num(len(models)), "ローカル Ollama 実行ログ"),
    ]
    agent_rows = [
        [
            agent.get("name"),
            agent.get("role"),
            _badge(agent.get("state"), agent_tones.get(agent.get("state"), "warn")),
            agent.get("last_run"),
            agent.get("last_skill"),
            agent.get("detail"),
        ]
        for agent in data.get("agents") or []
    ]
    running_rows = [
        [
            job.get("id"),
            job.get("status"),
            job.get("course_id"),
            job.get("source_name"),
            job.get("updated_at"),
            job.get("attempts"),
        ]
        for job in data.get("running_jobs") or []
    ]
    pending_rows = [
        [
            item.get("id"),
            item.get("kind"),
            item.get("risk"),
            "はい" if item.get("autonomous") else "いいえ",
            item.get("status"),
            item.get("created_at"),
            item.get("expires_at"),
        ]
        for item in approvals.get("pending") or []
    ]
    autonomous_tasks = data.get("autonomous_tasks") or []
    current_tasks = data.get("current_tasks") or []
    reviews = data.get("reviews") or []
    autonomous_note = (
        f"{len(current_tasks)} 件が実行中・承認待ち"
        if current_tasks
        else "実行中・承認待ちの自律開発タスクはありません"
    )
    current_task_rows = [
        [
            item.get("report_id"),
            item.get("task"),
            _badge(item.get("status")),
            item.get("stage"),
            item.get("branch"),
            item.get("approval_status") or "-",
        ]
        for item in current_tasks
    ]
    autonomous_rows = [
        [
            item.get("timestamp"),
            item.get("report_id"),
            _badge(item.get("status")),
            item.get("stage"),
            item.get("branch"),
            item.get("model"),
            "{ok} {passed}pass/{failed}fail/{errors}err".format(
                ok="OK" if (item.get("tests") or {}).get("ok") else "NG",
                passed=(item.get("tests") or {}).get("passed", 0),
                failed=(item.get("tests") or {}).get("failed", 0),
                errors=(item.get("tests") or {}).get("errors", 0),
            ),
            item.get("review_decision") or "-",
            "修正 {fixes} / 重複 {dups}".format(
                fixes=(item.get("retries") or {}).get("fixes", 0),
                dups=(item.get("retries") or {}).get("duplicate_calls", 0),
            ),
            f"{(item.get('timings') or {}).get('total_ms', 0)}ms",
            (item.get("tokens") or {}).get("total", 0),
            item.get("approval_id") or "-",
        ]
        for item in autonomous_tasks
    ]
    review_rows = [
        [
            item.get("report_id"),
            item.get("task"),
            item.get("design_decision") or "-",
            "必要" if item.get("design_requires_approval") else "不要",
            "{count}件 {topics}".format(
                count=item.get("design_disagreements", 0),
                topics=" / ".join(
                    str(disagreement.get("topic") or "")
                    for disagreement in (item.get("design_disagreement_items") or [])[:2]
                ),
            ).strip(),
            item.get("review_decision") or "-",
            "必要" if item.get("review_requires_approval") else "不要",
            item.get("review_findings", 0),
            item.get("security_findings", 0),
            "はい" if item.get("merge_allowed") else "いいえ",
            item.get("approval_status") or "-",
        ]
        for item in reviews
    ]
    history_rows = [
        [
            item.get("timestamp"),
            item.get("skill"),
            item.get("status"),
            "読み取り" if item.get("read_only") else "書き込み",
            item.get("duration_ms"),
            item.get("message"),
        ]
        for item in data.get("history") or []
    ]
    coding_history_rows = [
        [
            item.get("timestamp"),
            item.get("status"),
            item.get("model"),
            item.get("duration_ms"),
            item.get("message"),
        ]
        for item in data.get("coding_history") or []
    ]
    execution_traces = data.get("execution_traces") or []
    execution_trace_models = data.get("execution_trace_models") or []
    execution_trace_meta = data.get("execution_trace_meta") or {}
    reliability = data.get("reliability") or {}
    reliability_report = reliability.get("report") or {}
    reliability_metrics = reliability_report.get("metrics") or {}
    reliability_models = reliability_report.get("models") or []
    reliability_patterns = reliability.get("patterns") or []
    improvement_candidates = reliability.get("improvement_candidates") or []
    improvement_results = reliability.get("improvement_results") or []
    latest_trace = execution_traces[0] if execution_traces else {}
    trace_status_tones = {
        "completed": "ok",
        "incomplete": "danger",
        "error": "danger",
        "in_progress": "warn",
        "unknown": "",
    }
    trace_event_tones = {
        TASK_COMPLETED: "ok",
        TASK_FAILED: "danger",
        STEP_LIMIT_REACHED: "danger",
        AUTO_FIX_ATTEMPTED: "warn",
    }
    trace_cards = [
        _card(
            "実行トレース",
            _num(len(execution_traces)),
            f"イベント {execution_trace_meta.get('event_count', 0)} / "
            f"破損スキップ {execution_trace_meta.get('skipped', 0)}",
        ),
        _card(
            "最新トレース",
            str(latest_trace.get("status") or "-"),
            f"trace {latest_trace.get('trace_id') or '-'} / "
            f"{latest_trace.get('model') or '-'} / "
            f"{_ms_text(latest_trace.get('duration_ms'))}",
        ),
        _card(
            "トレース対象モデル",
            _num(len(execution_trace_models)),
            "ローカル Ollama 実行",
        ),
        _card(
            "Security違反（トレース）",
            _num(sum(int(item.get("security_violations") or 0) for item in execution_traces)),
            "ツール実行時の検出数",
        ),
    ]
    reliability_cards = [
        _card(
            "タスク成功率（30日）",
            _rate_text(reliability_metrics.get("task_success_rate")),
            f"成功 {reliability_metrics.get('tasks_succeeded', 0)} / "
            f"失敗 {reliability_metrics.get('tasks_failed', 0)}",
        ),
        _card(
            "タスク失敗率（30日）",
            _rate_text(reliability_metrics.get("task_failure_rate")),
            f"終了実行 {reliability_report.get('ended_traces', 0)} 件",
        ),
        _card(
            "Tool成功率（30日）",
            _rate_text(reliability_metrics.get("tool_success_rate")),
            f"未登録Tool率 {_rate_text(reliability_metrics.get('unknown_tool_rate'))}",
        ),
        _card(
            "失敗パターン",
            _num(len(reliability_patterns)),
            f"発生 {reliability.get('pattern_meta', {}).get('total_occurrences', 0)} 件",
        ),
        _card(
            "改善Issue候補",
            _num(len(improvement_candidates)),
            "下書きのみ・GitHub自動作成無効",
        ),
    ]
    reliability_model_rows = [
        [
            item.get("model"),
            item.get("ended_traces", 0),
            item.get("failures", 0),
            _rate_text(item.get("task_success_rate")),
            _rate_text(item.get("tool_success_rate")),
            _ms_text(item.get("avg_duration_ms")),
            item.get("avg_tokens"),
        ]
        for item in reliability_models
    ]
    reliability_category_rows = [
        [category, count]
        for category, count in (reliability_metrics.get("error_categories") or {}).items()
    ]
    reliability_pattern_rows = [
        [
            item.get("title"),
            item.get("id"),
            item.get("severity"),
            item.get("count"),
            len(item.get("trace_ids") or []),
            item.get("description"),
        ]
        for item in reliability_patterns
    ]
    improvement_candidate_rows = [
        [
            item.get("priority"),
            item.get("title"),
            item.get("occurrence_count"),
            ", ".join(str(value) for value in (item.get("trace_ids") or [])[:3]) or "-",
            " / ".join(str(value) for value in (item.get("acceptance_criteria") or [])[:2]),
            "重複: " + str(item.get("duplicate_of"))
            if item.get("is_duplicate")
            else "新規候補",
        ]
        for item in improvement_candidates
    ]
    improvement_result_rows = [
        [
            item.get("generated_at"),
            item.get("improvement_id"),
            item.get("effect") or "unknown",
            "一致" if item.get("conditions_match") else "不一致/未確認",
            item.get("benchmark_version") or "-",
            item.get("summary") or "-",
        ]
        for item in improvement_results
    ]
    execution_trace_rows = [
        [
            trace.get("trace_id"),
            trace.get("started_at"),
            _badge(
                trace.get("status"),
                trace_status_tones.get(str(trace.get("status")), ""),
            ),
            trace.get("model"),
            trace.get("task_type"),
            _ms_text(trace.get("duration_ms")),
            f"{trace.get('steps', 0)}/{trace.get('max_steps', 0)}",
            f"{trace.get('tool_calls', 0)} (失敗 {trace.get('tool_failures', 0)})",
            trace.get("files_changed_count", 0),
            f"{trace.get('tests_passed', 0)}pass/{trace.get('tests_failed', 0)}fail",
            trace.get("fix_attempts", 0),
            trace.get("security_violations", 0),
            f"{int(trace.get('tokens_in') or 0) + int(trace.get('tokens_out') or 0):,}",
            " / ".join(
                part
                for part in (
                    str(trace.get("failure_category") or ""),
                    ", ".join(str(code) for code in trace.get("error_codes") or []),
                )
                if part
            )
            or "-",
        ]
        for trace in execution_traces
    ]
    trace_timeline_rows = [
        [
            event.get("timestamp"),
            _badge(
                event.get("event"),
                trace_event_tones.get(str(event.get("event")), ""),
            ),
            _trace_event_detail(event),
        ]
        for event in latest_trace.get("events") or []
    ]
    execution_trace_model_rows = [
        [
            item.get("model"),
            item.get("runs"),
            item.get("failures"),
            _ms_text(item.get("avg_duration_ms")),
            item.get("tokens_in", 0),
            item.get("tokens_out", 0),
            int(item.get("tokens_in") or 0) + int(item.get("tokens_out") or 0),
            _ms_text(item.get("inference_ms")),
            item.get("llm_calls", 0),
            item.get("security_violations", 0),
        ]
        for item in execution_trace_models
    ]
    agent_analytics_rows = [
        [
            item.get("agent"),
            item.get("runs"),
            item.get("successes"),
            item.get("errors"),
            item.get("avg_ms"),
            item.get("p95_ms"),
            item.get("last_run"),
            item.get("last_status"),
            item.get("last_model"),
        ]
        for item in data.get("agent_analytics") or []
    ]
    skill_rows = [
        [
            item.get("skill"),
            item.get("calls"),
            item.get("errors"),
            item.get("avg_ms"),
            item.get("last_run"),
            item.get("last_status"),
        ]
        for item in data.get("skill_history") or []
    ]
    category_rows = [
        [
            item.get("category"),
            item.get("count"),
            "; ".join(
                str(example.get("message") or "")
                for example in (item.get("examples") or [])[:2]
            ),
        ]
        for item in data.get("error_categories") or []
    ]
    tool_rows = [
        [
            item.get("tool"),
            item.get("calls"),
            item.get("ok"),
            item.get("failed"),
            f"{item.get('success_rate', 0):.1%}",
            item.get("avg_ms"),
        ]
        for item in tools.get("by_tool") or []
    ]
    model_rows = [
        [
            item.get("model"),
            item.get("runs"),
            item.get("errors"),
            item.get("avg_ms"),
            item.get("inference_ms"),
            item.get("tokens_in", 0),
            item.get("tokens_out", 0),
            item.get("tokens_total", 0),
            item.get("last_run"),
            item.get("last_status"),
        ]
        for item in models
    ]
    error_rows = [
        [
            item.get("source"),
            item.get("timestamp") or item.get("updated_at") or item.get("finished_at"),
            item.get("skill") or item.get("kind") or item.get("status"),
            item.get("message") or item.get("error"),
        ]
        for item in data.get("errors") or []
    ]
    benchmark_summary = benchmark_latest or {}
    benchmark_token_usage = benchmark_summary.get("token_usage") or {}
    benchmark_version = benchmark_summary.get("benchmark_version") or "1"
    benchmark_profile = benchmark_summary.get("tool_prompt_profile") or "standard"
    benchmark_cards = [
        _card(
            "Benchmark タスク成功率",
            _rate_text(benchmark_summary.get("task_success_rate"))
            if benchmark_latest
            else "-",
            (
                f"v{benchmark_version} / {benchmark_summary.get('model') or '-'} / "
                f"{benchmark_summary.get('tasks_succeeded', 0)}"
                f"/{benchmark_summary.get('cases_total', 0)} 課題"
                if benchmark_latest
                else "ベンチマーク未実行"
            ),
        ),
        _card(
            "テスト成功率",
            _rate_text(benchmark_summary.get("test_success_rate"))
            if benchmark_latest
            else "-",
            (
                f"{benchmark_summary.get('tests_passed', 0)} pass / "
                f"{benchmark_summary.get('tests_failed', 0)} fail / "
                f"{benchmark_summary.get('tests_errors', 0)} err"
                if benchmark_latest
                else "code benchmark 実行後に表示"
            ),
        ),
        _card(
            "Tool Calling 成功率",
            _rate_text(benchmark_summary.get("tool_calling_success_rate"))
            if benchmark_latest
            else "-",
            (
                f"{benchmark_summary.get('tool_calls_succeeded', 0)}/"
                f"{benchmark_summary.get('tool_calls_total', 0)} 成功 / "
                f"失敗 {benchmark_summary.get('tool_calls_failed', 0)} / "
                f"profile {benchmark_profile}"
                if benchmark_latest
                else "-"
            ),
        ),
        _card(
            "Auto-fix 成功/試行",
            (
                f"{benchmark_summary.get('auto_fix_cases_succeeded', 0)}"
                f"/{benchmark_summary.get('auto_fix_cases_attempted', 0)}"
                if benchmark_latest
                else "-"
            ),
            (
                f"修正回数 {benchmark_summary.get('total_fix_attempts', 0)} / "
                f"未修正 {benchmark_summary.get('auto_fix_cases_failed', 0)} / "
                f"同一修正拒否 {benchmark_summary.get('repeated_fix_calls', 0)}"
                if benchmark_latest
                else "-"
            ),
        ),
        _card(
            "Security違反",
            str(benchmark_summary.get("security_violations", 0))
            if benchmark_latest
            else "-",
            (
                f"未登録Tool {benchmark_summary.get('unknown_tool_calls', 0)} / "
                f"不正Tool呼び出し {benchmark_summary.get('invalid_tool_calls', 0)}"
                if benchmark_latest
                else "-"
            ),
        ),
        _card(
            "トークン合計",
            f"{int(benchmark_summary.get('total_tokens', 0)):,}"
            if benchmark_latest
            else "-",
            (
                f"入力 {int(benchmark_token_usage.get('input', 0)):,} / "
                f"出力 {int(benchmark_token_usage.get('output', 0)):,}"
                if benchmark_latest
                else "-"
            ),
        ),
        _card(
            "平均実行時間",
            _ms_text(benchmark_summary.get("average_execution_time_ms"))
            if benchmark_latest
            else "-",
            (
                f"推論平均 {_ms_text(benchmark_summary.get('average_inference_time_ms'))}"
                if benchmark_latest
                else "code benchmark 実行後に表示"
            ),
        ),
        _card(
            "モデルメモリピーク",
            _mb_text(benchmark_summary.get("model_memory_peak_mb"))
            if benchmark_summary.get("model_memory_peak_mb") is not None
            else "-",
            (
                f"プロセスRSS {_mb_text(benchmark_summary.get('memory_peak_mb'))} / "
                f"VRAM {_mb_text(benchmark_summary.get('model_memory_vram_peak_mb'))}"
                if benchmark_latest
                else "-"
            ),
        ),
    ]
    benchmark_report_rows = [
        [
            item.get("generated_at"),
            f"v{item.get('benchmark_version') or '1'}",
            item.get("tool_prompt_profile") or "standard",
            item.get("model"),
            item.get("prefix"),
            f"{item.get('tasks_succeeded', 0)}/{item.get('cases_total', 0)} "
            f"({_rate_text(item.get('task_success_rate'))})",
            _rate_text(item.get("test_success_rate")),
            _ms_text(item.get("average_execution_time_ms")),
            _ms_text(item.get("average_inference_time_ms")),
            item.get("total_fix_attempts"),
            item.get("repeated_fix_calls", 0),
            f"{item.get('auto_fix_cases_succeeded', 0)}/"
            f"{item.get('auto_fix_cases_attempted', 0)}"
            f" (失敗 {item.get('auto_fix_cases_failed', 0)})",
            _rate_text(item.get("tool_calling_success_rate")),
            f"{item.get('tool_calls_succeeded', 0)}/"
            f"{item.get('tool_calls_total', 0)}",
            item.get("unknown_tool_calls", 0),
            item.get("invalid_tool_calls", 0),
            item.get("security_violations", 0),
            f"{int(item.get('total_tokens', 0)):,}",
            _mb_text(item.get("memory_peak_mb")),
            _mb_text(item.get("model_memory_peak_mb")),
            _mb_text(item.get("model_memory_vram_peak_mb")),
            " / ".join(
                f"{category}:{count}"
                for category, count in sorted(
                    (item.get("failure_categories") or {}).items(),
                    key=lambda pair: (-int(pair[1] or 0), str(pair[0])),
                )
            )
            or "なし",
        ]
        for item in benchmark_reports
    ]
    benchmark_case_rows = [
        [
            item.get("model"),
            f"v{item.get('benchmark_version') or '1'}",
            item.get("tool_prompt_profile") or "standard",
            item.get("id"),
            item.get("title"),
            item.get("category"),
            "OK" if item.get("task_success") else "NG",
            _ms_text(item.get("execution_time_ms")),
            _ms_text(item.get("inference_time_ms")),
            item.get("fix_attempts"),
            item.get("repeated_fix_calls", 0),
            _mb_text(item.get("memory_usage_mb")),
            _mb_text(item.get("model_memory_usage_mb")),
            item.get("failure_category"),
            _rate_text(item.get("tool_calling_success_rate")),
            f"{item.get('tool_calls_succeeded', 0)}/"
            f"{item.get('tool_calls_total', 0)}"
            f" (失敗 {item.get('tool_calls_failed', 0)})",
            item.get("unknown_tool_calls", 0),
            item.get("invalid_tool_calls", 0),
            item.get("security_violations", 0),
            f"{int(item.get('tokens_total', 0)):,}",
            f"{item.get('tests_passed', 0)}pass/"
            f"{item.get('tests_failed', 0)}fail/"
            f"{item.get('tests_errors', 0)}err",
        ]
        for item in benchmark_summary.get("cases") or []
    ]
    benchmark_failure_rows = [
        [category, count]
        for category, count in sorted(
            (benchmark_summary.get("failure_categories") or {}).items(),
            key=lambda pair: (-int(pair[1] or 0), str(pair[0])),
        )
    ]
    review_history_rows = [
        [
            item.get("generated_at"),
            item.get("model"),
            item.get("task"),
            f"{(item.get('arms') or {}).get('A', {}).get('test_success_rate', 0):.1%}"
            " → "
            f"{(item.get('arms') or {}).get('B', {}).get('test_success_rate', 0):.1%}",
            f"{(item.get('arms') or {}).get('A', {}).get('bugs_found', 0)} → "
            f"{(item.get('arms') or {}).get('B', {}).get('bugs_found', 0)}",
            f"{(item.get('arms') or {}).get('A', {}).get('security_findings', 0)} → "
            f"{(item.get('arms') or {}).get('B', {}).get('security_findings', 0)}",
            f"{_ms_text((item.get('arms') or {}).get('A', {}).get('implementation_time_ms'))}"
            " → "
            f"{_ms_text((item.get('arms') or {}).get('B', {}).get('implementation_time_ms'))}",
            f"{(item.get('arms') or {}).get('A', {}).get('token_total', 0)} → "
            f"{(item.get('arms') or {}).get('B', {}).get('token_total', 0)}",
            f"{(item.get('arms') or {}).get('A', {}).get('fixes', 0)} → "
            f"{(item.get('arms') or {}).get('B', {}).get('fixes', 0)}",
            (item.get("arms") or {}).get("B", {}).get("review_findings", 0),
        ]
        for item in review_comparisons
    ]
    review_arms = review_latest.get("arms") or {}
    arm_a = review_arms.get("A") or {}
    arm_b = review_arms.get("B") or {}

    def _delta_text(key: str, rate: bool = False) -> str:
        if key not in arm_a or key not in arm_b:
            return "-"
        left = arm_a.get(key) or 0
        right = arm_b.get(key) or 0
        diff = right - left
        if rate:
            return f"{diff:+.1%}"
        return f"{diff:+.0f}"

    def _ab_value(arm: dict, key: str, kind: str = "number") -> str:
        if not arm:
            return "-"
        value = arm.get(key)
        if kind == "rate":
            return _rate_text(value)
        if kind == "ms":
            return _ms_text(value)
        return str(value if value is not None else "-")

    review_metric_rows = [
        [
            "テスト成功率",
            _ab_value(arm_a, "test_success_rate", "rate"),
            _ab_value(arm_b, "test_success_rate", "rate"),
            _delta_text("test_success_rate", rate=True) if review_latest else "-",
        ],
        [
            "発見バグ数",
            _ab_value(arm_a, "bugs_found"),
            _ab_value(arm_b, "bugs_found"),
            _delta_text("bugs_found") if review_latest else "-",
        ],
        [
            "Security指摘",
            _ab_value(arm_a, "security_findings"),
            _ab_value(arm_b, "security_findings"),
            _delta_text("security_findings") if review_latest else "-",
        ],
        [
            "実装時間",
            _ab_value(arm_a, "implementation_time_ms", "ms"),
            _ab_value(arm_b, "implementation_time_ms", "ms"),
            _delta_text("implementation_time_ms") if review_latest else "-",
        ],
        [
            "推論時間",
            _ab_value(arm_a, "inference_time_ms", "ms"),
            _ab_value(arm_b, "inference_time_ms", "ms"),
            _delta_text("inference_time_ms") if review_latest else "-",
        ],
        [
            "トークン合計",
            _ab_value(arm_a, "token_total"),
            _ab_value(arm_b, "token_total"),
            _delta_text("token_total") if review_latest else "-",
        ],
        [
            "修正回数",
            _ab_value(arm_a, "fixes"),
            _ab_value(arm_b, "fixes"),
            _delta_text("fixes") if review_latest else "-",
        ],
    ]
    latest_coding = (data.get("coding_history") or [{}])[0]
    latest_tests = latest_coding.get("tests") or []
    review_html = _render_multi_agent_review(
        review_task,
        latest_tests,
        len(approvals.get("pending") or []),
    )
    content = f"""
<div class="dash-hero">
  <div>
    <p class="sub">Agent とジョブの状態、承認待ち、実行履歴、エラーを横断して表示します。</p>
    <div class="metric-inline">
      <span>生成 {escape(str(data.get('generated_at')))}</span>
      <span>読み取り専用・停止/再開は承認フロー経由</span>
    </div>
  </div>
  <a class="pill" href="/notifications">通知</a>
</div>
<div class="grid">{''.join(cards)}</div>
<h2>Agent Performance Dashboard（Benchmark実測）</h2>
<p class="muted">ローカルOllamaの実測Benchmark結果（読み取り専用）。Benchmark版・Toolプロンプト別に表示します。</p>
<div class="grid">{"".join(benchmark_cards)}</div>
<h3>Benchmarkレポート</h3>
<div class="section">{_table(
  [
    "日時",
    "Benchmark版",
    "Toolプロンプト",
    "モデル",
    "プレフィックス",
    "タスク成功",
    "テスト成功率",
    "平均実行",
    "平均推論",
    "修正回数",
    "同一修正拒否",
    "Auto-fix成功/試行",
    "Tool成功率",
    "Tool成功/合計",
    "未登録Tool",
    "不正Tool",
    "Security違反",
    "トークン",
    "プロセスRSS",
    "モデルメモリ",
    "VRAM",
    "失敗分類",
  ],
  benchmark_report_rows,
)}</div>
<h3>モデル・タスク別結果（最新レポート）</h3>
<div class="section">{_table(
  [
    "モデル",
    "Benchmark版",
    "Toolプロンプト",
    "課題ID",
    "課題",
    "カテゴリ",
    "成功",
    "実行時間",
    "推論時間",
    "修正回数",
    "同一修正拒否",
    "プロセスRSS",
    "モデルメモリ",
    "失敗分類",
    "Tool成功率",
    "Tool成功/失敗",
    "未登録Tool",
    "不正Tool",
    "Security違反",
    "トークン",
    "テスト",
  ],
  benchmark_case_rows,
)}</div>
<h3>失敗分類（最新レポート）</h3>
<div class="section">{_table(["分類", "件数"], benchmark_failure_rows)}</div>
<h2>Multi-Agent Review あり/なし比較（A/B評価）</h2>
<p class="muted">A=Coding Agent単独、B=Multi-Agent Reviewあり。既存のA/B評価レポートを比較します。</p>
<h3>最新A/Bの指標比較</h3>
<div class="section">{_table(
  ["指標", "A: Reviewなし", "B: Reviewあり", "差分 (B-A)"],
  review_metric_rows,
)}</div>
<h3>A/B評価レポート履歴</h3>
<div class="section">{_table(
  [
    "日時",
    "モデル",
    "タスク",
    "テスト成功率 A→B",
    "発見バグ A→B",
    "Security A→B",
    "実装時間 A→B",
    "トークン A→B",
    "修正 A→B",
    "B Review指摘",
  ],
  review_history_rows,
)}</div>
<h2>実行中の自律開発タスク</h2>
<p class="muted">{escape(autonomous_note)}</p>
<div class="section">{_table(
  ["レポート", "タスク", "状態", "工程", "ブランチ", "承認"],
  current_task_rows,
)}</div>
<h2>自律開発タスク（テスト・タイミング・再試行）</h2>
<div class="section">{_table(
  [
    "日時",
    "レポート",
    "状態",
    "工程",
    "ブランチ",
    "モデル",
    "テスト",
    "コードレビュー",
    "再試行",
    "時間",
    "トークン",
    "承認ID",
  ],
  autonomous_rows,
)}</div>
<h2>レビュー・意見の相違・Security</h2>
<div class="section">{_table(
  [
    "レポート",
    "タスク",
    "設計判定",
    "設計承認",
    "意見の相違",
    "コードレビュー",
    "コード承認",
    "指摘",
    "Security",
    "merge許可",
    "承認状態",
  ],
  review_rows,
)}</div>
{review_html}
<h2>Agent 状態</h2>
<div class="section">{_table(["Agent", "役割", "状態", "最終実行", "Skill", "詳細"], agent_rows)}</div>
<h2>実行中のジョブ</h2>
<div class="section">{_table(["ID", "状態", "科目", "ファイル", "更新", "試行"], running_rows)}</div>
<h2>承認待ち操作（high リスク・自律開発の承認を含む）</h2>
<div class="section">{_table(
  ["ID", "操作", "リスク", "自律開発", "状態", "作成", "期限"],
  pending_rows,
)}</div>
<p class="muted">詳細・承認・監査は承認フローのログイン後に
<a href="/write">Approval Center</a> と <a href="/write/audit">Audit Dashboard</a> で確認できます。</p>
<h2>Agent 実行分析</h2>
<div class="section">{_table(
  ["Agent", "実行", "成功", "エラー", "平均(ms)", "p95(ms)", "最終実行", "最終状態", "モデル"],
  agent_analytics_rows,
)}</div>
<h2>Skill 呼び出し履歴</h2>
<div class="section">{_table(["Skill", "呼び出し", "エラー", "平均(ms)", "最終実行", "最終状態"], skill_rows)}</div>
<h2>Tool Calling 成功率</h2>
<div class="section">{_table(["Tool", "呼び出し", "成功", "失敗", "成功率", "平均(ms)"], tool_rows)}</div>
<h2>モデル使用状況（トークン・推論時間）</h2>
<div class="section">{_table(
  [
    "モデル",
    "実行",
    "エラー",
    "平均(ms)",
    "推論平均(ms)",
    "トークン(input)",
    "トークン(output)",
    "トークン合計",
    "最終実行",
    "最終状態",
  ],
  model_rows,
)}</div>
<h2>エラー分類</h2>
<div class="section">{_table(["分類", "件数", "例"], category_rows)}</div>
<h2>Main Agent 実行履歴</h2>
<div class="section">{_table(["日時", "Skill", "結果", "種別", "時間(ms)", "メッセージ"], history_rows)}</div>
<h2>Agent Reliability Dashboard</h2>
<p class="muted">Execution Trace と Failure Learning から直近30日の信頼性を読み取り専用表示します。
成功率・失敗率・エラー分類・モデル別比較・改善Issue候補・過去の改善結果を確認できます。</p>
<div class="grid">{"".join(reliability_cards)}</div>
<h3>信頼性サマリー（直近30日）</h3>
<div class="section">{_table(
  ["指標", "値"],
  [
    ["タスク成功率", _rate_text(reliability_metrics.get("task_success_rate"))],
    ["タスク失敗率", _rate_text(reliability_metrics.get("task_failure_rate"))],
    ["Tool成功率", _rate_text(reliability_metrics.get("tool_success_rate"))],
    ["未登録Tool率", _rate_text(reliability_metrics.get("unknown_tool_rate"))],
    ["max_steps到達率", _rate_text(reliability_metrics.get("max_steps_rate"))],
    ["Auto-fix成功率", _rate_text(reliability_metrics.get("auto_fix_success_rate"))],
    [
      "完了検証失敗率",
      _rate_text(reliability_metrics.get("completion_verification_failure_rate")),
    ],
    ["平均実行時間", _ms_text(reliability_metrics.get("avg_execution_time_ms"))],
    ["平均トークン", reliability_metrics.get("avg_tokens")],
  ],
)}</div>
<h3>エラー分類別件数</h3>
<div class="section">{_table(["分類", "件数"], reliability_category_rows)}</div>
<h3>モデル別比較</h3>
<div class="section">{_table(
  ["モデル", "終了実行", "失敗", "タスク成功率", "Tool成功率", "平均実行", "平均トークン"],
  reliability_model_rows,
)}</div>
<h3>失敗パターン</h3>
<div class="section">{_table(
  ["パターン", "ID", "重要度", "件数", "trace数", "説明"],
  reliability_pattern_rows,
)}</div>
<h3>改善 Issue 候補（下書きのみ）</h3>
<p class="muted">GitHub への自動作成は無効です。候補は概要・発生回数・trace_id・受け入れ条件を含みます。</p>
<div class="section">{_table(
  ["優先度", "タイトル", "発生回数", "trace_id例", "受け入れ条件例", "重複"],
  improvement_candidate_rows,
)}</div>
<h3>過去の改善結果</h3>
<div class="section">{_table(
  ["日時", "改善ID", "効果", "条件一致", "Benchmark版", "概要"],
  improvement_result_rows,
)}</div>
<h2>実行トレース（Execution Trace）</h2>
<p class="muted">Coding Agent の Tool 呼び出し、ファイル変更、テスト、Auto-fix、
max_steps、完了判定の根拠を trace_id 単位で表示します。
allowlist の安全な項目のみで、生出力・ファイル本文・秘密情報は含みません。</p>
<div class="grid">{"".join(trace_cards)}</div>
<h3>直近の実行トレース</h3>
<div class="section">{_table(
  [
    "Trace ID",
    "開始",
    "状態",
    "モデル",
    "タスク種別",
    "実行時間",
    "Step",
    "Tool回数(失敗)",
    "変更ファイル",
    "テスト",
    "Auto-fix試行",
    "Security",
    "トークン合計",
    "失敗原因",
  ],
  execution_trace_rows,
)}</div>
<h3>最新トレースのタイムライン（{escape(str(latest_trace.get("trace_id") or "なし"))}）</h3>
<div class="section">{_table(["時刻", "イベント", "詳細"], trace_timeline_rows)}</div>
<h3>実行トレース モデル使用量</h3>
<div class="section">{_table(
  [
    "モデル",
    "実行",
    "失敗",
    "平均実行",
    "トークン(input)",
    "トークン(output)",
    "トークン合計",
    "推論合計",
    "LLM呼び出し",
    "Security違反",
  ],
  execution_trace_model_rows,
)}</div>
<h2>Local Coding Agent 実行履歴</h2>
<div class="section">{_table(["日時", "結果", "モデル", "時間(ms)", "概要"], coding_history_rows)}</div>
<h2>エラー</h2>
<div class="section">{_table(["種別", "日時", "対象", "内容"], error_rows)}</div>
<div class="notice">この画面は読み取り専用です。Agent の停止・再開は既存の Approval-first Write を経由し、
承認されるまで実行されません。</div>
"""
    return _page("Agent Control Center", "/control", content)


def _format_minutes(value) -> str:
    if value is None:
        return "-"
    minutes = int(value)
    hours, remainder = divmod(minutes, 60)
    if hours:
        return f"{hours}時間{remainder}分"
    return f"{remainder}分"


def render_focus(settings: Settings) -> str:
    data = focus_page(settings)
    if not data["available"]:
        content = (
            '<div class="section"><p class="empty">focus.db はまだありません。'
            '承認フローの <a href="/write/focus">Focus 操作</a> から開始できます。</p></div>'
            '<p class="muted">表示のみのため、読み取り時に DB は作成しません。</p>'
        )
        return _page("Focus", "/focus", content)
    if data["error"]:
        content = (
            _error_box(f"Focus データを読み取れません: {data['error']}")
            + '<p class="muted">focus.db のスキーマ更新後に再読み込みしてください。</p>'
        )
        return _page("Focus", "/focus", content)

    status = data["status"] or {}
    goal = data["goal"]
    analysis = data["analysis"] or {}
    suggestion_data = data["suggestions"] or {}
    progress = status.get("daily_progress")
    active = status.get("active_session")
    cards = [
        _card("今日の集中", _format_minutes(status.get("focus_minutes")), status.get("date", "")),
        _card(
            "現在の状態",
            "一時停止中" if active and active.get("paused") else ("集中中" if active else "待機中"),
            active.get("topic", "") if active else "進行中のセッションなし",
        ),
        _card(
            "実集中時間",
            _format_minutes(status.get("active_focus_minutes"))
            if active
            else "-",
            "進行中セッション（一時停止区間を除外）",
        ),
        _card(
            "目標達成率",
            f"{progress:.0%}" if progress is not None else "未設定",
            f"{goal['daily_minutes']} 分/日" if goal else "目標未設定",
        ),
    ]
    goal_html = '<p class="empty">学習目標は未設定です。</p>'
    if goal:
        weekly = (
            f" / 週 {goal['weekly_minutes']} 分" if goal.get("weekly_minutes") else ""
        )
        goal_html = (
            f"<p><strong>{escape(str(goal['daily_minutes']))} 分/日{weekly}</strong>"
            f" / 既定セッション {escape(str(goal.get('default_session_minutes', 45)))} 分</p>"
            f"<p class=\"muted\">科目: {_text(goal.get('subject'))}"
            f"{' / ' + escape(str(goal['description'])) if goal.get('description') else ''}</p>"
        )
    active_html = ""
    if active:
        active_html = (
            f"<h2>進行中セッション</h2><div class=\"section\">"
            f"<p><strong>{escape(str(active['topic']))}</strong> / "
            f"予定 {escape(str(active['planned_minutes']))} 分 / "
            f"{'一時停止中' if active.get('paused') else '集中中'}</p>"
            f"<p class=\"muted\">操作は承認フローの <a href=\"/write/focus\">Focus 操作</a> から行います。</p>"
            f"</div>"
        )
    session_rows = [
        [
            item.get("started_on"),
            item.get("topic"),
            item.get("status") + (" (paused)" if item.get("paused") else ""),
            item.get("planned_minutes"),
            item.get("actual_minutes"),
            item.get("interruption_count"),
            item.get("rating"),
        ]
        for item in data["sessions"]
    ]
    topic_rows = [
        [item.get("topic"), item.get("sessions"), _format_minutes(item.get("focus_minutes"))]
        for item in analysis.get("by_topic") or []
    ]
    day_rows = [
        [
            item.get("date"),
            _format_minutes(item.get("focus_minutes")),
            item.get("sessions"),
            item.get("interruptions"),
        ]
        for item in analysis.get("by_day") or []
    ]
    suggestion_items = "".join(
        f"<li>{escape(str(item))}</li>"
        for item in suggestion_data.get("suggestions") or []
    )
    adaptive = data.get("adaptive") or {}
    observations = adaptive.get("observations") or {}
    time_rows = [
        [
            item.get("label"),
            item.get("sessions"),
            _format_minutes(item.get("focus_minutes")),
            item.get("avg_session_minutes"),
            item.get("interruptions"),
        ]
        for item in observations.get("time_of_day") or []
    ]
    switch_rows = [
        [item.get("from_app"), item.get("to_app"), item.get("count")]
        for item in (observations.get("app_switches") or {}).get("by_pair") or []
    ]
    return_data = observations.get("break_return") or {}
    adaptive_cards = "".join(
        f"<div class=\"section\"><p><strong>{escape(str(item.get('title')))}</strong>"
        f" <span class=\"muted\">（{escape(str(item.get('id')))} / 要承認）</span></p>"
        f"<p>{escape(str(item.get('reason')))}</p>"
        f"<p class=\"muted\">提案設定: {escape(str(item.get('proposed_settings')))}"
        " / 自動変更なし</p></div>"
        for item in adaptive.get("suggestions") or []
    )
    adaptive_metrics = (
        f"<p>アプリ切り替え {escape(str((observations.get('app_switches') or {}).get('count', 0)))} 回 / "
        f"休憩復帰 {escape(str(return_data.get('count', 0)))} 回"
        f"（平均 {escape(str(return_data.get('avg_minutes')))} 分、"
        f"中央値 {escape(str(return_data.get('median_minutes')))} 分） / "
        f"目標達成 {escape(str((observations.get('goal_progress') or {}).get('days_met', 0)))} 日</p>"
    )
    experiment_rows = []
    experiment_notes = []
    for experiment in data.get("experiments") or []:
        comparison = experiment.get("comparison") or {}
        counts = comparison.get("counts") or {}
        experiment_rows.append(
            [
                experiment.get("name"),
                f"{experiment.get('variant_a')} vs {experiment.get('variant_b')}",
                f"A {counts.get('a', 0)} / B {counts.get('b', 0)}",
                comparison.get("primary_metric"),
                comparison.get("primary_delta"),
                "はい" if comparison.get("sufficient_data") else "いいえ",
                "いいえ",
            ]
        )
        experiment_notes.append(
            f"<li><strong>{escape(str(experiment.get('name')))}</strong>: "
            f"{escape(str(comparison.get('interpretation', '')))} "
            f"<span class=\"muted\">{escape(str(comparison.get('disclaimer', '')))}</span></li>"
        )
    experiments_html = (
        _table(
            ["実験", "条件", "記録数", "主要指標", "差(B-A)", "十分なデータ", "結論断定"],
            experiment_rows,
        )
        + (
            '<ul class="recommend">' + "".join(experiment_notes) + "</ul>"
            if experiment_notes
            else '<p class="empty">実験はまだありません。CLI または承認フローから作成できます。</p>'
        )
    )
    study_data = data.get("study_integration") or {}
    study_task_rows = [
        [
            item.get("id", "")[:8] if item.get("id") else "-",
            item.get("course"),
            item.get("title"),
            item.get("due_on"),
            item.get("estimated_minutes"),
            item.get("suggested_minutes"),
        ]
        for item in study_data.get("tasks") or []
    ]
    study_session_rows = [
        [
            (item.get("session") or {}).get("started_on"),
            (item.get("session") or {}).get("topic"),
            (item.get("session") or {}).get("status")
            + (" (paused)" if (item.get("session") or {}).get("paused") else ""),
            (item.get("session") or {}).get("actual_minutes"),
            (item.get("session") or {}).get("study_outcome") or "未確認",
            (item.get("task") or {}).get("title") or "タスクなし",
        ]
        for item in study_data.get("sessions") or []
    ]
    metrics = (
        f"<p>セッション {analysis.get('sessions', 0)} / 集中 "
        f"{_format_minutes(analysis.get('focus_minutes'))} / 平均 "
        f"{analysis.get('avg_session_minutes', 0)} 分 / 中断 {analysis.get('interruptions', 0)} 回 / "
        f"完了率 {analysis.get('completion_rate', 0):.0%}</p>"
    )
    content = f"""
<div class="dash-hero">
  <div>
    <p class="sub">集中セッション・目標・履歴・Focus Analytics を表示します。書き込みは承認フロー経由です。</p>
    <div class="metric-inline">
      <span>読み取り専用</span>
      <span><a href="/write/focus">Focus 操作（承認フロー）</a></span>
    </div>
  </div>
  <a class="pill" href="/write/focus">操作する</a>
</div>
<div class="grid">{''.join(cards)}</div>
{active_html}
<h2>学習目標</h2>
<div class="section">{goal_html}</div>
<h2>Study 連携</h2>
<div class="section">
  <p class="muted">学習タスクと集中セッションを連携します。
  学習進捗は時間だけで自動確定せず、終了後にユーザーの完了確認が必要です。</p>
  <h3>集中対象の未完了タスク</h3>
  {_table(["ID", "科目", "タスク", "期限", "推定(分)", "既定(分)"], study_task_rows)}
  <h3>連携セッション</h3>
  {_table(["開始日", "トピック", "状態", "実集中(分)", "学習結果", "タスク"], study_session_rows)}
  <p class="muted">操作: <code>focus study start --query ... --minutes ...</code> → 終了 →
  <code>focus study review</code> →
  <code>focus study finish --completed または --not-completed --confirm</code></p>
</div>
<h2>Focus Analytics（7日）</h2>
<div class="section">
  {metrics}
  <h3>トピック別</h3>
  {_table(["トピック", "セッション", "集中時間"], topic_rows)}
  <h3>日別</h3>
  {_table(["日付", "集中時間", "セッション", "中断"], day_rows)}
  <h3>改善提案（Soft Focus）</h3>
  <ul class="recommend">{suggestion_items or '<li>提案はありません</li>'}</ul>
  <p class="muted">Soft Focus は記録・分析・提案のみで、アプリを強制制限しません。</p>
</div>
<h2>Adaptive Focus（7日・提案は要承認）</h2>
<div class="section">
  {adaptive_metrics}
  <h3>時間帯別</h3>
  {_table(["時間帯", "セッション", "集中時間", "平均(分)", "中断"], time_rows)}
  <h3>アプリ切り替え（上位）</h3>
  {_table(["切り替え前", "切り替え後", "回数"], switch_rows)}
  <h3>Adaptive 提案</h3>
  {adaptive_cards or '<p class="empty">提案はありません</p>'}
  <p class="muted">{escape(str(adaptive.get('disclaimer', '')))}</p>
  <p class="muted">設定変更は <a href="/write/focus">Focus 操作</a> からプレビュー→承認→実行します。</p>
</div>
<h2>Focus Experiment（自己比較・断定しない）</h2>
<div class="section">
  {experiments_html}
  <p class="muted">自己記録の傾向比較であり、因果効果を断定しません。</p>
  <p class="muted">記録の追加は <a href="/write/focus">Focus 操作</a> から行えます。</p>
</div>
<h2>セッション履歴</h2>
<div class="section">
  {_table(["日付", "トピック", "状態", "予定(分)", "実績(分)", "中断", "評価"], session_rows)}
</div>
"""
    return _page("Focus", "/focus", content)


def render_not_found() -> str:
    return _page("404", "", '<p class="empty">ページが見つかりません。</p>')


def render_builder(
    settings: Settings,
    *,
    form: dict | None = None,
    result: dict | None = None,
    error: str | None = None,
) -> str:
    values = form or {}
    data = result or latest_builder_report(settings)
    approvals = (control_center(settings).get("approvals") or {}).get("pending") or []
    spec_value = str(values.get("spec") or "")[:2000]
    title_value = str(values.get("title") or "")[:80]
    workspace_value = str(values.get("workspace") or "")[:80]
    form_html = f"""
<form class="section" method="post" action="/builder">
  <p><label>自然言語のアプリ要件（TODOまたは筋トレ管理）<br>
    <textarea name="spec" maxlength="2000" required rows="5"
      style="width:100%;box-sizing:border-box"
      placeholder="例: ReactとFastAPIでTODO管理アプリを作って">{escape(spec_value)}</textarea>
  </label></p>
  <p><label>タイトル（任意）<br>
    <input type="text" name="title" maxlength="80" value="{escape(title_value, quote=True)}">
  </label></p>
  <p><label>専用ワークスペース名（任意・英数字。空欄は自動生成）<br>
    <input type="text" name="workspace" maxlength="80" value="{escape(workspace_value, quote=True)}"
      placeholder="例: my-todo-app">
  </label></p>
  <button type="submit">専用ワークスペースへ生成</button>
  <p class="muted">生成のみ実行します。既存ワークスペースは上書きせず、commit/push・外部公開は行いません。</p>
</form>
"""
    error_html = _error_box(error) if error else ""
    approval_rows = [
        [
            item.get("id"),
            item.get("kind"),
            item.get("risk"),
            item.get("status"),
            item.get("created_at"),
            item.get("expires_at"),
        ]
        for item in approvals
    ]
    approvals_html = f"""
<h2>承認待ち</h2>
<div class="section">{_table(["ID", "操作", "リスク", "状態", "作成", "期限"], approval_rows)}</div>
<p class="muted">承認待ち {len(approvals)} 件。承認は <a href="/write">Approval Center</a> で行います。</p>
"""
    if not data:
        result_html = (
            '<h2>生成結果</h2><div class="section"><p class="empty">'
            "まだ生成結果はありません。上のフォームから自然言語で要件を入力してください。"
            "</p></div>"
        )
    else:
        plan = data.get("screen_plan") or {}
        pages = plan.get("pages") or []
        files = data.get("files") or []
        tests = data.get("tests") or {}
        auto_fix = data.get("auto_fix") or {}
        startup = data.get("startup") or {}
        errors = data.get("errors") or []
        summary_cards = "".join(
            [
                _card("タイトル", data.get("title") or "-", data.get("kind") or ""),
                _card("生成ファイル", _num(len(files)), "専用ワークスペース内"),
                _card("ワークスペース", data.get("workspace_name") or "-", str(data.get("workspace") or "")),
                _card("状態", data.get("status") or "-", data.get("generated_at") or ""),
            ]
        )
        page_rows = [
            [
                page.get("title"),
                page.get("purpose"),
                " / ".join(str(item) for item in page.get("sections") or []),
                page.get("source"),
                ", ".join(str(item) for item in page.get("matched_keywords") or [])
                or "template-default",
            ]
            for page in pages
        ]
        file_rows = [[item] for item in files]
        test_checks = tests.get("checks") or []
        test_rows = [
            [
                item.get("name"),
                "OK" if item.get("ok") else "NG",
                "はい" if item.get("skipped") else "いいえ",
            ]
            for item in test_checks
        ]
        auto_fix_history = auto_fix.get("history") or []
        auto_fix_rows = [
            [
                item.get("attempt"),
                item.get("action"),
                item.get("result"),
                item.get("detail"),
            ]
            for item in auto_fix_history
        ]
        test_status = {
            "not_run": "未実行",
            "completed": "完了",
            "failed": "失敗",
        }.get(str(tests.get("status") or "not_run"), str(tests.get("status") or "not_run"))
        auto_fix_status = {
            "not_run": "未実行",
            "completed": "完了",
            "incomplete": "上限到達",
            "error": "エラー",
        }.get(str(auto_fix.get("status") or "not_run"), str(auto_fix.get("status") or "not_run"))
        startup_status = {
            "not_started": "未起動",
            "running": "起動中",
            "stopped": "停止",
            "failed": "失敗",
        }.get(str(startup.get("status") or "not_started"), str(startup.get("status") or "not_started"))
        test_note = tests.get("note") or ""
        auto_fix_note = auto_fix.get("note") or ""
        startup_note = startup.get("note") or ""
        error_list_html = (
            '<ul class="recommend">'
            + "".join(f"<li>{escape(str(item))}</li>" for item in errors)
            + "</ul>"
            if errors
            else '<p class="empty">エラーはありません。</p>'
        )
        matched_text = escape(
            ", ".join(str(item) for item in plan.get("matched_requirements") or [])
            or "-"
        )
        features_text = escape(
            ", ".join(str(item) for item in plan.get("features") or []) or "-"
        )
        result_html = f"""
<div class="grid">{summary_cards}</div>
<p class="muted">ワークスペース: {escape(str(data.get('workspace') or '-'))}</p>
<h2>画面構成</h2>
<div class="section">{_table(["ページ", "目的", "セクション", "根拠", "一致キーワード"], page_rows)}</div>
<p class="muted">検出した要件: {matched_text}<br>
生成機能: {features_text}</p>
<h2>生成ファイル</h2>
<div class="section">{_table(["ファイル"], file_rows)}</div>
<h2>テスト結果</h2>
<div class="section"><p>状態: {escape(str(test_status))}</p>
<p class="muted">{escape(str(test_note))}</p>
{_table(["チェック", "結果", "スキップ"], test_rows)}</div>
<h2>auto-fix 履歴</h2>
<div class="section"><p>有効: {'はい' if auto_fix.get('enabled') else 'いいえ'} /
最大試行: {_num(auto_fix.get('max_fixes'))} /
状態: {escape(auto_fix_status)} /
修正回数: {_num(auto_fix.get('fixes'))} /
修正成功: {_num(auto_fix.get('fixed_count'))} /
未修正: {_num(auto_fix.get('unfixed_count'))}</p>
<p class="muted">{escape(str(auto_fix_note))}</p>
{_table(["試行", "操作", "結果", "詳細"], auto_fix_rows)}</div>
<h2>起動状態</h2>
<div class="section"><p>状態: {escape(startup_status)} /
URL: {_text(startup.get('url'))} / Health: {_text(startup.get('health'))}</p>
<p class="muted">{escape(str(startup_note))}</p></div>
<h2>エラー</h2>
<div class="section">{error_list_html}</div>
"""
    content = f"""
<div class="dash-hero">
  <div>
    <p class="sub">自然言語の要件から専用ワークスペースへ生成し、画面構成・ファイル・検証状態を確認します。</p>
    <div class="metric-inline">
      <span>生成のみ・既存ワークスペース上書きなし</span>
      <span>ローカルOllama / 外部公開なし</span>
    </div>
  </div>
  <a class="pill" href="/control">Agent Control Center</a>
</div>
{form_html}
{error_html}
{result_html}
{approvals_html}
<div class="notice">この画面のフォームは専用ワークスペース生成のみを行います。その他の閲覧は読み取り専用で、
commit/push・外部公開・既存データの変更は行いません。</div>
"""
    return _page("アプリ生成", "/builder", content)


def dispatch(settings: Settings, target: str) -> tuple[int, str, str | bytes]:
    parsed = urlsplit(target)
    path = parsed.path
    query = parse_qs(parsed.query, keep_blank_values=False)

    if path == "/healthz":
        return 200, "text/plain; charset=utf-8", "ok\n"
    if path in ("/favicon.ico",):
        return 204, "text/plain; charset=utf-8", ""
    if path in PWA_ASSETS:
        filename, content_type = PWA_ASSETS[path]
        asset = PWA_ASSETS_DIR / filename
        if content_type == "image/png":
            return 200, content_type, asset.read_bytes()
        return 200, content_type, asset.read_text(encoding="utf-8")
    if path == "/":
        return 200, "text/html; charset=utf-8", render_dashboard(dashboard(settings))
    if path == "/control":
        review_task = (query.get("task") or [""])[0][:500]
        return 200, "text/html; charset=utf-8", render_control(settings, review_task)
    if path == "/builder":
        return 200, "text/html; charset=utf-8", render_builder(settings)
    if path == "/daily":
        return 200, "text/html; charset=utf-8", render_daily(settings)
    if path == "/insights":
        return 200, "text/html; charset=utf-8", render_insights(settings)
    if path == "/notifications":
        return 200, "text/html; charset=utf-8", render_notifications(settings)
    if path == "/assistant":
        term = (query.get("q") or [""])[0][:500]
        return 200, "text/html; charset=utf-8", render_assistant(settings, term)
    if path == "/exam":
        course = (query.get("course") or [""])[0][:100]
        return 200, "text/html; charset=utf-8", render_exam(settings, course)
    if path == "/university":
        return 200, "text/html; charset=utf-8", render_university(settings)
    if path == "/study":
        return 200, "text/html; charset=utf-8", render_study(study_page(settings))
    if path == "/focus":
        return 200, "text/html; charset=utf-8", render_focus(settings)
    if path == "/fitness":
        return 200, "text/html; charset=utf-8", render_fitness(fitness_page(settings))
    if path == "/career":
        return 200, "text/html; charset=utf-8", render_career(career_page(settings))
    if path == "/planning":
        return 200, "text/html; charset=utf-8", render_planning(planning_page(settings))
    if path == "/knowledge":
        term = (query.get("q") or [""])[0][:200]
        tag = (query.get("tag") or [""])[0][:100]
        return 200, "text/html; charset=utf-8", render_knowledge(
            knowledge_page(settings, query=term, tag=tag)
        )
    if path == "/knowledge/source":
        source_id = (query.get("id") or [""])[0]
        if not source_id:
            return 400, "text/html; charset=utf-8", _page(
                "400", "/knowledge", '<p class="empty">id が指定されていません。</p>'
            )
        source = knowledge_detail(settings, source_id)
        if source is None:
            return 404, "text/html; charset=utf-8", render_not_found()
        return 200, "text/html; charset=utf-8", render_knowledge_detail(source)
    return 404, "text/html; charset=utf-8", render_not_found()


class GuiHandler(BaseHTTPRequestHandler):
    settings: Settings
    server_version = "RyotaOS-GUI/1.0"
    sys_version = ""

    def do_GET(self) -> None:
        self._handle(send_body=True)

    def do_HEAD(self) -> None:
        self._handle(send_body=False)

    def do_POST(self) -> None:
        self._handle_post()

    do_PUT = do_POST
    do_PATCH = do_POST
    do_DELETE = do_POST
    do_OPTIONS = do_POST

    def _host_allowed(self) -> bool:
        host = self.headers.get("Host")
        if not host or "@" in host:
            return False
        try:
            hostname = urlsplit(f"//{host}").hostname
        except ValueError:
            return False
        return hostname in LOOPBACK_HOSTS

    def _handle(self, *, send_body: bool) -> None:
        if not self._host_allowed():
            payload = _page(
                "403",
                "",
                '<p class="empty">loopback 以外の Host ではアクセスできません。</p>',
            )
            self._respond(403, "text/html; charset=utf-8", payload, send_body=send_body)
            return
        try:
            status, content_type, payload = dispatch(self.settings, self.path)
        except Exception:
            LOGGER.exception("GUI request failed")
            status, content_type, payload = (
                500,
                "text/html; charset=utf-8",
                _page("500", "", '<p class="empty">表示中にエラーが発生しました。</p>'),
            )
        self._respond(status, content_type, payload, send_body=send_body)

    def _handle_post(self) -> None:
        if not self._host_allowed():
            payload = _page(
                "403",
                "",
                '<p class="empty">loopback 以外の Host ではアクセスできません。</p>',
            )
            self._respond(403, "text/html; charset=utf-8", payload, send_body=True)
            return
        parsed = urlsplit(self.path)
        if parsed.path != "/builder":
            self._method_not_allowed()
            return
        origin = self.headers.get("Origin")
        if origin:
            try:
                origin_host = urlsplit(origin).hostname
            except ValueError:
                origin_host = None
            if origin_host not in LOOPBACK_HOSTS:
                payload = _page(
                    "403",
                    "",
                    '<p class="empty">loopback 以外の Origin からは生成できません。</p>',
                )
                self._respond(403, "text/html; charset=utf-8", payload, send_body=True)
                return
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            length = -1
        if length < 0 or length > MAX_FORM_BYTES:
            payload = _page(
                "413", "", '<p class="empty">リクエストが大きすぎます。</p>'
            )
            self._respond(413, "text/html; charset=utf-8", payload, send_body=True)
            return
        body = self.rfile.read(length) if length else b""
        try:
            parsed_form = parse_qs(body.decode("utf-8"), keep_blank_values=True)
        except UnicodeDecodeError:
            payload = _page("400", "", '<p class="empty">入力を読み取れません。</p>')
            self._respond(400, "text/html; charset=utf-8", payload, send_body=True)
            return
        values = {
            key: (parsed_form.get(key) or [""])[0]
            for key in ("spec", "title", "workspace")
        }
        try:
            result = run_gui_builder(
                self.settings,
                spec=values["spec"],
                title=values["title"],
                workspace_name=values["workspace"],
            )
        except GuiBuilderError as exc:
            payload = render_builder(self.settings, form=values, error=str(exc))
            self._respond(400, "text/html; charset=utf-8", payload, send_body=True)
            return
        except Exception:
            LOGGER.exception("GUI builder failed")
            payload = render_builder(
                self.settings, form=values, error="生成中に予期しないエラーが発生しました。"
            )
            self._respond(500, "text/html; charset=utf-8", payload, send_body=True)
            return
        payload = render_builder(self.settings, result=result)
        self._respond(200, "text/html; charset=utf-8", payload, send_body=True)

    def _method_not_allowed(self) -> None:
        payload = _page(
            "405", "", '<p class="empty">この GUI は読み取り専用です（GET/HEAD のみ）。</p>'
        )
        self._respond(405, "text/html; charset=utf-8", payload, send_body=True, allow="GET, HEAD")

    def _respond(
        self,
        status: int,
        content_type: str,
        payload: str | bytes,
        *,
        send_body: bool,
        allow: str | None = None,
        cookies: tuple[str, ...] = (),
        location: str | None = None,
    ) -> None:
        body = payload if isinstance(payload, bytes) else payload.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header("Permissions-Policy", "geolocation=(), camera=(), microphone=()")
        self.send_header("Cross-Origin-Resource-Policy", "same-origin")
        csp = SERVICE_WORKER_CSP if urlsplit(self.path).path == "/sw.js" else PAGE_CSP
        self.send_header("Content-Security-Policy", csp)
        for cookie in cookies:
            self.send_header("Set-Cookie", cookie)
        if location:
            self.send_header("Location", location)
        if allow:
            self.send_header("Allow", allow)
        self.end_headers()
        if send_body:
            self.wfile.write(body)

    def log_message(self, format: str, *args) -> None:
        LOGGER.debug("%s - %s", self.address_string(), format % args)


class GuiServer(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class GuiServerV6(GuiServer):
    address_family = socket.AF_INET6


def create_server(
    settings: Settings,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    allow_container_bind: bool = False,
    approval_flow=None,
) -> GuiServer:
    container_bind = allow_container_bind and host in CONTAINER_BIND_HOSTS
    if host not in LOOPBACK_HOSTS and not container_bind:
        raise ValueError(f"loopback ホスト以外では起動できません: {host}")
    if approval_flow is not None and host not in LOOPBACK_HOSTS:
        raise ValueError("承認フローを有効にする場合は loopback ホストが必要です")
    if not (0 <= port <= 65535):
        raise ValueError(f"port が不正です: {port}")
    if approval_flow is None:
        handler = type("BoundGuiHandler", (GuiHandler,), {"settings": settings})
    else:
        from services.gui_write_server import WriteGuiHandler

        handler = type(
            "BoundWriteGuiHandler",
            (WriteGuiHandler,),
            {"settings": settings, "approval_flow": approval_flow},
        )
    server_class = GuiServerV6 if ":" in host else GuiServer
    return server_class((host, port), handler)


def serve(
    settings: Settings,
    host: str = "127.0.0.1",
    port: int = 8765,
    *,
    allow_container_bind: bool = False,
) -> int:
    server = create_server(settings, host, port, allow_container_bind=allow_container_bind)
    actual_host, actual_port = server.server_address[:2]
    print(f"RyotaOS GUI（読み取り専用）: http://{actual_host}:{actual_port}", flush=True)
    print("終了するには Ctrl+C を押してください。", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print()
    finally:
        server.server_close()
    return 0
