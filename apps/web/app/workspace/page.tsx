"use client";

import { ClerkProvider, SignIn, UserButton, useAuth } from "@clerk/react";
import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import type { FormEvent, ReactNode } from "react";
import dynamic from "next/dynamic";
import {
  Activity, ArrowDown, ArrowDownToLine, ArrowRight, ArrowUp, ArrowUpRight, Check, ChevronRight, CircleDashed, Database, FileSpreadsheet,
  LayoutDashboard, ListFilter, Menu, MessageSquareText, Paperclip, Pin as PinIcon, Plus, Send, Settings2, Sparkles, Upload, X,
} from "lucide-react";
import { useAppConfig } from "../app-config";
import { Brand } from "../brand";
import { axiomClerkLocalization } from "../clerk-localization";
import { ApiError, json, makeClient } from "./client";
import type { Client } from "./client";
import { active, sampleQuestion } from "./contracts";
import type { Dataset, Evidence, Pin, Report, Role, Run, Thread, Trace, Widget, Workspace } from "./contracts";
import { format } from "./format";
import { Dialog } from "./dialog";

const WidgetBody = dynamic(() => import("./charts").then(module => module.WidgetBody), {
  loading: () => <div className="loading-chart">Loading visualization…</div>,
  ssr: false,
});
const Table = dynamic(() => import("./charts").then(module => module.Table));
const noToken = async () => null;
const sleep = (ms: number) => new Promise(resolve => setTimeout(resolve, ms));
const message = (error: unknown) => error instanceof Error ? error.message : "Request failed.";
type View = "analysis" | "datasets" | "dashboard" | "settings";
const navigation = [
  { id: "analysis", label: "Analysis", icon: MessageSquareText },
  { id: "datasets", label: "Datasets", icon: Database },
  { id: "dashboard", label: "Dashboard", icon: LayoutDashboard },
  { id: "settings", label: "Settings", icon: Settings2 },
] as const;

function AuthWorkspace({ uploadMiB }: { uploadMiB: number }) {
  const { getToken, isLoaded, isSignedIn, userId } = useAuth();
  if (!isLoaded) return <Gate><p>Loading your session…</p></Gate>;
  if (!isSignedIn) {
    const sample = typeof window !== "undefined" && new URLSearchParams(window.location.search).get("sample") === "1";
    const redirect = sample ? "/workspace?sample=1" : "/workspace";
    return <Gate><SignIn routing="hash" forceRedirectUrl={redirect} signUpForceRedirectUrl={redirect} /></Gate>;
  }
  return <WorkspaceGate key={userId} getToken={getToken} account={<UserButton />} uploadMiB={uploadMiB} />;
}

function Gate({ children }: { children: ReactNode }) {
  return <main className="gate"><Brand /><div>{children}</div></main>;
}

export default function WorkspacePage() {
  const config = useAppConfig();
  if (config === undefined) return <Gate><p role="status">Loading workspace…</p></Gate>;
  if (config?.clerk_publishable_key) {
    return <ClerkProvider publishableKey={config.clerk_publishable_key} localization={axiomClerkLocalization}>
      <AuthWorkspace uploadMiB={config.upload_mib} />
    </ClerkProvider>;
  }
  if (config?.demo_auth) return <WorkspaceGate getToken={noToken} uploadMiB={config.upload_mib} />;
  return <Gate><p>Sign-in is unavailable. Try again shortly.</p></Gate>;
}

function WorkspaceGate({ getToken, account, uploadMiB }: {
  getToken: () => Promise<string | null>;
  account?: ReactNode;
  uploadMiB: number;
}) {
  const api = useMemo(() => makeClient(getToken), [getToken]);
  const [spaces, setSpaces] = useState<Workspace[]>([]);
  const [selected, setSelected] = useState("");
  const [sampleSpace, setSampleSpace] = useState("");
  const [loading, setLoading] = useState(true);
  const [name, setName] = useState("");
  const [error, setError] = useState("");
  const [dialog, setDialog] = useState(false);
  const entered = useRef(false);
  const [invitation, setInvitation] = useState("");

  useEffect(() => {
    if (entered.current) return;
    entered.current = true;
    const search = new URLSearchParams(window.location.search);
    const hash = new URLSearchParams(window.location.hash.slice(1));
    const invite = hash.get("invite");
    if (invite) {
      setInvitation(invite);
      window.history.replaceState(null, "", "/workspace/");
    }
    let mounted = true;
    async function load() {
      try {
        const items = await api.data<Workspace[]>("/v1/workspaces");
        if (!mounted) return;
        const demo = search.get("sample") === "1";
        const target = items.find(item => item.role !== "viewer") ?? items[0];
        if (mounted) {
          setSpaces(items);
          setSelected(target?.id ?? "");
        }
        if (demo && !target && !invite) {
          const created = await api.data<Workspace>("/v1/workspaces", json("POST", { name: "Retail workspace" }));
          if (mounted) { setSpaces([created]); setSelected(created.id); setSampleSpace(created.id); }
        } else if (demo && target?.role !== "viewer" && target) {
          if (mounted) setSampleSpace(target.id);
        }
        if (demo) window.history.replaceState(null, "", "/workspace/");
      } catch (reason) {
        if (mounted) setError(message(reason));
      } finally {
        if (mounted) setLoading(false);
      }
    }
    void load();
    return () => { mounted = false; entered.current = false; };
  }, [api]);

  async function create(event: FormEvent) {
    event.preventDefault();
    setError("");
    try {
      const item = await api.data<Workspace>("/v1/workspaces", json("POST", { name }));
      setSpaces(previous => [...previous, item]);
      setSelected(item.id);
      setName("");
      setDialog(false);
    } catch (reason) { setError(message(reason)); }
  }

  async function accept() {
    try {
      const item = await api.data<Workspace>("/v1/invitations/accept", json("POST", { token: invitation }));
      setSpaces(items => [...items.filter(space => space.id !== item.id), item]);
      setSelected(item.id);
      setInvitation("");
    } catch (reason) { setError(message(reason)); }
  }

  const form = <form onSubmit={create} className="stack">
    <label>Workspace name<input required maxLength={120} value={name} onChange={item => setName(item.target.value)} placeholder="Retail operations" /></label>
    <button className="button button-accent">Create workspace <ArrowRight size={16}/></button>
    {error && <p className="error" role="alert">{error}</p>}
  </form>;
  if (loading) return <Gate><p>Opening your workspace…</p></Gate>;
  const workspace = spaces.find(item => item.id === selected);
  return <>
    {workspace ? <Studio key={workspace.id} api={api} workspace={workspace} spaces={spaces} account={account}
      change={setSelected} create={() => setDialog(true)} sample={sampleSpace === workspace.id} uploadMiB={uploadMiB}
      update={item => setSpaces(previous => previous.map(space => space.id === item.id ? item : space))}
      remove={() => {
        const remaining = spaces.filter(item => item.id !== workspace.id);
        setSpaces(remaining);
        setSelected(remaining[0]?.id ?? "");
      }} /> : <Gate><h1>Create a workspace</h1><p>Keep your datasets, analyses, and saved charts together.</p>{form}</Gate>}
    {dialog && <Dialog title="New workspace" close={() => setDialog(false)}>{form}</Dialog>}
    {invitation && <Dialog title="Join a workspace" close={() => setInvitation("")}>
      <p>Accept the invitation using the account it was sent to.</p>
      <button className="button button-accent" onClick={() => void accept()}>Accept invitation</button>
      {error && <p className="error" role="alert">{error}</p>}
    </Dialog>}
  </>;
}

function Studio({ api, workspace, spaces, account, change, create, sample, update, remove, uploadMiB }: {
  api: Client; workspace: Workspace; spaces: Workspace[]; account?: ReactNode; sample: boolean; uploadMiB: number;
  change: (id: string) => void; create: () => void; update: (item: Workspace) => void; remove: () => void;
}) {
  const base = `/v1/workspaces/${workspace.id}`;
  const editable = workspace.role !== "viewer";
  const [view, setView] = useState<View>("analysis");
  const [mobile, setMobile] = useState(false);
  const [datasets, setDatasets] = useState<Dataset[]>([]);
  const [dataset, setDataset] = useState<Dataset | null>(null);
  const [threads, setThreads] = useState<Thread[]>([]);
  const [thread, setThread] = useState<Thread | null>(null);
  const [runs, setRuns] = useState<Run[]>([]);
  const [run, setRun] = useState<Run | null>(null);
  const [report, setReport] = useState<Report | null>(null);
  const [trace, setTrace] = useState<Trace[]>([]);
  const [question, setQuestion] = useState(sample ? sampleQuestion : "");
  const [pins, setPins] = useState<Pin[]>([]);
  const [dashboardInfo, setDashboardInfo] = useState({ name: "Dashboard", revision: 1 });
  const [dashboardEdit, setDashboardEdit] = useState(false);
  const [replacement, setReplacement] = useState("");
  const [busy, setBusy] = useState("");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [upload, setUpload] = useState(false);
  const [evidence, setEvidence] = useState<{ detail: Evidence; path: string } | null>(null);
  const mounted = useRef(true);
  const demoStarted = useRef(false);
  const currentRun = run?.id;
  const currentThread = thread?.id;
  const currentDataset = dataset?.id;

  useEffect(() => { mounted.current = true; return () => { mounted.current = false; }; }, []);
  const refresh = useCallback(async () => {
    const [files, notes] = await Promise.all([
      api.data<Dataset[]>(base + "/datasets"), api.data<Thread[]>(base + "/threads"),
    ]);
    if (mounted.current) {
      setDatasets(files);
      setThreads(notes);
    }
  }, [api, base]);
  useEffect(() => { void refresh().catch(reason => setError(message(reason))); }, [refresh]);

  const loadPins = useCallback(async () => {
    const [items, info] = await Promise.all([
      api.data<Pin[]>(base + "/dashboard"), api.data<{ name: string; revision: number }>(base + "/dashboard/settings"),
    ]);
    setPins(items); setDashboardInfo(info);
  }, [api, base]);
  useEffect(() => {
    if (view === "dashboard") void loadPins().catch(reason => setError(message(reason)));
  }, [view, loadPins]);

  const action = useCallback(async (label: string, fn: () => Promise<void>) => {
    setError("");
    setNotice("");
    setBusy(label);
    try { await fn(); }
    catch (reason) { if (mounted.current) setError(message(reason)); }
    finally { if (mounted.current) setBusy(""); }
  }, []);

  const waitForDataset = useCallback(async (id: string) => {
    for (let retry = 0; retry < 120 && mounted.current; retry++) {
      const item = await api.data<Dataset>(base + "/dataset-versions/" + id);
      if (item.status === "ready") return item;
      if (item.status === "failed") throw new Error(item.error ?? "The file could not be processed.");
      if (item.status === "deleted" || item.status === "deleting") throw new Error("The file was deleted.");
      await sleep(750);
    }
    return null;
  }, [api, base]);

  const loadSample = useCallback(() => action("Loading the retail sample…", async () => {
    const response = await api.data<{ id: string }>(base + "/demo", { method: "POST" });
    const item = await waitForDataset(response.id);
    if (item && mounted.current) {
      setDataset(item); setThread(null); setRun(null); setReport(null); setRuns([]);
      setQuestion(sampleQuestion); setView("analysis");
      await refresh();
    }
  }), [action, api, base, refresh, waitForDataset]);

  useEffect(() => {
    if (sample && editable && !demoStarted.current) {
      demoStarted.current = true;
      void loadSample();
    }
  }, [sample, editable, loadSample]);

  useEffect(() => {
    if (!currentRun) return;
    const abort = new AbortController();
    let cursor = 0;
    setTrace([]);
    setReport(null);
    async function connect() {
      for (let tries = 0; tries < 60 && !abort.signal.aborted; tries++) {
        try {
          await api.stream(`${base}/runs/${currentRun}/events`, cursor, event => {
            if (event.seq > cursor && !abort.signal.aborted) {
              cursor = event.seq;
              setTrace(previous => [...previous, event]);
            }
          }, abort.signal);
          const latest = await api.data<Run>(`${base}/runs/${currentRun}`, { signal: abort.signal });
          if (abort.signal.aborted) return;
          setRun(latest);
          setRuns(old => [latest, ...old.filter(item => item.id !== latest.id)]);
          if (latest.status === "succeeded") {
            const result = await api.data<Report>(`${base}/runs/${currentRun}/result`, { signal: abort.signal });
            if (!abort.signal.aborted) setReport(result);
            return;
          }
          if (!active.has(latest.status)) return;
        } catch (reason) {
          if (abort.signal.aborted) return;
          if (reason instanceof ApiError && (reason.status === 404 || reason.status === 403)) {
            setError(message(reason));
            return;
          }
          if (tries === 59) setError("The live connection closed. Select this analysis to reconnect.");
        }
        await sleep(650);
      }
    }
    void connect();
    return () => abort.abort();
  }, [api, base, currentRun]);

  function chooseView(item: View) {
    setView(item); setMobile(false); setError(""); setNotice("");
  }

  function pickDataset(id: string, go: View) {
    void action("Opening dataset…", async () => {
      const item = await api.data<Dataset>(base + "/dataset-versions/" + id);
      setDataset(item); setThread(null); setRun(null); setReport(null); setRuns([]); setView(go); setMobile(false);
    });
  }

  function pickThread(item: Thread) {
    void action("Opening analysis…", async () => {
      const [data, history] = await Promise.all([
        api.data<Dataset>(base + "/dataset-versions/" + item.dataset_id),
        api.data<Run[]>(base + "/threads/" + item.id + "/runs"),
      ]);
      setDataset(data); setThread(item); setRuns(history); setRun(history[0] ?? null);
      setView("analysis"); setMobile(false);
    });
  }

  function newAnalysis() {
    setThread(null); setRun(null); setRuns([]); setReport(null); setTrace([]); setQuestion("");
    chooseView("analysis");
  }

  function runQuestion(event: FormEvent) {
    event.preventDefault();
    if (!question.trim() || !currentDataset || dataset?.status !== "ready") return;
    void action("Queuing analysis…", async () => {
      const current = thread ?? await api.data<Thread>(base + "/threads", json("POST", { dataset_id: currentDataset }, true));
      setThread(current);
      const next = await api.data<Run>(base + "/threads/" + current.id + "/runs", json("POST", { question }, true));
      setRun(next); setQuestion(""); setRuns(previous => [next, ...previous]);
      await refresh();
    });
  }

  function uploadDataset(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const form = new FormData(event.currentTarget);
    const file = form.get("dataset");
    if (!(file instanceof File) || !file.size) { setError("Choose a CSV or Excel file."); return; }
    if (file.size > uploadMiB * 1024 * 1024) { setError(`Uploads are limited to ${uploadMiB} MiB.`); return; }
    const sheet = String(form.get("sheet") ?? "").trim();
    setUpload(false); setReplacement(""); setView("datasets");
    void action(`Uploading ${file.name}…`, async () => {
      const row = await api.data<Dataset>(base + "/uploads", json("POST", { filename: file.name, content_length: file.size, existing_dataset_id: replacement || null }, true));
      await api.request(`${base}/uploads/${row.id}/bytes`, { method: "PUT", body: file });
      await api.data(`${base}/uploads/${row.id}/complete`, json("POST", { sheet: sheet || null }, true));
      setBusy("Profiling the dataset…");
      await refresh();
      const item = await waitForDataset(row.id);
      if (item) { setDataset(item); setNotice(`${item.name} is ready to analyze.`); }
      await refresh();
    });
  }

  function inspect(widget: Widget, rid: string) {
    const path = `${base}/runs/${rid}/evidence/${widget.id}`;
    void action("Opening the evidence…", async () => setEvidence({ detail: await api.data<Evidence>(path), path }));
  }

  function savePin(widget: Widget, rid: string) {
    void action("Pinning chart…", async () => {
      await api.data(base + "/dashboard/pins", json("POST", { run_id: rid, widget_id: widget.id }));
      setNotice("Pinned to your dashboard.");
    });
  }

  function reorderPin(id: string, offset: number) {
    const order = pins.map(pin => pin.id);
    const from = order.indexOf(id);
    const to = from + offset;
    if (from < 0 || to < 0 || to >= order.length) return;
    [order[from], order[to]] = [order[to], order[from]];
    void action("Reordering dashboard…", async () => {
      await api.data(base + "/dashboard", json("PATCH", { expected_revision: dashboardInfo.revision, pin_ids: order }));
      await loadPins();
    });
  }

  function exportCsv() {
    if (!evidence) return;
    void action("Preparing CSV…", async () => {
      const response = await api.request(evidence.path + "?format=csv");
      const url = URL.createObjectURL(await response.blob());
      const link = document.createElement("a");
      link.href = url; link.download = "axiom-evidence.csv"; link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
  }

  const running = run && active.has(run.status);
  const title = navigation.find(item => item.id === view)?.label;

  function component(widget: Widget, rid: string, pinned?: string) {
    return <section key={pinned ?? widget.id} className={`report-panel panel-${widget.kind}`}>
      <header><div><h3>{widget.title}</h3>{widget.period && <small>{widget.period}</small>}</div>
        <div className="panel-actions">
          <button type="button" onClick={() => inspect(widget, rid)} title="Inspect evidence" aria-label={`Inspect evidence for ${widget.title}`}><ListFilter size={16}/><span>Evidence</span></button>
          {editable && pinned && <><button type="button" aria-label={`Move ${widget.title} up`} onClick={() => reorderPin(pinned, -1)}
            disabled={pins[0]?.id === pinned || !!busy}><ArrowUp size={15}/></button>
            <button type="button" aria-label={`Move ${widget.title} down`} onClick={() => reorderPin(pinned, 1)}
              disabled={pins.at(-1)?.id === pinned || !!busy}><ArrowDown size={15}/></button></>}
          {editable && (pinned
            ? <button type="button" title="Remove pin" aria-label={`Remove ${widget.title} pin`} onClick={() => void action("Removing pin…", async () => {
              await api.data(`${base}/dashboard/pins/${pinned}`, { method: "DELETE" }); await loadPins();
            })}><X size={16}/></button>
            : <button type="button" title="Pin to dashboard" aria-label={`Pin ${widget.title}`} onClick={() => savePin(widget, rid)}><PinIcon size={16}/></button>)}
        </div>
      </header>
      <WidgetBody widget={widget}/>
    </section>;
  }

  return <div className="app-shell">
    <aside className={`sidebar ${mobile ? "sidebar-open" : ""}`}>
      <Brand />
      <label className="workspace-switch"><span>Workspace</span><select aria-label="Switch workspace" value={workspace.id} onChange={event => change(event.target.value)}>
        {spaces.map(item => <option key={item.id} value={item.id}>{item.name}</option>)}</select></label>
      <nav aria-label="Workspace navigation">{navigation.map(({ id, label, icon: Icon }) => <button key={id} className={view === id ? "is-active" : ""} onClick={() => chooseView(id)} aria-current={view === id ? "page" : undefined}>
        <Icon size={17} strokeWidth={1.7}/>{label}{view === id && <ChevronRight size={14} className="nav-arrow"/>}</button>)}</nav>
      <div className="history"><div className="sidebar-caption"><span>Recent analyses</span>{editable && <button aria-label="New analysis" title="New analysis" onClick={newAnalysis}><Plus size={16}/></button>}</div>
        {threads.length ? threads.map(item => <button className={item.id === currentThread ? "selected-thread" : ""} key={item.id} title={item.title} onClick={() => pickThread(item)}>{item.title}</button>)
          : <p>Your analyses will appear here.</p>}
      </div>
      <footer>{account ?? <span className="account-badge">A</span>}<span>{account ? "Your account" : "Local workspace"}</span><button aria-label="Create workspace" title="Create workspace" onClick={create}><Plus size={17}/></button></footer>
    </aside>
    <div className="studio">
      <header className="studio-top"><div><button className="mobile-menu" aria-label="Toggle navigation" aria-expanded={mobile} onClick={() => setMobile(!mobile)}><Menu size={20}/></button><span>{workspace.name}</span><ChevronRight size={14}/><strong>{title}</strong></div>
        {editable && <button className="button button-outline button-small" onClick={() => { setError(""); setReplacement(""); setUpload(true); }}><Upload size={15}/> Upload dataset</button>}</header>
      <main className="studio-main">
        {busy && <div className="status" role="status"><CircleDashed className="spin" size={16}/>{busy}</div>}
        {notice && <div className="status success" role="status"><Check size={16}/>{notice}</div>}
        {error && <div className="status error" role="alert">{error}<button aria-label="Dismiss error" onClick={() => setError("")}><X size={16}/></button></div>}
        {view === "analysis" && <div className={`analysis-grid ${run ? "has-run" : ""}`}>
          <div className="analysis-main">
            {!report && !run && <div className="analysis-intro">
              <div className="intro-mark"><Sparkles size={25} strokeWidth={1.5}/></div>
              <h1>Ask your <em>data.</em></h1>
              <p>{dataset?.status === "ready" ? "Ask a question about the selected dataset. Every result comes with evidence." : "Choose a dataset to start, or explore the retail sample."}</p>
              {!dataset && editable && <div className="intro-actions"><button className="button button-accent" disabled={!!busy} onClick={() => void loadSample()}>Load retail sample <ArrowRight size={16}/></button>
                <button className="button button-outline" onClick={() => setUpload(true)}><Upload size={16}/> Upload CSV or Excel</button></div>}
            </div>}
            {run && <div className="run-heading"><div><span className="eyebrow">ANALYSIS</span><h1>{report?.title ?? (run.status === "failed" ? "Analysis failed" : run.status === "cancelled" ? "Analysis cancelled" : "Analysis in progress")}</h1></div>
              <div className="question-quote"><MessageSquareText size={17}/><p>{run.question}</p></div>
              {runs.length > 1 && <label className="run-picker">Question history<select value={run.id} onChange={event => setRun(runs.find(item => item.id === event.target.value) ?? null)}>
                {runs.map(item => <option key={item.id} value={item.id}>{item.question}</option>)}</select></label>}
              {run.error && <p className="error" role="alert">{run.error}</p>}
              {run.status === "cancelled" && <p className="muted">This analysis was cancelled.</p>}
            </div>}
            {report?.message && <div className="report-panel outcome"><h3>{report.outcome === "clarification" ? "A detail is missing" : report.outcome === "no_data" ? "No matching data" : "This metric is unavailable"}</h3><p>{report.message}</p></div>}
            {report && run && <div className="report-stack">{report.widgets.map(widget => component(widget, run.id))}
              {report.findings.length > 0 && <section className="report-panel finding-panel"><header><h3>Largest negative contributions</h3></header><div className="findings">
                {report.findings.map((fact, index) => <article key={fact.id}><span className="finding-rank">{index + 1}</span><div>
                  <h4>{fact.title}{fact.segment ? ` · ${fact.segment}` : ""}</h4>
                  {fact.segment_amount && fact.segment_amount !== fact.amount && <p>{fact.segment} contribution {format(fact.segment_amount, "currency")}</p>}
                  {fact.note && <p>{fact.note}</p>}<p>{report.recommendations[index]?.text}</p>
                </div><strong>{format(fact.amount, "currency")}</strong></article>)}</div></section>}
              {report.limitations.map(item => <p className="analysis-note" key={item}>{item}</p>)}
            </div>}
            <form className={`composer ${run ? "composer-follow" : ""}`} onSubmit={runQuestion}>
              <div className="composer-top"><label htmlFor="dataset-select"><Paperclip size={15}/> Dataset</label>
                <select id="dataset-select" value={currentDataset ?? ""} onChange={event => {
                  if (event.target.value) pickDataset(event.target.value, "analysis");
                  else { setDataset(null); newAnalysis(); }
                }}><option value="">Choose a dataset</option>{datasets.filter(item => item.status === "ready").map(item =>
                  <option value={item.id} key={item.id}>{item.name}{item.version_number > 1 ? ` · v${item.version_number}` : ""}</option>)}</select></div>
              <textarea aria-label="Question" value={question} onChange={event => setQuestion(event.target.value)} maxLength={2000} rows={3} readOnly={!editable}
                placeholder={editable ? "What would you like to know?" : "Viewers can read saved results."}/>
              <div className="composer-bottom"><span>{dataset?.profile ? `${dataset.profile.rows.toLocaleString()} rows · ${dataset.profile.columns.length} columns` : "CSV and Excel supported"}</span>
                <button className="button button-accent button-small" disabled={!editable || !currentDataset || !question.trim() || !!running || !!busy}>Run analysis <Send size={15}/></button></div>
            </form>
            {workspace.provider === "groq" && !workspace.provider_consent_at && workspace.role === "owner" &&
              <p className="provider-hint"><button type="button" onClick={() => chooseView("settings")}>Enable Groq in Settings</button> for AI-assisted analysis.</p>}
          </div>
          {run && <aside className="trace-panel" aria-label="Execution trace"><header><Activity size={18}/><h2>Execution trace</h2><span className={`pill ${running ? "pill-live" : ""}`}>{running ? "Live" : run.status}</span></header>
            <ol aria-live="polite">{trace.map(event => <li key={event.seq}><span className={event.event.endsWith("completed") || event.event === "run.succeeded" ? "trace-done" : ""}/>
              <div><strong>{event.payload.message ?? event.event}</strong>{event.payload.elapsed_ms !== undefined && <small>{(event.payload.elapsed_ms / 1000).toFixed(1)} s</small>}</div></li>)}</ol>
            {report && <p className="trace-mode">{report.mode === "deterministic" ? "Deterministic analysis" : report.mode}</p>}
            {running && editable && <button className="button button-outline button-small" onClick={() => void action("Cancelling…", async () => {
              setRun(await api.data<Run>(`${base}/runs/${run.id}/cancel`, { method: "POST" }));
            })}>Cancel analysis</button>}
          </aside>}
        </div>}
        {view === "datasets" && <section className="content-section"><div className="section-title"><div><h1>Datasets</h1><p>Inspect the files available in this workspace.</p></div>
          {editable && <button className="button button-outline" onClick={() => void loadSample()} disabled={!!busy}>Load retail sample <ArrowRight size={16}/></button>}</div>
          <div className="dataset-list">{datasets.map(item => <button className="dataset-tile" key={item.id} onClick={() => pickDataset(item.id, "datasets")}>
            <div className="tile-icon"><FileSpreadsheet size={20}/></div><div><strong>{item.name} <small className="dataset-version">v{item.version_number}</small></strong><small>{item.filename}</small></div><span className="pill">{item.status}</span><ChevronRight size={16}/>
          </button>)}</div>
          {!datasets.length && <div className="empty-panel"><Database size={25}/><p>Upload a file or load the retail sample to begin.</p></div>}
          {dataset && <section className="report-panel dataset-detail"><header><div><h3>{dataset.name}</h3><small>{dataset.error ?? dataset.status} · Version {dataset.version_number}</small></div>
            <div className="panel-actions">{dataset.status === "ready" && <button onClick={() => { newAnalysis(); setDataset(dataset); }}>Analyze <ArrowUpRight size={15}/></button>}
              {dataset.status === "ready" && editable && <button onClick={() => {
                setReplacement(dataset.id); setUpload(true);
              }}>Upload new version <Upload size={14}/></button>}
              {workspace.role === "owner" && <button onClick={() => {
                if (!window.confirm(`Delete ${dataset.name} and its analyses?`)) return;
                void action("Deleting dataset…", async () => { await api.data(base + "/dataset-versions/" + dataset.id, { method: "DELETE" }); setDataset(null); await refresh(); });
              }}>Delete</button>}</div></header>
            {dataset.profile && <><div className="profile-stats"><span>{dataset.profile.rows.toLocaleString()} rows</span><span>{dataset.profile.columns.length} columns</span>
              <span>{dataset.profile.duplicate_rows.toLocaleString()} duplicate rows</span>{dataset.profile.sheet && <span>Sheet {dataset.profile.sheet}</span>}</div>
              <details open className="data-alternative"><summary>Column profile</summary><Table title="Column profile" rows={dataset.profile.columns.map(col => ({
                column: col.label, type: col.type, missing: col.null_count, distinct_estimate: col.distinct_estimate,
              }))}/></details><details className="data-alternative"><summary>Dataset preview</summary><Table title="Dataset preview" rows={dataset.profile.preview} raw/></details>
              {editable && <RetailMapping key={dataset.id} dataset={dataset} api={api} base={base} action={action} notice={setNotice}/>}</>}
          </section>}
        </section>}
        {view === "dashboard" && <section className="content-section"><div className="section-title"><div><h1>{dashboardInfo.name}</h1><p>Charts pinned from completed analyses.</p></div>
          {editable && <button className="button button-outline button-small" onClick={() => setDashboardEdit(true)}>Rename dashboard</button>}</div>
          {!pins.length && <div className="empty-panel"><PinIcon size={24}/><p>Pin a chart from an analysis to keep it here.</p><button className="button button-outline" onClick={() => chooseView("analysis")}>Go to analysis <ArrowRight size={15}/></button></div>}
          <div className="report-stack">{pins.map(item => component(item.widget, item.run_id, item.id))}</div>
        </section>}
        {view === "settings" && <WorkspaceSettings api={api} workspace={workspace} base={base} action={action}
          update={update} remove={remove} notice={setNotice}/>}
      </main>
    </div>
    {dashboardEdit && <Dialog title="Rename dashboard" close={() => setDashboardEdit(false)}>
      <form className="stack" onSubmit={event => {
        event.preventDefault();
        const name = new FormData(event.currentTarget).get("name");
        void action("Renaming dashboard…", async () => {
          const data = await api.data<typeof dashboardInfo>(base + "/dashboard", json("PATCH", { expected_revision: dashboardInfo.revision, name }));
          setDashboardInfo(data); setDashboardEdit(false);
        });
      }}><label>Dashboard name<input name="name" defaultValue={dashboardInfo.name} maxLength={120} required /></label>
        <button className="button button-accent" disabled={!!busy}>Save name</button></form>
    </Dialog>}
    {upload && <Dialog title={replacement ? "Upload a new dataset version" : "Upload a dataset"} close={() => { setUpload(false); setReplacement(""); }}><form className="stack" onSubmit={uploadDataset}>
      <label>CSV or Excel file<input type="file" name="dataset" accept=".csv,.xlsx" required /></label>
      <label>Excel sheet name <small>(optional)</small><input name="sheet" maxLength={31} placeholder="First visible sheet" /></label>
      <p className="muted">Up to {uploadMiB} MiB. Each upload creates an immutable dataset.</p>
      <button className="button button-accent"><Upload size={16}/> Upload and profile</button>
    </form></Dialog>}
    {evidence && <Dialog title={evidence.detail.widget.title} close={() => setEvidence(null)} wide>
      <p className="muted"><Check size={15}/> Validated evidence · {evidence.detail.dataset}</p>
      <button className="button button-outline button-small" onClick={exportCsv}><ArrowDownToLine size={16}/> Download CSV</button>
      <Table rows={evidence.detail.widget.rows ?? evidence.detail.widget.cards?.map(card => ({ ...card, change: card.change ?? null, delta_unit: card.delta_unit ?? null })) ?? []} />
      {evidence.detail.query && <details className="data-alternative"><summary>Compiled query and parameters</summary><pre>{evidence.detail.query.sql}{"\n\n"}{JSON.stringify(evidence.detail.query.parameters)}</pre></details>}
    </Dialog>}
  </div>;
}

function WorkspaceSettings({ api, workspace, base, action, update, remove, notice }: {
  api: Client; workspace: Workspace; base: string; action: (label: string, fn: () => Promise<void>) => Promise<void>;
  update: (item: Workspace) => void; remove: () => void; notice: (text: string) => void;
}) {
  const [name, setName] = useState(workspace.name);
  const [members, setMembers] = useState<{ user_id: string; role: Role }[]>([]);
  const [link, setLink] = useState("");
  const refresh = useCallback(async () => setMembers(await api.data(base + "/members")), [api, base]);
  useEffect(() => { if (workspace.role === "owner") void refresh().catch(() => {}); }, [workspace.role, refresh]);

  return <section className="content-section"><div className="section-title"><div><h1>Settings</h1><p>{workspace.name} · {workspace.role}</p></div></div>
    {workspace.role === "owner" && <div className="settings-grid">
      <section className="report-panel"><header><h3>Workspace details</h3></header><form className="stack" onSubmit={event => {
        event.preventDefault();
        void action("Saving workspace…", async () => { update(await api.data(base, json("PATCH", { name }))); notice("Workspace name saved."); });
      }}><label>Workspace name<input value={name} required maxLength={120} onChange={event => setName(event.target.value)}/></label>
        <button className="button button-outline">Save name</button></form></section>
      <section className="report-panel"><header><h3>Groq processing</h3></header><p>{workspace.provider === "groq"
        ? "Allow Groq to process questions and limited schema information for this workspace."
        : "Set a Groq API key on the backend to enable model processing."}</p>
        <button className="button button-outline" disabled={workspace.provider !== "groq" || !!workspace.provider_consent_at} onClick={() => void action("Saving consent…", async () => {
          update(await api.data(base + "/provider-consent", { method: "POST" })); notice("Provider consent saved.");
        })}>{workspace.provider_consent_at ? "Consent recorded" : "Allow model processing"}</button></section>
      <section className="report-panel"><header><h3>Invite a member</h3></header><form className="stack" onSubmit={event => {
        event.preventDefault();
        const form = new FormData(event.currentTarget);
        void action("Creating invitation…", async () => {
          const result = await api.data<{ token: string }>(base + "/invitations", json("POST", { email: form.get("email"), role: form.get("role") }));
          setLink(`${window.location.origin}/workspace#invite=${result.token}`);
        });
      }}><label>Email<input name="email" type="email" required /></label><label>Role<select name="role"><option value="viewer">Viewer</option><option value="editor">Editor</option></select></label>
        <button className="button button-outline">Create invitation link</button>{link && <label>Share this link<input value={link} readOnly onFocus={event => event.target.select()} /></label>}</form></section>
      <section className="report-panel"><header><h3>Members</h3></header><ul className="member-list">{members.map(item =>
        <li key={item.user_id}><span>{item.user_id}</span><select aria-label={`Role for ${item.user_id}`} value={item.role} onChange={event => {
          const role = event.target.value;
          void action("Changing role…", async () => { await api.data(base + "/members/" + encodeURIComponent(item.user_id), json("PATCH", { role })); await refresh(); update(await api.data(base)); });
        }}><option value="owner">Owner</option><option value="editor">Editor</option><option value="viewer">Viewer</option></select>
        <button aria-label={`Remove ${item.user_id}`} onClick={() => {
          if (!window.confirm("Remove this member from the workspace?")) return;
          void action("Removing member…", async () => { await api.data(base + "/members/" + encodeURIComponent(item.user_id), { method: "DELETE" }); await refresh(); });
        }}><X size={16}/></button></li>)}</ul></section>
      <section className="report-panel"><header><h3>Delete workspace</h3></header><p>Remove datasets, analyses and pinned charts from this workspace.</p>
        <button className="button button-outline danger" onClick={() => {
          if (!window.confirm(`Permanently delete ${workspace.name}?`)) return;
          void action("Deleting workspace…", async () => { await api.data(base, { method: "DELETE" }); remove(); });
        }}>Delete workspace</button></section>
    </div>}
  </section>;
}


const retailFields = [
  ["order_line_id", "Order line ID", "text"], ["order_date", "Order date", "date"],
  ["region", "Region", "text"], ["category", "Category", "text"], ["channel", "Channel", "text"],
  ["currency", "Currency", "text"], ["units", "Units sold", "integer"], ["returned_units", "Returned units", "integer"],
  ["list_price_cents", "List price in cents", "integer"], ["discount_per_unit_cents", "Discount per unit in cents", "integer"],
  ["unit_cost_cents", "Unit cost in cents", "integer"], ["return_handling_per_unit_cents", "Return handling in cents", "integer"],
] as const;

function RetailMapping({ dataset, api, base, action, notice }: {
  dataset: Dataset; api: Client; base: string; action: (label: string, fn: () => Promise<void>) => Promise<void>;
  notice: (text: string) => void;
}) {
  type Revision = { id: string; revision: number; mapping: Record<string, string> };
  const path = base + "/dataset-versions/" + dataset.id + "/metric-profiles";
  const [latest, setLatest] = useState<Revision | null>(null);
  useEffect(() => {
    const abort = new AbortController();
    void api.data<Revision[]>(path, { signal: abort.signal }).then(items => setLatest(items[0] ?? null)).catch(() => {});
    return () => abort.abort();
  }, [api, path]);

  const columns = dataset.profile?.columns ?? [];
  return <details className="data-alternative"><summary>Retail metric profile{latest ? ` · Revision ${latest.revision}` : ""}</summary>
    <p className="mapping-description">Map your columns to contribution profit, discounts, and unit returns. Use a single USD currency and whole cents.</p>
    <form className="stack" key={latest?.id ?? "new"} onSubmit={event => {
      event.preventDefault();
      const values = Object.fromEntries(new FormData(event.currentTarget));
      void action("Saving metric profile…", async () => {
        setLatest(await api.data<Revision>(path, json("POST", { mapping: values }, true)));
        notice("Profile saved. New analyses will use this revision.");
      });
    }}>
      <div className="mapping-grid">{retailFields.map(([key, label, type]) => {
        const choices = columns.filter(col => col.type === type || key === "order_line_id" && col.type === "integer");
        return <label key={key}>{label}<select required name={key}
          defaultValue={latest?.mapping[key] ?? choices.find(col => col.key === key)?.key ?? ""}>
          <option value="">Choose a column</option>{choices.map(col => <option value={col.key} key={col.key}>{col.label}</option>)}
        </select></label>;
      })}</div><button className="button button-outline button-small">Save metric profile</button>
    </form>
  </details>;
}
