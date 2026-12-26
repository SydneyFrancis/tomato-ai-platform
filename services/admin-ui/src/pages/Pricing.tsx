import { useEffect, useState } from "react";
import { api, formatINR, Price } from "../api";
import { DARK_BUTTON, ErrorText, INPUT, TABLE_CARD, TABLE_HEAD, useAction } from "../components/ui";
import { useSession } from "../session";

const NEW_PRICE = { model: "", in_micro_per_1k: 150, out_micro_per_1k: 600 };

export default function Pricing() {
  const { platformAdmin } = useSession();
  const [prices, setPrices] = useState<Price[]>([]);
  const [form, setForm] = useState(NEW_PRICE);
  const { err, run } = useAction();

  const load = async () => setPrices(await api.listPricing());
  useEffect(() => { run(load); }, []);

  const save = () => run(async () => {
    const { model, ...price } = form;
    await api.setPricing(model, price);
    setForm(NEW_PRICE);
    await load();
  });

  return (
    <div>
      <h2 className="text-xl font-semibold mb-4">Model pricing</h2>
      <ErrorText>{err}</ErrorText>

      {platformAdmin && <div className="bg-white border rounded-lg p-4 mb-6 flex gap-3 items-end">
        <div className="flex-1">
          <label className="text-xs text-gray-500 block mb-1">Model</label>
          <input value={form.model} onChange={(e) => setForm({ ...form, model: e.target.value })} className={`${INPUT} w-full`} placeholder="gpt-4o" />
        </div>
        <div>
          <label className="text-xs text-gray-500 block mb-1">Input (micro-INR/1k)</label>
          <input type="number" value={form.in_micro_per_1k} onChange={(e) => setForm({ ...form, in_micro_per_1k: +e.target.value })} className={`${INPUT} w-32`} />
        </div>
        <div>
          <label className="text-xs text-gray-500 block mb-1">Output (micro-INR/1k)</label>
          <input type="number" value={form.out_micro_per_1k} onChange={(e) => setForm({ ...form, out_micro_per_1k: +e.target.value })} className={`${INPUT} w-32`} />
        </div>
        <button onClick={save} className={`${DARK_BUTTON} whitespace-nowrap`}>Set price</button>
      </div>}

      <div className={TABLE_CARD}>
        <table className="w-full text-sm">
          <thead className={TABLE_HEAD}>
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
                <td className="px-4 py-2 text-right text-gray-500">{formatINR(p.in_micro_per_1k * 1000)}</td>
                <td className="px-4 py-2 text-right text-gray-500">{formatINR(p.out_micro_per_1k * 1000)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
