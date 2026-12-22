import { useEffect, useState } from "react";
import { api, Prompt, PromptVersion } from "../api";
import { useSession } from "../session";

export default function Prompts() {
  const canWrite = useSession().can("write");
  const [prompts, setPrompts] = useState<Prompt[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [form, setForm] = useState({ prompt_id: "", name: "", template: "" });
  const [editing, setEditing] = useState<string | null>(null);
  const [editTpl, setEditTpl] = useState("");
  const [versions, setVersions] = useState<Record<string, PromptVersion[]>>({});
  const [showVersions, setShowVersions] = useState<string | null>(null);
  const [err, setErr] = useState("");

  const load = () => api.listPrompts().then(setPrompts).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);

  const create = async () => {
    try {
      await api.createPrompt(form);
      setShowCreate(false);
      setForm({ prompt_id: "", name: "", template: "" });
      load();
    } catch (e: any) { setErr(e.message); }
  };

  const update = async (id: string) => {
    try {
      await api.updatePrompt(id, editTpl);
      setEditing(null);
      load();
    } catch (e: any) { setErr(e.message); }
  };

  const loadVersions = async (id: string) => {
    if (showVersions === id) { setShowVersions(null); return; }
    try {
      const vs = await api.listPromptVersions(id);
      setVersions((prev) => ({ ...prev, [id]: vs }));
      setShowVersions(id);
    } catch (e: any) { setErr(e.message); }
  };

  const promote = async (id: string, version: number) => {
    try {
      await api.promotePrompt(id, version);
      load();
      const vs = await api.listPromptVersions(id);
      setVersions((prev) => ({ ...prev, [id]: vs }));
    } catch (e: any) { setErr(e.message); }
  };

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-xl font-semibold">Prompt registry</h2>
        {canWrite && <button onClick={() => setShowCreate(!showCreate)} className="px-4 py-2 bg-tomato-500 text-white rounded-lg text-sm hover:bg-tomato-600">New prompt</button>}
      </div>
      {err && <p className="text-red-600 mb-4">{err}</p>}

      {showCreate && (
        <div className="bg-white border rounded-lg p-4 mb-4 space-y-3">
          <div className="flex gap-3">
            <input placeholder="Prompt ID" value={form.prompt_id} onChange={(e) => setForm({ ...form, prompt_id: e.target.value })} className="border rounded px-3 py-2 text-sm flex-1" />
            <input placeholder="Name" value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })} className="border rounded px-3 py-2 text-sm flex-1" />
          </div>
          <textarea placeholder="Template (use {{var}} for variables)" value={form.template} onChange={(e) => setForm({ ...form, template: e.target.value })}
            className="border rounded px-3 py-2 text-sm w-full h-24 font-mono" />
          <button onClick={create} className="px-4 py-2 bg-gray-900 text-white rounded text-sm">Create</button>
        </div>
      )}

      <div className="space-y-3">
        {prompts.map((p) => (
          <div key={p.prompt_id} className="bg-white border rounded-lg p-4">
            <div className="flex items-center justify-between mb-2">
              <div>
                <span className="font-medium">{p.name}</span>
                <span className="text-xs text-gray-400 ml-2 font-mono">{p.prompt_id}</span>
                <span className="text-xs bg-green-100 text-green-700 px-2 py-0.5 rounded ml-2">active: v{p.active_version}</span>
                <span className="text-xs bg-gray-100 text-gray-600 px-2 py-0.5 rounded ml-1">latest: v{p.latest_version}</span>
              </div>
              <div className="flex gap-2">
                <button onClick={() => loadVersions(p.prompt_id)} className="text-sm text-gray-500 hover:underline">
                  {showVersions === p.prompt_id ? "Hide versions" : "Versions"}
                </button>
                {canWrite && <button
                  onClick={() => { setEditing(editing === p.prompt_id ? null : p.prompt_id); setEditTpl(p.template); }}
                  className="text-sm text-tomato-600 hover:underline"
                >
                  {editing === p.prompt_id ? "Cancel" : "New version"}
                </button>}
              </div>
            </div>

            {editing === p.prompt_id && (
              <div className="space-y-2 mb-3">
                <textarea value={editTpl} onChange={(e) => setEditTpl(e.target.value)} className="border rounded px-3 py-2 text-sm w-full h-24 font-mono" />
                <button onClick={() => update(p.prompt_id)} className="px-3 py-1 bg-gray-900 text-white rounded text-sm">Save as v{p.latest_version + 1}</button>
              </div>
            )}

            <pre className="text-xs bg-gray-50 p-3 rounded font-mono text-gray-600 whitespace-pre-wrap">{p.template}</pre>

            {showVersions === p.prompt_id && versions[p.prompt_id] && (
              <div className="mt-3 border-t pt-3 space-y-2">
                <p className="text-xs font-medium text-gray-500">Version history</p>
                {versions[p.prompt_id].map((v) => (
                  <div key={v.version} className="text-xs bg-gray-50 p-2 rounded flex items-start gap-3">
                    <div className="flex-1">
                      <span className={`font-medium ${v.version === p.active_version ? "text-green-700" : "text-gray-700"}`}>
                        v{v.version} {v.version === p.active_version && "(active)"}
                      </span>
                      <pre className="font-mono text-gray-500 mt-1 whitespace-pre-wrap">{v.template}</pre>
                    </div>
                    {canWrite && v.version !== p.active_version && (
                      <button onClick={() => promote(p.prompt_id, v.version)} className="px-2 py-1 bg-green-600 text-white rounded text-xs shrink-0">Promote</button>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        ))}
      </div>
    </div>
  );
}
