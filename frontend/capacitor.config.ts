import type { CapacitorConfig } from "@capacitor/cli";

/**
 * 手机端是「薄客户端」：把同一份前端打进 WebView，连电脑上跑的 harness。
 * 服务器地址在 App 内「连接」里填（如 http://192.168.1.20:8000）。
 *
 * cleartext / allowMixedContent 必须开：局域网是明文 HTTP，
 * 而 WebView 默认只允许 https，不开会直接请求失败。
 */
const config: CapacitorConfig = {
  appId: "com.prosperity.harness",
  appName: "Prosperity",
  webDir: "dist",
  server: {
    androidScheme: "http",
    cleartext: true,
  },
  android: {
    allowMixedContent: true,
    backgroundColor: "#0b0d12",
  },
};

export default config;
