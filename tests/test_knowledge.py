import sqlite3
import stat

import pytest

from core.knowledge import KnowledgeError, KnowledgeStore, summarize_text


def test_add_show_and_duplicate(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    source = store.add_source(
        title="機械学習の基礎",
        content="機械学習はデータからパターンを学ぶ。深層学習はその一部である。",
        kind="article",
        author="著者",
        source_url="https://example.com/ml",
        tags=["AI", "#Python", "ai"],
    )
    assert source["kind"] == "article"
    assert source["tags"] == ["ai", "python"]
    assert source["summary"]
    assert source["author"] == "著者"

    by_id = store.get_source(source["id"])
    assert by_id["content"].startswith("機械学習")
    assert store.get_source(source["id"][:8])["id"] == source["id"]
    assert store.get_source("機械学習の基礎")["id"] == source["id"]

    with pytest.raises(KnowledgeError, match="同じ内容"):
        store.add_source(title="別タイトル", content=source["content"])

    other = store.add_source(title="Pythonメモ", content="リストと辞書の使い方。", tags=["python"])
    assert {item["id"] for item in store.list_sources(tag="python")} == {source["id"], other["id"]}
    assert {item["id"] for item in store.list_sources(kind="article")} == {source["id"]}
    assert [item["id"] for item in store.list_sources(limit=1)] == [other["id"]]


def test_search_japanese_short_and_update(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    source = store.add_source(
        title="機械学習の基礎",
        content="機械学習はデータからパターンを学ぶ。深層学習はその一部である。",
        tags=["AI"],
    )
    store.add_source(title="料理メモ", content="カレーの作り方。玉ねぎを炒める。", tags=["food"])

    results = store.search("機械学習")
    assert len(results) == 1
    assert results[0]["id"] == source["id"]
    assert "【機械学習】" in results[0]["snippet"]
    assert "content" not in results[0]

    results = store.search("深層学習 パターン")
    assert [item["id"] for item in results] == [source["id"]]

    results = store.search("AI")
    assert [item["id"] for item in results] == [source["id"]]

    results = store.search("機械学習", tag="ai")
    assert len(results) == 1
    results = store.search("機械学習", kind="article")
    assert results == []

    store.update_source(source["id"], title="深層学習の基礎", content="深層学習とニューラルネットワーク。")
    assert store.search("機械学習") == []
    results = store.search("ニューラルネットワーク")
    assert len(results) == 1
    assert results[0]["title"] == "深層学習の基礎"


def test_update_source_validation_and_tags(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    first = store.add_source(title="A", content="本文A")
    second = store.add_source(title="B", content="本文B")

    with pytest.raises(KnowledgeError, match="同じ内容"):
        store.update_source(first["id"], content="本文B")

    updated = store.update_source(first["id"], title="A2", summary="手動要約", author="著者", source_url="https://example.com")
    assert updated["title"] == "A2"
    assert updated["summary"] == "手動要約"
    assert updated["author"] == "著者"

    updated = store.update_source(first["id"], content="本文Aを更新した長い内容。")
    assert updated["summary"] != "手動要約"
    assert updated["updated_at"] >= updated["created_at"]

    tagged = store.add_tags(first["id"], ["x", "Y"])
    assert tagged["tags"] == ["x", "y"]
    tagged = store.remove_tags(first["id"], "x")
    assert tagged["tags"] == ["y"]
    assert store.list_tags() == [{"tag": "y", "count": 1}]
    assert store.get_source(second["id"])["tags"] == []

    with pytest.raises(KnowledgeError, match="60 文字"):
        store.add_tags(first["id"], "x" * 61)
    with pytest.raises(KnowledgeError, match="見つかりません"):
        store.get_source("missing")


def test_stats(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    store.add_source(title="A", content="短い本文", kind="note", tags=["x"])
    store.add_source(title="B", content="長めの本文です。" * 5, kind="article", tags=["x", "y"], summarize=False)
    stats = store.stats()
    assert stats["total"] == 2
    assert stats["with_summary"] == 1
    assert stats["by_kind"] == {"article": 1, "note": 1}
    assert stats["top_tags"][0] == {"tag": "x", "count": 2}


def test_export_markdown(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    source = store.add_source(
        title="機械学習/メモ",
        content="本文です。",
        kind="article",
        tags=["AI"],
        source_url="https://example.com",
    )
    other = store.add_source(title="別メモ", content="別の本文。", tags=["other"])
    out_dir = tmp_path / "vault" / "inbox"

    exported = store.export_markdown(out_dir)
    assert len(exported) == 2
    assert all(item["path"].startswith(str(out_dir)) for item in exported)
    assert not list(out_dir.glob(".knowledge-*"))

    path = out_dir / f"機械学習-メモ-{source['id'][:8]}.md"
    text = path.read_text(encoding="utf-8")
    assert text.startswith("---\n")
    assert f'id: {source["id"]}' in text
    assert "kind: article" in text
    assert 'tags: ["ai"]' in text
    assert "# 機械学習/メモ" in text
    assert "## 要約" in text

    only_other = store.export_markdown(tmp_path / "only", tag="other")
    assert [item["id"] for item in only_other] == [other["id"]]
    one = store.export_markdown(tmp_path / "one", ref=source["id"][:8])
    assert [item["id"] for item in one] == [source["id"]]


def test_import_markdown_text_directory(tmp_path):
    root = tmp_path / "notes"
    sub = root / "sub"
    sub.mkdir(parents=True)
    (root / "a.md").write_text(
        "---\ntitle: \"フロントマター題名\"\ntags: [\"learning\", book]\n---\n\n# 見出し\n\n本文A。\n",
        encoding="utf-8",
    )
    (root / "b.txt").write_text("本文Bです。", encoding="utf-8")
    (root / ".hidden.md").write_text("隠し", encoding="utf-8")
    (root / "ignore.png").write_bytes(b"png")
    (sub / "c.md").write_text("# 見出しC\n\n本文C。\n", encoding="utf-8")

    store = KnowledgeStore(tmp_path / "knowledge.db")
    results = store.import_path(root, tags=["imported"])
    assert {item["path"].split("/")[-1] for item in results} == {"a.md", "b.txt"}
    a_source = store.get_source(store.list_sources(tag="learning")[0]["id"])
    assert a_source["title"] == "フロントマター題名"
    assert a_source["tags"] == ["book", "imported", "learning"]
    assert a_source["content"].startswith("# 見出し")
    assert a_source["source_path"].endswith("a.md")

    recursive = store.import_path(root, recursive=True, tags=["imported"])
    names = [item["path"].split("/")[-1] for item in recursive]
    assert names == ["a.md", "b.txt", "c.md"]
    errors = [item for item in recursive if "error" in item]
    assert len(errors) == 2
    assert all("同じ内容" in item["error"] for item in errors)

    c_source = store.get_source("見出しC")
    assert c_source["content"] == "# 見出しC\n\n本文C。"


def test_import_file_validation(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    unsupported = tmp_path / "x.bin"
    unsupported.write_text("data", encoding="utf-8")
    with pytest.raises(KnowledgeError, match="未対応"):
        store.import_file(unsupported)
    with pytest.raises(KnowledgeError, match="見つかりません"):
        store.import_file(tmp_path / "missing.md")
    empty = tmp_path / "empty.md"
    empty.write_text("  \n", encoding="utf-8")
    with pytest.raises(KnowledgeError, match="空"):
        store.import_file(empty)
    with pytest.raises(KnowledgeError, match="見つかりません"):
        store.import_path(tmp_path / "missing-dir")


def test_import_pdf_missing_tool(tmp_path, monkeypatch):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    store = KnowledgeStore(tmp_path / "knowledge.db")
    monkeypatch.setattr("core.knowledge.shutil.which", lambda name: None)
    with pytest.raises(KnowledgeError, match="pdftotext"):
        store.import_file(pdf)


def test_import_pdf_with_fake_tool(tmp_path, monkeypatch):
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    store = KnowledgeStore(tmp_path / "knowledge.db")
    fake = tmp_path / "pdftotext"
    fake.write_text("#!/bin/sh\nprintf 'PDFの本文です。'\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setattr("core.knowledge.shutil.which", lambda name: str(fake))
    source = store.import_file(pdf, tags=["pdf"])
    assert source["kind"] == "pdf"
    assert source["title"] == "doc"
    assert source["content"] == "PDFの本文です。"
    assert source["tags"] == ["pdf"]
    assert source["source_path"].endswith("doc.pdf")


def test_import_pdf_failure(tmp_path, monkeypatch):
    pdf = tmp_path / "bad.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    store = KnowledgeStore(tmp_path / "knowledge.db")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    fake = bin_dir / "pdftotext"
    fake.write_text("#!/bin/sh\necho 'broken pdf' >&2\nexit 1\n", encoding="utf-8")
    fake.chmod(fake.stat().st_mode | stat.S_IXUSR)
    monkeypatch.setenv("PATH", str(bin_dir))
    with pytest.raises(KnowledgeError, match="PDF のテキスト抽出に失敗"):
        store.import_file(pdf)


def test_db_isolation_and_integrity(tmp_path):
    data_root = tmp_path / "data"
    store = KnowledgeStore(data_root / "knowledge.db")
    store.add_source(title="A", content="本文")
    names = {path.name for path in data_root.iterdir()}
    assert "knowledge.db" in names
    assert not ({"jobs.db", "study.db", "fitness.db", "career.db"} & names)
    conn = sqlite3.connect(data_root / "knowledge.db")
    try:
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 1
        assert conn.execute("PRAGMA integrity_check").fetchone()[0] == "ok"
    finally:
        conn.close()


def test_summarize_text_deterministic():
    text = (
        "機械学習はデータからパターンを学ぶ手法である。"
        "教師あり学習では正解ラベルを使う。"
        "教師なし学習ではクラスタリングなどを行う。"
        "機械学習の応用は画像認識や自然言語処理に広がる。"
    )
    first = summarize_text(text, max_sentences=2)
    second = summarize_text(text, max_sentences=2)
    assert first == second
    assert first
    assert summarize_text("短い本文") == "短い本文"


def test_readonly_store_does_not_create_or_modify_db(tmp_path):
    db = tmp_path / "knowledge.db"
    with pytest.raises(KnowledgeError, match="見つかりません"):
        KnowledgeStore(db, readonly=True)
    assert not db.exists()

    writer = KnowledgeStore(db)
    source = writer.add_source(title="メモ", content="本文です。", tags=["memo"])
    before = db.read_bytes()
    readonly = KnowledgeStore(db, readonly=True)
    assert readonly.search("本文")[0]["id"] == source["id"]
    assert readonly.list_sources()[0]["id"] == source["id"]
    assert readonly.stats()["total"] == 1
    assert db.read_bytes() == before


def test_ask_returns_extractive_answer_with_citations(tmp_path):
    store = KnowledgeStore(tmp_path / "knowledge.db")
    target = store.add_source(
        title="機械学習の基礎",
        content=(
            "機械学習はデータからパターンを学ぶ。"
            "深層学習は機械学習の一部である。"
            "カレーは玉ねぎを炒めて作る。"
        ),
        summary="機械学習の概要。",
        tags=["AI"],
        source_url="https://example.com/ml",
    )
    store.add_source(title="料理メモ", content="カレーの作り方。玉ねぎを炒める。", tags=["food"])

    answer = store.ask("深層学習とは")
    assert answer["found"] is True
    assert "深層学習は機械学習の一部である" in answer["answer"]
    assert answer["matches"][0]["source_id"] == target["id"]
    assert answer["citations"] == [
        {
            "id": target["id"],
            "title": "機械学習の基礎",
            "kind": "note",
            "tags": ["ai"],
            "source_url": "https://example.com/ml",
        }
    ]
    assert answer["searched"] >= 1
    assert all(match["sentence"] in answer["answer"] for match in answer["matches"])

    fallback = store.ask("機械学習 深層学習")
    assert fallback["found"] is True
    assert fallback["citations"][0]["id"] == target["id"]

    missing = store.ask("宇宙飛行士")
    assert missing["found"] is False
    assert missing["answer"] == ""
    assert missing["matches"] == []
    assert missing["citations"] == []

    with pytest.raises(KnowledgeError, match="質問"):
        store.ask("  ")
