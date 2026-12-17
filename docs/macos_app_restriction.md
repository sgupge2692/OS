# macOS アプリ制限の実現可能性調査

最終更新: 2026-12-17
Issue: #141（Phase 4）
種別: **調査・ドキュメントのみ。実装・有効化・強制制限は行わない。**

## 1. 結論

RyotaOS の Focus System に macOS のアプリ強制終了・アプリブロック・OS 設定変更を組み込むことは、現時点では推奨しない。

- ネイティブ macOS アプリ向けの公式 Screen Time 制限 API は確認できない
- Mac Catalyst 向けに FamilyControls / ManagedSettings / DeviceActivity の記載はあるが、実運用では認可が Sandbox 制約で失敗する報告があり、依存すべき状態ではない
- macOS 標準の NSWorkspace はアプリ起動・アクティブ化の**観測**には使えるが、**強制終了・ブロック**は Sandbox で禁止され、非 Sandbox 化や権限昇格は安全性・配布要件の観点で採用しない
- Focus モードとの連携はユーザーが設定した Shortcuts / Focus フィルタに委ねるのが現実的で、RyotaOS から OS 設定を書き換えない
- したがって Phase 4 では設計・リスク・前提条件のみ記録し、実装は別途の技術検証とユーザー承認を必須とする

## 2. 調査結果

### 2.1 Screen Time API（FamilyControls / ManagedSettings / DeviceActivity）

- Apple のドキュメント上、`FamilyControls`, `ManagedSettings`, `DeviceActivity` は iOS 15+ / iPadOS 15+ / Mac Catalyst 15+ と記載される。一方で Xcode の Family Controls capability の説明は「iOS と visionOS で利用可能」としている
- `AuthorizationCenter.shared.requestAuthorization` には `com.apple.developer.family-controls` entitlement が必要。配布には Apple Developer Account Holder による Family Controls distribution entitlement の申請・Apple 審査が必要で、アプリ本体と各 Screen Time API 拡張の両方の App ID に設定する必要がある
- ManagedSettings は Family Controls の認可（保護者または本人認証）なしに機能しない。DeviceActivity は拡張プロセスでスケジュール・しきい値イベントを処理する
- Mac Catalyst でビルド自体はできるが、`FamilyControlsAgent` への接続が Sandbox restriction (error 159) で失敗し `authorizationStatus == .notDetermined` のままになるという Apple Developer Forums の報告がある（2026 年 1 月）。純粋な macOS AppKit アプリからは `AuthorizationCenter` にアクセスできないとの報告もある（2022 年）
- **判定**: 現行の RyotaOS（Python + ローカル Web GUI）からネイティブ macOS アプリを制限する手段としては採用しない。Mac Catalyst で成立するかは target OS ごとの実機検証が必要だが、配布 entitlement と認可の不確実性が高く、今回のスコープ外

### 2.2 Focus ステータス（INFocusStatusCenter）

- `INFocusStatusCenter` は iOS 15+ / macOS 12+ で利用可能。Focus 状態の取得にはユーザー認可（`requestAuthorization`）が必要で、アプリの Info.plist に Focus Status の利用目的説明、UserNotifications の認可、Communication Notifications capability が必要とされる
- 取得できるのは「このアプリにとって通知を抑制すべき Focus が有効か」の Bool であり、Focus モード名や OS の生のオン/オフを保証しない。ユーザーが Share Focus Status をオフにしている、またはこのアプリを許可している場合は false になり得る
- **判定**: 将来の「ユーザー補助シグナル」としては候補だが、制限の実行可否を決める根拠にはしない。導入する場合も追加の利用目的説明と明示同意が必要

### 2.3 NSWorkspace によるアプリ観測

- `NSWorkspace.didLaunchApplicationNotification` / `didActivateApplicationNotification` / `didTerminateApplicationNotification` は macOS 標準の通知。`NSWorkspace.shared.notificationCenter` に登録する必要がある
- `didLaunchApplicationNotification` はバックグラウンドアプリや `LSUIElement` のアプリでは通知されない。全アプリの起動・終了を追うには `runningApplications` の KVO 等が必要
- 通知の userInfo には `NSRunningApplication` が入り、bundle identifier やプロセス ID を取得できる。PID は再利用され得るため恒久 ID として扱わない
- **判定**: 将来、明示同意のもとで「アプリ切り替えのローカル記録（Phase 2 の `focus app switch` の自動取り込み）」に使う余地はある。ただし記録対象・保持期間・オプトアウト・ローカル保存のみを明確にし、監視を強制や制限に結び付けない

### 2.4 強制終了・ブロック

- `NSRunningApplication.terminate()` / `forceTerminate()` は Sandbox 化されたアプリから他アプリに対して利用できず false を返す。App Sandbox は「他アプリの終了」を明示的に禁止している
- 非 Sandbox 化、privileged helper、Apple Events / Accessibility の一時例外、`kill` の権限昇格などは、App Store 配布・安全性・ユーザー制御の観点で採用しない。OS の保護機構を回避する実装は行わない
- Shortcuts / Focus フィルタ / Screen Time の OS 標準設定はユーザー自身が管理できる。RyotaOS は設定変更を強制せず、ユーザーが作成した Shortcut の案内やリンクに留める
- **判定**: アプリの強制終了・強制ブロックは実装しない。Phase 2 の `app_warning_enabled` は開始前の注意表示フラグであり、OS 設定やアプリ挙動を変更しない

### 2.5 代替案（ユーザー主導）

1. Soft Focus 提案と手動のアプリ切り替え記録を継続する（現行）
2. ユーザーが macOS の Focus モード / Screen Time / Shortcuts を自分で設定し、RyotaOS はリマインダーと振り返りのみ提供する
3. 将来の自動化は「ユーザーが作成した Shortcut を開くリンク」に限定し、暗黙に実行しない
4. 観測機能を追加する場合も、オプトイン・ローカル保存・アプリ名の最小化・同意撤回時の停止・削除手順を必須にする

## 3. 将来実装する場合の前提条件（ゲート）

以下をすべて満たし、ユーザーの明示承認を得るまで実装・有効化しない。

- [ ] 対象 macOS バージョンと配布形態（個人利用 / 署名 / Sandbox 有無）を確定
- [ ] Screen Time API を使う場合は Apple Developer entitlement の取得可否と Mac Catalyst / ネイティブの実機検証を実施
- [ ] 強制終了・ブロックを採用しない方針を維持するか、採用する場合は法的・App Review・セキュリティレビューを実施
- [ ] 緊急解除手段（ワンクリック解除・ショートカット・パスコード等）を設計し、エラー時は fail-open にする
- [ ] 監視データの収集目的・保持期間・ローカル保存・オプトアウト・削除手順を文書化
- [ ] 監査ログ、権限の最小化、権限昇格・OS 回避をしない設計をレビュー
- [ ] 実装は独立 Issue とし、Approval-first / 明示確認 / テスト / ドキュメントを必須にする

## 4. 参考資料（2026-12-17 確認）

- Apple Developer: Screen Time Technology Frameworks
  https://developer.apple.com/documentation/screentimeapidocumentation
- Apple Developer: Family Controls
  https://developer.apple.com/documentation/familycontrols
- Apple Developer: Configuring Family Controls
  https://developer.apple.com/documentation/Xcode/configuring-family-controls
- Apple Developer: Requesting the Family Controls entitlement
  https://developer.apple.com/documentation/familycontrols/requesting-the-family-controls-entitlement
- Apple Developer: Managed Settings
  https://developer.apple.com/documentation/managedsettings
- Apple Developer: DeviceActivityMonitor
  https://developer.apple.com/documentation/deviceactivity/deviceactivitymonitor
- Apple Developer: Handling Communication Notifications and Focus Status Updates
  https://developer.apple.com/documentation/usernotifications/handling-communication-notifications-and-focus-status-updates
- Apple Developer: INFocusStatusCenter
  https://developer.apple.com/documentation/intents/infocusstatuscenter
- Apple Developer: NSWorkspace didActivateApplicationNotification
  https://developer.apple.com/documentation/appkit/nsworkspace/didactivateapplicationnotification
- Apple Developer: NSWorkspace didLaunchApplicationNotification
  https://developer.apple.com/documentation/appkit/nsworkspace/didlaunchapplicationnotification
- Apple Developer: NSRunningApplication terminate()
  https://developer.apple.com/documentation/appkit/nsrunningapplication/terminate()
- Apple Developer: Protecting user data with App Sandbox
  https://developer.apple.com/documentation/security/protecting-user-data-with-app-sandbox
- Apple Developer Forums: FamilyControls on Mac Catalyst — can’t authorize due to sandbox (2026)
  https://developer.apple.com/forums/thread/814446
- Apple Developer Forums: Is FamilyControls not available for macOS? (2022)
  https://developer.apple.com/forums/thread/717569
