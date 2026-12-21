import { useEffect, useState } from "react";
import { api, DashboardStats, TraceEvent } from "../api";
import StatCard from "../components/StatCard";

function formatINR(micro: number): string {
  return "\u20B9" + (micro / 1_000_000).toFixed(2);
}

function relativeTime(ts: number): string {
  const diff = Date.now() / 1000 - ts;
  if (diff < 60) return `${Math.round(diff)}s ago`;
  if (diff < 3600) return `${Math.round(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)}h ago`;
  return `${Math.round(diff / 86400)}d ago`;
}

export default function Dashboard() {
  const [stats, setStats] = useState<DashboardStats | null>(null);
  const [traces, setTraces] = useState<TraceEvent[]>([]);
  const [err, setErr] = useState("");

  useEffect(() => {
    Promise.all([api.dashboardStats(), api.traces(20)])
      .then(([s, t]) => { setStats(s); setTraces(t); })
      .catch((e) => setErr(e.message));
  }, []);

  if (err) return <p className="text-red-600">Error: {err}</p>;
  if (!stats) return <p className="text-gray-400">Loading...</p>;

  return (
    <div>
      <h2 className="text-xl font-semibold mb-4">Dashboard</h2>
      <div className="grid grid-cols-2 md:grid-cols-4 gap-4 mb-8">
        <StatCard label="Teams" value={stats.active_teams} sub={`${stats.total_teams} total`} />
        <StatCard label="Tokens used" value={stats.total_tokens_used.toLocaleString()} />
        <StatCard label="Spend" value={formatINR(stats.total_inr_used_micro)} />
        <StatCard label="Trace events" value={stats.trace_events.toLocaleString()} />
      </div>

      <h3 className="text-lg font-medium mb-3">Recent traces</h3>
      <div className="bg-white rounded-lg shadow-sm border overflow-x-auto">
        <table className="w-full text-sm">
          <thead className="bg-gray-50 text-gray-500 text-xs uppercase">
            <tr>
              <th className="px-4 py-3 text-left">Time</th>
              <th className="px-4 py-3 text-left">Team</th>
              <th className="px-4 py-3 text-left">Model</th>
              <th className="px-4 py-3 text-left">Provider</th>
              <th className="px-4 py-3 text-right">Status</th>
              <th className="px-4 py-3 text-right">Latency</th>
              <th className="px-4 py-3 text-right">Tokens</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {traces.map((t) => (
              <tr key={t._id} className="hover:bg-gray-50">
                <td className="px-4 py-2 text-gray-500 whitespace-nowrap">{relativeTime(t.ts)}</td>
                <td className="px-4 py-2 font-mono text-xs">{t.team_id}</td>
                <td className="px-4 py-2">{t.model}</td>
                <td className="px-4 py-2">{t.provider}</td>
                <td className="px-4 py-2 text-right">
                  <span className={`px-2 py-0.5 rounded text-xs font-medium ${t.status === 200 ? "bg-green-100 text-green-700" : "bg-red-100 text-red-700"}`}>
                    {t.status}
                  </span>
                </td>
                <td className="px-4 py-2 text-right text-gray-500">{t.latency_ms.toFixed(0)}ms</td>
                <td className="px-4 py-2 text-right">{t.prompt_tokens + t.completion_tokens}</td>
              </tr>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
