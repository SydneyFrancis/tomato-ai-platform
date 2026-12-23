import { useEffect, useState } from "react";
import { api, PLATFORM, Role, Roles, Team, teamLabel, User } from "../api";
import OneTimeLink from "../components/OneTimeLink";
import RoleSelect from "../components/RoleSelect";

const STATUS_STYLE: Record<User["status"], string> = {
  active: "bg-green-100 text-green-700",
  invited: "bg-yellow-100 text-yellow-800",
  disabled: "bg-gray-100 text-gray-600",
};

interface Draft {
  user_id?: string;
  email: string;
  is_admin: boolean;
  roles: Roles;
}

export default function Users() {
  const [users, setUsers] = useState<User[]>([]);
  const [teams, setTeams] = useState<Team[]>([]);
  const [draft, setDraft] = useState<Draft | null>(null);
  const [link, setLink] = useState<{ email: string; url: string } | null>(null);
  const [err, setErr] = useState("");

  const names = Object.fromEntries(teams.map((t) => [t.tenant_id, t.name]));
  const load = async () => {
    const [u, t] = await Promise.all([api.listUsers(), api.listTeams()]);
    setUsers(u);
    setTeams(t);
  };
  const run = async (action: () => Promise<void>) => {
    setErr("");
    try { await action(); await load(); } catch (e: any) { setErr(e.message); }
  };
  useEffect(() => { run(async () => {}); }, []);

  const save = (d: Draft) => run(async () => {
    const access = { is_admin: d.is_admin, roles: d.roles };
    if (d.user_id) {
      await api.updateUser(d.user_id, access);
    } else {
      const invited = await api.inviteUser({ email: d.email, ...access });
      setLink({ email: invited.user.email, url: invited.link });
    }
    setDraft(null);
  });

  const createLink = (u: User) => run(async () => setLink({ email: u.email, url: (await api.newLink(u.user_id)).link }));

  const toggle = (u: User) => run(async () => {
    if (u.status === "disabled") {
      await api.updateUser(u.user_id, { status: "active" });
      return;
    }
    const keys = await api.keysCreatedBy(u.user_id);
    const note = keys.length
      ? `\n\nThese API keys they created will keep working until you revoke them:\n${keys.map((k) => `${teamLabel(k.tenant_id)}: ${k.key_id}`).join("\n")}`
      : "";
    if (window.confirm(`Disable ${u.email}? They are signed out at once.${note}`)) {
      await api.updateUser(u.user_id, { status: "disabled" });
    }
  });

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-xl font-semibold">Users</h2>
        <button onClick={() => setDraft({ email: "", is_admin: false, roles: {} })}
          className="px-4 py-2 bg-tomato-600 text-white rounded-lg text-sm hover:bg-tomato-700">Invite user</button>
      </div>
      {err && <p role="alert" className="text-red-700 mb-4">{err}</p>}
      {link && <OneTimeLink {...link} onClose={() => setLink(null)} />}
      {draft && <AccessForm key={draft.user_id ?? "new"} draft={draft} teams={teams} onSave={save} onCancel={() => setDraft(null)} />}

      <div className="bg-white rounded-lg shadow-sm border overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-gray-50 text-gray-500 text-xs uppercase">
            <tr>
              <th className="px-4 py-3 text-left">Email</th>
              <th className="px-4 py-3 text-left">Access</th>
              <th className="px-4 py-3 text-left">Status</th>
              <th className="px-4 py-3 text-right">Actions</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {users.map((u) => (
              <tr key={u.user_id} className="hover:bg-gray-50">
                <td className="px-4 py-2 font-medium">{u.email}</td>
                <td className="px-4 py-2 text-gray-700">
                  {u.is_root ? "Root: server owner, cannot be changed" : u.is_admin ? "Admin" : Object.entries(u.roles).map(([t, r]) => `${teamLabel(Number(t), names[t])}: ${r}`).join(", ") || "None"}
                </td>
                <td className="px-4 py-2">
                  <span className={`px-2 py-0.5 rounded text-xs font-medium ${STATUS_STYLE[u.status]}`}>{u.status}</span>
                </td>
                <td className="px-4 py-2 text-right space-x-3 whitespace-nowrap text-xs">
                  {!u.is_root && (
                    <>
                      <button onClick={() => setDraft({ user_id: u.user_id, email: u.email, is_admin: u.is_admin, roles: u.roles })} className="text-gray-700 hover:underline">Edit access</button>
                      {u.status !== "disabled" && <button onClick={() => createLink(u)} className="text-gray-700 hover:underline">Password link</button>}
                      <button onClick={() => toggle(u)} className="text-red-700 hover:underline">{u.status === "disabled" ? "Enable" : "Disable"}</button>
                    </>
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

interface FormProps {
  draft: Draft;
  teams: Team[];
  onSave: (draft: Draft) => void;
  onCancel: () => void;
}

function AccessForm({ draft, teams, onSave, onCancel }: FormProps) {
  const [form, setForm] = useState(draft);
  const setRole = (tenantId: number, role: Role | "") => {
    const { [tenantId]: _, ...rest } = form.roles;
    setForm({ ...form, roles: role ? { ...rest, [tenantId]: role } : rest });
  };

  return (
    <form onSubmit={(e) => { e.preventDefault(); onSave(form); }} className="bg-white border rounded-lg p-4 mb-4 space-y-3 text-sm">
      <h3 className="font-medium">{form.user_id ? `Access for ${form.email}` : "Invite user"}</h3>
      {!form.user_id && (
        <label className="block text-gray-700">Email
          <input type="email" required value={form.email} onChange={(e) => setForm({ ...form, email: e.target.value })}
            className="mt-1 block w-full max-w-md border rounded px-3 py-2" />
        </label>
      )}
      <label className="flex items-center gap-2">
        <input type="checkbox" checked={form.is_admin} onChange={(e) => setForm({ ...form, is_admin: e.target.checked })} />
        Admin: full access, including users, budgets and pricing
      </label>
      {!form.is_admin && (
        <div className="max-w-md max-h-72 overflow-y-auto divide-y border rounded">
          {[{ tenant_id: PLATFORM, name: "" }, ...teams].map(({ tenant_id, name }) => (
            <div key={tenant_id} className="flex items-center justify-between px-3 py-2">
              <span>{teamLabel(tenant_id, name)}</span>
              <RoleSelect label={`Role on ${teamLabel(tenant_id, name)}`} value={form.roles[tenant_id] ?? ""} allowNone onChange={(r) => setRole(tenant_id, r)} />
            </div>
          ))}
        </div>
      )}
      <p className="text-xs text-gray-500">Viewer: read. Member: also create API keys and set routing. Owner: also revoke keys, disable the team and manage its members.</p>
      <div className="flex gap-2">
        <button className="px-4 py-2 bg-gray-900 text-white rounded">{form.user_id ? "Save" : "Create invite link"}</button>
        <button type="button" onClick={onCancel} className="px-4 py-2 border rounded">Cancel</button>
      </div>
    </form>
  );
}
