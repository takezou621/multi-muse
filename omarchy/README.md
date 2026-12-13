# multi-muse — Omarchy（Arch + Hyprland / Wayland）版

macOS 版 multi-muse の Linux 移植版。同一リポジトリの `omarchy/` 配下に置かれ、
クラッシュレポート・再読込ポリシーなどの挙動は macOS 側と揃えて保守する。
**JS とモック HTML の正本は macOS 側の Swift** であり、Linux 側は
`tools/extract_js.py` が生成したものを使う。

- 4 ペインに muse.ai を開き、**外部サービスに頼らない**（異常レポートの自動送信
  [gh CLI → GitHub Issues] を除く）ローカル完結の連携機能
 （一斉送信・定型文・自動催促・回答転送・タスク収集・ローカル履歴・クォーラム比較）を提供。
- ペインごとに独立したブラウザセッション（Cookie・LocalStorage）を持つ。

| ペイン | 位置 | アカウント（初回ログイン用の想定） | セッションディレクトリ |
|---|---|---|---|
| 1号 | 左上 | kawai@muse.ai | `p1` |
| 2号 | 右上 | xaxa@muse.ai | `p2` |
| 3号 | 左下 | takezou@muse.ai | `p3` |
| 4号 | 右下 | 4go@muse.ai | `p4` |

## 技術選定

**結論: Python 3 + PyGObject + GTK3 + WebKit2GTK 4.1 を直接使う。追加の依存はなく、pip も npm も使わない。**

| 基準 | Electron | Tauri v2 | **WebKitGTK 4.1 + GTK3（PyGObject）** |
|---|---|---|---|
| セッション分離の確実さ | ◎ `persist:pN` パーティション | ○ Linux では結局 webkit2gtk-4.1。複数 WebView は unstable 機能 | ◎ ペインごとに独立 `WebsiteDataManager` + `WebContext`。macOS 版の固定 ID ストアと同じ形 |
| 4 ペイン同時 | ◎ `WebContentsView` × 4 | △ unstable の multiwebview | ○ `GtkPaned` を入れ子にして 4 つ置く |
| JS の注入・抽出 | ◎ `executeJavaScript` が Promise を返す | ○ 戻り値がなく IPC 往復が要る | ◎ `evaluate_javascript` が値を返し、既存 IIFE JS をそのまま使える |
| 既存 JS との同等性 | △ Blink なので再検証が要る | ◎ WebKit 系 | ◎ macOS 版と同じ WebKit 系。`getBoundingClientRect` / `execCommand('insertText')` / ネイティブ value setter / 正規表現後読みの挙動差が最小 |
| 通知 | ◎ | ○ | ○ notify-send |
| パッケージング | △ 100MB 超 | ○ | ◎ ソース + launcher + PKGBUILD 数十行 |
| Omarchy で今すぐ起動 | △ Electron 本体の取得・pnpm postinstall 問題 | × rustup/cargo が未導入 | ◎ system python + 既存パッケージだけで `import` を実測済み |

Tauri も Linux では結局 webkit2gtk-4.1 を使うため、Rust を入れる手間に見合う利点がない。
Electron は分離・JS 実行とも最容易だが「今すぐ動く」保証がなく、エンジン違いの再検証も必要。
GTK4 + WebKit 6.0 は webkitgtk-6.0 が未導入のため不採用（導入は外部状態の変更にあたるため行わない）。

**Plan B（Electron）への切替条件:** セッション分離 API が実機で失敗した場合、または
実ログインで OAuth が WebKitGTK を拒否し Chromium 系 UA でのみ通ることが確認された場合。
いずれも今回のスパイク（S1〜S7）では発生しなかった。

## 導入手順（Omarchy / pacman 前提）

```bash
# 依存（Omarchy 実機では既に導入済みだったもののみ記載）
sudo pacman -S --needed python python-gobject gtk3 webkit2gtk-4.1 libnotify
# 必須: GStreamer プラグイン（無いと Web プロセスが異常終了する。下記トラブルシューティング参照）
sudo pacman -S --needed gst-plugins-base gst-plugins-good gst-plugins-bad
# あると良い: wl-clipboard xdg-user-dirs xdg-desktop-portal-gtk gst-plugin-pipewire github-cli
```

ビルドは不要。リポジトリの `omarchy/` から直接起動できる。

```bash
~/dev/multi-muse/omarchy/bin/multimuse          # 起動
```

ランチャーの既定環境変数: `WEBKIT_DISABLE_DMABUF_RENDERER=1`（DMABUF 描画の不具合回避。
必要なければ起動前に `WEBKIT_DISABLE_DMABUF_RENDERER=0` を設定）。

### ローカルインストール（~/.local へ）

```bash
omarchy/packaging/install-local.sh      # ~/.local/share/multimuse-app + ~/.local/bin/multimuse(-ctl) + .desktop
(cd omarchy/packaging && makepkg -si)   # PKGBUILD: /usr/share/multimuse + /usr/bin/multimuse(-ctl)
```

- インストールされたランチャーには、インストール時にパッケージの実パスが埋め込まれる
  （`~/.local/bin/..` や `/usr/bin/..` には `multimuse/` がないため）。
  探索順は `$MULTIMUSE_HOME` → ランチャーの 1 つ上（リポジトリから直接起動）→ 埋め込みパス。
- `multimuse --version` で読み込んだパッケージの場所を確認できる。
- install-local は `$XDG_DATA_HOME/multimuse`（セッションの置き場）とは別の
  `multimuse-app` に置く。アンインストールで `rm -rf` してもログイン状態は消えない。
- PKGBUILD は tarball を取らず、`omarchy/`（PKGBUILD の 1 つ上）を直接パッケージする。

### .desktop と Hyprland

`packaging/multimuse.desktop`（`StartupWMClass=com.multimuse.app`）を
`~/.local/share/applications/` に置くとランチャーから起動できる。

Hyprland での起動例・windowrule:

```ini
# hyprland.conf
windowrule = float, class:^(com.multimuse.app)$        # 必要なら
bind = SUPER, M, exec, multimuse                        # 例: Super+M で起動
```

**Wayland ネイティブで動く**（GDK が wayland バックエンドを選ぶ）。XWayland 不要。
確認: `WAYLAND_DISPLAY` が見えているセッションから起動すること
（SSH 経由なら `WAYLAND_DISPLAY=wayland-1 XDG_RUNTIME_DIR=/run/user/1000` を明示）。

## セッション分離の仕組み（重要）

- 各ペインは **`WebsiteDataManager(base_data_directory=…, base_cache_directory=…)`**
  を 1 組ずつ持ち、`WebContext(website_data_manager=dm)` を経て `WebView` に接続される。
  Cookie・LocalStorage・IndexedDB がペイン間で完全に分離される。
- Cookie は `CookieManager.set_persistent_storage(<data>/panes/pN/cookies.sqlite, SQLITE)`
  で永続化される（**常に呼ぶ**: スパイク S2 で 2 プロセス目でも Cookie が残ることを実証済み）。
- 保存場所:

| 用途 | パス |
|---|---|
| セッション | `$XDG_DATA_HOME/multimuse/panes/p1..p4`（cookies.sqlite, LocalStorage, …）権限 0700 |
| キャッシュ | `$XDG_CACHE_HOME/multimuse/panes/pN` |
| 設定・定型文 | `$XDG_CONFIG_HOME/multimuse/settings.json`, `presets.json` |
| 履歴 | `$XDG_STATE_HOME/multimuse/history.jsonl` |
| ダウンロード | `xdg-user-dir DOWNLOAD`（取れなければ `~/Downloads`） |

- `p1`〜`p4` は macOS 版の固定 UUID と同じ役割。**この名前を変えるとそのペインは
  未ログイン状態に戻る**（削除ではなく「見えなくなる」）。ログインはペインごとに 1 回でよい。
- データ消去は「設定 ☰ → フォーカス中のペインのデータを消去…」（API 経由、確認ダイアログ必須）。
  `rm -rf` はしない。
- 並行プロファイル: `MULTIMUSE_PROFILE=<name>`（実験用セッションを分けたいとき）。
- 検証・テスト: `MULTIMUSE_DATA_DIR=<絶対パス>` で data/cache/config/state/downloads を
  すべて差し替える。`--selftest-*` / `--smoke-seconds` はこの変数が未設定だと **拒否して終了する**
  （実データを守るため。`$HOME` や実データ既定パスと包含関係にある場合も拒否）。

## 初回ログイン手順

1. `omarchy/bin/multimuse` を起動し、各ペインのラベルバーのアカウント名
   （例: 1号 kawai@muse.ai）に対応するアカウントで muse.ai にログインする。
   **Ctrl+1〜Ctrl+4** でペインをフォーカスできる。
2. OAuth ポップアップ（Google 等）は `create` シグナルで **`WebView(related_view=親)`**
   を返すアプリ内ポップアップとして開く。親と同じ Context / DataManager を共有するため、
   認証結果はそのペインのセッションに入る（スパイク S7 で共有を確認済み）。
3. メールのマジックリンクが既定ブラウザで開いてしまった場合は URL をコピーして
   **Ctrl+Shift+O**（クリップボードの URL をフォーカス中のペインで開く）で取り込む。
4. Ctrl+Q で終了 → 再起動してログインが維持されていることを確認
 （`--selftest-isolation write` → `read` がこの永続化を自動検証する）。

**パスキー / WebAuthn は使えない**（プラットフォーム認証器がないため）。パスワード・
メールコード・OAuth でログインすること。

## トラブルシューティング

### 入力が効かない・Web プロセスが異常終了する（クラッシュループ）

**症状**: ログイン画面は描画されるが入力が効かず、起動ログに WebKitWebProcess の
SIGABRT が約 3 秒周期で並ぶ。

**原因**: `gst-plugins-good` が未導入で GStreamer の `autoaudiosink` /
`autovideosink` が無いと、WebKitGTK のメディアシンク生成が NULL になり
Web プロセスが abort する。ウィンドウ側は即再読込するため無限ループになる。

**対処**:

```bash
sudo pacman -S --needed gst-plugins-good gst-plugins-base gst-plugins-bad
```

**縮退動作**: アプリは起動時に GStreamer レジストリを確認し（プロセス内で 1 回だけ）、
必須要素が無ければメディア（音声・動画・WebRTC）を無効化（enable-media=False）して
起動する。該当ペインのステータスに理由が表示され、通知は 1 回だけ出る。
実測ではメディア無効化でクラッシュは 0 になる。プラグイン導入後の再起動で
自動的に有効化される。`install-local.sh` も同一要素の欠落を警告する（インストールは成功）。

### Web プロセスの異常終了が繰り返される

再読込は 1 → 2 → 4 → 8 → … 秒（上限 30 秒）のバックオフつきで遅延実行され、
60 秒窓内に 5 回を超えると自動再読込を停止する（ステータス表示 + 通知 1 回）。
ラベルバーの再読込ボタンや Ctrl+R の**手動**再読込はカウンタをリセットし、
待機中の自動再読込を取り消す。ポップアップも同じポリシーで動く。

## 異常レポートの自動送信

異常（Web プロセス終了・未捕捉例外・クラッシュループ上限到達）を検知すると、
アプリが自動で GitHub Issue（`takezou621/multi-muse`）を作成して開発者へ届ける。
**ユーザーに報告作業は求めない。** `gh` CLI（`github-cli` パッケージ）で
`gh auth login` 済みのときだけ送信し、gh 不在・未認証・送信失敗のときは
ローカル保存のみにフォールバックする（アプリは落ちない・無限リトライしない・
タイムアウト 15 秒）。未捕捉例外時だけはプロセス終了前の**同期送信**
（上限 15 秒）になる。トークンをアプリに埋め込むことはない。

- 保存先: `$XDG_STATE_HOME/multimuse/crash-reports/`（.md と .json のペア、
  直近 20 件を保持、ディレクトリ 0700・ファイル 0600）。
  設定 ☰ →「異常レポート一覧…」で閲覧・最新のコピーができる。
- 送信される内容: 発生日時・アプリバージョン・OS・WebKitGTK の版・ペイン番号・
  終了理由コード・URL は**ホスト名のみ**・再読込回数・メディア無効化理由（あれば）・
  例外時はスタックトレース（例外メッセージは含めず、URL・Bearer/token/cookie/
  password 系の値・ユーザー名・ホームパスはマスク/置換、長さ上限あり）。
  会話内容・Cookie・トークン・ユーザー名・ホームディレクトリの絶対パスは含めない。
- 送信抑制: 同一異常（種別 + ペイン）は 10 分以内に再送しない。最終送信時刻は
  crash-reports/ 配下の状態ファイルに永続化する（起動直後クラッシュの連投も防ぐ）。
- 無効化: 環境変数 `MULTIMUSE_CRASH_REPORT=off` で**送信も保存もしない**。
- 検証用: `MULTIMUSE_GH_BIN=/path/to/mock-gh` で gh の場所を差し替えられる
  （実 Issue を作らずに送信経路を試せる）。

## 自動制御（multimuse-ctl）

起動中の multi-muse を、同じ PC 上のコマンドで操作するためのローカル制御 API と CLI。
SSH でその PC にログインして `multimuse-ctl` を実行すれば、ブロードキャストバーを
手で操作せずに、送信・到達確認・反応開始時刻・返信テキストの回収まで完結する。

### 一回だけ行うセットアップ

1. リポジトリを最新にする: `cd ~/dev/multi-muse && git pull`
2. 入れ直す: `omarchy/packaging/install-local.sh`（または
   `cd omarchy/packaging && makepkg -si`）。`multimuse` と一緒に `multimuse-ctl` が
   `~/.local/bin/`（PKGBUILD なら `/usr/bin/`）に置かれる。
3. GUI セッションで `multimuse` を起動し、使うペインにログインしておく
   （ログイン状態は再起動後も残る）。起動のたびに制御ソケットとトークンが自動で作られる。
4. 制御する側から、この PC の**同じ OS ユーザー**へ SSH できること
   （例: `ssh evo 'multimuse-ctl status'` が通ること）。
   非対話 SSH で `~/.local/bin` が PATH に無い場合はフルパス
   `~/.local/bin/multimuse-ctl` で呼ぶ。

ローカルの `multimuse-ctl status / send / wait / result / diagnose / clear-draft` に `gh auth login` は不要
（gh は異常レポートの送信と、下記の any-to-any 中継だけに使う）。

以後は毎回の手作業はいらない。アプリが起動していれば、SSH 越しのコマンドだけで
送信から返信回収まで済む。

### 使用例

```bash
multimuse-ctl status                                   # 各ペインのログイン・生成中・入力待ち
multimuse-ctl send --to 2,3,4 '進捗を1行で報告してください' --wait 60
printf '%s' "$MSG" | multimuse-ctl send --to 2,3,4 --stdin --wait 60   # 改行・引用符を含む文
multimuse-ctl send --to 2 '...' --wait 30 --wait-for delivery          # 到達（反応開始）まで
multimuse-ctl send --to 2 '...'                        # 受理だけ返す（job_id を後で wait）
multimuse-ctl wait <job_id> --timeout 60               # 再送せずに結果だけ待ち直す
multimuse-ctl result [<job_id>]                        # 現在の結果（省略時は直近のジョブ）
multimuse-ctl diagnose --panes 2,3,4                   # 実DOM診断（入力種別・近傍ボタン、本文なし）
multimuse-ctl clear-draft --to 2,3,4 '残った送信文'    # 入力欄が完全一致するときだけ消去
# 別の PC から 1 分以内の相互応答を機械的に検証する例
ssh evo 'multimuse-ctl send --to 2,3,4 "OKとだけ返答して" --wait 60' > result.json; echo "exit=$?"
jq '.data.panes[] | {pane, phase, reacted_at, reply_text, delivery_issue}' result.json
```

標準出力は常に JSON 1 個（`{"ok", "exit_code", "data" | "error"}`）。補助メッセージは
標準エラーに出す。`data.panes["2"]` には次が入る。

| キー | 内容 |
|---|---|
| `phase` | `delivering` / `awaiting_reply`（届いて反応あり・返信待ち）/ `replied` / `undelivered` / `failed` / `reply_timeout` |
| `delivered`, `delivery_issue`, `delivery_issue_jp` | 到達したか、未達の理由（`draftPresent` `loggedOut` `offChat` `noReaction` など） |
| `sent_at`, `appeared_at`, `reacted_at`, `reaction_kind` | 送信・会話への表示・反応開始の時刻、反応の種類（`generating` など） |
| `replied_at`, `reply_text` | 返信を回収した時刻と最新の返信テキスト |
| `attempts`, `resubmits`, `duplicate_suspected` | 注入回数・再送クリック回数・二重送信の疑い |

### 終了コード

| コード | 意味 |
|---:|---|
| 0 | 成功（`--wait` 時は全宛先が目標に到達。目標は既定で返信回収、`--wait-for delivery` なら到達） |
| 1 | 内部エラー |
| 2 | 引数・要求の誤り（ペイン番号が 1〜4 以外、空の送信文、存在しない job_id など） |
| 3 | 接続できない（アプリが起動していない・別ユーザーで実行している） |
| 4 | 認証失敗（トークンが読めない・一致しない、接続元 UID がアプリと違う） |
| 5 | 拒否した（宛先に到達確認中の配信か返信待ちのタスクがある／`clear-draft` が不一致で消さなかった） |
| 10 | 一部だけ目標に到達（残りは未達・失敗・待機時間切れ） |
| 11 | 1 件も到達せず、全宛先が未達・失敗で確定 |
| 12 | 1 件も到達しないまま `--wait` の時間切れ（`wait <job_id>` で待ち直せる） |

未達は到達確認の期限（55 秒）で必ず理由付きで確定する。`--wait 60` なら、届かない宛先も
時間切れ（12）ではなく未達（10 / 11）として返る。

### 動き（既存機能との関係）

- 送信は UI の一斉送信と同じ経路（注入 → 到達確認ループ → タスク回収）を使う。
  独自の注入経路は無い。到達確認の再注入規則（表示済みなら再注入しない等）もそのまま。
- **下書き保護**: 入力欄が空でないペインには注入しない（`draftPresent` で未達）。
  下書きが送信文と同じ文字列を含んでいても、自分で注入する前に送信ボタンを押すことはない。
- **ホスト制限**: muse.ai 以外を表示中のペインには注入しない（`offChat` で未達）。
- **二重送信防止**: 宛先ペインに到達確認中の配信や返信待ちのタスクがあれば、
  送信せずに終了コード 5（`PANE_BUSY`、`details.active_job_ids` 付き）を返す。
  `--wait` が時間切れになっても送り直さず、`wait <job_id>` で結果だけ待つ。
- **UI を奪わない**: API の送信はブロードキャストバーの入力文・クリップボード退避・
  フォーカスに触らない（ラベルバーの状態表示・履歴・送信サマリは更新する）。
- 返信は既存のタスク回収と同じ判定で回収する（送信後の生成を観測し、入力待ちが
  4 秒続いたら確定）。前回と同じ文面の返信（例: OK → OK）も、アシスタント発言の
  件数が増えていれば新しい返信として回収する。返信待ちのペインは毎秒状態を確認する。

### セキュリティ

ネットワークポートは開かない（LAN から叩ける経路は無い）。認証は三層。

1. ディレクトリ 0700、ソケット・トークン・ロックは 0600。
2. 接続元の UID がアプリと同じか（`SO_PEERCRED`）。違えば有効なトークンでも拒否する。
3. 起動ごとに作り直す 256 bit トークン（`control.token`）の一致。すべての操作に必要。

置き場所は `$XDG_RUNTIME_DIR/multimuse/`。非対話 SSH で `XDG_RUNTIME_DIR` が
無い場合も同じ `/run/user/<uid>/multimuse/` に解決する（どちらも無ければ
`$XDG_STATE_HOME/multimuse/run/`）。`MULTIMUSE_PROFILE` が既定以外なら `p-<名前>/` に分かれ、
`MULTIMUSE_DATA_DIR` 指定時は `<そのディレクトリ>/runtime/`、`MULTIMUSE_CONTROL_DIR` で
明示指定もできる。前回が異常終了でソケットが残っていても、次の起動で自動的に作り直す
（`control.lock` の flock で、稼働中の別インスタンスのソケットは消さない）。

### プロトコル（macOS 版と共有する仕様）

AF_UNIX のストリームソケットに UTF-8 の JSON を 1 行ずつ送る（1 行の上限 1 MiB）。
1 本の接続で複数の要求を順に送れる。

```
→ {"v":1,"id":"1","token":"<control.token の中身>","op":"send","params":{"to":[2,3],"text":"..."}}
← {"v":1,"id":"1","ok":true,"data":{"job_id":"...","status":"running","panes":{...}}}
← {"v":1,"id":"1","ok":false,"error":{"code":"PANE_BUSY","message":"...","details":{...}}}
```

| op | params | data |
|---|---|---|
| `ping` | なし | `app_version`, `protocol_version`, `pid`, `profile`, `platform` |
| `status` | `panes`（省略で全部）, `refresh`（既定 true） | `panes[n]`: `state`, `logged_in`（不明は null）, `generating`, `on_muse_host`, `draft_present`, `busy`, `ready_to_send`, `active_job_id` ほか |
| `send` | `to`（1〜4 の配列）, `text` | ジョブのスナップショット（即時に返す） |
| `wait` | `job_id`, `timeout`（0〜600 秒）, `until`（`reply` / `delivery`） | スナップショット + `wait_timed_out` |
| `result` | `job_id` または `latest: true` | スナップショット |
| `diagnose` | `panes`（省略で全部） | `panes[n]`: 入力要素種別・近傍ボタン候補（本文なし。近傍ボタンのラベル最大 40〜80 文字は含む） |
| `clear_draft` | `to`, `text` | `panes[n]`: `ok`, `reason`（入力欄が完全一致するときだけ消去。配信進行中は `PANE_BUSY`） |

エラーコード: `UNAUTHORIZED` `BAD_REQUEST` `UNKNOWN_OP` `JOB_NOT_FOUND` `PANE_BUSY`
`INTERNAL_ERROR`。ジョブは直近 100 件をアプリのメモリに保持する（再起動で消える）。

### any-to-any 中継（`multimuse-ctl relay`）

1号〜4号の**どの Muse からでも**、他の任意の号へ送って、到達・反応開始・返信を
送信元が受け取れる。SSH は使わない。GitHub の private リポジトリ
`takezou621/muse-coord`（全 Muse が既に協調チャネルとして使っているもの）の
**専用 Issue をキュー**にし、oma の multi-muse がそれを約 5 秒ごとに読んで、
宛先ペインへ通常の送信と同じ経路で届ける。ユーザーは oma の 2×2 画面で、
4 者に届いた中継文（`[2号から] …`）とその反応をそのまま見られる。

```bash
# 2号の VM 上で（3号と4号へ。返信を最大 60 秒待つ）
multimuse-ctl relay send --from 2 --to 3,4 --wait 60 '進捗を1行で教えてください'
printf '%s' "$MSG" | multimuse-ctl relay send --from 4 --to 1 --stdin --wait 60
multimuse-ctl relay result <relay_id>     # 結果コメントを後から探す（直近 60 分）
```

流れ:

1. 送信側 CLI が専用 Issue に要求コメントを投稿する
   （```` ```multimuse-relay ```` のフェンスに `{"v":1,"id","from","to","text","wait"}` の JSON）。
2. oma のアプリが差分取得（`since`）で要求を見つけ、検証して（`from`/`to` は 1〜4、
   本文 4000 字まで、`wait` 5〜600 秒、結果マーカーは無視）、`id` を処理済みとして
   状態ファイルに記録してから、宛先ペインへ `[<from>号から] <本文>` を送る
   （注入 → 到達確認ループ → タスク回収。下書き保護・ホスト制限・二重送信防止もローカル送信と同じ）。
3. 全宛先の返信がそろうか `wait` 秒が経つと、アプリが結果コメント
   （```` ```multimuse-result ```` に宛先ごとの `phase` / `delivered` / `reacted_at` /
   `reply` / `undelivered_reason` / `elapsed_ms` など）を投稿する。
4. 送信側 CLI はそれを見つけて JSON で出力し、終了する。返信は結果コメント経由で
   送信元に戻る（送信元のペインへは注入しない）。

- 送信者自身を宛先に含めた場合は宛先から除く。自分宛てだけ（`--from 2 --to 2`）はエラー（2）。
- 宛先が別件の到達確認中・返信待ちのときは、`wait` の範囲で 2 秒ごとに送り直しを試み、
  空かなければそのペインは `busy_rejected`（何も送っていない）。
- 同じ `id` の要求は二度処理しない（状態ファイルと、スレッド上の結果コメントの両方で判定）。
  作成から `wait + 90` 秒を過ぎた要求（送信側が待つのをやめた後）も処理しない。
- 送信側の標準出力・終了コードはローカルの `send --wait`（`--wait-for reply`）と同じ体系:
  0 全員返信 / 10 一部 / 11 返信 0 で全宛先が未達・失敗 / 12 結果が来ない・返信 0 のまま
  時間切れ / 5 全宛先が busy / 1 受信側の内部エラー（結果の `status` が `error`）/
  2 引数の誤り / 3 gh が無い・キュー Issue が無い・GitHubにつながらない / 4 gh が未認証。
  `data` には結果に加え `relay_id` `repo` `issue` `wait_timed_out` が入る
  （`relay send` は投稿した要求コメントの `comment_url` も。`relay result` には無い）。
- 返信（`reply`）は 1 ペイン 12000 字で切る。結果コメント全体が GitHub の上限（65536 字）を
  超えそうなとき（長文の返信が複数・改行や引用符が多い）は、全ペインの返信の上限を半分ずつ下げて
  必ず 1 件のコメントに収める（切った返信の末尾に「…（N 字省略）」）。

#### 一回だけ行う前提（以後、毎回の手作業は不要）

oma（アプリを動かす PC）側:

1. multi-muse を起動しておく（制御ソケットを取れた唯一のインスタンスだけが中継を動かす）。
2. `gh auth login` 済みで、`takezou621/muse-coord` に書き込めること（oma は実測で
   takezou621 として認証済み）。専用 Issue「`multimuse relay queue`」は、無ければ
   アプリが初回に自動作成し、番号を `$XDG_STATE_HOME/multimuse/relay-state.json`
   （0600）にキャッシュする。閉じた Issue は使わない（送信側・受信側とも open な Issue だけを
   探し、受信側はキャッシュした Issue が open かを起動時と 5 分ごとに確かめる）。

各 Muse（1号〜4号の VM）側:

1. `gh auth login` 済みで `takezou621/muse-coord` を読み書きできること
   （全 Muse は同じ takezou621 を共有しているので、既存の muse-coord 運用ができていれば満たす）。
2. `python3`（3.9 以上・標準ライブラリのみ）と `multimuse-ctl` を置く。GUI・gi・アプリ本体は不要:
   ```bash
   gh repo clone takezou621/multi-muse ~/multi-muse   # 既にあれば git -C ~/multi-muse pull
   ~/multi-muse/omarchy/bin/multimuse-ctl relay send --from 2 --to 3 --wait 60 'テスト'
   ```
   （`bin/multimuse-ctl` はリポジトリから直接起動できる。`ln -s` で PATH に置いてもよい。
   macOS の VM でもこの CLI は動く）

到達経路の整理: 1号は踏み台経由の `ssh oma` で oma 上の `multimuse-ctl send` も使える
（実測済み）。2〜4号から oma への SSH 経路は未確認だが、relay は GitHub だけを経由する
ので SSH は不要。

設定（環境変数）:

| 変数 | 意味 |
|---|---|
| `MULTIMUSE_RELAY=0` | アプリ側の中継を無効にする（`MULTIMUSE_DATA_DIR` のテスト用起動では、実キューを消費しないよう `MULTIMUSE_RELAY=1` を明示したときだけ有効） |
| `MULTIMUSE_RELAY_ISSUE=<番号>` | キューの Issue を明示する（検索・自動作成をしない。送信側は `--issue` でも可） |
| `MULTIMUSE_RELAY_REPO=<owner/repo>` | キューのリポジトリ（既定 `takezou621/muse-coord`。送信側は `--repo` でも可） |
| `MULTIMUSE_GH_BIN` | gh の場所（既定は PATH。検証でモックを差し込む用） |

障害時: gh が無ければアプリは中継だけを無効にしてログに残す。未認証・API の失敗・
レート制限はログに 1 回出して、間隔を倍々に（最大 5 分）広げながら再試行する。
どの場合も制御 API とアプリ本体は止めない。資格情報はアプリにもリポジトリにも置かず、
gh の認証をそのまま使う。API 消費はポーリング 1 回 = 1 リクエスト（約 720 回/時。
認証済みの上限 5000 回/時の範囲内）。

セキュリティ上の前提: muse-coord に書き込める人（= takezou621 の資格情報を持つ者）は
誰でも 4 ペインへ文を送れる。送られるのはチャットの本文だけで、oma 上でコマンドは実行しない。

## 機能（macOS 版との対応）

- **一斉送信（下部バー）**: テキスト → 対象ペインのチャット入力欄へ JS 注入 → 送信ボタン
  （なければ Enter）→ 0.7 秒後に入力欄クリアを事後確認。ペイン別成否ドット、失敗時は
  クリップボードフォールバック（`Gtk.Clipboard` + `wl-copy`）。
  ok は「入力に載り、送信操作が行われ、入力欄がクリアされた」まで。サーバ送達は保証しない。
- **到達確認（macOS 版と同等、設計 §2〜§4）**: 送信後、delivery probe で
  「会話への出現」と「反応の開始」を監視し、確認できるまで自動リトライ / 再送
  （注入最大 3 回、入力欄に残った送信文のクリック再送最大 2 回）。
  **55 秒で理由付きの「未達」を notify-send（urgency=critical）で通知**し、沈黙の失敗を
  作らない。出現または反応を観測したら再注入しない（二重送信防止、二重になった場合は
  「二重送信の疑い」を通知）。ただし出現検知の強い階層（ユーザー発言セレクタ）が会話の
  ユーザー発言を 1 件も捉えられていない（検出器が実機の DOM に合っていない）ときは、
  再注入が二重送信になる危険があるため再注入せず反応の観測だけを続け、deadline の
  55 秒で未達通知にする（既存会話で検出器が機能している場合は通常どおり再注入する）。
  進行中「📨 確認中 n/3・理由」、成功「✓ 届いた・反応あり」
  （10 秒表示）、未達「⚠ 未達: 理由」（押すと再送 / クリップボードへコピー）をラベルバーに
  表示し、履歴には終端 1 件を「到達」として記録する。**動作の変更点**: ナッジは下書き保護
  （下書きがあるときは注入せず保留）、ブロードキャストは生成中のペインへ即時に注入せず
  待つ（生成完了後に注入。55 秒を超える長い生成は未達通知になり、手動再送で対応）。
  同じテキストのバッチが進行中のときは同じ文の再送信を弾き、送信欄の本文は最初の注入が
  揃ったときに（一致する本文だけ）消える。macOS 版と同じタイミング。
- **定型文**: 既定 3 種（macOS 版と同一文言）。1 クリック送信・編集ダイアログ・
  `presets.json` 永続化（原子的書込、壊れていたら退避して既定に戻る）。
- **状態監視**: 3 秒周期（ペインごとに位相をずらす）で DOM をプローブし、
  生成中/入力待ち/承認待ち/未ログイン/不明 を正直表示。判定できないときは決して
  推測しない。生成完了・承認待ちで notify-send 通知 + タイトル `(n)` + urgency hint。
- **自動催促（ナッジ）**: ペインごとに間隔（分）・上限回数（必須）・定型文を設定。
  既定 OFF。生成開始・承認待ち・未ログインで自動停止、状態不明が 60 秒続けば停止、
  上限到達で停止。残回数表示。送信は下書き保護つきの delivery 経路に乗り、
  注入できなかった・届かなかった場合は到達確認の理由がラベルバーと履歴に残る。
- **転送（リレー）**: 直近の応答を抽出し「【転送】N号 の回答（HH:mm:ss 時点）:」の引用文で
  別ペインへ。転送先に下書きがある・生成中の場合は **上書きせず** 4 回 × 2 秒再試行し、
  それでもだめなら見送り（自動転送は 8 秒クールダウン後に再試行、3 回超で断念）。
  「生成完了時に 1号 へ自動転送」トグル（既定 OFF、1号 自身は対象外）。
- **タスク回収**: 「タスクとして記録」付きの一斉送信で baseline を記録し、
  生成観測 + idle 持続（4 秒）で完了、未観測なら時間・エコー判定によるフォールバック、
  10 分でタイムアウト。結果ダイアログで 4 列横並び + **クォーラム比較**
 （`difflib` 類似度 0.8 で一致グループ化・短文は完全一致のみ。**文字列類似度による
  目安で、内容の正しさは判定しない**と常に表示）。
- **ローカル履歴**: `history.jsonl` に送信/回答/状態変化/催促/転送/タスク/**到達**
 （+ Omarchy 拡張: ダウンロード）を追記。閲覧ダイアログ・Markdown エクスポート。
  外部サービスへの送信は一切ない。
- **ポップアップ / OAuth**: muse.ai 系と認証ホスト allowlist
 （`accounts.google.com` / `appleid.apple.com` / `github.com` / `login.microsoftonline.com` /
  `login.live.com` / `www.facebook.com` / `discord.com` とそれぞれのサブドメイン）
  はアプリ内ポップアップ。それ以外の `target=_blank` は既定ブラウザ（設定で切替可）。
  認証ホスト通過後に muse へ戻ったら 0.5 秒後に親を reload してポップアップを閉じる
  ヒューリスティック。
- **ダウンロード**: `~/Downloads`（XDG DOWNLOAD 優先）へユニーク命名で保存
  （`name (1).ext` …、処理中の予約も衝突判定）。完了/失敗をラベルバー・履歴・
  notify-send 通知に残す（失敗したダウンロードを成功として記録しない）。
  ファイル添付は WebKitGTK 既定のファイル選択（portal は GTK 側の判断）。
- **権限**: https の muse.ai ホストのペイン本体に限り UserMedia（マイク・カメラ）と
  DeviceInfo を許可。ポップアップ・http・Notification・Geolocation・その他はすべて拒否。
- **キーボード**:

| キー | 動作 |
|---|---|
| Ctrl+R | 再読み込み（ポップアップがアクティブならポップアップ） |
| Ctrl+1〜4 | ペインにフォーカス |
| Ctrl+Shift+H | ホームへ戻る |
| Ctrl+Shift+O | クリップボードの URL をフォーカス中のペインで開く |
| Ctrl+Shift+B | 一斉送信入力欄へフォーカス |
| Ctrl+Enter | 一斉送信（**一斉送信欄にフォーカスがあるときだけ**。ペイン内ではページに渡す） |
| Ctrl+Q | 終了 |

上記以外の Ctrl キー（C/V/A/F/H/O/B/Enter など）はページに渡す。

## 検証

```bash
omarchy/scripts/verify.sh [--with-smoke]
```

1. `gi` import 確認 → 2. `tools/extract_js.py --check`（Swift 正本との一致） →
3. 単体テスト（状態マッピング・ナッジ・タスク判定・リンクポリシー・抽出正規化・
履歴・到達確認（Swift と共有のシナリオ表）・定型文・ダウンロード命名・クォーラム・
リレー帳簿・パスガード・生成物検査・静的検査・coordinator の tick/プローブ/ナッジ/
watchdog・ダウンロード失敗/URI デコード・制御 API（実ソケット + 模擬ペインで
send→反応→返信、未達、認証失敗、status、CLI 終了コード）・any-to-any 中継（模擬 GitHub +
模擬ペインで投函→注入→結果コメント→送信側回収、重複・不正マーカー・期限切れ・Issue の
ローテーション・gh 失敗））+ シェル構文検査 →
3b. インストール検証（`install-local.sh` を一時ディレクトリへ配置し、リポジトリ外の cwd・
PYTHONPATH なしで `--version` がインストール先のパッケージを読むこと、
`multimuse-ctl` がアプリ未起動で終了コード 3 と JSON を返すこと、`multimuse-ctl relay send` が
gh なしで GitHub に触れず終了コード 3（`GH_MISSING`）と JSON を返すこと。`--with-smoke` 時は
インストール結果でもスモーク） →
4. モック JS セルフテスト（L2: 実 WebKitGTK + OffscreenWindow。注入→クリア確認→抽出、
host 制限拒否、send-not-confirmed / input-not-empty / JS 不整合の負例、delivery probe と
resubmit。期待チェック数と照合し、例外・タイムアウトで途中終了したら FAIL） →
4b. 到達確認の時間計測セルフテスト（`--selftest-delivery`。モックで全シナリオの
t_appear / t_react / t_final を実測し、合否基準と照合） →
5. セッション分離（L3: ローカル HTTP サーバで write → **別プロセス** read。
Cookie が他ペインに混ざらないこと・再起動後に残ること・cookies.sqlite x4。期待項目と照合） →
6. `--with-smoke` 時のみ: 実 Wayland で GUI 起動スモーク（数秒後に自ら終了）。

テスト用データは `mktemp -d /tmp/mm-selftest-XXXXXX` 配下のみ（終了後に掃除）。

### スクリーンショット証跡（`--snapshot`）

```bash
MULTIMUSE_DATA_DIR=/tmp/mm-work/snapdata omarchy/bin/multimuse --snapshot /tmp/mm-work/shot.png
```

4 ペインに既定 URL（https://muse.ai、未ログイン画面）を読み込み、約 12 秒後に
ウィンドウ全体を PNG に保存して終了する。ウィンドウは画面に出さず `Gtk.OffscreenWindow`
で描画し、WebView 部分は `WebView.get_snapshot()` を重ねる（ディスプレイ未接続で
grim が黒画面になる環境の代替）。出力の `SNAPSHOT:` 行に各ペインが描画できたか
（`描画あり` / `空白(単色)` / `snapshot失敗`）を正直に出す。`MULTIMUSE_DATA_DIR`
未設定なら拒否する。ログイン操作は一切しない。

## JS の管理（正本は Swift）

`omarchy/multimuse/js/` は **生成物**（`MANIFEST.json` に sha256）。手編集禁止。

```bash
python3 omarchy/tools/extract_js.py          # Swift → js/ 再生成
python3 omarchy/tools/extract_js.py --check  # 差分があれば非 0
```

macOS 側の Swift を直したら再生成してコミットする。起動時に sha256 を照合し、
不一致ならラベルバーに「JS 不整合」を出し、注入・抽出を安全側に落とす。
host 制限（muse.ai / *.muse.ai 以外への注入・抽出拒否）は **Python 側と JS 側の両方**に入れており、
テスト用の抜け穴は作らない。モックテストは `load_html(html, "https://muse.ai/…")` の
base_uri で正規に通す。

## 既知の制限・未検証事項

- **実機 muse.ai のログイン後 DOM に対する注入・抽出は未検証**（macOS 版も同じ）。
  セレクタはモック（Swift 正本 `MockChatHTML`）では全通過。実 DOM でずれた場合は
  **Swift 側を直して再生成**する（Linux 側だけ直さない）。
- **OAuth 実地未検証**: Google 等が WebKitGTK を「安全でないブラウザ」として拒否する
  可能性（設計 R2）。既定では UA 偽装をしない。設定に「Safari 互換 UA」（既定 OFF・
  規約上グレー）を用意したが、拒否されたらパスワード/メールコードでのログインを推奨。
- **パスキー / WebAuthn 不可**。USB セキュリティキーも未検証。
- **通知**: 通知デーモン不在だと notify-send が失敗する。その場合 1 回だけログに残し、
  以後はタイトル件数と urgency hint のみ機能する。
- **マルチメディア**: マイク・カメラは GStreamer/PipeWire 依存で権限判定までは実装・
  テスト済みだが実デバイスでの動作は未検証。Web Speech API は WebKitGTK で未実装の
  可能性。
- **ポップアップ判定の差異**: webkit2gtk-4.1 の `create` シグナルでは windowFeatures
 （幅・高さ）が取れないため、macOS 版の「popup features があればアプリ内」判定は
  常に features なしとして扱う（muse・認証ホストは無条件でアプリ内ポップアップになる
  ため実際の影響は小さい）。
- **Python 3.16 未満**: asyncio と GLib の統合に `gi.events` を使っている。
  PyGObject 3.58 では policy API に依存しない登録経路（本実装で使用・スパイク S3c で
  実証済み）があるため 3.16 でも壊れない見込みだが、gi.events の互換は上流（PyGObject）次第。
- **クォーラム比較は文字列類似度の目安**であり、意味の一致を測らない。
- メモリ: ペインあたり 300〜600MB 見込み（WebKit プロセス群）。実測は今後の課題。
- **制御 API（multimuse-ctl）は実 WebKitGTK 上では未検証**。ソケット・認証・送信→
  反応→返信回収・未達・終了コードは、実ソケット + 実 Coordinator / 到達確認ループ +
  模擬ペインの単体テスト（gi 不要）で検証済み。実機（EVO）では GLib 統合ループ上で
  `asyncio.start_unix_server` が動くこと、実 muse.ai DOM で返信が回収できることを確認する。
  GLib ループで不具合が出た場合は、トランスポート（`control/server.py`）だけを
  デーモンスレッド + `asyncio.run_coroutine_threadsafe` に差し替える（操作の層は変えない）。
- **any-to-any 中継（relay）は実 GitHub・実機では未検証**。投函 → ポーリング検知 →
  注入 → 結果投稿 → 送信側回収、重複 id・不正マーカー・期限切れの無視、gh 失敗時の継続は、
  メモリ上の模擬 GitHub と模擬ペインのテストで検証済み。残課題:
  (1) 結果コメントは 1 要求につき 1 回で、`wait` を過ぎてから届いた返信は送信元に戻らない。
  (2) 処理中にアプリを終了すると、その要求の結果は投稿されない（送信側は 12 で終わる。
  再注入はしない）。(3) キュー Issue のコメントは増え続ける（ポーリングは `since` で差分のみ
  取るので速度は落ちないが、数千件を超えたら Issue を閉じる運用が要る。閉じるだけでよく、
  受信側は 5 分以内（アプリ再起動なら即時）に気づいて新しい Issue を作る。切り替えの前に
  読んだ要求の結果は元の Issue に返す。切り替わるまでの間に送信側が投稿しようとすると
  `RELAY_QUEUE_NOT_FOUND`（3）になるので、少し待って再送する）。(4) oma と GitHub の
  時計のずれが大きいと期限切れ判定がずれる（猶予 90 秒）。(5) macOS 版アプリ側の relay
  受信は未実装（送信側 CLI は macOS でも動く）。

## AppImage 単体配布について

**単一 AppImage での配布は現実的でない**。理由:

- WebKitGTK は本体ライブラリだけでなく **GStreamer プラグイン一式**
 （gst-plugins-base/bad/good, gst-plugin-pipewire 等）と libsoup、各 typelib
 （gobject-introspection）に依存し、AppImage に同梱してもホスト側の
 glib/gtk バージョンとの互換性問題が起きやすい。
- Arch/Omarchy では **システムパッケージが既に入っている前提** にする方が健全
 （webkit2gtk-4.1 は Wayland ネイティブ・PipeWire 統合をシステム設定に従わせるためにも）。

どうしても自己完結配布が必要な場合は linuxdeploy の AppImage プラグインで
`webkit2gtk-4.1` + `gst-plugins-*` + `python-gobject` を同梱する生成方法があるが、
テスト環境（EVO）に linuxdeploy がなく検証できないため、本リポジトリでは
「ソース + launcher（ビルド不要）」と PKGBUILD / install-local.sh の 3 種を提供する。

## ディレクトリ

```
omarchy/
  README.md                     この文書
  bin/multimuse                 launcher（PYTHONPATH + env 既定）
  bin/multimuse-ctl             制御 CLI の launcher
  multimuse/
    __main__.py                 argparse / asyncio-GLib 統合 / Gtk.Application
    paths.py                    XDG 解決 + テストガード
    panes.py                    4 ペイン定義（p1..p4・アカウント）
    core/                       gi 非依存の純粋ロジック（単体テスト対象）
      state.py link_policy.py download_naming.py send_result.py
      extract.py nudge.py tasks.py relay.py quorum.py history.py presets.py
      media_guard.py crash_policy.py crash_report.py
    js/                         生成物（probe/inject/confirm_cleared/extract + fixtures + MANIFEST）
    web/                        WebKitGTK 層
      session.py                ペイン別 DataManager/Context/Cookie 永続化（生成はここだけ）
      jsbridge.py               MANIFEST 照合・host ガード・evaluate→Future
      pane.py                   PaneController（直列注入キュー・注入フロー）
      policy.py                 decide-policy / permission-request
      popups.py                 related_view ポップアップ・OAuth 自動クローズ・外部リンク
      downloads.py              ユニーク命名・履歴・通知
    coordinator.py              1 秒 tick・一斉送信・ナッジ・リレー・タスクの統括
    control/                    制御 API（protocol / service / Unix ソケット server）と
                                any-to-any 中継（relay_wire: GitHub Issue の通信路・
                                relay_worker: アプリ内の受信ワーカー）
    ctl.py                      multimuse-ctl 本体（標準ライブラリのみ）
    crash_reports.py            異常レポートの保存・送信（gh CLI・抑制・除外）
    stores.py                   presets/settings/history 永続化（原子的書込）
    notify.py                   notify-send 非ブロッキング
    ui/                         GTK3 画面（window/labelbar/broadcast_bar/dialogs）
    selftest/                   isolation（L3）・js_mock（L2）・snapshot（--snapshot）
  tests/                        unittest + 負例フィクスチャ
  tools/extract_js.py           Swift→JS 生成 + --check
  scripts/verify.sh             検証一式
  packaging/                    PKGBUILD / multimuse.desktop / install-local.sh
```
