# Approval-first GUI Write 設計

最終更新: 2026-12-15

状態: 設計のみ。GUIからの書き込み、認証変更、DB変更は未実装。

## 1. 目的

読み取り専用GUIに、誤操作と事故を前提とした書き込み機能を追加する。
すべての書き込みは次の流れを必須とする。

```
入力 → プレビュー → 承認 → 実行 → 結果確認
```

既存の Core / Skill / SQLite を再利用し、GUI専用の業務ロジックを増やさない。
個人データは引き続きローカルのみで扱い、外部公開しない。

## 2. 前提

- 現在のGUIは loopback bind、Hostヘッダー制限、GET/HEADのみで動作する。
- 書き込みは既定で無効とし、明示的な起動オプションとユーザー承認なしに有効化しない。
- 既存DBは各ドメインの Store が所有する。GUIはSQLを直接書かず、Coreの公開関数を呼ぶ。
- 認証方式の追加・変更はユーザー承認を必須とする。本設計では方式候補のみ示す。
- 破壊的データ操作、外部公開、初回リリース公開もユーザー承認を必須とする。

## 3. 設計原則

1. **Write is off by default**: 読み取り専用モードを既定とし、`--enable-write` など明示的な指定がなければ書き込みAPIを登録しない。
2. **Operation allowlist**: GUIから実行できる操作を固定リストで定義する。任意SQL、任意シェル、任意パス操作は許可しない。
3. **Core reuse**: 検証・正規化・保存は既存の `StudyStore` / `FitnessStore` / `CareerStore` / `KnowledgeStore` / `JobStore` などを使う。
4. **Preview before commit**: 実行前に、正規化後の入力、対象、差分、影響件数を表示する。プレビュー段階では永続化しない。
5. **Approval is explicit**: 承認は操作ID・payloadハッシュ・セッションに紐づく一度限りのトークンで行う。
6. **Execute once**: 実行は冪等にし、同じ承認トークン・操作IDの二重実行を拒否する。
7. **Audit locally**: 操作の作成・承認・実行・結果をローカルの監査ログに残す。認証情報や秘密値は保存しない。
8. **No external side effects**: 書き込み操作から外部API、メール、Webhook、クラウドへ送信しない。
9. **Local only**: 書き込みモードでも loopback のみ。リモート公開は別Issue・別承認とする。

## 4. リスク分類

| 区分 | 例 | プレビュー | 承認 | 自動化 |
|---|---|---|---|---|
| Low | 学習セッション追加、学習TODO追加、フィットネス記録、知識メモ追加、就活TODO追加 | 必須 | 1回の明示承認 | 条件付き自動マージ対象になり得る |
| Medium | 応募ステータス変更、面接予定追加、計画作成・再計画、タスク期限変更、知識ソース更新 | 必須（before/after） | 1回の明示承認 + 影響件数確認 | 原則ユーザー確認。自動マージは別判断 |
| High | 削除、一括更新、上書き、DBマイグレーション、個人データのエクスポート、認証設定変更、外部公開、初回リリース公開 | 必須（対象一覧・件数・復旧方法） | ユーザー承認 + 再認証または確認フレーズ | 自動マージ対象外 |

補足:

- Lowでも、初回の書き込み機能リリース、認証追加を含むPRは自動マージ対象外。
- 削除・上書きは、既存データのバックアップまたは復旧手順が確認できるまで実行しない。
- 一括操作は1件ずつではなく、対象ID一覧と総件数をプレビューに表示する。
- Main Agentからの操作も同じリスク分類・承認フローを通す。自然言語を理由に承認を省略しない。

## 5. 画面フロー

### 5.1 入力

- 操作種別を選択し、フォームに入力する。
- 入力値はブラウザ側ではなくサーバー側で検証する。
- 入力画面は操作種別ごとの許可フィールドだけを表示する。

### 5.2 プレビュー

表示内容:

- 操作名、リスク区分
- 正規化後の入力
- 対象DB・対象レコード
- 追加 / 変更 / 削除の件数
- 変更前後の差分（Medium以上）
- 実行後に取り消せるか、復旧方法
- 警告（重複、期限切れ、参照整合性、個人情報を含む可能性）
- 承認ボタン、キャンセルボタン

プレビューは読み取り専用で、DBを変更しない。
プレビュー結果は操作IDに保存し、承認時に同じpayloadハッシュであることを再確認する。

### 5.3 承認

- 承認画面で操作ID、リスク、対象、件数を再表示する。
- Low/Mediumは「承認して実行待ちにする」操作。
- Highは確認フレーズの入力、またはローカル再認証を要求する。
- 承認後に実行画面へ遷移する。承認だけでは実行しない。

### 5.4 実行

- 実行ボタンは承認済み操作にだけ表示する。
- 実行時に操作ID、payloadハッシュ、承認トークンを再検証する。
- Coreの関数を1トランザクションで呼ぶ。途中失敗時はロールバックする。
- 実行中・成功・失敗を操作レコードに記録する。

### 5.5 結果確認

表示内容:

- 成功 / 失敗
- 作成・更新されたID
- 変更件数
- 警告
- 実行時刻
- 監査ログID
- 関連ページへのリンク（例: 学習、就活、知識）

失敗時はエラー内容と、データが変更されていないことを表示する。

## 6. 状態遷移

```
DRAFT
  └─ preview ─> PREVIEWED
                  ├─ approve ─> APPROVED
                  │               └─ execute ─> EXECUTING
                  │                               ├─ success ─> SUCCEEDED
                  │                               └─ error ───> FAILED
                  ├─ cancel ──> CANCELLED
                  └─ expire ──> EXPIRED
```

- `DRAFT`: 入力受付。まだプレビュー未作成。
- `PREVIEWED`: プレビュー保存済み。承認待ち。TTLあり。
- `APPROVED`: 承認済み。実行待ち。TTLあり。
- `EXECUTING`: 実行中。二重実行を拒否。
- `SUCCEEDED` / `FAILED` / `CANCELLED` / `EXPIRED`: 終端状態。
- 終端状態からの再実行は不可。再実行が必要なら新しい操作を作る。
- 承認トークンは `APPROVED` で一度だけ使用可能。使用時に `used_at` を記録する。
- 実行前にTTL切れ・payload変更・セッション変更を検出した場合は実行しない。

推奨TTL:

- プレビュー: 30分
- 承認: 10分
- 実行: 承認後10分以内

## 7. API / ルート案

書き込みはすべてPOST。GETは表示と状態確認のみ。

| Method | Path | 用途 |
|---|---|---|
| GET | `/write` | 操作選択・入力フォーム |
| POST | `/write/preview` | 入力検証、プレビュー作成、操作ID発行 |
| GET | `/write/{operation_id}` | プレビュー / 承認 / 結果の表示 |
| POST | `/write/{operation_id}/approve` | 承認トークン発行 |
| POST | `/write/{operation_id}/execute` | 承認済み操作の実行 |
| POST | `/write/{operation_id}/cancel` | キャンセル |
| GET | `/write/{operation_id}/result` | 結果確認（HTML / JSON） |

フォーム項目:

- `operation_kind`
- `csrf_token`
- `payload`（許可されたフィールドのみ）
- `confirm_phrase`（Highのみ）
- `approval_token`（実行時）

レスポンス:

- HTMLを基本とする。テストと将来のMain Agent連携用に `Accept: application/json` でJSONを返せるようにする。
- JSONを返す場合も個人情報の最小化と `Cache-Control: no-store` を維持する。

## 8. データモデル案

既存DBとは分離した `data/gui_operations.db` を作る。
操作ログには個人データのpayloadが含まれ得るため、ファイル権限を `0600` とし、外部送信しない。

```sql
CREATE TABLE gui_operations (
    id TEXT PRIMARY KEY,
    kind TEXT NOT NULL,
    risk TEXT NOT NULL CHECK (risk IN ('low', 'medium', 'high')),
    status TEXT NOT NULL,
    payload_json TEXT NOT NULL,
    payload_hash TEXT NOT NULL,
    preview_json TEXT,
    result_json TEXT,
    error TEXT,
    created_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    approved_at TEXT,
    executed_at TEXT,
    approval_token_hash TEXT,
    approval_used_at TEXT,
    session_hash TEXT NOT NULL
);

CREATE TABLE gui_operation_events (
    id TEXT PRIMARY KEY,
    operation_id TEXT NOT NULL REFERENCES gui_operations(id),
    event TEXT NOT NULL,
    detail_json TEXT,
    created_at TEXT NOT NULL
);
```

- `payload_json` は正規化後の操作入力。
- `payload_hash` は承認後の改ざん検出に使う。
- `approval_token_hash` はトークンそのものを保存しない。
- `session_hash` は操作を開始したローカルセッションに紐づける。
- 監査イベントは追記のみ。削除・更新しない。
- 既存の `study.db` などへ操作ログを混在させない。

## 9. 実行契約

1. `operation_kind` を許可リストで解決する。
2. 入力スキーマで型・必須・長さ・列挙値を検証する。
3. 対象レコードを読み取り、存在・状態・参照整合性を確認する。
4. プレビューを作る。この時点では書き込まない。
5. 承認時に `payload_hash` と `session_hash` を再確認する。
6. 実行時に状態が `APPROVED`、TTL内、未使用トークンであることを確認する。
7. Coreの関数を呼ぶ。複数書き込みがある場合は単一トランザクションにする。
8. 成功時は `SUCCEEDED`、失敗時は `FAILED` とし、ロールバック結果を記録する。
9. 監査イベントを追記する。

禁止事項:

- GUIハンドラから生SQLを実行する。
- リクエストの値をそのままシェル・ファイルパス・SQLに渡す。
- 承認なしでCoreの書き込み関数を呼ぶ。
- 失敗時に部分的に書き込まれた状態を成功として扱う。
- 実行結果に秘密値や不要な個人情報を含める。

## 10. 認証・アクセス制御

### 10.1 現状維持

読み取り専用GUIは認証を持たず、loopbackとHost制限で保護している。
この状態を書き込みモードの既定とする。

### 10.2 書き込みモードの候補

実装前にユーザー承認を得る。候補:

- ローカル専用セッションCookie + CSRFトークン
- ローカルに置いたトークンファイルを初回に読み込む方式
- OSのユーザー権限とloopbackに限定し、追加認証を省略する方式（非推奨）

いずれもリモート公開はしない。リモートアクセスが必要になった場合は、認証・TLS・アクセス制御を別Issueで設計し、ユーザー承認を必須とする。

### 10.3 必須対策

- `Host` ヘッダーのloopback検証を維持する。
- POSTで `Origin` / `Referer` を検証する。同一オリジン以外は拒否する。
- CSRFトークンをフォームとサーバーセッションで照合する。
- セッションCookieは `HttpOnly`, `SameSite=Strict`。HTTPS以外では `Secure` を付けない方針を明記する。
- CORSは許可しない。
- リクエストボディの最大サイズ、操作種別ごとの最大件数を制限する。
- Content-Typeを許可リストで制限する。
- ログイン試行・操作実行にレート制限を設ける。
- ファイルアップロードは初期スコープ外。必要になった場合は別Issueとする。
- CSP、`X-Content-Type-Options: nosniff`、`Cache-Control: no-store`、frame拒否を維持する。
- 個人データを外部URL・画像・フォント・CDNへ送らない。

## 11. Core / Skill の再利用

操作と既存実装の対応例:

| 操作 | 再利用するCore |
|---|---|
| 学習セッション追加 | `StudyStore.add_session` |
| 学習TODO追加 | `StudyStore.add_task` |
| 学習計画作成 | `core.study_plan.build_plan` + `StudyStore.add_plan` |
| フィットネス記録 | `FitnessStore.log_set` / `log_body` / `log_wellness` |
| 就活TODO追加 | `CareerStore.add_task` |
| 応募ステータス変更 | `CareerStore.change_status` |
| 知識メモ追加 | `KnowledgeStore.add_source` |
| 講義ジョブ再試行 | `JobStore.retry`（High寄り） |

GUI側に置くのは、フォーム定義、表示変換、操作ID・承認状態の管理までとする。
分析・計画・検証・保存のルールはCore側に置く。

## 12. テスト方針

### Unit

- 状態遷移の全パターン（正常・キャンセル・期限切れ・二重実行）
- payloadハッシュ変更時の拒否
- 承認トークンのTTL・再利用拒否
- High操作の確認フレーズ / 再認証
- ロールバックと失敗時の状態
- 許可リスト外の操作拒否
- 入力の型・長さ・列挙値・重複検証

### API

- CSRFなしのPOST拒否
- Origin / Referer不一致の拒否
- Host制限
- 未承認・期限切れ・使用済みトークンでの実行拒否
- 同一操作の二重実行拒否
- JSON/HTMLのエスケープ
- 書き込み無効時の404/403

### UI

- 入力 → プレビュー → 承認 → 実行 → 結果の導線
- エラー時にデータが変更されていないことの表示
- レスポンシブ表示
- キーボード操作と読みやすいエラー

### Integration / Docker

- 一時DBでLow操作の一連の流れ
- DBファイルの読み取り専用モードが壊れていないこと
- composeでloopbackのみ公開されること
- 書き込みモード無効時のDocker起動

### 品質ゲート

- `ruff check .`
- `pytest`
- Docker test image / compose smoke
- 個人データ・秘密情報がログやレスポンスに含まれないことの確認

## 13. Issue駆動開発と条件付き自動マージ

維持するルール:

- mainへの直接コミット禁止
- Issue → Branch → Implementation → Test → Review → PR → CI → Squash Merge
- 品質ゲートをすべて満たす場合のみ自動マージ可能
- 認証変更、外部公開、破壊的データ操作、初回リリース公開はユーザー承認必須

自動マージ可能な例:

- 表示のみ、文言、CSS、読み取り専用APIの追加
- 既存テストが通り、新しいDB書き込み・認証・外部通信を含まない変更

自動マージ対象外:

- 認証・セッション・権限の追加変更
- 書き込みAPIの初回導入
- 削除・一括更新・上書き・マイグレーション
- 外部公開、GHCR初回公開、リリースタグ作成
- 個人データの外部送信を伴う変更

Lowリスクの書き込みでも、初回導入PRはユーザー承認を得る。
その後、操作ごとに小さなPRへ分割し、条件を満たすものを条件付き自動マージ対象にできる。

## 14. 実装フェーズ

1. **Design**: 本文書。コード変更なし。
2. **Write foundation**: 操作レコード、状態機械、CSRF、監査ログ。書き込みは無効のまま。
3. **Auth approval**: 認証方式を決定し、ユーザー承認を得る。
4. **Low-risk writes**: 学習記録・TODOなど追加系のみ。
5. **Medium-risk writes**: ステータス変更・編集・計画再作成。
6. **High-risk writes**: 削除・一括・上書き。バックアップと復旧手順を含む。
7. **Main Agent integration**: 自然言語から同じプレビュー・承認フローへ接続。

各フェーズは独立したIssueとPRにする。

## 15. 実装前に必要なユーザー承認

- 書き込みモードを有効化すること
- 認証方式（セッションCookie / トークンファイル / 省略）
- 許可する操作の一覧
- Highリスク操作の範囲
- 監査ログの保存期間
- Main Agentに許可する操作範囲
- リモートアクセスの要否（現時点では非目標）

## 16. 非目標

- マルチユーザー対応
- インターネット公開
- 外部API・クラウド保存
- GUIからの任意コード実行
- LLMによる無承認の書き込み
- 既存DBの破壊的マイグレーション
- 初回リリースの自動公開
