self.addEventListener("install", () => {
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.map((key) => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

// 個人データを含むページ・書き込み系・API はキャッシュしない。
// ナビゲーション要求だけを扱い、ネットワーク失敗時は再起動を案内する。
const OFFLINE_HTML = `<!doctype html>
<html lang="ja">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>接続できません - RyotaOS</title>
<style>
body { margin: 0; padding: 32px 20px; background: #0f141b; color: #e6edf3; font-family: -apple-system, sans-serif; line-height: 1.6; }
main { max-width: 640px; margin: 0 auto; }
h1 { font-size: 1.4rem; }
p { color: #b6c2ce; }
code { background: #1e2834; padding: 2px 6px; border-radius: 4px; }
a { color: #4cc2ff; }
</style>
</head>
<body>
<main>
<h1>RyotaOS に接続できません</h1>
<p>ローカル GUI サーバーが停止しているか、応答していません。サーバーを起動してから再読み込みしてください。</p>
<p>起動コマンド例:</p>
<p><code>.venv/bin/python -m ryotaos gui --host 127.0.0.1 --port 8765</code></p>
<p>書き込み機能を使う場合は <code>--enable-domain-write</code> を付けて起動してください。</p>
<p><a href="/">再読み込み</a></p>
</main>
</body>
</html>
`;

function offlineResponse() {
  return new Response(OFFLINE_HTML, {
    status: 503,
    headers: {
      "Content-Type": "text/html; charset=utf-8",
      "Cache-Control": "no-store",
      "Content-Security-Policy": "default-src 'none'; style-src 'unsafe-inline'",
      "X-Content-Type-Options": "nosniff",
    },
  });
}

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET") {
    return;
  }
  const url = new URL(event.request.url);
  if (url.origin !== self.location.origin) {
    return;
  }
  if (event.request.mode !== "navigate") {
    return;
  }
  event.respondWith(
    fetch(event.request).catch(() => offlineResponse())
  );
});
