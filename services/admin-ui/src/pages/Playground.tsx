import { FormEvent, useRef, useState } from "react";
import { api, type Prompt } from "../api";
import { useSession } from "../session";

interface Message {
  role: "user" | "assistant" | "system";
  content: string;
}

interface CompletionResponse {
  choices?: { message?: { content?: string } }[];
  error?: { message?: string };
}

export default function Playground() {
  const { user } = useSession();
  const [messages, setMessages] = useState<Message[]>([]);
  const [input, setInput] = useState("");
  const [systemPrompt, setSystemPrompt] = useState("");
  const [model, setModel] = useState("auto");
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [prompts, setPrompts] = useState<Prompt[]>([]);
  const [selectedPrompt, setSelectedPrompt] = useState("");
  const [variables, setVariables] = useState<Record<string, string>>({});
  const chatEndRef = useRef<HTMLDivElement>(null);

  useState(() => {
    api.listPrompts().then(setPrompts).catch(() => {});
  });

  const extractVariables = (template: string): string[] => {
    const matches = template.match(/\{\{(\w+)\}\}/g);
    if (!matches) return [];
    return [...new Set(matches.map((m) => m.slice(2, -2)))];
  };

  const handlePromptSelect = async (promptId: string) => {
    setSelectedPrompt(promptId);
    if (!promptId) {
      setSystemPrompt("");
      setVariables({});
      return;
    }
    try {
      const prompt = await api.getPrompt(promptId);
      const vars = extractVariables(prompt.template);
      setVariables(Object.fromEntries(vars.map((v) => [v, ""])));
      setSystemPrompt(prompt.template);
    } catch (e: any) {
      setError(e.message);
    }
  };

  const handleSubmit = async (e: FormEvent) => {
    e.preventDefault();
    if (!input.trim() || loading) return;

    const userMsg: Message = { role: "user", content: input.trim() };
    const newMessages = [...messages, userMsg];
    setMessages(newMessages);
    setInput("");
    setLoading(true);
    setError("");

    const apiMessages: Message[] = [];
    if (systemPrompt.trim()) {
      let sys = systemPrompt;
      for (const [k, v] of Object.entries(variables)) {
        sys = sys.replaceAll(`{{${k}}}`, v);
      }
      apiMessages.push({ role: "system", content: sys });
    }
    apiMessages.push(...newMessages);

    try {
      const res = await fetch("/api/playground/completions", {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({ model, messages: apiMessages }),
      });

      if (!res.ok) {
        const body = await res.json().catch(() => ({}));
        throw new Error(body.error?.message || body.detail || `${res.status}`);
      }

      const data: CompletionResponse = await res.json();
      const content = data.choices?.[0]?.message?.content || "(empty response)";
      setMessages([...newMessages, { role: "assistant", content }]);
    } catch (e: any) {
      setError(e.message);
    } finally {
      setLoading(false);
      setTimeout(() => chatEndRef.current?.scrollIntoView({ behavior: "smooth" }), 100);
    }
  };

  const clearChat = () => {
    setMessages([]);
    setError("");
  };

  return (
    <div className="max-w-4xl mx-auto">
      <div className="flex items-center justify-between mb-4">
        <h1 className="text-2xl font-bold">Prompt Playground</h1>
        <button onClick={clearChat} className="text-sm text-gray-500 hover:text-gray-700">
          Clear chat
        </button>
      </div>

      <div className="grid grid-cols-3 gap-4 mb-4">
        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Model</label>
          <select
            value={model}
            onChange={(e) => setModel(e.target.value)}
            className="w-full border rounded px-3 py-2 text-sm"
          >
            <option value="auto">auto (team policy)</option>
            <option value="gpt-4o">gpt-4o</option>
            <option value="gpt-4o-mini">gpt-4o-mini</option>
            <option value="gemini-1.5-pro">gemini-1.5-pro</option>
            <option value="gemini-1.5-flash">gemini-1.5-flash</option>
          </select>
        </div>

        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Prompt template</label>
          <select
            value={selectedPrompt}
            onChange={(e) => handlePromptSelect(e.target.value)}
            className="w-full border rounded px-3 py-2 text-sm"
          >
            <option value="">None (freeform)</option>
            {prompts.map((p) => (
              <option key={p.prompt_id} value={p.prompt_id}>
                {p.name} (v{p.active_version})
              </option>
            ))}
          </select>
        </div>

        <div>
          <label className="block text-sm font-medium text-gray-700 mb-1">Team</label>
          <p className="text-sm text-gray-500 mt-2">
            {user?.tenant_id ?? "none"}
          </p>
        </div>
      </div>

      {Object.keys(variables).length > 0 && (
        <div className="bg-gray-50 rounded p-3 mb-4">
          <p className="text-xs font-medium text-gray-500 mb-2">Template variables</p>
          <div className="grid grid-cols-2 gap-2">
            {Object.entries(variables).map(([key, val]) => (
              <div key={key}>
                <label className="text-xs text-gray-600">{`{{${key}}}`}</label>
                <input
                  type="text"
                  value={val}
                  onChange={(e) => setVariables({ ...variables, [key]: e.target.value })}
                  className="w-full border rounded px-2 py-1 text-sm mt-0.5"
                  placeholder={key}
                />
              </div>
            ))}
          </div>
        </div>
      )}

      {systemPrompt && !selectedPrompt && (
        <div className="mb-4">
          <label className="block text-sm font-medium text-gray-700 mb-1">System prompt</label>
          <textarea
            value={systemPrompt}
            onChange={(e) => setSystemPrompt(e.target.value)}
            className="w-full border rounded px-3 py-2 text-sm font-mono"
            rows={3}
            placeholder="Optional system message..."
          />
        </div>
      )}

      <div className="bg-white border rounded-lg shadow-sm mb-4" style={{ minHeight: 300, maxHeight: 500, overflowY: "auto" }}>
        <div className="p-4 space-y-4">
          {messages.length === 0 && (
            <p className="text-center text-gray-400 py-12">
              Send a message to start testing your prompts through the Tomato gateway.
            </p>
          )}
          {messages.map((msg, i) => (
            <div
              key={i}
              className={`flex ${msg.role === "user" ? "justify-end" : "justify-start"}`}
            >
              <div
                className={`max-w-[80%] rounded-lg px-4 py-2 text-sm ${
                  msg.role === "user"
                    ? "bg-tomato-500 text-white"
                    : "bg-gray-100 text-gray-800"
                }`}
              >
                <p className="text-xs font-medium mb-1 opacity-70">
                  {msg.role === "user" ? "You" : "Assistant"}
                </p>
                <p className="whitespace-pre-wrap">{msg.content}</p>
              </div>
            </div>
          ))}
          {loading && (
            <div className="flex justify-start">
              <div className="bg-gray-100 rounded-lg px-4 py-2 text-sm text-gray-500 animate-pulse">
                Thinking...
              </div>
            </div>
          )}
          <div ref={chatEndRef} />
        </div>
      </div>

      {error && (
        <p className="mb-2 text-sm text-red-600 bg-red-50 rounded px-3 py-2">{error}</p>
      )}

      <form onSubmit={handleSubmit} className="flex gap-2">
        <input
          type="text"
          value={input}
          onChange={(e) => setInput(e.target.value)}
          className="flex-1 border rounded-lg px-4 py-2"
          placeholder="Type a message..."
          disabled={loading}
        />
        <button
          type="submit"
          disabled={loading || !input.trim()}
          className="bg-tomato-500 text-white px-6 py-2 rounded-lg hover:bg-tomato-600 disabled:opacity-50"
        >
          Send
        </button>
      </form>
    </div>
  );
}
