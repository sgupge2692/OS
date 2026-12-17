# iPhone PWA 対応

最終更新: 2026-12-17
Issue: #142（Phase 5）

## 概要

RyotaOS のローカル GUI を iPhone のホーム画面に追加し、Safari のアドレスバーなしで使うための最小限の PWA 対応を追加した。外部公開・LAN 公開・認証方式の変更は行わない。

## 追加したもの

- `/manifest.webmanifest`: アプリ名、`standalone` 表示、theme color、192/512 PNG アイコン
- `/sw.js`: Service Worker。GET をネットワークへそのまま流し、**いかなるページもキャッシュしない**。アクティベート時に既存キャッシュを削除する
- `/static/pwa.js`: `/sw.js` を scope `/` で登録するだけのスクリプト。失敗しても通常の Web 画面として動作する
- `/static/icon-192.png`, `/static/icon-512.png`, `/static/apple-touch-icon.png`: ローカル生成のアイコン
- 全ページの `<head>`: manifest、theme-color、apple-touch-icon、viewport-fit=cover、PWA 登録スクリプト（defer）
- モバイル向け CSS: 480px 以下で 1 カラム化、入力欄・ボタンのタップ領域確保と iOS の自動ズーム抑止（16px）、safe-area 対応、横スクロール表のタッチスクロール

## セキュリティとプライバシー

- CSP は `default-src 'none'` を維持し、必要な最小限のみ追加:
  `script-src 'self'; worker-src 'self'; manifest-src 'self'; img-src 'self'; style-src 'unsafe-inline'; form-action 'self'; base-uri 'none'; frame-ancestors 'none'`
- 全レスポンスで `Cache-Control: no-store` を維持
- Service Worker は個人データを含むページ、`/write/*`、API、`/healthz` を区別なくキャッシュせず、ネットワークのみで処理する
- 外部 URL・外部スクリプト・CDN は使用しない
- loopback / Host 制限・Approval-first Write・`--enable-focus-write` の条件は変更しない

## iPhone での利用手順（ユーザー操作）

1. GUI を起動する（例: `127.0.0.1` で待ち受け、必要ならユーザー自身がトンネル等を用意する）
2. iPhone の Safari で GUI を開く
3. 共有ボタン →「ホーム画面に追加」
4. ホーム画面の RyotaOS を開く。オフラインキャッシュは持たないため、GUI が到達できない場合は表示されない

## 制約

- オフライン閲覧、プッシュ通知、バックグラウンド同期、ネイティブアプリ化は対象外
- HTTPS でない LAN 公開は Service Worker の登録条件を満たさない場合がある。PWA 登録が失敗しても通常の Web 画面として使える
- iPhone からの接続方法（同一ネットワーク、VPN、トンネル等）はユーザーが管理する。RyotaOS は公開設定を自動で変更しない
- 個人データのキャッシュ・端末保存は行わない

## テスト

`tests/test_pwa.py` で manifest、アイコン PNG のサイズ、Service Worker の非キャッシュ方針、同一オリジン登録、CSP、HEAD、404 を確認する。
