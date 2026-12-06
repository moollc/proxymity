(() => {
  'use strict';
  // This is injected at document creation. Native frame handlers remain the authority.
  if (window !== window.top) return;
  const webkit = window.webkit || (window.webkit = {});
  const handlers = webkit.messageHandlers || (webkit.messageHandlers = {});
  handlers.proxy = { postMessage(message) { window.chrome.webview.postMessage(message); } };
  window.chrome.webview.addEventListener('message', event => {
    if (typeof window.receiveBridge === 'function') window.receiveBridge(event.data);
  });
})();
