import { useEffect, useState } from "react";
import { api, DashboardStats, DashboardAnalytics, PLATFORM, teamLabel, TraceEvent } from "../api";
import StatCard from "../components/StatCard";
import { useSession } from "../session";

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

function BarChart({ data, maxVal, label }: { data: { name: string; value: number; color?: string }[]; maxVal: number; label: string }) {
  if (!data.length) return <p className="text-gray-400 text-sm">No data</p>;
  return (
    <div>
      <p className="text-xs text-gray-500 uppercase mb-2">{label}</p>
      <div className="space-y-2">
        {data.map((d) => (
          <div key={d.name} className="flex items-center gap-2">
            <span className="text-xs text-gray-600 w-24 truncate" title={d.name}>{d.name}</span>
            <div className="flex-1 bg-gray-100 rounded-full h-4 overflow-hidden">
              <div
                className={`h-4 rounded-full ${d.color || "bg-tomato-500"}`}
                style={{ width: `${maxVal ? Math.max(2, (d.value / maxVal) * 100) : 0}%` }}
              />
            </div>
            <span className="text-xs text-gray-500 w-16 text-right">{d.value.toLocaleString()}</span>
          </div>
        ))}
      </div>
    </div>
  );
}

function LatencyBars({ timeline }: { timeline: DashboardAnalytics["timeline"] }) {
  if (!timeline.length) return <p className="text-gray-400 text-sm">No data in this window</p>;
  const maxP95 = Math.max(...timeline.map((t) => t.p95), 1);
  return (
    <div className="flex items-end gap-px h-32">
      {timeline.map((b) => {
        const h50 = (b.p50 / maxP95) * 100;
        const h95 = (b.p95 / maxP95) * 100;
        const time = new Date(b.ts * 1000);
        const label = `${time.getHours().toString().padStart(2, "0")}:${time.getMinutes().toString().padStart(2, "0")}`;
        return (
          <div key={b.ts} className="flex-1 flex flex-col items-center justify-end group relative" title={`${label} — p50: ${b.p50}ms, p95: ${b.p95}ms, ${b.requests} reqs`}>
            <div className="w-full relative">
              <div className="bg-orange-200 rounded-t" style={{ height: `${h95}%`, minHeight: h95 > 0 ? 2 : 0 }} />
              <div className="bg-tomato-500 rounded-t absolute bottom-0 w-full" style={{ height: `${h50}%`, minHeight: h50 > 0 ? 2 : 0 }} />
            </div>
            {b.errors > 0 && <div className="w-1.5 h-1.5 rounded-full bg-red-500 mt-0.5" />}
          </div>
        );
      })}
    </div>
  );
}

type WindowKey = "1h" | "6h" | "24h";
const WINDOWS: Record<WindowKey, number> = { "1h": 3600, "6h": 21600, "24h": 86400 };

export default function Dashboard() {
  const { user } = useSession();
  const [stats, setStats] = useState<DashboardStats | null>(null);
  const [analytics, setAnalytics] = useState<DashboardAnalytics | null>(null);
  const [traces, setTraces] = useState<TraceEvent[]>([]);
  const [window, setWindow] = useState<WindowKey>("1h");
  const [err, setErr] = useState("");

  const load = async () => {
    try {
      const [s, a, t] = await Promise.all([
        api.dashboardStats(),
        api.analytics(WINDOWS[window]),
        api.traces(20),
      ]);
      setStats(s);
      setAnalytics(a);
      setTraces(t);
    } catch (e: any) {
      setErr(e.message);
    }
  };

  useEffect(() => { load(); }, [window]);

  if (err) return <p className="text-red-600">Error: {err}</p>;
  if (!stats || !analytics) return <p className="text-gray-400">Loading...</p>;

  const names = Object.fromEntries((user?.tenants ?? []).map((t) => [t.tenant_id, t.name]));
  const label = (id: number) => (id === PLATFORM ? "Unknown key" : teamLabel(id, names[id]));

  const teamData = Object.entries(analytics.by_team)
    .map(([id, t]) => ({ name: label(Number(id)), ...t }))
    .sort((a, b) => b.requests - a.requests);

  const providerData = Object.entries(analytics.by_provider)
    .map(([name, p]) => ({ name, ...p }))
    .sort((a, b) => b.requests - a.requests);

  const modelData = Object.entries(analytics.by_model)
    .map(([name, count]) => ({ name, value: count }))
    .sort((a, b) => b.value - a.value);

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-xl font-semibold">Dashboard</h2>
        <div className="flex gap-1 bg-gray-100 rounded-lg p-1">
          {(Object.keys(WINDOWS) as WindowKey[]).map((w) => (
            <button key={w} onClick={() => setWindow(w)}
              className={`px-3 py-1 rounded text-sm font-medium transition-colors ${
                window === w ? "bg-white text-gray-900 shadow-sm" : "text-gray-500 hover:text-gray-700"
              }`}>
              {w}
            </button>
          ))}
        </div>
      </div>

      {/* Top-level stats */}
      <div className="grid grid-cols-2 md:grid-cols-5 gap-4 mb-6">
        <StatCard label="Requests" value={analytics.total_requests.toLocaleString()} sub={`in ${window}`} />
        <StatCard label="p50 latency" value={`${analytics.latency.p50}ms`} />
        <StatCard label="p95 latency" value={`${analytics.latency.p95}ms`} />
        <StatCard label="Error rate" value={`${analytics.error_rate}%`} sub={`${analytics.total_errors} errors`} />
        <StatCard label="Spend" value={formatINR(stats.total_inr_used_micro)} sub={`${stats.total_teams} teams`} />
      </div>

      {/* Latency timeline */}
      <div className="bg-white rounded-lg shadow-sm border p-5 mb-6">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-medium text-gray-700">Latency over time</h3>
          <div className="flex items-center gap-4 text-xs text-gray-500">
            <span className="flex items-center gap-1"><span className="w-3 h-3 bg-tomato-500 rounded" /> p50</span>
            <span className="flex items-center gap-1"><span className="w-3 h-3 bg-orange-200 rounded" /> p95</span>
            <span className="flex items-center gap-1"><span className="w-2 h-2 bg-red-500 rounded-full" /> errors</span>
          </div>
        </div>
        <LatencyBars timeline={analytics.timeline} />
      </div>

      {/* Provider + model breakdown */}
      <div className="grid grid-cols-1 md:grid-cols-2 gap-6 mb-6">
        <div className="bg-white rounded-lg shadow-sm border p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-3">By provider</h3>
          <div className="overflow-x-auto">
            <table className="w-full text-sm">
              <thead className="text-xs text-gray-500 uppercase">
                <tr>
                  <th className="text-left pb-2">Provider</th>
                  <th className="text-right pb-2">Reqs</th>
                  <th className="text-right pb-2">p50</th>
                  <th className="text-right pb-2">p95</th>
                  <th className="text-right pb-2">Err%</th>
                </tr>
              </thead>
              <tbody className="divide-y">
                {providerData.map((p) => (
                  <tr key={p.name}>
                    <td className="py-1.5 font-medium">{p.name}</td>
                    <td className="py-1.5 text-right">{p.requests}</td>
                    <td className="py-1.5 text-right text-gray-500">{p.latency.p50}ms</td>
                    <td className="py-1.5 text-right text-gray-500">{p.latency.p95}ms</td>
                    <td className="py-1.5 text-right">
                      <span className={p.error_rate > 0 ? "text-red-600 font-medium" : "text-green-600"}>
                        {p.error_rate}%
                      </span>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="bg-white rounded-lg shadow-sm border p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-3">By model</h3>
          <BarChart data={modelData} maxVal={Math.max(...modelData.map((d) => d.value), 1)} label="requests" />
        </div>
      </div>

      {/* Per-team breakdown */}
      <div className="bg-white rounded-lg shadow-sm border p-5 mb-6">
        <h3 className="text-sm font-medium text-gray-700 mb-3">By team</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className="bg-gray-50 text-gray-500 text-xs uppercase">
              <tr>
                <th className="px-4 py-2 text-left">Team</th>
                <th className="px-4 py-2 text-right">Requests</th>
                <th className="px-4 py-2 text-right">Tokens</th>
                <th className="px-4 py-2 text-right">p50</th>
                <th className="px-4 py-2 text-right">p95</th>
                <th className="px-4 py-2 text-right">Errors</th>
                <th className="px-4 py-2 text-right">Error rate</th>
              </tr>
            </thead>
            <tbody className="divide-y">
              {teamData.map((t) => (
                <tr key={t.name} className="hover:bg-gray-50">
                  <td className="px-4 py-2 font-mono text-xs">{t.name}</td>
                  <td className="px-4 py-2 text-right">{t.requests}</td>
                  <td className="px-4 py-2 text-right">{t.tokens.toLocaleString()}</td>
                  <td className="px-4 py-2 text-right text-gray-500">{t.latency.p50}ms</td>
                  <td className="px-4 py-2 text-right text-gray-500">{t.latency.p95}ms</td>
                  <td className="px-4 py-2 text-right">{t.errors}</td>
                  <td className="px-4 py-2 text-right">
                    <span className={t.error_rate > 0 ? "text-red-600 font-medium" : "text-green-600"}>
                      {t.error_rate}%
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Recent traces */}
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
                <td className="px-4 py-2 font-mono text-xs">{label(t.tenant_id)}</td>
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
