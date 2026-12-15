"""Knowledge Management の永続化・検索・要約・書き出し・取り込み。

ローカルの `data/knowledge.db` に保存し、外部 API やネットワークへは接続しない。
検索は SQLite FTS5 trigram を使い、短い語は LIKE にフォールバックする。
PDF 取り込みはローカルの `pdftotext` がある場合のみ対応する。
"""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import shutil
import sqlite3
import subprocess
import tempfile
import unicodedata
import uuid
from collections import Counter
from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import quote

SCHEMA_VERSION = 1

KINDS = ("note", "article", "pdf", "book", "video", "youtube", "other")
SUPPORTED_IMPORT_SUFFIXES = (".md", ".markdown", ".txt", ".pdf")
UNSET = object()

SCHEMA = """
CREATE TABLE IF NOT EXISTS knowledge_sources (
    id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    kind TEXT NOT NULL,
    content TEXT NOT NULL,
    summary TEXT NOT NULL DEFAULT '',
    author TEXT,
    source_path TEXT,
    source_url TEXT,
    content_hash TEXT NOT NULL UNIQUE,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS knowledge_tags (
    source_id TEXT NOT NULL REFERENCES knowledge_sources(id) ON DELETE CASCADE,
    tag TEXT NOT NULL,
    PRIMARY KEY (source_id, tag)
);
CREATE INDEX IF NOT EXISTS idx_knowledge_sources_kind ON knowledge_sources(kind);
CREATE INDEX IF NOT EXISTS idx_knowledge_tags_tag ON knowledge_tags(tag);
CREATE VIRTUAL TABLE IF NOT EXISTS knowledge_fts USING fts5(
    source_id UNINDEXED,
    title,
    content,
    summary,
    tags,
    tokenize='trigram'
);
"""

_SENTENCE_SPLIT = re.compile(r"(?<=[。．.!?！？])\s*|\n+")
_TOKEN_RE = re.compile(r"[一-龯々]{2,}|[ァ-ヴー]{3,}|[A-Za-z][A-Za-z0-9_+-]{2,}")

_STOPWORDS = {
    "今回",
    "場合",
    "必要",
    "可能",
    "実際",
    "内容",
    "説明",
    "部分",
    "方法",
    "問題",
    "以上",
    "以下",
    "一つ",
    "最初",
    "最後",
    "同じ",
    "よう",
    "これ",
    "それ",
    "あれ",
    "こと",
    "もの",
    "ため",
    "する",
    "した",
    "して",
    "ある",
    "ない",
    "なる",
    "the",
    "and",
    "for",
    "with",
    "this",
    "that",
    "from",
    "are",
}

_MARKDOWN_LINK_RE = re.compile(r"\[([^\]]+)\]\([^)]*\)")
_MARKDOWN_IMAGE_RE = re.compile(r"!\[[^\]]*\]\([^)]*\)")


class KnowledgeError(Exception):
    """Knowledge データの検証・保存の失敗。"""


def _now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _require_text(value: str, field_name: str) -> str:
    cleaned = _clean(value)
    if not cleaned:
        raise KnowledgeError(f"{field_name} は必須です")
    return cleaned


def _normalize_kind(value: str) -> str:
    kind = _require_text(value, "kind").lower()
    if kind not in KINDS:
        raise KnowledgeError(f"kind は {', '.join(KINDS)} のいずれかです: {kind}")
    return kind


def _normalize_tag(value: str) -> str:
    cleaned = unicodedata.normalize("NFKC", value).strip().lstrip("#").strip().casefold()
    if not cleaned:
        raise KnowledgeError("タグは空にできません")
    if len(cleaned) > 60:
        raise KnowledgeError("タグは 60 文字以内で指定してください")
    if any(ch in cleaned for ch in (",", "、", "\n", "\r")):
        raise KnowledgeError("タグにカンマや改行は使えません")
    return cleaned


def _normalize_tags(tags: Iterable[str] | str | None) -> list[str]:
    if tags is None:
        return []
    if isinstance(tags, str):
        raw = re.split(r"[,、]", tags)
    else:
        raw = list(tags)
    result: list[str] = []
    seen: set[str] = set()
    for raw_tag in raw:
        if not raw_tag or not raw_tag.strip():
            continue
        tag = _normalize_tag(str(raw_tag))
        if tag not in seen:
            seen.add(tag)
            result.append(tag)
    return result


def _content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _plain_text(text: str) -> str:
    text = re.sub(r"```.*?```", " ", text, flags=re.S)
    text = re.sub(r"`([^`]*)`", r"\1", text)
    text = _MARKDOWN_IMAGE_RE.sub(" ", text)
    text = _MARKDOWN_LINK_RE.sub(r"\1", text)
    text = re.sub(r"^#{1,6}\s*", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*+]\s+", "", text, flags=re.M)
    text = re.sub(r"^\s*>\s?", "", text, flags=re.M)
    text = re.sub(r"[*_`]", "", text)
    text = re.sub(r"[ \t]+", " ", text)
    return text.strip()


def summarize_text(text: str, *, max_sentences: int = 3, max_chars: int = 400) -> str:
    plain = _plain_text(text)
    if not plain:
        return ""
    if len(plain) <= 180:
        return plain[:max_chars]
    sentences = [part.strip() for part in _SENTENCE_SPLIT.split(plain) if part.strip()]
    candidates = [sentence for sentence in sentences if len(sentence) >= 8]
    if not candidates:
        return plain[:max_chars]
    tokens_per_sentence = [
        [token.lower() for token in _TOKEN_RE.findall(sentence) if token.lower() not in _STOPWORDS]
        for sentence in candidates
    ]
    counts = Counter(token for tokens in tokens_per_sentence for token in tokens)
    scored: list[tuple[float, int]] = []
    for index, tokens in enumerate(tokens_per_sentence):
        if not tokens:
            score = 1.0 / (index + 1)
        else:
            score = sum(counts[token] for token in tokens) / math.sqrt(len(tokens) + 1)
            score += 1.0 / (index + 10)
        scored.append((score, index))
    top = sorted(scored, key=lambda item: (-item[0], item[1]))[:max_sentences]
    selected = sorted(index for _, index in top)
    summary = " ".join(candidates[index] for index in selected)
    if len(summary) > max_chars:
        summary = summary[:max_chars].rstrip() + "…"
    return summary


def _like_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


def _excerpt(text: str, term: str, width: int = 80) -> str:
    lower_text = text.lower()
    lower_term = term.lower()
    index = lower_text.find(lower_term)
    if index < 0:
        return text[: width * 2].strip()
    start = max(0, index - width)
    end = min(len(text), index + len(term) + width)
    snippet = text[start:end].strip()
    relative = index - start
    marked = snippet[:relative] + "【" + snippet[relative : relative + len(term)] + "】"
    marked += snippet[relative + len(term) :]
    if start > 0:
        marked = "…" + marked
    if end < len(text):
        marked += "…"
    return marked


def _parse_frontmatter(text: str) -> tuple[str, dict[str, str]]:
    if not text.startswith("---"):
        return text, {}
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        return text, {}
    end_index = None
    for index in range(1, len(lines)):
        if lines[index].strip() == "---":
            end_index = index
            break
    if end_index is None:
        return text, {}
    meta: dict[str, str] = {}
    for line in lines[1:end_index]:
        if ":" not in line:
            continue
        key, value = line.split(":", 1)
        key = key.strip().lower()
        value = value.strip()
        if value.startswith('"') and value.endswith('"'):
            try:
                value = json.loads(value)
            except json.JSONDecodeError:
                value = value.strip('"')
        meta[key] = value
    body = "\n".join(lines[end_index + 1 :]).lstrip("\n")
    return body, meta


def _frontmatter_tags(meta: dict[str, str]) -> list[str]:
    raw = meta.get("tags", "")
    if not raw:
        return []
    if raw.startswith("[") and raw.endswith("]"):
        parts = [part.strip().strip("\"'") for part in raw[1:-1].split(",")]
    else:
        parts = re.split(r"[,、]", raw)
    return [part for part in parts if part]


def _markdown_title(text: str, fallback: str) -> str:
    for line in text.splitlines()[:10]:
        match = re.match(r"^#\s+(.+?)\s*#*$", line)
        if match:
            return match.group(1).strip()
    return fallback


def _slugify(title: str) -> str:
    normalized = unicodedata.normalize("NFKC", title).strip().lower()
    slug = re.sub(r"[^\w\-]+", "-", normalized, flags=re.UNICODE)
    slug = re.sub(r"-{2,}", "-", slug).strip("-_")
    return slug[:60] or "untitled"


def _extract_pdf_text(path: Path) -> str:
    executable = shutil.which("pdftotext")
    if not executable:
        raise KnowledgeError(
            "PDF 取り込みには pdftotext（poppler）が必要です。インストールするか、テキスト/Markdown を使用してください"
        )
    try:
        completed = subprocess.run(
            [executable, "-layout", str(path), "-"],
            capture_output=True,
            text=True,
            timeout=120,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        raise KnowledgeError(f"PDF のテキスト抽出がタイムアウトしました: {path.name}") from exc
    except OSError as exc:
        raise KnowledgeError(f"PDF のテキスト抽出に失敗しました: {path.name} ({exc})") from exc
    if completed.returncode != 0:
        detail = completed.stderr.strip().splitlines()
        message = detail[-1] if detail else f"exit {completed.returncode}"
        raise KnowledgeError(f"PDF のテキスト抽出に失敗しました: {path.name} ({message})")
    text = completed.stdout.strip()
    if not text:
        raise KnowledgeError(f"PDF からテキストを抽出できませんでした: {path.name}")
    return text


class KnowledgeStore:
    def __init__(self, database: str | Path, *, readonly: bool = False):
        self.database = Path(database).expanduser()
        self.readonly = readonly
        if readonly:
            if not self.database.exists():
                raise KnowledgeError("Knowledge DB が見つかりません")
            return
        self.database.parent.mkdir(parents=True, exist_ok=True)
        with self._connection() as conn:
            self._migrate(conn)

    def _connect(self) -> sqlite3.Connection:
        if self.readonly:
            uri = f"file:{quote(str(self.database))}?mode=ro"
            conn = sqlite3.connect(uri, timeout=10, uri=True)
            conn.row_factory = sqlite3.Row
            conn.execute("PRAGMA query_only=ON")
            conn.execute("PRAGMA foreign_keys=ON")
            return conn
        conn = sqlite3.connect(str(self.database), timeout=10)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        conn.execute("PRAGMA foreign_keys=ON")
        return conn

    @contextmanager
    def _connection(self) -> Iterator[sqlite3.Connection]:
        conn = self._connect()
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def _migrate(self, conn: sqlite3.Connection) -> None:
        current = conn.execute("PRAGMA user_version").fetchone()[0]
        if current > SCHEMA_VERSION:
            raise KnowledgeError(
                f"Knowledge DB のスキーマが新しすぎます (db={current}, app={SCHEMA_VERSION})"
            )
        if current < 1:
            conn.executescript(SCHEMA)
            conn.execute(f"PRAGMA user_version = {SCHEMA_VERSION}")

    def _resolve(self, conn: sqlite3.Connection, ref: str) -> sqlite3.Row:
        cleaned = _require_text(ref, "source")
        row = conn.execute("SELECT * FROM knowledge_sources WHERE id = ?", (cleaned,)).fetchone()
        if row is not None:
            return row
        if len(cleaned) >= 4:
            rows = conn.execute(
                "SELECT * FROM knowledge_sources WHERE id LIKE ? ORDER BY created_at LIMIT 2",
                (f"{cleaned}%",),
            ).fetchall()
            if len(rows) == 1:
                return rows[0]
            if len(rows) > 1:
                raise KnowledgeError(f"ID の前方一致が複数あります: {cleaned}")
        rows = conn.execute(
            "SELECT * FROM knowledge_sources WHERE title = ? ORDER BY created_at LIMIT 2",
            (cleaned,),
        ).fetchall()
        if len(rows) == 1:
            return rows[0]
        if len(rows) > 1:
            raise KnowledgeError(f"同名のソースが複数あります。ID で指定してください: {cleaned}")
        raise KnowledgeError(f"Knowledge ソースが見つかりません: {cleaned}")

    def _tags_for(self, conn: sqlite3.Connection, source_id: str) -> list[str]:
        rows = conn.execute(
            "SELECT tag FROM knowledge_tags WHERE source_id = ? ORDER BY tag",
            (source_id,),
        ).fetchall()
        return [row["tag"] for row in rows]

    def _sync_fts(self, conn: sqlite3.Connection, source_id: str) -> None:
        conn.execute("DELETE FROM knowledge_fts WHERE source_id = ?", (source_id,))
        row = conn.execute("SELECT * FROM knowledge_sources WHERE id = ?", (source_id,)).fetchone()
        if row is None:
            return
        tags_text = " ".join(self._tags_for(conn, source_id))
        conn.execute(
            "INSERT INTO knowledge_fts (source_id, title, content, summary, tags) VALUES (?, ?, ?, ?, ?)",
            (source_id, row["title"], row["content"], row["summary"], tags_text),
        )

    def _to_dict(self, conn: sqlite3.Connection, row: sqlite3.Row, *, include_content: bool) -> dict:
        result = {
            "id": row["id"],
            "title": row["title"],
            "kind": row["kind"],
            "summary": row["summary"],
            "author": row["author"],
            "source_path": row["source_path"],
            "source_url": row["source_url"],
            "tags": self._tags_for(conn, row["id"]),
            "content_hash": row["content_hash"],
            "created_at": row["created_at"],
            "updated_at": row["updated_at"],
        }
        if include_content:
            result["content"] = row["content"]
        return result

    def add_source(
        self,
        *,
        title: str,
        content: str,
        kind: str = "note",
        summary: str | None = None,
        author: str | None = None,
        source_path: str | None = None,
        source_url: str | None = None,
        tags: Iterable[str] | str | None = None,
        summarize: bool = True,
    ) -> dict:
        title_value = _require_text(title, "title")
        content_value = _require_text(content, "content")
        kind_value = _normalize_kind(kind)
        tag_values = _normalize_tags(tags)
        digest = _content_hash(content_value)
        summary_value = _clean(summary)
        if summary_value is None:
            summary_value = summarize_text(content_value) if summarize else ""
        source_id = uuid.uuid4().hex
        now = _now()
        with self._connection() as conn:
            duplicate = conn.execute(
                "SELECT id, title FROM knowledge_sources WHERE content_hash = ?",
                (digest,),
            ).fetchone()
            if duplicate is not None:
                raise KnowledgeError(
                    f"同じ内容が登録済みです: {duplicate['id']} ({duplicate['title']})"
                )
            conn.execute(
                """
                INSERT INTO knowledge_sources (
                    id, title, kind, content, summary, author,
                    source_path, source_url, content_hash, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    source_id,
                    title_value,
                    kind_value,
                    content_value,
                    summary_value,
                    _clean(author),
                    _clean(source_path),
                    _clean(source_url),
                    digest,
                    now,
                    now,
                ),
            )
            for tag in tag_values:
                conn.execute(
                    "INSERT OR IGNORE INTO knowledge_tags (source_id, tag) VALUES (?, ?)",
                    (source_id, tag),
                )
            self._sync_fts(conn, source_id)
            row = conn.execute("SELECT * FROM knowledge_sources WHERE id = ?", (source_id,)).fetchone()
            return self._to_dict(conn, row, include_content=True)

    def get_source(self, ref: str) -> dict:
        with self._connection() as conn:
            row = self._resolve(conn, ref)
            return self._to_dict(conn, row, include_content=True)

    def update_source(
        self,
        ref: str,
        *,
        title: str = UNSET,
        kind: str = UNSET,
        content: str = UNSET,
        summary: str = UNSET,
        author: str = UNSET,
        source_url: str = UNSET,
        source_path: str = UNSET,
        summarize: bool = True,
    ) -> dict:
        with self._connection() as conn:
            row = self._resolve(conn, ref)
            source_id = row["id"]
            title_value = row["title"] if title is UNSET else _require_text(title, "title")
            kind_value = row["kind"] if kind is UNSET else _normalize_kind(kind)
            content_value = row["content"] if content is UNSET else _require_text(content, "content")
            digest = row["content_hash"]
            if content is not UNSET and content_value != row["content"]:
                digest = _content_hash(content_value)
                duplicate = conn.execute(
                    "SELECT id, title FROM knowledge_sources WHERE content_hash = ? AND id != ?",
                    (digest, source_id),
                ).fetchone()
                if duplicate is not None:
                    raise KnowledgeError(
                        f"同じ内容が登録済みです: {duplicate['id']} ({duplicate['title']})"
                    )
            if summary is not UNSET:
                summary_value = _clean(summary) or ""
            elif content is not UNSET and content_value != row["content"]:
                summary_value = summarize_text(content_value) if summarize else ""
            else:
                summary_value = row["summary"]
            author_value = row["author"] if author is UNSET else _clean(author)
            url_value = row["source_url"] if source_url is UNSET else _clean(source_url)
            path_value = row["source_path"] if source_path is UNSET else _clean(source_path)
            conn.execute(
                """
                UPDATE knowledge_sources
                SET title = ?, kind = ?, content = ?, summary = ?, author = ?,
                    source_url = ?, source_path = ?, content_hash = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    title_value,
                    kind_value,
                    content_value,
                    summary_value,
                    author_value,
                    url_value,
                    path_value,
                    digest,
                    _now(),
                    source_id,
                ),
            )
            self._sync_fts(conn, source_id)
            updated = conn.execute("SELECT * FROM knowledge_sources WHERE id = ?", (source_id,)).fetchone()
            return self._to_dict(conn, updated, include_content=True)

    def add_tags(self, ref: str, tags: Iterable[str] | str) -> dict:
        tag_values = _normalize_tags(tags)
        with self._connection() as conn:
            row = self._resolve(conn, ref)
            for tag in tag_values:
                conn.execute(
                    "INSERT OR IGNORE INTO knowledge_tags (source_id, tag) VALUES (?, ?)",
                    (row["id"], tag),
                )
            self._sync_fts(conn, row["id"])
            updated = conn.execute("SELECT * FROM knowledge_sources WHERE id = ?", (row["id"],)).fetchone()
            return self._to_dict(conn, updated, include_content=True)

    def remove_tags(self, ref: str, tags: Iterable[str] | str) -> dict:
        tag_values = _normalize_tags(tags)
        with self._connection() as conn:
            row = self._resolve(conn, ref)
            for tag in tag_values:
                conn.execute(
                    "DELETE FROM knowledge_tags WHERE source_id = ? AND tag = ?",
                    (row["id"], tag),
                )
            self._sync_fts(conn, row["id"])
            updated = conn.execute("SELECT * FROM knowledge_sources WHERE id = ?", (row["id"],)).fetchone()
            return self._to_dict(conn, updated, include_content=True)

    def list_tags(self) -> list[dict]:
        with self._connection() as conn:
            rows = conn.execute(
                "SELECT tag, COUNT(*) AS count FROM knowledge_tags GROUP BY tag ORDER BY count DESC, tag"
            ).fetchall()
            return [{"tag": row["tag"], "count": int(row["count"])} for row in rows]

    def list_sources(
        self,
        *,
        tag: str | None = None,
        kind: str | None = None,
        limit: int = 50,
    ) -> list[dict]:
        if limit < 1:
            raise KnowledgeError("limit は 1 以上で指定してください")
        clauses: list[str] = []
        params: list = []
        if tag:
            clauses.append(
                "EXISTS (SELECT 1 FROM knowledge_tags kt WHERE kt.source_id = s.id AND kt.tag = ?)"
            )
            params.append(_normalize_tag(tag))
        if kind:
            clauses.append("s.kind = ?")
            params.append(_normalize_kind(kind))
        where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
        with self._connection() as conn:
            rows = conn.execute(
                f"SELECT s.* FROM knowledge_sources s{where} "
                "ORDER BY s.updated_at DESC, s.rowid DESC LIMIT ?",
                (*params, limit),
            ).fetchall()
            return [self._to_dict(conn, row, include_content=False) for row in rows]

    def search(
        self,
        query: str,
        *,
        tag: str | None = None,
        kind: str | None = None,
        limit: int = 20,
    ) -> list[dict]:
        if limit < 1:
            raise KnowledgeError("limit は 1 以上で指定してください")
        if not query or not query.strip():
            raise KnowledgeError("検索語を指定してください")
        cleaned = query.strip()
        terms = [term for term in re.split(r"\s+", cleaned) if term]
        if not terms:
            raise KnowledgeError("検索語を指定してください")
        clauses: list[str] = []
        params: list = []
        if tag:
            clauses.append(
                "EXISTS (SELECT 1 FROM knowledge_tags kt WHERE kt.source_id = s.id AND kt.tag = ?)"
            )
            params.append(_normalize_tag(tag))
        if kind:
            clauses.append("s.kind = ?")
            params.append(_normalize_kind(kind))
        use_fts = all(len(term) >= 3 for term in terms) and len("".join(terms)) >= 3
        with self._connection() as conn:
            if use_fts:
                match_query = " AND ".join(
                    '"' + term.replace('"', '""') + '"' for term in terms
                )
                filter_sql = f" AND {' AND '.join(clauses)}" if clauses else ""
                sql = (
                    "SELECT s.*, snippet(knowledge_fts, 2, '【', '】', '…', 12) AS snippet, "
                    "bm25(knowledge_fts) AS rank "
                    "FROM knowledge_fts JOIN knowledge_sources s ON s.id = knowledge_fts.source_id "
                    f"WHERE knowledge_fts MATCH ?{filter_sql} "
                    "ORDER BY rank LIMIT ?"
                )
                rows = conn.execute(sql, (match_query, *params, limit)).fetchall()
            else:
                for term in terms:
                    pattern = _like_pattern(term)
                    clauses.append(
                        "(s.title LIKE ? ESCAPE '\\' OR s.content LIKE ? ESCAPE '\\' "
                        "OR s.summary LIKE ? ESCAPE '\\' "
                        "OR EXISTS (SELECT 1 FROM knowledge_tags kt WHERE kt.source_id = s.id "
                        "AND kt.tag LIKE ? ESCAPE '\\'))"
                    )
                    params.extend([pattern, pattern, pattern, pattern])
                where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
                rows = conn.execute(
                    f"SELECT s.*, NULL AS snippet, 0 AS rank FROM knowledge_sources s{where} "
                    "ORDER BY s.updated_at DESC, s.rowid DESC LIMIT ?",
                    (*params, limit),
                ).fetchall()
            results = []
            for row in rows:
                item = self._to_dict(conn, row, include_content=False)
                snippet = row["snippet"] or _excerpt(row["content"], terms[0])
                item["snippet"] = snippet
                item["rank"] = float(row["rank"]) if row["rank"] is not None else 0.0
                results.append(item)
            return results

    def ask(
        self,
        query: str,
        *,
        tag: str | None = None,
        kind: str | None = None,
        limit: int = 3,
    ) -> dict:
        if limit < 1:
            raise KnowledgeError("limit は 1 以上で指定してください")
        cleaned = (query or "").strip()
        if not cleaned:
            raise KnowledgeError("質問を指定してください")
        normalized_query = unicodedata.normalize("NFKC", cleaned).casefold()
        raw_terms = [term for term in normalized_query.split() if term]
        tokens = [
            token.casefold()
            for token in _TOKEN_RE.findall(unicodedata.normalize("NFKC", cleaned))
            if token.casefold() not in _STOPWORDS
        ]
        terms = list(dict.fromkeys([*raw_terms, *tokens])) or [normalized_query]
        candidates = self.search(cleaned, tag=tag, kind=kind, limit=max(limit * 3, 6))
        if not candidates:
            for token in sorted(tokens, key=len, reverse=True):
                candidates = self.search(token, tag=tag, kind=kind, limit=max(limit * 3, 6))
                if candidates:
                    break
        matches: list[dict] = []
        for candidate in candidates[: max(limit * 2, 6)]:
            source = self.get_source(candidate["id"])
            title = str(source.get("title") or "")
            title_text = title.casefold()
            tag_text = " ".join(source.get("tags") or []).casefold()
            summary_text = _plain_text(str(source.get("summary") or ""))
            content_text = _plain_text(str(source.get("content") or ""))
            sentences: list[str] = []
            for part in _SENTENCE_SPLIT.split(content_text):
                sentence = part.strip()
                if sentence and sentence not in sentences:
                    sentences.append(sentence)
            if summary_text:
                for part in _SENTENCE_SPLIT.split(summary_text):
                    sentence = part.strip()
                    if sentence and sentence not in sentences:
                        sentences.append(sentence)
            summary_source = summary_text.casefold()
            for sentence in sentences:
                lowered = sentence.casefold()
                matched = [term for term in terms if term in lowered]
                if not matched:
                    continue
                score = 3.0 * len(matched) + 2.0 * sum(lowered.count(term) for term in matched)
                if cleaned.casefold() in lowered:
                    score += 4.0
                if any(term in title_text for term in matched):
                    score += 2.0
                if any(term in tag_text for term in matched):
                    score += 1.0
                if summary_source and sentence.casefold() in summary_source:
                    score += 1.0
                if len(sentence) < 8:
                    score -= 1.0
                matches.append(
                    {
                        "sentence": sentence,
                        "source_id": source["id"],
                        "title": title,
                        "kind": source["kind"],
                        "tags": source.get("tags") or [],
                        "source_url": source.get("source_url"),
                        "score": round(score, 3),
                    }
                )
        matches.sort(key=lambda item: (-item["score"], len(item["sentence"])))
        selected: list[dict] = []
        seen: set[str] = set()
        for match in matches:
            key = re.sub(r"\s+", " ", match["sentence"]).strip().casefold()
            if key in seen:
                continue
            seen.add(key)
            selected.append(match)
            if len(selected) >= limit:
                break
        if not selected and candidates:
            for candidate in candidates[:limit]:
                summary = str(candidate.get("summary") or "").strip()
                snippet = summary or str(candidate.get("snippet") or "").strip()
                if not snippet:
                    continue
                selected.append(
                    {
                        "sentence": snippet,
                        "source_id": candidate["id"],
                        "title": candidate.get("title") or "",
                        "kind": candidate.get("kind") or "",
                        "tags": candidate.get("tags") or [],
                        "source_url": candidate.get("source_url"),
                        "score": 0.0,
                    }
                )
        citations: list[dict] = []
        seen_sources: set[str] = set()
        for match in selected:
            if match["source_id"] in seen_sources:
                continue
            seen_sources.add(match["source_id"])
            citations.append(
                {
                    "id": match["source_id"],
                    "title": match["title"],
                    "kind": match["kind"],
                    "tags": match["tags"],
                    "source_url": match["source_url"],
                }
            )
        return {
            "query": cleaned,
            "found": bool(selected),
            "answer": " ".join(match["sentence"] for match in selected) if selected else "",
            "matches": selected,
            "citations": citations,
            "searched": len(candidates),
        }

    def stats(self) -> dict:
        with self._connection() as conn:
            total_row = conn.execute(
                "SELECT COUNT(*) AS total, COALESCE(SUM(LENGTH(content)), 0) AS chars, "
                "SUM(CASE WHEN summary != '' THEN 1 ELSE 0 END) AS summarized "
                "FROM knowledge_sources"
            ).fetchone()
            by_kind = {
                row["kind"]: int(row["count"])
                for row in conn.execute(
                    "SELECT kind, COUNT(*) AS count FROM knowledge_sources GROUP BY kind ORDER BY kind"
                ).fetchall()
            }
            top_tags = [
                {"tag": row["tag"], "count": int(row["count"])}
                for row in conn.execute(
                    "SELECT tag, COUNT(*) AS count FROM knowledge_tags "
                    "GROUP BY tag ORDER BY count DESC, tag LIMIT 10"
                ).fetchall()
            ]
            return {
                "total": int(total_row["total"]),
                "total_chars": int(total_row["chars"]),
                "with_summary": int(total_row["summarized"] or 0),
                "by_kind": by_kind,
                "top_tags": top_tags,
            }

    def export_markdown(
        self,
        out_dir: str | Path,
        *,
        ref: str | None = None,
        tag: str | None = None,
        kind: str | None = None,
    ) -> list[dict]:
        with self._connection() as conn:
            if ref:
                rows = [self._resolve(conn, ref)]
            else:
                clauses: list[str] = []
                params: list = []
                if tag:
                    clauses.append(
                        "EXISTS (SELECT 1 FROM knowledge_tags kt WHERE kt.source_id = s.id AND kt.tag = ?)"
                    )
                    params.append(_normalize_tag(tag))
                if kind:
                    clauses.append("s.kind = ?")
                    params.append(_normalize_kind(kind))
                where = f" WHERE {' AND '.join(clauses)}" if clauses else ""
                rows = conn.execute(
                    f"SELECT s.* FROM knowledge_sources s{where} "
                    "ORDER BY s.created_at, s.rowid",
                    params,
                ).fetchall()
            sources = [self._to_dict(conn, row, include_content=True) for row in rows]

        target = Path(out_dir).expanduser()
        target.mkdir(parents=True, exist_ok=True)
        written: list[dict] = []
        for source in sources:
            filename = f"{_slugify(source['title'])}-{source['id'][:8]}.md"
            path = target / filename
            lines = ["---", f"title: {json.dumps(source['title'], ensure_ascii=False)}"]
            lines.append(f"kind: {source['kind']}")
            lines.append(f"tags: {json.dumps(source['tags'], ensure_ascii=False)}")
            lines.append(f"id: {source['id']}")
            if source.get("author"):
                lines.append(f"author: {json.dumps(source['author'], ensure_ascii=False)}")
            if source.get("source_url"):
                lines.append(f"source: {json.dumps(source['source_url'], ensure_ascii=False)}")
            lines.append(f"created: {source['created_at']}")
            lines.append(f"updated: {source['updated_at']}")
            lines.append("---")
            lines.append("")
            lines.append(f"# {source['title']}")
            lines.append("")
            if source.get("summary"):
                lines.append("## 要約")
                lines.append("")
                lines.append(source["summary"])
                lines.append("")
            lines.append("## 内容")
            lines.append("")
            lines.append(source["content"])
            lines.append("")
            payload = "\n".join(lines)
            handle, temp_name = tempfile.mkstemp(dir=str(target), prefix=".knowledge-", suffix=".tmp")
            try:
                with os.fdopen(handle, "w", encoding="utf-8") as temp:
                    temp.write(payload)
                os.replace(temp_name, path)
            except BaseException:
                if os.path.exists(temp_name):
                    os.unlink(temp_name)
                raise
            written.append({"id": source["id"], "title": source["title"], "path": str(path)})
        return written

    def import_file(
        self,
        path: str | Path,
        *,
        title: str | None = None,
        kind: str | None = None,
        tags: Iterable[str] | str | None = None,
        summarize: bool = True,
    ) -> dict:
        file_path = Path(path).expanduser()
        if not file_path.exists() or not file_path.is_file():
            raise KnowledgeError(f"ファイルが見つかりません: {file_path}")
        suffix = file_path.suffix.lower()
        if suffix not in SUPPORTED_IMPORT_SUFFIXES:
            raise KnowledgeError(
                f"未対応のファイル形式です: {suffix or '(拡張子なし)'} "
                f"（対応: {', '.join(SUPPORTED_IMPORT_SUFFIXES)}）"
            )
        combined_tags = _normalize_tags(tags)
        if suffix == ".pdf":
            content = _extract_pdf_text(file_path)
            inferred_kind = "pdf"
            title_value = title or file_path.stem
        else:
            try:
                text = file_path.read_text(encoding="utf-8-sig")
            except UnicodeDecodeError as exc:
                raise KnowledgeError(f"テキストを UTF-8 として読み込めません: {file_path.name}") from exc
            meta: dict[str, str] = {}
            if suffix in (".md", ".markdown"):
                text, meta = _parse_frontmatter(text)
                combined_tags = _normalize_tags([*combined_tags, *_frontmatter_tags(meta)])
            content = text.strip()
            if not content:
                raise KnowledgeError(f"ファイルが空です: {file_path.name}")
            inferred_kind = "note"
            title_value = title or meta.get("title") or _markdown_title(text, file_path.stem)
        return self.add_source(
            title=title_value,
            content=content,
            kind=kind or inferred_kind,
            source_path=str(file_path.resolve()),
            tags=combined_tags,
            summarize=summarize,
        )

    def import_path(
        self,
        path: str | Path,
        *,
        recursive: bool = False,
        kind: str | None = None,
        tags: Iterable[str] | str | None = None,
        summarize: bool = True,
    ) -> list[dict]:
        target = Path(path).expanduser()
        if not target.exists():
            raise KnowledgeError(f"パスが見つかりません: {target}")
        if target.is_file():
            source = self.import_file(target, kind=kind, tags=tags, summarize=summarize)
            return [{"path": str(target.resolve()), "id": source["id"], "title": source["title"]}]
        candidates = target.rglob("*") if recursive else target.iterdir()
        files = sorted(
            candidate
            for candidate in candidates
            if candidate.is_file()
            and not candidate.name.startswith(".")
            and candidate.suffix.lower() in SUPPORTED_IMPORT_SUFFIXES
        )
        results: list[dict] = []
        for file_path in files:
            try:
                source = self.import_file(file_path, kind=kind, tags=tags, summarize=summarize)
                results.append(
                    {"path": str(file_path.resolve()), "id": source["id"], "title": source["title"]}
                )
            except KnowledgeError as error:
                results.append({"path": str(file_path.resolve()), "error": str(error)})
        return results
