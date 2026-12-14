// Query before creating a WebGL context. In particular, Telegram drops its
// signed launch fragment when it redirects back after login on Android.
export function compactDevice() {
  return /Android|iPhone|iPad|iPod|Telegram/i.test(navigator.userAgent) ||
    !!window.TelegramWebviewProxy || !!window.Telegram?.WebApp?.initData ||
    new URLSearchParams(location.hash.slice(1)).has('tgWebAppPlatform') ||
    (navigator.maxTouchPoints > 0 && matchMedia('(pointer:coarse)').matches) ||
    (navigator.deviceMemory > 0 && navigator.deviceMemory <= 2);
}

export function pixelRatio(w,h,compact,maximum=2) {
  const ratio=window.devicePixelRatio || 1;
  return compact ? Math.min(ratio,1.25,Math.sqrt(420000/Math.max(1,w*h))) : Math.min(ratio,maximum);
}

// Three keeps render lists and GL resources beyond the lifetime of a canvas.
// Drop them *before* opening the sandbox, not when the browser eventually GC's.
export function releaseRenderer(renderer,scene) {
  if(!renderer)return;
  const disposed=new Set();
  function dispose(obj){
    if(!obj || disposed.has(obj))return;
    disposed.add(obj);
    obj.dispose?.();
  }
  scene?.traverse(obj=>{
    dispose(obj.geometry);
    if(obj.isInstancedMesh)dispose(obj);
    for(const m of Array.isArray(obj.material)?obj.material:[obj.material]){
      dispose(m?.map);
      dispose(m);
    }
    dispose(obj.shadow);
  });
  renderer.dispose();
  const gl=renderer.getContext();
  if(!gl.isContextLost())renderer.forceContextLoss();
}
