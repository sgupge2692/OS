import json
import subprocess
import sys
from pathlib import Path

from core.state import JobStore
from ryotaos.cli import main

REPO_ROOT = Path(__file__).resolve().parents[1]


def write_settings(tmp_path):
    config = tmp_path / "settings.json"
    config.write_text(
        json.dumps(
            {
                "data_root": str(tmp_path / "data"),
                "courses_file": str(tmp_path / "courses.json"),
                "database": str(tmp_path / "data" / "jobs.db"),
                "log_file": str(tmp_path / "logs" / "ryotaos.log"),
            }
        ),
        encoding="utf-8",
    )
    return config


def test_jobs_list_json(tmp_path, capsys):
    config = write_settings(tmp_path)
    store = JobStore(tmp_path / "data" / "jobs.db")
    job, _ = store.create_job("/tmp/講義.mp4", "fp", course_id="operating_system")
    store.update(job.id, status="DONE")

    rc = main(["--settings", str(config), "jobs", "list", "--json"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload[0]["id"] == job.id
    assert payload[0]["status"] == "DONE"


def test_jobs_list_status_filter(tmp_path, capsys):
    config = write_settings(tmp_path)
    store = JobStore(tmp_path / "data" / "jobs.db")
    store.update(store.create_job("/tmp/a.mp4", "fp1")[0].id, status="FAILED")
    store.create_job("/tmp/b.mp4", "fp2")

    rc = main(["--settings", str(config), "jobs", "list", "--status", "FAILED", "--json"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert len(payload) == 1
    assert payload[0]["status"] == "FAILED"


def test_jobs_retry_missing_job(tmp_path, capsys):
    config = write_settings(tmp_path)
    rc = main(["--settings", str(config), "jobs", "retry", "missing"])
    assert rc == 1
    assert "見つかりません" in capsys.readouterr().err


def test_skills_list(tmp_path, capsys):
    from core.config import Settings

    skill = tmp_path / "skills" / "media" / "sample.py"
    skill.parent.mkdir(parents=True)
    skill.write_text("", encoding="utf-8")
    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )

    rc = main(["skills", "list", "--json"], settings=settings)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload == ["skills/media/sample.py"]


def test_skills_specs_json(tmp_path, capsys):
    from core.config import Settings

    settings = Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )

    rc = main(["skills", "specs", "--json"], settings=settings)

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert isinstance(payload, list)
    for spec in payload:
        assert {"name", "version", "description", "capabilities", "risk_level"} <= set(spec)


def test_module_entrypoint_help():
    proc = subprocess.run(
        [sys.executable, "-m", "ryotaos", "lecture", "process", "--help"],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0
    assert "--no-move" in proc.stdout
    assert "--dry-run" in proc.stdout


def test_lecture_process_dry_run(tmp_path, capsys):
    config = write_settings(tmp_path)
    courses = tmp_path / "courses.json"
    courses.write_text(
        json.dumps(
            {
                "courses": [
                    {
                        "name": "オペレーティングシステム",
                        "slug": "operating_system",
                        "filename_patterns": ["Tp9"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    source = tmp_path / "Tp9-2026-3.mp4"
    source.write_bytes(b"video")

    rc = main(["--settings", str(config), "lecture", "process", str(source), "--dry-run", "--json"])

    assert rc == 0
    payload = json.loads(capsys.readouterr().out)
    assert payload["status"] == "READY"
    assert payload["course_id"] == "operating_system"
    assert payload["dry_run"] is True
    assert not (tmp_path / "data" / "jobs.db").exists()
