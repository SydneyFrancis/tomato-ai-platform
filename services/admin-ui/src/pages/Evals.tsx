import { useEffect, useState } from "react";
import { api, Dataset, EvalRun, EvalSummaryRow, formatINR } from "../api";
import { capitalize, DARK_BUTTON, ErrorText, FORM_CARD, INPUT, Pill, PRIMARY_BUTTON, useAction } from "../components/ui";
import { useSession } from "../session";

const NEW_DATASET = { dataset_id: "", name: "", prompt_id: "", casesJson: "[]" };
const NEW_RUN = { prompt_id: "", dataset_id: "", versions: "", models: "", api_key: "" };
const RUN_TONE: Record<string, "green" | "yellow"> = { completed: "green", running: "yellow" };

const percent = (score: number | null) => (score === null ? "—" : `${(score * 100).toFixed(1)}%`);

export default function Evals() {
  const canWrite = useSession().can("write");
  const [tab, setTab] = useState<"datasets" | "runs">("runs");
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [runs, setRuns] = useState<EvalRun[]>([]);
  const [showCreate, setShowCreate] = useState(false);
  const [showNewRun, setShowNewRun] = useState(false);
  const [dsForm, setDsForm] = useState(NEW_DATASET);
  const [runForm, setRunForm] = useState(NEW_RUN);
  const [selectedRun, setSelectedRun] = useState<string | null>(null);
  const [summary, setSummary] = useState<EvalSummaryRow[]>([]);
  const [runDetail, setRunDetail] = useState<EvalRun | null>(null);
  const { err, run } = useAction();

  const loadDatasets = async () => setDatasets(await api.listDatasets());
  const loadRuns = async () => setRuns(await api.listEvalRuns());
  useEffect(() => { run(() => Promise.all([loadDatasets(), loadRuns()])); }, []);

  const createDs = () => run(async () => {
    const { casesJson, ...dataset } = dsForm;
    await api.createDataset({ ...dataset, cases: JSON.parse(casesJson) });
    setShowCreate(false);
    setDsForm(NEW_DATASET);
    await loadDatasets();
  });

  const startRun = () => run(async () => {
    const versions = runForm.versions.split(",").map((v) => parseInt(v.trim()));
    const models = runForm.models.split(",").map((m) => m.trim());
    await api.startEvalRun({ ...runForm, versions, models });
    setShowNewRun(false);
    setRunForm(NEW_RUN);
    await loadRuns();
  });

  const viewRun = (runId: string) => run(async () => {
    if (selectedRun === runId) { setSelectedRun(null); return; }
    const [s, d] = await Promise.all([api.evalRunSummary(runId), api.getEvalRun(runId)]);
    setSummary(s.summary);
    setRunDetail(d);
    setSelectedRun(runId);
  });

  return (
    <div>
      <div className="flex items-center justify-between mb-4">
        <h2 className="text-xl font-semibold">Evaluations</h2>
        <div className="flex gap-2">
          {(["runs", "datasets"] as const).map((t) => (
            <button key={t} onClick={() => setTab(t)} className={`px-3 py-1 rounded text-sm ${tab === t ? "bg-gray-900 text-white" : "bg-gray-100"}`}>{capitalize(t)}</button>
          ))}
        </div>
      </div>
      <ErrorText>{err}</ErrorText>

      {tab === "datasets" && (
        <>
          <div className="flex justify-end mb-3">
            {canWrite && <button onClick={() => setShowCreate(!showCreate)} className={PRIMARY_BUTTON}>New dataset</button>}
          </div>
          {showCreate && (
            <div className={FORM_CARD}>
              <div className="flex gap-3">
                <input placeholder="Dataset ID" value={dsForm.dataset_id} onChange={(e) => setDsForm({ ...dsForm, dataset_id: e.target.value })} className={`${INPUT} flex-1`} />
                <input placeholder="Name" value={dsForm.name} onChange={(e) => setDsForm({ ...dsForm, name: e.target.value })} className={`${INPUT} flex-1`} />
              </div>
              <input placeholder="Prompt ID" value={dsForm.prompt_id} onChange={(e) => setDsForm({ ...dsForm, prompt_id: e.target.value })} className={`${INPUT} w-full`} />
              <textarea placeholder={'Cases JSON: [{"variables": {"text": "..."}, "expected": "..."}]'} value={dsForm.casesJson} onChange={(e) => setDsForm({ ...dsForm, casesJson: e.target.value })}
                className={`${INPUT} w-full h-32 font-mono`} />
              <button onClick={createDs} className={DARK_BUTTON}>Create</button>
            </div>
          )}
          <div className="space-y-2">
            {datasets.map((ds) => (
              <div key={ds.dataset_id} className="bg-white border rounded-lg p-4 flex items-center justify-between">
                <div>
                  <span className="font-medium">{ds.name}</span>
                  <span className="text-xs text-gray-400 ml-2 font-mono">{ds.dataset_id}</span>
                  <span className="text-xs bg-blue-100 text-blue-700 px-2 py-0.5 rounded ml-2">prompt: {ds.prompt_id}</span>
                </div>
                <span className="text-sm text-gray-500">{ds.case_count} cases</span>
              </div>
            ))}
            {datasets.length === 0 && <p className="text-gray-400 text-sm">No datasets yet</p>}
          </div>
        </>
      )}

      {tab === "runs" && (
        <>
          <div className="flex justify-end mb-3">
            {canWrite && <button onClick={() => setShowNewRun(!showNewRun)} className={PRIMARY_BUTTON}>New eval run</button>}
          </div>
          {showNewRun && (
            <div className={FORM_CARD}>
              <div className="flex gap-3">
                <input placeholder="Prompt ID" value={runForm.prompt_id} onChange={(e) => setRunForm({ ...runForm, prompt_id: e.target.value })} className={`${INPUT} flex-1`} />
                <input placeholder="Dataset ID" value={runForm.dataset_id} onChange={(e) => setRunForm({ ...runForm, dataset_id: e.target.value })} className={`${INPUT} flex-1`} />
              </div>
              <div className="flex gap-3">
                <input placeholder="Versions (e.g. 1,2)" value={runForm.versions} onChange={(e) => setRunForm({ ...runForm, versions: e.target.value })} className={`${INPUT} flex-1`} />
                <input placeholder="Models (e.g. mock,gpt-4o)" value={runForm.models} onChange={(e) => setRunForm({ ...runForm, models: e.target.value })} className={`${INPUT} flex-1`} />
              </div>
              <input placeholder="API Key (team key for gateway)" value={runForm.api_key} onChange={(e) => setRunForm({ ...runForm, api_key: e.target.value })} className={`${INPUT} w-full`} />
              <button onClick={startRun} className={DARK_BUTTON}>Start run</button>
            </div>
          )}
          <div className="space-y-2">
            {runs.map((r) => (
              <div key={r.run_id} className="bg-white border rounded-lg p-4">
                <div className="flex items-center justify-between cursor-pointer" onClick={() => viewRun(r.run_id)}>
                  <div>
                    <span className="font-mono text-sm">{r.run_id}</span>
                    <span className="text-xs text-gray-400 ml-2">prompt: {r.prompt_id}</span>
                    <span className="text-xs text-gray-400 ml-2">dataset: {r.dataset_id}</span>
                  </div>
                  <div className="flex items-center gap-2">
                    <span className="text-xs text-gray-400">v{r.versions.join(",")}</span>
                    <Pill tone={RUN_TONE[r.status] ?? "red"}>{r.status}</Pill>
                  </div>
                </div>

                {selectedRun === r.run_id && (
                  <div className="mt-3 border-t pt-3">
                    {summary.length > 0 ? (
                      <table className="w-full text-sm">
                        <thead>
                          <tr className="text-left text-xs text-gray-500">
                            <th className="pb-2">Version</th>
                            <th className="pb-2">Model</th>
                            <th className="pb-2">Cases</th>
                            <th className="pb-2">Safety</th>
                            <th className="pb-2">Truthfulness</th>
                            <th className="pb-2">Accuracy</th>
                            <th className="pb-2">Judge</th>
                            <th className="pb-2">Avg Latency</th>
                            <th className="pb-2">Tokens</th>
                            <th className="pb-2">Cost</th>
                          </tr>
                        </thead>
                        <tbody>
                          {summary.map((s, i) => (
                            <tr key={i} className="border-t">
                              <td className="py-2">v{s.version}</td>
                              <td className="py-2">{s.model}</td>
                              <td className="py-2">{s.cases}</td>
                              <td className="py-2">{percent(s.avg_safety)}</td>
                              <td className="py-2">{percent(s.avg_truthfulness)}</td>
                              <td className="py-2">{percent(s.avg_accuracy)}</td>
                              <td className="py-2 font-medium">{percent(s.avg_judge_score)}</td>
                              <td className="py-2">{s.avg_latency_ms.toFixed(1)}ms</td>
                              <td className="py-2">{s.total_tokens}</td>
                              <td className="py-2">{formatINR(s.cost_micro)}</td>
                            </tr>
                          ))}
                        </tbody>
                      </table>
                    ) : (
                      <p className="text-xs text-gray-400">No successful results yet</p>
                    )}
                    {runDetail?.error && <p className="mt-2 text-xs text-red-700">{runDetail.error}</p>}
                    {runDetail?.results && runDetail.results.length > 0 && (
                      <details className="mt-3">
                        <summary className="text-xs text-gray-500 cursor-pointer">Raw results ({runDetail.results.length})</summary>
                        <div className="mt-2 space-y-1 max-h-64 overflow-y-auto">
                          {runDetail.results.map((res, i) => (
                            <div key={i} className="text-xs font-mono bg-gray-50 p-2 rounded">
                              case:{res.case_index} v{res.version} {res.model}
                              {res.error ? <span className="text-red-600 ml-2">ERR: {res.error}</span> : (
                                <span className="ml-2">
                                  safe={res.safety_score ?? "—"} truth={res.truthfulness_score ?? "—"} acc={res.accuracy ?? "—"} judge={res.judge_score ?? "—"} lat={res.latency_ms}ms tok={(res.prompt_tokens ?? 0) + (res.completion_tokens ?? 0)}
                                </span>
                              )}
                            </div>
                          ))}
                        </div>
                      </details>
                    )}
                  </div>
                )}
              </div>
            ))}
            {runs.length === 0 && <p className="text-gray-400 text-sm">No eval runs yet</p>}
          </div>
        </>
      )}
    </div>
  );
}
