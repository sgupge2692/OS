import json

from core.config import Settings
from core.knowledge import KnowledgeStore
from ryotaos.cli import main


def settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def test_knowledge_cli_end_to_end(tmp_path, capsys):
    cfg = settings(tmp_path)

    assert (
        main(
            [
                "knowledge",
                "add",
                "--title",
                "機械学習の基礎",
                "--content",
                "機械学習はデータからパターンを学ぶ。深層学習はその一部である。",
                "--kind",
                "article",
                "--author",
                "著者",
                "--source-url",
                "https://example.com/ml",
                "--tag",
                "AI",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    source = json.loads(capsys.readouterr().out)
    assert source["title"] == "機械学習の基礎"
    assert source["tags"] == ["ai"]
    source_id = source["id"]

    assert (
        main(
            ["knowledge", "add", "--title", "料理メモ", "--content", "カレーの作り方。", "--tag", "food"],
            settings=cfg,
        )
        == 0
    )
    assert "知識を登録: 料理メモ" in capsys.readouterr().out

    assert main(["knowledge", "list"], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "機械学習の基礎" in out
    assert "料理メモ" in out

    assert main(["knowledge", "list", "--tag", "food", "--json"], settings=cfg) == 0
    sources = json.loads(capsys.readouterr().out)
    assert [item["title"] for item in sources] == ["料理メモ"]

    assert main(["knowledge", "search", "機械学習", "--json"], settings=cfg) == 0
    results = json.loads(capsys.readouterr().out)
    assert results[0]["id"] == source_id
    assert "【機械学習】" in results[0]["snippet"]

    assert main(["knowledge", "search", "AI"], settings=cfg) == 0
    assert "機械学習の基礎" in capsys.readouterr().out

    assert main(["knowledge", "show", source_id[:8], "--json"], settings=cfg) == 0
    shown = json.loads(capsys.readouterr().out)
    assert shown["content"].startswith("機械学習")
    assert shown["author"] == "著者"

    assert main(["knowledge", "edit", source_id, "--summary", "手動要約", "--json"], settings=cfg) == 0
    edited = json.loads(capsys.readouterr().out)
    assert edited["summary"] == "手動要約"

    assert main(["knowledge", "tag", source_id, "--add", "memo", "--remove", "ai", "--json"], settings=cfg) == 0
    tagged = json.loads(capsys.readouterr().out)
    assert tagged["tags"] == ["memo"]

    assert main(["knowledge", "tags", "--json"], settings=cfg) == 0
    tags = json.loads(capsys.readouterr().out)
    assert {"tag": "memo", "count": 1} in tags

    assert main(["knowledge", "stats", "--json"], settings=cfg) == 0
    stats = json.loads(capsys.readouterr().out)
    assert stats["total"] == 2
    assert stats["by_kind"] == {"article": 1, "note": 1}

    out_dir = tmp_path / "vault" / "inbox"
    assert main(["knowledge", "export", "--out", str(out_dir), "--json"], settings=cfg) == 0
    exported = json.loads(capsys.readouterr().out)
    assert len(exported) == 2
    assert all(path.startswith(str(out_dir)) for path in [item["path"] for item in exported])
    assert len(list(out_dir.glob("*.md"))) == 2

    notes = tmp_path / "notes"
    notes.mkdir()
    (notes / "import.md").write_text("# 取り込みメモ\n\n本文です。\n", encoding="utf-8")
    assert main(["knowledge", "import", str(notes), "--tag", "imported", "--json"], settings=cfg) == 0
    imported = json.loads(capsys.readouterr().out)
    assert len(imported) == 1
    assert imported[0]["title"] == "取り込みメモ"
    assert KnowledgeStore(cfg.data_root / "knowledge.db").stats()["total"] == 3


def test_knowledge_cli_add_file_and_stdin(tmp_path, capsys, monkeypatch):
    cfg = settings(tmp_path)
    note = tmp_path / "note.md"
    note.write_text("---\ntitle: ファイル題名\ntags: [file]\n---\n\n本文。\n", encoding="utf-8")

    assert main(["knowledge", "add", "--title", "上書き題名", "--file", str(note), "--json"], settings=cfg) == 0
    source = json.loads(capsys.readouterr().out)
    assert source["title"] == "上書き題名"
    assert source["tags"] == ["file"]

    monkeypatch.setattr("sys.stdin", __import__("io").StringIO("標準入力の本文です。"))
    assert (
        main(
            ["knowledge", "add", "--title", "標準入力", "--content", "-", "--no-summary", "--json"],
            settings=cfg,
        )
        == 0
    )
    source = json.loads(capsys.readouterr().out)
    assert source["content"] == "標準入力の本文です。"
    assert source["summary"] == ""


def test_knowledge_cli_human_export_and_import_error(tmp_path, capsys):
    cfg = settings(tmp_path)
    assert main(["knowledge", "add", "--title", "メモ", "--content", "本文"], settings=cfg) == 0
    capsys.readouterr()

    out_dir = tmp_path / "vault"
    assert main(["knowledge", "export", "--out", str(out_dir)], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "書き出し: 1 件" in out
    assert str(out_dir) in out

    bad = tmp_path / "bad.bin"
    bad.write_text("data", encoding="utf-8")
    assert main(["knowledge", "import", str(bad)], settings=cfg) == 2
    captured = capsys.readouterr()
    assert "未対応" in captured.err


def test_knowledge_cli_errors(tmp_path, capsys):
    cfg = settings(tmp_path)
    assert main(["knowledge", "add", "--title", "A", "--content", "本文"], settings=cfg) == 0
    capsys.readouterr()

    assert main(["knowledge", "add", "--title", "B", "--content", "本文"], settings=cfg) == 2
    assert "同じ内容" in capsys.readouterr().err

    assert main(["knowledge", "show", "missing"], settings=cfg) == 2
    assert "見つかりません" in capsys.readouterr().err

    assert main(["knowledge", "edit", "missing"], settings=cfg) == 2
    assert "更新項目" in capsys.readouterr().err

    assert main(["knowledge", "tag", "missing"], settings=cfg) == 2
    assert "--add" in capsys.readouterr().err

    assert main(["knowledge", "search", ""], settings=cfg) == 2
    assert "検索語" in capsys.readouterr().err


def test_knowledge_cli_ask(tmp_path, capsys):
    cfg = settings(tmp_path)
    assert main(["knowledge", "search", "機械学習"], settings=cfg) == 2
    assert not (cfg.data_root / "knowledge.db").exists()
    capsys.readouterr()

    assert (
        main(
            [
                "knowledge",
                "add",
                "--title",
                "機械学習の基礎",
                "--content",
                "機械学習はデータからパターンを学ぶ。深層学習はその一部である。",
                "--tag",
                "AI",
            ],
            settings=cfg,
        )
        == 0
    )
    capsys.readouterr()
    before = (cfg.data_root / "knowledge.db").read_bytes()

    assert main(["knowledge", "ask", "深層学習とは", "--json"], settings=cfg) == 0
    answer = json.loads(capsys.readouterr().out)
    assert answer["found"] is True
    assert "深層学習" in answer["answer"]
    assert answer["citations"][0]["title"] == "機械学習の基礎"

    assert main(["knowledge", "ask", "深層学習とは"], settings=cfg) == 0
    out = capsys.readouterr().out
    assert "深層学習はその一部である" in out
    assert "出典: 機械学習の基礎" in out

    assert main(["knowledge", "ask", "宇宙飛行士"], settings=cfg) == 0
    assert "見つかりませんでした" in capsys.readouterr().out
    assert (cfg.data_root / "knowledge.db").read_bytes() == before
