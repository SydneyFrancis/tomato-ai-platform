import { useEffect, useState } from "react";
import { useParams } from "react-router-dom";
import { api, formatINR, Team, ApiKey, Budget, teamLabel } from "../api";
import Members from "../components/Members";
import StatCard from "../components/StatCard";
import { capitalize, ErrorText, Pill, PRIMARY_BUTTON, TABLE_CARD, TABLE_HEAD, useAction } from "../components/ui";
import { useSession } from "../session";

const NEW_KEY_RPM = 60;
/** Policy name and what it does. */
const ROUTING_POLICIES = {
  default: "Routes based on model name (default)",
  cheapest: "Prefers lowest-cost providers (self-hosted first)",
  fastest: "Prefers lowest-latency providers (Groq first)",
  quality: "Prefers highest-quality providers (OpenAI first)",
};
const BUDGET_POLICIES = {
  soft: "Caps max_tokens to remaining budget (responses may be shorter near budget limit)",
  hard: "Rejects requests when max_tokens exceeds remaining budget (prevents truncated answers)",
};

export default function TeamDetail() {
  const tenantId = Number(useParams<{ tenantId: string }>().tenantId);
  const { user, can } = useSession();
  const canWrite = can("write", tenantId);
  const canDelete = can("delete", tenantId);
  const [team, setTeam] = useState<Team | null>(null);
  const [budget, setBudget] = useState<Budget | null>(null);
  const [keys, setKeys] = useState<ApiKey[]>([]);
  const [newKey, setNewKey] = useState<ApiKey | null>(null);
  const { err, run } = useAction();

  const load = async () => {
    const [t, b, k] = await Promise.all([api.getTeam(tenantId), api.getBudget(tenantId), api.listKeys(tenantId)]);
    setTeam(t); setBudget(b); setKeys(k);
  };
  useEffect(() => { run(load); }, [tenantId]);

  const change = (action: () => Promise<unknown>) => run(async () => { await action(); await load(); });
  const issueKey = () => change(async () => setNewKey(await api.issueKey(tenantId, NEW_KEY_RPM)));
  const revokeKey = (keyId: string) => change(() => api.revokeKey(tenantId, keyId));
  const resetBudget = () => change(() => api.resetBudget(tenantId));
  const update = (data: Partial<Team>) => change(() => api.updateTeam(tenantId, data));
  const active = team?.status === "active";

  if (!team || !budget) return err ? <ErrorText>{err}</ErrorText> : <p className="text-gray-400">Loading...</p>;

  const pct = budget.tok_limit > 0 ? Math.min(100, (budget.tok_used / budget.tok_limit) * 100) : 0;

  return (
    <div>
      <ErrorText>{err}</ErrorText>
      <div className="flex items-center gap-3 mb-4">
        <h2 className="text-xl font-semibold">{teamLabel(tenantId, team.name)}</h2>
        <Pill tone={active ? "green" : "gray"}>{team.status}</Pill>
        {canDelete && (
          <button onClick={() => update({ status: active ? "disabled" : "active" })} className="ml-auto px-3 py-1 border rounded text-sm hover:bg-gray-100">
            {active ? "Disable" : "Enable"}
          </button>
        )}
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

      <PolicyCard title="Routing policy" options={ROUTING_POLICIES} selected={team.routing_policy || "default"} disabled={!canWrite}
        onSelect={(routing_policy) => update({ routing_policy })} />
      <PolicyCard title="Budget policy" options={BUDGET_POLICIES} selected={team.budget_policy || "soft"} disabled={!canWrite}
        onSelect={(budget_policy) => update({ budget_policy })} />

      {user?.is_admin && (
        <button onClick={resetBudget} className="px-3 py-1 mb-3 border rounded text-sm hover:bg-gray-100">Reset budget</button>
      )}

      <h3 className="text-lg font-medium mb-3 mt-6">API keys</h3>
      {canWrite && (
        <button onClick={issueKey} className={`${PRIMARY_BUTTON} mb-3`}>Issue new key</button>
      )}

      {newKey && (
        <div className="bg-green-50 border border-green-200 rounded-lg p-3 mb-3 text-sm">
          <p className="font-medium text-green-800">New key issued - copy it now, it won't be shown again:</p>
          <code className="block mt-1 bg-white p-2 rounded border text-xs break-all">{newKey.api_key}</code>
        </div>
      )}

      <div className={TABLE_CARD}>
        <table className="w-full text-sm">
          <thead className={TABLE_HEAD}>
            <tr>
              <th className="px-4 py-3 text-left">Key ID</th>
              <th className="px-4 py-3 text-right">RPM</th>
              <th className="px-4 py-3 text-left">Created by</th>
              <th className="px-4 py-3 text-left">Status</th>
              <th className="px-4 py-3 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {keys.map((k) => (
              <tr key={k.key_id} className="hover:bg-gray-50">
                <td className="px-4 py-2 font-mono text-xs">{k.key_id}</td>
                <td className="px-4 py-2 text-right">{k.rpm || "unlimited"}</td>
                <td className="px-4 py-2">{k.created_by || "-"}</td>
                <td className="px-4 py-2">
                  <Pill tone={k.status === "active" ? "green" : "red"}>{k.status}</Pill>
                </td>
                <td className="px-4 py-2 text-right">
                  {canDelete && k.status === "active" && (
                    <button onClick={() => revokeKey(k.key_id)} className="text-red-600 hover:underline text-xs">Revoke</button>
                  )}
                </td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>

      <Members tenantId={tenantId} />
    </div>
  );
}

interface PolicyCardProps {
  title: string;
  options: Record<string, string>;
  selected: string;
  disabled: boolean;
  onSelect: (policy: string) => void;
}

function PolicyCard({ title, options, selected, disabled, onSelect }: PolicyCardProps) {
  return (
    <div className="bg-white rounded-lg shadow-sm border p-5 mb-6">
      <h3 className="text-sm font-medium text-gray-700 mb-3">{title}</h3>
      <div className="flex gap-2">
        {Object.keys(options).map((p) => (
          <button key={p} disabled={disabled} onClick={() => onSelect(p)}
            className={`px-4 py-2 rounded-lg text-sm font-medium border transition-colors disabled:cursor-not-allowed ${
              selected === p ? "bg-tomato-500 text-white border-tomato-500" : "bg-white text-gray-700 border-gray-300 hover:bg-gray-50"
            }`}>
            {capitalize(p)}
          </button>
        ))}
      </div>
      <p className="text-xs text-gray-400 mt-2">{options[selected]}</p>
    </div>
  );
}
