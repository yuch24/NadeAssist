// 仅处理从桌面端显式打开的页面，不操作其他视频标签页。
(() => {
  if (location.hash !== "#nadeassist-break") return;
  function pause() {
    if (document.hidden) {
      for (const item of document.querySelectorAll("video, audio")) {
        if (!item.paused) item.pause();
      }
    }
  }
  document.addEventListener("visibilitychange", pause);
  document.addEventListener("play", pause, true);
})();
