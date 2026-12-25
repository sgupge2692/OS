"""承認フローのアプリケーション層。

Dry-run モードではドメインDBを一切変更せず、操作レコードと監査ログだけを更新する。
"""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from typing import Any

from core.config import Settings
from core.gui_write import (
    GuiWriteStore,
    InvalidStateError,
    WriteValidationError,
    ensure_auth_token,
    get_operation,
    normalize_payload,
    target_snapshot,
)


class ApprovalError(Exception):
    """承認フローの検証失敗。"""


class ApprovalFlow:
    def __init__(
        self,
        settings: Settings,
        store: GuiWriteStore | None = None,
        *,
        dry_run: bool = True,
        focus_write: bool = False,
        domain_write: bool = False,
        improvement_write: bool = False,
        self_improvement_write: bool = False,
        university_write: bool = False,
    ):
        if (
            not dry_run
            and not focus_write
            and not domain_write
            and not improvement_write
            and not self_improvement_write
            and not university_write
        ):
            raise ApprovalError(
                "本番書き込みは明示的に有効化してください"
            )
        self.settings = settings
        self.store = store or GuiWriteStore(settings.data_root / "gui_operations.db")
        self.auth_token_path = settings.data_root / "gui_auth_token"
        ensure_auth_token(self.auth_token_path)
        self.dry_run = dry_run
        self.focus_write = focus_write
        self.domain_write = domain_write
        self.improvement_write = improvement_write
        self.self_improvement_write = self_improvement_write
        self.university_write = university_write

    def _writes_focus(self, kind: str) -> bool:
        return (
            (self.focus_write or self.domain_write)
            and not self.dry_run
            and kind.startswith("focus.")
        )

    def _writes_domain(self, kind: str) -> bool:
        return self.domain_write and not self.dry_run and kind.startswith(
            ("study.", "fitness.", "career.", "knowledge.")
        )

    def _writes_improvement(self, kind: str) -> bool:
        return (
            self.improvement_write
            and not self.dry_run
            and kind.startswith("improvement.")
        )

    def _writes_self_improvement(self, kind: str) -> bool:
        return (
            self.self_improvement_write
            and not self.dry_run
            and kind.startswith("self_improve.")
        )

    def _writes_university(self, kind: str) -> bool:
        return (
            self.university_write
            and not self.dry_run
            and kind == "university.move"
        )

    @property
    def mode(self) -> str:
        if self.dry_run:
            return "dry_run"
        if self.domain_write:
            return "domain_write"
        if self.improvement_write:
            return "improvement_write"
        if self.focus_write:
            return "focus_write"
        if self.self_improvement_write:
            return "self_improvement_write"
        if self.university_write:
            return "university_write"
        return "dry_run"

    def _improvement_target(self, kind: str, payload: dict) -> dict | None:
        from core.adaptive_planning import AdaptivePlanningError, AdaptivePlanStore
        from core.improvement_loop import ImprovementError, ImprovementStore

        database = self.settings.data_root / "improvement.db"
        if not database.exists():
            return None
        try:
            if kind.startswith("improvement.plan."):
                adjustment = AdaptivePlanStore(database, readonly=True).get(
                    payload["adjustment_id"]
                )
                if adjustment is None:
                    return None
                before = adjustment.get("before") or {}
                after = adjustment.get("after") or {}
                return {
                    "type": "plan_adjustment",
                    "id": adjustment["adjustment_id"],
                    "title": f"学習計画 {adjustment['plan_id']} の学習時間変更",
                    "status": adjustment.get("status"),
                    "details": [
                        f"1日の学習時間: {before.get('daily_minutes', '未登録')}分 → "
                        f"{after.get('daily_minutes', '未登録')}分",
                        f"理由: {adjustment.get('reason') or '未登録'}",
                    ],
                }
            store = ImprovementStore(database, readonly=True)
            if kind == "improvement.experiment.start":
                proposal = store.get(payload["proposal_id"])
                if proposal is None:
                    return None
                duration = payload.get("duration_days") or 14
                details = [
                    f"対象指標: {proposal.get('target_metric')} / "
                    f"期待方向: {proposal.get('expected_direction')}",
                    f"期間: {duration}日 / 開始日: {payload.get('started_on') or '実行日'}",
                    f"変更案: {proposal.get('proposed_change')}",
                ]
                details.extend(
                    f"根拠: {item}" for item in proposal.get("evidence") or []
                )
                return {
                    "type": "experiment_start",
                    "id": proposal["proposal_id"],
                    "title": f"実験開始: {proposal['title']}",
                    "status": proposal.get("status"),
                    "details": details,
                }
            if kind.startswith("improvement.experiment."):
                experiment = store.get_experiment(payload["experiment_id"])
                if experiment is None:
                    return None
                action = "終了" if kind.endswith(".finish") else "評価"
                details = [
                    f"期間: {experiment.get('started_on')} 〜 {experiment.get('ends_on')}",
                    f"状態: {experiment.get('status')}",
                    f"比較: A={experiment.get('variant_a') or '通常'} / "
                    f"B={experiment.get('variant_b') or '未設定'}",
                ]
                if kind.endswith(".finish"):
                    details.append(f"終了日: {payload.get('ended_on') or '実行日'}")
                result = experiment.get("result") or {}
                if result:
                    details.append(
                        f"判定: {result.get('effect')} / 信頼度: {result.get('confidence')}"
                    )
                    details.append(f"理由: {result.get('reason')}")
                proposal = store.get(experiment["proposal_id"])
                if proposal:
                    details.extend(
                        f"根拠: {item}" for item in proposal.get("evidence") or []
                    )
                return {
                    "type": "experiment",
                    "id": experiment["experiment_id"],
                    "title": f"実験{action}: {experiment['title']}",
                    "status": experiment.get("status"),
                    "details": details,
                }
            proposal = store.get(payload["proposal_id"])
            if proposal is None:
                return None
            action = {
                "accept": "採用",
                "reject": "拒否",
                "update": "更新",
            }.get(kind.rsplit(".", 1)[-1], "操作")
            details = [
                f"対象指標: {proposal.get('target_metric')} / "
                f"期待方向: {proposal.get('expected_direction')}",
                f"基準値: {proposal.get('baseline') if proposal.get('baseline') is not None else '未登録'}",
                f"変更案: {proposal.get('proposed_change')}",
                f"信頼度: {proposal.get('confidence')}",
            ]
            details.extend(f"根拠: {item}" for item in proposal.get("evidence") or [])
            if payload.get("note"):
                details.append(f"メモ: {payload['note']}")
            return {
                "type": "proposal",
                "id": proposal["proposal_id"],
                "title": f"改善提案を{action}: {proposal['title']}",
                "status": proposal.get("status"),
                "details": details,
            }
        except (
            AdaptivePlanningError,
            ImprovementError,
            KeyError,
            TypeError,
            ValueError,
            sqlite3.Error,
        ):
            return None

    def _self_improvement_target(self, kind: str, payload: dict) -> dict:
        from services.self_improvement import (
            SelfImprovementError,
            approval_payload_for_run,
            build_improvement_approval_view,
            load_self_improvement_run,
            validate_self_improvement_target,
        )

        try:
            state = load_self_improvement_run(self.settings, payload["run_id"])
            validate_self_improvement_target(state, payload, kind)
        except (SelfImprovementError, KeyError, TypeError, ValueError) as exc:
            raise ApprovalError(
                f"自己改善の承認対象を確認できません: {exc}"
            ) from exc
        view = build_improvement_approval_view(state)
        expected = approval_payload_for_run(state)
        if expected["proposal_hash"] != payload["proposal_hash"]:
            raise ApprovalError("承認対象の改善提案が変更されています")
        risk = view.get("risk") or {}
        details = [
            f"問題概要: {view.get('overview')}",
            f"発生回数: {view.get('occurrence_count')}",
            f"関連 trace_id: {', '.join(view.get('trace_ids') or []) or 'なし'}",
            f"推定原因: {view.get('suspected_cause')}",
            f"改善案: {view.get('proposed_improvement')}",
            f"リスク: {risk.get('level')} / {' / '.join(risk.get('reasons') or [])}",
            "受け入れ条件: " + " / ".join(view.get("acceptance_criteria") or []),
            "想定変更範囲: " + " / ".join(view.get("expected_change_scope") or []),
            "変更可能パス: " + " / ".join(view.get("expected_change_paths") or []),
            "実装状態: "
            + str(
                (view.get("fix_execution") or {}).get("implementation_status")
                if isinstance(view.get("fix_execution"), dict)
                else "未実行"
            ),
        ]
        return {
            "type": "self_improvement",
            "id": state["run_id"],
            "title": f"自己改善提案を確認: {view.get('title')} ({kind.rsplit('.', 1)[-1]})",
            "status": view.get("status"),
            "priority": view.get("priority"),
            "details": details,
            "fields": view,
        }

    def _domain_target(self, kind: str, payload: dict) -> dict | None:
        if kind == "study.session.add":
            return {
                "type": "study_session",
                "id": "new",
                "title": f"学習記録: {payload.get('course', '')}",
                "status": "新規作成",
                "details": [
                    f"科目: {payload.get('course', '')}",
                    f"学習日: {payload.get('studied_on') or '今日'} / 時間: {payload.get('minutes')}分",
                    f"教材: {payload.get('material') or '未指定'}",
                    f"ページ: {payload.get('start_page', '-')} - {payload.get('end_page', '-')}",
                ],
            }
        if kind == "study.task.add":
            return {
                "type": "study_task",
                "id": "new",
                "title": f"学習TODO: {payload.get('title', '')}",
                "status": "新規作成",
                "details": [
                    f"科目: {payload.get('course', '')}",
                    f"期限: {payload.get('due_on') or '未指定'} / 優先度: {payload.get('priority') or 'normal'}",
                    f"見積: {payload.get('estimated_minutes') or '-'}分",
                ],
            }
        if kind == "study.plan.create":
            return {
                "type": "study_plan",
                "id": "new",
                "title": f"学習計画: {payload.get('course', '')}",
                "status": "新規作成",
                "details": [
                    f"教材: {payload.get('material') or '未指定'}",
                    f"ページ: {payload.get('start_page')} - {payload.get('end_page')}",
                    f"試験日: {payload.get('exam_on')} / 1日: {payload.get('daily_minutes') or 60}分",
                    f"難易度: {payload.get('difficulty') or 'normal'}",
                ],
            }
        if kind == "fitness.exercise.add":
            return {
                "type": "fitness_exercise",
                "id": "new",
                "title": f"筋トレ種目: {payload.get('name', '')}",
                "status": "新規作成",
                "details": [
                    f"種目名: {payload.get('name', '')}",
                    f"部位: {payload.get('muscle_group') or '未指定'} / 単位: {payload.get('unit') or 'kg'}",
                ],
            }
        if kind == "fitness.log_set":
            return {
                "type": "fitness_set",
                "id": "new",
                "title": f"筋トレ記録: {payload.get('exercise', '')}",
                "status": "新規作成",
                "details": [
                    f"種目: {payload.get('exercise', '')}",
                    f"重量: {payload.get('weight_kg') or '自重'} / 回数: {payload.get('reps')}回",
                    f"日付: {payload.get('performed_on') or '今日'} / RPE: {payload.get('rpe') or '-'}",
                ],
            }
        if kind == "career.task.add":
            return {
                "type": "career_task",
                "id": "new",
                "title": f"就活TODO: {payload.get('title', '')}",
                "status": "新規作成",
                "details": [
                    f"応募: {payload.get('application') or '指定なし'}",
                    f"期限: {payload.get('due_on') or '未指定'} / 優先度: {payload.get('priority') or 'normal'}",
                    f"見積: {payload.get('estimated_minutes') or '-'}分",
                ],
            }
        if kind == "knowledge.add_source":
            return {
                "type": "knowledge_source",
                "id": "new",
                "title": f"知識ソース: {payload.get('title', '')}",
                "status": "新規作成",
                "details": [
                    f"種別: {payload.get('kind') or 'note'}",
                    f"本文: {len(payload.get('content', ''))}文字 / タグ: {payload.get('tags') or 'なし'}",
                    f"URL: {payload.get('source_url') or 'なし'}",
                ],
            }
        return None

    def _university_target(self, kind: str, payload: dict) -> dict:
        from services.university_move import (
            MAX_MOVE_ACTIONS,
            UniversityMoveError,
            build_move_preview,
        )
        from services.university_organization import UniversityOrganizationError

        try:
            preview = build_move_preview(self.settings)
        except (UniversityMoveError, UniversityOrganizationError) as exc:
            raise WriteValidationError(str(exc)) from exc
        if payload.get("plan_hash") != preview["plan_hash"]:
            raise WriteValidationError(
                "計画が変更されました。再スキャンして新しい承認依頼を作成してください"
            )
        if preview["move_count"] == 0:
            raise WriteValidationError("移動対象のファイルがありません")
        if preview["move_count"] > MAX_MOVE_ACTIONS:
            raise WriteValidationError(
                f"一度に移動できる件数の上限を超えています: {preview['move_count']} > {MAX_MOVE_ACTIONS}"
            )
        details = [
            f"移動: {preview['move_count']} 件 / 要確認: {preview['review_count']} 件 / "
            f"重複スキップ: {preview['skip_duplicate_count']} 件",
            "実行対象は action=move のファイルだけです（review と skip_duplicate は実行しません）",
            "同名ファイルの上書きとシンボリックリンクの追跡は行いません",
        ]
        for move in preview["moves"]:
            details.append(
                f"{move.get('relative_source')} → {move.get('proposed_filename')}"
            )
        return {
            "type": "university_move",
            "id": preview["plan_hash"][:12],
            "title": f"大学ファイルを {preview['move_count']} 件移動",
            "status": "承認待ち（未実行）",
            "plan_hash": preview["plan_hash"],
            "move_count": preview["move_count"],
            "details": details,
            "moves": preview["moves"],
        }

    def proposal(self, kind: str, raw_payload: dict) -> dict:
        spec = get_operation(kind)
        payload = normalize_payload(kind, raw_payload)
        target_hash = target_snapshot(self.settings, spec.store)
        if self._writes_focus(kind):
            warnings = [
                "承認・実行後に Focus DB へ書き込みます",
                "実行時に一時停止・再開・終了の状態を再検証します",
            ]
        elif self._writes_domain(kind):
            warnings = [
                f"承認・実行後に {spec.store}.db へ書き込みます",
                "実行時に既存データとの重複・整合性を再検証します",
            ]
        elif self._writes_improvement(kind):
            warnings = [
                "承認・実行後に improvement.db へ書き込みます",
                "提案の状態遷移を実行時に再検証します",
            ]
        elif kind == "self_improve.fix_execute":
            warnings = [
                "承認・実行後に隔離 worktree で実装・テスト・レビューを行います",
                "承認済みの変更範囲外は拒否し、結果だけを自己改善 run に保存します",
                "main の変更、commit、push、PR 作成、merge、外部公開は行いません",
            ]
        elif self._writes_self_improvement(kind):
            warnings = [
                "承認・実行後に自己改善 run の状態のみ更新します",
                "実行時に承認待ち状態と対象提案の指紋を再検証します",
                "実装処理の開始・外部公開は行いません",
            ]
        elif spec.store == "university":
            warnings = [
                "承認・実行後に実ファイルを移動します（データベースは変更しません）",
                "実行時に計画の指紋と各ファイルのハッシュ・移動先を再検証します",
                "同名ファイルの上書き、review の実行、シンボリックリンクの追跡は行いません",
                "途中で失敗した場合は移動済みファイルを元へ戻し、ジャーナルへ記録します",
            ]
        else:
            warnings = [
                "Dry-run のためドメインDBは変更されません",
                "実行結果は本番実行の成功を意味しません",
            ]
        preview = {
            "summary": f"{kind} / {spec.core_method}",
            "payload": payload,
            "risk": spec.risk,
            "target_store": spec.store,
            "target_record_ids": [],
            "warnings": warnings,
            "feasible": True,
            "reversible": "訂正履歴を残す形で対応可能",
        }
        if spec.store in ("study", "fitness", "career", "knowledge"):
            target = self._domain_target(kind, payload)
            if target:
                preview["summary"] = target["title"]
                preview["target"] = target
        elif spec.store == "improvement":
            target = self._improvement_target(kind, payload)
            if target:
                preview["summary"] = target["title"]
                preview["target"] = target
        elif spec.store == "self_improvement":
            target = self._self_improvement_target(kind, payload)
            preview["summary"] = target["title"]
            preview["target"] = target
        elif spec.store == "university":
            target = self._university_target(kind, payload)
            preview["summary"] = target["title"]
            preview["target"] = target
            preview["reversible"] = (
                "失敗時は移動済みファイルを元へ戻し、ジャーナルを保存します"
            )
            preview["impact"] = {
                "store": spec.store,
                "record_count": target["move_count"],
                "core_method": spec.core_method,
                "files_changed": True,
                "domain_db_changed": False,
            }
        impact = preview.get("impact") or {
            "store": spec.store,
            "record_count": 1,
            "core_method": spec.core_method,
            "domain_db_changed": False,
        }
        return {
            "kind": kind,
            "risk": spec.risk,
            "payload": payload,
            "preview": preview,
            "target_hash": target_hash,
            "impact": impact,
        }

    def simulate(self, kind: str, raw_payload: dict) -> dict:
        proposal = self.proposal(kind, raw_payload)
        proposal["operation_created"] = False
        proposal["domain_db_changed"] = False
        return proposal

    def create(
        self,
        kind: str,
        raw_payload: dict,
        session_hash: str,
        *,
        request_id: str | None = None,
        idempotency_key: str | None = None,
    ) -> dict:
        proposal = self.proposal(kind, raw_payload)
        if idempotency_key:
            operation, created = self.store.create_idempotent(
                kind,
                proposal["payload"],
                session_hash,
                idempotency_key,
                request_id=request_id,
            )
        else:
            operation = self.store.create_operation(
                kind, proposal["payload"], session_hash, request_id=request_id
            )
            created = True
        if created or operation.status == "DRAFT":
            try:
                operation = self.store.save_preview(
                    operation.id,
                    session_hash,
                    operation.payload_hash,
                    proposal["preview"],
                    proposal["target_hash"],
                    request_id=request_id,
                )
            except InvalidStateError:
                pass
        result = self.detail(operation.id, session_hash) or {}
        result["idempotent_reused"] = not created
        return result

    def detail(self, operation_id: str, session_hash: str | None) -> dict | None:
        operation = self.store.get(operation_id, session_hash)
        if operation is None:
            return None
        current_hash = target_snapshot(self.settings, operation.target_store or "study")
        stale = operation.preview_target_hash is not None and operation.preview_target_hash != current_hash
        return {
            "operation": operation.to_dict(),
            "risk": operation.risk,
            "stale": stale,
            "events": self.store.events(operation.id),
            "dry_run": self.dry_run,
            "domain_db_changed": False,
        }

    def pending(self, session_hash: str) -> list[dict]:
        return [
            {
                "id": item.id,
                "kind": item.kind,
                "risk": item.risk,
                "status": item.status,
                "created_at": item.created_at,
                "expires_at": item.expires_at,
            }
            for item in self.store.list_operations(session_hash)
            if item.status not in ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED", "EXECUTION_UNKNOWN")
        ]

    def history(self, session_hash: str) -> list[dict]:
        return [
            {
                "id": item.id,
                "kind": item.kind,
                "status": item.status,
                "result": item.result,
                "error": item.error,
                "finished_at": item.finished_at,
            }
            for item in self.store.list_operations(session_hash, limit=100)
            if item.status in ("SUCCEEDED", "FAILED", "CANCELLED", "EXPIRED", "EXECUTION_UNKNOWN")
        ]

    def undo_plan(self, operation_id: str, session_hash: str) -> dict | None:
        operation = self.store.get(operation_id, session_hash)
        if operation is None:
            return None
        if operation.risk != "low":
            return {
                "operation_id": operation_id,
                "reversible": False,
                "destructive": True,
                "requires_approval": True,
                "reason": "高リスク操作は自動取り消しの対象外です",
                "domain_db_changed": False,
            }
        return {
            "operation_id": operation_id,
            "kind": operation.kind,
            "reversible": True,
            "destructive": False,
            "requires_approval": True,
            "compensation": (
                f"{operation.kind} の追加レコードを訂正対象として記録し、"
                "取り消し履歴を追記する。元レコードは削除しない。"
            ),
            "history_preserved": True,
            "executed": False,
            "domain_db_changed": False,
        }

    def batch_preview(self, operation_ids: list[str], session_hash: str) -> list[dict]:
        result = []
        for operation_id in operation_ids[:50]:
            detail = self.detail(operation_id, session_hash)
            if detail is None:
                result.append({"id": operation_id, "eligible": False, "reason": "操作が見つかりません"})
                continue
            operation = detail["operation"]
            eligible = operation["risk"] == "low" and operation["status"] == "PREVIEWED" and not detail["stale"]
            result.append(
                {
                    "id": operation_id,
                    "kind": operation["kind"],
                    "risk": operation["risk"],
                    "status": operation["status"],
                    "eligible": eligible,
                    "reason": "" if eligible else "低リスク・プレビュー済み・未変更の操作のみ対象です",
                }
            )
        return result

    def batch_approve(
        self,
        operation_ids: list[str],
        session_hash: str,
        *,
        final_confirm: bool = False,
        request_id: str | None = None,
    ) -> list[dict]:
        if not final_confirm:
            raise ApprovalError("一括承認には最終確認が必要です")
        results = []
        for item in self.batch_preview(operation_ids, session_hash):
            if not item["eligible"]:
                results.append({"id": item["id"], "status": "REJECTED", "reason": item["reason"]})
                continue
            try:
                operation = self.store.get(item["id"], session_hash)
                assert operation is not None
                approved, _ = self.approve(
                    item["id"], session_hash, operation.payload_hash, request_id=request_id
                )
                results.append({"id": item["id"], "status": approved["status"], "reason": ""})
            except (ApprovalError, InvalidStateError) as exc:
                results.append({"id": item["id"], "status": "FAILED", "reason": str(exc)})
        return results

    def notifications(self, session_hash: str) -> list[dict]:
        now = datetime.now(UTC)
        notices: dict[tuple[str, str], dict] = {}
        for item in self.store.list_operations(session_hash, limit=100):
            notice_type: str | None = None
            message = ""
            if item.status == "PREVIEWED":
                notice_type = "approval_pending"
                message = "承認待ちです"
                if item.preview_expires_at:
                    remaining = datetime.fromisoformat(item.preview_expires_at) - now
                    if remaining < timedelta(minutes=5):
                        notice_type = "approval_expiring"
                        message = "承認期限が近づいています"
            elif item.status == "APPROVED":
                notice_type = "approval_ready"
                message = "実行待ち（dry-run）です"
            elif item.status == "SUCCEEDED":
                notice_type = "succeeded"
                message = "dry-run が完了しました"
            elif item.status == "FAILED":
                notice_type = "failed"
                message = "実行に失敗しました"
            elif item.status == "EXECUTION_UNKNOWN":
                notice_type = "needs_retry"
                message = "実行結果が未確定です。確認が必要です"
            if notice_type is None:
                continue
            key = (notice_type, item.id)
            notices[key] = {
                "type": notice_type,
                "id": item.id,
                "kind": item.kind,
                "risk": item.risk,
                "status": item.status,
                "message": message,
                "expires_at": item.expires_at,
                "created_at": item.created_at,
            }
        return list(notices.values())

    def approve(
        self,
        operation_id: str,
        session_hash: str,
        payload_hash: str,
        *,
        confirm_phrase_value: str | None = None,
        reauthenticated: bool = False,
        request_id: str | None = None,
    ) -> tuple[dict, str]:
        operation, token = self.store.approve(
            operation_id,
            session_hash,
            payload_hash,
            confirm_phrase_value=confirm_phrase_value,
            reauthenticated=reauthenticated,
            request_id=request_id,
        )
        return operation.to_dict(), token

    def reject(self, operation_id: str, session_hash: str, *, request_id: str | None = None) -> dict:
        return self.store.cancel(operation_id, session_hash, request_id=request_id).to_dict()

    def execute_dry_run(
        self,
        operation_id: str,
        session_hash: str,
        payload_hash: str,
        approval_token: str,
    ) -> dict:
        if not self.dry_run:
            raise ApprovalError("Dry-run モード以外は有効化されていません")
        claimed = self.store.claim_execution(operation_id, session_hash, payload_hash, approval_token)
        if not claimed:
            raise ApprovalError("承認トークンが無効、期限切れ、または既に使用されています")
        detail = self.detail(operation_id, session_hash)
        operation = self.store.get(operation_id, session_hash)
        if detail is None or operation is None:
            raise ApprovalError("操作が見つかりません")
        if detail["stale"]:
            finished = self.store.finish_execution(
                operation_id, session_hash, success=False, error="対象データが変更されました（再プレビューが必要）"
            )
            return finished.to_dict()
        spec = get_operation(operation.kind)
        result: dict[str, Any] = {
            "dry_run": True,
            "would_write": {
                "core_method": spec.core_method,
                "store": spec.store,
                "payload": operation.payload,
            },
            "domain_db_changed": False,
            "simulated_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        return self.store.finish_execution(
            operation_id, session_hash, success=True, result=result
        ).to_dict()

    def execute(
        self,
        operation_id: str,
        session_hash: str,
        payload_hash: str,
        approval_token: str,
    ) -> dict:
        if self.dry_run:
            return self.execute_dry_run(
                operation_id, session_hash, payload_hash, approval_token
            )
        return self.execute_domain_write(
            operation_id, session_hash, payload_hash, approval_token
        )

    def execute_focus_write(
        self,
        operation_id: str,
        session_hash: str,
        payload_hash: str,
        approval_token: str,
    ) -> dict:
        return self.execute_domain_write(
            operation_id, session_hash, payload_hash, approval_token
        )

    def execute_domain_write(
        self,
        operation_id: str,
        session_hash: str,
        payload_hash: str,
        approval_token: str,
    ) -> dict:
        if self.dry_run:
            raise ApprovalError("Dry-run モード以外は有効化されていません")
        operation = self.store.get(operation_id, session_hash)
        if operation is None:
            raise ApprovalError("操作が見つかりません")
        if operation.kind == "university.move":
            if not self.university_write:
                raise ApprovalError("このモードでは大学ファイル移動を実行できません")
        elif operation.kind.startswith("focus."):
            if not (self.focus_write or self.domain_write):
                raise ApprovalError("このモードでは Focus 操作のみ実行できます")
        elif operation.kind.startswith("improvement."):
            if not self.improvement_write:
                raise ApprovalError("このモードでは改善提案の操作のみ実行できます")
        elif operation.kind.startswith("self_improve."):
            if not self.self_improvement_write:
                raise ApprovalError("このモードでは自己改善の操作を実行できません")
        elif operation.kind.startswith(("study.", "fitness.", "career.", "knowledge.")):
            if not self.domain_write:
                if self.focus_write and not self.improvement_write:
                    raise ApprovalError("このモードでは Focus 操作のみ実行できます")
                if self.improvement_write and not self.focus_write:
                    raise ApprovalError("このモードでは改善提案の操作のみ実行できます")
                raise ApprovalError("このモードで実行できる操作ではありません")
        else:
            if self.focus_write and not self.improvement_write:
                raise ApprovalError("このモードでは Focus 操作のみ実行できます")
            if self.improvement_write and not self.focus_write:
                raise ApprovalError("このモードでは改善提案の操作のみ実行できます")
            raise ApprovalError("このモードで実行できる操作ではありません")
        claimed = self.store.claim_execution(
            operation_id, session_hash, payload_hash, approval_token
        )
        if not claimed:
            raise ApprovalError("承認トークンが無効、期限切れ、または既に使用されています")
        detail = self.detail(operation_id, session_hash)
        if detail is None:
            raise ApprovalError("操作が見つかりません")
        if detail["stale"]:
            return self.store.finish_execution(
                operation_id,
                session_hash,
                success=False,
                error="対象データが変更されました（再プレビューが必要）",
            ).to_dict()
        spec = get_operation(operation.kind)
        try:
            if operation.kind == "university.move":
                written = self._apply_university(
                    operation.kind, operation.payload, operation_id=operation.id
                )
            elif operation.kind.startswith("focus."):
                written = self._apply_focus(operation.kind, operation.payload)
            elif operation.kind.startswith("self_improve."):
                written = self._apply_self_improvement(
                    operation.kind, operation.payload, operation_id=operation.id
                )
            elif operation.kind.startswith("improvement."):
                written = self._apply_improvement(operation.kind, operation.payload)
            else:
                written = self._apply_domain(operation.kind, operation.payload)
        except Exception as exc:
            from core.adaptive_planning import AdaptivePlanningError
            from core.career import CareerError
            from core.fitness import FitnessError
            from core.focus import FocusError
            from core.improvement_loop import ImprovementError
            from core.knowledge import KnowledgeError
            from core.study import StudyError
            from services.self_improvement import SelfImprovementError
            from services.university_move import UniversityMoveError

            if isinstance(
                exc,
                (
                    FocusError,
                    ImprovementError,
                    AdaptivePlanningError,
                    SelfImprovementError,
                    UniversityMoveError,
                    StudyError,
                    FitnessError,
                    CareerError,
                    KnowledgeError,
                ),
            ):
                return self.store.finish_execution(
                    operation_id, session_hash, success=False, error=str(exc)
                ).to_dict()
            raise
        result: dict[str, Any] = {
            "dry_run": False,
            "written": written,
            "domain_db_changed": spec.store != "university",
            "files_changed": spec.store == "university",
            "core_method": spec.core_method,
            "store": spec.store,
            "executed_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
        return self.store.finish_execution(
            operation_id, session_hash, success=True, result=result
        ).to_dict()

    def _apply_university(
        self, kind: str, payload: dict, *, operation_id: str | None = None
    ) -> dict:
        from services.university_move import execute_moves

        if kind != "university.move":
            raise ApprovalError("未対応の大学ファイル操作です")
        return execute_moves(
            self.settings,
            str(payload.get("plan_hash") or ""),
            operation_id=operation_id,
        )

    def _apply_domain(self, kind: str, payload: dict) -> dict:
        from datetime import date

        from core.career import CareerStore
        from core.fitness import FitnessStore
        from core.knowledge import KnowledgeStore
        from core.study import StudyStore

        if kind.startswith("study."):
            store = StudyStore(self.settings.data_root / "study.db")
            if kind == "study.session.add":
                session = store.add_session(
                    studied_on=payload.get("studied_on") or date.today(),
                    course=payload["course"],
                    minutes=payload["minutes"],
                    material=payload.get("material"),
                    start_page=payload.get("start_page"),
                    end_page=payload.get("end_page"),
                    notes=payload.get("notes"),
                )
                return {"session": session.to_dict()}
            if kind == "study.task.add":
                task = store.add_task(
                    course=payload["course"],
                    title=payload["title"],
                    due_on=payload.get("due_on"),
                    notes=payload.get("notes"),
                    priority=payload.get("priority", "normal"),
                    estimated_minutes=payload.get("estimated_minutes"),
                )
                return {"task": task.to_dict()}
            if kind == "study.plan.create":
                from skills.university.study_planner import create_plan

                return create_plan(
                    store,
                    course=payload["course"],
                    material=payload.get("material"),
                    start_page=payload["start_page"],
                    end_page=payload["end_page"],
                    exam_on=payload["exam_on"],
                    from_date=payload.get("from_date"),
                    daily_minutes=payload.get("daily_minutes", 60),
                    difficulty=payload.get("difficulty", "normal"),
                    rest_days=payload.get("rest_days"),
                    current_page=payload.get("current_page"),
                    include_review=payload.get("include_review", True),
                    today=payload.get("today"),
                )
            raise ApprovalError(f"未対応の学習操作です: {kind}")
        if kind == "fitness.exercise.add":
            store = FitnessStore(self.settings.data_root / "fitness.db")
            exercise = store.add_exercise(
                name=payload["name"],
                muscle_group=payload.get("muscle_group"),
                unit=payload.get("unit", "kg"),
                notes=payload.get("notes"),
            )
            return {"exercise": exercise.to_dict()}
        if kind == "fitness.log_set":
            store = FitnessStore(self.settings.data_root / "fitness.db")
            workout_set = store.log_set(
                exercise=payload["exercise"],
                performed_on=payload.get("performed_on"),
                reps=payload["reps"],
                weight_kg=payload.get("weight_kg"),
                rpe=payload.get("rpe"),
                kind=payload.get("kind"),
                notes=payload.get("notes"),
            )
            return {"set": workout_set.to_dict()}
        if kind == "career.task.add":
            store = CareerStore(self.settings.data_root / "career.db")
            task = store.add_task(
                title=payload["title"],
                application=payload.get("application"),
                due_on=payload.get("due_on"),
                priority=payload.get("priority", "normal"),
                estimated_minutes=payload.get("estimated_minutes"),
                notes=payload.get("notes"),
            )
            return {"task": task.to_dict()}
        if kind == "knowledge.add_source":
            store = KnowledgeStore(self.settings.data_root / "knowledge.db")
            source = store.add_source(
                title=payload["title"],
                content=payload["content"],
                kind=payload.get("kind", "note"),
                summary=payload.get("summary"),
                source_url=payload.get("source_url"),
                tags=payload.get("tags"),
            )
            return {"source": source}
        raise ApprovalError(f"未対応のドメイン操作です: {kind}")

    def _apply_focus(self, kind: str, payload: dict) -> dict:
        from core.focus import FocusStore

        store = FocusStore(self.settings.data_root / "focus.db")
        if kind == "focus.goal.set":
            goal = store.set_goal(
                daily_minutes=payload["daily_minutes"],
                weekly_minutes=payload.get("weekly_minutes"),
                description=payload.get("description"),
                subject=payload.get("subject"),
                default_session_minutes=payload.get("default_session_minutes"),
            )
            return {"goal": goal.to_dict()}
        if kind == "focus.session.start":
            session = store.start_session(
                payload["topic"],
                payload["planned_minutes"],
                started_on=payload.get("started_on"),
            )
            return {"session": session.to_dict()}
        if kind == "focus.session.pause":
            session = store.pause_session(payload.get("session_id"))
            return {"session": session.to_dict()}
        if kind == "focus.session.resume":
            session = store.resume_session(payload.get("session_id"))
            return {"session": session.to_dict()}
        if kind == "focus.session.end":
            session = store.end_session(
                payload.get("session_id"),
                actual_minutes=payload.get("actual_minutes"),
                abandon=bool(payload.get("abandon", False)),
            )
            return {"session": session.to_dict()}
        if kind == "focus.adaptive.apply":
            applied = store.apply_adaptive_suggestion(
                payload["suggestion_id"],
                days=payload.get("days") or 7,
                today=payload.get("today"),
                confirmed=True,
            )
            return {"adaptive": applied}
        if kind == "focus.experiment.create":
            experiment = store.create_experiment(
                payload["name"],
                hypothesis=payload.get("hypothesis"),
                variant_a=payload.get("variant_a") or "A",
                variant_b=payload.get("variant_b") or "B",
                metric=payload.get("metric") or "focus_minutes",
            )
            return {"experiment": experiment.to_dict()}
        if kind == "focus.experiment.record":
            run = store.record_experiment_run(
                payload["experiment_id"],
                payload["variant"],
                session_id=payload.get("session_id"),
                focus_minutes=payload.get("minutes"),
                interruptions=payload.get("interruptions"),
                progress_pct=payload.get("progress_pct"),
                focus_rating=payload.get("focus_rating"),
                fatigue=payload.get("fatigue"),
                note=payload.get("note"),
                occurred_on=payload.get("occurred_on"),
            )
            return {"run": run.to_dict()}
        raise ApprovalError(f"未対応の Focus 操作です: {kind}")

    def _apply_improvement(self, kind: str, payload: dict) -> dict:
        from core.improvement_loop import ImprovementStore

        store = ImprovementStore(self.settings.data_root / "improvement.db")
        if kind == "improvement.proposal.accept":
            proposal = store.accept(
                payload["proposal_id"], note=payload.get("note")
            )
            return {"proposal": proposal}
        if kind == "improvement.proposal.reject":
            proposal = store.reject(
                payload["proposal_id"], note=payload.get("note")
            )
            return {"proposal": proposal}
        if kind == "improvement.proposal.update":
            proposal = store.update(
                payload["proposal_id"],
                title=payload.get("title"),
                description=payload.get("description"),
                target_metric=payload.get("target_metric"),
                baseline=payload.get("baseline"),
                proposed_change=payload.get("proposed_change"),
                expected_direction=payload.get("expected_direction"),
                note=payload.get("note"),
            )
            return {"proposal": proposal}
        if kind == "improvement.experiment.start":
            experiment = store.start_experiment(
                payload["proposal_id"],
                duration_days=payload.get("duration_days") or 14,
                started_on=payload.get("started_on"),
                variant_a=payload.get("variant_a"),
                variant_b=payload.get("variant_b"),
                confounders_note=payload.get("confounders_note"),
            )
            return {"experiment": experiment}
        if kind == "improvement.experiment.finish":
            experiment = store.finish_experiment(
                payload["experiment_id"],
                ended_on=payload.get("ended_on"),
                confounders_note=payload.get("confounders_note"),
            )
            return {"experiment": experiment}
        if kind == "improvement.experiment.evaluate":
            experiment = store.evaluate_experiment(payload["experiment_id"])
            return {"experiment": experiment}
        if kind == "improvement.plan.apply":
            from core.adaptive_planning import apply_plan_adjustment

            return apply_plan_adjustment(
                self.settings.data_root,
                payload["adjustment_id"],
                today=payload.get("today"),
            )
        if kind == "improvement.plan.reject":
            from core.adaptive_planning import reject_plan_adjustment

            return reject_plan_adjustment(
                self.settings.data_root,
                payload["adjustment_id"],
                note=payload.get("note"),
            )
        raise ApprovalError(f"未対応の改善操作です: {kind}")

    def _apply_self_improvement(
        self, kind: str, payload: dict, *, operation_id: str | None = None
    ) -> dict:
        from services.self_improvement import (
            FIX_EXECUTE_KIND,
            apply_self_improvement_operation,
        )

        if kind == FIX_EXECUTE_KIND:
            from services.self_improvement_fix import execute_approved_fix

            state = execute_approved_fix(
                self.settings, payload, operation_id=operation_id
            )
            return {"run": state}
        state = apply_self_improvement_operation(
            self.settings, kind, payload, operation_id=operation_id
        )
        return {"run": state}

    def audit(self, operation_id: str | None = None) -> dict:
        if operation_id is not None:
            items = [self.store.get(operation_id)]
            items = [item for item in items if item is not None]
        else:
            items = self.store.list_all(limit=100)
        records = []
        for item in items:
            records.append(
                {
                    "id": item.id,
                    "kind": item.kind,
                    "risk": item.risk,
                    "status": item.status,
                    "result": item.result,
                    "error": item.error,
                    "created_at": item.created_at,
                    "approved_at": item.approved_at,
                    "executed_at": item.executed_at,
                    "events": [
                        {
                            "event": event["event"],
                            "created_at": event["created_at"],
                            "request_id": event["request_id"],
                        }
                        for event in self.store.events(item.id)
                    ],
                }
            )
        return {
            "operations": records,
            "chain_valid": self.store.verify_audit_chain(),
            "checked_at": datetime.now(UTC).isoformat(timespec="seconds"),
        }
