import { Fragment, useEffect, useState } from "react";
import { Chart as ChartJS, CategoryScale, LinearScale, BarElement, ArcElement, Tooltip, Legend } from "chart.js";
import { Bar, Doughnut } from "react-chartjs-2";
import { api, DashboardStats, DashboardAnalytics, formatINR, PLATFORM, teamLabel, TraceEvent } from "../api";
import StatCard from "../components/StatCard";
import { ErrorText, Pill, TABLE_CARD, TABLE_HEAD, useAction } from "../components/ui";
import { useSession } from "../session";

ChartJS.register(CategoryScale, LinearScale, BarElement, ArcElement, Tooltip, Legend);

function relativeTime(ts: number): string {
  const diff = Date.now() / 1000 - ts;
  if (diff < 60) return `${Math.round(diff)}s ago`;
  if (diff < 3600) return `${Math.round(diff / 60)}m ago`;
  if (diff < 86400) return `${Math.round(diff / 3600)}h ago`;
  return `${Math.round(diff / 86400)}d ago`;
}

function ErrorRate({ value }: { value: number }) {
  return <span className={value > 0 ? "text-red-600 font-medium" : "text-green-600"}>{value}%</span>;
}

function LatencyChart({ timeline }: { timeline: DashboardAnalytics["timeline"] }) {
  if (!timeline.length) return <p className="text-gray-400 text-sm">No data in this window</p>;
  const labels = timeline.map((b) => new Date(b.ts * 1000).toTimeString().slice(0, 5));
  const data = {
    labels,
    datasets: [
      {
        label: "p50 (ms)",
        data: timeline.map((b) => b.p50),
        backgroundColor: "rgba(239, 68, 68, 0.8)",
        borderRadius: 2,
      },
      {
        label: "p95 (ms)",
        data: timeline.map((b) => b.p95),
        backgroundColor: "rgba(251, 191, 36, 0.5)",
        borderRadius: 2,
      },
    ],
  };
  return (
    <div style={{ height: 200 }}>
      <Bar data={data} options={{
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { position: "top" as const, labels: { boxWidth: 12, font: { size: 11 } } } },
        scales: { x: { grid: { display: false } }, y: { beginAtZero: true, title: { display: true, text: "ms" } } },
      }} />
    </div>
  );
}

function ModelDoughnut({ data }: { data: { name: string; value: number }[] }) {
  if (!data.length) return <p className="text-gray-400 text-sm">No data</p>;
  const colors = ["#ef4444", "#f59e0b", "#10b981", "#3b82f6", "#8b5cf6", "#ec4899", "#6366f1", "#14b8a6"];
  const chartData = {
    labels: data.map((d) => d.name),
    datasets: [{
      data: data.map((d) => d.value),
      backgroundColor: data.map((_, i) => colors[i % colors.length]),
      borderWidth: 0,
    }],
  };
  return (
    <div style={{ height: 200 }}>
      <Doughnut data={chartData} options={{
        responsive: true,
        maintainAspectRatio: false,
        plugins: { legend: { position: "right" as const, labels: { boxWidth: 10, font: { size: 11 } } } },
      }} />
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
  const [expandedTrace, setExpandedTrace] = useState<string | null>(null);
  const { err, run } = useAction();

  useEffect(() => {
    run(async () => {
      const [s, a, t] = await Promise.all([api.dashboardStats(), api.analytics(WINDOWS[window]), api.traces(20)]);
      setStats(s);
      setAnalytics(a);
      setTraces(t);
    });
  }, [window]);

  if (err) return <ErrorText>{err}</ErrorText>;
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
      <div className="grid grid-cols-2 md:grid-cols-3 lg:grid-cols-6 gap-4 mb-6">
        <StatCard label="Requests" value={analytics.total_requests.toLocaleString()} sub={`in ${window}`} />
        <StatCard label="p50 latency" value={`${analytics.latency.p50}ms`} />
        <StatCard label="p95 latency" value={`${analytics.latency.p95}ms`} />
        <StatCard label="Error rate" value={`${analytics.error_rate}%`} sub={`${analytics.total_errors} errors`} />
        <StatCard label="Cache hits" value={`${analytics.cache_hit_rate}%`} sub={`${analytics.fallback_rate}% used a fallback`} />
        <StatCard label="Spend" value={formatINR(stats.total_inr_used_micro)} sub={`${stats.total_teams} teams`} />
      </div>

      {/* Latency timeline */}
      <div className="bg-white rounded-lg shadow-sm border p-5 mb-6">
        <div className="flex items-center justify-between mb-3">
          <h3 className="text-sm font-medium text-gray-700">Latency over time</h3>
          <div className="flex items-center gap-4 text-xs text-gray-500">
            <span className="flex items-center gap-1"><span className="w-3 h-3 bg-tomato-500 rounded" /> p50</span>
            <span className="flex items-center gap-1"><span className="w-3 h-3 bg-orange-200 rounded" /> p95</span>
          </div>
        </div>
        <LatencyChart timeline={analytics.timeline} />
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
                      <ErrorRate value={p.error_rate} />
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="bg-white rounded-lg shadow-sm border p-5">
          <h3 className="text-sm font-medium text-gray-700 mb-3">By model</h3>
          <ModelDoughnut data={modelData} />
        </div>
      </div>

      {/* Per-team breakdown */}
      <div className="bg-white rounded-lg shadow-sm border p-5 mb-6">
        <h3 className="text-sm font-medium text-gray-700 mb-3">By team</h3>
        <div className="overflow-x-auto">
          <table className="w-full text-sm">
            <thead className={TABLE_HEAD}>
              <tr>
                <th className="px-4 py-2 text-left">Team</th>
                <th className="px-4 py-2 text-right">Requests</th>
                <th className="px-4 py-2 text-right">Tokens</th>
                <th className="px-4 py-2 text-right">Spend</th>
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
                  <td className="px-4 py-2 text-right">{formatINR(t.cost_micro)}</td>
                  <td className="px-4 py-2 text-right text-gray-500">{t.latency.p50}ms</td>
                  <td className="px-4 py-2 text-right text-gray-500">{t.latency.p95}ms</td>
                  <td className="px-4 py-2 text-right">{t.errors}</td>
                  <td className="px-4 py-2 text-right">
                    <ErrorRate value={t.error_rate} />
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* Recent traces */}
      <h3 className="text-lg font-medium mb-3">Recent traces</h3>
      <div className={TABLE_CARD}>
        <table className="w-full text-sm">
          <thead className={TABLE_HEAD}>
            <tr>
              <th className="px-4 py-3 text-left">Time</th>
              <th className="px-4 py-3 text-left">Team</th>
              <th className="px-4 py-3 text-left">Model</th>
              <th className="px-4 py-3 text-left">Provider</th>
              <th className="px-4 py-3 text-right">Status</th>
              <th className="px-4 py-3 text-right">Latency</th>
              <th className="px-4 py-3 text-right">Tokens</th>
              <th className="px-4 py-3 text-right">Cost</th>
            </tr>
          </thead>
          <tbody className="divide-y">
            {traces.map((t) => (<Fragment key={t._id}>
              <tr className="hover:bg-gray-50 cursor-pointer" onClick={() => setExpandedTrace(expandedTrace === t._id ? null : t._id)}>
                <td className="px-4 py-2 text-gray-500 whitespace-nowrap">
                  <span className="mr-1 text-xs">{expandedTrace === t._id ? "▼" : "▶"}</span>
                  {relativeTime(t.ts)}
                </td>
                <td className="px-4 py-2 font-mono text-xs">{label(t.tenant_id)}</td>
                <td className="px-4 py-2">{t.model}</td>
                <td className="px-4 py-2">{t.provider}</td>
                <td className="px-4 py-2 text-right">
                  <Pill tone={t.status === 200 ? "green" : "red"}>{t.status}</Pill>
                </td>
                <td className="px-4 py-2 text-right text-gray-500">{t.latency_ms.toFixed(0)}ms</td>
                <td className="px-4 py-2 text-right">{t.prompt_tokens + t.completion_tokens}</td>
                <td className="px-4 py-2 text-right">{formatINR(t.cost_micro ?? 0)}</td>
              </tr>
              {expandedTrace === t._id && (
                <tr className="bg-gray-50">
                  <td colSpan={8} className="px-6 py-3">
                    <div className="grid grid-cols-2 gap-4 text-xs">
                      <div>
                        <p className="text-gray-500 uppercase font-medium mb-1">Request ID</p>
                        <p className="font-mono">{t.request_id}</p>
                        {t.trace_id && <>
                          <p className="text-gray-500 uppercase font-medium mt-2 mb-1">Trace ID</p>
                          <p className="font-mono">{t.trace_id}</p>
                        </>}
                      </div>
                      <div>
                        <p className="text-gray-500 uppercase font-medium mb-1">Tokens</p>
                        <p>Prompt: {t.prompt_tokens} | Completion: {t.completion_tokens} | Total: {t.prompt_tokens + t.completion_tokens}</p>
                        {t.policy && <>
                          <p className="text-gray-500 uppercase font-medium mt-2 mb-1">Route</p>
                          <p>Policy: {t.policy} | Cache hit: {t.cache_hit ? "yes" : "no"} | Fallback: {t.fallback ? "yes" : "no"}</p>
                        </>}
                      </div>
                      {t.prompt_preview && <div>
                        <p className="text-gray-500 uppercase font-medium mb-1">Prompt preview</p>
                        <p className="bg-white rounded p-2 border text-gray-700 whitespace-pre-wrap">{t.prompt_preview}</p>
                      </div>}
                      {t.response_preview && <div>
                        <p className="text-gray-500 uppercase font-medium mb-1">Response preview</p>
                        <p className="bg-white rounded p-2 border text-gray-700 whitespace-pre-wrap">{t.response_preview}</p>
                      </div>}
                    </div>
                  </td>
                </tr>
              )}</Fragment>
            ))}
          </tbody>
        </table>
      </div>
    </div>
  );
}
