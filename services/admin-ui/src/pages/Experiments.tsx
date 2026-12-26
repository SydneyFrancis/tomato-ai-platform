import { useEffect, useState } from "react";
import { api, Experiment } from "../api";
import { DARK_BUTTON, ErrorText, INPUT, TABLE_CARD, TABLE_HEAD, useAction, Pill } from "../components/ui";
import { useSession } from "../session";

const EMPTY = { name: "", traffic_pct: 50, variant_a: { model: "" }, variant_b: { model: "" } };

export default function Experiments() {
  const { user, can } = useSession();
  const tenantId = user?.tenant_id;
  const [exps, setExps] = useState<Experiment[]>([]);
  const [form, setForm] = useState(EMPTY);
  const { err, run } = useAction();

  const load = async () => { if (tenantId) setExps(await api.listExperiments(tenantId)); };
  useEffect(() => { run(load); }, [tenantId]);

  const create = () => run(async () => {
    if (!tenantId) return;
    await api.createExperiment(tenantId, {
      name: form.name,
      traffic_pct: form.traffic_pct,
      variant_a: form.variant_a,
      variant_b: form.variant_b,
    });
    setForm(EMPTY);
    await load();
  });

  const toggle = (exp: Experiment) => run(async () => {
    if (!tenantId) return;
    const next = exp.status === "active" ? "paused" : "active";
    await api.updateExperiment(tenantId, exp.experiment_id, { status: next });
    await load();
  });

  const statusTone = (s: string) =>
    s === "active" ? "green" : s === "paused" ? "yellow" : "gray";

  return (
    <div>
      <h2 className="text-xl font-semibold mb-4">A/B experiments</h2>
      <ErrorText>{err}</ErrorText>

      {can("manage") && (
        <div className="bg-white border rounded-lg p-4 mb-6 space-y-3">
          <div className="flex gap-3 items-end">
            <div className="flex-1">
              <label className="text-xs text-gray-500 block mb-1">Name</label>
              <input value={form.name} onChange={(e) => setForm({ ...form, name: e.target.value })}
                className={`${INPUT} w-full`} placeholder="latency-test-gemini" />
            </div>
            <div>
              <label className="text-xs text-gray-500 block mb-1">Traffic %</label>
              <input type="number" min={1} max={99} value={form.traffic_pct}
                onChange={(e) => setForm({ ...form, traffic_pct: +e.target.value })}
                className={`${INPUT} w-24`} />
            </div>
          </div>
          <div className="flex gap-3">
            <div className="flex-1">
              <label className="text-xs text-gray-500 block mb-1">Variant A model</label>
              <input value={(form.variant_a as any).model}
                onChange={(e) => setForm({ ...form, variant_a: { ...form.variant_a, model: e.target.value } })}
                className={`${INPUT} w-full`} placeholder="gemini-flash-lite-latest" />
            </div>
            <div className="flex-1">
              <label className="text-xs text-gray-500 block mb-1">Variant B model</label>
              <input value={(form.variant_b as any).model}
                onChange={(e) => setForm({ ...form, variant_b: { ...form.variant_b, model: e.target.value } })}
                className={`${INPUT} w-full`} placeholder="qwen/qwen3.8-27b" />
            </div>
            <button onClick={create} className={`${DARK_BUTTON} self-end whitespace-nowrap`}>Create</button>
          </div>
        </div>
      )}

      <div className={TABLE_CARD}>
        <table className="w-full text-sm">
          <thead className={TABLE_HEAD}>
            <tr>
              <th className="px-4 py-3 text-left">Name</th>
              <th className="px-4 py-3 text-left">ID</th>
              <th className="px-4 py-3 text-center">Traffic</th>
              <th className="px-4 py-3 text-left">Variant A</th>
              <th className="px-4 py-3 text-left">Variant B</th>
              <th className="px-4 py-3 text-center">Status</th>
              {can("manage") && <th className="px-4 py-3" />}
            </tr>
          </thead>
          <tbody className="divide-y">
            {exps.map((e) => (
              <tr key={e.experiment_id} className="hover:bg-gray-50">
                <td className="px-4 py-2 font-medium">{e.name}</td>
                <td className="px-4 py-2 font-mono text-xs text-gray-500">{e.experiment_id}</td>
                <td className="px-4 py-2 text-center">{e.traffic_pct}%</td>
                <td className="px-4 py-2 font-mono text-xs">{JSON.stringify(e.variant_a)}</td>
                <td className="px-4 py-2 font-mono text-xs">{JSON.stringify(e.variant_b)}</td>
                <td className="px-4 py-2 text-center"><Pill tone={statusTone(e.status)}>{e.status}</Pill></td>
                {can("manage") && (
                  <td className="px-4 py-2 text-right">
                    <button onClick={() => toggle(e)}
                      className="text-xs text-tomato-600 hover:underline">
                      {e.status === "active" ? "Pause" : "Activate"}
                    </button>
                  </td>
                )}
              </tr>
            ))}
            {!exps.length && <tr><td colSpan={7} className="px-4 py-6 text-center text-gray-400">No experiments yet</td></tr>}
          </tbody>
        </table>
      </div>
    </div>
  );
}
