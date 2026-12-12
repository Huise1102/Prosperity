/** 服务器地址：桌面壳/浏览器走同源（空），手机 App 里填 PC 的局域网地址 */

const KEY = "harness.serverUrl";

export function getServerUrl(): string {
  try {
    return (localStorage.getItem(KEY) || "").replace(/\/+$/, "");
  } catch {
    return "";
  }
}

export function setServerUrl(url: string): void {
  const value = url.trim().replace(/\/+$/, "");
  try {
    if (value) localStorage.setItem(KEY, value);
    else localStorage.removeItem(KEY);
  } catch {
    /* 隐私模式下忽略 */
  }
}

/** 是否运行在 Capacitor（Android/iOS）壳里 */
export function isNativeShell(): boolean {
  const cap = (window as unknown as { Capacitor?: { isNativePlatform?: () => boolean } }).Capacitor;
  return Boolean(cap?.isNativePlatform?.());
}

/** 任意环境都可用的"当前生效地址" */
export function effectiveOrigin(): string {
  const custom = getServerUrl();
  if (custom) return custom;
  return typeof location !== "undefined" ? location.origin : "";
}
