import hashlib
import json

import pytest

from core.config import Settings
from core.skill import SkillContext
from skills.registry import build_registry
from skills.university import anki_generator


def summary_payload(**overrides):
    payload = {
        "source": "lecture.txt",
        "course": "operating_system",
        "keywords": [
            {"term": "プロセス", "count": 3},
            {"term": "スレッド", "count": 2},
        ],
        "key_points": [
            {
                "timestamp": "00:00:10",
                "text": "プロセスとは実行中のプログラムのことです。",
            },
            {
                "timestamp": "00:00:40",
                "text": "スレッドはプロセス内の実行単位です。",
            },
        ],
    }
    payload.update(overrides)
    return payload


def write_summary(tmp_path, payload=None, name="lecture.summary.json"):
    path = tmp_path / "course" / "notes" / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(payload or summary_payload(), ensure_ascii=False), encoding="utf-8")
    return path


def test_generate_qa_cards_from_summary(tmp_path):
    summary = write_summary(tmp_path)

    result = anki_generator.generate_cards(summary)

    assert result.output_path == tmp_path / "course" / "anki" / "lecture.tsv"
    assert len(result.cards) == 2
    lines = result.output_path.read_text(encoding="utf-8").splitlines()
    assert len(lines) == 2
    fields = lines[0].split("\t")
    assert len(fields) == 4
    assert "_____" in fields[0]
    assert fields[1] == "プロセス"
    assert "qa" in fields[2]
    assert "operating_system" in fields[2]
    assert fields[3] == "lecture.txt#00:00:10"


def test_duplicate_cards_are_suppressed(tmp_path):
    payload = summary_payload()
    payload["key_points"].append(dict(payload["key_points"][0]))
    summary = write_summary(tmp_path, payload)

    result = anki_generator.generate_cards(summary)

    assert len(result.cards) == 2


def test_cloze_and_both_styles(tmp_path):
    summary = write_summary(tmp_path)

    cloze = anki_generator.generate_cards(summary, style="cloze")
    assert len(cloze.cards) == 2
    assert "{{c1::プロセス}}" in cloze.cards[0].front
    assert cloze.cards[0].back == ""
    assert "cloze" in cloze.cards[0].tags

    both = anki_generator.generate_cards(summary, style="both", out_dir=tmp_path / "both")
    assert len(both.cards) == 4


def test_existing_output_requires_force(tmp_path):
    summary = write_summary(tmp_path)
    anki_generator.generate_cards(summary)

    with pytest.raises(anki_generator.OutputExistsError):
        anki_generator.generate_cards(summary)

    result = anki_generator.generate_cards(summary, force=True)
    assert result.output_path.exists()


def test_generate_from_markdown_note(tmp_path):
    note = tmp_path / "course" / "notes" / "lecture.md"
    note.parent.mkdir(parents=True, exist_ok=True)
    note.write_text(
        "\n".join(
            [
                "# lecture",
                "",
                "- 科目: operating_system",
                "- 元ファイル: `lecture.txt`",
                "",
                "## キーワード",
                "",
                "- プロセス (3)",
                "- スレッド (2)",
                "",
                "## 要点",
                "",
                "- **00:00:10** プロセスとは実行中のプログラムのことです。",
                "- **00:00:40** スレッドはプロセス内の実行単位です。",
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    result = anki_generator.generate_cards(note)

    assert result.output_path == tmp_path / "course" / "anki" / "lecture.tsv"
    assert [card.reference for card in result.cards] == [
        "lecture.txt#00:00:10",
        "lecture.txt#00:00:40",
    ]


def test_empty_or_invalid_input_fails(tmp_path):
    empty = write_summary(tmp_path, {"key_points": []}, name="empty.summary.json")
    with pytest.raises(anki_generator.AnkiError, match="要点"):
        anki_generator.generate_cards(empty)

    bad = tmp_path / "bad.summary.json"
    bad.write_text("{not json", encoding="utf-8")
    with pytest.raises(anki_generator.AnkiError, match="要約 JSON"):
        anki_generator.generate_cards(bad)

    no_match = write_summary(
        tmp_path,
        summary_payload(
            keywords=[{"term": "存在しない語", "count": 1}],
        ),
        name="no_match.summary.json",
    )
    with pytest.raises(anki_generator.AnkiError, match="キーワード"):
        anki_generator.generate_cards(no_match)


def test_unicode_path_and_source_is_unchanged(tmp_path):
    summary = write_summary(tmp_path, name="講義 第1回.summary.json")
    before = hashlib.sha256(summary.read_bytes()).hexdigest()

    result = anki_generator.generate_cards(summary)

    assert result.output_path.name == "講義 第1回.tsv"
    assert hashlib.sha256(summary.read_bytes()).hexdigest() == before


def test_tsv_fields_do_not_contain_tabs(tmp_path):
    payload = summary_payload(
        key_points=[
            {
                "timestamp": "00:00:10",
                "text": "プロセスとは\t実行中の\nプログラムです。",
            }
        ]
    )
    summary = write_summary(tmp_path, payload)

    result = anki_generator.generate_cards(summary)

    line = result.output_path.read_text(encoding="utf-8").splitlines()[0]
    assert line.count("\t") == 3
    assert "\n" not in line


def test_anki_skill_is_registered_and_runs(tmp_path):
    summary = write_summary(tmp_path)
    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )
    registry = build_registry()

    assert "university.anki" in registry
    result = registry.run(
        "university.anki",
        {"source": str(summary)},
        context=SkillContext(settings=settings),
    )

    assert result.status == "ok"
    assert result.outputs["card_count"] == 2
    assert (tmp_path / "course" / "anki" / "lecture.tsv").exists()
