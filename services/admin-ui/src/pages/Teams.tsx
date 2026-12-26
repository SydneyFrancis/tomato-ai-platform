import { useEffect, useState } from "react";
import { Link } from "react-router-dom";
import { api, formatINR, Team, teamLabel } from "../api";
import { DARK_BUTTON, ErrorText, FORM_CARD, INPUT, Pill, PRIMARY_BUTTON, TABLE_CARD, TABLE_HEAD, useAction } from "../components/ui";
import { useSession } from "../session";

const NEW_TEAM = { name: "", tok_limit: 1000000, inr_limit_micro: 500000000 };

export default function Teams() {
  const { user, platformAdmin } = useSession();
  const [teams, setTeams] = useState<Team[]>([]);
  const { err, run } = useAction();
  const [showCreate, setShowCreate] = useState(false);
  const [form, setForm] = useState(NEW_TEAM);

  const load = async () => setTeams(await api.listTeams());
  useEffect(() => { run(load); }, []);

  const create = () => run(async () => {
    await api.createTeam(form);
    setShowCreate(false);
    setForm(NEW_TEAM);
    await load();
  });

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-xl font-semibold">Teams</h2>
        {platformAdmin && (
          <button onClick={() => setShowCreate(!showCreate)} className={PRIMARY_BUTTON}>
            New team
          </button>
        )}
      </div>
      <ErrorText>{err}</ErrorText>

      {!platformAdmin && teams.length === 0 && !err && (
        <p className="text-gray-600 mb-4">{user?.tenants.length ? "Choose a team in the menu at the top left." : "You have no teams yet. Ask an admin or a team owner to add you."}</p>
      )}

      {showCreate && (
        <div className={FORM_CARD}>
          <input placeholder="Name (optional)" maxLength={64} value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })}
            className={`${INPUT} w-full`} />
          <div className="flex gap-3">
            <input type="number" placeholder="Token limit" value={form.tok_limit} onChange={(e) => setForm({ ...form, tok_limit: +e.target.value })}
              className={`${INPUT} flex-1`} />
            <input type="number" placeholder="INR limit (micro)" value={form.inr_limit_micro} onChange={(e) => setForm({ ...form, inr_limit_micro: +e.target.value })}
              className={`${INPUT} flex-1`} />
          </div>
          <button onClick={create} className={DARK_BUTTON}>Create</button>
        </div>
      )}

      <div className={TABLE_CARD}>
        <table className="w-full text-sm">
          <thead className={TABLE_HEAD}>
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
                  <Pill tone={t.status === "active" ? "green" : "gray"}>{t.status}</Pill>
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
