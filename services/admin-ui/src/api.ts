const BASE = import.meta.env.VITE_API_URL || "";
const TOKEN = import.meta.env.VITE_ADMIN_TOKEN || "admin";

async function request<T>(path: string, opts: RequestInit = {}): Promise<T> {
  const res = await fetch(`${BASE}${path}`, {
    ...opts,
    headers: {
      "Content-Type": "application/json",
      Authorization: `Bearer ${TOKEN}`,
      ...opts.headers,
    },
  });
  if (!res.ok) {
    const body = await res.json().catch(() => ({}));
    throw new Error(body.detail || `${res.status} ${res.statusText}`);
  }
  return res.json();
}

export interface Team {
  team_id: string;
  status: string;
  tok_limit: number;
  inr_limit_micro: number;
  routing_policy: string;
  tok_used: number;
  inr_used_micro: number;
  created_at: number;
}

export interface ApiKey {
  key_id: string;
  api_key?: string;
  team_id: string;
  rpm: number;
  status?: string;
}

export interface Price {
  model: string;
  in_micro_per_1k: number;
  out_micro_per_1k: number;
}

export interface Prompt {
  prompt_id: string;
  name: string;
  template: string;
  version: number;
  active_version: number;
  latest_version: number;
  created_at: number;
  updated_at: number;
}

export interface PromptVersion {
  version: number;
  template: string;
  created_at: number;
}

export interface Dataset {
  dataset_id: string;
  name: string;
  prompt_id: string;
  case_count: number;
  cases?: { variables: Record<string, string>; expected: string }[];
  created_at: number;
}

export interface EvalRun {
  run_id: string;
  prompt_id: string;
  dataset_id: string;
  versions: number[];
  models: string[];
  status: string;
  created_at: number;
  results?: EvalResult[];
}

export interface EvalResult {
  case_index: number;
  version: number;
  model: string;
  output?: string;
  expected?: string;
  accuracy?: number;
  latency_ms: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  total_tokens?: number;
  error?: string;
}

export interface EvalSummaryRow {
  version: number;
  model: string;
  cases: number;
  avg_accuracy: number;
  avg_latency_ms: number;
  total_tokens: number;
}

export interface DashboardStats {
  total_teams: number;
  active_teams: number;
  total_tokens_used: number;
  total_inr_used_micro: number;
  trace_events: number;
}

export interface LatencyStats {
  p50: number;
  p95: number;
  p99: number;
}

export interface TeamAnalytics {
  requests: number;
  errors: number;
  error_rate: number;
  tokens: number;
  latency: LatencyStats;
}

export interface ProviderAnalytics {
  requests: number;
  errors: number;
  error_rate: number;
  latency: LatencyStats;
}

export interface TimelineBucket {
  ts: number;
  requests: number;
  errors: number;
  p50: number;
  p95: number;
}

export interface DashboardAnalytics {
  window_seconds: number;
  total_requests: number;
  total_errors: number;
  error_rate: number;
  latency: LatencyStats;
  by_team: Record<string, TeamAnalytics>;
  by_provider: Record<string, ProviderAnalytics>;
  by_model: Record<string, number>;
  timeline: TimelineBucket[];
}

export interface TraceEvent {
  _id: string;
  request_id: string;
  team_id: string;
  provider: string;
  model: string;
  status: number;
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  ts: number;
}

export interface Budget {
  team_id: string;
  tok_limit: number;
  tok_used: number;
  tok_remaining: number | null;
  inr_limit_micro: number;
  inr_used_micro: number;
}

export const api = {
  listTeams: () => request<Team[]>("/api/teams"),
  getTeam: (id: string) => request<Team>(`/api/teams/${id}`),
  createTeam: (data: { team_id: string; tok_limit: number; inr_limit_micro: number }) =>
    request<Team>("/api/teams", { method: "POST", body: JSON.stringify(data) }),
  updateTeam: (id: string, data: Partial<Team>) =>
    request<Team>(`/api/teams/${id}`, { method: "PUT", body: JSON.stringify(data) }),

  listKeys: (teamId: string) => request<ApiKey[]>(`/api/teams/${teamId}/keys`),
  issueKey: (teamId: string, rpm: number) =>
    request<ApiKey>(`/api/teams/${teamId}/keys`, { method: "POST", body: JSON.stringify({ rpm }) }),
  revokeKey: (teamId: string, keyId: string) =>
    request<{ key_id: string; status: string }>(`/api/teams/${teamId}/keys/${keyId}`, { method: "DELETE" }),

  getBudget: (teamId: string) => request<Budget>(`/api/teams/${teamId}/budget`),
  resetBudget: (teamId: string) =>
    request<{ team_id: string; tok_used: number; inr_used_micro: number }>(`/api/teams/${teamId}/budget/reset`, { method: "POST" }),

  listPricing: () => request<Price[]>("/api/pricing"),
  setPricing: (model: string, data: { in_micro_per_1k: number; out_micro_per_1k: number }) =>
    request<Price>(`/api/pricing/${model}`, { method: "PUT", body: JSON.stringify(data) }),

  listPrompts: () => request<Prompt[]>("/api/prompts"),
  getPrompt: (id: string) => request<Prompt>(`/api/prompts/${id}`),
  createPrompt: (data: { prompt_id: string; name: string; template: string }) =>
    request<Prompt>("/api/prompts", { method: "POST", body: JSON.stringify(data) }),
  updatePrompt: (id: string, template: string) =>
    request<Prompt>(`/api/prompts/${id}`, { method: "PUT", body: JSON.stringify({ template }) }),
  listPromptVersions: (id: string) => request<PromptVersion[]>(`/api/prompts/${id}/versions`),
  promotePrompt: (id: string, version: number) =>
    request<Prompt>(`/api/prompts/${id}/promote`, { method: "POST", body: JSON.stringify({ version }) }),
  renderPrompt: (id: string, variables: Record<string, string>, version?: number) =>
    request<{ prompt_id: string; rendered: string }>(`/api/prompts/${id}/render`, {
      method: "POST", body: JSON.stringify({ variables, version }),
    }),

  listDatasets: () => request<Dataset[]>("/api/datasets"),
  getDataset: (id: string) => request<Dataset>(`/api/datasets/${id}`),
  createDataset: (data: { dataset_id: string; name: string; prompt_id: string; cases: any[] }) =>
    request<Dataset>("/api/datasets", { method: "POST", body: JSON.stringify(data) }),

  listEvalRuns: () => request<EvalRun[]>("/api/eval-runs"),
  getEvalRun: (id: string) => request<EvalRun>(`/api/eval-runs/${id}`),
  startEvalRun: (data: { prompt_id: string; dataset_id: string; versions: number[]; models: string[]; api_key: string; gateway_url?: string }) =>
    request<EvalRun>("/api/eval-runs", { method: "POST", body: JSON.stringify(data) }),
  evalRunSummary: (id: string) => request<{ run_id: string; status: string; summary: EvalSummaryRow[] }>(`/api/eval-runs/${id}/summary`),

  dashboardStats: () => request<DashboardStats>("/api/dashboard/stats"),
  traces: (count = 50, teamId?: string) => {
    const params = new URLSearchParams({ count: String(count) });
    if (teamId) params.set("team_id", teamId);
    return request<TraceEvent[]>(`/api/dashboard/traces?${params}`);
  },
  analytics: (window = 3600) =>
    request<DashboardAnalytics>(`/api/dashboard/analytics?window=${window}`),
};
