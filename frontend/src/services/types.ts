export interface ApiErrorResponse {
  error?: {
    code?: string;
    message?: string;
  };
  details?: unknown;
}

export interface HealthResponse {
  status: string;
  service: string;
}

export type DocumentType = "pt_invoice" | "mri_report" | "surgical_estimate";
export type ValidationStatus = "valid" | "review_required";
export type HumanReviewStatus = "not_reviewed" | "pending" | "approved" | "rejected";

export interface ExtractedService {
  description: string;
  service_date: string | null;
  amount: string | null;
  cpt_code: string | null;
  cpt_code_origin: "explicit" | "ai_suggested" | "human_corrected" | null;
}

export interface DocumentExtraction {
  extraction_id: string;
  file_name: string;
  document_type: DocumentType;
  patient_name: string | null;
  clinic_name: string | null;
  document_date: string | null;
  report_date: string | null;
  diagnosis: string | null;
  medical_findings: string[];
  document_notes?: string[];
  service_dates: string[];
  services: ExtractedService[];
  total_amount: string | null;
  extraction_confidence: number;
  extraction_method: string;
  extraction_warnings: string[];
  human_review_status: HumanReviewStatus;
  human_reviewed_at: string | null;
  validation_status: ValidationStatus;
  missing_fields: string[];
  validation_issues: string[];
  created_at: string;
}

export interface DocumentReviewRequest {
  decision: "save" | "approve" | "reject";
  patient_name?: string | null;
  clinic_name?: string | null;
  document_date?: string | null;
  report_date?: string | null;
  diagnosis?: string | null;
  medical_findings?: string[];
  document_notes?: string[];
  service_dates?: string[];
  services?: ExtractedService[];
  total_amount?: string | null;
}

export interface InsurerSummary {
  insurer_id: string;
  insurer_name: string;
  plan_id: string;
  plan_name: string;
  data_classification: "simulated_assessment";
}

export interface PatientPlanEnrollment {
  insurer_id: string;
  plan_id: string;
  member_id: string;
  relationship: string;
  coverage_start_date: string | null;
  parent_date_of_birth: string | null;
}

export interface PatientCoverage {
  patient_id: string;
  member_id: string;
  patient_name: string;
  relationship: string;
  dob: string;
  plan_enrollments: PatientPlanEnrollment[];
  data_classification: "simulated_assessment";
}

export interface EligibilityRequest {
  member_id: string;
  service_date: string | null;
}

export interface EligibilityResponse {
  insurer_id: string;
  plan_id: string;
  member_id: string;
  eligible: boolean;
  status: string;
  data_classification: "simulated_assessment";
}

export interface BenefitsResponse {
  insurer_id: string;
  plan_id: string;
  covered_service_codes: string[];
  deductible_remaining: string;
  coinsurance_rate: string;
  out_of_pocket_remaining: string;
  currency: string;
  data_classification: "simulated_assessment";
}

export interface PreAuthorizationRulesResponse {
  insurer_id: string;
  plan_id: string;
  required_service_codes: string[];
  data_classification: "simulated_assessment";
}

export interface WorkflowStartRequest {
  extraction_id: string;
  supporting_extraction_ids?: string[];
  workflow_type?: "reimbursement" | "pre_authorization";
  patient_id: string;
  member_id: string;
  primary_insurer_id: string;
  secondary_insurer_id?: string | null;
  service_code: string;
  service_date?: string | null;
  secondary_enabled: boolean;
  manual_cob_override?: boolean;
  user_query_file_name?: string | null;
  user_query?: string | null;
}

export type WorkflowStatus =
  | "RUNNING"
  | "NEEDS_HUMAN_REVIEW"
  | "POLICY_DATA_MISSING"
  | "API_FAILURE"
  | "AWAITING_CLAIM_APPROVAL"
  | "AWAITING_DOCUMENT_APPROVAL"
  | "COMPLETED"
  | "REJECTED"
  | "AUDIT_FAILED";

export interface WorkflowEvent {
  event_id: number;
  agent: string;
  decision: string;
  details: Record<string, unknown>;
  created_at: string;
}

export interface LedgerEntry {
  sequence: number;
  stage: string;
  description: string;
  amount: string;
  balance_after: string;
  policy_id: string | null;
}

export interface FinancialEob {
  claim_id: string;
  patient_id: string;
  service_code: string;
  payer_role: string;
  policy_id: string;
  currency: string;
  billed_amount: string;
  eligible_expense: string;
  allowed_amount: string;
  deductible_applied: string;
  coinsurance: string;
  payer_payment: string;
  patient_responsibility_after_payment: string;
  ledger: LedgerEntry[];
}

export interface FinancialBreakdown {
  claim_id: string;
  patient_id: string;
  status: string;
  currency: string;
  billed_amount: string;
  eligible_expense: string;
  exclusions: string;
  adjustments: string;
  primary_payment: string;
  secondary_payment: string;
  final_out_of_pocket: string;
  primary_eob: FinancialEob | null;
  secondary_eob: FinancialEob | null;
  ledger: LedgerEntry[];
  review_reasons: string[];
  duplicate_of: string | null;
}

export interface ClaimAdjudication {
  claim_id: string;
  insurer_id: string;
  plan_id: string;
  claim_type: string;
  status: string;
  billed_amount: string;
  allowed_amount: string;
  payer_paid: string;
  patient_responsibility: string;
  reason_codes: string[];
  processed_at: string;
  currency: string;
  primary_claim_id: string | null;
  data_classification: "simulated_assessment";
}

export interface GeneratedWorkflowDocument {
  workflow_id: string;
  status: string;
  claim: Record<string, unknown>;
  financial_breakdown: FinancialBreakdown | null;
  claim_adjudications: {
    primary: ClaimAdjudication;
    primary_eob: ClaimAdjudication;
    secondary: ClaimAdjudication | null;
  } | null;
  pre_authorization: WorkflowState["pre_authorization_result"] | null;
  coverage_explanation?: string | null;
  audit: {
    status: string;
  };
}

export interface WorkflowState {
  workflow_id?: string;
  request?: WorkflowStartRequest;
  status?: WorkflowStatus;
  current_agent?: string;
  stage_statuses?: Partial<Record<
    "intake" | "extraction" | "validation" | "policy" | "cob" | "claims" | "audit_output",
    string
  >>;
  document?: DocumentExtraction;
  supporting_documents?: DocumentExtraction[];
  normalized_claim?: {
    patient_id: string;
    member_id: string;
    service_code: string;
    service_date: string;
    billed_amount: string;
    diagnosis_codes?: string[];
  };
  policy_data?: {
    primary?: {
      eligibility?: EligibilityResponse;
      benefits?: BenefitsResponse;
      authorization?: PreAuthorizationRulesResponse;
    };
    secondary?: {
      eligibility?: EligibilityResponse;
      benefits?: BenefitsResponse;
      authorization?: PreAuthorizationRulesResponse;
    } | null;
  };
  cob_order?: {
    determined: boolean;
    primary_insurer_id: string | null;
    secondary_insurer_id: string | null;
    strategy: string;
    rationale: string;
    confidence: number;
    manual_override?: boolean;
    warning?: string | null;
  };
  coverage_explanation?: string;
  financial_result?: FinancialBreakdown;
  financial_estimate_basis?: string;
  reconciliation_report?: {
    passed: boolean;
    discrepancies: Array<{ code: string; object_name: string; message: string }>;
  };
  claim_results?: {
    primary?: ClaimAdjudication;
    primary_eob?: ClaimAdjudication;
    secondary?: ClaimAdjudication | null;
  };
  pre_authorization_result?: {
    request_id: string | null;
    insurer_id: string;
    plan_id: string;
    status: "approved" | "denied" | "pending" | "needs_info" | "not_required";
    service_code: string;
    procedure_codes: string[];
    requested_amount: string;
    currency: string;
    simulated: boolean;
    disclaimer: string;
    authorizations?: Array<Record<string, unknown>>;
  };
  generated_document?: GeneratedWorkflowDocument;
  error?: string;
}

export interface WorkflowResponse {
  workflow_id: string;
  status: WorkflowStatus;
  current_agent: string | null;
  state: WorkflowState;
  history: WorkflowEvent[];
  created_at: string;
  updated_at: string;
}

export interface WorkflowAudioScriptResponse {
  workflow_id: string;
  patient_name: string;
  locale: "en-IN";
  audit_status: "passed";
  script: string;
  financial_result: FinancialBreakdown;
}

export type WorkflowLetterType = "preauthorization" | "reimbursement";

export interface WorkflowLetter {
  document_type: WorkflowLetterType;
  workflow_id: string;
  letter_date: string;
  insurer_id: string;
  insurer_name: string;
  plan_id: string;
  insurer_reference: string;
  patient_id: string;
  patient_name: string;
  member_id: string;
  subject: string;
  invoice_number: string | null;
  dates_of_service: string[];
  mri_date: string | null;
  radiologist: string | null;
  clinical_summary: string | null;
  medical_necessity: string | null;
  planned_date: string | null;
  line_items: Array<{
    description: string;
    amount: string;
    service_date: string | null;
    cpt_code: string | null;
    cpt_code_note: string | null;
  }>;
  total_amount: string;
  currency: "INR";
  cob_statement: string;
  estimated_insurer_share: string;
  estimated_patient_share: string;
  cost_share_basis: string;
  warnings: string[];
  enclosures: string[];
  signature_block: string | null;
  disclaimer: string;
  letter_text: string;
  pdf_url: string;
}

export interface LetterGenerationResponse {
  workflow_id: string;
  document_type: WorkflowLetterType;
  audit_status: string;
  letters: WorkflowLetter[];
}

export interface WorkflowApprovalRequest {
  stage: "claim_submission" | "document_generation";
  approved: boolean;
}
