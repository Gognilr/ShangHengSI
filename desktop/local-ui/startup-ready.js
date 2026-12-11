// 主界面挂载后才交还显示权。兼容已部署的共享前端。
if (location.protocol === 'https:') {
  window.addEventListener('DOMContentLoaded', () => {
    const observer = new MutationObserver(reveal);
    function reveal() {
      if (!document.querySelector('#app > *') || !window.__TAURI_INTERNALS__?.invoke) return;
      observer.disconnect();
      window.__TAURI_INTERNALS__.invoke('desktop_frontend_ready').catch(() => {});
    }
    observer.observe(document.body, { childList: true, subtree: true });
    reveal();
  }, { once: true });
}
