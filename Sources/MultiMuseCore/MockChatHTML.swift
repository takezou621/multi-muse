import Foundation

/// JS 動作検証（swift test と -MMSelfTestJS の両方）で使うモックチャットページ。
/// 実機 muse.ai の DOM は不明のため、このモックはセレクタ候補・送信フローの
/// 論理を検証するためのもの。
public enum MockChatHTML {
    /// 標準モック: チャット入力(textarea) + 送信ボタン + 停止ボタン(生成中表示) + アシスタント応答。
    /// 送信クリックで __lastSent に記録し、2 秒間「生成中」(停止ボタン表示) になった後、
    /// アシスタント応答を追記して入力待ちに戻る。
    public static let standard: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Chat</title></head>
    <body>
    <div id="chat">
      <div class="message assistant markdown-body" data-role="assistant">モックの最初の応答です。</div>
    </div>
    <div id="composer">
      <textarea id="input" placeholder="メッセージを入力"></textarea>
      <button id="send" aria-label="送信" type="submit">送信</button>
      <button id="stop" aria-label="停止" style="display:none">停止</button>
    </div>
    <script>
    window.__lastSent = null;
    document.getElementById('send').addEventListener('click', function() {
      var t = document.getElementById('input');
      if (!t.value) return;
      window.__lastSent = t.value;
      t.value = '';
      document.getElementById('stop').style.display = '';
      document.getElementById('send').style.display = 'none';
      setTimeout(function() {
        document.getElementById('stop').style.display = 'none';
        document.getElementById('send').style.display = '';
        var m = document.createElement('div');
        m.className = 'message assistant markdown-body';
        m.setAttribute('data-role', 'assistant');
        m.textContent = 'MOCK_REPLY: ' + window.__lastSent + ' についての応答です。';
        document.getElementById('chat').appendChild(m);
      }, 2000);
    });
    </script>
    </body>
    </html>
    """

    /// 未ログイン風モック: パスワード入力 + ログインボタン。loggedOut 判定の検証用。
    public static let loginVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Login</title></head>
    <body>
    <div id="login">
      <h1>ログイン</h1>
      <input type="email" placeholder="メールアドレス">
      <input type="password" placeholder="パスワード">
      <button id="loginBtn">ログイン</button>
    </div>
    </body>
    </html>
    """

    /// 抽出優先度検証用: 高優先度セレクタ（data-role）に一致する応答を文書前方に、
    /// 低優先度セレクタ（class*=message）に一致する要素を文書後方に置く。
    /// さらに文書後方に data-role="assistant" のボタンを置く（ボタンは候補から除外
    /// しないと「優先度セレクタ内の最後」で誤って拾う）。
    public static let priorityVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Priority</title></head>
    <body>
    <div id="chat">
      <div data-role="assistant" class="assistant-bubble">優先度検証: 高優先度セレクタの応答。</div>
    </div>
    <div class="message-list">
      <div class="user-message">あとから追加されたユーザー発言。</div>
    </div>
    <button data-role="assistant" class="assistant-avatar">アシスタント</button>
    <div id="composer">
      <textarea id="input"></textarea>
      <button aria-label="送信">送信</button>
    </div>
    </body>
    </html>
    """

    /// 抽出ラッパー検証用: 緩いセレクタ（class*=assistant）に一致するスレッド
    /// ラッパーの中に、より具体的なセレクタ（.markdown-body）の応答と余分な
    /// 要素を置く。祖先を落とさないとラッパーの全文（タイムスタンプ込み）を
    /// 取ってしまう。
    public static let wrapperVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Wrapper</title></head>
    <body>
    <div class="assistant-thread">
      <div class="markdown-body">WRAPPER_TEST: 応答本文。</div>
      <div class="timestamp">12:34</div>
    </div>
    <div id="composer">
      <textarea id="input"></textarea>
      <button aria-label="送信">送信</button>
    </div>
    </body>
    </html>
    """

    /// 抽出の同居ラベル検証用: アシスタント名ラベル（class*=assistant）と本文
    /// （.markdown-body）が同じメッセージ内にある。ラベルではなく本文を返すこと。
    public static let nestedLabelVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Nested Label</title></head>
    <body>
    <div id="chat">
      <div class="assistant-message"><span class="assistant-name">Muse</span><div class="markdown-body">NESTED_TEST: 本文です。</div></div>
    </div>
    <div id="composer">
      <textarea id="input"></textarea>
      <button aria-label="送信">送信</button>
    </div>
    </body>
    </html>
    """

    /// 抽出の最新優先検証用: 古いメッセージは高優先度セレクタ（data-role）、新しい
    /// メッセージは低めの優先度（class*=assistant + .markdown-body）。最新を返すこと。
    public static let latestMessageVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Latest</title></head>
    <body>
    <div id="chat">
      <div data-role="assistant">LATEST_TEST: 古い応答。</div>
      <div class="user-message">ユーザーの質問。</div>
      <div class="assistant-message"><span class="assistant-name">Muse</span><div class="markdown-body">LATEST_TEST: 新しい応答。</div></div>
    </div>
    <div id="composer">
      <textarea id="input"></textarea>
      <button aria-label="送信">送信</button>
    </div>
    </body>
    </html>
    """

    /// 状態プローブ誤検知トラップ:stop を含む無関係ラベル、承認風でないダイアログ
    /// ボタン、非可視の thinking 標識のいずれも状態判定に影響しないこと（idle になる）。
    public static let stateTrapVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Traps</title></head>
    <body>
    <div class="thinking" style="display:none">考えています…</div>
    <div id="chat"></div>
    <div id="composer">
      <textarea id="input"></textarea>
      <button aria-label="送信">送信</button>
      <button id="trap" aria-label="stopgap の語を含むボタン">stopgap</button>
    </div>
    <div id="modal" role="dialog">
      <h2>お知らせ</h2>
      <button>Continue reading</button>
      <button>Confirmation email sent</button>
      <button>確認コードを入力</button>
      <button>キャンセル</button>
    </div>
    </body>
    </html>
    """

    /// 承認ダイアログの正例: 確定語そのもののボタン + 複合ラベル（語境界一致）を
    /// 持つダイアログ（approvalWaiting）。
    public static let stateApprovalVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Approval</title></head>
    <body>
    <div id="chat"></div>
    <div id="composer">
      <textarea id="input"></textarea>
      <button aria-label="送信">送信</button>
    </div>
    <div id="modal" role="dialog">
      <h2>実行しますか？</h2>
      <button>確認</button>
      <button>Yes, allow access</button>
      <button>キャンセル</button>
    </div>
    </body>
    </html>
    """

    /// 英語の stop ボタン（語境界一致の正例）による generating 判定。
    public static let stateGeneratingVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Generating EN</title></head>
    <body>
    <div id="chat"></div>
    <div id="composer">
      <textarea id="input"></textarea>
      <button aria-label="送信">送信</button>
      <button id="stop" aria-label="Stop">Stop</button>
    </div>
    </body>
    </html>
    """

    /// 到達確認の時間計測用モック（設計 §7.2）。location.search の ?mode= で挙動を替える。
    /// - 共通: 送信の受理で #chat に data-role="user" の発言を描画し、0.8 秒後に
    ///   停止ボタンを 2 秒表示してからアシスタントの返答を追加する。受理数は
    ///   window.__sendCount に記録する。ユーザー発言は standard と違い #chat に描画し、
    ///   返答は assistant 要素の中に送信文を含む（probe のアシスタント除外を検証する）。
    /// - この文字列は extract_js で Swift エスケープ解釈されるため、JS 内に
    ///   バックスラッシュを書かないこと。
    public static let deliveryVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head><meta charset="utf-8"><title>Mock Delivery</title></head>
    <body>
    <div id="chat"></div>
    <div id="composer">
      <textarea id="input" placeholder="メッセージを入力"></textarea>
      <button id="send" aria-label="送信" type="submit">送信</button>
      <button id="stop" aria-label="停止" style="display:none">停止</button>
    </div>
    <div id="modal" role="dialog" style="display:none">
      <h2>実行しますか？</h2>
      <button>確認</button>
      <button>キャンセル</button>
    </div>
    <script>
    (function() {
      var params = new URLSearchParams(location.search);
      var mode = params.get('mode') || 'normal';
      window.__sendCount = 0;
      if (mode === 'approval') {
        document.getElementById('modal').style.display = '';
      }
      if (mode === 'late-composer') {
        document.getElementById('composer').style.display = 'none';
        setTimeout(function() {
          document.getElementById('composer').style.display = '';
        }, 10000);
      }
      var sent = null;
      function renderUser(text) {
        var m = document.createElement('div');
        m.setAttribute('data-role', 'user');
        m.className = 'message user-message';
        m.textContent = text;
        document.getElementById('chat').appendChild(m);
      }
      function generate() {
        setTimeout(function() {
          document.getElementById('stop').style.display = '';
          document.getElementById('send').style.display = 'none';
          setTimeout(function() {
            document.getElementById('stop').style.display = 'none';
            document.getElementById('send').style.display = '';
            var r = document.createElement('div');
            r.setAttribute('data-role', 'assistant');
            r.className = 'message assistant markdown-body';
            r.textContent = 'MOCK_REPLY: ' + sent + ' についての応答です。';
            document.getElementById('chat').appendChild(r);
          }, 2000);
        }, 800);
      }
      function accept(text) {
        window.__sendCount++;
        sent = text;
        document.getElementById('input').value = '';
        if (mode === 'silent') { renderUser(text); return; }
        if (mode === 'no-render') { generate(); return; }
        if (mode === 'late-render') {
          setTimeout(function() { renderUser(text); generate(); }, 6000);
          return;
        }
        renderUser(text);
        generate();
      }
      var firstClickDone = false;
      document.getElementById('send').addEventListener('click', function() {
        if (mode === 'no-submit') { return; }
        if (mode === 'ignore-first-click' && !firstClickDone) { firstClickDone = true; return; }
        var text = document.getElementById('input').value;
        if (!text) { return; }
        if (mode === 'drop-first' && window.__sendCount === 0) {
          window.__sendCount++;
          document.getElementById('input').value = '';
          return;
        }
        accept(text);
      });
    })();
    </script>
    </body>
    </html>
    """

    /// 実 muse.ai コンポーザ再現（2026-12-13/14 実機診断）: 空欄時は送信ボタンが無く
    /// Attach / Dictate だけ。入力状態は信頼できる input イベント（実編集）でのみ
    /// 更新され、送信ボタンは非同期レンダリングで少し遅れて現れる。value の直接
    /// 設定 + 合成 input イベントでは状態が更新されず送信できない。
    /// 長文（80 字以上）または改行を含む入力では textarea が伸び、ツールバー行が
    /// 入力欄の下 72px へ移り、送信ボタン出現も 550ms 遅れる。またページ上部に
    /// 無関係な Send feedback / サイドバー Send ボタンを置き誤クリック防止も検証する。
    /// （extract_js で Swift エスケープ解釈されるため JS 内にバックスラッシュを書かない）
    public static let reactVariant: String = """
    <!doctype html>
    <html lang="ja">
    <head>
    <meta charset="utf-8"><title>Mock React Composer</title>
    <style>
    header, aside { margin-bottom: 12px; }
    #composer { display: flex; align-items: center; gap: 8px; padding: 8px; border: 1px solid #ccc; }
    #composer.multiline { flex-direction: column; align-items: stretch; }
    #composer.multiline #input { height: 140px; }
    #composer.multiline #toolbar { margin-top: 72px; display: flex; justify-content: flex-end; gap: 8px; }
    #toolbar { display: flex; gap: 8px; }
    </style>
    </head>
    <body>
    <header><button id="feedback" type="button" aria-label="Send feedback">Send feedback</button></header>
    <aside><button id="sidebar-send" type="button" aria-label="Send">Send</button></aside>
    <div id="chat"></div>
    <div id="composer">
      <div id="input-wrap"><textarea id="input" aria-label="Message" placeholder="Message"></textarea></div>
      <div id="toolbar">
        <button id="attach" type="button" aria-label="Attach file">Attach</button>
        <button id="dictate" type="button" aria-label="Dictate a message">Dictate</button>
        <button id="send" type="button" aria-label="Send message" style="display:none">Send</button>
      </div>
    </div>
    <script>
    (function() {
      window.__sendCount = 0;
      window.__wrongClick = '';
      var state = '';
      var timer = null;
      var input = document.getElementById('input');
      var composer = document.getElementById('composer');
      ['feedback', 'sidebar-send', 'attach', 'dictate'].forEach(function(id) {
        document.getElementById(id).addEventListener('click', function() {
          window.__wrongClick = id;
        });
      });
      input.addEventListener('input', function(e) {
        if (!e.isTrusted) { return; }
        state = input.value;
        var isLong = state.length >= 80 || state.indexOf(String.fromCharCode(10)) !== -1;
        composer.className = isLong ? 'multiline' : '';
        if (timer) { clearTimeout(timer); }
        timer = setTimeout(function() {
          document.getElementById('send').style.display = state ? '' : 'none';
          document.getElementById('dictate').style.display = state ? 'none' : '';
        }, isLong ? 550 : 50);
      });
      document.getElementById('send').addEventListener('click', function() {
        if (!state) { return; }
        window.__sendCount++;
        window.__lastSent = state;
        var m = document.createElement('div');
        m.setAttribute('data-role', 'user');
        m.className = 'message user-message';
        m.textContent = state;
        document.getElementById('chat').appendChild(m);
        state = '';
        input.value = '';
        composer.className = '';
        document.getElementById('send').style.display = 'none';
        document.getElementById('dictate').style.display = '';
      });
    })();
    </script>
    </body>
    </html>
    """
}
