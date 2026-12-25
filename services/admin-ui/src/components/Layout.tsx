import { useState } from "react";
import { NavLink, Outlet, useNavigate } from "react-router-dom";
import { api, PLATFORM, teamLabel } from "../api";
import { useSession } from "../session";

const links = [
  { to: "/", label: "Dashboard", needs: "team" },
  { to: "/teams", label: "Teams" },
  { to: "/pricing", label: "Pricing", needs: "team" },
  { to: "/prompts", label: "Prompts", needs: "team" },
  { to: "/evals", label: "Evals", needs: "team" },
  { to: "/playground", label: "Playground", needs: "team" },
  { to: "/users", label: "Users", needs: "platform admin" },
];

export default function Layout() {
  const { user, can, setUser, notice } = useSession();
  const navigate = useNavigate();
  const [err, setErr] = useState("");
  const platformAdmin = !!user?.is_admin && user.tenant_id === PLATFORM;
  const visible = links.filter((l) => !l.needs || (l.needs === "team" ? can("read") : platformAdmin));

  const run = async (action: () => Promise<void>) => {
    setErr("");
    try { await action(); } catch (e: any) { setErr(e.message); }
  };
  // Go home first, so the next person to sign in does not land on this person's page.
  const signOut = () => run(async () => { await api.logout(); navigate("/", { replace: true }); setUser(null); });
  const switchTenant = (tenantId: number) => run(async () => { setUser(await api.switchTenant(tenantId)); navigate("/"); });

  return (
    <div className="min-h-screen flex">
      <aside className="w-56 bg-gray-900 text-white flex flex-col">
        <div className="p-4 border-b border-gray-700">
          <h1 className="text-xl font-bold tracking-tight">
            <span className="text-tomato-400">Tomato</span> AI
          </h1>
          {!!user?.tenants.length && (
            <label className="block text-xs text-gray-300 mt-3">Team
              <select value={user.tenant_id ?? ""} onChange={(e) => switchTenant(Number(e.target.value))}
                className="mt-1 block w-full bg-gray-800 text-white text-sm border border-gray-600 rounded px-2 py-1">
                {user.tenant_id === null && <option value="" disabled>Choose a team</option>}
                {user.tenants.map((t) => <option key={t.tenant_id} value={t.tenant_id}>{teamLabel(t.tenant_id, t.name)}</option>)}
              </select>
            </label>
          )}
        </div>
        <nav className="flex-1 py-4">
          {visible.map((l) => (
            <NavLink
              key={l.to}
              to={l.to}
              end={l.to === "/"}
              className={({ isActive }) =>
                `block px-4 py-2 text-sm ${
                  isActive
                    ? "bg-gray-800 text-white border-l-2 border-tomato-400"
                    : "text-gray-300 hover:bg-gray-800 hover:text-white border-l-2 border-transparent"
                }`
              }
            >
              {l.label}
            </NavLink>
          ))}
        </nav>
        <div className="p-4 text-xs text-gray-300 border-t border-gray-700">
          <p className="truncate" title={user?.email}>{user?.email}</p>
          {user?.is_admin && <p className="text-gray-400">{user.is_root ? "Root" : "Admin"}</p>}
          <button onClick={signOut} className="mt-2 text-white hover:underline">Sign out</button>
          {err && <p role="alert" className="mt-2 text-red-300">{err}</p>}
        </div>
      </aside>
      <main className="flex-1 p-6 overflow-auto">
        {notice && <p role="alert" className="mb-4 bg-yellow-100 text-yellow-900 rounded px-4 py-2 text-sm">{notice}</p>}
        {/* New key per tenant: pages reload instead of showing the previous tenant's data. */}
        <Outlet key={user?.tenant_id} />
      </main>
    </div>
  );
}
