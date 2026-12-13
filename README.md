# multi-muse

muse.ai を 4 アカウント同時に使うための macOS アプリ。2x2 のペインに muse.ai を開き、
**Slack / GitHub などの外部サービスに頼らない**ローカル完結の連携機能（一斉送信・プリセット・
自動ナッジ・回答転送・タスク収集・ローカル履歴）を提供します。

| ペイン | 位置 | アカウント（初回ログイン用の想定） |
|---|---|---|
| 1号 | 左上 | kawai@muse.ai |
| 2号 | 右上 | xaxa@muse.ai |
| 3号 | 左下 | takezou@muse.ai |
| 4号 | 右下 | 4go@muse.ai |

## ビルドと起動

要件: Xcode（Swift 6.x ツールチェイン）、macOS 14 以降。

```bash
scripts/build-app.sh        # swift build -c release + .app 組み立て + ad-hoc 署名
open build/MultiMuse.app    # 必ず .app バンドル経由で起動（swift run は非保証）
```

- 生成物: **`build/MultiMuse.app`**（Bundle ID: `com.multimuse.app`、ad-hoc 署名）
- サンドボックスなし / Hardened Runtime なし。`SIGN_IDENTITY=自分の証明書名 scripts/build-app.sh`
  で自己署名証明書も指定可（マイクの TCC 許可をビルド間で維持したい場合）。
- 一括検証: `scripts/verify.sh`（swift build + swift test + .app 組み立て + スナップショット +
  データストア分離テスト + JS モックテスト）

## インストール（DMG）

```bash
scripts/make-dmg.sh         # リリースビルド + .app + ad-hoc 署名 → DMG 化
```

`dist/multi-muse-<version>.dmg` が生成されます（バージョンは `Support/Info.plist` の
`CFBundleShortVersionString` から取得）。作成後に `hdiutil verify` で整合性を確認し、
パス・サイズ・SHA256 を出力します。`SIGN_IDENTITY=自分の証明書名 scripts/make-dmg.sh`
のように証明書も `build-app.sh` と同様に指定でき、その場合は **DMG 本体もその証明書で
署名されます**（未指定の ad-hoc の場合、DMG は無署名のままです）。

1. DMG を開き、**MultiMuse.app を Applications フォルダへドラッグ**します。
2. ad-hoc 署名（公証なし）のため初回起動は Gatekeeper にブロックされます。**ブロックは
   quarantine 属性が付いたときだけ**起きます（ブラウザのダウンロード・AirDrop 等で
   受け取った場合。このリポジトリで `scripts/make-dmg.sh` を実行して作った DMG をそのまま
   開く場合は付きません）。対処は macOS のバージョンで異なります:
   - **macOS 14 以前**: Finder で MultiMuse.app を**右クリック →「開く」**→ ダイアログで
     もう一度**「開く」**。
   - **macOS 15 / 26**: Finder でまず**ダブルクリック**して起動を試します（この時点では
     必ずブロックされます）。その後**システム設定 > プライバシーとセキュリティ**を開くと
     **「このまま開く」**ボタンが現れるので押し、パスワードを入力します。このボタンは
     **起動がブロックされた後にしか表示されません**（「右クリック → 開く」での回避は
     macOS 14 までで、macOS 15 以降では使えません）。
3. **「壊れているため開けません。ゴミ箱に入れる必要があります」と表示される場合**は
   「このまま開く」は出ません（ad-hoc 署名 + quarantine の組み合わせで Apple Silicon で
   起きることがあります）。**ゴミ箱には入れず**、quarantine 属性を外してください
   （その他の理由で開けない場合もこの対処を試してください）:
   `xattr -dr com.apple.quarantine /Applications/MultiMuse.app`

## セッション分離の仕組み（重要）

- 各ペインは **`WKWebsiteDataStore(forIdentifier:)` に固定 UUID を与えた独立ストア**を持ち、
  Cookie・LocalStorage・セッションがペイン間で完全に分離されます。
- UUID は `Sources/MultiMuseCore/PaneConfig.swift` に固定値で直書きされています。**この値を
  変えるとそのペインは未ログイン状態に戻ります**（削除ではなく「見えなくなる」）。逆に言えば、
  ログインはペインごとに 1 回だけ行えば再起動後も維持されます。
- 保存場所は Bundle ID ごとに分かれるため、**`com.multimuse.app` は変更しないでください**。
- 分離と永続化の自動検証: `-MMSelfTest write` → `-MMSelfTest read`（`scripts/verify.sh` が実行）。

## 初回ログイン手順

1. アプリを起動し、各ペインのラベルバーのアカウント名（例: 1号 kawai@muse.ai）に対応する
   アカウントで muse.ai にログインします。⌘1〜⌘4 でペインをフォーカスできます。
2. OAuth ポップアップ（Google 等）はペイン内ポップアップで開き、元ペインと同じデータストアを
   共有するため、認証結果はそのペインのセッションに入ります。
3. メールのマジックリンクが既定のブラウザで開いてしまった場合は、URL をコピーして
   **⌘⇧O**（クリップボードの URL をフォーカス中のペインで開く）でペイン内に取り込みます。
4. ⌘Q で終了 → 再起動してログインが維持されていることを確認してください。

## 連携機能（外部サービス不要）

### ブロードキャスト（下部バー）
- テキストを入力し、対象チェックボックス（1号〜4号 / 全員）で送信先を選んで「送信」。
- 選択ペインのチャット入力欄に JS でテキストを注入し、送信ボタン候補をクリック（なければ
  Enter を送出）。ペインごとの成功/失敗をドットとサマリで表示します。
- 失敗があった場合はそのペインをフォーカスし、「失敗テキストをコピー」でクリップボード
  フォールバックが使えます。
- 「タスクとして記録」を有効にすると送信がタスクになり、各ペインの生成完了後に回答を自動
  取得して「タスク結果…」パネルに横並びで表示します（タイムアウト 10 分）。

### 到達確認（送った後の自動リトライと未達通知）
- 送信後、各ペインで「会話への出現」と「反応の開始（生成・承認待ち・新着応答）」を
  delivery probe で監視し、**確認できるまで自動リトライ / 再送します**
  （注入は最大 3 回、入力欄に残った送信文のクリック再送は最大 2 回）。
- **55 秒で理由付きの「未達」を通知**します（未ログイン / 承認待ち / 生成中 / 別画面 /
  読み込み中 / 下書きあり / 注入失敗 / 送信ボタン不明 / 会話に表示されない / 反応なし 等）。
  沈黙の失敗は作りません。成功時に通知は出しません。
- **二重送信の防止**: 出現または反応を観測したら再注入しません。再送は「出現なし・反応なし・
  入力欄に残っていない」場合のみ。それでも二重になった場合は「二重送信の疑い」として
  履歴と通知に残します。同じテキストのバッチが到達確認中のときは、同じ文の再送信
  （送信の連打・プリセットの連続実行）を弾きます。
  ただし出現検知の強い階層（ユーザー発言セレクタ）が会話のユーザー発言を 1 件も
  捉えられていない（検出器が実機の DOM に合っていない）ときは、再注入が二重送信に
  なる危険があるため再注入せず反応の観測だけを続け、deadline の 55 秒で未達通知に
  します（既存会話で検出器が機能している場合は通常どおり再注入します）。
- **送信欄のクリアは最初の注入が揃ったとき**: 送信ボタン直後ではなく、バッチ内の全ペインで
  最初の注入が終わった時点で、送信したテキストと一致する本文だけを消します
  （その間に書いた別の下書きは消えません）。
- 進行中はラベルバーに「📨 確認中 n/3」と待機理由、成功は「✓ 届いた・反応あり」
  （10 秒表示）、未達は「⚠ 未達: 理由」でクリックすると**再送 / クリップボードへコピー**を
  選べます。未達は Dock バッジにも数えます。
- 履歴には終端 1 件を「到達」として記録します（例: `2号 到達確認: 未達（承認待ち、注入 1 回、
  55.0 秒、ブロードキャスト）`）。タスクの失敗にも理由が入ります。
- **動作の変更点**: ナッジも下書き保護（入力欄に下書きがあるときは注入せず保留）になりました。
  ブロードキャストは**生成中のペインへは即時に注入せず待ちます**（生成完了後に注入、
  deadline の 55 秒を超える長い生成は「生成中のため送信を保留中」の未達通知になり、
  ラベルバーの再送で対応してください）。
- 検証: `-MMSelfTestDelivery builtin`（モックで全シナリオの t_appear / t_react / t_final を
  実測、`scripts/verify.sh` が実行）。

### プリセット
- 1 クリックで選択ペインへ送信できる定型文。「プリセット編集…」で追加・編集・削除ができ、
  `~/Library/Application Support/MultiMuse/presets.json` に保存されます。

### ペイン状態モニタリング
- 約 3 秒ごとに DOM をプローブし、ラベルバーに状態を表示します:
  生成中（オレンジ）/ 入力待ち（緑）/ 承認待ち（赤）/ 未ログイン（グレー）/ **不明**
  （判定できない場合は決して推測せず「不明」を表示）。
- 生成完了（generating→idle）と承認待ちの検出で macOS 通知（要許可）+ Dock バッジ表示。
  ペインをフォーカスするとバッジが減ります。

### 自動ナッジ（ラベルバーのタイマーアイコン）
- ペインごとに「間隔（分）」「最大回数（上限必須）」「プリセット」を設定して開始。
- 実行中は残回数を表示。生成が始まったら自動停止、上限到達でも停止します。

### 回答の転送（ラベルバーの紙飛行機アイコン）
- 「1号 へ転送」などで、そのペインの直近のアシスタント応答を抽出して引用付き
  （`【転送】N号 の回答…`）で別ペインに送ります。既定の送り先候補に 1号 を含みます。
- 転送先の入力欄に下書きがある・生成中の場合は**上書きしません**: 数秒間隔で数回
  再試行し、それでも空にならなければ転送を見送ってラベルバーと履歴に記録します。
- 「生成完了時に 1号 へ自動転送」トグルで、generating→idle 遷移時に自動転送
  （1号 自身は転送先にならない、既定 OFF）。自動転送は idle が数秒続いてから、
  転送先の下書き保護チェックを通って実行されます。

### ローカル履歴
- 送信・回答・状態変化・ナッジ・転送・**到達**を
  `~/Library/Application Support/MultiMuse/history.jsonl` に追記保存。
  「履歴…」パネルで閲覧し、Markdown でエクスポート（保存パネル）できます。
  履歴自体は外部サービスへ送信しません（異常レポートの自動送信は下記参照）。

### 異常レポートの自動送信
- 異常（Web コンテンツプロセス終了・未捕捉例外・クラッシュループ上限到達）を検知すると、
  アプリが自動で GitHub Issue（`takezou621/multi-muse`）を作成して開発者へ届けます。
  **ユーザーに報告作業は求めません。**
- 送信には `gh` CLI（Homebrew の `gh`）の認証が前提です。gh 不在・未認証・送信失敗の
  ときはローカル保存のみにフォールバックし、アプリは落ちません（非同期・タイムアウト
  15 秒・リトライなし）。未捕捉例外時だけはプロセス終了前の**同期送信**（上限 15 秒）
  になります。トークンをアプリに埋め込むことはありません。
- 保存先: `~/Library/Application Support/MultiMuse/crash-reports/`（.md と .json のペア、
  直近 20 件を保持、ファイルは 0600）。「履歴…」パネルの「異常レポート」節で
  一覧・最新のコピー・フォルダを開くができます。
- レポート内容: 発生日時・アプリバージョン・OS・ペイン番号・終了理由コード・
  URL は**ホスト名のみ**・再読込回数・例外時はスタックトレース（例外メッセージは含めず、
  URL・Bearer/token/cookie/password 系の値・ユーザー名・ホームパスはマスク/置換）。
  会話内容・Cookie・トークン・ユーザー名・ホームディレクトリの絶対パスは含めません。
- 送信抑制: 同一異常（種別 + ペイン）は 10 分以内に再送しません（最終送信時刻は永続化）。
- 無効化: 環境変数 `MULTIMUSE_CRASH_REPORT=off` で**送信も保存も行いません**。
- 検証用: `MULTIMUSE_GH_BIN=/path/to/mock-gh` で gh の場所を差し替えられます
  （実 Issue を作らずに送信経路を試せます）。

### Web プロセスの自動再読込（クラッシュループ防止）
- Web コンテンツプロセスの異常終了では、即再読込せず 1 → 2 → 4 → 8 → … 秒
  （上限 30 秒）のバックオフで遅延再読込し、60 秒窓内に 5 回を超えると自動再読込を
  停止します（ステータス表示 + 通知 + 集約レポート 1 件）。
- ⌘R や再読み込みボタンの**手動**再読込はカウンタをリセットし、待機中の自動再読込を
  取り消します。ポップアップも同じポリシーで動きます。

### キーボード
| キー | 動作 |
|---|---|
| ⌘R | フォーカス中のペインを再読み込み（ポップアップがキーならポップアップ） |
| ⌘1〜⌘4 | ペインにフォーカス |
| ⌘⇧H | ホームへ |
| ⌘⇧O | クリップボードの URL をフォーカス中のペインで開く |

## Slack / GitHub を使わない連携フロー例

1. ブロードキャストバーで 4 ペインに「現在の進捗と次アクションをこのチャットで報告して
   ください。」を「タスクとして記録」で一斉送信。
2. 各ペインの生成完了を通知とバッジで把握。完了した回答がタスク結果パネルに 4 列で並び、
   クロスチェック（クォーラム比較）ができる。
3. 1号 の回答が良い場合はラベルバーの転送メニューで 2号〜4号 に引用転送し、それを叩台に
   再生成させる。返事が止まったペインは自動ナッジで追い込む。
4. ここまでの流れと回答はすべてローカル履歴に残り、Markdown で持ち出せる。

## 自動制御（multimuse-ctl）について

SSH 越しのコマンドで送信・到達確認・返信回収を行う制御 API と `multimuse-ctl` は、
現時点では **Omarchy 版のみ**の実装です（使い方・終了コード・プロトコルは
[`omarchy/README.md` の「自動制御」](omarchy/README.md#自動制御multimuse-ctl)）。

GitHub（`takezou621/muse-coord` の専用 Issue）経由で 1号〜4号のどこからでも他の号へ
送れる **any-to-any 中継（`multimuse-ctl relay send --from 2 --to 3,4 --wait 60 '…'`）**
も Omarchy 版のアプリが受信側になる（使い方と各 Muse 側の一回限りの前提は
[`omarchy/README.md` の「any-to-any 中継」](omarchy/README.md#any-to-any-中継multimuse-ctl-relay)）。
送信側 CLI は標準ライブラリ + gh だけで動くので macOS でも使えるが、**macOS 版アプリ側の
relay 受信は未実装**（残課題）。

macOS 版は未実装です。理由と残課題:

- 理由: Omarchy 版の実装と検証を優先した。macOS 版にはアプリ内のソケットサーバ
  （Swift）がまだ無い。
- 共有できるもの: プロトコル（JSON Lines・op・エラーコード・終了コード）と CLI は
  そのまま使える形にしてある。`omarchy/multimuse/ctl.py` は標準ライブラリだけで動き、
  macOS では `~/Library/Application Support/MultiMuse/run/control.sock` を見に行く。
- 残課題: (1) `ControlServer`（POSIX `socket` + `getpeereid` による UID 検証 +
  0600 トークン + flock）と `ControlService`（`CoordinationController` に UI 副作用を
  持たない送信入口を足す）を Swift で実装し `swift test` を追加する。(2) ウィンドウが
  隠れているときの App Nap / WKWebView のタイマー間引きで到達確認が遅れないか、
  Mac mini 実機で確認する（必要なら `ProcessInfo.beginActivity`）。(3) GUI に
  ログインしていない状態からは起動できない（Omarchy 版と同じく、一度 GUI でアプリを
  起動しておく前提）。

## 既知の制限・未検証事項

- **DOM 注入・抽出は実機のログイン後 muse.ai DOM に対して未検証です。** セレクタは一般的な
  チャット UI 向けの候補 + フォールバックで構成しており、モックページ（`Tests/Fixtures/`、
  `-MMSelfTestJS builtin`、WKWebView テスト）では動作確認済みですが、実 DOM の構造次第で
  失敗します。失敗時は「入力欄が見つかりません」等が表示され、クリップボードフォールバック
  に落ちます。**ログイン後に必ず次の確認をしてください:** 1) ブロードキャストの送信が各
  ペインで成功するか 2) 状態表示（生成中/入力待ち）が実ページで合うか 3) 転送・タスク収集
  の回答抽出が取れるか。ずれる場合は `Sources/MultiMuseCore/ChatInjector.swift` /
  `PaneStateProbe.swift` / `ResponseExtractor.swift` のセレクタを調整します。
- **パスキー / WebAuthn はサードパーティアプリの WKWebView では事実上使えません。**
  パスワード・メールコード・OAuth でログインしてください。OAuth ポップアップは Google 等の
  UA 判定で弾られる可能性があります（UA に Safari トークンを付与して緩和していますが
  規約上グレー）。
- **User Agent**: `applicationNameForUserAgent` で `Version/26.0 Safari/605.1.15` を追加して
  います。WebKit 既定 UA に重複して付くことがありますが害はありません。muse.ai が WebView
  を明示排除する場合は技術的な回避策はありません（Safari / Chrome のプロファイル機能が代替）。
- muse.ai の音声入力が Web Speech API ベースの場合、WKWebView では動かない可能性があります
  （Info.plist には予防的に Usage Description を設定済み）。
- ad-hoc 署名のため、ビルドごとにマイク等の TCC 許可が再発する場合があります。
- ポップアップ型 OAuth の自動クローズは「認証ホスト → muse.ai 遷移」のヒューリスティックです。
  `postMessage + window.close()` 型の正規フローはそのまま動きます。
- 通知はユーザに許可を求めた場合のみ出ます。許可が得られない場合はバッジのみ機能します。
- 状態プローブはヒューリスティックであり、確度のない状態は「不明」と表示されます（偽装なし）。

## 開発

```
Package.swift                     SwiftPM（macOS 14、Swift 5 モード）
Sources/MultiMuseCore/            UI に依存しない純粋ロジック（テスト対象）
  PaneConfig.swift                  4 ペイン定義（固定 UUID・アカウント）
  LinkPolicy.swift                  新規ウィンドウの開き先判定
  DownloadNaming.swift              ダウンロードのユニーク命名
  PaneStateProbe.swift              状態プローブ JS + 状態マッピング
  ChatInjector.swift                チャット入力への注入 + 送信 JS + 再送クリック JS
  DeliveryProbe.swift               出現・反応を観測する delivery probe JS
  ResponseExtractor.swift           直近応答の抽出 + 引用転送文
  DeliveryTracker.swift             到達確認の状態機械（リトライ・再送・未達理由）
  NudgeScheduler.swift              自動ナッジの純粋スケジューラ
  TaskTracker.swift                 タスク収集の状態遷移
  HistoryRecord.swift               履歴レコード + JSONL/Markdown
  Preset.swift                      プリセット + 永続化
  MockChatHTML.swift                モックチャットページ
Sources/MultiMuse/                アプリ本体
  MultiMuseApp.swift                エントリ（Window シーン 1 つ）+ メニュー
  AppState.swift / PaneController.swift   ペインの長寿命オーナー
  GridSplitViewController.swift     2x2 NSSplitView（縦ディバイダー同期）
  PaneContainerView.swift / LabelBar.swift / NudgePopover.swift
  WebDelegate.swift / PopupWindowController.swift / DownloadCoordinator.swift
  CoordinationController.swift      一斉送信・ナッジ・転送・タスク・通知の統括
  DeliveryCoordinator.swift         ペインごとの到達確認ループ（deadline の watchdog 含む）
  BroadcastBar.swift / ResultsPanel.swift / Panels.swift
  Stores.swift                      プリセット/履歴ストア
  DebugHooks.swift                  検証フック（スナップショット・自己テスト）
Tests/MultiMuseCoreTests/         純粋ロジックの単体テスト（52 件）
Tests/MultiMuseWebKitTests/       モック HTML を実 WKWebView で検証
Tests/Fixtures/                   モックページ（手動確認用）
scripts/build-app.sh              .app 組み立て + ad-hoc 署名
scripts/make-dmg.sh               DMG インストーラー生成（dist/ へ）
scripts/verify.sh                 ビルド〜検証一式
Support/                          Info.plist / entitlements
```
