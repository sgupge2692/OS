"""Knowledge Management の Skill。"""

from __future__ import annotations

import sys
from pathlib import Path

if __package__ in (None, ""):
    sys.path.insert(0, str(Path(__file__).resolve().parents[2]))

from core.config import load_settings  # noqa: E402
from core.knowledge import UNSET, KnowledgeError, KnowledgeStore  # noqa: E402
from core.skill import SkillContext, SkillResult, skill  # noqa: E402

ACTIONS = (
    "add",
    "import",
    "list",
    "search",
    "ask",
    "show",
    "update",
    "tag",
    "tags",
    "stats",
    "export",
)


def _store(context: SkillContext, *, readonly: bool = False) -> KnowledgeStore:
    settings = context.settings or load_settings()
    return KnowledgeStore(settings.data_root / "knowledge.db", readonly=readonly)


@skill(
    "knowledge.base",
    "0.1.0",
    "ローカルの知識ソースを登録・検索・タグ管理・要約・Obsidian向けに書き出す",
    capabilities=("knowledge", "search", "tags", "summary", "obsidian", "import"),
    risk_level="low",
    input_schema={
        "action": "add/import/list/search/ask/show/update/tag/tags/stats/export",
        "title": "タイトル（add・update）",
        "content": "本文（add・update）",
        "kind": "note/article/pdf/book/video/youtube/other",
        "summary": "要約（add・update、未指定ならローカル抽出）",
        "author": "著者",
        "source_path": "ローカルパス",
        "source_url": "元URL",
        "tags": "タグ（配列またはカンマ区切り）",
        "summarize": "要約を自動生成する（既定 true）",
        "source": "ソースID / ID前方一致 / タイトル",
        "query": "検索語（search）",
        "tag": "タグで絞り込む（list/search/export）",
        "limit": "件数（既定 20〜50）",
        "add": "追加するタグ（tag）",
        "remove": "削除するタグ（tag）",
        "out": "書き出し先ディレクトリ（export）",
        "path": "取り込み元ファイル/ディレクトリ（import）",
        "recursive": "ディレクトリを再帰的に取り込む（import）",
    },
    output_schema={
        "source": "知識ソース",
        "sources": "知識ソース一覧",
        "results": "検索結果",
        "answer": "出典付きの抜粋回答（ask）",
        "tags": "タグ一覧",
        "stats": "統計",
        "exported": "書き出したファイル",
        "imported": "取り込み結果",
    },
)
def run(payload: dict, context: SkillContext) -> SkillResult:
    action = payload.get("action")
    if action not in ACTIONS:
        raise KnowledgeError(f"不正な action です: {action}")
    write_actions = {"add", "import", "update", "tag"}
    store = _store(context, readonly=action not in write_actions)
    settings = context.settings or load_settings()

    if action == "add":
        source = store.add_source(
            title=payload.get("title", ""),
            content=payload.get("content", ""),
            kind=payload.get("kind", "note"),
            summary=payload.get("summary"),
            author=payload.get("author"),
            source_path=payload.get("source_path"),
            source_url=payload.get("source_url"),
            tags=payload.get("tags"),
            summarize=bool(payload.get("summarize", True)),
        )
        return SkillResult(outputs={"source": source})

    if action == "import":
        results = store.import_path(
            payload.get("path", ""),
            recursive=bool(payload.get("recursive", False)),
            kind=payload.get("kind"),
            tags=payload.get("tags"),
            summarize=bool(payload.get("summarize", True)),
        )
        errors = [f"{item['path']}: {item['error']}" for item in results if "error" in item]
        imported = [item for item in results if "error" not in item]
        return SkillResult(
            outputs={"imported": imported, "results": results},
            warnings=errors,
        )

    if action == "list":
        sources = store.list_sources(
            tag=payload.get("tag"),
            kind=payload.get("kind"),
            limit=int(payload.get("limit", 50)),
        )
        return SkillResult(outputs={"sources": sources})

    if action == "ask":
        result = store.ask(
            payload.get("query", ""),
            tag=payload.get("tag"),
            kind=payload.get("kind"),
            limit=int(payload.get("limit", 3)),
        )
        return SkillResult(outputs=result)

    if action == "search":
        results = store.search(
            payload.get("query", ""),
            tag=payload.get("tag"),
            kind=payload.get("kind"),
            limit=int(payload.get("limit", 20)),
        )
        return SkillResult(outputs={"results": results})

    if action == "show":
        return SkillResult(outputs={"source": store.get_source(payload.get("source", ""))})

    if action == "update":
        source = store.update_source(
            payload.get("source", ""),
            title=payload.get("title", UNSET),
            kind=payload.get("kind", UNSET),
            content=payload.get("content", UNSET),
            summary=payload.get("summary", UNSET),
            author=payload.get("author", UNSET),
            source_url=payload.get("source_url", UNSET),
            source_path=payload.get("source_path", UNSET),
            summarize=bool(payload.get("summarize", True)),
        )
        return SkillResult(outputs={"source": source})

    if action == "tag":
        source = store.add_tags(payload.get("source", ""), payload.get("add") or [])
        if payload.get("remove"):
            source = store.remove_tags(source["id"], payload["remove"])
        return SkillResult(outputs={"source": source})

    if action == "tags":
        return SkillResult(outputs={"tags": store.list_tags()})

    if action == "stats":
        return SkillResult(outputs={"stats": store.stats()})

    if action == "export":
        out_dir = payload.get("out") or settings.data_root / "knowledge_export"
        exported = store.export_markdown(
            out_dir,
            ref=payload.get("source"),
            tag=payload.get("tag"),
            kind=payload.get("kind"),
        )
        return SkillResult(outputs={"exported": exported})

    raise KnowledgeError(f"未対応の action です: {action}")


SKILL_SPEC = run.skill_spec  # type: ignore[attr-defined]
