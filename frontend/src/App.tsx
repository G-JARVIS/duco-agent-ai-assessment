import { useCallback, useEffect, useMemo, useRef, useState, type ChangeEvent, type DragEvent, type ReactNode } from "react";
import {
  Activity,
  ArrowRight,
  AudioLines,
  Bell,
  BookOpenCheck,
  Building2,
  Check,
  CheckCircle2,
  ChevronRight,
  CircleAlert,
  ClipboardCheck,
  CloudUpload,
  FileCheck2,
  FileClock,
  FileDown,
  FileImage,
  FileSearch2,
  FileText,
  Headphones,
  HeartPulse,
  LayoutDashboard,
  LoaderCircle,
  LockKeyhole,
  Menu,
  Mic2,
  MoreHorizontal,
  Pause,
  Play,
  RefreshCw,
  Search,
  Shield,
  ShieldCheck,
  Sparkles,
  UserRound,
  UsersRound,
  WalletCards,
  Workflow,
  X,
  XCircle,
} from "lucide-react";
import {
  Area,
  AreaChart,
  CartesianGrid,
  ResponsiveContainer,
  Sankey,
  Tooltip,
  XAxis,
  YAxis,
} from "recharts";
import { api, getApiBaseUrl } from "./services/api";
import type {
  BenefitsResponse,
  DocumentExtraction,
  DocumentReviewRequest,
  DocumentType,
  ExtractedService,
  EligibilityResponse,
  FinancialBreakdown,
  InsurerSummary,
  LetterGenerationResponse,
  PreAuthorizationRulesResponse,
  PatientCoverage,
  WorkflowAudioScriptResponse,
  WorkflowLetterType,
  WorkflowResponse,
  WorkflowStartRequest,
} from "./services/types";
import {
  Badge,
  Button,
  Card,
  CardContent,
  CardDescription,
  CardHeader,
  CardTitle,
  EmptyState,
  FieldLabel,
  InlineError,
  inputClassName,
  LoadingState,
} from "./components/ui";
import { cn } from "./lib/utils";

type PageKey =
  | "overview"
  | "patients"
  | "documents"
  | "workflows"
  | "financial"
  | "claims"
  | "audio";

const pageItems: { key: PageKey; label: string; icon: typeof LayoutDashboard; group: string }[] = [
  { key: "overview", label: "Overview", icon: LayoutDashboard, group: "Workspace" },
  { key: "patients", label: "Patients & coverage", icon: UsersRound, group: "Workspace" },
  { key: "documents", label: "Document intelligence", icon: FileSearch2, group: "Intelligence" },
  { key: "workflows", label: "Agent execution", icon: Workflow, group: "Intelligence" },
  { key: "financial", label: "COB financials", icon: WalletCards, group: "Coordination" },
  { key: "claims", label: "Pre-auth & claims", icon: ClipboardCheck, group: "Coordination" },
  { key: "audio", label: "Patient briefing", icon: Headphones, group: "Patient tools" },
];

const workflowOrder = ["Intake Agent", "Extraction Agent", "Validation Agent", "Policy Agent", "COB Agent", "Claims Agent", "Audit and Output Agent"];
const workflowStageKeys = ["intake", "extraction", "validation", "policy", "cob", "claims", "audit_output"] as const;
const extractionStorageKey = "duco.extractionIds.v1";
const workflowStorageKey = "duco.workflowIds.v1";

function storedIds(key: string): string[] {
  try {
    const raw = sessionStorage.getItem(key);
    const value: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(value) ? value.filter((id): id is string => typeof id === "string") : [];
  } catch {
    return [];
  }
}

function saveIds(key: string, ids: string[]) {
  try {
    sessionStorage.setItem(key, JSON.stringify(ids.slice(0, 40)));
  } catch {
    // The active page still works when session storage is disabled.
  }
}

function documentName(type: DocumentType) {
  return type.replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function formatCurrency(value: string | number | null | undefined, currency = "INR") {
  if (value === null || value === undefined || value === "") return "Not available";
  const amount = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency,
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  }).format(amount);
}

function formatInrFlowAmount(value: string | number) {
  const amount = typeof value === "number" ? value : Number(value);
  if (!Number.isFinite(amount)) return String(value);
  return new Intl.NumberFormat("en-IN", {
    style: "currency",
    currency: "INR",
    maximumFractionDigits: 2,
  }).format(amount);
}

function formatDate(value: string | null | undefined, withTime = false) {
  if (!value) return "Not provided";
  const date = new Date(value);
  if (Number.isNaN(date.getTime())) return value;
  return new Intl.DateTimeFormat("en-IN", {
    dateStyle: "medium",
    ...(withTime ? { timeStyle: "short" as const } : {}),
  }).format(date);
}

function readableStatus(value: string) {
  return value.toLowerCase().replaceAll("_", " ").replace(/\b\w/g, (letter) => letter.toUpperCase());
}

function statusVariant(status: string): "neutral" | "blue" | "green" | "amber" | "red" {
  if (["COMPLETED", "processed", "valid", "passed", "eligible"].includes(status)) return "green";
  if (status === "RUNNING") return "blue";
  if (["NEEDS_HUMAN_REVIEW", "POLICY_DATA_MISSING", "AWAITING_CLAIM_APPROVAL", "AWAITING_DOCUMENT_APPROVAL", "review_required"].includes(status)) return "amber";
  if (["REJECTED", "AUDIT_FAILED", "API_FAILURE", "ineligible"].includes(status)) return "red";
  return "neutral";
}

function amountValue(value: string | undefined) {
  const amount = Number(value);
  return Number.isFinite(amount) ? amount : 0;
}

function getFinancial(workflow: WorkflowResponse | undefined): FinancialBreakdown | undefined {
  return workflow?.state.generated_document?.financial_breakdown ?? workflow?.state.financial_result;
}

function getPatientName(workflow: WorkflowResponse) {
  return workflow.state.document?.patient_name || workflow.state.request?.patient_id || "Unnamed patient";
}

function getInsurerName(id: string | null | undefined, insurers: InsurerSummary[]) {
  if (!id) return "Not configured";
  return insurers.find((insurer) => insurer.insurer_id === id)?.insurer_name ?? id;
}

function getPlanName(id: string | null | undefined, insurers: InsurerSummary[]) {
  if (!id) return "Not configured";
  const insurer = insurers.find((item) => item.insurer_id === id);
  return insurer?.plan_name ?? insurer?.insurer_name ?? id;
}

function App() {
  const [page, setPage] = useState<PageKey>("overview");
  const [mobileNavOpen, setMobileNavOpen] = useState(false);
  const [health, setHealth] = useState<"loading" | "online" | "offline">("loading");
  const [insurers, setInsurers] = useState<InsurerSummary[]>([]);
  const [patientCoverages, setPatientCoverages] = useState<PatientCoverage[]>([]);
  const [insurerError, setInsurerError] = useState<string | null>(null);
  const [coverageError, setCoverageError] = useState<string | null>(null);
  const [healthError, setHealthError] = useState<string | null>(null);
  const [extractions, setExtractions] = useState<DocumentExtraction[]>([]);
  const [workflows, setWorkflows] = useState<WorkflowResponse[]>([]);
  const [sessionLoading, setSessionLoading] = useState(true);
  const [recordsError, setRecordsError] = useState<string | null>(null);

  const loadData = useCallback(async () => {
    setHealth("loading");
    setHealthError(null);
    setInsurerError(null);
    setCoverageError(null);
    const [healthResult, insurerResult, coverageResult] = await Promise.allSettled([
      api.health(),
      api.insurers(),
      api.patientCoverages(),
    ]);
    if (healthResult.status === "fulfilled") {
      setHealth(healthResult.value.status === "ok" ? "online" : "offline");
    } else {
      setHealth("offline");
      setHealthError(healthResult.reason instanceof Error ? healthResult.reason.message : "Health check failed.");
    }
    if (insurerResult.status === "fulfilled") {
      setInsurers(insurerResult.value);
    } else {
      setInsurers([]);
      setInsurerError(insurerResult.reason instanceof Error ? insurerResult.reason.message : "Could not load insurer plans.");
    }
    if (coverageResult.status === "fulfilled") {
      setPatientCoverages(coverageResult.value);
    } else {
      setPatientCoverages([]);
      setCoverageError(coverageResult.reason instanceof Error
        ? coverageResult.reason.message
        : "Could not load simulated patient coverage records.");
    }
  }, []);

  const reloadSessionRecords = useCallback(async () => {
    setSessionLoading(true);
    setRecordsError(null);
    const extractionIds = storedIds(extractionStorageKey);
    const workflowIds = storedIds(workflowStorageKey);
    const extractionResults = await Promise.allSettled(extractionIds.map((id) => api.getExtraction(id)));
    const workflowResults = await Promise.allSettled(workflowIds.map((id) => api.getWorkflow(id)));
    setExtractions(extractionResults.flatMap((result) => result.status === "fulfilled" ? [result.value] : []));
    setWorkflows(workflowResults.flatMap((result) => result.status === "fulfilled" ? [result.value] : []));
    const failed = [...extractionResults, ...workflowResults].filter((result) => result.status === "rejected").length;
    if (failed) setRecordsError(`${failed} saved session record${failed === 1 ? "" : "s"} could not be retrieved from the backend.`);
    setSessionLoading(false);
  }, []);

  useEffect(() => {
    void loadData();
    void reloadSessionRecords();
  }, [loadData, reloadSessionRecords]);

  const addExtraction = useCallback((extraction: DocumentExtraction) => {
    setExtractions((current) => [extraction, ...current.filter((item) => item.extraction_id !== extraction.extraction_id)]);
    saveIds(extractionStorageKey, [extraction.extraction_id, ...storedIds(extractionStorageKey).filter((id) => id !== extraction.extraction_id)]);
  }, []);

  const addWorkflow = useCallback((workflow: WorkflowResponse) => {
    setWorkflows((current) => [workflow, ...current.filter((item) => item.workflow_id !== workflow.workflow_id)]);
    saveIds(workflowStorageKey, [workflow.workflow_id, ...storedIds(workflowStorageKey).filter((id) => id !== workflow.workflow_id)]);
  }, []);

  const openPage = (nextPage: PageKey) => {
    setPage(nextPage);
    setMobileNavOpen(false);
  };

  const pageTitle = pageItems.find((item) => item.key === page)?.label ?? "Overview";

  return (
    <div className="min-h-screen">
      {mobileNavOpen ? (
        <button aria-label="Close navigation" className="fixed inset-0 z-30 bg-slate-950/30 lg:hidden" onClick={() => setMobileNavOpen(false)} />
      ) : null}
      <aside className={cn(
        "fixed inset-y-0 left-0 z-40 flex w-[260px] flex-col border-r border-slate-200/80 bg-white transition-transform duration-200 lg:translate-x-0",
        mobileNavOpen ? "translate-x-0" : "-translate-x-full",
      )}>
        <div className="flex h-[76px] items-center gap-3 border-b border-slate-100 px-5">
          <div className="grid h-10 w-10 place-items-center rounded-[14px] bg-gradient-to-br from-brand-600 to-brand-700 text-white shadow-sm shadow-brand-600/25">
            <HeartPulse size={22} strokeWidth={2.25} />
          </div>
          <div>
            <div className="font-display text-[17px] font-extrabold tracking-[-0.06em] text-ink">DuCO<span className="text-brand-600">.</span></div>
            <div className="mt-[-2px] text-[10px] font-semibold uppercase tracking-[0.16em] text-slate-400">Coordination workspace</div>
          </div>
          <button className="ml-auto grid h-8 w-8 place-items-center rounded-lg text-slate-400 hover:bg-slate-100 lg:hidden" aria-label="Close menu" onClick={() => setMobileNavOpen(false)}><X size={18} /></button>
        </div>
        <nav className="scrollbar-thin flex-1 overflow-y-auto px-3 py-5" aria-label="Main navigation">
          {["Workspace", "Intelligence", "Coordination", "Patient tools"].map((group) => (
            <div key={group} className="mb-5">
              <p className="mb-2 px-3 text-[10px] font-bold uppercase tracking-[0.16em] text-slate-400">{group}</p>
              <div className="space-y-1">
                {pageItems.filter((item) => item.group === group).map(({ key, label, icon: Icon }) => (
                  <button
                    key={key}
                    className={cn(
                      "group flex w-full items-center gap-3 rounded-xl px-3 py-2.5 text-left text-[13px] font-semibold transition-colors",
                      page === key ? "bg-brand-50 text-brand-700" : "text-slate-500 hover:bg-slate-50 hover:text-ink",
                    )}
                    aria-current={page === key ? "page" : undefined}
                    onClick={() => openPage(key)}
                  >
                    <Icon size={17} strokeWidth={page === key ? 2.2 : 1.8} className={page === key ? "text-brand-600" : "text-slate-400 group-hover:text-slate-600"} />
                    <span className="flex-1">{label}</span>
                    {key === "workflows" && workflows.some((item) => item.status.includes("AWAITING")) ? <span className="h-1.5 w-1.5 rounded-full bg-amber-500" aria-label="Approval needed" /> : null}
                  </button>
                ))}
              </div>
            </div>
          ))}
        </nav>
        <div className="border-t border-slate-100 p-4">
          <div className="rounded-2xl bg-slate-50 p-3.5">
            <div className="flex items-center gap-2">
              <span className={cn("h-2 w-2 rounded-full", health === "online" ? "bg-emerald-500" : health === "offline" ? "bg-rose-500" : "animate-pulse bg-amber-400")} />
              <span className="text-xs font-bold text-slate-700">Backend {health === "online" ? "connected" : health === "offline" ? "unavailable" : "checking"}</span>
            </div>
            <p className="mt-1.5 break-all text-[10px] leading-4 text-slate-400">{getApiBaseUrl()}</p>
            <button className="mt-2 text-[11px] font-semibold text-brand-700 hover:text-brand-900" onClick={() => void loadData()}>Refresh connection</button>
          </div>
          <div className="mt-3 flex items-center gap-2.5 px-1">
            <div className="grid h-8 w-8 place-items-center rounded-full bg-brand-100 text-brand-700"><UserRound size={15} /></div>
            <div className="min-w-0 flex-1">
              <p className="truncate text-xs font-bold text-slate-700">Care coordination</p>
              <p className="text-[10px] text-slate-400">Assessment workspace</p>
            </div>
            <MoreHorizontal size={17} className="text-slate-400" />
          </div>
        </div>
      </aside>

      <div className="min-h-screen lg:pl-[260px]">
        <header className="sticky top-0 z-20 flex h-[68px] items-center gap-3 border-b border-slate-200/80 bg-white/90 px-4 backdrop-blur-md sm:px-7">
          <button className="grid h-9 w-9 place-items-center rounded-xl text-slate-500 hover:bg-slate-100 lg:hidden" aria-label="Open navigation" onClick={() => setMobileNavOpen(true)}><Menu size={19} /></button>
          <div className="flex min-w-0 flex-1 items-center gap-2 text-sm text-slate-400">
            <span className="hidden sm:inline">DuCO-Agent</span><ChevronRight size={14} className="hidden sm:block" />
            <span className="truncate font-semibold text-ink">{pageTitle}</span>
          </div>
          <div className="hidden h-9 max-w-[250px] flex-1 items-center gap-2 rounded-xl border border-slate-200 bg-slate-50/70 px-3 sm:flex">
            <Search size={15} className="text-slate-400" />
            <span className="text-xs text-slate-400">Search this workspace</span>
            <span className="ml-auto rounded-md border border-slate-200 bg-white px-1.5 py-0.5 text-[9px] font-semibold text-slate-400">⌘ K</span>
          </div>
          <div className="flex items-center gap-2">
            <button className="relative grid h-9 w-9 place-items-center rounded-xl text-slate-500 hover:bg-slate-100" aria-label="Notifications"><Bell size={17} /><span className="absolute right-2 top-2 h-1.5 w-1.5 rounded-full bg-brand-500 ring-2 ring-white" /></button>
            <div className="hidden h-8 items-center gap-1.5 rounded-full border border-slate-200 px-2.5 text-[10px] font-bold text-slate-500 md:flex"><LockKeyhole size={12} /> Secure session</div>
          </div>
        </header>

        <main className="mx-auto max-w-[1500px] px-4 py-6 sm:px-7 sm:py-8">
          {healthError ? <div className="mb-5"><InlineError message={healthError} onRetry={() => void loadData()} /></div> : null}
          {insurerError && insurerError !== healthError ? <div className="mb-5"><InlineError message={insurerError} onRetry={() => void loadData()} /></div> : null}
          {coverageError ? <div className="mb-5"><InlineError message={coverageError} onRetry={() => void loadData()} /></div> : null}
          {recordsError ? <div className="mb-5"><InlineError message={recordsError} onRetry={() => void reloadSessionRecords()} /></div> : null}
          {page === "overview" ? <OverviewPage health={health} insurers={insurers} extractions={extractions} workflows={workflows} sessionLoading={sessionLoading} onNavigate={openPage} /> : null}
          {page === "patients" ? <PatientsPage insurers={insurers} workflows={workflows} sessionLoading={sessionLoading} onNavigate={openPage} /> : null}
          {page === "documents" ? <DocumentsPage extractions={extractions} insurers={insurers} patientCoverages={patientCoverages} coverageError={coverageError} onExtraction={addExtraction} onWorkflow={addWorkflow} onNavigate={openPage} /> : null}
          {page === "workflows" ? <WorkflowPage workflows={workflows} insurers={insurers} onUpdate={addWorkflow} onNavigate={openPage} /> : null}
          {page === "financial" ? <FinancialPage workflows={workflows} onNavigate={openPage} /> : null}
          {page === "claims" ? <ClaimsPage insurers={insurers} workflows={workflows} /> : null}
          {page === "audio" ? <AudioPage workflows={workflows} /> : null}
        </main>
        <footer className="mx-auto flex max-w-[1500px] flex-col gap-1 border-t border-slate-200/70 px-4 py-5 text-[10px] text-slate-400 sm:flex-row sm:items-center sm:justify-between sm:px-7">
          <span>DuCO-Agent · Healthcare coordination workspace</span>
          <span>Assessment environment · API-backed results only</span>
        </footer>
      </div>
    </div>
  );
}

function PageIntro({ eyebrow, title, description, action }: { eyebrow: string; title: string; description: string; action?: ReactNode }) {
  return (
    <div className="mb-6 flex flex-col gap-4 sm:flex-row sm:items-end sm:justify-between">
      <div>
        <p className="mb-1.5 text-[10px] font-extrabold uppercase tracking-[0.17em] text-brand-600">{eyebrow}</p>
        <h1 className="font-display text-[25px] font-extrabold tracking-[-0.045em] text-ink sm:text-[30px]">{title}</h1>
        <p className="mt-1.5 max-w-2xl text-sm leading-6 text-muted">{description}</p>
      </div>
      {action ? <div className="shrink-0">{action}</div> : null}
    </div>
  );
}

function MetricCard({ label, value, note, icon: Icon, tone = "blue" }: { label: string; value: string; note: string; icon: typeof UsersRound; tone?: "blue" | "green" | "amber" | "violet" }) {
  const tones = {
    blue: "bg-brand-50 text-brand-600",
    green: "bg-emerald-50 text-emerald-600",
    amber: "bg-amber-50 text-amber-700",
    violet: "bg-violet-50 text-violet-600",
  };
  return (
    <Card className="relative overflow-hidden">
      <CardContent className="flex items-start justify-between gap-3 pt-5">
        <div className="min-w-0">
          <p className="text-xs font-semibold text-slate-500">{label}</p>
          <p className="mt-2 font-display text-[25px] font-extrabold tracking-[-0.05em] text-ink">{value}</p>
          <p className="mt-1 text-[10px] leading-4 text-slate-400">{note}</p>
        </div>
        <div className={cn("grid h-10 w-10 shrink-0 place-items-center rounded-xl", tones[tone])}><Icon size={19} /></div>
      </CardContent>
    </Card>
  );
}

function OverviewPage({ health, insurers, extractions, workflows, sessionLoading, onNavigate }: {
  health: "loading" | "online" | "offline";
  insurers: InsurerSummary[];
  extractions: DocumentExtraction[];
  workflows: WorkflowResponse[];
  sessionLoading: boolean;
  onNavigate: (page: PageKey) => void;
}) {
  const people = useMemo(() => new Set(workflows.map((workflow) => workflow.state.request?.patient_id).filter(Boolean)).size, [workflows]);
  const pending = workflows.filter((workflow) => workflow.status.startsWith("AWAITING")).length;
  const values = workflows.map(getFinancial).filter((item): item is FinancialBreakdown => Boolean(item));
  const totalProcessed = values.length ? values.reduce((sum, item) => sum + amountValue(item.billed_amount), 0) : null;

  return (
    <div className="animate-in">
      <div className="mb-6 overflow-hidden rounded-[24px] bg-gradient-to-r from-[#11385f] via-[#174d82] to-[#1d68aa] px-6 py-6 text-white shadow-lg shadow-brand-900/10 sm:px-8 sm:py-7">
        <div className="flex flex-col justify-between gap-5 md:flex-row md:items-center">
          <div className="max-w-2xl">
            <div className="mb-3 inline-flex items-center gap-2 rounded-full border border-white/15 bg-white/10 px-2.5 py-1 text-[10px] font-semibold text-blue-100">
              <span className="h-1.5 w-1.5 rounded-full bg-emerald-300" /> CARE COORDINATION · LIVE WORKSPACE
            </div>
            <h1 className="font-display text-[25px] font-extrabold leading-tight tracking-[-0.045em] sm:text-[31px]">A clearer path through<br className="hidden sm:block" /> complex coverage.</h1>
            <p className="mt-2 max-w-xl text-xs leading-5 text-blue-100/80 sm:text-sm">Coordinate documentation, coverage, and human-approved claims in one transparent workspace.</p>
          </div>
          <div className="flex flex-wrap gap-2.5">
            <Button className="bg-white text-brand-800 hover:bg-blue-50" onClick={() => onNavigate("documents")}><CloudUpload size={15} /> Upload document</Button>
            <Button variant="ghost" className="border border-white/20 text-white hover:bg-white/10 hover:text-white" onClick={() => onNavigate("workflows")}><Workflow size={15} /> View workflows</Button>
          </div>
        </div>
        <div className="mt-6 grid grid-cols-2 gap-3 border-t border-white/15 pt-4 sm:grid-cols-4">
          <HeroFact value={health === "online" ? "Connected" : health === "offline" ? "Offline" : "Checking"} label="FastAPI service" online={health === "online"} />
          <HeroFact value={`${insurers.length}`} label="Configured plans" />
          <HeroFact value={`${pending}`} label="Awaiting review" />
          <HeroFact value={workflows.length ? `${workflows.length}` : "—"} label="Session workflows" />
        </div>
      </div>

      <div className="grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
        <MetricCard label="Patient records" value={sessionLoading ? "…" : `${people}`} note="Derived from retrieved workflows" icon={UsersRound} />
        <MetricCard label="Documents processed" value={sessionLoading ? "…" : `${extractions.length}`} note="Saved extraction records in this session" icon={FileCheck2} tone="green" />
        <MetricCard label="Human checkpoints" value={sessionLoading ? "…" : `${pending}`} note="Claim or output approval is pending" icon={ShieldCheck} tone="amber" />
        <MetricCard label="Billed amount analyzed" value={totalProcessed === null ? "—" : formatCurrency(totalProcessed)} note={values.length ? "Sum of available COB workflow breakdowns" : "Available after a workflow calculates COB"} icon={Activity} tone="violet" />
      </div>

      <div className="mt-5 grid gap-5 xl:grid-cols-[1.4fr_0.9fr]">
        <Card>
          <CardHeader>
            <div><CardTitle>Recent activity</CardTitle><CardDescription>Latest real document and agent workflow records.</CardDescription></div>
            <Button size="sm" variant="ghost" onClick={() => onNavigate("workflows")}>See all <ArrowRight size={14} /></Button>
          </CardHeader>
          <CardContent>
            {sessionLoading ? <LoadingState label="Restoring saved session records…" /> : workflows.length ? (
              <div className="divide-y divide-slate-100">
                {workflows.slice(0, 5).map((workflow) => (
                  <div key={workflow.workflow_id} className="flex items-center gap-3 py-3 first:pt-0 last:pb-0">
                    <div className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-brand-50 text-brand-600"><Workflow size={16} /></div>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-xs font-bold text-slate-700">{getPatientName(workflow)}</p>
                      <p className="mt-0.5 truncate text-[10px] text-slate-400">{workflow.state.document?.file_name ?? workflow.workflow_id} · {formatDate(workflow.updated_at, true)}</p>
                    </div>
                    <Badge variant={statusVariant(workflow.status)}>{readableStatus(workflow.status)}</Badge>
                  </div>
                ))}
              </div>
            ) : (
              <EmptyState title="Your workspace is ready" description="Upload a patient document to start a real extraction and coordination workflow." icon={<FileText size={19} />} action={<Button size="sm" onClick={() => onNavigate("documents")}>Upload a document <ArrowRight size={14} /></Button>} />
            )}
          </CardContent>
        </Card>
        <Card>
          <CardHeader><div><CardTitle>Coordination pipeline</CardTitle><CardDescription>Backend agent sequence and human review gates.</CardDescription></div><Badge variant="blue"><Sparkles size={11} /> LangGraph</Badge></CardHeader>
          <CardContent>
            <div className="space-y-1">
              {workflowOrder.map((agent, index) => (
                <div key={agent} className="flex items-center gap-3">
                  <div className={cn("grid h-7 w-7 shrink-0 place-items-center rounded-full text-[10px] font-bold", index === 4 ? "bg-violet-50 text-violet-700" : index === 5 || index === 6 ? "bg-amber-50 text-amber-700" : "bg-slate-100 text-slate-500")}>{index + 1}</div>
                  <div className="flex min-h-[34px] flex-1 items-center justify-between border-b border-slate-100 text-xs last:border-0">
                    <span className="font-semibold text-slate-600">{agent.replace(" Agent", "")}</span>
                    {index === 4 || index === 5 || index === 6 ? <span className="text-[9px] font-semibold uppercase tracking-wide text-slate-400">{index === 4 ? "Deterministic COB" : index === 5 ? "Human gate" : "Human gate"}</span> : null}
                  </div>
                </div>
              ))}
            </div>
            <p className="mt-4 rounded-xl bg-slate-50 px-3 py-2.5 text-[10px] leading-4 text-slate-500">The API pauses before claim submission and final document generation. Agent steps are not marked complete until returned in a workflow record.</p>
          </CardContent>
        </Card>
      </div>
      <div className="mt-5 rounded-2xl border border-brand-100 bg-brand-50/70 px-4 py-3 text-xs leading-5 text-brand-900 sm:px-5">
        <span className="font-bold">Data transparency:</span> This dashboard does not invent patient records, claim outcomes, or insurer approvals. Metrics reflect session records returned by the configured FastAPI service.
      </div>
    </div>
  );
}

function HeroFact({ value, label, online = false }: { value: string; label: string; online?: boolean }) {
  return <div><p className="flex items-center gap-1.5 font-display text-sm font-bold">{online ? <CheckCircle2 size={14} className="text-emerald-300" /> : null}{value}</p><p className="mt-0.5 text-[10px] text-blue-100/65">{label}</p></div>;
}

function PatientsPage({ insurers, workflows, sessionLoading, onNavigate }: {
  insurers: InsurerSummary[];
  workflows: WorkflowResponse[];
  sessionLoading: boolean;
  onNavigate: (page: PageKey) => void;
}) {
  const patients = useMemo(() => {
    const grouped = new Map<string, WorkflowResponse>();
    for (const workflow of workflows) {
      const id = workflow.state.request?.patient_id;
      if (id && !grouped.has(id)) grouped.set(id, workflow);
    }
    return [...grouped.values()];
  }, [workflows]);

  return (
    <div className="animate-in">
      <PageIntro eyebrow="Workspace / patient records" title="Patients & coverage" description="Patient and policy details surfaced from real workflow records. The API does not expose a standalone patient directory." action={<Button onClick={() => onNavigate("documents")}><CloudUpload size={15} /> Add patient document</Button>} />
      <div className="mb-5 grid gap-4 sm:grid-cols-3">
        <MetricCard label="Linked patients" value={`${patients.length}`} note="Distinct patient IDs in retrieved workflows" icon={UsersRound} />
        <MetricCard label="Primary plans" value={`${patients.filter((item) => item.state.policy_data?.primary).length}`} note="Policy data returned by insurer checks" icon={Shield} tone="green" />
        <MetricCard label="Secondary plans" value={`${patients.filter((item) => item.state.policy_data?.secondary).length}`} note="Secondary benefits returned in workflow" icon={Building2} tone="violet" />
      </div>
      <Card>
        <CardHeader><div><CardTitle>Patient coverage records</CardTitle><CardDescription>Coverage roles, insurer identity, and eligibility results from each workflow.</CardDescription></div><Badge variant="neutral">{patients.length} records</Badge></CardHeader>
        <CardContent>
          {sessionLoading ? <LoadingState label="Loading patient workflow records…" /> : patients.length ? (
            <div className="space-y-4">
              {patients.map((workflow) => {
                const request = workflow.state.request;
                const primary = workflow.state.policy_data?.primary;
                const secondary = workflow.state.policy_data?.secondary;
                const primaryInsurer = insurers.find((item) => item.insurer_id === request?.primary_insurer_id);
                const secondaryInsurer = insurers.find((item) => item.insurer_id === request?.secondary_insurer_id);
                return (
                  <article key={workflow.workflow_id} className="overflow-hidden rounded-2xl border border-slate-200">
                    <div className="flex flex-col gap-3 bg-slate-50/70 px-4 py-4 sm:flex-row sm:items-center sm:justify-between sm:px-5">
                      <div className="flex items-center gap-3">
                        <div className="grid h-10 w-10 place-items-center rounded-full bg-brand-100 text-brand-700"><UserRound size={18} /></div>
                        <div>
                          <h3 className="font-display text-sm font-bold text-ink">{getPatientName(workflow)}</h3>
                          <p className="mt-0.5 text-[10px] text-slate-500">Patient ID: {request?.patient_id ?? "Not returned"} · Member ID: {request?.member_id ?? "Not returned"}</p>
                        </div>
                      </div>
                      <div className="flex items-center gap-2"><Badge variant={statusVariant(workflow.status)}>{readableStatus(workflow.status)}</Badge><span className="text-[10px] text-slate-400">{formatDate(workflow.updated_at)}</span></div>
                    </div>
                    <div className="grid gap-3 p-4 sm:grid-cols-2 sm:p-5">
                      <CoveragePlan role="Primary" insurer={primaryInsurer} insurerId={request?.primary_insurer_id} coverage={primary?.benefits} eligibility={primary?.eligibility} rules={primary?.authorization} />
                      <CoveragePlan role="Secondary" insurer={secondaryInsurer} insurerId={request?.secondary_insurer_id} coverage={secondary?.benefits} eligibility={secondary?.eligibility} rules={secondary?.authorization} absent={!request?.secondary_enabled} />
                    </div>
                    {!workflow.state.policy_data ? <div className="border-t border-amber-100 bg-amber-50/70 px-4 py-3 text-[11px] text-amber-800 sm:px-5"><span className="font-bold">Policy details not returned.</span> This workflow may have paused during document validation or insurer checks; no coverage is inferred.</div> : null}
                  </article>
                );
              })}
            </div>
          ) : (
            <EmptyState title="No linked patient records yet" description="Patient details are associated with a workflow request. Upload a document and start a workflow to populate this view from backend responses." icon={<UsersRound size={20} />} action={<Button size="sm" onClick={() => onNavigate("documents")}>Go to document intake <ArrowRight size={14} /></Button>} />
          )}
        </CardContent>
      </Card>
    </div>
  );
}

function CoveragePlan({ role, insurer, insurerId, coverage, eligibility, rules, absent = false }: {
  role: "Primary" | "Secondary";
  insurer?: InsurerSummary;
  insurerId?: string | null;
  coverage?: BenefitsResponse;
  eligibility?: EligibilityResponse;
  rules?: PreAuthorizationRulesResponse;
  absent?: boolean;
}) {
  return (
    <div className={cn("rounded-xl border p-4", role === "Primary" ? "border-brand-100 bg-brand-50/40" : "border-slate-200 bg-white")}>
      <div className="flex items-center justify-between gap-2">
        <span className="flex items-center gap-2 text-[10px] font-extrabold uppercase tracking-[0.1em] text-slate-500"><span className={cn("h-1.5 w-1.5 rounded-full", role === "Primary" ? "bg-brand-500" : "bg-violet-500")} /> {role} policy</span>
        {eligibility ? <Badge variant={eligibility.eligible ? "green" : "red"}>{eligibility.eligible ? "Eligible" : "Ineligible"}</Badge> : null}
      </div>
      {absent ? (
        <p className="mt-3 text-xs text-slate-400">No secondary policy was selected for this workflow.</p>
      ) : (
        <>
          <h4 className="mt-2 font-display text-sm font-bold text-ink">{insurer?.insurer_name ?? insurerId ?? "Policy not configured"}</h4>
          <p className="mt-0.5 text-[10px] text-slate-500">{coverage?.plan_id ?? insurer?.plan_id ?? "Plan information not returned"}{insurer?.plan_name ? ` · ${insurer.plan_name}` : ""}</p>
          {coverage ? (
            <div className="mt-3 grid grid-cols-2 gap-2 border-t border-slate-200/70 pt-3">
              <PlanFact label="Deductible remaining" value={formatCurrency(coverage.deductible_remaining, coverage.currency)} />
              <PlanFact label="Coinsurance" value={`${(Number(coverage.coinsurance_rate) * 100).toFixed(0)}%`} />
              <PlanFact label="OOP remaining" value={formatCurrency(coverage.out_of_pocket_remaining, coverage.currency)} />
              <PlanFact label="Pre-auth codes" value={rules?.required_service_codes.join(", ") || "None returned"} />
            </div>
          ) : <p className="mt-3 text-[10px] text-slate-400">Benefits have not been returned for this policy.</p>}
        </>
      )}
    </div>
  );
}

function PlanFact({ label, value }: { label: string; value: string }) {
  return <div className="min-w-0"><p className="text-[9px] font-semibold uppercase tracking-wide text-slate-400">{label}</p><p className="mt-1 break-words text-[11px] font-bold text-slate-700">{value}</p></div>;
}

function DocumentsPage({ extractions, insurers, patientCoverages, coverageError, onExtraction, onWorkflow, onNavigate }: {
  extractions: DocumentExtraction[];
  insurers: InsurerSummary[];
  patientCoverages: PatientCoverage[];
  coverageError: string | null;
  onExtraction: (extraction: DocumentExtraction) => void;
  onWorkflow: (workflow: WorkflowResponse) => void;
  onNavigate: (page: PageKey) => void;
}) {
  const [selectedId, setSelectedId] = useState(extractions[0]?.extraction_id ?? "");
  const [uploading, setUploading] = useState(false);
  const [uploadError, setUploadError] = useState<string | null>(null);
  const [dragging, setDragging] = useState(false);
  const [busyFile, setBusyFile] = useState("");
  const [documentType, setDocumentType] = useState<DocumentType | "">("");
  const fileInput = useRef<HTMLInputElement>(null);
  const selected = extractions.find((item) => item.extraction_id === selectedId) ?? extractions[0];

  useEffect(() => {
    if (!selectedId && extractions[0]) setSelectedId(extractions[0].extraction_id);
  }, [extractions, selectedId]);

  const upload = async (file?: File) => {
    if (!file) return;
    setUploadError(null);
    const allowed = ["application/pdf", "image/png", "image/jpeg"];
    if (!allowed.includes(file.type) && !/\.(pdf|png|jpe?g)$/i.test(file.name)) {
      setUploadError("Choose a PDF, PNG, or JPG document.");
      return;
    }
    if (file.size > 15 * 1024 * 1024) {
      setUploadError("This file exceeds the backend upload limit of 15 MB.");
      return;
    }
    setUploading(true);
    setBusyFile(file.name);
    try {
      const result = await api.uploadDocument(file, documentType || undefined);
      onExtraction(result);
      setSelectedId(result.extraction_id);
      setDocumentType("");
    } catch (error) {
      setUploadError(error instanceof Error ? error.message : "Document extraction failed.");
    } finally {
      setUploading(false);
      setBusyFile("");
      if (fileInput.current) fileInput.current.value = "";
    }
  };

  const handleDrop = (event: DragEvent<HTMLDivElement>) => {
    event.preventDefault();
    setDragging(false);
    void upload(event.dataTransfer.files[0]);
  };

  return (
    <div className="animate-in">
      <PageIntro eyebrow="Intelligence / intake" title="Document intelligence" description="Upload a clinical or billing document for structured extraction, evidence checks, and validation status." />
      <div className="grid gap-5 xl:grid-cols-[0.85fr_1.15fr]">
        <div className="space-y-5">
          <Card>
            <CardHeader><div><CardTitle>Secure document intake</CardTitle><CardDescription>PDF, PNG, or JPG · 15 MB maximum</CardDescription></div><Badge variant="blue"><ShieldCheck size={11} /> Local API</Badge></CardHeader>
            <CardContent>
              <div
                onDragOver={(event) => { event.preventDefault(); setDragging(true); }}
                onDragLeave={() => setDragging(false)}
                onDrop={handleDrop}
                className={cn("rounded-2xl border-2 border-dashed px-5 py-8 text-center transition-colors", dragging ? "border-brand-500 bg-brand-50" : "border-slate-200 bg-slate-50/70")}
              >
                <div className="mx-auto grid h-12 w-12 place-items-center rounded-2xl bg-white text-brand-600 shadow-sm"><CloudUpload size={22} /></div>
                <p className="mt-3 text-sm font-bold text-slate-700">{uploading ? "Extracting document…" : "Drop a document here"}</p>
                <p className="mt-1 text-[11px] text-slate-400">or browse files from your device</p>
                <input ref={fileInput} className="sr-only" type="file" accept=".pdf,.png,.jpg,.jpeg,application/pdf,image/png,image/jpeg" aria-label="Choose PDF, PNG, or JPG document" onChange={(event: ChangeEvent<HTMLInputElement>) => void upload(event.target.files?.[0])} />
                <Button className="mt-4" disabled={uploading} onClick={() => fileInput.current?.click()}>{uploading ? <LoaderCircle size={15} className="animate-spin" /> : <FileImage size={15} />}{uploading ? `Processing ${busyFile}` : "Choose document"}</Button>
              </div>
              {uploadError ? <div className="mt-3"><InlineError message={uploadError} /></div> : null}
              <div className="mt-4">
                <FieldLabel htmlFor="documentType">Document type <span className="font-normal text-slate-400">(optional, backend can identify)</span></FieldLabel>
                <select id="documentType" className={inputClassName} value={documentType} onChange={(event) => setDocumentType(event.target.value as DocumentType | "")}>
                  <option value="">Detect from document</option>
                  <option value="pt_invoice">Physiotherapy invoice</option>
                  <option value="mri_report">MRI report</option>
                  <option value="surgical_estimate">Surgical estimate</option>
                </select>
              </div>
              <div className="mt-4 flex gap-2 rounded-xl border border-slate-100 bg-white px-3 py-2.5">
                <LockKeyhole size={14} className="mt-0.5 shrink-0 text-emerald-600" />
                <p className="text-[10px] leading-4 text-slate-500">Files are sent to the configured backend. If Tesseract is unavailable or image text conflicts, Gemini vision may transcribe the image; those fields are flagged for human verification. Results come directly from the backend.</p>
              </div>
            </CardContent>
          </Card>
          <Card>
            <CardHeader><div><CardTitle>Recent extractions</CardTitle><CardDescription>Saved extraction IDs from this browser session.</CardDescription></div><Badge>{extractions.length} documents</Badge></CardHeader>
            <CardContent>
              {extractions.length ? <div className="max-h-[300px] space-y-2 overflow-auto pr-1 scrollbar-thin">{extractions.map((item) => (
                <button key={item.extraction_id} className={cn("flex w-full items-center gap-3 rounded-xl border p-3 text-left transition-colors", (selected?.extraction_id === item.extraction_id) ? "border-brand-200 bg-brand-50/60" : "border-slate-100 bg-white hover:bg-slate-50")} onClick={() => setSelectedId(item.extraction_id)}>
                  <div className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-slate-100 text-slate-500"><FileText size={16} /></div>
                  <div className="min-w-0 flex-1"><p className="truncate text-xs font-bold text-slate-700">{item.file_name}</p><p className="mt-0.5 truncate text-[10px] text-slate-400">{documentName(item.document_type)} · {formatDate(item.created_at)}</p></div>
                  <Badge variant={statusVariant(item.validation_status)}>{readableStatus(item.validation_status)}</Badge>
                </button>
              ))}</div> : <EmptyState title="No documents processed" description="After uploading, saved extraction records will appear here." icon={<FileText size={20} />} />}
            </CardContent>
          </Card>
        </div>

        <div className="space-y-5">
          {selected ? <ExtractionDetails extraction={selected} extractions={extractions} insurers={insurers} patientCoverages={patientCoverages} coverageError={coverageError} onExtraction={onExtraction} onWorkflow={onWorkflow} onNavigate={onNavigate} /> : (
            <Card><EmptyState title="Extraction details will appear here" description="Upload a supported document to inspect fields and validation checks returned by the backend." icon={<FileSearch2 size={20} />} /></Card>
          )}
          <Card>
            <CardHeader><div><CardTitle>Processing stages</CardTitle><CardDescription>Document and workflow states remain separate.</CardDescription></div><BookOpenCheck size={17} className="text-brand-500" /></CardHeader>
            <CardContent>
              <div className="grid gap-3 sm:grid-cols-3">
                <StageCard step="01" title="Extract" detail="Text, fields, and services" />
                <StageCard step="02" title="Validate" detail="Missing data & confidence" />
                <StageCard step="03" title="Coordinate" detail="Policy and COB workflow" />
              </div>
              <p className="mt-4 text-[10px] leading-4 text-slate-400">A successful extraction does not mean coverage or a claim has been approved.</p>
            </CardContent>
          </Card>
        </div>
      </div>
    </div>
  );
}

function StageCard({ step, title, detail }: { step: string; title: string; detail: string }) {
  return <div className="rounded-xl border border-slate-100 bg-slate-50/60 p-3"><span className="text-[9px] font-extrabold tracking-[0.12em] text-brand-600">{step}</span><p className="mt-1 text-xs font-bold text-slate-700">{title}</p><p className="mt-1 text-[10px] leading-4 text-slate-400">{detail}</p></div>;
}

function ExtractionDetails({ extraction, extractions, insurers, patientCoverages, coverageError, onExtraction, onWorkflow, onNavigate }: {
  extraction: DocumentExtraction;
  extractions: DocumentExtraction[];
  insurers: InsurerSummary[];
  patientCoverages: PatientCoverage[];
  coverageError: string | null;
  onExtraction: (extraction: DocumentExtraction) => void;
  onWorkflow: (workflow: WorkflowResponse) => void;
  onNavigate: (page: PageKey) => void;
}) {
  const [workflowOpen, setWorkflowOpen] = useState(false);
  const [reviewOpen, setReviewOpen] = useState(extraction.validation_status === "review_required");
  const workflowType = extraction.document_type === "surgical_estimate"
    ? "pre_authorization"
    : extraction.document_type === "pt_invoice"
      ? "reimbursement"
      : null;
  return (
    <Card>
      <CardHeader>
        <div className="min-w-0"><CardTitle>Extracted document fields</CardTitle><CardDescription className="truncate">{extraction.file_name} · {documentName(extraction.document_type)} · {formatDate(extraction.created_at)}</CardDescription></div>
        <Badge variant={statusVariant(extraction.validation_status)}>{extraction.validation_status === "valid" ? <CheckCircle2 size={12} /> : <CircleAlert size={12} />}{readableStatus(extraction.validation_status)}</Badge>
      </CardHeader>
      <CardContent>
        <div className={cn("mb-4 rounded-xl border px-3.5 py-3", extraction.validation_status === "valid" ? "border-emerald-100 bg-emerald-50/60" : "border-amber-100 bg-amber-50/70")}>
          <div className="flex items-center justify-between gap-3">
            <div><p className="text-xs font-bold text-slate-700">Extraction confidence</p><p className="mt-0.5 text-[10px] text-slate-500">Method: {readableStatus(extraction.extraction_method)}</p></div>
            <span className="font-display text-sm font-extrabold text-ink">{(extraction.extraction_confidence * 100).toFixed(0)}%</span>
          </div>
          <div className="mt-2 h-1.5 overflow-hidden rounded-full bg-white"><div className="h-full rounded-full bg-brand-500" style={{ width: `${Math.min(100, Math.max(0, extraction.extraction_confidence * 100))}%` }} /></div>
        </div>
        {extraction.extraction_warnings.map((warning) => <div key={warning} className="mb-3 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-3 text-[10px] leading-4 text-amber-900" role="alert">{warning}</div>)}
        {extraction.validation_status === "review_required" ? (
          <div className="mb-4 rounded-xl border border-amber-200 bg-amber-50 px-3.5 py-3 text-xs text-amber-900" role="status">
            <p className="font-bold">Human review required</p>
            <ul className="mt-1 list-inside list-disc space-y-0.5 text-[10px] leading-4">{(extraction.missing_fields.length ? extraction.missing_fields : extraction.validation_issues).map((issue) => <li key={issue}>{issue}</li>)}</ul>
          </div>
        ) : null}
        <div className="grid gap-x-4 gap-y-4 sm:grid-cols-2">
          <DataField label="Patient" value={extraction.patient_name} />
          <DataField label="Clinic / facility" value={extraction.clinic_name} />
          <DataField label="Document date" value={formatDate(extraction.document_date)} />
          <DataField label="Report date" value={formatDate(extraction.report_date)} />
          <DataField label="Diagnosis" value={extraction.diagnosis} />
          <DataField label="Total amount" value={extraction.total_amount ? formatCurrency(extraction.total_amount) : null} />
        </div>
        <p className="mt-3 text-[10px] text-slate-400">Source document: {extraction.file_name}. Missing fields remain blank; inferred codes are labelled separately from explicitly quoted codes.</p>
        {extraction.medical_findings.length ? <div className="mt-4 border-t border-slate-100 pt-4"><p className="mb-2 text-[10px] font-extrabold uppercase tracking-wider text-slate-400">Medical findings</p><ul className="space-y-1.5">{extraction.medical_findings.map((item, index) => <li className="flex gap-2 text-xs leading-5 text-slate-600" key={`${index}-${item}`}><span className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-brand-500" />{item}</li>)}</ul></div> : null}
        {extraction.document_notes?.length ? <div className="mt-4 border-t border-slate-100 pt-4"><p className="mb-2 text-[10px] font-extrabold uppercase tracking-wider text-slate-400">Document notes · verify against source</p><ul className="space-y-1.5">{extraction.document_notes.map((item, index) => <li className="flex gap-2 text-xs leading-5 text-slate-600" key={`${index}-${item}`}><span className="mt-[7px] h-1 w-1 shrink-0 rounded-full bg-amber-500" />{item}</li>)}</ul></div> : null}
        {extraction.services.length ? (
          <div className="mt-4 overflow-hidden rounded-xl border border-slate-100">
            <div className="grid grid-cols-[1fr_auto] bg-slate-50 px-3 py-2 text-[9px] font-bold uppercase tracking-wider text-slate-400"><span>Extracted services</span><span>Amount</span></div>
            {extraction.services.map((service, index) => <div key={`${service.description}-${index}`} className="grid grid-cols-[1fr_auto] gap-3 border-t border-slate-100 px-3 py-2.5 text-xs"><div><p className="font-semibold text-slate-700">{service.description}</p><p className="mt-0.5 text-[10px] text-slate-400">{service.service_date ? formatDate(service.service_date) : "Date not stated"}{service.cpt_code ? ` · CPT ${service.cpt_code} (${service.cpt_code_origin ?? "origin not provided"})` : ""}</p></div><span className="font-bold text-slate-700">{service.amount ? formatCurrency(service.amount) : "—"}</span></div>)}
          </div>
        ) : null}
        {extraction.validation_issues.length && extraction.validation_status === "valid" ? <p className="mt-3 text-[10px] text-amber-700">Validation notes: {extraction.validation_issues.join("; ")}</p> : null}
        <div className="mt-5 flex flex-wrap items-center gap-2 border-t border-slate-100 pt-4">
          <Button size="sm" variant="secondary" onClick={() => setReviewOpen((open) => !open)}><FileCheck2 size={14} /> {reviewOpen ? "Close human review" : "Edit extracted fields"}</Button>
          {workflowType ? <Button size="sm" onClick={() => setWorkflowOpen((open) => !open)}><Workflow size={14} /> {workflowOpen ? "Close workflow form" : workflowType === "pre_authorization" ? "Start pre-authorization" : "Start reimbursement"}</Button> : <span className="text-[10px] text-slate-500">Clinical evidence only — link this MRI to the matching patient's surgical estimate.</span>}
          {extraction.validation_status === "review_required" ? <Badge variant="amber"><CircleAlert size={11} /> Review before claim actions</Badge> : <span className="text-[10px] text-slate-400">Coverage checks still require insurer and member details.</span>}
        </div>
        {reviewOpen ? <HumanReviewForm extraction={extraction} onSubmit={async (request) => {
          const updated = await api.reviewExtraction(extraction.extraction_id, request);
          onExtraction(updated);
          return `Saved. Validation is ${readableStatus(updated.validation_status)}; human review is ${readableStatus(updated.human_review_status)}.`;
        }} /> : null}
        {workflowOpen && workflowType ? <WorkflowStartForm extraction={extraction} extractions={extractions} insurers={insurers} patientCoverages={patientCoverages} coverageError={coverageError} workflowType={workflowType} onWorkflow={(workflow) => { onWorkflow(workflow); onNavigate("workflows"); }} /> : null}
      </CardContent>
    </Card>
  );
}

function DataField({ label, value }: { label: string; value: string | null | undefined }) {
  return <div className="min-w-0"><p className="text-[9px] font-extrabold uppercase tracking-wider text-slate-400">{label}</p><p className="mt-1 break-words text-xs font-semibold text-slate-700">{value || "Not extracted"}</p></div>;
}

function HumanReviewForm({ extraction, onSubmit }: {
  extraction: DocumentExtraction;
  onSubmit: (request: DocumentReviewRequest) => Promise<string>;
}) {
  const [patientName, setPatientName] = useState(extraction.patient_name ?? "");
  const [clinicName, setClinicName] = useState(extraction.clinic_name ?? "");
  const [documentDate, setDocumentDate] = useState(extraction.document_date ?? "");
  const [reportDate, setReportDate] = useState(extraction.report_date ?? "");
  const [diagnosis, setDiagnosis] = useState(extraction.diagnosis ?? "");
  const [findings, setFindings] = useState(extraction.medical_findings.join("\n"));
  const [documentNotes, setDocumentNotes] = useState((extraction.document_notes ?? []).join("\n"));
  const [serviceDates, setServiceDates] = useState(extraction.service_dates.join(", "));
  const [totalAmount, setTotalAmount] = useState(extraction.total_amount ?? "");
  const [services, setServices] = useState<ExtractedService[]>(extraction.services.map((service) => ({ ...service })));
  const [busy, setBusy] = useState(false);
  const [feedback, setFeedback] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const uncertain = new Set([...extraction.missing_fields, ...extraction.validation_issues]);

  useEffect(() => {
    setPatientName(extraction.patient_name ?? "");
    setClinicName(extraction.clinic_name ?? "");
    setDocumentDate(extraction.document_date ?? "");
    setReportDate(extraction.report_date ?? "");
    setDiagnosis(extraction.diagnosis ?? "");
    setFindings(extraction.medical_findings.join("\n"));
    setDocumentNotes((extraction.document_notes ?? []).join("\n"));
    setServiceDates(extraction.service_dates.join(", "));
    setTotalAmount(extraction.total_amount ?? "");
    setServices(extraction.services.map((service) => ({ ...service })));
  }, [extraction]);

  const submit = async (decision: DocumentReviewRequest["decision"]) => {
    setBusy(true);
    setFeedback(null);
    setError(null);
    const request: DocumentReviewRequest = {
      decision,
      patient_name: patientName.trim() || null,
      clinic_name: clinicName.trim() || null,
      document_date: documentDate || null,
      report_date: reportDate || null,
      diagnosis: diagnosis.trim() || null,
      medical_findings: findings.split(/\r?\n/).map((value) => value.trim()).filter(Boolean),
      document_notes: documentNotes.split(/\r?\n/).map((value) => value.trim()).filter(Boolean),
      service_dates: serviceDates.split(",").map((value) => value.trim()).filter(Boolean),
      total_amount: totalAmount.trim() || null,
      services: services.map((service, index) => ({
        ...service,
        service_date: service.service_date || null,
        amount: service.amount || null,
        cpt_code: service.cpt_code?.trim() || null,
        cpt_code_origin: service.cpt_code !== extraction.services[index]?.cpt_code
          ? (service.cpt_code?.trim() ? "human_corrected" : null)
          : service.cpt_code_origin,
      })),
    };
    try {
      setFeedback(await onSubmit(request));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not save document review.");
    } finally {
      setBusy(false);
    }
  };

  const updateService = (index: number, patch: Partial<ExtractedService>) => {
    setServices((current) => current.map((service, itemIndex) => itemIndex === index ? { ...service, ...patch } : service));
  };

  const fieldClass = (field: string) => cn(
    inputClassName,
    (uncertain.has(field) || field === "total_amount" && extraction.validation_issues.some((issue) => issue.includes("Line-item amounts")))
      && "border-amber-400 bg-amber-50/50",
  );

  return (
    <div className="mt-4 rounded-2xl border border-amber-200 bg-amber-50/40 p-4">
      <div className="mb-3 flex items-start gap-2"><ShieldCheck size={16} className="mt-0.5 text-amber-700" /><div><p className="text-xs font-bold text-amber-950">Human review · {extraction.file_name}</p><p className="mt-1 text-[10px] leading-4 text-amber-800">Approval is required for uncertain or missing fields. Correct only from the source document; incomplete or inconsistent values cannot be approved.</p></div></div>
      {(extraction.missing_fields.length || extraction.validation_issues.length) ? <p className="mb-3 text-[10px] text-amber-900">Review reasons: {[...extraction.missing_fields, ...extraction.validation_issues].join("; ")}</p> : null}
      <div className="grid gap-3 sm:grid-cols-2">
        <div><FieldLabel htmlFor="reviewPatient">Patient</FieldLabel><input id="reviewPatient" className={fieldClass("patient_name")} value={patientName} onChange={(event) => setPatientName(event.target.value)} /></div>
        <div><FieldLabel htmlFor="reviewClinic">Clinic / facility</FieldLabel><input id="reviewClinic" className={fieldClass("clinic_name")} value={clinicName} onChange={(event) => setClinicName(event.target.value)} /></div>
        <div><FieldLabel htmlFor="reviewDocumentDate">Document date</FieldLabel><input id="reviewDocumentDate" type="date" className={fieldClass("document_date")} value={documentDate} onChange={(event) => setDocumentDate(event.target.value)} /></div>
        <div><FieldLabel htmlFor="reviewReportDate">Report date</FieldLabel><input id="reviewReportDate" type="date" className={fieldClass("report_date")} value={reportDate} onChange={(event) => setReportDate(event.target.value)} /></div>
        <div><FieldLabel htmlFor="reviewDiagnosis">Diagnosis (as documented)</FieldLabel><input id="reviewDiagnosis" className={fieldClass("diagnosis")} value={diagnosis} onChange={(event) => setDiagnosis(event.target.value)} /></div>
        <div><FieldLabel htmlFor="reviewTotal">Document total (INR)</FieldLabel><input id="reviewTotal" inputMode="decimal" className={fieldClass("total_amount")} value={totalAmount} onChange={(event) => setTotalAmount(event.target.value)} /></div>
        <div className="sm:col-span-2"><FieldLabel htmlFor="reviewFindings">Medical findings (one per line)</FieldLabel><textarea id="reviewFindings" rows={3} className={cn(inputClassName, "resize-y", uncertain.has("medical_findings") && "border-amber-400 bg-amber-50/50")} value={findings} onChange={(event) => setFindings(event.target.value)} /></div>
        <div className="sm:col-span-2"><FieldLabel htmlFor="reviewNotes">Document notes (one per line; preserve original wording)</FieldLabel><textarea id="reviewNotes" rows={2} className={cn(inputClassName, "resize-y")} value={documentNotes} onChange={(event) => setDocumentNotes(event.target.value)} /></div>
        <div className="sm:col-span-2"><FieldLabel htmlFor="reviewServiceDates">Service dates (comma-separated; only dates documented for the service)</FieldLabel><input id="reviewServiceDates" className={fieldClass("service_dates")} value={serviceDates} onChange={(event) => setServiceDates(event.target.value)} /></div>
      </div>
      {services.length ? <div className="mt-4 space-y-3"><p className="text-[10px] font-extrabold uppercase tracking-wider text-slate-500">Service line corrections · source: {extraction.file_name}</p>{services.map((service, index) => (
        <div key={`review-${index}`} className={cn("grid gap-2 rounded-xl border bg-white p-3 sm:grid-cols-2", uncertain.has("service_amounts") || uncertain.has("services") || extraction.validation_issues.some((issue) => issue.includes("Line-item amounts")) ? "border-amber-300" : "border-amber-100")}>
          <div><FieldLabel htmlFor={`serviceDescription-${index}`}>Description</FieldLabel><input id={`serviceDescription-${index}`} className={inputClassName} value={service.description} onChange={(event) => updateService(index, { description: event.target.value })} /></div>
          <div><FieldLabel htmlFor={`serviceAmount-${index}`}>Amount (INR)</FieldLabel><input id={`serviceAmount-${index}`} inputMode="decimal" className={inputClassName} value={service.amount ?? ""} onChange={(event) => updateService(index, { amount: event.target.value || null })} /></div>
          <div><FieldLabel htmlFor={`serviceDate-${index}`}>Service date</FieldLabel><input id={`serviceDate-${index}`} type="date" className={inputClassName} value={service.service_date ?? ""} onChange={(event) => updateService(index, { service_date: event.target.value || null })} /></div>
          <div><FieldLabel htmlFor={`serviceCode-${index}`}>CPT code · origin {service.cpt_code_origin ?? "not provided"}</FieldLabel><input id={`serviceCode-${index}`} className={inputClassName} value={service.cpt_code ?? ""} onChange={(event) => updateService(index, { cpt_code: event.target.value || null })} /></div>
        </div>
      ))}<Button size="sm" variant="ghost" disabled={busy} onClick={() => setServices((current) => [...current, { description: "", service_date: null, amount: null, cpt_code: null, cpt_code_origin: null }])}>Add service line</Button></div> : <div className="mt-4"><Button size="sm" variant="ghost" disabled={busy} onClick={() => setServices([{ description: "", service_date: null, amount: null, cpt_code: null, cpt_code_origin: null }])}>Add service line</Button></div>}
      {error ? <div className="mt-3"><InlineError message={error} /></div> : null}
      {feedback ? <p className="mt-3 text-[10px] font-semibold text-emerald-800" role="status">{feedback}</p> : null}
      <div className="mt-4 flex flex-wrap gap-2">
        <Button size="sm" variant="secondary" disabled={busy} onClick={() => void submit("save")}>{busy ? <LoaderCircle size={13} className="animate-spin" /> : <Check size={13} />} Save corrections</Button>
        <Button size="sm" disabled={busy} onClick={() => void submit("approve")}><CheckCircle2 size={13} /> Save corrections & approve</Button>
        <Button size="sm" variant="ghost" disabled={busy} onClick={() => void submit("reject")}><XCircle size={13} /> Reject review</Button>
      </div>
    </div>
  );
}

function WorkflowStartForm({ extraction, extractions, insurers, patientCoverages, coverageError, workflowType, onWorkflow }: {
  extraction: DocumentExtraction;
  extractions: DocumentExtraction[];
  insurers: InsurerSummary[];
  patientCoverages: PatientCoverage[];
  coverageError: string | null;
  workflowType: "reimbursement" | "pre_authorization";
  onWorkflow: (workflow: WorkflowResponse) => void;
}) {
  const [patientId, setPatientId] = useState("");
  const [memberId, setMemberId] = useState("");
  const [primaryInsurer, setPrimaryInsurer] = useState(insurers[0]?.insurer_id ?? "");
  const [secondaryInsurer, setSecondaryInsurer] = useState("");
  const [secondaryEnabled, setSecondaryEnabled] = useState(false);
  const [manualCobOverride, setManualCobOverride] = useState(true);
  const [supportingExtractionIds, setSupportingExtractionIds] = useState<string[]>([]);
  const [benefits, setBenefits] = useState<BenefitsResponse | null>(null);
  const [serviceCode, setServiceCode] = useState("");
  const [userQuery, setUserQuery] = useState("");
  const [userQueryFileName, setUserQueryFileName] = useState("");
  const [loadingBenefits, setLoadingBenefits] = useState(false);
  const [starting, setStarting] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const patientCoverage = patientCoverages.find((item) =>
    item.patient_name.trim().toLocaleLowerCase()
      === extraction.patient_name?.trim().toLocaleLowerCase(),
  );
  const policyholderEnrollment = patientCoverage?.plan_enrollments.find(
    (item) => item.relationship.toLocaleLowerCase() === "policyholder",
  );
  const derivedPrimaryEnrollment = policyholderEnrollment
    ?? patientCoverage?.plan_enrollments[0];
  const derivedSecondaryEnrollment = patientCoverage?.plan_enrollments.find(
    (item) => item.insurer_id !== derivedPrimaryEnrollment?.insurer_id,
  );
  const derivedPrimaryName = derivedPrimaryEnrollment
    ? getPlanName(derivedPrimaryEnrollment.insurer_id, insurers)
    : null;
  const derivedSecondaryName = derivedSecondaryEnrollment
    ? getPlanName(derivedSecondaryEnrollment.insurer_id, insurers)
    : null;
  const derivedCobRationale = policyholderEnrollment && derivedSecondaryEnrollment
    ? `${derivedPrimaryName} is primary because ${extraction.patient_name} is the policyholder; ${derivedSecondaryName} is secondary because the patient is a dependent there.`
    : patientCoverage
      ? "The workflow will derive payer order from the configured coverage roles."
      : null;
  const matchingDocuments = extractions.filter((item) =>
    item.extraction_id !== extraction.extraction_id
    && item.patient_name?.trim().toLocaleLowerCase() === extraction.patient_name?.trim().toLocaleLowerCase(),
  );
  const mriDocuments = matchingDocuments.filter((item) => item.document_type === "mri_report");
  const hasRequiredSupport = workflowType !== "pre_authorization"
    || supportingExtractionIds.some((id) => mriDocuments.some((item) => item.extraction_id === id));

  useEffect(() => {
    if (!patientCoverage) return;
    setPatientId(patientCoverage.patient_id);
    setMemberId(patientCoverage.member_id);
    setPrimaryInsurer(derivedPrimaryEnrollment?.insurer_id ?? "");
    setSecondaryInsurer(derivedSecondaryEnrollment?.insurer_id ?? "");
    setSecondaryEnabled(Boolean(derivedSecondaryEnrollment));
    setManualCobOverride(false);
  }, [patientCoverage, derivedPrimaryEnrollment, derivedSecondaryEnrollment]);

  useEffect(() => {
    if (!primaryInsurer) {
      setBenefits(null);
      setServiceCode("");
      return;
    }
    let active = true;
    setLoadingBenefits(true);
    api.benefits(primaryInsurer).then((result) => {
      if (active) {
        setBenefits(result);
        const preferred = workflowType === "pre_authorization" ? "SURGERY" : "PHYSIOTHERAPY";
        setServiceCode((current) => current && result.covered_service_codes.includes(current)
          ? current
          : result.covered_service_codes.includes(preferred)
            ? preferred
            : result.covered_service_codes[0] ?? "");
      }
    }).catch((reason: unknown) => {
      if (active) {
        setBenefits(null);
        setError(reason instanceof Error ? reason.message : "Could not load plan benefits.");
      }
    }).finally(() => { if (active) setLoadingBenefits(false); });
    return () => { active = false; };
  }, [primaryInsurer, workflowType]);

  const start = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setStarting(true);
    setError(null);
    const startData: WorkflowStartRequest = {
      extraction_id: extraction.extraction_id,
      supporting_extraction_ids: supportingExtractionIds,
      workflow_type: workflowType,
      patient_id: patientId.trim(),
      member_id: memberId.trim(),
      primary_insurer_id: primaryInsurer,
      secondary_insurer_id: secondaryEnabled ? secondaryInsurer : null,
      secondary_enabled: secondaryEnabled,
      manual_cob_override: manualCobOverride,
      service_code: serviceCode,
      service_date: workflowType === "reimbursement"
        ? extraction.service_dates[0] ?? extraction.services.find((service) => service.service_date)?.service_date ?? undefined
        : undefined,
      user_query_file_name: userQueryFileName || undefined,
      user_query: userQuery.trim() || undefined,
    };
    try {
      const workflow = await api.startWorkflow(startData);
      onWorkflow(workflow);
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Workflow could not be started.");
    } finally {
      setStarting(false);
    }
  };

  return (
    <form className="mt-4 rounded-2xl border border-brand-100 bg-brand-50/40 p-4" onSubmit={(event) => void start(event)}>
      <div className="mb-4 flex items-start gap-2"><div className="grid h-7 w-7 place-items-center rounded-lg bg-white text-brand-600"><Workflow size={14} /></div><div><p className="text-xs font-bold text-slate-700">{workflowType === "pre_authorization" ? "Surgery pre-authorization · simulated assessment" : "PT reimbursement · simulated assessment"}</p><p className="mt-0.5 text-[10px] text-slate-500">{workflowType === "pre_authorization" ? "The estimate is not an invoice or incurred claim. Select an MRI for the same patient; no service date is required." : "Use the invoice's documented services and dates. Policy results use illustrative INR assessment terms only."}</p></div></div>
      <div className="grid gap-3 sm:grid-cols-2">
        <div><FieldLabel htmlFor="patientId">Synthetic assessment patient ID</FieldLabel><input id="patientId" required value={patientId} onChange={(event) => setPatientId(event.target.value)} className={inputClassName} placeholder="Patient ID from coverage record" /><p className="mt-1 text-[9px] text-slate-400">Enter the patient ID from the matching simulated coverage record; it is distinct from the member ID.</p></div>
        <div><FieldLabel htmlFor="memberId">Synthetic member ID (not a real policy ID)</FieldLabel><input id="memberId" required value={memberId} onChange={(event) => setMemberId(event.target.value)} className={inputClassName} placeholder={`SIM-${(extraction.patient_name ?? "PATIENT").split(" ")[0].toUpperCase()}-MEMBER`} /><p className="mt-1 text-[9px] text-slate-400">The mock insurer accepts only synthetic IDs prefixed with SIM-.</p></div>
        <div className="sm:col-span-2">
          <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-slate-200 bg-white p-3">
            <input type="checkbox" className="mt-0.5 rounded border-slate-300 text-brand-600 focus:ring-brand-500" checked={manualCobOverride} onChange={(event) => setManualCobOverride(event.target.checked)} />
            <span><span className="block text-xs font-bold text-slate-700">Manually override the derived COB order</span><span className="mt-0.5 block text-[10px] text-slate-500">By default, the policyholder plan is primary and the dependent plan is secondary.</span></span>
          </label>
          {derivedCobRationale ? <p className="mt-2 rounded-xl border border-sky-100 bg-sky-50 px-3 py-2 text-[10px] leading-4 text-sky-900">Derived order: {derivedCobRationale}</p> : null}
          {manualCobOverride ? <p className="mt-2 rounded-xl border border-amber-200 bg-amber-50 px-3 py-2 text-[10px] leading-4 text-amber-900" role="alert">{patientCoverage ? "Manual payer-order override is enabled. The backend will use the selected order and flag it for confirmation with the insurers." : coverageError ? `Coverage records could not be loaded: ${coverageError} Enter verified synthetic IDs and insurer selections; the backend may require review.` : "No coverage record matches this patient name. Payer order cannot be derived until matching patient and member IDs are supplied."}</p> : null}
        </div>
        <div><FieldLabel htmlFor="primaryInsurer">{manualCobOverride ? "Primary insurer · manual override" : "Primary insurer · derived"}</FieldLabel><select id="primaryInsurer" required className={inputClassName} value={primaryInsurer} disabled={!manualCobOverride} onChange={(event) => setPrimaryInsurer(event.target.value)}><option value="">Select a configured insurer</option>{insurers.map((item) => <option value={item.insurer_id} key={item.insurer_id}>{item.insurer_name} · {item.plan_name}</option>)}</select></div>
        <div><FieldLabel htmlFor="serviceCode">Covered service code</FieldLabel><select id="serviceCode" required className={inputClassName} value={serviceCode} onChange={(event) => setServiceCode(event.target.value)} disabled={loadingBenefits || !benefits}><option value="">{loadingBenefits ? "Loading available benefits…" : "Select service code"}</option>{benefits?.covered_service_codes.map((code) => <option key={code} value={code}>{code}</option>)}</select></div>
        {workflowType === "pre_authorization" ? <div className="sm:col-span-2">
          <FieldLabel>Clinical evidence · only matching-patient MRI reports</FieldLabel>
          {mriDocuments.length ? <div className="mt-1 space-y-2">{mriDocuments.map((item) => <label key={item.extraction_id} className="flex items-start gap-2 rounded-xl border border-slate-200 bg-white p-3 text-xs"><input type="checkbox" className="mt-0.5 rounded border-slate-300 text-brand-600" checked={supportingExtractionIds.includes(item.extraction_id)} onChange={(event) => setSupportingExtractionIds((current) => event.target.checked ? [...current, item.extraction_id] : current.filter((id) => id !== item.extraction_id))} /><span><strong>{item.file_name}</strong><span className="block text-[10px] text-slate-500">{item.patient_name} · {item.diagnosis ?? "Diagnosis not extracted"}</span></span></label>)}</div> : <p className="mt-1 rounded-xl border border-amber-200 bg-amber-50 p-3 text-[10px] text-amber-900">Upload and extract this patient's MRI report first. Documents for other patients are not offered here.</p>}
        </div> : null}
        <div className="sm:col-span-2">
          <label className="flex cursor-pointer items-start gap-2.5 rounded-xl border border-slate-200 bg-white p-3">
            <input type="checkbox" className="mt-0.5 rounded border-slate-300 text-brand-600 focus:ring-brand-500" checked={secondaryEnabled} disabled={!manualCobOverride} onChange={(event) => setSecondaryEnabled(event.target.checked)} />
            <span><span className="block text-xs font-bold text-slate-700">Include secondary coverage</span><span className="mt-0.5 block text-[10px] text-slate-400">The second plan is checked through the same backend workflow.</span></span>
          </label>
        </div>
        {secondaryEnabled ? <div className="sm:col-span-2"><FieldLabel htmlFor="secondaryInsurer">{manualCobOverride ? "Secondary insurer · manual override" : "Secondary insurer · derived"}</FieldLabel><select id="secondaryInsurer" required className={inputClassName} value={secondaryInsurer} disabled={!manualCobOverride} onChange={(event) => setSecondaryInsurer(event.target.value)}><option value="">Select a configured secondary insurer</option>{insurers.filter((item) => item.insurer_id !== primaryInsurer).map((item) => <option value={item.insurer_id} key={item.insurer_id}>{item.insurer_name} · {item.plan_name}</option>)}</select></div> : null}
        <div className="sm:col-span-2">
          <FieldLabel htmlFor="userQueryFile">Natural-language intake brief (.txt)</FieldLabel>
          <input id="userQueryFile" type="file" accept=".txt,text/plain" className={inputClassName} onChange={(event) => {
            const file = event.target.files?.[0];
            if (!file) return;
            setUserQueryFileName(file.name);
            void file.text().then(setUserQuery).catch(() => setError("The intake text file could not be read."));
          }} />
          {userQueryFileName ? <p className="mt-1 text-[10px] text-slate-500">Loaded {userQueryFileName}. Text is saved with the workflow intake event.</p> : null}
          <textarea aria-label="Natural-language intake request" rows={3} className={cn(inputClassName, "mt-2 resize-y")} value={userQuery} onChange={(event) => setUserQuery(event.target.value)} placeholder="Choose user_query.txt or paste the natural-language intake request." />
        </div>
      </div>
      {error ? <div className="mt-3"><InlineError message={error} /></div> : null}
      <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
        <p className="max-w-sm text-[10px] leading-4 text-slate-500">The assessment insurer and benefit terms are simulated, not real policy data. Submission and final output each require human approval.</p>
        <Button type="submit" size="sm" disabled={starting || !insurers.length || loadingBenefits || !benefits || !hasRequiredSupport || !memberId.trim()}>{starting ? <LoaderCircle size={14} className="animate-spin" /> : <ArrowRight size={14} />}{starting ? "Starting…" : workflowType === "pre_authorization" ? "Start pre-authorization workflow" : "Start reimbursement workflow"}</Button>
      </div>
    </form>
  );
}

function WorkflowPage({ workflows, insurers, onUpdate, onNavigate }: {
  workflows: WorkflowResponse[];
  insurers: InsurerSummary[];
  onUpdate: (workflow: WorkflowResponse) => void;
  onNavigate: (page: PageKey) => void;
}) {
  const [selectedId, setSelectedId] = useState(workflows[0]?.workflow_id ?? "");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const selected = workflows.find((item) => item.workflow_id === selectedId) ?? workflows[0];
  useEffect(() => { if (!selectedId && workflows[0]) setSelectedId(workflows[0].workflow_id); }, [selectedId, workflows]);

  const refresh = async (workflowId: string) => {
    setBusy(true);
    setError(null);
    try {
      onUpdate(await api.getWorkflow(workflowId));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Could not refresh workflow.");
    } finally {
      setBusy(false);
    }
  };

  const decide = async (stage: "claim_submission" | "document_generation", approved: boolean) => {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      onUpdate(await api.approveWorkflow(selected.workflow_id, { stage, approved }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Approval request failed.");
    } finally {
      setBusy(false);
    }
  };

  const retry = async () => {
    if (!selected) return;
    setBusy(true);
    setError(null);
    try {
      onUpdate(await api.retryWorkflow(selected.workflow_id));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "The failed workflow stage could not be retried.");
    } finally {
      setBusy(false);
    }
  };

  const latestEventByAgent = new Map((selected?.history ?? []).map((event) => [event.agent, event]));
  const eventAgents = new Set(latestEventByAgent.keys());
  const selectedIndex = selected ? workflowOrder.findIndex((agent) => agent === selected.current_agent || eventAgents.has(agent) && !workflowOrder.some((following, index) => index > workflowOrder.indexOf(agent) && eventAgents.has(following))) : -1;

  return (
    <div className="animate-in">
      <PageIntro eyebrow="Intelligence / observability" title="Agent execution monitor" description="Inspect persisted workflow state, real agent decisions, tool calls, and human approval checkpoints." action={<Button variant="secondary" onClick={() => selected && void refresh(selected.workflow_id)} disabled={!selected || busy}>{busy ? <LoaderCircle size={14} className="animate-spin" /> : <RefreshCw size={14} />} Refresh workflow</Button>} />
      {error ? <div className="mb-4"><InlineError message={error} /></div> : null}
      {workflows.length ? (
        <div className="grid gap-5 xl:grid-cols-[0.72fr_1.28fr]">
          <Card className="h-fit">
            <CardHeader><div><CardTitle>Workflow runs</CardTitle><CardDescription>Retrieved from the backend using saved IDs.</CardDescription></div><Badge>{workflows.length}</Badge></CardHeader>
            <CardContent><div className="space-y-2">{workflows.map((workflow) => (
              <button key={workflow.workflow_id} onClick={() => setSelectedId(workflow.workflow_id)} className={cn("w-full rounded-xl border p-3 text-left transition-colors", selected?.workflow_id === workflow.workflow_id ? "border-brand-200 bg-brand-50/70" : "border-slate-100 hover:bg-slate-50")}>
                <div className="flex items-center justify-between gap-2"><span className="truncate text-xs font-bold text-slate-700">{getPatientName(workflow)}</span><Badge variant={statusVariant(workflow.status)}>{readableStatus(workflow.status)}</Badge></div>
                <p className="mt-1 truncate text-[10px] text-slate-400">{workflow.state.document?.file_name ?? workflow.workflow_id}</p>
                <p className="mt-1 text-[9px] text-slate-400">{formatDate(workflow.updated_at, true)}</p>
              </button>
            ))}</div></CardContent>
          </Card>
          {selected ? (
            <div className="space-y-5">
              <Card>
                <CardHeader>
                  <div className="min-w-0"><CardTitle>Workflow checkpoint</CardTitle><CardDescription className="break-all">{selected.workflow_id}</CardDescription></div>
                  <Badge variant={statusVariant(selected.status)}>{readableStatus(selected.status)}</Badge>
                </CardHeader>
                <CardContent>
                  <div className="mb-5 flex flex-wrap gap-x-5 gap-y-2 text-[10px] text-slate-500">
                    <span><strong className="text-slate-700">Current agent:</strong> {selected.current_agent ?? "Not set"}</span>
                    <span><strong className="text-slate-700">Primary:</strong> {getPlanName(selected.state.request?.primary_insurer_id, insurers)}</span>
                    <span><strong className="text-slate-700">Secondary:</strong> {selected.state.request?.secondary_enabled ? getPlanName(selected.state.request.secondary_insurer_id ?? undefined, insurers) : "Not enabled"}</span>
                  </div>
                  {selected.state.cob_order ? (
                    <div className="mb-5 rounded-xl border border-sky-100 bg-sky-50/70 px-3.5 py-3 text-[10px] leading-4 text-sky-900">
                      <p className="font-bold">Simulated COB-order assumption · {selected.state.cob_order.strategy.replace(/_/g, " ")}</p>
                      <p className="mt-1">{selected.state.cob_order.rationale}</p>
                      {selected.state.cob_order.warning ? <p className="mt-2 rounded-lg border border-amber-200 bg-amber-50 px-2.5 py-2 font-semibold text-amber-900" role="alert"><CircleAlert size={11} className="mr-1 inline" />{selected.state.cob_order.warning}</p> : null}
                      <p className="mt-1 text-sky-700">Confidence: {Math.round(selected.state.cob_order.confidence * 100)}%. Confirm coverage with the insurers; this is not a real coverage determination.</p>
                    </div>
                  ) : null}
                  {selected.state.coverage_explanation ? (
                    <p className="mb-5 rounded-xl border border-amber-100 bg-amber-50/70 px-3.5 py-2.5 text-[10px] leading-4 text-amber-900">{selected.state.coverage_explanation}</p>
                  ) : null}
                  <div className="overflow-x-auto pb-2">
                    <div className="flex min-w-[690px] items-start">
                      {workflowOrder.map((agent, index) => {
                        const stageKey = workflowStageKeys[index];
                        const latestEvent = latestEventByAgent.get(agent);
                        const persistedStatus = selected.state.stage_statuses?.[stageKey];
                        const reviewRequired = persistedStatus === "needs_human_review"
                          || selected.status === "NEEDS_HUMAN_REVIEW" && selected.current_agent === agent;
                        const blocked = persistedStatus === "blocked"
                          || selected.status === "POLICY_DATA_MISSING" && selected.current_agent === agent;
                        const failed = ["failed", "rejected"].includes(persistedStatus ?? "")
                          || selected.current_agent === agent && selected.status === "API_FAILURE"
                          || Boolean(latestEvent?.decision.match(/failed|error/i));
                        const happened = persistedStatus
                          ? persistedStatus === "completed"
                          : Boolean(latestEvent) && !failed && !reviewRequired && !blocked;
                        const active = persistedStatus
                          ? ["in_progress", "retrying"].includes(persistedStatus)
                          : selected.current_agent === agent && !["COMPLETED", "REJECTED", "API_FAILURE", "POLICY_DATA_MISSING", "NEEDS_HUMAN_REVIEW"].includes(selected.status)
                            || selectedIndex === index && !["COMPLETED", "REJECTED", "API_FAILURE", "POLICY_DATA_MISSING", "NEEDS_HUMAN_REVIEW"].includes(selected.status);
                        const stageStatus = persistedStatus
                          ? readableStatus(persistedStatus)
                          : reviewRequired ? "Review required" : blocked ? "Blocked" : failed ? "Failed" : active ? "In progress" : latestEvent ? readableStatus(latestEvent.decision) : "Not started";
                        const alert = failed || reviewRequired || blocked;
                        return <div key={agent} className="relative flex flex-1 flex-col items-center text-center">
                          {index > 0 ? <span className={cn("absolute right-1/2 top-[15px] h-[2px] w-full", happened ? "bg-brand-300" : "bg-slate-200")} /> : null}
                          <div title={stageStatus} className={cn("relative z-10 grid h-8 w-8 place-items-center rounded-full border-2 text-[10px] font-bold", alert ? reviewRequired || blocked ? "border-amber-400 bg-amber-50 text-amber-700" : "border-rose-400 bg-rose-50 text-rose-700" : happened ? "border-brand-500 bg-brand-500 text-white" : active ? "border-brand-500 bg-white text-brand-700 ring-4 ring-brand-100" : "border-slate-200 bg-white text-slate-400")}>{alert ? <CircleAlert size={14} /> : happened ? <Check size={14} /> : index + 1}</div>
                          <span className={cn("mt-2 max-w-[84px] text-[9px] leading-3", happened || active || alert ? "font-bold text-slate-700" : "text-slate-400")}>{agent.replace(" Agent", "").replace(" and Output", " / Output")}</span>
                          <span className={cn("mt-1 max-w-[90px] text-[8px] leading-3", failed ? "text-rose-600" : reviewRequired || blocked ? "text-amber-700" : "text-slate-400")}>{stageStatus}</span>
                        </div>;
                      })}
                    </div>
                  </div>
                  {selected.state.error ? <div className={cn("mt-4 rounded-xl border px-3.5 py-3 text-xs", selected.status === "API_FAILURE" ? "border-rose-200 bg-rose-50 text-rose-900" : "border-amber-200 bg-amber-50 text-amber-900")}><strong>Workflow note:</strong> {selected.state.error}{selected.status === "API_FAILURE" ? <div className="mt-3"><Button size="sm" variant="secondary" disabled={busy} onClick={() => void retry()}>{busy ? <LoaderCircle size={13} className="animate-spin" /> : <RefreshCw size={13} />} Retry failed stage</Button></div> : null}</div> : null}
                  {selected.status === "AWAITING_CLAIM_APPROVAL" || selected.status === "AWAITING_DOCUMENT_APPROVAL" ? (
                    <div className="mt-4 rounded-2xl border border-amber-200 bg-amber-50/70 p-4">
                      <div className="flex items-start gap-3"><div className="grid h-8 w-8 shrink-0 place-items-center rounded-xl bg-white text-amber-600"><Shield size={16} /></div><div className="flex-1"><p className="text-xs font-bold text-amber-950">{selected.status === "AWAITING_CLAIM_APPROVAL" ? selected.state.request?.workflow_type === "pre_authorization" ? "Simulated pre-authorization submission requires your approval" : "Claim submission requires your approval" : "Final document generation requires your approval"}</p><p className="mt-1 text-[10px] leading-4 text-amber-800">{selected.status === "AWAITING_CLAIM_APPROVAL" ? selected.state.request?.workflow_type === "pre_authorization" ? "This submits the documented estimate and linked MRI to the clearly labelled assessment simulator. It is not a real authorization." : "The deterministic INR COB calculation is ready. No insurer claim has been submitted yet." : "The backend audit has reached a document approval gate. Approving continues the saved workflow."}</p><div className="mt-3 flex gap-2"><Button size="sm" onClick={() => void decide(selected.status === "AWAITING_CLAIM_APPROVAL" ? "claim_submission" : "document_generation", true)} disabled={busy}><CheckCircle2 size={14} /> Approve & continue</Button><Button size="sm" variant="secondary" onClick={() => void decide(selected.status === "AWAITING_CLAIM_APPROVAL" ? "claim_submission" : "document_generation", false)} disabled={busy}><XCircle size={14} /> Reject</Button></div></div></div>
                    </div>
                  ) : null}
                  {selected.state.pre_authorization_result ? <PreAuthorizationSummary workflow={selected} /> : null}
                  {selected.status === "NEEDS_HUMAN_REVIEW" && selected.state.stage_statuses?.validation === "needs_human_review" && selected.state.document ? (
                    <HumanReviewForm extraction={selected.state.document} onSubmit={async (request) => {
                      const updated = await api.reviewWorkflow(selected.workflow_id, request);
                      onUpdate(updated);
                      return updated.status === "NEEDS_HUMAN_REVIEW"
                        ? `Review saved. Workflow remains in human review: ${updated.state.error ?? "required data is still incomplete"}.`
                        : `Corrections approved. Workflow resumed at ${updated.current_agent ?? "the next stage"} and is now ${readableStatus(updated.status)}.`;
                    }} />
                  ) : null}
                  {selected.state.financial_result ? <FinancialMiniSummary result={selected.state.financial_result} onNavigate={() => onNavigate("financial")} /> : null}
                  {selected.state.claim_results?.primary ? <ClaimResultSummary workflow={selected} insurers={insurers} /> : null}
                </CardContent>
              </Card>
              <Card>
                <CardHeader><div><CardTitle>Execution history</CardTitle><CardDescription>{selected.history.length} persisted agent decisions and tool events, in backend order.</CardDescription></div><Badge variant="blue"><Activity size={11} /> Live trace</Badge></CardHeader>
                <CardContent>
                  {selected.history.length ? <ol className="relative space-y-0 before:absolute before:bottom-4 before:left-[15px] before:top-4 before:w-px before:bg-slate-200">
                    {selected.history.map((event) => <li key={event.event_id} className="relative flex gap-3 py-2.5 first:pt-0 last:pb-0">
                      <div className={cn("z-10 mt-0.5 grid h-[30px] w-[30px] shrink-0 place-items-center rounded-full border border-slate-200 bg-white", event.agent === "Human Reviewer" ? "text-amber-600" : event.decision === "tool_call" ? "text-brand-600" : "text-slate-500")}>{event.agent === "Human Reviewer" ? <UserRound size={13} /> : event.decision === "tool_call" ? <Activity size={13} /> : <CheckCircle2 size={13} />}</div>
                      <div className="min-w-0 flex-1 rounded-xl border border-slate-100 bg-slate-50/60 px-3 py-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1"><p className="text-xs font-bold text-slate-700">{event.agent} <span className="font-medium text-slate-400">· {readableStatus(event.decision)}</span></p><time className="text-[9px] text-slate-400">{formatDate(event.created_at, true)}</time></div>
                        {Object.keys(event.details).length ? <pre className="mt-1.5 whitespace-pre-wrap break-words font-sans text-[10px] leading-4 text-slate-500">{JSON.stringify(event.details, null, 2)}</pre> : null}
                      </div>
                    </li>)}
                  </ol> : <EmptyState title="No execution events returned" description="Refresh the selected workflow to retrieve current backend history." icon={<FileClock size={19} />} />}
                </CardContent>
              </Card>
            </div>
          ) : null}
        </div>
      ) : <Card><EmptyState title="No agent runs in this session" description="Start a workflow from an extracted document. The backend persists each checkpoint and event for retrieval." icon={<Workflow size={20} />} action={<Button size="sm" onClick={() => onNavigate("documents")}>Open document intelligence <ArrowRight size={14} /></Button>} /></Card>}
      <GeneratedLetters workflows={workflows} />
    </div>
  );
}

function PreAuthorizationSummary({ workflow }: { workflow: WorkflowResponse }) {
  const result = workflow.state.pre_authorization_result;
  if (!result) return null;
  const mri = workflow.state.supporting_documents?.find((item) => item.document_type === "mri_report");
  return (
    <div className="mt-4 rounded-xl border border-amber-200 bg-amber-50/60 p-3.5">
      <div className="flex flex-wrap items-center justify-between gap-2"><p className="text-xs font-bold text-slate-800">Simulated pre-authorization response</p><Badge variant={result.status === "approved" ? "green" : result.status === "denied" ? "red" : "amber"}>{readableStatus(result.status)} · simulated</Badge></div>
      <div className="mt-3 grid gap-3 sm:grid-cols-2"><PlanFact label="Request ID" value={result.request_id ?? "No request required"} /><PlanFact label="Plan" value={result.plan_id} /><PlanFact label="Procedure codes" value={result.procedure_codes.join(", ")} /><PlanFact label="Estimated request amount" value={formatCurrency(result.requested_amount, result.currency)} /></div>
      {mri ? <div className="mt-3 rounded-lg border border-amber-100 bg-white/70 p-3"><p className="text-[9px] font-bold uppercase tracking-wide text-slate-400">Clinical support · {mri.file_name}</p><p className="mt-1 text-[10px] text-slate-700">{mri.diagnosis ?? "No diagnosis stated"}</p><p className="mt-1 text-[10px] leading-4 text-slate-600">{mri.medical_findings.join(" ")}</p></div> : null}
      <p className="mt-3 text-[10px] leading-4 text-amber-900">{result.disclaimer}</p>
    </div>
  );
}

function FinancialMiniSummary({ result, onNavigate }: { result: FinancialBreakdown; onNavigate: () => void }) {
  return (
    <div className="mt-4 rounded-xl border border-slate-100 bg-white p-3.5">
      <div className="flex items-center justify-between"><p className="text-[10px] font-extrabold uppercase tracking-wider text-slate-400">Deterministic COB result</p><Badge variant={statusVariant(result.status)}>{readableStatus(result.status)}</Badge></div>
      <div className="mt-3 grid grid-cols-2 gap-3 sm:grid-cols-4"><PlanFact label="Billed" value={formatCurrency(result.billed_amount, result.currency)} /><PlanFact label="Primary payer" value={formatCurrency(result.primary_payment, result.currency)} /><PlanFact label="Secondary payer" value={formatCurrency(result.secondary_payment, result.currency)} /><PlanFact label="Patient responsibility" value={formatCurrency(result.final_out_of_pocket, result.currency)} /></div>
      <Button className="mt-3" size="sm" variant="ghost" onClick={onNavigate}>View calculation ledger <ArrowRight size={13} /></Button>
    </div>
  );
}

function ClaimResultSummary({ workflow, insurers }: { workflow: WorkflowResponse; insurers: InsurerSummary[] }) {
  const claim = workflow.state.claim_results?.primary;
  const secondary = workflow.state.claim_results?.secondary;
  if (!claim) return null;
  return (
    <div className="mt-3 rounded-xl border border-slate-100 bg-slate-50/70 p-3.5">
      <p className="text-[10px] font-extrabold uppercase tracking-wider text-slate-400">Insurer adjudication returned by API</p>
      <div className="mt-2 flex flex-wrap items-center gap-x-4 gap-y-2 text-[10px] text-slate-600">
        <span><strong className="text-slate-800">{getInsurerName(claim.insurer_id, insurers)}:</strong> {claim.status}</span>
        <span>Paid {formatCurrency(claim.payer_paid, claim.currency)}</span>
        <span>Patient {formatCurrency(claim.patient_responsibility, claim.currency)}</span>
        {secondary ? <span><strong className="text-slate-800">{getInsurerName(secondary.insurer_id, insurers)}:</strong> {secondary.status}</span> : null}
      </div>
      <p className="mt-2 text-[9px] text-slate-400">Mock insurer adjudication is simulated. Financial calculations are maintained in INR in the deterministic COB ledger.</p>
    </div>
  );
}

function FinancialPage({ workflows, onNavigate }: { workflows: WorkflowResponse[]; onNavigate: (page: PageKey) => void }) {
  const [selectedId, setSelectedId] = useState("");
  const available = workflows.filter((workflow) =>
    getFinancial(workflow) || workflow.status === "AUDIT_FAILED",
  );
  const selected = available.find((workflow) => workflow.workflow_id === selectedId) ?? available[0];
  const result = selected ? getFinancial(selected) : undefined;
  useEffect(() => { if (!selectedId && available[0]) setSelectedId(available[0].workflow_id); }, [available, selectedId]);

  const report = selected?.state.reconciliation_report;
  const auditPassed = Boolean(
    selected
    && selected.status !== "AUDIT_FAILED"
    && report?.passed
    && report.discrepancies.length === 0
    && (!selected.state.generated_document
      || selected.state.generated_document.audit.status === "passed"),
  );
  const flowSteps = result ? [
    { id: "bill", name: "Total bill", amount: result.billed_amount, color: "#13385f" },
    { id: "primary", name: `Primary · ${result.primary_eob?.policy_id ?? "plan"}`, amount: result.primary_payment, color: "#2582dc" },
    { id: "secondary", name: `Secondary · ${result.secondary_eob?.policy_id ?? "plan"}`, amount: result.secondary_payment, color: "#8064c8" },
    { id: "patient", name: "Patient out-of-pocket", amount: result.final_out_of_pocket, color: "#e5a331" },
    { id: "adjustment", name: "Provider adjustment", amount: result.adjustments, color: "#93a1b2" },
  ] : [];
  const sankeySteps = flowSteps.slice(1).filter((item) => amountValue(item.amount) > 0);
  const sankeyData = {
    nodes: [{ name: "Total bill" }, ...sankeySteps.map((item) => ({ name: item.name }))],
    links: sankeySteps.map((item, index) => ({
      source: 0,
      target: index + 1,
      value: amountValue(item.amount),
    })),
  };
  const ledgerData = result?.ledger.filter((entry) => !["billed", "eligible"].includes(entry.stage)).map((entry) => ({ stage: readableStatus(entry.stage).replaceAll(" ", "\n"), amount: amountValue(entry.amount), description: entry.description })) ?? [];

  return (
    <div className="animate-in">
      <PageIntro eyebrow="Coordination / deterministic engine" title="COB financial analysis" description="Review the reconciled INR result, payer flow, and itemized calculation ledger returned by a workflow." action={available.length ? <select aria-label="Select workflow" className={cn(inputClassName, "w-auto min-w-[230px]")} value={selected?.workflow_id ?? ""} onChange={(event) => setSelectedId(event.target.value)}>{available.map((workflow) => <option key={workflow.workflow_id} value={workflow.workflow_id}>{getPatientName(workflow)} · {workflow.workflow_id.slice(0, 8)}</option>)}</select> : undefined} />
      {result && auditPassed ? (
        <>
          <div className="mb-4 rounded-xl border border-sky-100 bg-sky-50 px-4 py-3 text-[10px] leading-4 text-sky-950">
            <strong>{getPatientName(selected)} · {selected.state.request?.service_code ?? "covered service"}</strong>
            <span className="ml-1">This flow uses the completed reconciliation result. Simulated plan figures are estimates, not insurer guarantees.</span>
          </div>
          <div className="mb-5 grid gap-4 sm:grid-cols-2 xl:grid-cols-4">
            <MetricCard label="Billed amount" value={formatCurrency(result.billed_amount, result.currency)} note="Value used by deterministic COB engine" icon={FileText} />
            <MetricCard label="Primary payment" value={formatCurrency(result.primary_payment, result.currency)} note={result.primary_eob?.policy_id ?? "No primary EOB"} icon={ShieldCheck} tone="green" />
            <MetricCard label="Secondary payment" value={formatCurrency(result.secondary_payment, result.currency)} note={result.secondary_eob?.policy_id ?? "No secondary EOB"} icon={Building2} tone="violet" />
            <MetricCard label="Patient responsibility" value={formatCurrency(result.final_out_of_pocket, result.currency)} note="After adjustments and payer payments" icon={WalletCards} tone="amber" />
          </div>
          <div className="grid gap-5 xl:grid-cols-[1.15fr_0.85fr]">
            <Card>
              <CardHeader><div><CardTitle>COB cost-flow visual</CardTitle><CardDescription>Reconciled bill allocation by payer and patient responsibility.</CardDescription></div><Badge variant="blue">Sankey</Badge></CardHeader>
              <CardContent>
                <div
                  className="h-[320px] w-full"
                  data-testid="cost-flow-chart"
                  data-flow-values={JSON.stringify(Object.fromEntries(flowSteps.map((item) => [item.id, item.amount])))}
                  role="img"
                  aria-label={`Sankey cost flow for ${getPatientName(selected)}: ${formatCurrency(result.billed_amount, result.currency)} bill, ${formatCurrency(result.primary_payment, result.currency)} primary payment, ${formatCurrency(result.secondary_payment, result.currency)} secondary payment, and ${formatCurrency(result.final_out_of_pocket, result.currency)} patient responsibility`}
                >
                  {sankeySteps.length ? (
                    <ResponsiveContainer width="100%" height="100%">
                      <Sankey
                        data={sankeyData}
                        nodePadding={22}
                        nodeWidth={10}
                        margin={{ top: 8, right: 132, bottom: 8, left: 12 }}
                        node={(props: { x?: number; y?: number; width?: number; height?: number; payload?: { name?: string } }) => {
                          const x = props.x ?? 0;
                          const y = props.y ?? 0;
                          const width = props.width ?? 0;
                          const height = props.height ?? 0;
                          const name = props.payload?.name ?? "";
                          const color = name.startsWith("Primary") ? "#2582dc"
                            : name.startsWith("Secondary") ? "#8064c8"
                              : name.startsWith("Patient") ? "#e5a331"
                                : name.startsWith("Provider") ? "#93a1b2" : "#13385f";
                          return <g><rect x={x} y={y} width={width} height={height} rx={3} fill={color} /><text x={x + width + 5} y={y + Math.max(12, height / 2)} fill="#475569" fontSize={9}>{name}</text></g>;
                        }}
                        link={{ stroke: "#7c9bb8", strokeOpacity: 0.3 }}
                      >
                        <Tooltip formatter={(value: number) => [formatCurrency(value, result.currency), "Reconciled amount"]} />
                      </Sankey>
                    </ResponsiveContainer>
                  ) : <EmptyState title="No payer allocation available" description="The reconciled result contains no positive allocation amounts." icon={<WalletCards size={19} />} />}
                </div>
                <div className="mt-2 flex flex-wrap gap-x-4 gap-y-2">
                  {flowSteps.map((item) => <div key={item.id} className="flex items-center gap-1.5 text-[9px] text-slate-500"><span className="h-2 w-2 rounded-full" style={{ backgroundColor: item.color }} />{item.name}</div>)}
                </div>
                <p className="mt-3 text-[9px] leading-4 text-slate-400">The deductible is shown in the table as part of patient responsibility, not as an extra payment. Provider adjustments are write-offs.</p>
              </CardContent>
            </Card>
            <Card>
              <CardHeader><div><CardTitle>Calculation components</CardTitle><CardDescription>Ledger amounts for each returned engine stage.</CardDescription></div><Activity size={17} className="text-brand-500" /></CardHeader>
              <CardContent>
                {ledgerData.length ? <div className="h-[245px] w-full"><ResponsiveContainer width="100%" height="100%"><AreaChart data={ledgerData} margin={{ top: 8, right: 12, left: 0, bottom: 4 }}><defs><linearGradient id="ledgerFill" x1="0" x2="0" y1="0" y2="1"><stop offset="0%" stopColor="#2582dc" stopOpacity={0.24} /><stop offset="100%" stopColor="#2582dc" stopOpacity={0.01} /></linearGradient></defs><CartesianGrid stroke="#edf1f6" strokeDasharray="3 3" vertical={false} /><XAxis dataKey="stage" tick={{ fontSize: 9, fill: "#8291a5" }} tickLine={false} axisLine={false} interval={0} /><YAxis tick={{ fontSize: 9, fill: "#8291a5" }} tickLine={false} axisLine={false} width={48} /><Tooltip formatter={(value: number) => [formatCurrency(value, result.currency), "Ledger amount"]} labelFormatter={(label) => String(label).replaceAll("\n", " ")} contentStyle={{ border: "1px solid #e5ebf2", borderRadius: 12, fontSize: 11 }} /><Area type="monotone" dataKey="amount" stroke="#2582dc" strokeWidth={2} fill="url(#ledgerFill)" activeDot={{ r: 4, strokeWidth: 0 }} /></AreaChart></ResponsiveContainer></div> : <EmptyState title="No calculation stages returned" description="The workflow has not returned a financial ledger." icon={<Activity size={19} />} />}
                <div className="mt-2 flex flex-wrap gap-2">{result.review_reasons.map((reason) => <Badge variant="amber" key={reason}><CircleAlert size={10} />{reason}</Badge>)}</div>
              </CardContent>
            </Card>
          </div>
          <Card className="mt-5">
            <CardHeader><div><CardTitle>Patient cost-flow summary</CardTitle><CardDescription>Each step is read from the reconciled financial result; the deductible is included in the final patient amount.</CardDescription></div><Badge variant="green">Audit passed</Badge></CardHeader>
            <CardContent>
              <div className="overflow-x-auto">
                <table className="w-full min-w-[650px] text-left text-xs" data-testid="cob-summary-table">
                  <thead className="border-b border-slate-100 text-[9px] font-extrabold uppercase tracking-wider text-slate-400"><tr><th className="pb-2 pr-3">Flow step</th><th className="pb-2 pr-3 text-right">Amount</th><th className="pb-2">What this means</th></tr></thead>
                  <tbody className="divide-y divide-slate-100">
                    <tr><td className="py-3 pr-3 font-semibold text-slate-700">Total bill</td><td className="py-3 pr-3 text-right font-bold text-slate-800" data-testid="flow-amount-bill" data-amount={result.billed_amount}>{formatInrFlowAmount(result.billed_amount)}</td><td className="py-3 text-slate-500">This is the full amount on the source bill or estimate.</td></tr>
                    <tr><td className="py-3 pr-3 font-semibold text-slate-700">Deductible · patient pays first</td><td className="py-3 pr-3 text-right font-bold text-slate-800" data-testid="flow-amount-deductible" data-amount={result.primary_eob?.deductible_applied ?? "0.00"}>{formatInrFlowAmount(result.primary_eob?.deductible_applied ?? "0.00")}</td><td className="py-3 text-slate-500">This is the deductible applied by the primary plan; it is part of your final share.</td></tr>
                    <tr><td className="py-3 pr-3 font-semibold text-slate-700">Primary insurer pays</td><td className="py-3 pr-3 text-right font-bold text-slate-800" data-testid="flow-amount-primary" data-amount={result.primary_payment}>{formatInrFlowAmount(result.primary_payment)}</td><td className="py-3 text-slate-500">The primary plan pays first under the saved COB order.</td></tr>
                    <tr><td className="py-3 pr-3 font-semibold text-slate-700">Secondary insurer pays</td><td className="py-3 pr-3 text-right font-bold text-slate-800" data-testid="flow-amount-secondary" data-amount={result.secondary_payment}>{formatInrFlowAmount(result.secondary_payment)}</td><td className="py-3 text-slate-500">The secondary plan may pay some remaining eligible cost.</td></tr>
                    <tr><td className="py-3 pr-3 font-semibold text-slate-700">Final patient out-of-pocket</td><td className="py-3 pr-3 text-right font-bold text-amber-800" data-testid="flow-amount-patient" data-amount={result.final_out_of_pocket}>{formatInrFlowAmount(result.final_out_of_pocket)}</td><td className="py-3 text-slate-500">This is what remains for you after both plans and adjustments.</td></tr>
                  </tbody>
                </table>
              </div>
            </CardContent>
          </Card>
          <Card className="mt-5">
            <CardHeader><div><CardTitle>Calculation ledger</CardTitle><CardDescription>Ordered engine breakdown, with policy references and balance after each stage.</CardDescription></div><Badge variant={statusVariant(result.status)}>{readableStatus(result.status)}</Badge></CardHeader>
            <CardContent>
              {result.ledger.length ? <div className="overflow-x-auto"><table className="w-full min-w-[650px] text-left text-xs"><thead className="border-b border-slate-100 text-[9px] font-extrabold uppercase tracking-wider text-slate-400"><tr><th className="pb-2 pr-3">#</th><th className="pb-2 pr-3">Stage</th><th className="pb-2 pr-3">Description</th><th className="pb-2 pr-3 text-right">Amount</th><th className="pb-2 pr-3 text-right">Balance after</th><th className="pb-2 text-right">Policy</th></tr></thead><tbody className="divide-y divide-slate-100">{result.ledger.map((entry) => <tr key={`${entry.sequence}-${entry.stage}`}><td className="py-3 pr-3 text-slate-400">{entry.sequence}</td><td className="py-3 pr-3"><Badge variant={entry.stage.includes("review") ? "amber" : "neutral"}>{readableStatus(entry.stage)}</Badge></td><td className="py-3 pr-3 text-slate-600">{entry.description}</td><td className="py-3 pr-3 text-right font-semibold text-slate-700">{formatCurrency(entry.amount, result.currency)}</td><td className="py-3 pr-3 text-right text-slate-500">{formatCurrency(entry.balance_after, result.currency)}</td><td className="py-3 text-right text-[10px] text-slate-400">{entry.policy_id ?? "—"}</td></tr>)}</tbody></table></div> : <EmptyState title="No ledger entries" description="The backend returned a financial result without itemized stages." icon={<FileText size={19} />} />}
            </CardContent>
          </Card>
          <div className="mt-5 flex justify-end"><Button variant="secondary" onClick={() => onNavigate("workflows")}>Open execution record <ArrowRight size={14} /></Button></div>
        </>
      ) : selected ? (
        <div role="alert" data-testid="audit-blocking-warning" className="rounded-xl border border-rose-200 bg-rose-50 px-4 py-3 text-xs leading-5 text-rose-900">
          <strong>Blocking warning:</strong> Cost-flow figures are hidden because this workflow has no passing financial reconciliation. Resolve the audit or human-review step before viewing amounts.
        </div>
      ) : <Card><EmptyState title="No financial analysis available" description="Financial results are created by the deterministic COB engine inside a valid workflow. Start one from a document to see the returned calculation." icon={<WalletCards size={21} />} action={<Button size="sm" onClick={() => onNavigate("documents")}>Start with a document <ArrowRight size={14} /></Button>} /></Card>}
    </div>
  );
}

function ClaimsPage({ insurers, workflows }: { insurers: InsurerSummary[]; workflows: WorkflowResponse[] }) {
  const [insurerId, setInsurerId] = useState(insurers[0]?.insurer_id ?? "");
  const [memberId, setMemberId] = useState("");
  const [serviceDate, setServiceDate] = useState(new Date().toISOString().slice(0, 10));
  const [serviceCode, setServiceCode] = useState("");
  const [rules, setRules] = useState<PreAuthorizationRulesResponse | null>(null);
  const [benefits, setBenefits] = useState<BenefitsResponse | null>(null);
  const [eligibility, setEligibility] = useState<EligibilityResponse | null>(null);
  const [loadingPlan, setLoadingPlan] = useState(false);
  const [checking, setChecking] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [planError, setPlanError] = useState<string | null>(null);

  useEffect(() => {
    if (!insurerId) return;
    let active = true;
    setLoadingPlan(true);
    setPlanError(null);
    setEligibility(null);
    Promise.all([api.authorizationRules(insurerId), api.benefits(insurerId)]).then(([nextRules, nextBenefits]) => {
      if (active) {
        setRules(nextRules);
        setBenefits(nextBenefits);
        setServiceCode((current) => current && nextBenefits.covered_service_codes.includes(current) ? current : nextBenefits.covered_service_codes[0] ?? "");
      }
    }).catch((reason: unknown) => {
      if (active) setPlanError(reason instanceof Error ? reason.message : "Could not load plan rules.");
    }).finally(() => { if (active) setLoadingPlan(false); });
    return () => { active = false; };
  }, [insurerId]);

  const checkEligibility = async (event: React.FormEvent<HTMLFormElement>) => {
    event.preventDefault();
    setChecking(true);
    setError(null);
    setEligibility(null);
    try {
      setEligibility(await api.eligibility(insurerId, { member_id: memberId.trim(), service_date: serviceDate }));
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : "Eligibility check failed.");
    } finally {
      setChecking(false);
    }
  };

  const adjudications = workflows.flatMap((workflow) => {
    const claims = workflow.state.claim_results;
    if (!claims?.primary) return [];
    return [{ workflow, claim: claims.primary }, ...(claims.secondary ? [{ workflow, claim: claims.secondary }] : [])];
  });

  return (
    <div className="animate-in">
      <PageIntro eyebrow="Coordination / insurer rules" title="Pre-authorization & claims" description="Inspect simulated plan rules and eligibility. Claim outcomes appear only after a human-approved workflow submits them to the simulator." />
      <div className="mb-4 rounded-xl border border-amber-200 bg-amber-50 px-4 py-3 text-[10px] leading-4 text-amber-950"><strong>Simulated assessment data:</strong> insurer names, benefit terms, eligibility, and adjudication responses are illustrative INR fixtures. No actual member IDs, policy documents, or external payer responses are available.</div>
      {planError ? <div className="mb-4"><InlineError message={planError} /></div> : null}
      <div className="grid gap-5 xl:grid-cols-[0.9fr_1.1fr]">
        <Card>
          <CardHeader><div><CardTitle>Plan requirements</CardTitle><CardDescription>Authorization rules and benefit details from the insurer API.</CardDescription></div><Badge variant="blue"><Building2 size={11} /> API-backed</Badge></CardHeader>
          <CardContent>
            <div><FieldLabel htmlFor="claimsInsurer">Configured insurer plan</FieldLabel><select id="claimsInsurer" value={insurerId} onChange={(event) => setInsurerId(event.target.value)} className={inputClassName}><option value="">Select insurer</option>{insurers.map((item) => <option key={item.insurer_id} value={item.insurer_id}>{item.insurer_name} · {item.plan_name}</option>)}</select></div>
            {loadingPlan ? <LoadingState label="Loading authorization and benefits…" /> : rules && benefits ? (
              <div className="mt-4">
                <div className="rounded-xl border border-slate-100 bg-slate-50/70 p-3.5">
                  <div className="flex items-center justify-between gap-3"><span className="text-xs font-bold text-slate-700">{insurers.find((item) => item.insurer_id === insurerId)?.plan_name ?? rules.plan_id}</span><Badge variant="neutral">{rules.plan_id}</Badge></div>
                  <p className="mt-3 text-[9px] font-extrabold uppercase tracking-wider text-slate-400">Pre-authorization required</p>
                  {rules.required_service_codes.length ? <div className="mt-2 flex flex-wrap gap-1.5">{rules.required_service_codes.map((code) => <Badge key={code} variant="amber">{code}</Badge>)}</div> : <p className="mt-1.5 text-[11px] text-slate-500">No authorization codes returned by this plan.</p>}
                </div>
                <div className="mt-3 grid grid-cols-2 gap-2">
                  <div className="rounded-xl border border-slate-100 p-3"><PlanFact label="Covered codes" value={benefits.covered_service_codes.join(", ") || "None returned"} /></div>
                  <div className="rounded-xl border border-slate-100 p-3"><PlanFact label="Deductible" value={formatCurrency(benefits.deductible_remaining, benefits.currency)} /></div>
                  <div className="rounded-xl border border-slate-100 p-3"><PlanFact label="Coinsurance" value={`${(Number(benefits.coinsurance_rate) * 100).toFixed(0)}%`} /></div>
                  <div className="rounded-xl border border-slate-100 p-3"><PlanFact label="OOP remaining" value={formatCurrency(benefits.out_of_pocket_remaining, benefits.currency)} /></div>
                </div>
                <p className="mt-3 text-[9px] text-slate-400">Rules are displayed as configured; this panel does not submit a prior-authorization request.</p>
              </div>
            ) : !insurers.length ? <EmptyState title="No insurer plans returned" description="Check that the FastAPI backend is running and configured." icon={<Building2 size={18} />} /> : null}
          </CardContent>
        </Card>
        <Card>
          <CardHeader><div><CardTitle>Member eligibility</CardTitle><CardDescription>Check eligibility against the selected mock insurer and service date.</CardDescription></div><Badge variant="neutral">Read-only check</Badge></CardHeader>
          <CardContent>
            <form onSubmit={(event) => void checkEligibility(event)} className="space-y-3">
              <div><FieldLabel htmlFor="eligibilityMember">Member ID</FieldLabel><input id="eligibilityMember" required value={memberId} onChange={(event) => setMemberId(event.target.value)} className={inputClassName} placeholder="Enter member ID" /></div>
              <div className="grid gap-3 sm:grid-cols-2">
                <div><FieldLabel htmlFor="eligibilityDate">Service date</FieldLabel><input id="eligibilityDate" type="date" required value={serviceDate} onChange={(event) => setServiceDate(event.target.value)} className={inputClassName} /></div>
                <div><FieldLabel htmlFor="eligibilityCode">Service code (reference)</FieldLabel><select id="eligibilityCode" className={inputClassName} value={serviceCode} onChange={(event) => setServiceCode(event.target.value)}><option value="">Select code</option>{benefits?.covered_service_codes.map((code) => <option key={code} value={code}>{code}</option>)}</select></div>
              </div>
              <Button type="submit" disabled={checking || !insurerId || !memberId.trim()}>{checking ? <LoaderCircle size={15} className="animate-spin" /> : <Search size={15} />}{checking ? "Checking eligibility…" : "Check eligibility"}</Button>
            </form>
            {error ? <div className="mt-3"><InlineError message={error} /></div> : null}
            {eligibility ? <div className={cn("mt-4 rounded-xl border p-4", eligibility.eligible ? "border-emerald-200 bg-emerald-50/60" : "border-rose-200 bg-rose-50/60")} role="status">
              <div className="flex items-center gap-2">{eligibility.eligible ? <CheckCircle2 size={17} className="text-emerald-600" /> : <CircleAlert size={17} className="text-rose-600" />}<p className="text-sm font-bold text-slate-800">{eligibility.eligible ? "Eligible per insurer response" : "Not eligible per insurer response"}</p></div>
              <p className="mt-2 text-[11px] text-slate-600">Status: <strong>{eligibility.status}</strong> · Plan: {eligibility.plan_id} · Member: {eligibility.member_id}</p>
              <p className="mt-1 text-[10px] text-slate-500">This is an eligibility check, not a pre-authorization or claim approval.</p>
            </div> : null}
          </CardContent>
        </Card>
      </div>
      <Card className="mt-5">
        <CardHeader><div><CardTitle>Workflow claim adjudications</CardTitle><CardDescription>Simulated assessment insurer results only; these are not real payer adjudications.</CardDescription></div><Badge>{adjudications.length} results</Badge></CardHeader>
        <CardContent>
          {adjudications.length ? <div className="overflow-x-auto"><table className="w-full min-w-[650px] text-left text-xs"><thead className="border-b border-slate-100 text-[9px] font-extrabold uppercase tracking-wider text-slate-400"><tr><th className="pb-2 pr-3">Patient</th><th className="pb-2 pr-3">Plan</th><th className="pb-2 pr-3">Type</th><th className="pb-2 pr-3">Status</th><th className="pb-2 pr-3 text-right">Billed</th><th className="pb-2 pr-3 text-right">Payer paid</th><th className="pb-2 text-right">Responsibility</th></tr></thead><tbody className="divide-y divide-slate-100">{adjudications.map(({ workflow, claim }) => <tr key={`${workflow.workflow_id}-${claim.claim_id}`}><td className="py-3 pr-3 font-semibold text-slate-700">{getPatientName(workflow)}</td><td className="py-3 pr-3 text-slate-500">{claim.plan_id}</td><td className="py-3 pr-3 capitalize text-slate-500">{claim.claim_type}</td><td className="py-3 pr-3"><Badge variant={statusVariant(claim.status)}>{readableStatus(claim.status)}</Badge></td><td className="py-3 pr-3 text-right text-slate-600">{formatCurrency(claim.billed_amount, claim.currency)}</td><td className="py-3 pr-3 text-right font-semibold text-slate-700">{formatCurrency(claim.payer_paid, claim.currency)}</td><td className="py-3 text-right text-slate-600">{formatCurrency(claim.patient_responsibility, claim.currency)}</td></tr>)}</tbody></table></div> : <EmptyState title="No insurer claim results yet" description="The workflow claims agent submits claims only after the claim-submission approval gate. Adjudications will appear here if returned by the backend." icon={<FileClock size={20} />} />}
        </CardContent>
      </Card>
    </div>
  );
}

function AudioPage({ workflows }: { workflows: WorkflowResponse[] }) {
  const candidates = workflows.filter((workflow) =>
    getFinancial(workflow) || workflow.status === "AUDIT_FAILED",
  );
  const [selectedId, setSelectedId] = useState(candidates[0]?.workflow_id ?? "");
  const [audioScript, setAudioScript] = useState<WorkflowAudioScriptResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [scriptError, setScriptError] = useState<string | null>(null);
  const [speechError, setSpeechError] = useState<string | null>(null);
  const [playback, setPlayback] = useState<"idle" | "playing" | "paused">("idle");
  const [speechRate, setSpeechRate] = useState(1);
  const selected = candidates.find((workflow) => workflow.workflow_id === selectedId) ?? candidates[0];
  const transcript = audioScript?.script ?? "";
  const speechSupported = typeof window !== "undefined"
    && "speechSynthesis" in window
    && typeof SpeechSynthesisUtterance !== "undefined";

  useEffect(() => {
    if (!selectedId && candidates[0]) setSelectedId(candidates[0].workflow_id);
  }, [candidates, selectedId]);

  useEffect(() => {
    if (!selectedId) {
      setAudioScript(null);
      setScriptError(null);
      return;
    }
    let active = true;
    setAudioScript(null);
    setScriptError(null);
    setLoading(true);
    setPlayback("idle");
    void api.getWorkflowAudioScript(selectedId)
      .then((response) => { if (active) setAudioScript(response); })
      .catch((reason: unknown) => {
        if (active) setScriptError(reason instanceof Error ? reason.message : "The patient script could not be loaded.");
      })
      .finally(() => { if (active) setLoading(false); });
    return () => {
      active = false;
      if (speechSupported) window.speechSynthesis.cancel();
    };
  }, [selectedId]);

  useEffect(() => () => {
    if ("speechSynthesis" in window) window.speechSynthesis.cancel();
  }, []);

  const togglePlayback = () => {
    if (!speechSupported) {
      setSpeechError("Voice is not supported in this browser. You can still read the transcript below.");
      return;
    }
    const synthesis = window.speechSynthesis;
    if (playback === "playing") {
      synthesis.pause();
      setPlayback("paused");
      return;
    }
    if (playback === "paused" && synthesis.paused) {
      synthesis.resume();
      setPlayback("playing");
      return;
    }
    if (!transcript) return;
    setSpeechError(null);
    const utterance = new SpeechSynthesisUtterance(transcript);
    utterance.lang = audioScript?.locale ?? "en-IN";
    utterance.rate = speechRate;
    const voices = synthesis.getVoices();
    utterance.voice = voices.find((voice) => voice.lang.toLowerCase() === "en-in")
      ?? voices.find((voice) => voice.lang.toLowerCase().startsWith("en-"))
      ?? null;
    utterance.onend = () => setPlayback("idle");
    utterance.onerror = () => {
      setPlayback("idle");
      setSpeechError("The browser could not play this briefing. The transcript is still available.");
    };
    synthesis.cancel();
    synthesis.speak(utterance);
    setPlayback("playing");
  };

  const changeSpeechRate = (rate: number) => {
    if (speechSupported && window.speechSynthesis.speaking) {
      window.speechSynthesis.cancel();
      setPlayback("idle");
    }
    setSpeechRate(rate);
  };

  return (
    <div className="animate-in">
      <PageIntro
        eyebrow="Patient tools / communication"
        title="Patient audio briefing"
        description="Read or listen to a short patient-friendly script built from reconciled INR figures. Browser speech is optional; the transcript is always available."
        action={candidates.length ? <select aria-label="Select audio workflow" className={cn(inputClassName, "w-auto min-w-[230px]")} value={selected?.workflow_id ?? ""} onChange={(event) => setSelectedId(event.target.value)}>{candidates.map((workflow) => <option key={workflow.workflow_id} value={workflow.workflow_id}>{getPatientName(workflow)} · {workflow.workflow_id.slice(0, 8)}</option>)}</select> : undefined}
      />
      {selected && audioScript ? (
        <div className="grid gap-5 xl:grid-cols-[0.9fr_1.1fr]">
          <Card className="overflow-hidden">
            <div className="relative bg-gradient-to-br from-[#123c65] via-[#16588f] to-[#267dc4] p-6 text-white sm:p-8">
              <div className="absolute -right-10 -top-14 h-52 w-52 rounded-full border border-white/10" /><div className="absolute -right-3 -top-7 h-36 w-36 rounded-full border border-white/10" />
              <div className="relative"><Badge className="border border-white/20 bg-white/10 text-white">PATIENT-FRIENDLY SUMMARY</Badge><div className="mt-7 flex items-center gap-3"><div className="grid h-12 w-12 place-items-center rounded-full bg-white/15"><Mic2 size={21} /></div><div><p className="font-display text-lg font-bold">{audioScript.patient_name}</p><p className="text-[10px] text-blue-100">Workflow {selected.workflow_id.slice(0, 8)} · audit passed</p></div></div>
                <div className="mt-8 flex h-16 items-center justify-center gap-1.5 overflow-hidden rounded-xl bg-white/10 px-5" aria-hidden="true">{Array.from({ length: 44 }, (_, index) => <span key={index} className={cn("w-1 rounded-full bg-blue-100/75", playback === "playing" ? "animate-pulse" : "")} style={{ height: `${10 + (index * 17 + 13) % 38}px`, animationDelay: `${(index % 8) * 80}ms` }} />)}</div>
                <div className="mt-5 flex items-center justify-between"><span className="text-[10px] text-blue-100/70">Browser voice · {audioScript.locale}</span><Badge className="bg-white/15 text-white">{audioScript.financial_result.currency} reconciled</Badge></div>
                <div className="mt-4 flex items-center gap-3">
                  <Button className="flex-1 bg-white text-brand-800 hover:bg-blue-50" onClick={togglePlayback} disabled={!transcript}>{playback === "playing" ? <Pause size={16} /> : <Play size={16} fill="currentColor" />}{playback === "playing" ? "Pause" : playback === "paused" ? "Resume" : "Play audio"}</Button>
                  <label className="text-[10px] text-blue-100">Speed <select aria-label="Speech speed" className="ml-1 rounded-lg border border-white/30 bg-white/10 px-2 py-2 text-white" value={speechRate} onChange={(event) => changeSpeechRate(Number(event.target.value))}><option className="text-slate-900" value="0.8">0.8×</option><option className="text-slate-900" value="1">1×</option><option className="text-slate-900" value="1.2">1.2×</option></select></label>
                </div>
              </div>
            </div>
            <CardContent className="pt-4">
              <div className="flex items-start gap-2 rounded-xl border border-amber-100 bg-amber-50/70 p-3 text-[10px] leading-4 text-amber-900"><CircleAlert size={14} className="mt-0.5 shrink-0" /><span>The script uses reconciled amounts from simulated plans. It is not a real insurer decision or payment guarantee.</span></div>
              {!speechSupported ? <p className="mt-3 text-xs text-slate-600" role="status">Voice is not supported in this browser. You can still read the transcript.</p> : null}
              {speechError ? <p className="mt-3 text-xs text-rose-700" role="alert">{speechError}</p> : null}
            </CardContent>
          </Card>
          <Card>
            <CardHeader><div><CardTitle>Briefing transcript</CardTitle><CardDescription>Returned by the backend from the passing reconciliation.</CardDescription></div><AudioLines size={18} className="text-brand-500" /></CardHeader>
            <CardContent>
              <p className="rounded-xl border border-slate-100 bg-slate-50/60 p-4 text-sm leading-7 text-slate-600" data-testid="audio-transcript">{transcript}</p>
              <div className="mt-5 grid grid-cols-2 gap-3 sm:grid-cols-4"><PlanFact label="Billed" value={formatInrFlowAmount(audioScript.financial_result.billed_amount)} /><PlanFact label="Primary" value={formatInrFlowAmount(audioScript.financial_result.primary_payment)} /><PlanFact label="Secondary" value={formatInrFlowAmount(audioScript.financial_result.secondary_payment)} /><PlanFact label="Patient share" value={formatInrFlowAmount(audioScript.financial_result.final_out_of_pocket)} /></div>
            </CardContent>
          </Card>
        </div>
      ) : loading ? (
        <Card><LoadingState label="Loading the audited patient script…" /></Card>
      ) : scriptError ? (
        <div role="alert" data-testid="audio-blocking-warning"><InlineError message={`Blocking warning: ${scriptError}`} /></div>
      ) : <Card><EmptyState title="No briefing data available" description="Complete a workflow and pass its financial audit to request a patient script." icon={<Headphones size={20} />} /></Card>}
      <div className="mt-5 flex items-center gap-2 rounded-xl border border-slate-200 bg-white px-4 py-3 text-[10px] leading-4 text-slate-500"><AudioLines size={14} className="shrink-0 text-brand-600" /><span>Speech uses the browser speechSynthesis API. The transcript remains visible when voice playback is unavailable.</span></div>
    </div>
  );
}

function GeneratedLetters({ workflows }: { workflows: WorkflowResponse[] }) {
  const ready = workflows.filter((workflow) => workflow.state.generated_document && workflow.status === "COMPLETED");
  const [lettersByWorkflow, setLettersByWorkflow] = useState<Record<string, LetterGenerationResponse>>({});
  const [selected, setSelected] = useState<{ workflowId: string; documentType: WorkflowLetterType; insurerId: string } | null>(null);
  const [previewUrl, setPreviewUrl] = useState<string | null>(null);
  const [busyWorkflowId, setBusyWorkflowId] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const selectedLetter = selected
    ? lettersByWorkflow[selected.workflowId]?.letters.find((letter) => letter.insurer_id === selected.insurerId)
    : undefined;

  useEffect(() => {
    if (!selected || !selectedLetter) {
      setPreviewUrl(null);
      return;
    }
    let cancelled = false;
    let objectUrl: string | null = null;
    setPreviewUrl(null);
    setError(null);
    void api.getWorkflowLetterPdf(selected.workflowId, selected.documentType, selected.insurerId)
      .then((pdf) => {
        objectUrl = URL.createObjectURL(pdf);
        if (cancelled) URL.revokeObjectURL(objectUrl);
        else setPreviewUrl(objectUrl);
      })
      .catch((requestError: unknown) => {
        if (!cancelled) setError(requestError instanceof Error ? requestError.message : "Could not load the generated PDF.");
      });
    return () => {
      cancelled = true;
      if (objectUrl) URL.revokeObjectURL(objectUrl);
    };
  }, [selected, selectedLetter]);

  const generateLetters = async (workflow: WorkflowResponse) => {
    const documentType: WorkflowLetterType = workflow.state.generated_document?.pre_authorization
      ? "preauthorization"
      : "reimbursement";
    setBusyWorkflowId(workflow.workflow_id);
    setError(null);
    try {
      const response = await api.createWorkflowLetters(workflow.workflow_id, documentType);
      setLettersByWorkflow((current) => ({ ...current, [workflow.workflow_id]: response }));
      if (response.letters.length > 0) {
        setSelected({
          workflowId: workflow.workflow_id,
          documentType,
          insurerId: response.letters[0].insurer_id,
        });
      } else {
        setError("The server did not return any insurer letters for this workflow.");
      }
    } catch (requestError) {
      setError(requestError instanceof Error ? requestError.message : "Could not generate the insurer letters.");
    } finally {
      setBusyWorkflowId(null);
    }
  };

  return (
    <Card className="mt-5">
      <CardHeader><div><CardTitle>Insurer letters</CardTitle><CardDescription>Generate compliant letters on the server and preview the stored PDF for each insurer.</CardDescription></div><Badge variant="blue"><FileDown size={11} /> PDF</Badge></CardHeader>
      <CardContent>
        {ready.length ? (
          <div className="space-y-2">
            {ready.map((workflow) => {
              const documentType: WorkflowLetterType = workflow.state.generated_document?.pre_authorization
                ? "preauthorization"
                : "reimbursement";
              const letters = lettersByWorkflow[workflow.workflow_id]?.letters ?? [];
              return (
                <div key={workflow.workflow_id} className="rounded-xl border border-slate-100 p-3">
                  <div className="flex flex-col gap-3 sm:flex-row sm:items-center">
                    <div className="grid h-9 w-9 shrink-0 place-items-center rounded-xl bg-rose-50 text-rose-600"><FileText size={16} /></div>
                    <div className="min-w-0 flex-1">
                      <p className="truncate text-xs font-bold text-slate-700">{getPatientName(workflow)} · {documentType === "preauthorization" ? "Pre-authorization" : "Retrospective reimbursement"}</p>
                      <p className="mt-0.5 text-[10px] text-slate-400">Workflow {workflow.workflow_id.slice(0, 8)} · Audit {workflow.state.generated_document?.audit.status}</p>
                    </div>
                    <Button size="sm" variant="secondary" disabled={busyWorkflowId === workflow.workflow_id} onClick={() => void generateLetters(workflow)}>
                      {busyWorkflowId === workflow.workflow_id ? <LoaderCircle size={14} className="animate-spin" /> : <FileDown size={14} />}
                      {letters.length ? "Regenerate letters" : "Generate letters"}
                    </Button>
                  </div>
                  {letters.length > 0 && (
                    <div className="mt-3 flex flex-wrap gap-2">
                      {letters.map((letter) => (
                        <Button
                          key={letter.insurer_id}
                          size="sm"
                          variant={selected?.workflowId === workflow.workflow_id && selected.insurerId === letter.insurer_id ? "default" : "secondary"}
                          onClick={() => setSelected({ workflowId: workflow.workflow_id, documentType, insurerId: letter.insurer_id })}
                        >
                          {letter.insurer_name}
                        </Button>
                      ))}
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        ) : <EmptyState title="No completed workflow documents" description="Server letters are available after a workflow completes with a passing financial audit." icon={<FileDown size={19} />} />}
        {error && <div className="mt-3"><InlineError message={error} /></div>}
        {selectedLetter && (
          <div className="mt-5 overflow-hidden rounded-xl border border-slate-200">
            <div className="flex flex-wrap items-center justify-between gap-2 border-b border-slate-100 bg-slate-50 px-4 py-3">
              <div>
                <p className="text-xs font-bold text-slate-700">{selectedLetter.subject}</p>
                <p className="mt-0.5 text-[10px] text-slate-500">{selectedLetter.insurer_name} · {selectedLetter.insurer_reference}</p>
              </div>
              {previewUrl && <a className="text-xs font-semibold text-brand-700 hover:text-brand-800" href={previewUrl} download={`${selectedLetter.document_type}-${selectedLetter.insurer_id}.pdf`}>Download PDF</a>}
            </div>
            {previewUrl ? (
              <iframe className="h-[620px] w-full bg-slate-100" src={previewUrl} title={`${selectedLetter.insurer_name} letter PDF`} />
            ) : <div className="grid h-48 place-items-center text-xs text-slate-500"><LoaderCircle size={16} className="mr-2 inline animate-spin" /> Loading server-generated PDF…</div>}
          </div>
        )}
        <p className="mt-3 text-[9px] leading-4 text-slate-400">Letters are generated and stored by the backend only when the workflow audit has passed. Pre-authorization wording does not represent insurer approval.</p>
      </CardContent>
    </Card>
  );
}

export default App;
