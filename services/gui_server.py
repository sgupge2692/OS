"""読み取り専用ローカル GUI。

標準ライブラリのみで HTML を生成し、127.0.0.1 からの GET/HEAD だけを受け付ける。
データは既存の SQLite を読み取るだけで、更新・削除・外部通信は行わない。
"""

from __future__ import annotations

import logging
import socket
from datetime import datetime
from html import escape
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, quote, urlsplit

from core.config import Settings
from core.gui_data import (
    TIMEZONE,
    career_page,
    dashboard,
    fitness_page,
    knowledge_detail,
    knowledge_page,
    planning_page,
    study_page,
)

LOGGER = logging.getLogger("ryotaos.gui")
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
CONTAINER_BIND_HOSTS = {"0.0.0.0", "::"}

NAV = (
    ("/", "概要"),
    ("/study", "学習"),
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
.search input {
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


def _page(title: str, active: str, content: str, *, extra: str = "") -> str:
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
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)} - RyotaOS</title>
<style>{BASE_CSS}</style>
</head>
<body>
<header><div class="header-inner">
<div class="brand">RyotaOS<span class="badge">読み取り専用</span></div>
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


def render_dashboard(data: dict) -> str:
    study = data.get("study", {})
    fitness = data.get("fitness", {})
    career = data.get("career", {})
    knowledge = data.get("knowledge", {})

    def count(section: dict, key: str, field: str = "count") -> str:
        item = section.get(key)
        if not isinstance(item, dict):
            return "-"
        return _num(item.get(field))

    cards = [
        _card(
            "学習時間（7日）",
            f"{count(study, 'sessions_7d', 'minutes')} 分",
            f"{count(study, 'sessions_7d')} セッション",
        ),
        _card("未完了の学習TODO", count(study, "tasks_open"), "open のみ"),
        _card("試験（14日以内）", count(study, "exams_upcoming"), "登録済みの試験"),
        _card("進行中の学習計画", count(study, "plans_active"), "active のみ"),
        _card(
            "トレーニング（7日）",
            f"{count(fitness, 'sets_7d')} セット",
            f"{count(fitness, 'sets_7d', 'reps')} レップ",
        ),
        _card(
            "最新の体重",
            _num(fitness.get("latest_body", {}).get("weight_kg"))
            if isinstance(fitness.get("latest_body"), dict)
            else "-",
            "kg",
        ),
        _card(
            "就活の応募",
            count(career, "applications", "total"),
            f"進行中 {count(career, 'applications', 'active')} 件",
        ),
        _card("ES期限（14日以内）", count(career, "deadlines_14d"), "未提出を含む"),
        _card("面接（14日以内）", count(career, "interviews_14d"), "scheduled のみ"),
        _card(
            "知識ソース",
            count(knowledge, "sources"),
            f"タグ {count(knowledge, 'tags')} 件 / 要約 {count(knowledge, 'with_summary')} 件",
        ),
    ]

    errors = data.get("errors") or []
    error_html = "".join(_error_box(f"読み取りエラー: {message}") for message in errors)

    upcoming_rows = [
        [
            item.get("date"),
            item.get("time") or "-",
            item.get("kind"),
            item.get("title"),
            item.get("source"),
        ]
        for item in data.get("upcoming", [])
    ]

    content = f"""
{error_html}
<div class="grid">{''.join(cards)}</div>
<h2>直近の予定（14日以内）</h2>
<div class="section">{_table(["日付", "時刻", "種別", "内容", "由来"], upcoming_rows)}</div>
<h2>データベース</h2>
<div class="section">{_table(["DB", "状態", "schema", "パス"], _db_rows(data))}</div>
"""
    return _page("概要", "/", content)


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


def render_not_found() -> str:
    return _page("404", "", '<p class="empty">ページが見つかりません。</p>')


def dispatch(settings: Settings, target: str) -> tuple[int, str, str]:
    parsed = urlsplit(target)
    path = parsed.path
    query = parse_qs(parsed.query, keep_blank_values=False)

    if path == "/healthz":
        return 200, "text/plain; charset=utf-8", "ok\n"
    if path in ("/favicon.ico",):
        return 204, "text/plain; charset=utf-8", ""
    if path == "/":
        return 200, "text/html; charset=utf-8", render_dashboard(dashboard(settings))
    if path == "/study":
        return 200, "text/html; charset=utf-8", render_study(study_page(settings))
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
        self._method_not_allowed()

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

    def _method_not_allowed(self) -> None:
        payload = _page(
            "405", "", '<p class="empty">この GUI は読み取り専用です（GET/HEAD のみ）。</p>'
        )
        self._respond(405, "text/html; charset=utf-8", payload, send_body=True, allow="GET, HEAD")

    def _respond(
        self,
        status: int,
        content_type: str,
        payload: str,
        *,
        send_body: bool,
        allow: str | None = None,
    ) -> None:
        body = payload.encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("X-Frame-Options", "DENY")
        self.send_header("Referrer-Policy", "no-referrer")
        self.send_header(
            "Content-Security-Policy",
            "default-src 'none'; style-src 'unsafe-inline'; form-action 'self'; "
            "base-uri 'none'; frame-ancestors 'none'",
        )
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
) -> GuiServer:
    container_bind = allow_container_bind and host in CONTAINER_BIND_HOSTS
    if host not in LOOPBACK_HOSTS and not container_bind:
        raise ValueError(f"loopback ホスト以外では起動できません: {host}")
    if not (0 <= port <= 65535):
        raise ValueError(f"port が不正です: {port}")
    handler = type("BoundGuiHandler", (GuiHandler,), {"settings": settings})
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
