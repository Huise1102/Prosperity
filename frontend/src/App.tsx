import { useState } from "react";
import { Composer } from "./components/Composer";
import { MessageList } from "./components/MessageList";
import { ModelPicker } from "./components/ModelPicker";
import { Settings } from "./components/Settings";
import { Sidebar } from "./components/Sidebar";
import { effectiveOrigin } from "./config";
import { useChat } from "./hooks/useChat";

export default function App() {
  const chat = useChat();
  const [settingsOpen, setSettingsOpen] = useState(false);
  const [navOpen, setNavOpen] = useState(false);
  const model = chat.models.find((m) => m.id === chat.modelId);

  return (
    <div className="app">
      {navOpen ? <div className="nav-mask" onClick={() => setNavOpen(false)} /> : null}

      <Sidebar
        sessions={chat.sessions}
        currentId={chat.sessionId}
        onNew={() => {
          chat.newSession();
          setNavOpen(false);
        }}
        onOpen={(id) => {
          void chat.openSession(id);
          setNavOpen(false);
        }}
        onDelete={(id) => void chat.removeSession(id)}
        className={navOpen ? "open" : ""}
      />

      <main className="main">
        <header className="topbar">
          <button className="btn-nav" onClick={() => setNavOpen((v) => !v)} title="会话列表">
            ☰
          </button>

          <ModelPicker
            models={chat.models}
            value={chat.modelId}
            onChange={chat.setModelId}
            onRefresh={chat.reloadModels}
            disabled={chat.streaming}
          />

          <div className="topbar-right">
            {model ? <span className="kv">{model.group}</span> : null}
            <button
              className="btn-ghost"
              onClick={() => setSettingsOpen(true)}
              title={`服务器：${effectiveOrigin() || "同源"}`}
            >
              连接
            </button>
            <button className="btn-ghost" onClick={chat.newSession}>
              清空
            </button>
          </div>
        </header>

        {chat.error ? (
          <div className="banner">
            <span>{chat.error}</span>
            <button className="btn-ghost tiny" onClick={chat.dismissError}>
              知道了
            </button>
          </div>
        ) : null}

        <MessageList messages={chat.messages} streaming={chat.streaming} />

        <Composer
          streaming={chat.streaming}
          disabled={!chat.modelId}
          onSend={(text) => void chat.send(text)}
          onStop={chat.stop}
        />
      </main>

      <Settings
        open={settingsOpen}
        onClose={() => setSettingsOpen(false)}
        onSaved={() => void chat.reloadModels()}
      />
    </div>
  );
}
