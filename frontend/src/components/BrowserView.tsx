import { useState } from "react";

/** 右侧「浏览器」视图：内嵌网页预览，输入 URL 访问。 */
export function BrowserView() {
  const [url, setUrl] = useState("http://localhost:5173");
  const [target, setTarget] = useState("");

  const go = () => {
    let u = url.trim();
    if (!u) return;
    if (!/^https?:\/\//i.test(u)) u = "http://" + u;
    setTarget(u);
  };

  return (
    <div className="browser">
      <div className="browser-bar">
        <input
          className="browser-input"
          value={url}
          onChange={(e) => setUrl(e.target.value)}
          onKeyDown={(e) => e.key === "Enter" && go()}
          placeholder="输入网址，如 http://localhost:5173"
          spellCheck={false}
        />
        <button className="btn-ghost tiny" onClick={go}>
          访问
        </button>
      </div>
      {target ? (
        <iframe className="browser-frame" src={target} title="网页预览" sandbox="allow-scripts allow-same-origin allow-forms allow-popups" />
      ) : (
        <div className="browser-empty">
          输入一个网址开始浏览。当前工作区的本地页面可用{" "}
          <code>http://localhost:端口</code> 访问。
        </div>
      )}
    </div>
  );
}
