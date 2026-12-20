"""pytest出力から失敗テスト・エラー箇所・関連コードを抽出する。

LLM を使わず決定的に解析し、Coding Agent の修正ループへ安全な構造化情報を渡す。
ワークスペース外のファイルは読まず、秘密情報らしき値を伏せる。
"""

from __future__ import annotations

import hashlib
import re
from pathlib import Path

MIN_SNIPPET_RADIUS = 2
MAX_SNIPPET_RADIUS = 5
MAX_SNIPPET_LINES = 12
MAX_SNIPPETS_PER_FAILURE = 5
MAX_ERROR_CHARS = 300
MAX_SOURCE_BYTES = 24_000
SKIP_SNIPPET_PARTS = {".git", ".venv", "node_modules", "__pycache__"}

_FAILED_SUMMARY_RE = re.compile(r"^(FAILED|ERROR)\s+(\S+)(?:\s+-\s+(.*))?$")
_SECTION_RE = re.compile(r"^_{3,}\s+(.+?)\s+_{3,}$")
_LOCATION_RE = re.compile(r"^([^\s:]+\.py):(\d+):\s*(.*)$")
_FRAME_FILE_RE = re.compile(r'^\s*File "([^"]+)", line (\d+), in (.+)$')
_EXCEPTION_RE = re.compile(r"^([A-Za-z_][\w.]*(?:Error|Exception|Warning|Exit))(?::\s*(.*))?$")
_SECRET_LINE_RE = re.compile(
    r"(?i)\b(api[_-]?key|password|passwd|secret|token)\b(\s*[:=]\s*)[\"']?[^\s\"']+[\"']?"
)


def _redact(text: str) -> str:
    return _SECRET_LINE_RE.sub(r"\1\2[REDACTED]", text)


def _clip(text: str, limit: int) -> str:
    text = text.strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"


def _display_path(raw: str, workspace: Path) -> str:
    path = Path(raw)
    try:
        if not path.is_absolute():
            candidate = (workspace / path).resolve()
        else:
            candidate = path.resolve()
        return candidate.relative_to(workspace).as_posix()
    except (OSError, ValueError):
        return Path(raw).name


def _resolve_workspace_file(raw: str, workspace: Path) -> tuple[Path, str] | None:
    path = Path(raw)
    try:
        if path.is_absolute():
            candidate = path.resolve()
        else:
            candidate = (workspace / path).resolve()
        if not candidate.exists() and not path.is_absolute():
            matches = [
                item
                for item in workspace.rglob(path.name)
                if item.is_file()
                and not any(part in SKIP_SNIPPET_PARTS for part in item.parts)
            ]
            if len(matches) == 1:
                candidate = matches[0].resolve()
        relative = candidate.relative_to(workspace)
    except (OSError, ValueError):
        return None
    if any(part in SKIP_SNIPPET_PARTS for part in relative.parts):
        return None
    if not candidate.is_file() or candidate.stat().st_size > MAX_SOURCE_BYTES:
        return None
    return candidate, relative.as_posix()


def extract_code_snippet(
    workspace: Path,
    raw_path: str,
    line: int,
    *,
    radius: int = 3,
) -> dict | None:
    workspace = workspace.resolve()
    resolved = _resolve_workspace_file(raw_path, workspace)
    if resolved is None:
        return None
    candidate, relative = resolved
    radius = max(MIN_SNIPPET_RADIUS, min(radius, MAX_SNIPPET_RADIUS))
    try:
        lines = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    if not lines:
        return None
    line = max(1, min(int(line), len(lines)))
    start = max(1, line - radius)
    end = min(len(lines), line + radius, start + MAX_SNIPPET_LINES - 1)
    snippet = "\n".join(
        f"{number}: {_clip(_redact(lines[number - 1]), 200)}"
        for number in range(start, end + 1)
    )
    return {
        "path": relative,
        "line": line,
        "start_line": start,
        "end_line": end,
        "snippet": snippet,
    }


def _parse_error_text(text: str) -> tuple[str, str]:
    cleaned = _clip(_redact(text), MAX_ERROR_CHARS)
    if not cleaned:
        return "TestFailure", ""
    match = _EXCEPTION_RE.match(cleaned)
    if match:
        return match.group(1), _clip(match.group(2) or "", MAX_ERROR_CHARS)
    if ":" in cleaned:
        left, right = cleaned.split(":", 1)
        if re.fullmatch(r"[A-Za-z_][\w.]*", left.strip()):
            return left.strip(), _clip(right, MAX_ERROR_CHARS)
    return cleaned.split()[0], cleaned


def _new_entry(target: str, kind: str, message: str) -> dict:
    parts = target.split("::")
    file_name = parts[0]
    test_name = "::".join(parts[1:]) if len(parts) > 1 else file_name
    error_type, error_message = _parse_error_text(message)
    return {
        "kind": kind.lower(),
        "name": target,
        "test_name": test_name,
        "file": file_name,
        "line": None,
        "error_type": error_type,
        "message": error_message,
        "_frames": [],
        "_e_lines": [],
    }


def _match_entry(title: str, entries: list[dict]) -> dict | None:
    normalized = title.strip()
    short_name = normalized.split("::")[-1]
    for entry in entries:
        if entry.get("line") is not None:
            continue
        test_name = entry.get("test_name", "")
        if test_name == normalized or test_name.endswith(f"::{short_name}"):
            return entry
        if test_name.split("::")[-1] == short_name:
            return entry
    for entry in entries:
        if entry.get("test_name", "").split("::")[-1] == short_name:
            return entry
    return None


def _finalize_section(
    section: dict,
    entries: list[dict],
    workspace: Path,
) -> None:
    title = section["title"]
    entry = _match_entry(title, entries)
    locations = section["locations"]
    if entry is None:
        if not locations:
            return
        file_name = locations[-1][0]
        entry = _new_entry(f"{file_name}::{title}", "failed", "")
        entries.append(entry)
    terminal_location: tuple[str, int, str] | None = None
    for path, line, suffix in locations:
        if suffix and not suffix.startswith("in "):
            terminal_location = (path, line, suffix)
    if terminal_location is not None:
        entry["file"] = _display_path(terminal_location[0], workspace)
        entry["line"] = terminal_location[1]
        suffix = terminal_location[2].strip()
        if suffix:
            error_type, message = _parse_error_text(suffix)
            if error_type != "TestFailure" or not entry.get("message"):
                entry["error_type"] = error_type
                entry["message"] = message
    elif entry.get("line") is None and locations:
        fallback = locations[0]
        entry["file"] = _display_path(fallback[0], workspace)
        entry["line"] = fallback[1]
    if not entry.get("message"):
        e_lines = section["e_lines"]
        if e_lines:
            entry["message"] = _clip(_redact(e_lines[0]), MAX_ERROR_CHARS)
            if entry.get("error_type") in ("", "TestFailure"):
                error_type, message = _parse_error_text(e_lines[-1])
                entry["error_type"] = error_type
                if message:
                    entry["message"] = message
    frames = section["frames"] + [
        (path, line) for path, line, _suffix in locations
    ]
    for frame in frames:
        if frame not in entry["_frames"]:
            entry["_frames"].append(frame)
    for e_line in section["e_lines"]:
        entry["_e_lines"].append(e_line)


def _related_definition_snippets(
    workspace: Path,
    names: set[str],
    *,
    existing_paths: set[str],
    limit: int,
    radius: int,
) -> list[dict]:
    ignored = {
        "assert",
        "print",
        "len",
        "str",
        "int",
        "float",
        "bool",
        "list",
        "dict",
        "set",
        "tuple",
        "range",
        "sum",
        "min",
        "max",
        "open",
        "isinstance",
        "sorted",
    }
    wanted = sorted(
        name for name in names if name not in ignored and re.fullmatch(r"[A-Za-z_]\w*", name)
    )
    if not wanted:
        return []
    snippets: list[dict] = []
    pattern = re.compile(
        r"^\s*(?:async\s+)?(?:def|class)\s+(" + "|".join(map(re.escape, wanted)) + r")\b"
    )
    scanned = 0
    workspace = workspace.resolve()
    for path in sorted(workspace.rglob("*.py")):
        if len(snippets) + len(existing_paths) >= limit:
            break
        scanned += 1
        if scanned > 300:
            break
        try:
            relative = path.relative_to(workspace)
        except ValueError:
            continue
        if any(part in SKIP_SNIPPET_PARTS for part in relative.parts):
            continue
        rel_text = relative.as_posix()
        if rel_text in existing_paths or is_test_path(rel_text):
            continue
        if not path.is_file() or path.stat().st_size > MAX_SOURCE_BYTES:
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
        except OSError:
            continue
        for number, line in enumerate(lines, start=1):
            if pattern.match(line):
                snippet = extract_code_snippet(
                    workspace, rel_text, number, radius=radius
                )
                if snippet is not None:
                    snippets.append(snippet)
                    existing_paths.add(rel_text)
                break
    return snippets


def is_test_path(relative: str) -> bool:
    path = Path(relative)
    return (
        path.name.startswith("test_")
        or path.name.endswith("_test.py")
        or "tests" in path.parts
    )


def _find_test_line(workspace: Path, entry: dict) -> int | None:
    resolved = _resolve_workspace_file(str(entry.get("file") or ""), workspace)
    if resolved is None:
        return None
    candidate, _relative = resolved
    test_name = str(entry.get("test_name") or "").split("::")[-1].split("[")[0]
    if not test_name:
        return None
    try:
        lines = candidate.read_text(encoding="utf-8", errors="replace").splitlines()
    except OSError:
        return None
    pattern = re.compile(rf"^\s*(?:async\s+)?def\s+{re.escape(test_name)}\s*\(")
    for number, line in enumerate(lines, start=1):
        if pattern.match(line):
            return number
    return None


def analyze_test_failure(
    output: str,
    workspace: Path,
    *,
    max_failed_tests: int = 8,
    snippet_radius: int = 3,
) -> dict:
    workspace = workspace.resolve()
    lines = str(output or "").splitlines()
    entries: list[dict] = []
    seen_targets: set[str] = set()
    for raw in lines:
        match = _FAILED_SUMMARY_RE.match(raw.strip())
        if not match:
            continue
        kind, target, message = match.group(1), match.group(2), match.group(3) or ""
        if target in seen_targets:
            continue
        seen_targets.add(target)
        entries.append(_new_entry(target, kind, message))

    sections: list[dict] = []
    current: dict | None = None
    for raw in lines:
        stripped = raw.strip()
        section_match = _SECTION_RE.match(stripped)
        if section_match:
            if current is not None:
                sections.append(current)
            current = {"title": section_match.group(1).strip(), "locations": [], "e_lines": [], "frames": []}
            continue
        if current is None:
            continue
        if stripped.startswith("E ") or stripped == "E":
            current["e_lines"].append(stripped[2:].strip() if len(stripped) > 1 else "")
            continue
        frame_match = _FRAME_FILE_RE.match(raw)
        if frame_match:
            current["frames"].append((frame_match.group(1), int(frame_match.group(2))))
            continue
        location_match = _LOCATION_RE.match(stripped)
        if location_match:
            current["locations"].append(
                (location_match.group(1), int(location_match.group(2)), location_match.group(3).strip())
            )
    if current is not None:
        sections.append(current)
    for section in sections:
        _finalize_section(section, entries, workspace)

    limited = entries[:max_failed_tests]
    failed_tests: list[dict] = []
    for entry in limited:
        if entry.get("line") is None:
            inferred_line = _find_test_line(workspace, entry)
            if inferred_line is not None:
                entry["line"] = inferred_line
        frames = []
        if entry.get("line") is not None:
            frames.append((entry["file"], entry["line"]))
        frames.extend(entry.get("_frames", []))
        snippets: list[dict] = []
        seen_locations: set[tuple[str, int]] = set()
        for path, line in frames:
            if len(snippets) >= MAX_SNIPPETS_PER_FAILURE:
                break
            display = _display_path(str(path), workspace)
            key = (display, int(line))
            if key in seen_locations:
                continue
            seen_locations.add(key)
            snippet = extract_code_snippet(
                workspace, str(path), int(line), radius=snippet_radius
            )
            if snippet is not None and snippet not in snippets:
                snippets.append(snippet)
        if not snippets and entry.get("line") is None:
            test_file = entry.get("file", "")
            snippet = extract_code_snippet(workspace, test_file, 1, radius=2)
            if snippet is not None:
                snippets.append(snippet)
        call_names: set[str] = set()
        for text in [str(entry.get("message", ""))] + list(entry.get("_e_lines", [])):
            call_names.update(re.findall(r"\b([A-Za-z_]\w*)\s*\(", text))
        for snippet in snippets:
            call_names.update(re.findall(r"\b([A-Za-z_]\w*)\s*\(", snippet.get("snippet", "")))
        snippets.extend(
            _related_definition_snippets(
                workspace,
                call_names,
                existing_paths={item["path"] for item in snippets},
                limit=MAX_SNIPPETS_PER_FAILURE,
                radius=snippet_radius,
            )
        )
        snippets = snippets[:MAX_SNIPPETS_PER_FAILURE]
        failed_tests.append(
            {
                "kind": entry.get("kind", "failed"),
                "name": entry.get("name", ""),
                "test_name": entry.get("test_name", ""),
                "file": entry.get("file", ""),
                "line": entry.get("line"),
                "error_type": entry.get("error_type", "TestFailure"),
                "message": _clip(str(entry.get("message", "")), MAX_ERROR_CHARS),
                "related_snippets": snippets,
            }
        )
    signature_payload = "|".join(
        f"{item['name']}:{item['error_type']}:{item['message']}" for item in failed_tests
    )
    signature = hashlib.sha256(signature_payload.encode("utf-8")).hexdigest()[:16]
    summary_parts = []
    for item in failed_tests:
        location = f"{item['file']}:{item['line']}" if item.get("line") else item["file"]
        summary_parts.append(
            f"{item['name']} ({location}) {item['error_type']}: {item['message']}"
        )
    return {
        "failure_count": len(entries),
        "failed_tests": failed_tests,
        "analysis_complete": bool(failed_tests),
        "signature": signature,
        "summary": "; ".join(summary_parts),
        "raw_output_available": bool(str(output or "").strip()),
    }


def format_test_failure_analysis(analysis: dict, *, limit: int = 6000) -> str:
    lines = [
        f"失敗テスト分析: {analysis.get('failure_count', 0)} 件（signature={analysis.get('signature', '')}）"
    ]
    for item in analysis.get("failed_tests", []):
        location = f"{item.get('file', '')}:{item.get('line')}" if item.get("line") else item.get("file", "")
        lines.append(
            f"- {item.get('name', '')} ({location}) "
            f"{item.get('error_type', '')}: {item.get('message', '')}"
        )
        for snippet in item.get("related_snippets", []):
            lines.append(
                f"  関連コード {snippet.get('path')}:{snippet.get('start_line')}-"
                f"{snippet.get('end_line')}"
            )
            lines.append(snippet.get("snippet", ""))
    text = "\n".join(lines).strip()
    if len(text) <= limit:
        return text
    return text[:limit].rstrip() + "…"
