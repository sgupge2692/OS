"""Knowledge Management の CLI。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from core.config import Settings
from core.knowledge import KINDS, KnowledgeError, KnowledgeStore


def add_knowledge_parser(sub: argparse._SubParsersAction) -> None:
    knowledge = sub.add_parser("knowledge", help="知識ソースの登録・検索・タグ・書き出し")
    knowledge_sub = knowledge.add_subparsers(dest="knowledge_command", required=True)

    add = knowledge_sub.add_parser("add", help="知識ソースを登録する")
    add.add_argument("--title", required=True, help="タイトル")
    source = add.add_mutually_exclusive_group(required=True)
    source.add_argument("--content", help="本文（- で標準入力）")
    source.add_argument("--file", help="取り込むファイル（- で標準入力）")
    add.add_argument("--kind", choices=KINDS, help="種別（ファイル取り込み時は拡張子から推定）")
    add.add_argument("--author", help="著者")
    add.add_argument("--source-url", help="元URL")
    add.add_argument("--tag", action="append", default=[], help="タグ（複数指定可）")
    add.add_argument("--no-summary", action="store_true", help="要約を自動生成しない")
    add.add_argument("--json", action="store_true", help="JSON で出力する")

    import_parser = knowledge_sub.add_parser("import", help="ファイル/ディレクトリを取り込む")
    import_parser.add_argument("path", help="ファイルまたはディレクトリ")
    import_parser.add_argument("--recursive", action="store_true", help="再帰的に取り込む")
    import_parser.add_argument("--kind", choices=KINDS, help="種別を上書きする")
    import_parser.add_argument("--tag", action="append", default=[], help="タグ（複数指定可）")
    import_parser.add_argument("--no-summary", action="store_true", help="要約を自動生成しない")
    import_parser.add_argument("--json", action="store_true", help="JSON で出力する")

    list_parser = knowledge_sub.add_parser("list", help="知識ソース一覧")
    list_parser.add_argument("--tag", help="タグで絞り込む")
    list_parser.add_argument("--kind", choices=KINDS, help="種別で絞り込む")
    list_parser.add_argument("--limit", type=int, default=50, help="件数")
    list_parser.add_argument("--json", action="store_true", help="JSON で出力する")

    search = knowledge_sub.add_parser("search", help="全文検索")
    search.add_argument("query", help="検索語")
    search.add_argument("--tag", help="タグで絞り込む")
    search.add_argument("--kind", choices=KINDS, help="種別で絞り込む")
    search.add_argument("--limit", type=int, default=20, help="件数")
    search.add_argument("--json", action="store_true", help="JSON で出力する")

    ask = knowledge_sub.add_parser("ask", help="知識ソースから出典付きの抜粋回答を返す")
    ask.add_argument("query", help="質問・検索語")
    ask.add_argument("--tag", help="タグで絞り込む")
    ask.add_argument("--kind", choices=KINDS, help="種別で絞り込む")
    ask.add_argument("--limit", type=int, default=3, help="根拠文の最大件数")
    ask.add_argument("--json", action="store_true", help="JSON で出力する")

    show = knowledge_sub.add_parser("show", help="知識ソースの詳細")
    show.add_argument("source", help="ID / ID前方一致 / タイトル")
    show.add_argument("--json", action="store_true", help="JSON で出力する")

    edit = knowledge_sub.add_parser("edit", help="知識ソースを更新する")
    edit.add_argument("source", help="ID / ID前方一致 / タイトル")
    edit.add_argument("--title", help="タイトル")
    edit.add_argument("--kind", choices=KINDS, help="種別")
    edit.add_argument("--content", help="本文（- で標準入力）")
    edit.add_argument("--summary", help="要約（空文字で消去）")
    edit.add_argument("--author", help="著者")
    edit.add_argument("--source-url", help="元URL")
    edit.add_argument("--no-summary", action="store_true", help="本文変更時の要約再生成をしない")
    edit.add_argument("--json", action="store_true", help="JSON で出力する")

    tag = knowledge_sub.add_parser("tag", help="タグを追加・削除する")
    tag.add_argument("source", help="ID / ID前方一致 / タイトル")
    tag.add_argument("--add", action="append", default=[], help="追加するタグ")
    tag.add_argument("--remove", action="append", default=[], help="削除するタグ")
    tag.add_argument("--json", action="store_true", help="JSON で出力する")

    tags = knowledge_sub.add_parser("tags", help="タグ一覧")
    tags.add_argument("--json", action="store_true", help="JSON で出力する")

    stats = knowledge_sub.add_parser("stats", help="知識ソースの統計")
    stats.add_argument("--json", action="store_true", help="JSON で出力する")

    export = knowledge_sub.add_parser("export", help="Obsidian 向け Markdown を書き出す")
    export.add_argument("source", nargs="?", help="ID / ID前方一致 / タイトル（省略時は全件）")
    export.add_argument("--out", help="書き出し先ディレクトリ")
    export.add_argument("--tag", help="タグで絞り込む")
    export.add_argument("--kind", choices=KINDS, help="種別で絞り込む")
    export.add_argument("--json", action="store_true", help="JSON で出力する")


def _read_content(value: str) -> str:
    if value == "-":
        return sys.stdin.read()
    return value


def _print_source(source: dict) -> None:
    tags = ", ".join(source["tags"]) or "-"
    print(f"{source['id'][:8]} {source['title']} [{source['kind']}]")
    print(f"タグ: {tags}")
    if source.get("author"):
        print(f"著者: {source['author']}")
    if source.get("source_url"):
        print(f"URL: {source['source_url']}")
    if source.get("source_path"):
        print(f"パス: {source['source_path']}")
    if source.get("summary"):
        print(f"要約: {source['summary']}")
    if source.get("content"):
        print("---")
        print(source["content"])


def run_knowledge(args: argparse.Namespace, settings: Settings) -> int:
    write_actions = {"add", "import", "edit", "tag"}
    store = KnowledgeStore(
        settings.data_root / "knowledge.db",
        readonly=args.knowledge_command not in write_actions,
    )

    if args.knowledge_command == "add":
        if args.file:
            if args.file == "-":
                content = sys.stdin.read()
                source = store.add_source(
                    title=args.title,
                    content=content,
                    kind=args.kind or "note",
                    author=args.author,
                    source_url=args.source_url,
                    tags=args.tag,
                    summarize=not args.no_summary,
                )
            else:
                source = store.import_file(
                    args.file,
                    title=args.title,
                    kind=args.kind,
                    tags=args.tag,
                    summarize=not args.no_summary,
                )
        else:
            source = store.add_source(
                title=args.title,
                content=_read_content(args.content),
                kind=args.kind or "note",
                author=args.author,
                source_url=args.source_url,
                tags=args.tag,
                summarize=not args.no_summary,
            )
        if args.json:
            print(json.dumps(source, ensure_ascii=False))
        else:
            print(f"知識を登録: {source['title']} ({source['id'][:8]})")
            if source.get("summary"):
                print(f"要約: {source['summary']}")
        return 0

    if args.knowledge_command == "import":
        results = store.import_path(
            args.path,
            recursive=args.recursive,
            kind=args.kind,
            tags=args.tag,
            summarize=not args.no_summary,
        )
        if args.json:
            print(json.dumps(results, ensure_ascii=False))
        else:
            for item in results:
                if "error" in item:
                    print(f"エラー: {item['path']}: {item['error']}", file=sys.stderr)
                else:
                    print(f"取り込み: {item['title']} ({item['id'][:8]})")
        imported = [item for item in results if "error" not in item]
        return 0 if imported or not results else 2

    if args.knowledge_command == "list":
        sources = store.list_sources(tag=args.tag, kind=args.kind, limit=args.limit)
        if args.json:
            print(json.dumps(sources, ensure_ascii=False))
            return 0
        if not sources:
            print("知識ソースはありません")
            return 0
        for source in sources:
            tags = ",".join(source["tags"]) or "-"
            summary = source["summary"][:60]
            print(f"{source['id'][:8]} {source['title']} [{source['kind']}] {tags} {summary}")
        return 0

    if args.knowledge_command == "search":
        results = store.search(
            args.query,
            tag=args.tag,
            kind=args.kind,
            limit=args.limit,
        )
        if args.json:
            print(json.dumps(results, ensure_ascii=False))
            return 0
        if not results:
            print("該当する知識ソースはありません")
            return 0
        for item in results:
            tags = ",".join(item["tags"]) or "-"
            print(f"{item['id'][:8]} {item['title']} [{item['kind']}] {tags}")
            print(f"  {item['snippet']}")
        return 0

    if args.knowledge_command == "ask":
        answer = store.ask(
            args.query,
            tag=args.tag,
            kind=args.kind,
            limit=args.limit,
        )
        if args.json:
            print(json.dumps(answer, ensure_ascii=False))
            return 0
        if not answer["found"]:
            print("該当する知識ソースが見つかりませんでした")
            return 0
        print(answer["answer"])
        for citation in answer["citations"]:
            print(f"出典: {citation['title']} ({citation['id'][:8]})")
        return 0

    if args.knowledge_command == "show":
        source = store.get_source(args.source)
        if args.json:
            print(json.dumps(source, ensure_ascii=False))
        else:
            _print_source(source)
        return 0

    if args.knowledge_command == "edit":
        updates: dict = {}
        if args.title is not None:
            updates["title"] = args.title
        if args.kind is not None:
            updates["kind"] = args.kind
        if args.content is not None:
            updates["content"] = _read_content(args.content)
        if args.summary is not None:
            updates["summary"] = args.summary
        if args.author is not None:
            updates["author"] = args.author
        if args.source_url is not None:
            updates["source_url"] = args.source_url
        if not updates:
            raise KnowledgeError("更新項目を 1 つ以上指定してください")
        source = store.update_source(
            args.source,
            summarize=not args.no_summary,
            **updates,
        )
        if args.json:
            print(json.dumps(source, ensure_ascii=False))
        else:
            print(f"更新: {source['title']} ({source['id'][:8]})")
        return 0

    if args.knowledge_command == "tag":
        if not args.add and not args.remove:
            raise KnowledgeError("--add または --remove を指定してください")
        source = store.add_tags(args.source, args.add)
        if args.remove:
            source = store.remove_tags(source["id"], args.remove)
        if args.json:
            print(json.dumps(source, ensure_ascii=False))
        else:
            tags = ", ".join(source["tags"]) or "-"
            print(f"タグ更新: {source['title']} [{tags}]")
        return 0

    if args.knowledge_command == "tags":
        tags = store.list_tags()
        if args.json:
            print(json.dumps(tags, ensure_ascii=False))
            return 0
        if not tags:
            print("タグはありません")
            return 0
        for item in tags:
            print(f"{item['tag']} {item['count']}")
        return 0

    if args.knowledge_command == "stats":
        stats = store.stats()
        if args.json:
            print(json.dumps(stats, ensure_ascii=False))
            return 0
        print(f"ソース: {stats['total']} / 文字数: {stats['total_chars']} / 要約あり: {stats['with_summary']}")
        kinds = ", ".join(f"{kind}:{count}" for kind, count in stats["by_kind"].items()) or "-"
        print(f"種別: {kinds}")
        tags = ", ".join(f"{item['tag']}:{item['count']}" for item in stats["top_tags"]) or "-"
        print(f"タグ: {tags}")
        return 0

    if args.knowledge_command == "export":
        out_dir = Path(args.out).expanduser() if args.out else settings.data_root / "knowledge_export"
        exported = store.export_markdown(
            out_dir,
            ref=args.source,
            tag=args.tag,
            kind=args.kind,
        )
        if args.json:
            print(json.dumps(exported, ensure_ascii=False))
            return 0
        if not exported:
            print("書き出す知識ソースはありません")
            return 0
        print(f"書き出し: {len(exported)} 件 -> {out_dir}")
        for item in exported:
            print(item["path"])
        return 0

    raise KnowledgeError(f"未対応のコマンドです: {args.knowledge_command}")
