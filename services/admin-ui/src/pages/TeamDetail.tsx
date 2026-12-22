import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, Team, ApiKey, Budget } from "../api";
import StatCard from "../components/StatCard";

function formatINR(micro: number): string {
  return "\u20B9" + (micro / 1_000_000).toFixed(2);
}

export default function TeamDetail() {
  const { teamId } = useParams<{ teamId: string }>();
  const [team, setTeam] = useState<Team | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [newKey, setNewKey] = useState<ApiKey | null>(null);
  const [err, setErr] = useState("");

  const load = async () => {
    if (!teamId) return;
    try {
      const [t, b, k] = await Promise.all([api.getTeam(teamId), api.getBudget(teamId), api.listKeys(teamId)]);
      setTeam(t); setBudget(b); setKeys(k);
    } catch (e: any) { setErr(e.message); }
  };
  useEffect(() => { load(); }, [teamId]);

  const issueKey = async () => {
    if (!teamId) return;
    try {
      const k = await api.issueKey(teamId, 60);
      setNewKey(k);
      load();
    } catch (e: any) { setErr(e.message); }
  };

  const revokeKey = async (keyId: string) => {
    if (!teamId) return;
    await api.revokeKey(teamId, keyId);
    load();
  };

  const resetBudget = async () => {
    if (!teamId) return;
    await api.resetBudget(teamId);
    load();
  };

  const toggleStatus = async () => {
    if (!teamId || !team) return;
    await api.updateTeam(teamId, { status: team.status === "active" ? "disabled" : "active" });
    load();
  };

  const updateRoutingPolicy = async (policy: string) => {
    if (!teamId) return;
    await api.updateTeam(teamId, { routing_policy: policy } as any);
    load();
  };

  if (err) return <p className="text-red-600">{err}</p>;
  if (!team || !budget) return <p className="text-gray-400">Loading...</p>;

  const pct = budget.tok_limit > 0 ? Math.min(100, (budget.tok_used / budget.tok_limit) * 100) : 0;

  return (
    <div>
      <div className="flex items-center gap-3 mb-4">
        <h2 className="text-xl font-semibold">{teamId}</h2>
        <span className={`px-2 py-0.5 rounded text-xs font-medium ${team.status === "active" ? "bg-green-100 text-green-700" : "bg-gray-100 text-gray-600"}`}>
          {team.status}
        </span>
        <button onClick={toggleStatus} className="ml-auto px-3 py-1 border rounded text-sm hover:bg-gray-100">
          {team.status === "active" ? "Disable" : "Enable"}
        </button>
      </div>

      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-6">
        <StatCard label="Tokens used" value={budget.tok_used.toLocaleString()} sub={`of ${budget.tok_limit.toLocaleString()}`} />
        <StatCard label="Remaining" value={budget.tok_remaining?.toLocaleString() ?? "unlimited"} />
        <StatCard label="Spend" value={formatINR(budget.inr_used_micro)} sub={`limit ${formatINR(budget.inr_limit_micro)}`} />
        <div className="bg-white rounded-lg shadow-sm border p-5 flex flex-col justify-center">
          <p className="text-sm text-gray-500 mb-2">Budget usage</p>
          <div className="w-full bg-gray-200 rounded-full h-3">
            <div className={`h-3 rounded-full ${pct > 80 ? "bg-red-500" : pct > 50 ? "bg-yellow-500" : "bg-green-500"}`} style={{ width: `${pct}%` }} />
          </div>
          <p className="text-xs text-gray-400 mt-1">{pct.toFixed(1)}%</p>
        </div>
      </div>

      <div className="bg-white rounded-lg shadow-sm border p-5 mb-6">
        <h3 className="text-sm font-medium text-gray-700 mb-3">Routing policy</h3>
        <div className="flex gap-2">
          {["default", "cheapest", "fastest", "quality"].map((p) => (
            <button key={p} onClick={() => updateRoutingPolicy(p)}
              className={`px-4 py-2 rounded-lg text-sm font-medium border transition-colors ${
                team.routing_policy === p
                  ? "bg-tomato-500 text-white border-tomato-500"
                  : "bg-white text-gray-700 border-gray-300 hover:bg-gray-50"
              }`}>
              {p.charAt(0).toUpperCase() + p.slice(1)}
            </button>
          ))}
        </div>
        <p className="text-xs text-gray-400 mt-2">
          {team.routing_policy === "cheapest" && "Prefers lowest-cost providers (Gemini first)"}
          {team.routing_policy === "fastest" && "Prefers lowest-latency providers (Gemini Flash first)"}
          {team.routing_policy === "quality" && "Prefers highest-quality providers (OpenAI first)"}
          {(team.routing_policy === "default" || !team.routing_policy) && "Routes based on model name (default)"}
        </p>
      </div>

      <div className="flex items-center gap-3 mb-3">
        <button onClick={resetBudget} className="px-3 py-1 border rounded text-sm hover:bg-gray-100">Reset budget</button>
      </div>

      <h3 className="text-lg font-medium mb-3 mt-6">API keys</h3>
      <button onClick={issueKey} className="px-4 py-2 bg-tomato-500 text-white rounded-lg text-sm hover:bg-tomato-600 mb-3">Issue new key</button>

      {newKey && (
        <div className="bg-green-50 border border-green-200 rounded-lg p-3 mb-3 text-sm">
          <p className="font-medium text-green-800">New key issued - copy it now, it won't be shown again:</p>
          <code className="block mt-1 bg-white p-2 rounded border text-xs break-all">{newKey.api_key}</code>
        </div>
      )}

      <div className="bg-white rounded-lg shadow-sm border overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-gray-50 text-gray-500 text-xs uppercase">
            <tr>
              <th className="px-4 py-3 text-left">Key ID</th>
              <th className="px-4 py-3 text-right">RPM</th>
              <th className="px-4 py-3 text-left">Status</th>
              <th className="px-4 py-3 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {keys.map((k) => (
              <tr key={k.key_id} className="hover:bg-gray-50">
                <td className="px-4 py-2 font-mono text-xs">{k.key_id}</td>
                <td className="px-4 py-2 text-right">{k.rpm}</td>
                <td className="px-4 py-2">
                  <span className={`px-2 py-0.5 rounded text-xs font-medium ${k.status === "active" ? "bg-green-100 text-green-700" : "bg-red-100 text-red-700"}`}>
                    {k.status}
                  </span>
                </td>
                <td className="px-4 py-2 text-right">
                  {k.status === "active" && (
                    <button onClick={() => revokeKey(k.key_id)} className="text-red-600 hover:underline text-xs">Revoke</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
