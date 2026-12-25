# Approval-first GUI Write 設計レビュー

最終更新: 2026-12-15  
対象: `docs/approval_first_gui_write.md`  
状態: レビューのみ。書き込み・認証・DB変更は未実装。

## 1. 結論

設計の方向性は妥当だが、このままでは実装に着手できない。特に次の5点が未確定で、実装後に事故や手戻りにつながる。

1. 認証・セッション・CSRF・承認トークンの具体仕様
2. 承認から実行までの原子的な状態遷移と二重実行防止
3. プレビュー後の対象データ変更（TOCTOU）対策
4. 実行中クラッシュ時の復旧と、ドメインDBとの非原子性の扱い
5. 書き込み有効化の二重ゲートと、Docker/loopback の安全条件

推奨は「Write foundation（書き込み無効のまま）」を先に実装し、認証方式と有効化条件をユーザー承認した後に Low-risk の1操作だけを追加すること。認証・書き込み有効化・初回書き込みPRは自動マージ対象外とする。

## 2. 重大度つき指摘

| # | 重大度 | 領域 | 不足 | 必要な対応 |
|---|---|---|---|---|
| 1 | Critical | 認証 | セッション、ログイン、ログアウト、失効、ブルートフォース対策が未定義 | `gui_sessions` とローカル認証方式を確定し、セッション固定・CSRF・レート制限を設計 |
| 2 | Critical | 二重実行 | `approval_used_at` の確認と更新が原子的でない | 条件付き `UPDATE` で `APPROVED` → `EXECUTING` を1文で獲得し、`rowcount=1` を必須にする |
| 3 | Critical | 障害復旧 | 実行中にプロセスが落ちた場合の `EXECUTING` が未定義 | 起動時に期限切れ `EXECUTING` を `EXECUTION_UNKNOWN` とし、自動再実行しない |
| 4 | High | 原子性 | `gui_operations.db` とドメインDBが別トランザクション | 1操作1ドメインに限定。複数ドメインは別Issue。補償処理を明記 |
| 5 | High | TOCTOU | `payload_hash` だけでは対象レコードの変更を検出できない | プレビュー時に対象スナップショット/版を保存し、実行時に再検証。変更時は再プレビュー |
| 6 | High | 承認トークン | 生成、保存、比較、受け渡し、失効が未定義 | 256bit乱数、ハッシュ保存、定数時間比較、HttpOnly Cookieまたはhidden field、URL禁止 |
| 7 | High | CSRF | トークンの生成・紐付け・ローテーションが未定義 | セッション単位の256bitトークン、全POSTで検証、承認/実行後にローテーション |
| 8 | High | Origin | `Origin`/`Referer` の欠落時挙動が未定義 | `Origin` 必須。`Sec-Fetch-Site: same-origin` を併用。Refererは補助 |
| 9 | High | 認証情報 | ログインCSRF、セッション固定、Cookie prefix、TLS有無が未定義 | ログインもPOST+CSRF。認証成功時にセッションIDを再生成。Cookie属性を固定 |
| 10 | High | 書き込み有効化 | `--enable-write` だけでは誤起動を防げない | CLIフラグ + 設定 + ローカル承認ファイルの二重ゲート。無効時はルート未登録 |
| 11 | High | Docker | `--allow-container-bind` で 0.0.0.0 に露出できる | 書き込みモードでは loopback bind 以外を起動時に拒否 |
| 12 | High | 監査 | 追記のみだが改ざん検知・保持期間・削除方針がない | `prev_hash`/`event_hash` のハッシュチェーン、保持期間、redaction、0600 |
| 13 | Medium | 監査失敗 | 監査ログ書込み失敗時に実行を続けるか未定義 | fail-closed。実行前イベントを書けない場合は実行しない |
| 14 | Medium | 状態機械 | `status` のDB制約と許可遷移が未定義 | `CHECK` 制約と遷移表をコードで一元管理 |
| 15 | Medium | スキーマ | `input_schema` は説明文字列で、型・必須・列挙の検証に不足 | 書き込み操作専用の厳密スキーマを `WRITE_OPERATIONS` に定義 |
| 16 | Medium | 操作定義 | 許可リスト、リスク、フィールド、Core関数、最大件数が分散する懸念 | 単一の `WRITE_OPERATIONS` レジストリを唯一の情報源にする |
| 17 | Medium | エラー | SQL・パス・内部例外が画面に出る可能性 | 相関ID付きの一般化メッセージ。詳細はローカルログのみ |
| 18 | Medium | リクエスト | 最大サイズ、フィールド数、Content-Typeの具体値がない | 64KiB、フォームのみ、`application/x-www-form-urlencoded` に限定 |
| 19 | Medium | レート制限 | ログイン・プレビュー・実行の制限がない | セッション/操作単位で制限。ロックアウトDoSを避ける |
| 20 | Medium | バックアップ | High操作の復旧方法が抽象的 | `VACUUM INTO` 等で事前スナップショット、検証、保持、復元手順を必須化 |
| 21 | Medium | 個人データ | `payload_json` と監査ログに個人情報が残る | 最小化、保持期間、削除/redaction、バックアップ対象外の明記 |
| 22 | Medium | セッション照合 | GETで操作IDを見る際のセッション照合が不明 | すべての操作参照で `session_hash` を検証。他人のIDは404 |
| 23 | Medium | High承認 | 確認フレーズがユーザー入力由来だと意味が弱い | サーバー生成フレーズ + 再認証。フレーズは操作IDに紐付け |
| 24 | Low | 時刻 | TTLの基準時刻と表示タイムゾーンが混在 | 保存・比較はUTC、表示のみAsia/Tokyo |
| 25 | Low | 競合 | `ThreadingHTTPServer` とSQLiteの同時実行 | `busy_timeout`、WAL、書き込みロック、単一ライターを明記 |

## 3. 実装前に確定する認証・セッション

推奨方式（ユーザー承認が必要）:

- 単一ローカルユーザー
- 初回起動時に `data/gui_auth_token`（0600）を生成
- ログイン画面でトークンを入力し、POSTで検証
- 成功時に新しいセッションIDを発行（セッション固定対策）
- Cookie: `HttpOnly`, `SameSite=Strict`, `Path=/`, `Max-Age`。TLSがないため `Secure` は付けない
- 初回ログイン後は HttpOnly / SameSite=Strict の永続 Cookie を発行し、最大30日（絶対期限）まで有効。HTTP loopback では Secure を付けず、HTTPS では Secure を必須にする
- ログイン試行はセッション/IPではなく全体で制限し、失敗を監査
- ログアウトでセッション削除、CSRFトークンも失効

`gui_sessions` の最小項目:

```sql
CREATE TABLE gui_sessions (
    id_hash TEXT PRIMARY KEY,
    csrf_hash TEXT NOT NULL,
    created_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    expires_at TEXT NOT NULL,
    absolute_expires_at TEXT NOT NULL
);
```

- CookieにはセッションIDのみ。DBにはハッシュを保存。
- 操作の `session_hash` はセッションIDのハッシュとし、参照・承認・実行のすべてで一致を確認する。
- 認証方式の変更・追加はユーザー承認必須。

## 4. CSRF / Origin / リクエスト検証

すべてのPOSTで次を必須にする。

1. `Host` が loopback
2. `Origin` が `http://127.0.0.1:<port>` または `http://localhost:<port>` と完全一致
3. `Sec-Fetch-Site` が `same-origin`（存在する場合）
4. `Content-Type` が `application/x-www-form-urlencoded`
5. 本文が64KiB以下
6. `csrf_token` がセッションの `csrf_hash` と定数時間一致
7. セッションが期限内
8. 操作IDがセッションに属する

補足:

- `Origin` 欠落は拒否する。Refererだけに依存しない。
- 承認・実行後にCSRFトークンをローテーションする。
- CORSヘッダーは返さない。
- GETは状態変更しない。操作参照もセッション検証を行う。
- 書き込み無効時は書き込みルートを登録せず404にする。403で存在を示さない。

## 5. 承認トークン

- 256bit以上の暗号学的乱数
- DBにはSHA-256ハッシュのみ保存
- `operation_id`, `payload_hash`, `session_hash`, `risk`, `expires_at` に束縛
- 定数時間比較
- URL・Referer・ログ・監査イベントに載せない
- 一度だけ使用。使用時に原子的に消費
- プレビュー再作成、キャンセル、期限切れで失効
- Highは承認トークンに加えて再認証またはサーバー生成確認フレーズを要求

推奨: 承認トークンは `HttpOnly` の一時Cookie、または承認フォームのhidden field。どちらも `Cache-Control: no-store` と `Referrer-Policy: no-referrer` を維持する。

## 6. 二重実行と状態遷移

追加する状態:

- `EXECUTION_UNKNOWN`: 実行中にクラッシュし、成否を自動判定できない
- `PREVIEW_STALE`: 対象データがプレビュー後に変化した

実行獲得は次の1文で行う。

```sql
UPDATE gui_operations
SET status = 'EXECUTING', executed_at = :now
WHERE id = :id
  AND status = 'APPROVED'
  AND approval_used_at IS NULL
  AND expires_at > :now
  AND session_hash = :session_hash
  AND payload_hash = :payload_hash;
```

- `rowcount == 1` のときだけ実行する。
- 0件なら未承認・期限切れ・使用済み・セッション不一致・payload不一致のいずれかとして拒否。
- 実行前に監査イベントを書き、失敗したら実行しない。
- Core呼び出し後に成功/失敗を記録する。
- プロセス再起動時、`EXECUTING` が一定時間超なら `EXECUTION_UNKNOWN` にする。自動再実行しない。
- `EXECUTION_UNKNOWN` は対象DBを読み取り確認し、ユーザーが結果を確定するまで新しい同一操作を拒否する。

## 7. TOCTOU / プレビュー整合性

`payload_hash` は入力の改ざん検出であり、対象データの変化は検出できない。追加で次を保存する。

- `preview_target_hash`: 対象行の正規化スナップショットのSHA-256
- `previewed_at`
- `target_store`
- `target_record_ids`（JSON）
- `preview_version`（スキーマ版）

実行時に同じ読み取り関数で対象を再取得し、`preview_target_hash` を再計算する。不一致なら `PREVIEW_STALE` とし、再プレビューを要求する。Medium以上は変更前後の値も保存する。

## 8. 原子性と復旧

- 1操作は1ドメインDBに限定する。学習と就活を同時に更新する操作は初期スコープ外。
- `gui_operations.db` とドメインDBは同一トランザクションにできない。この制約を設計に明記する。
- Core側の書き込みが単一トランザクションで完結することを操作ごとに確認する。
- 複数書き込みが必要な操作は、補償処理または別IssueのSagaとして扱う。
- High操作は実行前に `VACUUM INTO` でスナップショットを作り、復元手順をプレビューに表示する。
- 監査イベントは実行前・実行後・失敗時に追記する。

## 9. 監査ログ

`gui_operation_events` を強化する。

```sql
ALTER TABLE gui_operation_events ADD COLUMN request_id TEXT;
ALTER TABLE gui_operation_events ADD COLUMN prev_hash TEXT;
ALTER TABLE gui_operation_events ADD COLUMN event_hash TEXT;
```

- `event_hash = SHA256(prev_hash || operation_id || event || detail_json || created_at)`
- 追記のみ。更新・削除しない。
- `data/gui_operations.db` と `-wal`/`-shm` は0600、親ディレクトリは0700。
- `payload_json` は必要最小限。秘密値・認証トークン・CSRF・承認トークンは保存しない。
- 保持期間（例: 90日）と削除/redaction手順をユーザー承認で決定する。
- 監査ログの書込み失敗時は書き込み操作を実行しない（fail-closed）。

## 10. 操作レジストリ

単一の情報源をコードに置く。

```python
WRITE_OPERATIONS = {
    "study.session.add": {
        "risk": "low",
        "fields": {"course": str, "minutes": int, "studied_on": str},
        "required": {"course", "minutes"},
        "core": ...,
        "preview": ...,
        "max_items": 1,
        "requires_reauth": False,
    },
}
```

- リスク、許可フィールド、必須、型、列挙、最大件数、Core関数、プレビュー関数、再認証要否をここだけで管理する。
- Main Agent はこのレジストリを参照し、独自の書き込み判断をしない。
- レジストリにない操作は404/400で拒否する。
- 既存の軽量 `input_schema` だけに依存しない。

## 11. 書き込み有効化とDocker

書き込みモードの条件:

1. `--enable-write` が指定されている
2. 設定ファイルで `gui.write_enabled: true`
3. ローカルの承認ファイル（例: `data/gui_write_approval`）が存在する
4. bindが `127.0.0.1` または `::1`
5. 起動ログとGUIに「書き込み有効」を明示

禁止:

- `--allow-container-bind` と書き込みモードの同時使用
- `0.0.0.0` / `::` での書き込みバインド
- 環境変数だけで有効化
- 書き込み無効時に書き込みルートを登録すること

Docker compose では書き込み無効を既定とし、有効化は別プロファイル・別承認とする。

## 12. 追加テスト

### 状態・競合

- 同一承認トークンの並行実行で1件だけ成功
- `APPROVED` 以外からの実行拒否
- 期限切れ承認の拒否
- `EXECUTING` でクラッシュ後の `EXECUTION_UNKNOWN`
- プレビュー後の対象変更で `PREVIEW_STALE`
- 監査ログ書込み失敗時に実行されない

### 認証・CSRF

- CSRFなし/不一致の拒否
- `Origin` 欠落・不一致の拒否
- `Sec-Fetch-Site` 不一致の拒否
- セッション固定の防止
- ログイン試行制限
- セッション期限切れ・ログアウト後の拒否
- 他セッションの操作ID参照が404

### データ

- ドメインDBが実行前後で期待どおり
- 失敗時ロールバック
- High操作のスナップショット作成・復元
- 個人データが監査ログに過剰保存されない
- 0600/0700権限

### 起動

- 書き込み無効時にルートが404
- `--allow-container-bind` + write の起動拒否
- Docker compose の既定が読み取り専用

## 13. ユーザー承認が必要な決定

1. 認証方式: ローカルトークンファイル + セッションCookie（推奨） / トークンファイルのみ / 認証省略（非推奨）
2. 書き込み有効化の二重ゲートの具体形
3. 許可する操作とリスク分類
4. Highリスクの範囲と再認証方法
5. 監査ログ・payloadの保持期間
6. Main Agentに許可する書き込み範囲
7. リモートアクセスの要否（現時点は非目標）

## 14. 推奨フェーズ

1. Write foundation（書き込み無効）: セッション、CSRF、操作レジストリ、状態機械、監査、テスト
2. Auth approval: 認証方式を決定し、ユーザー承認
3. Low-risk 1操作: 学習セッション追加のみ。初回書き込みPRは自動マージしない
4. Medium-risk: ステータス変更・編集・再計画
5. High-risk: 削除・一括・上書き。バックアップと復旧を含む
6. Main Agent integration: 同じプレビュー・承認フローへ接続

Write foundation と認証有効化は別Issue・別PRにする。認証・書き込み有効化・初回書き込みは自動マージ対象外とする。
