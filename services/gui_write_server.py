"""承認フロー GUI。

セッションCookie、CSRF、Origin 検証をすべての POST に適用する。
Dry-run ではドメインDBを変更せず、明示的に有効化した場合のみ
Focus または改善提案の操作を承認・実行できる。
"""

from __future__ import annotations

import hmac
import html
import json
import uuid
from datetime import UTC, datetime, timedelta
from http import HTTPStatus
from urllib.parse import parse_qs, urlsplit

from agents.main_agent import MainAgent
from core.gui_write import (
    MAX_BODY_BYTES,
    SESSION_COOKIE,
    AuthenticationError,
    InvalidStateError,
    WriteError,
    check_write_request,
    hash_token,
    new_token,
    session_cookie_header,
    verify_auth_token,
)
from services.approval_flow import ApprovalError, ApprovalFlow
from services.gui_server import GuiHandler, _page
from services.self_improvement import (
    SelfImprovementError,
    build_improvement_approval_view,
    list_self_improvement_runs,
    load_self_improvement_run,
)
from services.self_improvement_approval import (
    create_additional_approval_request,
    create_decision_request,
    create_fix_execution_request,
)
from services.university_move import (
    UniversityMoveError,
    build_move_preview,
    create_move_request,
)
from skills.registry import build_registry

WRITE_COOKIE = "ryotaos_csrf"
LOGIN_CSRF_COOKIE = "ryotaos_login_csrf"
APPROVAL_COOKIE_PREFIX = "ryotaos_approval_"
LOGIN_LIMIT = 10
LOGIN_WINDOW_MINUTES = 5

_LOGIN_ATTEMPTS: dict[str, list[datetime]] = {}


class WriteRouteError(Exception):
    def __init__(self, message: str, status: int = 400):
        super().__init__(message)
        self.status = status


def _esc(value: object) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _hidden(name: str, value: object) -> str:
    return f'<input type="hidden" name="{_esc(name)}" value="{_esc(value)}">'


class WriteGuiHandler(GuiHandler):
    settings: object
    approval_flow: ApprovalFlow

    def do_GET(self) -> None:
        if self._is_write_path():
            self._handle_write(send_body=True, post=False)
        else:
            super().do_GET()

    def do_HEAD(self) -> None:
        if self._is_write_path():
            self._handle_write(send_body=False, post=False)
        else:
            super().do_HEAD()

    def do_POST(self) -> None:
        if self._is_write_path():
            self._handle_write(send_body=True, post=True)
        else:
            super().do_POST()

    def _is_write_path(self) -> bool:
        path = urlsplit(self.path).path
        return path == "/write" or path.startswith("/write/")

    def _cookie(self, name: str) -> str | None:
        for part in self.headers.get("Cookie", "").split(";"):
            key, _, value = part.strip().partition("=")
            if key == name:
                return value
        return None

    def _secure_cookie(self) -> bool:
        proto = self.headers.get("X-Forwarded-Proto", "").split(",")[0].strip().lower()
        origin = self.headers.get("Origin", "").strip().lower()
        return proto == "https" or origin.startswith("https://")

    def _secure_suffix(self) -> str:
        return "; Secure" if self._secure_cookie() else ""

    def _json_requested(self) -> bool:
        return "application/json" in self.headers.get("Accept", "")

    def _respond_json(self, status: int, payload: dict, *, send_body: bool) -> None:
        self._respond(
            status,
            "application/json; charset=utf-8",
            json.dumps(payload, ensure_ascii=False),
            send_body=send_body,
            cookies=tuple(self._cookies),
        )

    def _respond_html(self, status: int, body: str, *, send_body: bool, title: str = "承認フロー") -> None:
        badge = "承認付きプレビュー" if self.approval_flow.dry_run else "承認付き書き込み"
        self._respond(
            status,
            "text/html; charset=utf-8",
            _page(title, "/write", body, badge=badge),
            send_body=send_body,
            cookies=tuple(self._cookies),
        )

    def _handle_write(self, *, send_body: bool, post: bool) -> None:
        self._cookies: list[str] = []
        if not self._host_allowed():
            self._respond_html(403, '<p class="empty">loopback 以外からは利用できません。</p>', send_body=send_body)
            return
        try:
            path = urlsplit(self.path).path
            if path == "/write/login":
                if not post and self._session() is not None:
                    self._redirect("/write")
                    return
                if not post and self._cookie(SESSION_COOKIE):
                    self._cookies.append(f"{SESSION_COOKIE}=; Max-Age=0; Path=/")
                self._login(post=post, send_body=send_body)
                return
            session = self._session()
            if session is None:
                if self._cookie(SESSION_COOKIE):
                    self._cookies.append(f"{SESSION_COOKIE}=; Max-Age=0; Path=/")
                self._login_page("セッションが無効または期限切れです。再度ログインしてください。")
                return
            if post:
                self._post_route(path, send_body=send_body)
            else:
                self._get_route(path, session, send_body=send_body)
        except WriteRouteError as exc:
            self._error(exc.status, str(exc), send_body=send_body)
        except (WriteError, ApprovalError, InvalidStateError, AuthenticationError) as exc:
            self._error(400, str(exc), send_body=send_body)
        except Exception:
            self.log_error("write request failed")
            self._error(500, "処理中にエラーが発生しました。", send_body=send_body)

    def _error(self, status: int, message: str, *, send_body: bool) -> None:
        correlation = uuid.uuid4().hex[:12]
        self.log_error("write error %s: %s", correlation, message)
        safe = "リクエストを処理できませんでした" if status >= 500 else message
        if self._json_requested():
            self._respond_json(status, {"error": safe, "correlation_id": correlation}, send_body=send_body)
        else:
            self._respond_html(
                status,
                f'<p class="empty">{_esc(safe)}（相関ID: {correlation}）</p>',
                send_body=send_body,
            )

    def _log_in_allowed(self) -> bool:
        key = self.address_string()
        now = datetime.now(UTC)
        window = timedelta(minutes=LOGIN_WINDOW_MINUTES)
        recent = [moment for moment in _LOGIN_ATTEMPTS.get(key, []) if now - moment < window]
        if len(recent) >= LOGIN_LIMIT:
            return False
        _LOGIN_ATTEMPTS[key] = recent
        return True

    def _login_page(self, message: str = "") -> None:
        token = new_token()
        self._cookies.append(
            f"{LOGIN_CSRF_COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/write{self._secure_suffix()}"
        )
        notice = f'<p class="error">{_esc(message)}</p>' if message else ""
        form = f"""
        <h1>承認フロー・ログイン</h1>
        {notice}
        <p class="empty">初回のみローカルの gui_auth_token を入力してください。
        認証後はこのブラウザに最大30日間ログイン状態を保持します
        （HttpOnly Cookie、外部送信なし）。</p>
        <form method="post" action="/write/login">
          {_hidden("csrf_token", token)}
          <label>トークン <input type="password" name="token" required autocomplete="off"></label>
          <button type="submit">ログイン</button>
        </form>
        """
        self._respond_html(200, form, send_body=True, title="ログイン")

    def _login(self, *, post: bool, send_body: bool) -> None:
        if not post:
            self._login_page()
            return
        fields = self._form(verify_csrf=False)
        csrf = fields.get("csrf_token", "")
        cookie_csrf = self._cookie(LOGIN_CSRF_COOKIE) or ""
        if not csrf or not hmac.compare_digest(csrf, cookie_csrf):
            raise WriteRouteError("CSRF トークンが一致しません", 403)
        if not self._log_in_allowed():
            raise WriteRouteError("ログイン試行が多すぎます。しばらく待ってください", 429)
        token = fields.get("token", "")
        auth_path = self.settings.data_root / "gui_auth_token"
        if not token or not verify_auth_token(auth_path, token):
            _LOGIN_ATTEMPTS.setdefault(self.address_string(), []).append(datetime.now(UTC))
            raise AuthenticationError("トークンが一致しません")
        session_id, csrf_token = self.approval_flow.store.create_session()
        self._cookies.extend(
            (
                f"{LOGIN_CSRF_COOKIE}=; Max-Age=0; Path=/write",
                session_cookie_header(session_id, secure=self._secure_cookie()),
                f"{WRITE_COOKIE}={csrf_token}; SameSite=Strict; Path=/write; Max-Age=1800{self._secure_suffix()}",
            )
        )
        if self._json_requested():
            self._respond_json(200, {"status": "logged_in"}, send_body=send_body)
        else:
            self._redirect("/write")

    def _session(self):
        session_id = self._cookie(SESSION_COOKIE)
        if not session_id:
            return None
        row = self.approval_flow.store.validate_session(session_id)
        if row is None:
            return None
        self._session_id = session_id
        self._session_hash = row["id_hash"]
        self._csrf_hash = row["csrf_hash"]
        return row

    def _form(self, *, verify_csrf: bool = True) -> dict[str, str]:
        length = int(self.headers.get("Content-Length") or 0)
        if length < 0 or length > MAX_BODY_BYTES:
            raise WriteRouteError("リクエストが大きすぎます", 413)
        if self.headers.get("Content-Type", "").split(";")[0].strip() != "application/x-www-form-urlencoded":
            raise WriteRouteError("Content-Type が不正です", 415)
        raw = self.rfile.read(length).decode("utf-8", errors="replace")
        host, port = self.server.server_address[:2]
        csrf_token = (parse_qs(raw).get("csrf_token") or [""])[0]
        reason = check_write_request(
            dict(self.headers),
            host=host,
            port=port,
            csrf_hash=getattr(self, "_csrf_hash", "") if verify_csrf else hash_token(csrf_token),
            csrf_token=csrf_token,
            body_bytes=length,
        )
        if reason:
            raise WriteRouteError(f"リクエスト検証に失敗しました: {reason}", 403)
        self._parsed_form = parse_qs(raw, keep_blank_values=True)
        return {key: values[0] for key, values in self._parsed_form.items()}

    def _csrf_token(self) -> str:
        token = self._cookie(WRITE_COOKIE) or ""
        if token and hmac.compare_digest(hash_token(token), getattr(self, "_csrf_hash", "")):
            return token
        token = self.approval_flow.store.rotate_csrf(self._session_id)
        if token is None:
            raise AuthenticationError("セッションが無効です")
        self._cookies.append(
            f"{WRITE_COOKIE}={token}; SameSite=Strict; Path=/write; Max-Age=1800{self._secure_suffix()}"
        )
        return token

    def _redirect(self, location: str) -> None:
        body = _page("移動", "", f'<p class="empty"><a href="{_esc(location)}">続ける</a></p>')
        self._respond(
            HTTPStatus.SEE_OTHER,
            "text/html; charset=utf-8",
            body,
            send_body=True,
            cookies=tuple(self._cookies),
            location=location,
        )

    def _get_route(self, path: str, session, *, send_body: bool) -> None:
        if path == "/write":
            self._center(send_body=send_body)
        elif path == "/write/agent":
            self._agent_form(send_body=send_body)
        elif path == "/write/personal":
            self._personal_form(send_body=send_body)
        elif path == "/write/focus":
            self._focus_form(send_body=send_body)
        elif path == "/write/new":
            self._new_form(send_body=send_body)
        elif path == "/write/dry-run":
            self._dry_run_form(send_body=send_body)
        elif path == "/write/audit":
            self._audit(send_body=send_body)
        elif path == "/write/notifications":
            self._notifications(send_body=send_body)
        elif path == "/write/history":
            self._history(send_body=send_body)
        elif path == "/write/batch":
            self._batch_form(send_body=send_body)
        elif path.startswith("/write/undo/"):
            self._undo(path.removeprefix("/write/undo/"), send_body=send_body)
        elif path == "/write/self-improve":
            self._self_improve_list(send_body=send_body)
        elif path == "/write/university":
            self._university_form(send_body=send_body)
        elif path.startswith("/write/self-improve/"):
            run_id = path.removeprefix("/write/self-improve/").strip("/")
            if not run_id or "/" in run_id:
                raise WriteRouteError("ページが見つかりません", 404)
            self._self_improve_detail(run_id, send_body=send_body)
        elif path.startswith("/write/operations/"):
            operation_id = path.removeprefix("/write/operations/").split("/")[0]
            self._detail(operation_id, send_body=send_body)
        else:
            raise WriteRouteError("ページが見つかりません", 404)

    def _post_route(self, path: str, *, send_body: bool) -> None:
        fields = self._form()
        if path == "/write/logout":
            self.approval_flow.store.delete_session(self._session_id)
            self._cookies.extend(
                (
                    f"{SESSION_COOKIE}=; Max-Age=0; Path=/",
                    f"{WRITE_COOKIE}=; Max-Age=0; Path=/write",
                    f"{LOGIN_CSRF_COOKIE}=; Max-Age=0; Path=/write",
                )
            )
            if self._json_requested():
                self._respond_json(200, {"status": "logged_out"}, send_body=send_body)
            else:
                self._redirect("/write/login")
            return
        if path == "/write/preview":
            self._create_preview(fields, send_body=send_body)
            return
        if path == "/write/agent/propose":
            self._agent_propose(fields, send_body=send_body)
            return
        if path == "/write/personal/propose":
            self._personal_propose(fields, send_body=send_body)
            return
        if path == "/write/focus/propose":
            self._focus_propose(fields, send_body=send_body)
            return
        if path == "/write/dry-run":
            self._simulate(fields, send_body=send_body)
            return
        if path == "/write/audit/verify":
            self._audit(send_body=send_body)
            return
        if path == "/write/batch/approve":
            self._batch_approve(fields, send_body=send_body)
            return
        if path == "/write/university/request":
            self._university_request(send_body=send_body)
            return
        self_parts = path.strip("/").split("/")
        if (
            len(self_parts) == 4
            and self_parts[1] == "self-improve"
            and self_parts[3] == "request"
        ):
            self._self_improve_request(
                self_parts[2], fields, send_body=send_body
            )
            return
        parts = path.strip("/").split("/")
        if len(parts) != 4 or parts[1] != "operations":
            raise WriteRouteError("ルートが見つかりません", 404)
        operation_id = parts[2]
        action = parts[3]
        if action == "approve":
            self._approve(operation_id, fields, send_body=send_body)
        elif action == "reject":
            rejected = self.approval_flow.reject(operation_id, self._session_hash, request_id=uuid.uuid4().hex)
            self._after_action(rejected, send_body=send_body)
        elif action == "execute":
            self._execute(operation_id, send_body=send_body)
        else:
            raise WriteRouteError("操作が見つかりません", 404)

    def _create_preview(self, fields: dict[str, str], *, send_body: bool) -> None:
        kind = fields.pop("kind", "")
        fields.pop("csrf_token", None)
        requires_confirm = fields.pop("requires_confirm", "") == "1"
        if requires_confirm and fields.pop("confirmed", "") != "1":
            raise WriteRouteError("操作案の内容を確認してください")
        fields.pop("confirmed", None)
        idempotency_key = fields.pop("idempotency_key", "") or uuid.uuid4().hex
        payload = fields
        if "payload_json" in fields:
            try:
                parsed = json.loads(fields["payload_json"])
            except (TypeError, ValueError) as exc:
                raise WriteRouteError("payload_json が不正です") from exc
            if not isinstance(parsed, dict):
                raise WriteRouteError("payload_json はオブジェクトで指定してください")
            payload = {str(key): str(value) for key, value in parsed.items()}
        result = self.approval_flow.create(
            kind,
            payload,
            self._session_hash,
            request_id=uuid.uuid4().hex,
            idempotency_key=idempotency_key,
        )
        if self._json_requested():
            self._respond_json(201, result, send_body=send_body)
        else:
            self._redirect(f"/write/operations/{result['operation']['id']}")

    def _approve(self, operation_id: str, fields: dict[str, str], *, send_body: bool) -> None:
        operation = self.approval_flow.detail(operation_id, self._session_hash)
        if operation is None:
            raise WriteRouteError("操作が見つかりません", 404)
        if operation["stale"]:
            raise WriteRouteError("対象データが変更されました。再プレビューしてください", 409)
        info, token = self.approval_flow.approve(
            operation_id,
            self._session_hash,
            operation["operation"]["payload_hash"],
            confirm_phrase_value=fields.get("confirm_phrase"),
            reauthenticated=fields.get("reauth") == "1",
            request_id=uuid.uuid4().hex,
        )
        self._cookies.append(
            f"{APPROVAL_COOKIE_PREFIX}{operation_id}={token}; HttpOnly; SameSite=Strict; "
            f"Path=/write; Max-Age=600{self._secure_suffix()}"
        )
        self._after_action(info, send_body=send_body)

    def _execute(self, operation_id: str, *, send_body: bool) -> None:
        operation = self.approval_flow.detail(operation_id, self._session_hash)
        if operation is None:
            raise WriteRouteError("操作が見つかりません", 404)
        token = self._cookie(f"{APPROVAL_COOKIE_PREFIX}{operation_id}") or ""
        try:
            result = self.approval_flow.execute(
                operation_id,
                self._session_hash,
                operation["operation"]["payload_hash"],
                token,
            )
        finally:
            self._cookies.append(f"{APPROVAL_COOKIE_PREFIX}{operation_id}=; Max-Age=0; Path=/write")
        self._after_action(result, send_body=send_body)

    def _after_action(self, result: dict, *, send_body: bool) -> None:
        if self._json_requested():
            self._respond_json(200, result, send_body=send_body)
        else:
            self._redirect(f"/write/operations/{result['id']}")

    def _nav(self, csrf: str) -> str:
        return (
            '<nav class="nav">'
            '<a href="/write">承認待ち</a> <a href="/write/personal">学習・生活</a> '
            '<a href="/write/focus">Focus</a> '
            '<a href="/write/self-improve">自己改善</a> '
            '<a href="/write/university">大学整理</a> '
            '<a href="/write/agent">自然言語</a> '
            '<a href="/write/new">操作案</a> '
            '<a href="/write/dry-run">Dry-run</a> '
            '<a href="/write/batch">一括</a> <a href="/write/audit">監査</a> '
            '<a href="/write/notifications">通知</a> <a href="/write/history">履歴</a> '
            f'<form method="post" action="/write/logout" style="display:inline">'
            f"{_hidden('csrf_token', csrf)}<button type=\"submit\">ログアウト</button></form>"
            "</nav>"
        )

    def _write_mode_message(self) -> str:
        if self.approval_flow.mode == "domain_write":
            return (
                "学習・生活データ書き込みモード: 承認・実行後に "
                "study/fitness/career/knowledge/focus.db を変更します。"
            )
        if self.approval_flow.mode == "improvement_write":
            return "改善提案書き込みモード: 承認・実行後に improvement.db のみ変更されます。"
        if self.approval_flow.mode == "self_improvement_write":
            return "自己改善承認モード: 承認・実行後に自己改善 run の状態のみ変更されます。"
        if self.approval_flow.mode == "university_write":
            return (
                "大学ファイル移動モード: 高リスク承認後に action=move の実ファイルだけを移動します"
                "（上書きなし・review は実行しません）。"
            )
        if self.approval_flow.mode == "focus_write":
            return "Focus 書き込みモード: 承認・実行後に focus.db のみ変更されます。"
        return "Dry-run モード: ドメインDBは変更されません。"

    def _center(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        rows = self.approval_flow.pending(self._session_hash)
        body = f"<h1>Approval Center</h1>{self._nav(csrf)}"
        body += f'{_hidden("csrf_token", csrf)}'
        body += f'<p class="empty">{_esc(self._write_mode_message())}</p>'
        if not rows:
            body += '<p class="empty">承認待ちの操作はありません。</p>'
        else:
            body += (
                "<table><tr><th>ID</th><th>操作</th><th>リスク</th>"
                "<th>状態</th><th>作成</th><th>期限</th><th>詳細</th></tr>"
            )
            for item in rows:
                body += (
                    "<tr>"
                    f"<td>{_esc(item['id'][:12])}</td><td>{_esc(item['kind'])}</td>"
                    f"<td>{_esc(item['risk'])}</td><td>{_esc(item['status'])}</td>"
                    f"<td>{_esc(item['created_at'])}</td><td>{_esc(item['expires_at'])}</td>"
                    f"<td><a href=\"/write/operations/{_esc(item['id'])}\">詳細</a></td></tr>"
                )
            body += "</table>"
        if self._json_requested():
            self._respond_json(
                200,
                {
                    "pending": rows,
                    "dry_run": self.approval_flow.dry_run,
                    "write_mode": self.approval_flow.mode,
                },
                send_body=send_body,
            )
        else:
            self._respond_html(200, body, send_body=send_body, title="Approval Center")

    def _agent_form(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        body = f"""
        <h1>Natural Language Actions</h1>{self._nav(csrf)}
        <p class="empty">自然言語から操作案を作ります。提案時点ではDBを変更しません。</p>
        <form method="post" action="/write/agent/propose">
          {_hidden('csrf_token', csrf)}
          <label>指示 <input name="text" value="ベンチ80kgを8回3セットやった" required></label>
          <button type="submit">操作案を作成</button>
        </form>
        """
        self._respond_html(200, body, send_body=send_body, title="自然言語")

    def _agent_propose(self, fields: dict[str, str], *, send_body: bool) -> None:
        text = fields.get("text", "")[:500]
        agent = MainAgent(build_registry(), self.settings)
        proposal = agent.propose_write(text)
        if self._json_requested():
            self._respond_json(200, proposal, send_body=send_body)
            return
        csrf = self._csrf_token()
        questions = "".join(f"<li>{_esc(question)}</li>" for question in proposal["questions"])
        warnings = "".join(f"<li>{_esc(warning)}</li>" for warning in proposal["warnings"])
        preview_form = ""
        if proposal["valid"]:
            preview_form = f"""
            <form method="post" action="/write/preview">
              {_hidden('csrf_token', csrf)}
              {_hidden('idempotency_key', uuid.uuid4().hex)}
              {_hidden('kind', proposal['kind'])}
              {_hidden('payload_json', json.dumps(proposal['payload'], ensure_ascii=False))}
              {_hidden('requires_confirm', '1')}
              <label><input type="checkbox" name="confirmed" value="1"> 内容を確認しました</label>
              <button type="submit">プレビューへ</button>
            </form>
            """
        else:
            preview_form = '<p class="empty">確認が取れるまでプレビューへ進めません。</p>'
        body = (
            f"<h1>操作案</h1>{self._nav(csrf)}"
            f"<p>入力: {_esc(text)}</p>"
            f"<p>操作: {_esc(proposal['kind'] or '未特定')} / 有効: {_esc(proposal['valid'])}</p>"
            f"<h2>確認</h2><ul>{questions}</ul>"
            f"<h2>注意</h2><ul>{warnings}</ul>"
            f"<h2>構造化入力</h2><pre>{_esc(json.dumps(proposal['payload'], ensure_ascii=False, indent=2))}</pre>"
            f"{preview_form}"
        )
        self._respond_html(200, body, send_body=send_body, title="操作案")

    def _focus_form(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        from core.focus import FocusError, FocusStore

        focus_path = self.settings.data_root / "focus.db"
        goal = None
        active = None
        adaptive_suggestions: list[dict] = []
        experiments: list = []
        preferences = None
        store_error = ""
        if focus_path.exists():
            try:
                store = FocusStore(focus_path, readonly=True)
                goal = store.get_goal()
                active = store.active_session()
                adaptive_suggestions = store.adaptive_suggest(days=7)["suggestions"]
                preferences = store.get_settings()
                experiments = store.list_experiments(limit=20)
            except FocusError as exc:
                store_error = str(exc)
        if self.approval_flow.mode == "focus_write":
            mode = "Focus 書き込みモード: 承認・実行後に focus.db へ反映します"
        elif self.approval_flow.mode == "domain_write":
            mode = (
                "学習・生活データ書き込みモード: 承認・実行後に "
                "study/fitness/career/knowledge/focus.db へ反映します"
            )
        elif self.approval_flow.dry_run:
            mode = "Dry-run モード: ドメインDBは変更されません"
        else:
            mode = (
                "この起動では Focus 書き込みは無効です"
                "（プレビューはできますが実行できません）"
            )
        default_topic = active.topic if active else (goal.subject if goal and goal.subject else "")
        default_minutes = (
            active.planned_minutes
            if active
            else (goal.default_session_minutes if goal else 45)
        )
        session_block = ""
        if active:
            if active.paused_at:
                session_block = f"""
                <form method="post" action="/write/focus/propose">
                  {_hidden('csrf_token', csrf)}
                  {_hidden('idempotency_key', uuid.uuid4().hex)}
                  {_hidden('action', 'resume')}
                  <button type="submit">再開</button>
                </form>"""
            else:
                session_block = f"""
                <form method="post" action="/write/focus/propose">
                  {_hidden('csrf_token', csrf)}
                  {_hidden('idempotency_key', uuid.uuid4().hex)}
                  {_hidden('action', 'pause')}
                  <button type="submit">一時停止</button>
                </form>"""
            session_block += f"""
            <form method="post" action="/write/focus/propose">
              {_hidden('csrf_token', csrf)}
              {_hidden('idempotency_key', uuid.uuid4().hex)}
              {_hidden('action', 'end')}
              <label>実時間(分・省略可) <input name="actual_minutes" inputmode="numeric"></label>
              <label><input type="checkbox" name="abandon" value="1"> 中断として終了</label>
              <button type="submit">終了</button>
            </form>"""
        else:
            session_block = f"""
            <form method="post" action="/write/focus/propose">
              {_hidden('csrf_token', csrf)}
              {_hidden('idempotency_key', uuid.uuid4().hex)}
              {_hidden('action', 'start')}
              <label>科目・トピック
                <input name="topic" value="{_esc(default_topic)}" required maxlength="100">
              </label>
              <label>集中時間(分)
                <input name="planned_minutes" type="number" min="1" max="600"
                  value="{_esc(default_minutes)}" required>
              </label>
              <button type="submit">集中セッション開始</button>
            </form>"""
        goal_values = goal.to_dict() if goal else {}
        daily_value = _esc(goal_values.get("daily_minutes", 60))
        weekly_value = _esc(goal_values.get("weekly_minutes") or "")
        subject_value = _esc(goal_values.get("subject") or "")
        default_minutes_value = _esc(goal_values.get("default_session_minutes", 45))
        description_value = _esc(goal_values.get("description") or "")
        preferences_html = ""
        if preferences:
            preferences_html = (
                f"<p class=\"empty\">現在のローカル設定: {preferences['session_minutes']} 分集中 / "
                f"{preferences['break_minutes']} 分休憩 / 開始時刻 "
                f"{_esc(preferences['preferred_start_hour'])} / 娯楽アプリ警告 "
                f"{'有効' if preferences['app_warning_enabled'] else '無効'}"
                "（強制制限は行いません）</p>"
            )
        adaptive_forms = []
        for item in adaptive_suggestions:
            adaptive_forms.append(
                f"""
                <form method="post" action="/write/focus/propose">
                  {_hidden('csrf_token', csrf)}
                  {_hidden('idempotency_key', uuid.uuid4().hex)}
                  {_hidden('action', 'adaptive_apply')}
                  {_hidden('suggestion_id', item['id'])}
                  <p><strong>{_esc(item['title'])}</strong></p>
                  <p class="muted">{_esc(item['reason'])}</p>
                  <button type="submit">この提案を確認して適用</button>
                </form>"""
            )
        adaptive_html = (
            "<h2>Adaptive Focus 提案</h2>"
            "<div class=\"section\">"
            + preferences_html
            + (
                "".join(adaptive_forms)
                if adaptive_forms
                else "<p class=\"empty\">適用可能な提案はありません。</p>"
            )
            + "<p class=\"muted\">提案は仮説であり、自動では変更しません。"
            "ボタンから作成した操作もプレビュー→承認→実行が必要です。"
            "アプリの強制終了・制限は行いません。</p></div>"
        )
        experiment_options = "".join(
            f'<option value="{_esc(item.id)}">{_esc(item.name)} '
            f'({_esc(item.variant_a)} vs {_esc(item.variant_b)})</option>'
            for item in experiments
        )
        record_form = ""
        if experiment_options:
            record_form = f"""
            <form method="post" action="/write/focus/propose">
              {_hidden('csrf_token', csrf)}
              {_hidden('idempotency_key', uuid.uuid4().hex)}
              {_hidden('action', 'experiment_record')}
              <label>実験 <select name="experiment_id">{experiment_options}</select></label>
              <label>条件 <select name="variant">
                <option value="a">A</option><option value="b">B</option>
              </select></label>
              <label>集中時間(分) <input name="minutes" type="number" min="0" max="1440" required></label>
              <label>中断回数 <input name="interruptions" type="number" min="0" max="1000" value="0"></label>
              <label>進捗率(0-100) <input name="progress_pct" type="number" min="0" max="100"></label>
              <label>主観的集中度(1-5) <input name="focus_rating" type="number" min="1" max="5"></label>
              <label>疲労度(1-5) <input name="fatigue" type="number" min="1" max="5"></label>
              <label>メモ <input name="note" maxlength="2000"></label>
              <button type="submit">実験記録を追加</button>
            </form>"""
        else:
            record_form = '<p class="empty">先に実験を作成してください。</p>'
        experiment_html = f"""
        <h2>Focus Experiment（自己比較）</h2>
        <div class="section">
          <p class="muted">比較は自己記録の傾向であり、因果効果を断定しません。既定は各条件3回以上を目安にします。</p>
          <form method="post" action="/write/focus/propose">
            {_hidden('csrf_token', csrf)}
            {_hidden('idempotency_key', uuid.uuid4().hex)}
            {_hidden('action', 'experiment_create')}
            <label>実験名 <input name="name" maxlength="100" required></label>
            <label>仮説 <input name="hypothesis" maxlength="1000"></label>
            <label>条件A <input name="variant_a" maxlength="40" value="A"></label>
            <label>条件B <input name="variant_b" maxlength="40" value="B"></label>
            <label>主要指標 <select name="metric">
              <option value="focus_minutes">集中時間</option>
              <option value="interruptions">中断回数</option>
              <option value="progress_pct">進捗率</option>
              <option value="focus_rating">主観的集中度</option>
              <option value="fatigue">疲労度</option>
            </select></label>
            <button type="submit">実験を作成</button>
          </form>
          {record_form}
        </div>"""
        body = f"""
        <h1>Focus 操作</h1>{self._nav(csrf)}
        <p class="empty">{_esc(mode)}。すべての操作はプレビュー→承認→実行の順で確定します。</p>
        {f'<p class="error">{_esc(store_error)}</p>' if store_error else ''}
        <p>現在: {_esc(active.topic) if active else '進行中のセッションなし'}
        {'（一時停止中）' if active and active.paused_at else ''}</p>
        <h2>集中セッション</h2>
        <div class="section">{session_block}</div>
        <h2>科目・学習目標・集中時間</h2>
        <div class="section">
        <form method="post" action="/write/focus/propose">
          {_hidden('csrf_token', csrf)}
          {_hidden('idempotency_key', uuid.uuid4().hex)}
          {_hidden('action', 'goal_set')}
          <label>日次目標(分) <input name="daily_minutes" type="number" min="1" value="{daily_value}" required></label>
          <label>週次目標(分) <input name="weekly_minutes" type="number" min="1" value="{weekly_value}"></label>
          <label>科目 <input name="subject" maxlength="100" value="{subject_value}"></label>
          <label>既定の集中時間(分)
            <input name="default_session_minutes" type="number" min="1" max="600"
              value="{default_minutes_value}">
          </label>
          <label>説明 <input name="description" maxlength="2000" value="{description_value}"></label>
          <button type="submit">目標を設定</button>
        </form>
        </div>
        {adaptive_html}
        {experiment_html}
        <p class="muted"><a href="/focus">Focus 画面へ戻る</a></p>
        """
        self._respond_html(200, body, send_body=send_body, title="Focus 操作")

    def _focus_propose(self, fields: dict[str, str], *, send_body: bool) -> None:
        action = fields.get("action", "")
        payload: dict[str, object] = {}
        if action == "start":
            kind = "focus.session.start"
            payload = {
                "topic": fields.get("topic", ""),
                "planned_minutes": fields.get("planned_minutes", ""),
            }
        elif action == "pause":
            kind = "focus.session.pause"
        elif action == "resume":
            kind = "focus.session.resume"
        elif action == "end":
            kind = "focus.session.end"
            if fields.get("actual_minutes", "").strip():
                payload["actual_minutes"] = fields["actual_minutes"].strip()
            if fields.get("abandon") == "1":
                payload["abandon"] = True
        elif action == "goal_set":
            kind = "focus.goal.set"
            payload = {"daily_minutes": fields.get("daily_minutes", "")}
            for name in (
                "weekly_minutes",
                "subject",
                "default_session_minutes",
                "description",
            ):
                value = fields.get(name, "").strip()
                if value:
                    payload[name] = value
        elif action == "adaptive_apply":
            kind = "focus.adaptive.apply"
            payload = {"suggestion_id": fields.get("suggestion_id", "").strip()}
        elif action == "experiment_create":
            kind = "focus.experiment.create"
            payload = {"name": fields.get("name", "").strip()}
            for name in ("hypothesis", "variant_a", "variant_b", "metric"):
                value = fields.get(name, "").strip()
                if value:
                    payload[name] = value
        elif action == "experiment_record":
            kind = "focus.experiment.record"
            payload = {
                "experiment_id": fields.get("experiment_id", "").strip(),
                "variant": fields.get("variant", "").strip(),
            }
            for name in (
                "minutes",
                "interruptions",
                "progress_pct",
                "focus_rating",
                "fatigue",
                "note",
            ):
                value = fields.get(name, "").strip()
                if value:
                    payload[name] = value
        else:
            raise WriteRouteError("Focus 操作が不正です", 400)
        result = self.approval_flow.create(
            kind,
            payload,
            self._session_hash,
            request_id=uuid.uuid4().hex,
            idempotency_key=fields.get("idempotency_key") or uuid.uuid4().hex,
        )
        if self._json_requested():
            self._respond_json(201, result, send_body=send_body)
        else:
            self._redirect(f"/write/operations/{result['operation']['id']}")

    def _personal_form(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        from core.fitness import EXERCISE_UNITS, SESSION_KINDS
        from core.knowledge import KINDS

        def form(kind: str, title: str, fields: str, note: str = "") -> str:
            return f"""
            <h2>{_esc(title)}</h2>
            <div class="section">
              {f'<p class="muted">{_esc(note)}</p>' if note else ''}
              <form class="write-form" method="post" action="/write/personal/propose">
                {_hidden('csrf_token', csrf)}
                {_hidden('idempotency_key', uuid.uuid4().hex)}
                {_hidden('operation_kind', kind)}
                {fields}
                <button type="submit">プレビューする</button>
              </form>
            </div>"""

        priority_options = (
            '<option value="normal">中</option>'
            '<option value="high">高</option>'
            '<option value="low">低</option>'
        )
        kind_options = "".join(
            f'<option value="{_esc(kind)}">{_esc(kind)}</option>' for kind in KINDS
        )
        session_kind_options = '<option value="">自動（直近セッションを引き継ぐ）</option>' + "".join(
            f'<option value="{_esc(kind)}">{_esc(kind)}</option>'
            for kind in SESSION_KINDS
        )
        study_session = form(
            "study.session.add",
            "学習記録を追加",
            """
            <div class="form-grid">
              <label>科目 *<input name="course" required maxlength="100"></label>
              <label>学習日<input type="date" name="studied_on"></label>
              <label>学習時間(分) *<input type="number" name="minutes" min="1" max="1440" required></label>
              <label>教材<input name="material" maxlength="200"></label>
              <label>開始ページ<input type="number" name="start_page" min="0" max="100000"></label>
              <label>終了ページ<input type="number" name="end_page" min="0" max="100000"></label>
            </div>
            <label>メモ<textarea name="notes" maxlength="2000"></textarea></label>
            """,
        )
        study_task = form(
            "study.task.add",
            "学習TODOを追加",
            f"""
            <div class="form-grid">
              <label>科目 *<input name="course" required maxlength="100"></label>
              <label>内容 *<input name="title" required maxlength="200"></label>
              <label>期限<input type="date" name="due_on"></label>
              <label>優先度<select name="priority">{priority_options}</select></label>
              <label>見積(分)<input type="number" name="estimated_minutes" min="1" max="1440"></label>
            </div>
            <label>メモ<textarea name="notes" maxlength="2000"></textarea></label>
            """,
        )
        study_plan = form(
            "study.plan.create",
            "学習計画を作成",
            """
            <div class="form-grid">
              <label>科目 *<input name="course" required maxlength="100"></label>
              <label>教材<input name="material" maxlength="200"></label>
              <label>開始ページ *<input type="number" name="start_page" min="0" max="100000" required></label>
              <label>終了ページ *<input type="number" name="end_page" min="0" max="100000" required></label>
              <label>試験日 *<input type="date" name="exam_on" required></label>
              <label>開始日<input type="date" name="from_date"></label>
              <label>1日の時間(分)<input type="number" name="daily_minutes" min="1" max="1440" value="60"></label>
              <label>難易度<select name="difficulty">
                <option value="normal">標準</option>
                <option value="easy">やさしい</option>
                <option value="hard">厳しめ</option>
              </select></label>
              <label>休日の曜日番号<input name="rest_days" maxlength="100" placeholder="例: 6,7"></label>
              <label>現在ページ<input type="number" name="current_page" min="0" max="100000"></label>
              <label>復習日を入れる<select name="include_review">
                <option value="1">入れる</option>
                <option value="0">入れない</option>
              </select></label>
            </div>
            """,
            "既存の有効な計画と重複する場合は実行時に拒否されます。",
        )
        exercise_options = "".join(
            f'<option value="{_esc(unit)}">{_esc(unit)}</option>'
            for unit in EXERCISE_UNITS
        )
        fitness_exercise = form(
            "fitness.exercise.add",
            "筋トレ種目を登録",
            f"""
            <div class="form-grid">
              <label>種目名 *<input name="name" required maxlength="100"></label>
              <label>部位<input name="muscle_group" maxlength="100" placeholder="例: 胸, 脚"></label>
              <label>単位<select name="unit">{exercise_options}</select></label>
            </div>
            <label>メモ<textarea name="notes" maxlength="2000"></textarea></label>
            """,
            "セットを記録する前に種目を登録してください。",
        )
        fitness_set = form(
            "fitness.log_set",
            "筋トレセットを記録",
            f"""
            <div class="form-grid">
              <label>種目 *<input name="exercise" required maxlength="100"></label>
              <label>回数 *<input type="number" name="reps" min="1" max="1000" required></label>
              <label>重量(kg)<input type="number" name="weight_kg" min="0" max="1000" step="0.01"></label>
              <label>RPE(1-10)<input type="number" name="rpe" min="1" max="10" step="0.1"></label>
              <label>日付<input type="date" name="performed_on"></label>
              <label>区分<select name="kind">{session_kind_options}</select></label>
            </div>
            <label>メモ<textarea name="notes" maxlength="2000"></textarea></label>
            """,
        )
        career_task = form(
            "career.task.add",
            "就活TODOを追加",
            f"""
            <div class="form-grid">
              <label>内容 *<input name="title" required maxlength="200"></label>
              <label>応募（任意）
                <input name="application" maxlength="200" placeholder="登録済みの応募ID/企業名">
              </label>
              <label>期限<input type="date" name="due_on"></label>
              <label>優先度<select name="priority">{priority_options}</select></label>
              <label>見積(分)<input type="number" name="estimated_minutes" min="1" max="1440"></label>
            </div>
            <label>メモ<textarea name="notes" maxlength="2000"></textarea></label>
            """,
        )
        knowledge_source = form(
            "knowledge.add_source",
            "知識ソースを追加",
            f"""
            <div class="form-grid">
              <label>タイトル *<input name="title" required maxlength="200"></label>
              <label>種別<select name="kind">{kind_options}</select></label>
              <label>URL<input name="source_url" maxlength="500"></label>
              <label>タグ<input name="tags" maxlength="500" placeholder="例: OS, 試験対策"></label>
            </div>
            <label>本文 *<textarea name="content" required maxlength="20000"></textarea></label>
            <label>要約<input name="summary" maxlength="2000"></label>
            """,
            "同じ本文が登録済みの場合は実行時に拒否されます。",
        )
        mode_note = self._write_mode_message()
        if self.approval_flow.mode not in ("domain_write", "dry_run"):
            mode_note += " この起動ではドメイン書き込みは無効です（プレビュー後に実行できません）。"
        body = f"""
        <h1>学習・生活データ操作</h1>{self._nav(csrf)}
        <p class="empty">{_esc(mode_note)}</p>
        <p class="muted">入力後は操作詳細で対象と変更内容を確認し、承認→実行の順で確定します。</p>
        {study_session}
        {study_task}
        {study_plan}
        {fitness_exercise}
        {fitness_set}
        {career_task}
        {knowledge_source}
        <p class="muted"><a href="/write">承認待ち一覧へ戻る</a></p>
        """
        self._respond_html(200, body, send_body=send_body, title="学習・生活データ操作")

    def _personal_propose(self, fields: dict[str, str], *, send_body: bool) -> None:
        kind = fields.get("operation_kind", "")
        allowed = (
            "study.session.add",
            "study.task.add",
            "study.plan.create",
            "fitness.exercise.add",
            "fitness.log_set",
            "career.task.add",
            "knowledge.add_source",
        )
        if kind not in allowed:
            raise WriteRouteError("操作が不正です", 400)
        payload: dict[str, object] = {}
        skip = {"csrf_token", "operation_kind", "idempotency_key"}
        for name, value in fields.items():
            if name in skip:
                continue
            if name == "include_review":
                payload[name] = value.strip().lower() in ("1", "true", "on", "yes")
            elif value.strip():
                payload[name] = value
        result = self.approval_flow.create(
            kind,
            payload,
            self._session_hash,
            request_id=uuid.uuid4().hex,
            idempotency_key=fields.get("idempotency_key") or uuid.uuid4().hex,
        )
        if self._json_requested():
            self._respond_json(201, result, send_body=send_body)
        else:
            self._redirect(f"/write/operations/{result['operation']['id']}")

    def _new_form(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        from core.gui_write import WRITE_OPERATIONS

        options = "".join(
            f'<option value="{_esc(kind)}">{_esc(kind)}（{_esc(spec.risk)}）</option>'
            for kind, spec in WRITE_OPERATIONS.items()
        )
        body = f"""
        <h1>Agent Action Preview</h1>{self._nav(csrf)}
        <p class="empty">入力後はプレビューを確認し、承認するまで実行されません。</p>
        <form method="post" action="/write/preview">
          {_hidden('csrf_token', csrf)}
          {_hidden('idempotency_key', uuid.uuid4().hex)}
          <label>操作 <select name="kind">{options}</select></label>
          <label>payload（JSON）<textarea name="payload_json" rows="6" cols="60">{{}}</textarea></label>
          <button type="submit">プレビュー</button>
        </form>
        """
        self._respond_html(200, body, send_body=send_body, title="操作案")

    def _dry_run_form(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        body = f"""
        <h1>Dry-run Simulator</h1>{self._nav(csrf)}
        <p class="empty">入力検証・影響範囲・リスク判定のみ行い、操作レコードもドメインDBも変更しません。</p>
        <form method="post" action="/write/dry-run">
          {_hidden('csrf_token', csrf)}
          <label>操作 <input name="kind" value="study.session.add" required></label>
          <label>payload（JSON）<textarea name="payload_json" rows="6" cols="60">{{}}</textarea></label>
          <button type="submit">検証</button>
        </form>
        """
        self._respond_html(200, body, send_body=send_body, title="Dry-run")

    def _simulate(self, fields: dict[str, str], *, send_body: bool) -> None:
        kind = fields.get("kind", "")
        try:
            parsed = json.loads(fields.get("payload_json", "{}"))
        except (TypeError, ValueError) as exc:
            raise WriteRouteError("payload_json が不正です") from exc
        if not isinstance(parsed, dict):
            raise WriteRouteError("payload_json はオブジェクトで指定してください")
        result = self.approval_flow.simulate(kind, {str(key): str(value) for key, value in parsed.items()})
        if self._json_requested():
            self._respond_json(200, result, send_body=send_body)
        else:
            body = (
                f"<h1>Dry-run 結果</h1>{self._nav(self._csrf_token())}"
                f"<p>操作: {_esc(result['kind'])} / リスク: {_esc(result['risk'])}</p>"
                f"<h2>検証済み入力</h2><pre>{_esc(json.dumps(result['payload'], ensure_ascii=False, indent=2))}</pre>"
                f"<h2>変更内容</h2><pre>{_esc(json.dumps(result['preview'], ensure_ascii=False, indent=2))}</pre>"
                f"<h2>影響範囲</h2><pre>{_esc(json.dumps(result['impact'], ensure_ascii=False, indent=2))}</pre>"
                f"<p>操作レコード作成: なし / ドメインDB変更: なし</p>"
            )
            self._respond_html(200, body, send_body=send_body, title="Dry-run 結果")

    def _self_improve_list(self, *, send_body: bool) -> None:
        views: list[dict] = []
        for raw in list_self_improvement_runs(self.settings, limit=50):
            try:
                views.append(build_improvement_approval_view(raw))
            except SelfImprovementError:
                continue
        csrf = self._csrf_token()
        body = f"<h1>自己改善提案</h1>{self._nav(csrf)}"
        body += f'<p class="empty">{_esc(self._write_mode_message())}</p>'
        if not views:
            body += '<p class="empty">自己改善の改善案はありません。</p>'
        else:
            body += (
                "<table><tr><th>run</th><th>改善案</th><th>状態</th>"
                "<th>優先度</th><th>リスク</th><th>詳細</th></tr>"
            )
            for view in views:
                body += (
                    "<tr>"
                    f"<td>{_esc(view.get('run_id'))}</td>"
                    f"<td>{_esc(view.get('title'))}</td>"
                    f"<td>{_esc(view.get('status'))}</td>"
                    f"<td>{_esc(view.get('priority'))}</td>"
                    f"<td>{_esc((view.get('risk') or {}).get('level'))}</td>"
                    f'<td><a href="/write/self-improve/{_esc(view.get("run_id"))}">'
                    "詳細</a></td></tr>"
                )
            body += "</table>"
        if self._json_requested():
            self._respond_json(
                200,
                {
                    "runs": views,
                    "write_mode": self.approval_flow.mode,
                    "requires_user_approval": True,
                },
                send_body=send_body,
            )
        else:
            self._respond_html(
                200, body, send_body=send_body, title="自己改善承認"
            )

    def _self_improve_detail(self, run_id: str, *, send_body: bool) -> None:
        try:
            state = load_self_improvement_run(self.settings, run_id)
        except SelfImprovementError as exc:
            raise WriteRouteError(str(exc), 404) from exc
        view = build_improvement_approval_view(state)
        csrf = self._csrf_token()
        risk = view.get("risk") or {}
        additional = view.get("additional_approval") or {}
        fix_execution = view.get("fix_execution")
        fix_execution_status = (
            fix_execution.get("implementation_status")
            if isinstance(fix_execution, dict)
            else "未開始"
        )

        def _items(values: object) -> str:
            items = "".join(
                f"<li>{_esc(item)}</li>" for item in (values or [])  # type: ignore[union-attr]
            )
            return items or "<li>なし</li>"

        actions = ""
        if view.get("status") == "awaiting_approval":
            for action, label in (("accept", "採用"), ("reject", "拒否")):
                actions += (
                    '<form method="post" '
                    f'action="/write/self-improve/{_esc(run_id)}/request" '
                    'style="display:inline">'
                    f'{_hidden("csrf_token", csrf)}{_hidden("action", action)}'
                    f'<button type="submit">{label}</button></form> '
                )
        elif (
            view.get("status") == "approved"
            and additional.get("required")
            and additional.get("status") == "pending"
        ):
            actions = (
                '<form method="post" '
                f'action="/write/self-improve/{_esc(run_id)}/request">'
                f'{_hidden("csrf_token", csrf)}{_hidden("action", "additional")}'
                '<button type="submit">高リスク追加承認を依頼</button></form>'
            )
        elif view.get("status") == "ready_for_implementation" and not view.get(
            "fix_execution"
        ):
            actions = (
                '<form method="post" '
                f'action="/write/self-improve/{_esc(run_id)}/request">'
                f'{_hidden("csrf_token", csrf)}{_hidden("action", "fix")}'
                '<button type="submit">隔離 worktree で実装を依頼</button></form>'
            )
        body = f"""
        <h1>自己改善提案の確認</h1>{self._nav(csrf)}
        <p>run: {_esc(run_id)} / 状態: {_esc(view.get('status'))}
        / 優先度: {_esc(view.get('priority'))}</p>
        <p class="empty">{_esc(self._write_mode_message())}</p>
        <p><strong>{_esc(view.get('title'))}</strong></p>
        <h2>問題概要</h2><p>{_esc(view.get('overview'))}</p>
        <h2>発生回数</h2><p>{_esc(view.get('occurrence_count'))}</p>
        <h2>関連 trace_id</h2><ul>{_items(view.get('trace_ids'))}</ul>
        <h2>推定原因</h2><p>{_esc(view.get('suspected_cause'))}</p>
        <h2>改善案</h2><p>{_esc(view.get('proposed_improvement'))}</p>
        <h2>リスク</h2><p>{_esc(risk.get('level'))}
        / {_esc(' / '.join(risk.get('reasons') or []))}</p>
        <h2>受け入れ条件</h2><ul>{_items(view.get('acceptance_criteria'))}</ul>
        <h2>想定変更範囲</h2><ul>{_items(view.get('expected_change_scope'))}</ul>
        <h2>変更可能パス</h2><ul>{_items(view.get('expected_change_paths'))}</ul>
        <p>承認状態: {_esc((view.get('approval') or {}).get('status'))}
        / 追加承認: {_esc(additional.get('status') if additional else 'なし')}</p>
        <p>実装状態: {_esc(fix_execution_status)}</p>
        <p class="empty">承認されるまで実装処理は開始されません。
        実装は隔離 worktree だけで行い、main の変更・自動 PR 作成・merge は行いません。</p>
        <div>{actions}</div>
        """
        if self._json_requested():
            self._respond_json(200, view, send_body=send_body)
        else:
            self._respond_html(
                200, body, send_body=send_body, title="自己改善提案の確認"
            )

    def _self_improve_request(
        self, run_id: str, fields: dict[str, str], *, send_body: bool
    ) -> None:
        action = (fields.get("action") or "").strip()
        try:
            if action in ("accept", "reject"):
                result = create_decision_request(
                    self.settings,
                    run_id,
                    action,
                    session_hash=self._session_hash,
                    request_id=uuid.uuid4().hex,
                    flow=self.approval_flow,
                )
                if self._json_requested():
                    self._respond_json(201, result, send_body=send_body)
                else:
                    self._redirect(f"/write/operations/{result['operation']['id']}")
                return
            if action == "fix":
                result = create_fix_execution_request(
                    self.settings,
                    run_id,
                    session_hash=self._session_hash,
                    request_id=uuid.uuid4().hex,
                    flow=self.approval_flow,
                )
                if self._json_requested():
                    self._respond_json(201, result, send_body=send_body)
                else:
                    operation_id = result.get("operation_id") or result["operation"]["id"]
                    body = (
                        f"<h1>承認済み改善の実装依頼</h1>{self._nav(self._csrf_token())}"
                        "<p>確認フレーズ（この画面に一度だけ表示されます）:</p>"
                        f"<p><strong>{_esc(result.get('confirm_phrase'))}</strong></p>"
                        f'<p><a href="/write/operations/{_esc(operation_id)}">'
                        "承認画面へ進む</a></p>"
                        '<p class="empty">高リスク操作です。'
                        "操作詳細で確認フレーズ入力と再認証チェックを行ってください。</p>"
                    )
                    self._respond_html(
                        200,
                        body,
                        send_body=send_body,
                        title="承認済み改善の実装依頼",
                    )
                return
            if action == "additional":
                result = create_additional_approval_request(
                    self.settings,
                    run_id,
                    session_hash=self._session_hash,
                    request_id=uuid.uuid4().hex,
                    flow=self.approval_flow,
                )
                if self._json_requested():
                    self._respond_json(201, result, send_body=send_body)
                else:
                    operation_id = result.get("operation_id") or result["operation"]["id"]
                    body = (
                        f"<h1>高リスク追加承認の依頼</h1>{self._nav(self._csrf_token())}"
                        "<p>確認フレーズ（この画面に一度だけ表示されます）:</p>"
                        f"<p><strong>{_esc(result.get('confirm_phrase'))}</strong></p>"
                        f'<p><a href="/write/operations/{_esc(operation_id)}">'
                        "承認画面へ進む</a></p>"
                        '<p class="empty">操作詳細で確認フレーズ入力と再認証チェックを行ってください。</p>'
                    )
                    self._respond_html(
                        200,
                        body,
                        send_body=send_body,
                        title="高リスク追加承認の依頼",
                    )
                return
            raise WriteRouteError("操作が見つかりません", 404)
        except SelfImprovementError as exc:
            raise WriteRouteError(str(exc), 400) from exc

    def _university_form(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        csrf_field = _hidden("csrf_token", csrf)
        try:
            preview = build_move_preview(self.settings)
            summary = (
                f"移動候補: {preview['move_count']} 件 / 要確認: {preview['review_count']} 件 / "
                f"重複スキップ: {preview['skip_duplicate_count']} 件"
            )
            rows = "".join(
                f"<tr><td>{_esc(move.get('relative_source'))}</td>"
                f"<td>{_esc(move.get('proposed_filename'))}</td>"
                f"<td>{_esc(move.get('destination'))}</td></tr>"
                for move in preview["moves"][:50]
            )
        except Exception:
            preview = None
            summary = "計画を読み取れません。"
            rows = ""
        mode_note = ""
        if not getattr(self.approval_flow, "university_write", False):
            mode_note = (
                '<p class="empty">実行には gui --enable-university-write '
                "（loopback 限定）が必要です。依頼の作成・承認のみ可能です。</p>"
            )
        body = f"""
        <h1>大学ファイル整理（承認付き移動）</h1>{self._nav(csrf)}
        <p class="empty">{_esc(self._write_mode_message())}</p>
        <p>{_esc(summary)}</p>
        <p class="empty">実行対象は action=move のファイルだけです。review と skip_duplicate は実行しません。
        同名ファイルは上書きせず、失敗時は移動済みファイルを元へ戻してジャーナルを保存します。</p>
        {mode_note}
        <table><tr><th>移動元</th><th>提案ファイル名</th><th>移動先</th></tr>{rows}</table>
        <form method="post" action="/write/university/request">
          {csrf_field}
          <button type="submit">高リスク承認依頼を作成</button>
        </form>
        <p class="muted">依頼作成時点では実ファイルは変更されません。</p>
        """
        if self._json_requested():
            self._respond_json(
                200,
                {
                    "preview": preview,
                    "write_mode": self.approval_flow.mode,
                    "requires_reauth": True,
                },
                send_body=send_body,
            )
        else:
            self._respond_html(
                200, body, send_body=send_body, title="大学ファイル整理"
            )

    def _university_request(self, *, send_body: bool) -> None:
        try:
            result = create_move_request(
                self.settings,
                session_hash=self._session_hash,
                flow=self.approval_flow,
            )
        except (UniversityMoveError, WriteError) as exc:
            raise WriteRouteError(str(exc), 400) from exc
        if self._json_requested():
            self._respond_json(201, result, send_body=send_body)
            return
        operation_id = result["operation_id"]
        csrf = self._csrf_token()
        body = (
            f"<h1>大学ファイル移動の承認依頼</h1>{self._nav(csrf)}"
            "<p>確認フレーズ（この画面に一度だけ表示されます）:</p>"
            f"<p><strong>{_esc(result.get('confirm_phrase'))}</strong></p>"
            f"<p>移動候補: {_esc(result.get('move_count'))} 件 / "
            f"計画指紋: {_esc(result.get('plan_hash'))}</p>"
            f'<p><a href="/write/operations/{_esc(operation_id)}">承認画面へ進む</a></p>'
            '<p class="empty">高リスク操作です。操作詳細で確認フレーズ入力と再認証チェックを行ってください。</p>'
        )
        self._respond_html(
            200, body, send_body=send_body, title="大学ファイル移動の承認依頼"
        )

    def _detail(self, operation_id: str, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        detail = self.approval_flow.detail(operation_id, self._session_hash)
        if detail is None:
            raise WriteRouteError("操作が見つかりません", 404)
        operation = detail["operation"]
        preview = operation.get("preview") or {}
        actions = ""
        if operation["status"] == "PREVIEWED" and not detail["stale"]:
            high_risk_fields = ""
            if operation["risk"] == "high":
                high_risk_fields = (
                    '<label>確認フレーズ '
                    '<input name="confirm_phrase" required></label>'
                    '<label><input type="checkbox" name="reauth" value="1" required>'
                    "再認証済み</label>"
                )
            actions = (
                f'<form method="post" action="/write/operations/{_esc(operation_id)}/approve">'
                f"{_hidden('csrf_token', csrf)}{high_risk_fields}"
                '<button type="submit">承認</button></form>'
                f'<form method="post" action="/write/operations/{_esc(operation_id)}/reject">'
                f"{_hidden('csrf_token', csrf)}<button type=\"submit\">拒否</button></form>"
            )
        elif operation["status"] == "APPROVED":
            execute_label = "Dry-run 実行" if self.approval_flow.dry_run else "実行"
            actions = (
                f'<form method="post" action="/write/operations/{_esc(operation_id)}/execute">'
                f"{_hidden('csrf_token', csrf)}<button type=\"submit\">{execute_label}</button></form>"
            )
        warning = '<p class="error">対象データが変更されました。再プレビューが必要です。</p>' if detail["stale"] else ""
        status_notice = ""
        if operation["status"] == "SUCCEEDED":
            result_data = operation.get("result") or {}
            if result_data.get("files_changed"):
                status_notice = '<p class="notice">実行が完了しました。ファイル移動を反映済みです。</p>'
            elif result_data.get("domain_db_changed"):
                status_notice = '<p class="notice">実行が完了しました。対象DBに反映済みです。</p>'
            else:
                status_notice = '<p class="notice">プレビュー実行が完了しました（ドメインDBは未変更です）。</p>'
        elif operation["status"] == "FAILED":
            status_notice = (
                '<p class="error">実行に失敗しました: '
                f"{_esc(operation.get('error') or '詳細不明')}</p>"
            )
        elif operation["status"] == "EXECUTION_UNKNOWN":
            status_notice = '<p class="error">実行結果が未確定です。状態を確認してください。</p>'
        target = preview.get("target") or {}
        target_html = ""
        if target:
            target_details = "".join(
                f"<li>{_esc(line)}</li>" for line in target.get("details") or []
            )
            target_html = (
                f"<h2>確認対象</h2><p><strong>{_esc(target.get('title'))}</strong> "
                f"/ 状態: {_esc(target.get('status'))}</p>"
                f"<ul>{target_details}</ul>"
            )
        events = "".join(
            f"<li>{_esc(event['created_at'])} {_esc(event['event'])}</li>" for event in detail["events"]
        )
        body = f"""
        <h1>操作詳細</h1>{self._nav(csrf)}
        <p>ID: {_esc(operation['id'])} / 種別: {_esc(operation['kind'])} / リスク: {_esc(operation['risk'])}</p>
        <p>状態: {_esc(operation['status'])} / 作成: {_esc(operation['created_at'])}
        / 期限: {_esc(operation['expires_at'])}</p>
        {warning}
        {status_notice}
        {target_html}
        <h2>変更内容</h2><pre>{_esc(json.dumps(preview, ensure_ascii=False, indent=2))}</pre>
        <h2>実行結果</h2><pre>{_esc(json.dumps(operation.get('result') or {}, ensure_ascii=False, indent=2))}</pre>
        <h2>監査</h2><ul>{events}</ul>
        <div>{actions}</div>
        """
        if self._json_requested():
            self._respond_json(200, detail, send_body=send_body)
        else:
            self._respond_html(200, body, send_body=send_body, title="操作詳細")

    def _audit(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        audit = self.approval_flow.audit()
        rows = "".join(
            "<tr>"
            f"<td>{_esc(item['created_at'])}</td><td>{_esc(item['id'][:12])}</td>"
            f"<td>{_esc(item['kind'])}</td><td>{_esc(item['risk'])}</td>"
            f"<td>{_esc(item['status'])}</td><td>{_esc(item['error'] or '-')}</td></tr>"
            for item in audit["operations"]
        )
        chain = "整合" if audit["chain_valid"] else "不整合"
        body = f"""
        <h1>Audit Dashboard</h1>{self._nav(csrf)}
        <p>ハッシュチェーン: {chain} / 検証時刻: {_esc(audit['checked_at'])}</p>
        <form method="post" action="/write/audit/verify">{_hidden('csrf_token', csrf)}
        <button type="submit">再検証</button></form>
        <table><tr><th>日時</th><th>ID</th><th>操作</th><th>リスク</th><th>状態</th><th>エラー</th></tr>{rows}</table>
        """
        if self._json_requested():
            self._respond_json(200, audit, send_body=send_body)
        else:
            self._respond_html(200, body, send_body=send_body, title="Audit Dashboard")

    def _notifications(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        notices = self.approval_flow.notifications(self._session_hash)
        rows = "".join(
            f"<li>{_esc(item['type'])}: {_esc(item['id'][:12])} "
            f"{_esc(item['kind'])} / {_esc(item['message'])}</li>"
            for item in notices
        )
        body = f"<h1>Notification Center</h1>{self._nav(csrf)}<ul>{rows or '<li>通知はありません</li>'}</ul>"
        if self._json_requested():
            self._respond_json(200, {"notifications": notices}, send_body=send_body)
        else:
            self._respond_html(200, body, send_body=send_body, title="通知")

    def _batch_form(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        candidates = self.approval_flow.batch_preview(
            [operation.id for operation in self.approval_flow.store.list_operations(self._session_hash, limit=50)],
            self._session_hash,
        )
        rows = ""
        for item in candidates:
            rows += (
                f"<li>{_esc(item['id'][:12])} {_esc(item.get('kind', '-'))} / "
                f"{_esc(item.get('risk', '-'))} / {_esc(item.get('status', '-'))} / "
                f"{'対象' if item['eligible'] else '対象外'}</li>"
            )
        checkboxes = "".join(
            f'<label><input type="checkbox" name="operation_ids" value="{_esc(item["id"])}"> '
            f'{_esc(item["id"][:12])}</label><br>'
            for item in candidates
            if item["eligible"]
        )
        body = f"""
        <h1>Batch Approval</h1>{self._nav(csrf)}
        <p class="empty">高リスク・期限切れ・対象変更済みの操作は一括承認の対象外です。</p>
        <p class="empty">一括操作は承認のみです。実行は各操作の詳細画面で行います。</p>
        <ul>{rows or '<li>操作がありません</li>'}</ul>
        <form method="post" action="/write/batch/approve">
          {_hidden('csrf_token', csrf)}
          {checkboxes}
          <label><input type="checkbox" name="final_confirm" value="1"> 最終確認しました</label>
          <button type="submit">一括承認</button>
        </form>
        """
        if self._json_requested():
            self._respond_json(200, {"candidates": candidates}, send_body=send_body)
        else:
            self._respond_html(200, body, send_body=send_body, title="一括承認")

    def _batch_approve(self, fields: dict[str, str], *, send_body: bool) -> None:
        ids = getattr(self, "_parsed_form", {}).get("operation_ids", [])
        results = self.approval_flow.batch_approve(
            ids,
            self._session_hash,
            final_confirm=fields.get("final_confirm") == "1",
            request_id=uuid.uuid4().hex,
        )
        rows = "".join(
            f"<li>{_esc(item['id'][:12])}: {_esc(item['status'])} {_esc(item['reason'])}</li>"
            for item in results
        )
        body = f"<h1>一括承認結果</h1>{self._nav(self._csrf_token())}<ul>{rows}</ul>"
        if self._json_requested():
            self._respond_json(200, {"results": results}, send_body=send_body)
        else:
            self._respond_html(200, body, send_body=send_body, title="一括承認結果")

    def _undo(self, operation_id: str, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        plan = self.approval_flow.undo_plan(operation_id, self._session_hash)
        if plan is None:
            raise WriteRouteError("操作が見つかりません", 404)
        body = (
            f"<h1>Undo / Rollback 設計</h1>{self._nav(csrf)}"
            f"<p>操作: {_esc(operation_id[:12])} / 取り消し可能: {_esc(plan['reversible'])}</p>"
            f"<pre>{_esc(json.dumps(plan, ensure_ascii=False, indent=2))}</pre>"
            "<p class=\"empty\">実際の取り消しは実行されません。訂正履歴を残す設計です。</p>"
        )
        if self._json_requested():
            self._respond_json(200, plan, send_body=send_body)
        else:
            self._respond_html(200, body, send_body=send_body, title="Undo")

    def _history(self, *, send_body: bool) -> None:
        csrf = self._csrf_token()
        history = self.approval_flow.history(self._session_hash)
        rows = "".join(
            "<tr>"
            f"<td>{_esc(item['finished_at'] or '-')}</td><td>{_esc(item['id'][:12])}</td>"
            f"<td>{_esc(item['kind'])}</td><td>{_esc(item['status'])}</td>"
            f"<td>{_esc(item['error'] or '-')}</td></tr>"
            for item in history
        )
        body = (
            f"<h1>Execution History</h1>{self._nav(csrf)}"
            f"<table><tr><th>日時</th><th>ID</th><th>操作</th><th>結果</th><th>エラー</th></tr>{rows}</table>"
        )
        if self._json_requested():
            self._respond_json(200, {"history": history}, send_body=send_body)
        else:
            self._respond_html(200, body, send_body=send_body, title="履歴")
