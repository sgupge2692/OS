# Multi-Agent Company Architecture

最終更新: 2026-12-20

## 1. 目的

RyotaOS を、複数の専門 Agent が役職別に協力して開発・運用するシステムへ拡張する。
既存の Main Agent、Skill Registry、Coding Agent、Approval-first Write、Agent Control Center、GitHub 開発フローを再利用する。

## 2. 役職

| 役職 | 主な責務 | 実行権限 |
|---|---|---|
| CEO Agent | 優先順位付け、意見統合、実行計画の決定 | read-only / propose |
| CTO Agent | 技術設計、アーキテクチャ整合、実装可能性 | read-only / propose |
| Product Manager | 要件定義、受け入れ基準、優先順位 | read-only / propose |
| Software Engineer | 実装計画、パッチ案、回帰防止 | read-only / propose / approval-required |
| QA Engineer | テスト計画、回帰リスク、失敗の切り分け | read-only / propose |
| Security Engineer | リスク評価、禁止事項、承認要否 | read-only / propose / approval-required |
| UI/UX Designer | 画面構成、操作性、モバイル表示 | read-only / propose |
| DevOps Engineer | CI/Docker、運用手順、リリース影響 | read-only / propose / approval-required |

各役職は `core/agent_roles.py` で、責務・判断基準・利用可能 Skill・実行権限・出力スキーマ・レビュー観点を持つ。
出力は共通スキーマ（意見・懸念・代替案・判断根拠・確信度・リスク・承認要否）で検証する。

## 3. 会議システム

1. ユーザーの要求を受け取る。
2. 必要な役職だけを選ぶ。不要な呼び出しは省略する。
3. 各役職が専門的観点から意見・懸念・代替案を提示する。
4. 意見の不一致と判断根拠を記録する。
5. CEO Agent が統合し、実行計画を作成する。
6. 高リスク・承認必須の操作は実行せず、ユーザーへ報告する。

CEO Agent は安全ルールを無効化できない。この不変条件は `can_override_safety=False` とテストで固定する。

## 4. 安全ルール

- 認証変更、外部公開、破壊的データ操作はユーザー承認必須。
- 書き込み・停止・再開・パッチ適用は Approval-first Write を経由する。
- 高リスク操作は自動マージ対象外。
- 個人データの外部送信は既定で無効。
- 実行回数・時間・呼び出し数・最大役職数に上限を設ける。
- 失敗・不明時は自動再試行せず、ユーザー確認に回す。
- 判断根拠と不一致を監査可能な形で記録する。

## 5. LLM 方針

- 初期は同一 LLM を役職別プロンプトで呼び出せる設計にする。
- Ollama を優先し、GPU なしの CPU 環境でも動作する。
- 有料 API は初期状態で無効。
- 将来の複数モデル・リモート GPU は設定とユーザー承認がある場合のみ有効化する。
- LLM 未設定時は決定論的ルールへフォールバックする。

## 6. GUI

Agent Control Center（`/control`）に以下を追加する。

- 組織図
- 各 Agent の担当
- 現在の作業
- 会議結果
- 意見の相違
- 最終決定
- 実行状況
- 承認待ち操作

読み取り専用を維持し、詳細・承認・監査は既存の Approval Center / Audit Dashboard へ誘導する。

## 7. Phase 分割

| Phase | 内容 | Issue |
|---|---|---|
| 1 | Agent Role Registry | #119 |
| 2 | Multi-Agent Review（実装済み: `docs/multi_agent_review.md`） | #120 |
| 3 | Meeting Orchestrator（実装済み: `docs/meeting_orchestrator.md`） | #121 |
| 4 | Coding Agent 連携（実装済み: `docs/multi_agent_coding.md`） | #122 |
| 5 | Agent Control Center GUI 拡張 | #123 |
| 6 | 複数 LLM・リモート GPU 対応 | #124 |

全体の追跡 Issue は #118。

## 8. 開発・マージルール

- Issue → Branch → Implementation → Test → Review → PR → CI → Squash Merge。
- 自動マージは品質ゲートをすべて満たす場合のみ。
- 認証変更、外部公開、破壊的データ操作、初回の書き込み有効化はユーザー承認必須。
- 読み取り専用の表示・レジストリ・スキーマ検証は自動マージ対象になり得る。
- 会議の実行、LLM 呼び出し、Coding Agent 連携、GUI の書き込み導線は段階的に小さな PR へ分割する。
