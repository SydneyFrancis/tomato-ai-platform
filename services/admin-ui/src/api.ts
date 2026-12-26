export const SIGNED_OUT_EVENT = "tomato:signed-out";
export const TENANT_CHANGED_EVENT = "tomato:tenant-changed";
/** The tenant id that stands for all teams. */
export const PLATFORM = 0;

// The tenant this page is showing. Another tab can switch the shared session cookie to a different one.
let shownTenant: number | null = null;
export const setShownTenant = (tenantId: number | null) => { shownTenant = tenantId; };

async function request<T>(path: string, opts: RequestInit = {}): Promise<T> {
  const res = await fetch(path, {
    ...opts,
    // The session is an HttpOnly cookie, which the browser adds by itself.
    headers: {
      "Content-Type": "application/json",
      // Lets the server refuse a form that was filled in for another team.
      ...(shownTenant === null ? {} : { "X-Tenant-Id": String(shownTenant) }),
      ...opts.headers,
    },
  });
  if (!res.ok) {
    if (res.status === 401) window.dispatchEvent(new Event(SIGNED_OUT_EVENT));
    if (res.status === 412) window.dispatchEvent(new Event(TENANT_CHANGED_EVENT));
    const body = await res.json().catch(() => ({}));
    throw new Error(errorText(body.detail) || `${res.status} ${res.statusText}`);
  }
  return res.json();
}

/** The server sends a string, or a list of field errors for malformed input. */
function errorText(detail: unknown): string {
  if (Array.isArray(detail)) return detail.map((d) => `${d.loc?.at(-1) ?? "input"}: ${d.msg}`).join("; ");
  return typeof detail === "string" ? detail : "";
}

export type Role = "viewer" | "member" | "owner";
export type Permission = "read" | "write" | "delete" | "manage";
export type Roles = Record<number, Role>;

export interface User {
  user_id: string;
  email: string;
  status: "invited" | "active" | "disabled";
  is_root: boolean;
  is_admin: boolean;
  roles: Roles;
  created_at: number;
  last_login_at: number;
}

/** Teams are identified by number; the name is optional. */
export const teamLabel = (tenantId: number, name = "") => {
  if (tenantId === PLATFORM) return "All teams";
  return name ? `${tenantId} - ${name}` : `Team ${tenantId}`;
};

export interface Profile extends User {
  /** The one tenant this session is for. null when the user has no team yet. */
  tenant_id: number | null;
  /** Tenants the user can switch to. */
  tenants: { tenant_id: number; name: string }[];
  permissions: Record<number, Permission[]>;
}

export interface Member {
  user_id: string;
  email: string;
  status: User["status"];
  role: Role;
}

export interface Team {
  tenant_id: number;
  /** Optional label. */
  name: string;
  status: string;
  tok_limit: number;
  inr_limit_micro: number;
  routing_policy: string;
  budget_policy: string;
  tok_used: number;
  inr_used_micro: number;
  created_at: number;
}

export interface ApiKey {
  key_id: string;
  api_key?: string;
  tenant_id: number;
  rpm: number;
  status?: string;
  created_by?: string;
  created_at?: number;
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
  /** Why a run failed. */
  error?: string;
}

export interface EvalResult {
  case_index: number;
  version: number;
  model: string;
  output?: string;
  expected?: string;
  accuracy?: number;
  safety_score?: number;
  truthfulness_score?: number;
  judge_score?: number;
  latency_ms: number;
  prompt_tokens?: number;
  completion_tokens?: number;
  error?: string;
}

export interface EvalSummaryRow {
  version: number;
  model: string;
  cases: number;
  avg_accuracy: number | null;
  avg_safety: number | null;
  avg_truthfulness: number | null;
  avg_judge_score: number | null;
  avg_latency_ms: number;
  total_tokens: number;
  cost_micro: number;
}

export interface Experiment {
  experiment_id: string;
  tenant_id: number;
  name: string;
  status: string;
  traffic_pct: number;
  variant_a: Record<string, unknown>;
  variant_b: Record<string, unknown>;
  created_at: number;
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

export interface ProviderAnalytics {
  requests: number;
  errors: number;
  error_rate: number;
  latency: LatencyStats;
}

export interface TeamAnalytics extends ProviderAnalytics {
  tokens: number;
  cost_micro: number;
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
  cache_hit_rate: number;
  fallback_rate: number;
  latency: LatencyStats;
  by_team: Record<string, TeamAnalytics>;
  by_provider: Record<string, ProviderAnalytics>;
  by_model: Record<string, number>;
  timeline: TimelineBucket[];
}

export interface TraceEvent {
  _id: string;
  request_id: string;
  trace_id?: string;
  tenant_id: number;
  provider: string;
  model: string;
  status: number;
  latency_ms: number;
  prompt_tokens: number;
  completion_tokens: number;
  prompt_preview?: string;
  response_preview?: string;
  /** Missing in traces of requests that the gateway refused itself. */
  policy?: string;
  cost_micro?: number;
  cache_hit?: boolean;
  fallback?: boolean;
  ts: number;
}

export interface Budget {
  tenant_id: number;
  tok_limit: number;
  tok_used: number;
  tok_remaining: number;
  inr_limit_micro: number;
  inr_used_micro: number;
}

/** Amounts below one paisa keep six digits, because most single requests cost less than that. */
export function formatINR(micro: number): string {
  return "\u20B9" + (micro / 1_000_000).toFixed(micro > 0 && micro < 10_000 ? 6 : 2);
}

export interface Message {
  role: "user" | "assistant" | "system";
  content: string;
}

export const api = {
  me: () => request<Profile>("/api/auth/me"),
  login: (email: string, password: string) =>
    request<Profile>("/api/auth/login", { method: "POST", body: JSON.stringify({ email, password }) }),
  acceptLink: (token: string, password: string) =>
    request<Profile>("/api/auth/accept", { method: "POST", body: JSON.stringify({ token, password }) }),
  switchTenant: (tenantId: number) =>
    request<Profile>("/api/auth/switch", { method: "POST", body: JSON.stringify({ tenant_id: tenantId }) }),
  logout: () => request<{ status: string }>("/api/auth/logout", { method: "POST" }),

  listUsers: () => request<User[]>("/api/users"),
  inviteUser: (data: { email: string; is_admin: boolean; roles: Roles }) =>
    request<{ user: User; link: string }>("/api/users", { method: "POST", body: JSON.stringify(data) }),
  updateUser: (id: string, data: { is_admin?: boolean; status?: "active" | "disabled"; roles?: Roles }) =>
    request<User>(`/api/users/${id}`, { method: "PUT", body: JSON.stringify(data) }),
  newLink: (id: string) => request<{ link: string }>(`/api/users/${id}/link`, { method: "POST" }),
  keysCreatedBy: (id: string) => request<ApiKey[]>(`/api/users/${id}/keys`),

  listMembers: (tenantId: number) => request<Member[]>(`/api/teams/${tenantId}/members`),
  setMember: (tenantId: number, email: string, role: Role) =>
    request<Member>(`/api/teams/${tenantId}/members`, { method: "PUT", body: JSON.stringify({ email, role }) }),
  removeMember: (tenantId: number, userId: string) =>
    request<{ status: string }>(`/api/teams/${tenantId}/members/${userId}`, { method: "DELETE" }),

  listTeams: () => request<Team[]>("/api/teams"),
  getTeam: (id: number) => request<Team>(`/api/teams/${id}`),
  createTeam: (data: { name: string; tok_limit: number; inr_limit_micro: number }) =>
    request<Team>("/api/teams", { method: "POST", body: JSON.stringify(data) }),
  updateTeam: (id: number, data: Partial<Team>) =>
    request<Team>(`/api/teams/${id}`, { method: "PUT", body: JSON.stringify(data) }),

  listKeys: (tenantId: number) => request<ApiKey[]>(`/api/teams/${tenantId}/keys`),
  issueKey: (tenantId: number, rpm: number) =>
    request<ApiKey>(`/api/teams/${tenantId}/keys`, { method: "POST", body: JSON.stringify({ rpm }) }),
  revokeKey: (tenantId: number, keyId: string) =>
    request<{ key_id: string; status: string }>(`/api/teams/${tenantId}/keys/${keyId}`, { method: "DELETE" }),

  getBudget: (tenantId: number) => request<Budget>(`/api/teams/${tenantId}/budget`),
  resetBudget: (tenantId: number) =>
    request<{ tenant_id: number; tok_used: number; inr_used_micro: number }>(`/api/teams/${tenantId}/budget/reset`, { method: "POST" }),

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

  listDatasets: () => request<Dataset[]>("/api/datasets"),
  createDataset: (data: { dataset_id: string; name: string; prompt_id: string; cases: any[] }) =>
    request<Dataset>("/api/datasets", { method: "POST", body: JSON.stringify(data) }),

  listEvalRuns: () => request<EvalRun[]>("/api/eval-runs"),
  getEvalRun: (id: string) => request<EvalRun>(`/api/eval-runs/${id}`),
  startEvalRun: (data: { prompt_id: string; dataset_id: string; versions: number[]; models: string[]; api_key: string }) =>
    request<EvalRun>("/api/eval-runs", { method: "POST", body: JSON.stringify(data) }),
  evalRunSummary: (id: string) => request<{ run_id: string; status: string; summary: EvalSummaryRow[] }>(`/api/eval-runs/${id}/summary`),

  complete: (model: string, messages: Message[]) =>
    request<{ choices?: { message?: { content?: string } }[] }>("/api/playground/completions", {
      method: "POST", body: JSON.stringify({ model, messages }),
    }),

  listExperiments: (tenantId: number) => request<Experiment[]>(`/api/teams/${tenantId}/experiments`),
  createExperiment: (tenantId: number, data: { name: string; traffic_pct: number; variant_a: Record<string, unknown>; variant_b: Record<string, unknown> }) =>
    request<Experiment>(`/api/teams/${tenantId}/experiments`, { method: "POST", body: JSON.stringify(data) }),
  updateExperiment: (tenantId: number, id: string, data: Partial<Experiment>) =>
    request<Experiment>(`/api/teams/${tenantId}/experiments/${id}`, { method: "PATCH", body: JSON.stringify(data) }),

  dashboardStats: () => request<DashboardStats>("/api/dashboard/stats"),
  traces: (count: number) => request<TraceEvent[]>(`/api/dashboard/traces?count=${count}`),
  analytics: (window: number) => request<DashboardAnalytics>(`/api/dashboard/analytics?window=${window}`),
};
