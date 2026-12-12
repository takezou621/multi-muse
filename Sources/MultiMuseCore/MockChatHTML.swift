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
}
