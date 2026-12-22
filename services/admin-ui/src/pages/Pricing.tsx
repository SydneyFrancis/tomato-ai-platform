import { useEffect, useState } from "react";
import { api, PLATFORM, Price } from "../api";
import { useSession } from "../session";

export default function Pricing() {
  const { user } = useSession();
  const isAdmin = !!user?.is_admin && user.tenant_id === PLATFORM;
  const [prices, setPrices] = useState<Price[]>([]);
  const [form, setForm] = useState({ model: "", in_micro_per_1k: 150, out_micro_per_1k: 600 });
  const [err, setErr] = useState("");

  const load = () => api.listPricing().then(setPrices).catch((e) => setErr(e.message));
  useEffect(() => { load(); }, []);

  const save = async () => {
    try {
      await api.setPricing(form.model, { in_micro_per_1k: form.in_micro_per_1k, out_micro_per_1k: form.out_micro_per_1k });
      setForm({ model: "", in_micro_per_1k: 150, out_micro_per_1k: 600 });
      load();
    } catch (e: any) { setErr(e.message); }
  };

  return (
    <div>
      <h2 className="text-xl font-semibold mb-4">Model pricing</h2>
      {err && <p className="text-red-600 mb-4">{err}</p>}

      {isAdmin && <div className="bg-white border rounded-lg p-4 mb-6 flex gap-3 items-end">
        <div className="flex-1">
          <label className="text-xs text-gray-500 block mb-1">Model</label>
          <input value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} className="border rounded px-3 py-2 text-sm w-full" placeholder="gpt-4o" />
        </div>
        <div>
          <label className="text-xs text-gray-500 block mb-1">Input (micro-INR/1k)</label>
          <input type="number" value={form.in_micro_per_1k} onChange={(e) => setForm({ ...form, in_micro_per_1k: +e.target.value })} className="border rounded px-3 py-2 text-sm w-32" />
        </div>
        <div>
          <label className="text-xs text-gray-500 block mb-1">Output (micro-INR/1k)</label>
          <input type="number" value={form.out_micro_per_1k} onChange={(e) => setForm({ ...form, out_micro_per_1k: +e.target.value })} className="border rounded px-3 py-2 text-sm w-32" />
        </div>
        <button onClick={save} className="px-4 py-2 bg-gray-900 text-white rounded text-sm whitespace-nowrap">Set price</button>
      </div>}

      <div className="bg-white rounded-lg shadow-sm border overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-gray-50 text-gray-500 text-xs uppercase">
            <tr>
              <th className="px-4 py-3 text-left">Model</th>
              <th className="px-4 py-3 text-right">Input (micro/1k)</th>
              <th className="px-4 py-3 text-right">Output (micro/1k)</th>
              <th className="px-4 py-3 text-right">Input (INR/1M tok)</th>
              <th className="px-4 py-3 text-right">Output (INR/1M tok)</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {prices.map((p) => (
              <tr key={p.model} className="hover:bg-gray-50">
                <td className="px-4 py-2 font-mono">{p.model}</td>
                <td className="px-4 py-2 text-right">{p.in_micro_per_1k}</td>
                <td className="px-4 py-2 text-right">{p.out_micro_per_1k}</td>
                <td className="px-4 py-2 text-right text-gray-500">{"\u20B9"}{(p.in_micro_per_1k * 1000 / 1_000_000).toFixed(2)}</td>
                <td className="px-4 py-2 text-right text-gray-500">{"\u20B9"}{(p.out_micro_per_1k * 1000 / 1_000_000).toFixed(2)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
