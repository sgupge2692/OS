from __future__ import annotations

import http.client
import json
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from urllib.parse import urlencode

import pytest

from core.config import Settings
from core.execution_trace import (
    STEP_LIMIT_REACHED,
    TASK_FAILED,
    TASK_STARTED,
    TOOL_CALLED,
    TRACE_LOG_NAME,
)
from core.gui_write import AuthenticationError, GuiWriteStore, InvalidStateError
from ryotaos.cli import main
from services.approval_flow import ApprovalError, ApprovalFlow
from services.gui_server import create_server
from services.self_improvement import (
    ACCEPT_KIND,
    ADDITIONAL_APPROVAL_KIND,
    SelfImprovementError,
    approval_payload_for_run,
    build_improvement_approval_view,
    list_self_improvement_runs,
    load_self_improvement_run,
    resume_self_improvement,
    run_self_improvement,
)
from services.self_improvement_approval import (
    DEFAULT_APPROVAL_SESSION,
    additional_approve_run,
    create_additional_approval_request,
    create_decision_request,
    decide_run,
)

NOW = datetime(2026, 12, 20, 12, 0, tzinfo=UTC)
SESSION = "self-improvement-test"


def _settings(tmp_path):
    return Settings(
        repo_root=tmp_path,
        data_root=tmp_path / "data",
        downloads_dir=tmp_path / "Downloads",
        courses_file=tmp_path / "courses.json",
        database=tmp_path / "data" / "jobs.db",
        log_file=tmp_path / "logs" / "ryotaos.log",
    )


def _event(trace_id, event, timestamp, seq, **data):
    return {
        "timestamp": timestamp,
        "trace_id": trace_id,
        "event": event,
        "seq": seq,
        "data": data,
    }


def _seed(cfg):
    events = []
    for index in range(3):
        events.append(
            _event(
                "repeat-trace",
                TOOL_CALLED,
                f"2026-12-20T10:00:0{index}+00:00",
                index + 1,
                tool="read_file",
            )
        )
    events.append(
        _event(
            "repeat-trace",
            TASK_FAILED,
            "2026-12-20T10:00:04+00:00",
            4,
            status="failed",
            model="m",
            failure_category="repeated_operation",
        )
    )
    events.extend(
        [
            _event(
                "steps-trace",
                TASK_STARTED,
                "2026-12-20T10:01:00+00:00",
                1,
                model="m",
                max_steps=2,
            ),
            _event(
                "steps-trace",
                STEP_LIMIT_REACHED,
                "2026-12-20T10:01:01+00:00",
                2,
                step=2,
                max_steps=2,
            ),
        ]
    )
    path = cfg.data_root / "logs" / TRACE_LOG_NAME
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        for entry in events:
            handle.write(json.dumps(entry, ensure_ascii=False) + "\n")


def _runs(cfg, now=NOW):
    data = run_self_improvement(cfg, window_days=7, now=now)
    return data["runs"]


def _run_for(cfg, pattern_id, now=NOW):
    for run in _runs(cfg, now):
        if (run.get("proposal") or {}).get("pattern_id") == pattern_id:
            return run
    raise AssertionError(f"pattern not found: {pattern_id}")


def _run_file(cfg, run_id):
    return cfg.data_root / "self_improvement" / "runs" / f"{run_id}.json"


def _flow(cfg, **kwargs):
    return ApprovalFlow(
        cfg, dry_run=False, self_improvement_write=True, **kwargs
    )


def _approve_and_execute(flow, operation, session=SESSION):
    _, token = flow.approve(operation["id"], session, operation["payload_hash"])
    return flow.execute(
        operation["id"], session, operation["payload_hash"], token
    )


def test_accept_flow_displays_required_fields_and_transitions_to_ready(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    view = build_improvement_approval_view(run)
    assert view["problem_summary"]
    assert view["occurrence_count"] == 1
    assert view["trace_ids"] == ["repeat-trace"]
    assert view["suspected_cause"]
    assert view["proposed_improvement"]
    assert view["risk"]["level"] == "medium"
    assert view["acceptance_criteria"]
    assert view["expected_change_scope"]
    assert view["status"] == "awaiting_approval"

    flow = _flow(cfg)
    detail = create_decision_request(
        cfg, run["run_id"], "accept", session_hash=SESSION, flow=flow
    )
    target = detail["operation"]["preview"]["target"]
    assert target["type"] == "self_improvement"
    assert target["fields"]["trace_ids"] == ["repeat-trace"]
    assert target["fields"]["expected_change_scope"]
    assert any("問題概要" in line for line in target["details"])
    assert any("想定変更範囲" in line for line in target["details"])
    assert detail["risk"] == "low"
    operation = detail["operation"]
    assert operation["status"] == "PREVIEWED"
    assert load_self_improvement_run(cfg, run["run_id"])["status"] == "awaiting_approval"

    with pytest.raises((ApprovalError, InvalidStateError)):
        flow.execute(
            operation["id"],
            SESSION,
            operation["payload_hash"],
            "unapproved-token",
        )

    approved, token = flow.approve(
        operation["id"], SESSION, operation["payload_hash"]
    )
    assert approved["status"] == "APPROVED"
    assert token
    with pytest.raises(ApprovalError):
        flow.execute(operation["id"], SESSION, operation["payload_hash"], "wrong-token")
    result = flow.execute(operation["id"], SESSION, operation["payload_hash"], token)
    assert result["status"] == "SUCCEEDED"
    assert result["result"]["domain_db_changed"] is True

    state = load_self_improvement_run(cfg, run["run_id"])
    assert state["status"] == "ready_for_implementation"
    assert state["approval"]["status"] == "approved"
    assert state["approval"]["decision"] == "accepted"
    assert state["approval"]["operation_id"] == operation["id"]
    assert state["additional_approval"]["status"] == "not_required"
    assert state["stages"][4]["status"] == "ok"
    assert state["stages"][5]["status"] == "pending"
    assert [(item["from"], item["to"]) for item in state["transitions"]] == [
        ("awaiting_approval", "approved"),
        ("approved", "ready_for_implementation"),
    ]
    raw_run = _run_file(cfg, run["run_id"]).read_text(encoding="utf-8")
    assert token not in raw_run
    raw_ops = (cfg.data_root / "gui_operations.db").read_bytes()
    assert token.encode("utf-8") not in raw_ops


def test_reject_flow_blocks_future_execution_and_accept(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    flow = _flow(cfg)
    detail = create_decision_request(
        cfg, run["run_id"], "reject", session_hash=SESSION, flow=flow
    )
    result = _approve_and_execute(flow, detail["operation"])
    assert result["status"] == "SUCCEEDED"
    state = load_self_improvement_run(cfg, run["run_id"])
    assert state["status"] == "rejected"
    assert state["approval"]["status"] == "rejected"
    assert state["approval"]["decision"] == "rejected"
    assert state["stages"][4]["status"] == "rejected"
    assert all(
        item["status"] == "blocked" for item in state["stages"][5:]
    )
    assert state["transitions"][-1]["to"] == "rejected"

    with pytest.raises((ApprovalError, SelfImprovementError)):
        create_decision_request(
            cfg, run["run_id"], "accept", session_hash=SESSION
        )
    with pytest.raises((ApprovalError, SelfImprovementError)):
        create_additional_approval_request(cfg, run["run_id"], session_hash=SESSION)
    assert load_self_improvement_run(cfg, run["run_id"])["status"] == "rejected"


def test_double_approval_and_approval_token_reuse_are_rejected(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    flow = _flow(cfg)
    payload = approval_payload_for_run(run)
    first = flow.create(ACCEPT_KIND, payload, SESSION)["operation"]
    second = flow.create(ACCEPT_KIND, payload, SESSION)["operation"]
    _, token_one = flow.approve(first["id"], SESSION, first["payload_hash"])
    _, token_two = flow.approve(second["id"], SESSION, second["payload_hash"])
    with pytest.raises(InvalidStateError):
        flow.approve(first["id"], SESSION, first["payload_hash"])
    assert token_one != token_two

    result = flow.execute(first["id"], SESSION, first["payload_hash"], token_one)
    assert result["status"] == "SUCCEEDED"
    assert flow.store.claim_execution(
        first["id"], SESSION, first["payload_hash"], token_one
    ) is False
    with pytest.raises(ApprovalError):
        flow.execute(first["id"], SESSION, first["payload_hash"], token_one)

    duplicate = flow.execute(second["id"], SESSION, second["payload_hash"], token_two)
    assert duplicate["status"] == "FAILED"
    assert duplicate["error"]
    state = load_self_improvement_run(cfg, run["run_id"])
    assert state["status"] == "ready_for_implementation"
    assert state["approval"]["operation_id"] == first["id"]
    assert len(
        [item for item in state["transitions"] if item["to"] == "approved"]
    ) == 1


def test_expired_approval_token_is_rejected(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    flow = _flow(cfg)
    detail = create_decision_request(
        cfg, run["run_id"], "accept", session_hash=SESSION, flow=flow
    )
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], SESSION, operation["payload_hash"])
    past = (datetime.now(UTC) - timedelta(minutes=15)).isoformat(timespec="seconds")
    with sqlite3.connect(cfg.data_root / "gui_operations.db") as connection:
        connection.execute(
            """
            UPDATE gui_operations
            SET expires_at = ?, approval_expires_at = ?
            WHERE id = ?
            """,
            (past, past, operation["id"]),
        )
        connection.commit()
    with pytest.raises(ApprovalError):
        flow.execute(operation["id"], SESSION, operation["payload_hash"], token)
    assert load_self_improvement_run(cfg, run["run_id"])["status"] == "awaiting_approval"
    assert flow.store.expire_due() >= 1
    expired = flow.store.get(operation["id"], SESSION)
    assert expired is not None and expired.status == "EXPIRED"


def test_target_swap_after_preview_is_rejected(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    flow = _flow(cfg)
    detail = create_decision_request(
        cfg, run["run_id"], "accept", session_hash=SESSION, flow=flow
    )
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], SESSION, operation["payload_hash"])

    path = _run_file(cfg, run["run_id"])
    raw = json.loads(path.read_text(encoding="utf-8"))
    raw["proposal"]["proposed_improvement"] = "差し替えられた改善案"
    path.write_text(json.dumps(raw, ensure_ascii=False), encoding="utf-8")
    result = flow.execute(operation["id"], SESSION, operation["payload_hash"], token)
    assert result["status"] == "FAILED"
    assert "変更" in (result["error"] or "") or "一致" in (result["error"] or "")
    state = load_self_improvement_run(cfg, run["run_id"])
    assert state["status"] == "awaiting_approval"
    assert state["proposal"]["proposed_improvement"] == "差し替えられた改善案"


def test_concurrent_accept_only_allows_one_transition(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    flow = _flow(cfg)
    payload = approval_payload_for_run(run)
    first = flow.create(ACCEPT_KIND, payload, SESSION)["operation"]
    second = flow.create(ACCEPT_KIND, payload, SESSION)["operation"]
    _, token_one = flow.approve(first["id"], SESSION, first["payload_hash"])
    _, token_two = flow.approve(second["id"], SESSION, second["payload_hash"])
    barrier = threading.Barrier(2)

    def worker(operation, token):
        store = GuiWriteStore(cfg.data_root / "gui_operations.db")
        active = ApprovalFlow(
            cfg, store=store, dry_run=False, self_improvement_write=True
        )
        barrier.wait()
        try:
            return active.execute(
                operation["id"], SESSION, operation["payload_hash"], token
            )
        except Exception as exc:  # pragma: no cover - 競合時の例外も失敗として扱う
            return {"status": "ERROR", "error": str(exc)}

    with ThreadPoolExecutor(max_workers=2) as pool:
        results = list(
            pool.map(
                lambda item: worker(*item),
                [(first, token_one), (second, token_two)],
            )
        )
    statuses = [item["status"] for item in results]
    assert statuses.count("SUCCEEDED") == 1
    assert all(status in {"SUCCEEDED", "FAILED", "ERROR"} for status in statuses)
    state = load_self_improvement_run(cfg, run["run_id"])
    assert state["status"] == "ready_for_implementation"
    assert len(
        [item for item in state["transitions"] if item["to"] == "approved"]
    ) == 1


def test_resume_does_not_change_approval_state(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    medium = _run_for(cfg, "repeated_tool_call")
    high = _run_for(cfg, "max_steps_reached")

    awaiting = resume_self_improvement(cfg, medium["run_id"], now=NOW)
    assert awaiting["status"] == "awaiting_approval"
    assert awaiting["approval"]["status"] == "pending"
    assert awaiting["approval"]["decision"] is None

    decide_run(cfg, medium["run_id"], "accept", session_hash=SESSION)
    ready_before = load_self_improvement_run(cfg, medium["run_id"])
    ready_after = resume_self_improvement(cfg, medium["run_id"], now=NOW)
    assert ready_after["status"] == "ready_for_implementation"
    assert ready_after["approval"] == ready_before["approval"]
    assert ready_after["transitions"] == ready_before["transitions"]
    assert ready_after["additional_approval"] == ready_before["additional_approval"]

    decide_run(cfg, high["run_id"], "accept", session_hash=SESSION)
    approved_before = load_self_improvement_run(cfg, high["run_id"])
    assert approved_before["status"] == "approved"
    approved_after = resume_self_improvement(cfg, high["run_id"], now=NOW)
    assert approved_after["status"] == "approved"
    assert approved_after["approval"] == approved_before["approval"]
    assert approved_after["additional_approval"] == approved_before["additional_approval"]
    assert approved_after["additional_approval"]["status"] == "pending"

    rejected_run = _run_for(cfg, "max_steps_reached", now=NOW + timedelta(hours=1))
    decide_run(cfg, rejected_run["run_id"], "reject", session_hash=SESSION)
    rejected_before = _run_file(cfg, rejected_run["run_id"]).read_text(encoding="utf-8")
    rejected_after = resume_self_improvement(
        cfg, rejected_run["run_id"], now=NOW + timedelta(hours=2)
    )
    assert rejected_after["status"] == "rejected"
    assert _run_file(cfg, rejected_run["run_id"]).read_text(encoding="utf-8") == rejected_before


def test_corrupt_run_state_is_handled_safely(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    flow = _flow(cfg)
    detail = create_decision_request(
        cfg, run["run_id"], "accept", session_hash=SESSION, flow=flow
    )
    operation = detail["operation"]
    _, token = flow.approve(operation["id"], SESSION, operation["payload_hash"])
    path = _run_file(cfg, run["run_id"])
    path.write_text("{broken", encoding="utf-8")
    result = flow.execute(operation["id"], SESSION, operation["payload_hash"], token)
    assert result["status"] == "FAILED"
    assert result["error"]
    assert path.read_text(encoding="utf-8") == "{broken"
    assert all(item["run_id"] != run["run_id"] for item in list_self_improvement_runs(cfg))
    with pytest.raises(SelfImprovementError):
        load_self_improvement_run(cfg, run["run_id"])
    with pytest.raises((SelfImprovementError, ApprovalError)):
        create_decision_request(
            cfg, run["run_id"], "accept", session_hash=SESSION
        )


def test_high_risk_proposal_requires_additional_approval(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    high = _run_for(cfg, "max_steps_reached")
    view = build_improvement_approval_view(high)
    assert view["risk"]["level"] == "high"
    assert view["risk"]["requires_additional_approval"] is True
    with pytest.raises((ApprovalError, SelfImprovementError)):
        create_additional_approval_request(cfg, high["run_id"], session_hash=SESSION)

    flow = _flow(cfg)
    detail = create_decision_request(
        cfg, high["run_id"], "accept", session_hash=SESSION, flow=flow
    )
    result = _approve_and_execute(flow, detail["operation"])
    assert result["status"] == "SUCCEEDED"
    state = load_self_improvement_run(cfg, high["run_id"])
    assert state["status"] == "approved"
    assert state["status"] != "ready_for_implementation"
    assert state["additional_approval"]["required"] is True
    assert state["additional_approval"]["status"] == "pending"
    assert state["stages"][5]["status"] == "pending"

    with pytest.raises((ApprovalError, SelfImprovementError)):
        create_decision_request(cfg, high["run_id"], "accept", session_hash=SESSION)

    request = create_additional_approval_request(cfg, high["run_id"], session_hash=SESSION)
    assert request["operation"]["risk"] == "high"
    assert request["operation"]["kind"] == ADDITIONAL_APPROVAL_KIND
    phrase = request["confirm_phrase"]
    assert phrase
    operation = request["operation"]
    assert phrase not in _run_file(cfg, high["run_id"]).read_text(encoding="utf-8")

    with pytest.raises(AuthenticationError):
        flow.approve(operation["id"], SESSION, operation["payload_hash"])
    with pytest.raises(AuthenticationError):
        flow.approve(
            operation["id"],
            SESSION,
            operation["payload_hash"],
            confirm_phrase_value="WRONG123",
            reauthenticated=True,
        )
    approved, token = flow.approve(
        operation["id"],
        SESSION,
        operation["payload_hash"],
        confirm_phrase_value=phrase,
        reauthenticated=True,
    )
    assert approved["status"] == "APPROVED"
    executed = flow.execute(operation["id"], SESSION, operation["payload_hash"], token)
    assert executed["status"] == "SUCCEEDED"
    state = load_self_improvement_run(cfg, high["run_id"])
    assert state["status"] == "ready_for_implementation"
    assert state["additional_approval"]["status"] == "approved"
    assert state["additional_approval"]["operation_id"] == operation["id"]
    assert state["transitions"][-1]["from"] == "approved"
    assert state["transitions"][-1]["to"] == "ready_for_implementation"
    assert state["transitions"][-1]["decision"] == "additional_approved"
    with pytest.raises(ApprovalError):
        flow.execute(operation["id"], SESSION, operation["payload_hash"], token)
    raw_ops = (cfg.data_root / "gui_operations.db").read_bytes()
    assert phrase.encode("utf-8") not in raw_ops


def test_cli_self_improve_detail_decision_and_high_risk_flow(tmp_path, capsys):
    cfg = _settings(tmp_path)
    _seed(cfg)
    medium = _run_for(cfg, "repeated_tool_call")
    high = _run_for(cfg, "max_steps_reached")

    assert main(["agent", "self-improve", "--detail", medium["run_id"], "--json"], settings=cfg) == 0
    view = json.loads(capsys.readouterr().out)
    for key in (
        "problem_summary",
        "occurrence_count",
        "trace_ids",
        "suspected_cause",
        "proposed_improvement",
        "risk",
        "acceptance_criteria",
        "expected_change_scope",
    ):
        assert key in view
        assert view[key] is not None

    assert main(["agent", "self-improve", "--accept", medium["run_id"], "--json"], settings=cfg) == 0
    preview = json.loads(capsys.readouterr().out)
    assert preview["confirmed"] is False
    assert preview["requires_confirmation"] is True
    assert load_self_improvement_run(cfg, medium["run_id"])["status"] == "awaiting_approval"

    assert (
        main(
            ["agent", "self-improve", "--accept", medium["run_id"], "--confirm", "--json"],
            settings=cfg,
        )
        == 0
    )
    accepted = json.loads(capsys.readouterr().out)
    assert accepted["operation_status"] == "SUCCEEDED"
    assert accepted["run"]["status"] == "ready_for_implementation"
    assert '"approval_token":' not in json.dumps(accepted)
    assert "confirm_phrase" not in json.dumps(accepted)

    assert (
        main(
            ["agent", "self-improve", "--reject", high["run_id"], "--confirm", "--json"],
            settings=cfg,
        )
        == 0
    )
    rejected = json.loads(capsys.readouterr().out)
    assert rejected["run"]["status"] == "rejected"

    other_high = _run_for(cfg, "max_steps_reached", now=NOW + timedelta(hours=1))[
        "proposal"
    ]["pattern_id"]
    assert other_high == "max_steps_reached"
    high_two = [
        run
        for run in list_self_improvement_runs(cfg, limit=50)
        if run["run_id"] != high["run_id"]
        and (run.get("proposal") or {}).get("pattern_id") == "max_steps_reached"
    ][0]
    assert (
        main(
            [
                "agent",
                "self-improve",
                "--accept",
                high_two["run_id"],
                "--confirm",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    high_accepted = json.loads(capsys.readouterr().out)
    assert high_accepted["run"]["status"] == "approved"
    assert high_accepted["run"]["additional_approval"]["status"] == "pending"

    assert (
        main(
            [
                "agent",
                "self-improve",
                "--additional-request",
                high_two["run_id"],
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    request = json.loads(capsys.readouterr().out)
    assert request["confirm_phrase"]
    assert request["operation"]["risk"] == "high"
    assert load_self_improvement_run(cfg, high_two["run_id"])["status"] == "approved"

    assert (
        main(
            [
                "agent",
                "self-improve",
                "--additional-approve",
                request["operation_id"],
                "--confirm-phrase",
                "WRONG123",
                "--reauth",
                "--confirm",
                "--json",
            ],
            settings=cfg,
        )
        == 2
    )
    capsys.readouterr()
    assert load_self_improvement_run(cfg, high_two["run_id"])["status"] == "approved"

    assert (
        main(
            [
                "agent",
                "self-improve",
                "--additional-approve",
                request["operation_id"],
                "--confirm-phrase",
                request["confirm_phrase"],
                "--reauth",
                "--confirm",
                "--json",
            ],
            settings=cfg,
        )
        == 0
    )
    done = json.loads(capsys.readouterr().out)
    assert done["run"]["status"] == "ready_for_implementation"
    assert done["run"]["additional_approval"]["status"] == "approved"


class Client:
    def __init__(self, server):
        self.host, self.port = server.server_address[:2]
        self.cookies: dict[str, str] = {}

    def request(self, method, path, body=None, *, json_response=True):
        connection = http.client.HTTPConnection(self.host, self.port, timeout=10)
        headers = {"Host": f"{self.host}:{self.port}"}
        if json_response:
            headers["Accept"] = "application/json"
        if body is not None:
            headers["Content-Type"] = "application/x-www-form-urlencoded"
            headers["Origin"] = f"http://{self.host}:{self.port}"
            headers["Sec-Fetch-Site"] = "same-origin"
        if self.cookies:
            headers["Cookie"] = "; ".join(
                f"{key}={value}" for key, value in self.cookies.items()
            )
        data = urlencode(body, doseq=True) if isinstance(body, dict) else body
        try:
            connection.request(method, path, body=data, headers=headers)
            response = connection.getresponse()
            raw = response.read().decode("utf-8")
            all_headers = response.getheaders()
        finally:
            connection.close()
        for key, value in all_headers:
            if key.lower() != "set-cookie":
                continue
            name, _, rest = value.partition("=")
            cookie_value = rest.partition(";")[0]
            if "Max-Age=0" in value:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = cookie_value
        return response.status, dict(all_headers), raw

    def login(self, token):
        status, _, _ = self.request("GET", "/write/login", json_response=False)
        assert status == 200
        csrf = self.cookies["ryotaos_login_csrf"]
        status, _, _ = self.request(
            "POST", "/write/login", {"csrf_token": csrf, "token": token}
        )
        assert status == 200 and "ryotaos_sid" in self.cookies
        return self.cookies["ryotaos_csrf"]

    def approve(self, csrf, operation_id, **extra):
        return self.request(
            "POST",
            f"/write/operations/{operation_id}/approve",
            {"csrf_token": csrf, **extra},
        )

    def execute(self, csrf, operation_id):
        return self.request(
            "POST",
            f"/write/operations/{operation_id}/execute",
            {"csrf_token": csrf},
        )


def test_gui_approval_center_self_improvement_flow(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    medium = _run_for(cfg, "repeated_tool_call")
    high = _run_for(cfg, "max_steps_reached")
    flow = _flow(cfg)
    gui = create_server(cfg, "127.0.0.1", 0, approval_flow=flow)
    thread = threading.Thread(target=gui.serve_forever, daemon=True)
    thread.start()
    try:
        client = Client(gui)
        csrf = client.login(flow.auth_token_path.read_text(encoding="utf-8").strip())
        status, _, raw = client.request("GET", "/write")
        assert status == 200
        assert json.loads(raw)["write_mode"] == "self_improvement_write"
        status, _, raw = client.request("GET", "/write", json_response=False)
        assert status == 200
        assert "自己改善承認モード" in raw

        status, _, raw = client.request("GET", "/write/self-improve")
        assert status == 200
        listing = json.loads(raw)
        assert {item["run_id"] for item in listing["runs"]} >= {
            medium["run_id"],
            high["run_id"],
        }

        status, _, raw = client.request(
            "GET", f"/write/self-improve/{medium['run_id']}"
        )
        assert status == 200
        detail = json.loads(raw)
        assert detail["problem_summary"]
        assert detail["expected_change_scope"]
        assert detail["risk"]["level"] == "medium"
        status, _, page = client.request(
            "GET", f"/write/self-improve/{medium['run_id']}", json_response=False
        )
        assert status == 200
        for label in (
            "問題概要",
            "発生回数",
            "関連 trace_id",
            "推定原因",
            "改善案",
            "リスク",
            "受け入れ条件",
            "想定変更範囲",
        ):
            assert label in page
        assert "採用" in page and "拒否" in page

        status, _, raw = client.request(
            "POST",
            f"/write/self-improve/{medium['run_id']}/request",
            {"csrf_token": csrf, "action": "accept"},
        )
        assert status == 201, raw
        operation = json.loads(raw)["operation"]
        status, _, _ = client.approve(csrf, operation["id"])
        assert status == 200
        status, _, raw = client.execute(csrf, operation["id"])
        assert status == 200, raw
        assert json.loads(raw)["status"] == "SUCCEEDED"
        assert load_self_improvement_run(cfg, medium["run_id"])["status"] == (
            "ready_for_implementation"
        )

        status, _, raw = client.request(
            "POST",
            f"/write/self-improve/{high['run_id']}/request",
            {"csrf_token": csrf, "action": "accept"},
        )
        assert status == 201
        high_accept = json.loads(raw)["operation"]
        client.approve(csrf, high_accept["id"])
        status, _, raw = client.execute(csrf, high_accept["id"])
        assert status == 200
        assert load_self_improvement_run(cfg, high["run_id"])["status"] == "approved"

        status, _, raw = client.request(
            "POST",
            f"/write/self-improve/{high['run_id']}/request",
            {"csrf_token": csrf, "action": "additional"},
        )
        assert status == 201, raw
        additional = json.loads(raw)
        phrase = additional["confirm_phrase"]
        assert additional["operation"]["risk"] == "high"
        op_id = additional["operation_id"]
        status, _, page = client.request(
            "GET", f"/write/operations/{op_id}", json_response=False
        )
        assert status == 200
        assert "confirm_phrase" in page
        assert "reauth" in page

        status, _, _ = client.approve(csrf, op_id)
        assert status == 400
        status, _, raw = client.approve(
            csrf, op_id, confirm_phrase=phrase, reauth="1"
        )
        assert status == 200, raw
        status, _, raw = client.execute(csrf, op_id)
        assert status == 200, raw
        assert json.loads(raw)["status"] == "SUCCEEDED"
        state = load_self_improvement_run(cfg, high["run_id"])
        assert state["status"] == "ready_for_implementation"
        assert state["additional_approval"]["status"] == "approved"
        assert phrase not in _run_file(cfg, high["run_id"]).read_text(encoding="utf-8")
        assert phrase.encode("utf-8") not in (
            cfg.data_root / "gui_operations.db"
        ).read_bytes()
        assert flow.audit()["chain_valid"] is True
    finally:
        gui.shutdown()
        gui.server_close()
        thread.join(timeout=5)


def test_self_improvement_operations_rejected_in_other_write_modes(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    run = _run_for(cfg, "repeated_tool_call")
    flow = ApprovalFlow(cfg, dry_run=False, focus_write=True)
    detail = flow.create(
        ACCEPT_KIND, approval_payload_for_run(run), DEFAULT_APPROVAL_SESSION
    )
    operation = detail["operation"]
    _, token = flow.approve(
        operation["id"], DEFAULT_APPROVAL_SESSION, operation["payload_hash"]
    )
    with pytest.raises(ApprovalError, match="自己改善"):
        flow.execute(
            operation["id"],
            DEFAULT_APPROVAL_SESSION,
            operation["payload_hash"],
            token,
        )
    assert load_self_improvement_run(cfg, run["run_id"])["status"] == "awaiting_approval"


def test_high_risk_reject_and_additional_approval_missing_reauth(tmp_path):
    cfg = _settings(tmp_path)
    _seed(cfg)
    high = _run_for(cfg, "max_steps_reached")
    decide_run(cfg, high["run_id"], "accept", session_hash=SESSION)
    request = create_additional_approval_request(cfg, high["run_id"], session_hash=SESSION)
    with pytest.raises(ApprovalError):
        additional_approve_run(
            cfg,
            request["operation_id"],
            request["confirm_phrase"],
            session_hash=SESSION,
            reauthenticated=False,
        )
    assert load_self_improvement_run(cfg, high["run_id"])["status"] == "approved"

    rejected = _run_for(cfg, "max_steps_reached", now=NOW + timedelta(hours=1))
    result = decide_run(cfg, rejected["run_id"], "reject", session_hash=SESSION)
    assert result["run"]["status"] == "rejected"
    assert result["run"]["additional_approval"] is None
