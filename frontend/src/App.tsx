import { Composer } from "./components/Composer";
import { MessageList } from "./components/MessageList";
import { ModelPicker } from "./components/ModelPicker";
import { Sidebar } from "./components/Sidebar";
import { useChat } from "./hooks/useChat";

export default function App() {
  const chat = useChat();
  const model = chat.models.find((m) => m.id === chat.modelId);

  return (
    <div className="app">
      <Sidebar
        sessions={chat.sessions}
        currentId={chat.sessionId}
        onNew={chat.newSession}
        onOpen={chat.openSession}
        onDelete={chat.removeSession}
      />

      <main className="main">
        <header className="topbar">
          <ModelPicker
            models={chat.models}
            value={chat.modelId}
            onChange={chat.setModelId}
            onRefresh={chat.reloadModels}
            disabled={chat.streaming}
          />
          <div className="topbar-right">
            {model ? <span className="kv">{model.group}</span> : null}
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
    </div>
  );
}
