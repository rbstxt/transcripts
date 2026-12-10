"use strict";
(function () {
  const status = document.getElementById("status");
  const box = document.getElementById("ts");
  const say = (m) => { status.textContent = m; };
  let sending = false;

  async function onToken(token) {
    if (sending) return;
    sending = true;
    say("確認できました。開いています…");
    try {
      const r = await fetch("/auth", {
        method: "POST", credentials: "same-origin",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ token }),
      });
      if (r.ok) { location.reload(); return; }
      const j = await r.json().catch(() => ({}));
      say(j.error || "確認に失敗しました。再読み込みしてください。");
    } catch {
      say("通信に失敗しました。再読み込みしてください。");
    }
    sending = false;
    if (window.turnstile) window.turnstile.reset();
  }

  window.tvTurnstileReady = function () {
    say("");
    window.turnstile.render(box, {
      sitekey: box.dataset.sitekey,
      action: "enter",
      theme: "auto",
      callback: onToken,
      "error-callback": () => { say("確認に失敗しました。時間をおいて再読み込みしてください。"); },
      "expired-callback": () => { window.turnstile.reset(); },
    });
  };
  setTimeout(() => { if (!window.turnstile) say("確認用スクリプトを読み込めませんでした。広告ブロッカーなどを確認してください。"); }, 10000);
})();
