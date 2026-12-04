import type {
  ApiErrorResponse,
  BenefitsResponse,
  DocumentExtraction,
  DocumentReviewRequest,
  DocumentType,
  EligibilityRequest,
  EligibilityResponse,
  HealthResponse,
  InsurerSummary,
  PatientCoverage,
  LetterGenerationResponse,
  PreAuthorizationRulesResponse,
  WorkflowLetterType,
  WorkflowAudioScriptResponse,
  WorkflowApprovalRequest,
  WorkflowResponse,
  WorkflowStartRequest,
} from "./types";

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? "http://localhost:8000").replace(/\/+$/, "");

export class ApiError extends Error {
  readonly status: number;
  readonly code: string | undefined;

  constructor(message: string, status: number, code?: string) {
    super(message);
    this.name = "ApiError";
    this.status = status;
    this.code = code;
  }
}

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`, init);
  } catch (error) {
    const message = error instanceof Error ? error.message : "Network request failed.";
    throw new ApiError(`Could not reach the DuCO-Agent API at ${API_BASE_URL}: ${message}`, 0);
  }

  if (!response.ok) {
    let payload: ApiErrorResponse = {};
    try {
      payload = (await response.json()) as ApiErrorResponse;
    } catch {
      // Non-JSON HTTP errors are reported with their status code below.
    }
    throw new ApiError(
      payload.error?.message ?? `Request failed with HTTP ${response.status}.`,
      response.status,
      payload.error?.code,
    );
  }
  return (await response.json()) as T;
}

async function requestBlob(path: string): Promise<Blob> {
  let response: Response;
  try {
    response = await fetch(`${API_BASE_URL}${path}`);
  } catch (error) {
    const message = error instanceof Error ? error.message : "Network request failed.";
    throw new ApiError(`Could not reach the DuCO-Agent API at ${API_BASE_URL}: ${message}`, 0);
  }
  if (!response.ok) {
    let payload: ApiErrorResponse = {};
    try {
      payload = (await response.json()) as ApiErrorResponse;
    } catch {
      // Non-JSON HTTP errors are reported with their status code below.
    }
    throw new ApiError(
      payload.error?.message ?? `Request failed with HTTP ${response.status}.`,
      response.status,
      payload.error?.code,
    );
  }
  return response.blob();
}

export const api = {
  health: () => request<HealthResponse>("/health"),
  insurers: () => request<InsurerSummary[]>("/api/v1/mock-insurers"),
  patientCoverages: () => request<PatientCoverage[]>("/api/v1/mock-insurers/patients"),
  uploadDocument: (file: File, documentType?: DocumentType) => {
    const body = new FormData();
    body.append("file", file);
    const typeParam = documentType ? `?document_type=${encodeURIComponent(documentType)}` : "";
    return request<DocumentExtraction>(`/api/v1/documents/extract${typeParam}`, {
      method: "POST",
      body,
    });
  },
  getExtraction: (extractionId: string) =>
    request<DocumentExtraction>(`/api/v1/documents/extractions/${encodeURIComponent(extractionId)}`),
  reviewExtraction: (extractionId: string, data: DocumentReviewRequest) =>
    request<DocumentExtraction>(
      `/api/v1/documents/extractions/${encodeURIComponent(extractionId)}/review`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      },
    ),
  eligibility: (insurerId: string, data: EligibilityRequest) =>
    request<EligibilityResponse>(`/api/v1/mock-insurers/${encodeURIComponent(insurerId)}/eligibility`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }),
  benefits: (insurerId: string) =>
    request<BenefitsResponse>(`/api/v1/mock-insurers/${encodeURIComponent(insurerId)}/benefits`),
  authorizationRules: (insurerId: string) =>
    request<PreAuthorizationRulesResponse>(
      `/api/v1/mock-insurers/${encodeURIComponent(insurerId)}/pre-authorization/rules`,
    ),
  startWorkflow: (data: WorkflowStartRequest) =>
    request<WorkflowResponse>("/api/v1/agent-workflows", {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }),
  getWorkflow: (workflowId: string) =>
    request<WorkflowResponse>(`/api/v1/agent-workflows/${encodeURIComponent(workflowId)}`),
  getWorkflowAudioScript: (workflowId: string) =>
    request<WorkflowAudioScriptResponse>(
      `/api/v1/workflows/${encodeURIComponent(workflowId)}/audio-script`,
    ),
  approveWorkflow: (workflowId: string, data: WorkflowApprovalRequest) =>
    request<WorkflowResponse>(
      `/api/v1/agent-workflows/${encodeURIComponent(workflowId)}/approval`,
      {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(data),
      },
    ),
  retryWorkflow: (workflowId: string) =>
    request<WorkflowResponse>(`/api/v1/agent-workflows/${encodeURIComponent(workflowId)}/retry`, {
      method: "POST",
    }),
  reviewWorkflow: (workflowId: string, data: DocumentReviewRequest) =>
    request<WorkflowResponse>(`/api/v1/agent-workflows/${encodeURIComponent(workflowId)}/review`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(data),
    }),
  createWorkflowLetters: (
    workflowId: string,
    documentType: WorkflowLetterType,
  ) =>
    request<LetterGenerationResponse>(
      `/api/v1/workflows/${encodeURIComponent(workflowId)}/documents/${documentType}`,
      { method: "POST" },
    ),
  getWorkflowLetterPdf: (
    workflowId: string,
    documentType: WorkflowLetterType,
    insurerId: string,
  ) =>
    requestBlob(
      `/api/v1/workflows/${encodeURIComponent(workflowId)}/documents/${documentType}/pdf?insurer_id=${encodeURIComponent(insurerId)}`,
    ),
};

export const getApiBaseUrl = () => API_BASE_URL;
