# Architecture

## System components

- **React and TypeScript frontend (`frontend/src/`)** provides document
  upload, extraction review, workflow configuration, approval actions,
  financial results, generated-document downloads, and patient briefing
  playback. It communicates with the backend over the versioned HTTP API.
- **FastAPI backend (`backend/app/api/`)** validates requests, exposes
  document, workflow, mock-insurer, and output routes, and coordinates the
  domain services.
- **LangGraph workflow (`backend/app/agents/agentic_workflow.py`)** runs the
  resumable, stateful coordination. The service layer contains document
  extraction, policy/COB calculations, mock-insurer requests, reconciliation,
  and letter/audio-script generation.
- **SQLite (`backend/app/database/`)** stores claim and EOB records,
  extraction results, workflow snapshots, ordered events and transitions,
  linked documents, and COB accumulators.
- **Assessment fixtures (`backend/app/mock_insurers/`)** define simulated
  insurer benefits and synthetic patient coordination data. They are not real
  policies or insurer integrations.

## Document extraction and validation

PDF text is extracted with PyMuPDF. Scanned PDFs and PNG/JPG images are
preprocessed with Pillow and read using the local Tesseract executable. The
extractor retains source text and field provenance, checks required fields and
amount consistency, and can route uncertain or incomplete results to human
review. Gemini image extraction is optional and disabled by default; when
enabled, it is limited to document extraction and its values require
verification. It does not calculate insurance benefits.

The MRI report is clinical evidence, not a bill. A surgical estimate is
prospective request evidence, not an incurred claim. The workflow can link an
MRI only when its extracted patient identity matches the estimate. Codes
inferred from clinical text are marked as suggestions and remain unverified;
explicitly printed codes retain their document provenance.

## LangGraph workflow

The workflow records stage status and execution events and can resume from
persisted state. Its main stages are:

1. **Intake** associates the primary document, optional supporting documents,
   synthetic identifiers, and the natural-language request with the workflow.
2. **Extraction** normalizes document evidence and user-requested tasks.
3. **Validation** checks fields, evidence, and totals. It can request targeted
   extraction retries or pause for a human correction/rejection.
4. **COB order** applies the policyholder rule, then the birthday rule for
   dependents covered by both parents, then the longer-coverage rule. Missing
   relationship, parent birth-date, or enrollment evidence routes to review
   instead of guessing.
5. **Policy** checks eligibility and configured benefits by making HTTP
   requests to this application's simulated insurer routes. Missing benefits
   or recoverable service errors are handled explicitly.
6. **Financial coordination** applies to retrospective reimbursement: a
   deterministic COB engine calculates the primary EOB, secondary payment, and
   patient responsibility using INR and configured plan rules.
7. **Claims or authorization** submits reimbursement claims after approval,
   or sends a prospective estimate and linked MRI to the authorization
   simulator. Pre-authorization does not run COB on an unincurred estimate.
   The simulator can request additional evidence.
8. **Audit and output** reconciles returned claim/EOB amounts with the ledger.
   A discrepancy is corrected and re-audited within the configured attempt
   limit; an unresolved discrepancy is sent for human review.

The graph has conditional paths for validation review, policy/claim retries,
reimbursement versus pre-authorization, additional authorization evidence,
and reconciliation. It is intentionally described here rather than drawn as a
single linear diagram.

## Deterministic COB and simulated integrations

The COB engine uses configured plan rules and decimal arithmetic; an LLM does
not calculate or alter payouts. It applies deductibles, coinsurance, limits,
exclusions, adjustments, and secondary coordination limits from the mock
configuration. Missing policy details require review rather than guessed
benefits. The default configuration uses simulated INR assessment values;
those values are illustrative, not verified coverage terms.

The workflow calls the application's own mock-insurer API for eligibility,
benefits, authorization, claim adjudication, and EOB data. These are local
simulator requests, not connections to external insurers. Any returned
eligibility, authorization status, claim decision, or estimated patient cost
is simulated and is not an insurer guarantee.

## Human approval, persistence, and output

Document corrections are saved before validation resumes. Human approval is
required before claim submission and again before final document generation;
rejection stops the pending action. Pre-authorization evidence requests pause
the workflow until supporting documents are supplied.

SQLite persists claims/EOBs, extraction data, workflow state, transitions,
ordered events, linked documents, generated PDFs, and patient/plan-year
accumulators. Workflow responses expose execution history for audit and review.
After a workflow passes reconciliation and required approvals, the backend
generates simulated insurer letters and PDF downloads. It also supplies a
patient-friendly briefing script, which the frontend can read with browser
speech playback.

## Local configuration

See [backend/README.md](../backend/README.md) for endpoint details, environment
variables, OCR setup, and workflow request examples. The frontend configuration
is documented in [README.md](../README.md). Gemini vision is opt-in; no
credential is required for the default deterministic workflow.