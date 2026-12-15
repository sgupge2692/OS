"""試験問題生成 CLI。"""

from __future__ import annotations

import argparse
import json
from pathlib import Path

from core.config import Settings
from core.exam_generator import (
    ExamError,
    discover_sources,
    generate_exam,
    read_source,
    render_markdown,
    weakness_analysis,
    write_exam,
)


def add_exam_parser(sub: argparse._SubParsersAction) -> None:
    exam = sub.add_parser("exam", help="ノート・過去問から試験問題を生成する")
    exam_sub = exam.add_subparsers(dest="exam_command", required=True)
    generate = exam_sub.add_parser("generate", help="問題・解答・解説を生成する")
    generate.add_argument("course", help="科目名または slug")
    generate.add_argument(
        "--notes",
        type=Path,
        action="append",
        help="ノート Markdown（複数指定可。省略時は notes/ を自動探索）",
    )
    generate.add_argument(
        "--past-exam",
        type=Path,
        dest="past_exams",
        action="append",
        help="過去問テキスト（複数指定可。省略時は exams/ を自動探索）",
    )
    generate.add_argument("--limit", type=int, default=30, help="最大問題数 (既定: 30)")
    generate.add_argument("--days", type=int, default=14, help="弱点候補の集計日数 (既定: 14)")
    generate.add_argument("--no-weakness", action="store_true", help="弱点候補を付けない")
    generate.add_argument("--out", type=Path, help="保存先 (.md または .json)")
    generate.add_argument("--force", action="store_true", help="既存の出力先を上書きする")
    generate.add_argument("--json", action="store_true", help="標準出力を JSON にする")


def run_exam(args: argparse.Namespace, settings: Settings) -> int:
    sources = discover_sources(
        settings,
        args.course,
        notes=args.notes,
        past_exams=args.past_exams,
    )
    notes = [(path.name, read_source(path)) for path in sources["notes"]]
    past = [(path.name, read_source(path)) for path in sources["past_exams"]]
    exam = generate_exam(
        course=sources["course"],
        notes=notes,
        past_exams=past,
        limit=args.limit,
    )
    weakness = None
    if not args.no_weakness:
        weakness = weakness_analysis(
            settings,
            course=sources["course"],
            exam=exam,
            days=args.days,
        )
    if args.out:
        target = write_exam(args.out, exam, weakness, force=args.force)
        if args.json:
            print(json.dumps({"exam": exam, "weakness": weakness, "path": str(target)}, ensure_ascii=False))
        else:
            print(f"保存しました: {target}")
            print(f"問題数: {exam['counts']['questions']}")
            for warning in exam.get("warnings") or []:
                print(f"警告: {warning}")
        return 0
    if args.json:
        print(json.dumps({"exam": exam, "weakness": weakness}, ensure_ascii=False))
    else:
        print(render_markdown(exam, weakness))
    return 0


def exam_error_message(error: ExamError) -> str:
    return str(error)
