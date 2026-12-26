import { useEffect, useState } from "react";
import { api, Member, Role } from "../api";
import { useSession } from "../session";
import RoleSelect from "./RoleSelect";
import { useAction } from "./ui";

export default function Members({ tenantId }: { tenantId: number }) {
  const { can } = useSession();
  const manage = can("manage", tenantId);
  const [members, setMembers] = useState<Member[]>([]);
  const [email, setEmail] = useState("");
  const [role, setRole] = useState<Role>("viewer");
  const { err, run } = useAction();

  const load = async () => setMembers(await api.listMembers(tenantId));
  const change = (action: () => Promise<unknown>) => run(async () => { await action(); await load(); });
  useEffect(() => { run(load); }, [tenantId]);

  return (
    <section>
      <h3 className="text-lg font-medium mb-3 mt-6">Members</h3>
      {err && <p role="alert" className="text-red-700 text-sm mb-3">{err}</p>}
      {manage && (
        <form onSubmit={(e) => { e.preventDefault(); change(async () => { await api.setMember(tenantId, email, role); setEmail(""); }); }}
          className="flex flex-wrap gap-2 mb-3">
          <input type="email" required aria-label="Email" placeholder="Email of an existing user" value={email} onChange={(e) => setEmail(e.target.value)}
            className="border rounded px-3 py-2 text-sm w-72" />
          <RoleSelect label="Role" value={role} onChange={(r) => r && setRole(r)} />
          <button className="px-4 py-2 bg-gray-900 text-white rounded text-sm">Add member</button>
        </form>
      )}
      <div className="bg-white rounded-lg shadow-sm border divide-y text-sm">
        {members.length === 0 && <p className="px-4 py-3 text-gray-500">No members yet. Admins and all-teams roles are not listed here.</p>}
        {members.map((m) => (
          <div key={m.user_id} className="flex items-center gap-3 px-4 py-2">
            <span className="flex-1">{m.email}{m.status !== "active" && <span className="text-gray-500"> ({m.status})</span>}</span>
            {manage ? (
              <>
                <RoleSelect label={`Role of ${m.email}`} value={m.role} onChange={(r) => r && change(() => api.setMember(tenantId, m.email, r))} />
                <button onClick={() => change(() => api.removeMember(tenantId, m.user_id))} className="text-red-700 hover:underline text-xs">Remove</button>
              </>
            ) : <span className="text-gray-600">{m.role}</span>}
          </div>
        ))}
      </div>
    </section>
  );
}
