from __future__ import annotations

import json
from datetime import date

import pytest

from agents.main_agent import MainAgent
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
from core.study import StudyStore
from ryotaos.cli import main
from services.gui_server import dispatch
from skills.registry import build_registry

NOTES = """# OS 第3回

- 科目: OS

## 仮想記憶

- **ページフォールト**: 参照したページが物理メモリに存在しない状態。
- **TLB** はページテーブルのキャッシュである。
- スラッシングとは、ページの入れ替えが過多になり処理が進まない状態である。

<details>
<summary>文字起こし全文</summary>

- **00:00:10** これは文字起こし全文なので問題にしない。
</details>
"""

PAST = """Q: TLBとは何か。
A: ページテーブルのキャッシュ。
解説: アドレス変換を高速化する。

---

問: ページフォールトが起きたらどうなるか。
答: 必要なページを補助記憶から読み込む。
"""


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def prepare_course(tmp_path):
    cfg = settings(tmp_path)
    cfg.courses_file.write_text(
        json.dumps({"courses": [{"name": "OS", "slug": "os"}]}), encoding="utf-8"
    )
    course = cfg.data_root / "university" / "os"
    (course / "notes").mkdir(parents=True)
    (course / "exams").mkdir(parents=True)
    (course / "notes" / "note.md").write_text(NOTES, encoding="utf-8")
    (course / "exams" / "past.md").write_text(PAST, encoding="utf-8")
    return cfg, course


def test_generate_from_notes_and_past_exam():
    exam = generate_exam(
        course="OS",
        notes=[("note.md", NOTES)],
        past_exams=[("past.md", PAST)],
    )

    assert exam["backend"] == "exam-v1"
    assert exam["counts"]["questions"] >= 5
    assert exam["counts"]["by_kind"]["past_exam"] == 2
    assert exam["counts"]["by_kind"]["definition"] >= 2
    assert exam["counts"]["by_kind"]["term"] >= 1
    assert exam["counts"]["by_kind"]["cloze"] >= 1
    assert all(question["source"] for question in exam["questions"])
    assert all(question["answer"] for question in exam["questions"])
    assert all(question["explanation"] for question in exam["questions"])
    assert all(not item["answer"].startswith("、") for item in exam["questions"])
    assert any("TLB" in question["question"] for question in exam["questions"])
    assert not any("文字起こし全文" in question["question"] for question in exam["questions"])

    markdown = render_markdown(exam)
    assert "## 解答・解説" in markdown
    assert "出典:" in markdown
    assert "TLB" in markdown


def test_generate_deduplicates_and_limits():
    exam = generate_exam(
        course="OS",
        notes=[("a.md", NOTES), ("b.md", NOTES)],
        limit=3,
    )
    keys = {(q["question"], q["answer"]) for q in exam["questions"]}
    assert len(exam["questions"]) == 3
    assert len(keys) == 3


def test_generate_requires_usable_source():
    with pytest.raises(ExamError, match="指定"):
        generate_exam(course="OS")
    with pytest.raises(ExamError, match="生成できません"):
        generate_exam(course="OS", notes=[("empty.md", "ただの文章です。")])
    with pytest.raises(ExamError, match="過去問"):
        generate_exam(course="OS", past_exams=[("bad.md", "問題形式ではありません")])


def test_discover_sources_and_cli_json(tmp_path, capsys):
    cfg, _ = prepare_course(tmp_path)
    sources = discover_sources(cfg, "OS")
    assert [path.name for path in sources["notes"]] == ["note.md"]
    assert [path.name for path in sources["past_exams"]] == ["past.md"]
    assert read_source(sources["notes"][0]).startswith("# OS")

    assert main(["exam", "generate", "OS", "--json"], settings=cfg) == 0
    data = json.loads(capsys.readouterr().out)
    assert data["exam"]["course"] == "OS"
    assert data["exam"]["counts"]["questions"] >= 5
    assert data["weakness"]["basis"] == "study_analytics"
    assert not (cfg.data_root / "university" / "os" / "exams" / "generated").exists()


def test_cli_out_does_not_overwrite(tmp_path, capsys):
    cfg, _ = prepare_course(tmp_path)
    out = tmp_path / "questions.md"
    assert main(["exam", "generate", "OS", "--out", str(out)], settings=cfg) == 0
    first = out.read_text(encoding="utf-8")
    assert "## 問題" in first
    assert "## 解答・解説" in first

    assert main(["exam", "generate", "OS", "--out", str(out)], settings=cfg) == 2
    assert "既に存在" in capsys.readouterr().err
    assert out.read_text(encoding="utf-8") == first


def test_write_exam_json_and_force(tmp_path):
    cfg, _ = prepare_course(tmp_path)
    exam = generate_exam(course="OS", notes=[("note.md", NOTES)])
    out = tmp_path / "questions.json"
    write_exam(out, exam)
    data = json.loads(out.read_text(encoding="utf-8"))
    assert data["exam"]["course"] == "OS"
    assert data["weakness"] is None
    with pytest.raises(ExamError, match="既に存在"):
        write_exam(out, exam)
    write_exam(out, exam, force=True)


def test_weakness_uses_study_db_without_mutation(tmp_path):
    cfg, _ = prepare_course(tmp_path)
    store = StudyStore(cfg.data_root / "study.db")
    store.add_exam(course="OS", exam_on="2026-12-20", title="期末試験")
    store.add_task(
        course="OS",
        title="期限切れレポート",
        due_on="2026-12-14",
        priority="high",
    )
    before = (cfg.data_root / "study.db").read_bytes()
    exam = generate_exam(course="OS", notes=[("note.md", NOTES)])

    weakness = weakness_analysis(
        cfg,
        course="OS",
        exam=exam,
        days=7,
        today=date(2026, 12, 15),
    )
    after = (cfg.data_root / "study.db").read_bytes()

    assert before == after
    assert weakness["practice_history"] == "unavailable"
    assert any("期限切れ" in item["reason"] for item in weakness["items"])
    assert any("試験まで" in item["reason"] for item in weakness["items"])


def test_main_agent_routes_exam_with_course(tmp_path):
    cfg, _ = prepare_course(tmp_path)
    agent = MainAgent(build_registry(), cfg)

    plan = agent.route("「OS」の試験問題を作って")
    assert plan.intent == "exam.generate"
    assert plan.skill == "university.exam"
    assert plan.read_only is True
    assert plan.payload["course"] == "OS"

    missing = agent.route("試験問題を作って")
    assert missing.intent == "exam.generate"
    assert "course" in missing.missing

    result = agent.handle("「OS」の試験問題を作って")
    assert result.status == "ok"
    assert result.output["outputs"]["exam"]["course"] == "OS"
    assert "university.exam" in build_registry().names()


def test_gui_exam_page_generates_without_writing(tmp_path):
    cfg, course = prepare_course(tmp_path)
    status, content_type, body = dispatch(cfg, "/exam?course=OS")

    assert status == 200
    assert "text/html" in content_type
    assert "試験問題" in body
    assert "Q1." in body
    assert "解答・解説" in body
    assert "出典:" in body
    assert "弱点候補" in body
    assert not (course / "exams" / "generated").exists()

    status, _, body = dispatch(cfg, "/exam")
    assert status == 200
    assert "利用できる科目" in body
    assert "ノート 1" in body


def test_gui_exam_page_reports_missing_sources(tmp_path):
    cfg = settings(tmp_path)
    cfg.data_root.mkdir()
    (cfg.data_root / "university" / "empty").mkdir(parents=True)
    status, _, body = dispatch(cfg, "/exam?course=empty")
    assert status == 200
    assert "問題を生成できません" in body


def test_exam_rejects_missing_or_unsupported_files(tmp_path):
    cfg, _ = prepare_course(tmp_path)
    with pytest.raises(ExamError, match="見つかりません"):
        read_source(tmp_path / "missing.md")
    pdf = tmp_path / "past.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    with pytest.raises(ExamError, match="未対応"):
        read_source(pdf)
