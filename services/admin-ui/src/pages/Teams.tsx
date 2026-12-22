import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, PLATFORM, Team, teamLabel } from "../api";
import { useSession } from "../session";

function formatINR(micro: number): string {
  return "\u20B9" + (micro / 1_000_000).toFixed(2);
}

export default function Teams() {
  const { user } = useSession();
  const isAdmin = !!user?.is_admin && user.tenant_id === PLATFORM;
  const [teams, setTeams] = useState<Team[]>([]);
  const [err, setErr] = useState("");
  const [showCreate, setShowCreate] = useState(false);
  const [form, setForm] = useState({ name: "", tok_limit: 1000000, inr_limit_micro: 500000000 });

  const load = () => api.listTeams().then(setTeams).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);

  const create = async () => {
    try {
      await api.createTeam(form);
      setShowCreate(false);
      setForm({ name: "", tok_limit: 1000000, inr_limit_micro: 500000000 });
      load();
    } catch (e: any) { setErr(e.message); }
  };

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-xl font-semibold">Teams</h2>
        {isAdmin && (
          <button onClick={() => setShowCreate(!showCreate)} className="px-4 py-2 bg-tomato-500 text-white rounded-lg text-sm hover:bg-tomato-600">
            New team
          </button>
        )}
      </div>
      {err && <p className="text-red-600 mb-4">{err}</p>}

      {!isAdmin && teams.length === 0 && !err && (
        <p className="text-gray-600 mb-4">{user?.tenants.length ? "Choose a team in the menu at the top left." : "You have no teams yet. Ask an admin or a team owner to add you."}</p>
      )}

      {showCreate && (
        <div className="bg-white border rounded-lg p-4 mb-4 space-y-3">
          <input placeholder="Name (optional)" maxLength={64} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })}
            className="border rounded px-3 py-2 text-sm w-full" />
          <div className="flex gap-3">
            <input type="number" placeholder="Token limit" value={form.tok_limit} onChange={(e) => setForm({ ...form, tok_limit: +e.target.value })}
              className="border rounded px-3 py-2 text-sm flex-1" />
            <input type="number" placeholder="INR limit (micro)" value={form.inr_limit_micro} onChange={(e) => setForm({ ...form, inr_limit_micro: +e.target.value })}
              className="border rounded px-3 py-2 text-sm flex-1" />
          </div>
          <button onClick={create} className="px-4 py-2 bg-gray-900 text-white rounded text-sm">Create</button>
        </div>
      )}

      <div className="bg-white rounded-lg shadow-sm border overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-gray-50 text-gray-500 text-xs uppercase">
            <tr>
              <th className="px-4 py-3 text-left">Team</th>
              <th className="px-4 py-3 text-left">Status</th>
              <th className="px-4 py-3 text-right">Tokens used</th>
              <th className="px-4 py-3 text-right">Token limit</th>
              <th className="px-4 py-3 text-right">Spend</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {teams.map((t) => (
              <tr key={t.tenant_id} className="hover:bg-gray-50">
                <td className="px-4 py-2">
                  <Link to={`/teams/${t.tenant_id}`} className="text-tomato-600 hover:underline font-medium">{teamLabel(t.tenant_id, t.name)}</Link>
                </td>
                <td className="px-4 py-2">
                  <span className={`px-2 py-0.5 rounded text-xs font-medium ${t.status === "active" ? "bg-green-100 text-green-700" : "bg-gray-100 text-gray-600"}`}>
                    {t.status}
                  </span>
                </td>
                <td className="px-4 py-2 text-right font-mono">{t.tok_used.toLocaleString()}</td>
                <td className="px-4 py-2 text-right font-mono">{t.tok_limit.toLocaleString()}</td>
                <td className="px-4 py-2 text-right">{formatINR(t.inr_used_micro)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
