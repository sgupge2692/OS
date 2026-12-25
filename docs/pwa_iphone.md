# iPhone PWA 対応

最終更新: 2026-12-24
Issue: #142（Phase 5）, #152（iPhone 接続の安全な準備）

## 概要

RyotaOS のローカル GUI を iPhone のホーム画面に追加し、Safari のアドレスバーなしで使うための最小限の PWA 対応を追加した。外部公開・LAN 公開・認証方式の変更は行わない。

## 追加したもの

- `/manifest.webmanifest`: アプリ名、`standalone` 表示、theme color、192/512 PNG アイコン
- `/sw.js`: Service Worker。同一オリジンのナビゲーション GET のみを扱い、**いかなるページ・API・認証情報もキャッシュしない**。アクティベート時に既存キャッシュを削除する。ネットワーク失敗時は 503 のローカル案内ページ（再起動コマンドと再読み込みリンク）を返し、`TypeError: Load failed` の未処理エラーを表示しない。GET 以外・API・クロスオリジンには介入しない。`/sw.js` レスポンスだけは Service Worker 内の同一オリジン `fetch` を許可するため `default-src 'none'; connect-src 'self'` の CSP を返す（これを `default-src 'none'` のままにすると Safari でナビゲーション取得がブロックされ、サーバー稼働中でも案内ページが表示される）
- `/static/pwa.js`: `/sw.js` を scope `/` で登録するだけのスクリプト。失敗しても通常の Web 画面として動作する
- `/static/icon-192.png`, `/static/icon-512.png`, `/static/apple-touch-icon.png`: ローカル生成のアイコン
- 全ページの `<head>`: manifest、theme-color、apple-touch-icon、viewport-fit=cover、PWA 登録スクリプト（defer）
- モバイル向け CSS: 480px 以下で 1 カラム化、入力欄・ボタンのタップ領域確保と iOS の自動ズーム抑止（16px）、safe-area 対応、横スクロール表のタッチスクロール

## セキュリティとプライバシー

- CSP は `default-src 'none'` を維持し、必要な最小限のみ追加:
  `script-src 'self'; worker-src 'self'; manifest-src 'self'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`
- `/sw.js` レスポンスのみ `default-src 'none'; connect-src 'self'` とし、Service Worker の同一オリジン通信だけを許可する
- 全レスポンスで `Cache-Control: no-store` を維持
- Service Worker は個人データを含むページ、`/write/*`、API、`/healthz` を区別なくキャッシュせず、ネットワークのみで処理する
- 外部 URL・外部スクリプト・CDN は使用しない
- loopback / Host 制限・Approval-first Write の明示フラグ条件は変更しない（対象は `--enable-focus-write` に加え `--enable-domain-write`）

## 接続準備チェック（#152）

サーバーを起動せず、PWA 資産と安全設定を読み取り確認できる。

```bash
python3 -m ryotaos gui --readiness
python3 -m ryotaos gui --readiness --json
```

確認項目:

- `manifest.webmanifest`: 必須キー、`standalone`、`start_url=/`、外部 URL なし
- 192 / 512 / apple-touch 180 の PNG アイコンサイズ
- Service Worker: `fetch` 処理あり、`caches.open` なし、既存キャッシュ削除あり
- PWA 登録スクリプトが同一オリジンの `/sw.js` を登録
- `gui_server.py` が `default-src 'none'` と `Cache-Control` を維持
- 安全方針: 外部公開なし、認証変更不要、loopback 限定、承認フロー既定無効、オフラインキャッシュなし

終了コードは全項目 OK で 0、要確認で 2。チェックは読み取り専用で、サーバー・設定・データを変更しない。

## iPhone での利用手順（ユーザー操作）

1. GUI を起動する（例: `127.0.0.1` で待ち受け、必要ならユーザー自身がトンネル等を用意する）
2. iPhone の Safari で GUI を開く
3. 共有ボタン →「ホーム画面に追加」
4. ホーム画面の RyotaOS を開く。オフラインキャッシュは持たないため、GUI が到達できない場合は Safari のエラー画面になるか、Service Worker が再起動を案内するページを表示する

## 接続前の安全チェックリスト（#152）

1. `python3 -m ryotaos gui --readiness` が OK であることを確認する。
2. `python3 -m ryotaos gui --check` でデータ読み取りを確認する。
3. Mac 側で GUI を loopback（既定 `127.0.0.1:8765`）で起動する。
4. iPhone と Mac の接続経路をユーザー自身が用意する（同一ネットワーク、VPN、ユーザー管理のトンネル等）。
5. Safari で開き、表示・スクロール・ホーム画面追加を確認する。
6. 書き込み機能は既定で無効。必要な場合も loopback 限定の明示フラグと承認フローを使う。

### HTTPS と Service Worker

- `localhost` / loopback 以外で Service Worker を登録するには HTTPS が必要。
- RyotaOS は TLS 終端・証明書・リバースプロキシ・公開設定を自動変更しない。
- HTTPS が必要な場合はユーザー管理のトンネル等を使い、その経路のアクセス制御もユーザーが管理する。
- PWA 登録に失敗しても通常の Web 画面として利用できる。個人データをキャッシュするフォールバックは追加しない。

### セッション管理

- 読み取り専用 GUI は認証・Cookie セッションを持たない。loopback と Host 制限で保護する。
- 承認フロー（Dry-run / Focus 書き込み / ドメイン書き込み）のセッション/CSRF は従来どおり loopback 限定で、既定では無効。
- 承認フローのログイン成功後は HttpOnly / SameSite=Strict の永続 Cookie を最大30日（絶対期限）保持し、ブラウザを閉じてもサーバー再起動後も自動ログインできる。HTTPS では Secure を付与する。
- iPhone 側に個人データや認証トークンを保存する仕組みは追加しない（保持するのはハッシュ化されたセッションIDに対応する Cookie のみ）。

### Mac のスリープ・オフライン

- Mac がスリープすると GUI に到達できない。スリープ解除後に再接続する。
- オフライン閲覧用のキャッシュは持たない。GUI が到達できない場合、最近の Safari では Service Worker が再起動を案内するページを表示する。表示されない場合は GUI を起動して再読み込みする。
- バックグラウンド同期・プッシュ通知・ネイティブアプリ化は対象外。

## 外部公開・認証変更のゲート

以下はユーザー承認なしに実装・有効化しない:

- `0.0.0.0` / LAN への通常起動、ルーターのポート開放、公開トンネルの自動作成
- 認証・認可・セッション方式の変更
- HTTPS 証明書の自動生成・インストール
- 個人データをキャッシュまたは端末へ保存する変更

## 制約

- オフライン閲覧、プッシュ通知、バックグラウンド同期、ネイティブアプリ化は対象外
- HTTPS でない LAN 公開は Service Worker の登録条件を満たさない場合がある。PWA 登録が失敗しても通常の Web 画面として使える
- iPhone からの接続方法（同一ネットワーク、VPN、トンネル等）はユーザーが管理する。RyotaOS は公開設定を自動で変更しない
- 個人データのキャッシュ・端末保存は行わない

## テスト

`tests/test_pwa.py` で manifest、アイコン PNG のサイズ、Service Worker の非キャッシュ方針、同一オリジン登録、CSP、HEAD、404 を確認する。`tests/test_ios_readiness.py` で接続準備チェック、破損資産の検出、CLI の JSON 出力、非 loopback 拒否を確認する。
