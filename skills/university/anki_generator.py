#!/usr/bin/env python3
"""Anki Generator

要約 JSON または Markdown ノートから、Anki に取り込める候補カードを TSV で出力する。
自動生成カードは候補であり、最終選択はユーザーが行う。Anki への自動書き込みはしない。

出力列:
    Front<TAB>Back<TAB>Tags<TAB>Reference

使い方:
    python skills/university/anki_generator.py <summary.json>
    python skills/university/anki_generator.py <note.md> --style cloze
    python skills/university/anki_generator.py <summary.json> --out-dir <folder>
    python skills/university/anki_generator.py <summary.json> --force
    python skills/university/anki_generator.py <summary.json> --json
"""

from __future__ import annotations

import argparse
import json
import os
import re
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.skill import SkillContext, SkillResult, skill  # noqa: E402

BACKEND = "anki-v1"
STYLES = ("qa", "cloze", "both")
NOTE_POINT_RE = re.compile(r"^- \*\*(\d{2}:\d{2}:\d{2})\*\* (.+)$")
NOTE_KEYWORD_RE = re.compile(r"^- (.+?) \((\d+)\)$")
NOTE_SOURCE_RE = re.compile(r"^- 元ファイル: `(.+)`$")
NOTE_COURSE_RE = re.compile(r"^- 科目: (.+)$")
NOTES_DIR_NAMES = {"notes", "ノート"}


class AnkiError(Exception):
    """Anki カード候補の生成または出力の失敗。"""


class OutputExistsError(AnkiError):
    """既存の TSV を上書きしようとした。"""


@dataclass(frozen=True)
class AnkiCard:
    front: str
    back: str
    tags: str
    reference: str
    style: str

    def to_dict(self) -> dict:
        return {
            "front": self.front,
            "back": self.back,
            "tags": self.tags,
            "reference": self.reference,
            "style": self.style,
        }

    def to_tsv(self) -> str:
        return "\t".join(
            _tsv_field(value) for value in (self.front, self.back, self.tags, self.reference)
        )


@dataclass(frozen=True)
class AnkiResult:
    source_path: Path
    output_path: Path
    cards: tuple[AnkiCard, ...]
    warnings: tuple[str, ...] = ()
    skipped: bool = False

    def to_dict(self) -> dict:
        return {
            "source_path": str(self.source_path),
            "output_path": str(self.output_path),
            "card_count": len(self.cards),
            "cards": [card.to_dict() for card in self.cards],
            "warnings": list(self.warnings),
            "skipped": self.skipped,
        }


def _tsv_field(value: str) -> str:
    return re.sub(r"[\t\r\n]+", " ", str(value)).strip()


def _normalize(value: str) -> str:
    normalized = unicodedata.normalize("NFKC", value).casefold()
    return re.sub(r"\s+", " ", normalized).strip()


def _sanitize_tag(value: str) -> str:
    return re.sub(r"\s+", "_", unicodedata.normalize("NFKC", value).strip())


def _infer_course(path: Path) -> str | None:
    if path.parent.name in NOTES_DIR_NAMES:
        return path.parent.parent.name
    if path.parent.name in {"transcripts", "文字起こし"}:
        return path.parent.parent.name
    return None


def default_out_dir(source: Path) -> Path:
    if source.parent.name in NOTES_DIR_NAMES:
        return source.parent.parent / "anki"
    if source.parent.name in {"transcripts", "文字起こし"}:
        return source.parent.parent / "anki"
    return source.parent / "anki"


def _output_stem(source: Path) -> str:
    name = source.name
    if name.endswith(".summary.json"):
        return name[: -len(".summary.json")]
    return source.stem


def _load_json_source(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as e:
        raise AnkiError(f"要約 JSON を読めません: {path}: {e}") from e
    if not isinstance(data, dict):
        raise AnkiError(f"要約 JSON の形式が不正です: {path}")
    points = data.get("key_points")
    if not isinstance(points, list) or not points:
        raise AnkiError(f"要約 JSON に要点がありません: {path}")
    return {
        "source": str(data.get("source") or path.name),
        "course": data.get("course") or _infer_course(path),
        "keywords": _normalize_keywords(data.get("keywords")),
        "points": _normalize_points(points),
    }


def _normalize_keywords(value) -> list[str]:
    if not isinstance(value, list):
        return []
    keywords: list[str] = []
    for item in value:
        if isinstance(item, dict):
            term = str(item.get("term", "")).strip()
        else:
            term = str(item).strip()
        if term and term not in keywords:
            keywords.append(term)
    return keywords


def _normalize_points(points) -> list[dict]:
    normalized: list[dict] = []
    for point in points:
        if not isinstance(point, dict):
            continue
        text = str(point.get("text", "")).strip()
        if not text:
            continue
        timestamp = str(point.get("timestamp", "")).strip() or "??:??:??"
        normalized.append({"timestamp": timestamp, "text": text})
    if not normalized:
        raise AnkiError("カード候補にできる要点がありません")
    return normalized


def _load_note_source(path: Path) -> dict:
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise AnkiError(f"ノートを読めません: {path}: {e}") from e

    source_name = path.name
    course = _infer_course(path)
    keywords: list[str] = []
    points: list[dict] = []
    section: str | None = None

    for raw_line in text.splitlines():
        line = raw_line.strip()
        match = NOTE_SOURCE_RE.match(line)
        if match:
            source_name = match.group(1)
            continue
        match = NOTE_COURSE_RE.match(line)
        if match:
            course = match.group(1).strip()
            continue
        if line.startswith("## "):
            section = line[3:].strip()
            continue
        if section in {"要点", "抜粋"}:
            match = NOTE_POINT_RE.match(line)
            if match:
                points.append({"timestamp": match.group(1), "text": match.group(2).strip()})
        elif section == "キーワード":
            match = NOTE_KEYWORD_RE.match(line)
            if match and match.group(1).strip() not in keywords:
                keywords.append(match.group(1).strip())

    return {
        "source": source_name,
        "course": course,
        "keywords": keywords,
        "points": _normalize_points(points),
    }


def _load_source(path: Path) -> dict:
    if path.suffix.lower() == ".json":
        return _load_json_source(path)
    if path.suffix.lower() in {".md", ".markdown"}:
        return _load_note_source(path)
    raise AnkiError(f"要約 JSON または Markdown ノートを指定してください: {path}")


def _find_term(text: str, keywords: list[str]) -> tuple[int, int, str] | None:
    ordered = sorted(keywords, key=lambda term: (-len(term), term))
    for term in ordered:
        match = re.search(re.escape(term), text, re.IGNORECASE)
        if match:
            return match.start(), match.end(), term
    return None


def _tags(course: str | None, style: str) -> str:
    tags = ["anki", "university", style]
    if course:
        sanitized = _sanitize_tag(course)
        if sanitized:
            tags.append(sanitized)
    return " ".join(dict.fromkeys(tags))


def generate_cards(
    source: str | Path,
    *,
    out_dir: str | Path | None = None,
    style: str = "qa",
    force: bool = False,
) -> AnkiResult:
    path = Path(source).expanduser()
    if not path.exists():
        raise AnkiError(f"入力ファイルが見つかりません: {path}")
    if not path.is_file():
        raise AnkiError(f"入力がファイルではありません: {path}")
    if style not in STYLES:
        raise AnkiError(f"style は {', '.join(STYLES)} から指定してください")

    data = _load_source(path)
    keywords = data["keywords"]
    course = data["course"]
    source_name = data["source"]
    warnings: list[str] = []
    cards: list[AnkiCard] = []
    seen: set[tuple[str, str, str]] = set()

    for point in data["points"]:
        text = point["text"]
        timestamp = point["timestamp"]
        found = _find_term(text, keywords)
        if found is None:
            warnings.append(f"キーワードが見つからない要点をスキップ: {timestamp}")
            continue
        start, end, term = found
        reference = f"{source_name}#{timestamp}"
        styles = ("qa", "cloze") if style == "both" else (style,)
        for card_style in styles:
            if card_style == "qa":
                front = f"{text[:start]}_____{text[end:]}"
                back = term
            else:
                front = f"{text[:start]}{{{{c1::{term}}}}}{text[end:]}"
                back = ""
            key = (card_style, _normalize(front), _normalize(back))
            if key in seen:
                continue
            seen.add(key)
            cards.append(
                AnkiCard(
                    front=front,
                    back=back,
                    tags=_tags(course, card_style),
                    reference=reference,
                    style=card_style,
                )
            )

    if not cards:
        raise AnkiError("カード候補を作れません（要点にキーワードが含まれていません）")

    destination = Path(out_dir).expanduser() if out_dir is not None else default_out_dir(path)
    output_path = destination / f"{_output_stem(path)}.tsv"
    if not force and output_path.exists():
        raise OutputExistsError(
            f"Anki TSV が既に存在します（上書きするには --force）: {output_path}"
        )

    content = "\n".join(card.to_tsv() for card in cards) + "\n"
    _atomic_write_text(output_path, content)
    return AnkiResult(
        source_path=path,
        output_path=output_path,
        cards=tuple(cards),
        warnings=tuple(warnings),
    )


def _atomic_write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(temp_name, path)
    except Exception:
        try:
            os.unlink(temp_name)
        except FileNotFoundError:
            pass
        raise


@skill(
    "university.anki",
    "0.1.0",
    "要約またはノートから Anki の Q/A・cloze 候補を TSV 出力する",
    capabilities=("university", "anki", "review", "tsv", "cards"),
    risk_level="low",
    input_schema={
        "source": "要約 JSON または Markdown ノートのパス（必須）",
        "out_dir": "出力先（任意）",
        "style": "qa/cloze/both（任意、既定 qa）",
        "force": "既存出力を上書きする（任意、既定 false）",
    },
    output_schema={"output_path": "TSV のパス", "card_count": "カード候補数"},
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    source = payload.get("source")
    if not source:
        raise AnkiError("payload.source は必須です")

    result = generate_cards(
        source,
        out_dir=payload.get("out_dir"),
        style=payload.get("style", "qa"),
        force=bool(payload.get("force", False)),
    )
    return SkillResult(outputs=result.to_dict(), warnings=list(result.warnings))


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="要約またはノートから Anki 候補 TSV を生成する")
    parser.add_argument("source", type=Path, help="要約 JSON または Markdown ノート")
    parser.add_argument("--out-dir", type=Path, help="出力先 (既定: notes の隣の anki)")
    parser.add_argument(
        "--style",
        choices=STYLES,
        default="qa",
        help="カード形式 (既定: qa)",
    )
    parser.add_argument("--force", action="store_true", help="既存 TSV を上書きする")
    parser.add_argument("--json", action="store_true", help="結果を JSON で出力する")
    args = parser.parse_args(argv)

    try:
        result = generate_cards(
            args.source,
            out_dir=args.out_dir,
            style=args.style,
            force=args.force,
        )
    except (AnkiError, OSError) as e:
        print(f"エラー: {e}", file=sys.stderr)
        return 1

    if args.json:
        print(json.dumps(result.to_dict(), ensure_ascii=False))
    else:
        print(f"Anki TSV: {result.output_path}")
        print(f"カード候補: {len(result.cards)}")
        for warning in result.warnings:
            print(f"警告: {warning}", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
