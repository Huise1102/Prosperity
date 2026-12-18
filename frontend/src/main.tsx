import { StrictMode } from "react";
import { createRoot } from "react-dom/client";
import App from "./App";
import { initPrefs } from "./settings";
import "./styles.css";

// 首帧之前落主题与字号，避免深色→浅色的闪一下
initPrefs();

createRoot(document.getElementById("root") as HTMLElement).render(
  <StrictMode>
    <App />
  </StrictMode>,
);
