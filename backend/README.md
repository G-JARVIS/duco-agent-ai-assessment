# DuCO-Agent backend

The backend exposes versioned FastAPI endpoints for two configurable mock
insurers. HTTP handlers are in `app/api`, insurance rules are in
`app/mock_insurers/policies.json`, deterministic calculations live in
`app/services`, coordination is orchestrated by `app/workflows` and
`app/agents`, and claim/EOB records are persisted to SQLite.

## Run locally

From this directory, create and activate a virtual environment, then install
runtime and development dependencies:

```powershell
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload --env-file .env
```

The SQLite database is created at the configured path on startup. The
`DUCO_INSURER_CONFIG` file can be edited to change plan eligibility, covered
services, deductible, coinsurance, out-of-pocket limit, secondary payment, and
pre-authorization rules. Claim outcomes are calculated from those settings.

## Simulated INR coordination of benefits

The deterministic `app.services.cob_engine.COBEngine` is a separate, directly
configurable calculation path; it does not use an LLM. Build `PlanRules` for each patient's primary plan and, when
applicable, spouse-dependent secondary plan, then pass claims to
`process_claims()` or `process_batch_json()`. The default simulated COB roles
are employee-primary and spouse-dependent-secondary, and callers can override
the role labels in `PatientCoverage`.

All monetary inputs must be `Decimal`, strings, or integers (binary floats are
rejected); outputs are INR strings rounded to paise with `ROUND_HALF_UP`.
Configure covered service codes, remaining deductible, coinsurance, remaining
out-of-pocket amount, remaining policy payment limit, and the secondary COB
maximum on each `PlanRules`.
`None` policy-limit/COB-maximum values explicitly mean no configured cap.
Missing required policy details or an absent configured policy return
`review_required` rather than producing a guessed payout. The workflow stores
deductible and out-of-pocket accumulators in SQLite by policy, patient, and plan
year; standalone engines without an accumulator repository keep state only in
memory. Claim IDs are deduplicated for the lifetime of the engine instance.

Claim exclusions remain patient responsibility. Claim adjustments are treated
as provider write-offs and reduce both eligible expense and final bill
responsibility. The primary EOB is created first and passed to the secondary
calculation; secondary payment is limited by its own benefits, remaining
eligible expense, policy limit, and COB maximum. `process_batch_json()` returns
an itemized JSON object grouped by patient, with both payer payments, final
out-of-pocket amounts, EOBs, and calculation ledgers. These simulated rules
are in-memory and are not persisted across process restarts.

The document upload API accepts PNG, JPG, PDF, and UTF-8 TXT files at
`POST /api/v1/documents/extract` (multipart field `file`). It returns structured
extraction fields, confidence, missing-field and amount-consistency checks, and
a validation status, including per-field source, confidence, and source-text
evidence. TXT uploads are classified as `USER_QUERY`; controlled intent
extraction identifies explicitly requested plan order, out-of-pocket cost,
pre-authorization letters, and insurer names, with deterministic regex fallback.
Retrieve a persisted result at
`GET /api/v1/documents/extractions/{extraction_id}`.

PDF text is extracted with PyMuPDF. Image-only PDFs and PNG/JPG uploads use
local Tesseract OCR. Image preprocessing uses Pillow to grayscale, deskew,
denoise, apply adaptive thresholding, and upscale 2x before OCR. `pytesseract`
is installed with the Python dependencies; the Tesseract executable must also
be installed separately.

On Windows, install the UB-Mannheim Tesseract build from
[UB-Mannheim's Tesseract releases](https://github.com/UB-Mannheim/tesseract/wiki).
Set `TESSERACT_CMD` to the installed executable (not the installer), for
example in `backend/.env`:

```dotenv
TESSERACT_CMD=C:\Program Files\Tesseract-OCR\tesseract.exe
```

The backend also discovers the standard Windows installation path when
`TESSERACT_CMD` is unset. `GET /api/v1/health/ocr` reports whether the local
engine is usable; startup logs the same availability check. If `TESSERACT_CMD`
is explicitly set to a nonexistent file, the backend reports it as unavailable
instead of silently choosing another executable.

Gemini image fallback is off by default. To enable structured vision extraction
only when OCR confidence is low, local OCR is unavailable, or extracted fields
are inconsistent, set both `DUCO_ENABLE_GEMINI_VISION=true` and `GEMINI_API_KEY`
in `.env`; `GEMINI_MODEL` is optional. Gemini-derived image values require
source-text evidence and are marked for human verification. Field provenance
identifies `tesseract`, `gemini`, `pdf_text`, or `plain_text`; inferred CPT/ICD
codes remain unverified suggestions and are never presented as printed codes.
Handwritten content is kept separate from printed service lines and flagged for
human verification. Gemini failures leave valid deterministic values intact;
if neither OCR nor enabled Gemini vision can read an image, extraction returns
an explicit error rather than an empty success.

`POST /api/v1/documents/extractions/{extraction_id}/review` persists corrected
fields and a human review decision to SQLite. Approvals are recorded only when
required fields are present and line-item totals are consistent.

The `sample_inputs/` directory contains synthetic, clearly labeled assessment
fixtures. They are not company-provided documents or actual patient records.

## Assessment policy data and patient journeys

The default mock insurer schedules are **simulated assessment fixtures**, not
real insurer policies. Both are explicitly labelled `simulated_assessment`,
use INR with no conversion, and accept only synthetic member IDs prefixed with
`SIM-`. No real member IDs, insurer policy documents, or verified policy terms
were provided. The configured deductibles, coinsurance, limits, and secondary
payment rates are illustrative values for assessment behavior only; do not
present them as actual coverage.

Use the workflows as follows:

- Aarav: start from `surgeon_estimate.jpg` as a `pre_authorization` workflow and
  link only the matching patient's MRI report. The estimate's explicit CPT
  codes and INR amounts are request evidence; it is not treated as an invoice
  or an incurred claim. The COB stage is explicitly `not_applicable`, and the
  mock response is labelled simulated.
- Priya: start from `priya_pt_invoice.png` as a `reimbursement` workflow. The
  invoice's documented retrospective service dates, line items, total, and
  separately captured handwritten notes remain distinct; inferred CPT
  suggestions are never represented as verified codes.
- `user_query.txt` is a shared synthetic intake brief and can be attached to
  either workflow. The supplied patient ID/member ID pair must match a
  configured coverage record, and the extracted name must match that record;
  mismatches stop at Intake before policy lookup.

For either journey, use the configured synthetic patient/member identifier
pair (for example `SIM-AARAV` / `SIM-AARAV-MEMBER`, or `SIM-PRIYA` /
`SIM-PRIYA-MEMBER`). Patient IDs and member IDs are distinct and are validated
together against the coverage registry; these are simulated, not retrieved
member IDs.

## Agentic claims workflow

`POST /api/v1/agent-workflows` starts a typed LangGraph execution from a saved
document extraction. Intake, Extraction, and Validation run first; validation
may loop back to targeted extraction twice before human review. The workflow
then determines COB order from `app/mock_insurers/patients.json`, checks policy,
calculates COB, and submits claims or a pre-authorization request as applicable.
Missing or unusable insurer benefits route to `POLICY_DATA_MISSING`. Policy
eligibility, benefits, authorization, primary claim, EOB, and secondary-claim
operations are real HTTP requests to this application's mock-insurer FastAPI
routes. Recoverable policy and claim API operations are retried at most three
times with bounded backoff; claim retries use stable payload-hash idempotency
keys.

COB order uses the policyholder rule, then the birthday rule for dependents
covered under both parents, then the longer-coverage rule. Missing relationship,
parent DOB, or enrollment data routes to human review instead of guessing. The
decision rationale and confidence are persisted and surfaced as a simulated
assumption in the UI. A secondary plan that excludes the billed service is
disabled with an explanation in the workflow output.

The assessment coverage registry maps Aarav Sen to Plan B as policyholder and
Plan A as dependent, and Priya Sen to Plan A as policyholder and Plan B as
dependent. The workflow form loads these synthetic roles from
`GET /api/v1/mock-insurers/patients` and preselects the derived primary and
secondary plans. Users can enable `manual_cob_override`; the workflow then
retains the selected order and surfaces a warning for insurer confirmation.

The COB node maps the returned simulated policy benefits into the existing
deterministic `COBEngine`; Gemini is never given authority to calculate or change insurance
payouts. If `GEMINI_API_KEY` is configured, the controlled Gemini service may
summarize extraction-completeness metadata only. Without a key, that optional
annotation is skipped and document validation remains deterministic.

Workflow checkpoints and ordered node/tool events are stored in the same
SQLite database as claims and extractions. A run pauses in
`AWAITING_CLAIM_APPROVAL` before any claim submission, then pauses in
`AWAITING_DOCUMENT_APPROVAL` after the ledger and claim-consistency audit. The
approval endpoint resumes execution at the persisted next graph node. A
rejection ends the run without executing the gated action.

Workflow validation reviews can be corrected using
`POST /api/v1/agent-workflows/{workflow_id}/review`. An approved, complete
correction resumes the same saved graph at Validation. API failures in Policy
or Claims can be retried using `POST /api/v1/agent-workflows/{workflow_id}/retry`;
claim submissions carry workflow-scoped idempotency keys to avoid duplicate
mock claims.

Workflow financial inputs, simulated insurer benefits, claim APIs, EOBs, and
frontend displays use INR. No currency conversion is applied. Custom insurer
configuration with a non-INR currency is rejected by the workflow rather than
converted. The Audit Agent reconciles COB payments and patient responsibility
against returned claim/EOB values before output.

For pre-authorization, Policy validates the simulated member/benefit response
and Authorization checks each procedure against the configured rules before
submitting the estimate and linked MRI evidence to
`POST /api/v1/insurers/{insurer_id}/preauthorizations`. The simulator may return
`pending`, `approved`, `denied`, or `needs_info`; `needs_info` pauses for
additional linked evidence through
`POST /api/v1/workflows/{workflow_id}/authorization-evidence`. COB is explicitly
not applicable to an unincurred estimate. Simulator results are identified as
simulated in the API result and generated PDF; they are not real coverage
decisions. For retrospective reimbursement, the normal INR COB,
primary/secondary claim, EOB, and audit path applies.

Insurer letters are available only after a workflow is `COMPLETED` and its
financial audit has passed. `POST
/api/v1/workflows/{workflow_id}/documents/preauthorization` generates one
structured request letter and server-rendered PDF per insurer requiring
authorization; `POST
/api/v1/workflows/{workflow_id}/documents/reimbursement` generates the
retrospective claim letters for insurers with submitted claims. Each response
includes insurer-specific letter fields and a `pdf_url`. Download the stored
PDF with `GET
/api/v1/workflows/{workflow_id}/documents/{preauthorization|reimbursement}/pdf?insurer_id=...`.
Generated PDFs are persisted in SQLite and remain explicitly labelled as
simulated; a pre-authorization letter says “Requested, not approved” and never
represents simulator approval. A reimbursement letter flags missing diagnosis
documentation and labels inferred CPT codes as suggested and unverified.

Transitions are conditional: Intake routes a missing extraction to
`NEEDS_HUMAN_REVIEW`; otherwise Extraction and Validation run, with invalid
or incomplete documents routed to `NEEDS_HUMAN_REVIEW` and valid documents to
Policy. Policy routes missing insurer/benefit data to `POLICY_DATA_MISSING`,
ineligible members or missing pre-authorization evidence to
`NEEDS_HUMAN_REVIEW`, recoverable API errors through at most three attempts,
and validated plans to COB. COB pauses at `AWAITING_CLAIM_APPROVAL`; approval
routes to Claims, while rejection routes to `REJECTED`. Claims routes successful adjudications to Audit and Output. Any ledger, currency,
payment, or patient-responsibility discrepancy fails the audit closed and is
persisted with the workflow events. The graph performs up to two corrections
using the primary EOB payment as authoritative and re-adjudicates secondary
coverage; unresolved discrepancies route to `NEEDS_HUMAN_REVIEW` without
generating a document. A passing audit pauses at `AWAITING_DOCUMENT_APPROVAL`,
whose approval generates the final output and routes to `COMPLETED`.

- `POST /api/v1/agent-workflows` — body: `extraction_id`, `patient_id`,
  `member_id`, `primary_insurer_id`, `service_code`, and optionally
  `secondary_insurer_id`, `service_date`, `secondary_enabled`,
  `user_query_file_name`, `user_query`, `workflow_type`
  (`reimbursement` or `pre_authorization`), and
  `supporting_extraction_ids`.
- `GET /api/v1/agent-workflows/{workflow_id}` — current state and execution
  history, including each real mock-insurer tool call.
- `GET /api/v1/workflows` — persisted workflow summaries.
- `GET /api/v1/workflows/{workflow_id}/graph` — nodes, edges, and persisted
  state transitions.
- `POST /api/v1/workflows/{workflow_id}/authorization-evidence` — attach
  same-patient extraction IDs requested by a simulated pre-authorization.
- `POST /api/v1/agent-workflows/{workflow_id}/review` — body: `decision`
  (`save`, `approve`, or `reject`) plus corrected document fields. Approval
  resumes the same workflow only after validation passes.
- `POST /api/v1/agent-workflows/{workflow_id}/approval` — body:
  `{"stage":"claim_submission","approved":true}` or
  `{"stage":"document_generation","approved":true}`. Set `approved` to false
  to reject the pending action.
- `POST /api/v1/agent-workflows/{workflow_id}/retry` — retries a failed Policy
  or Claims stage from its persisted node checkpoint.

## API

- `GET /health`
- `POST /api/v1/documents/extract`
- `GET /api/v1/documents/extractions/{extraction_id}`
- `POST /api/v1/documents/extractions/{extraction_id}/review`
- `GET /api/v1/mock-insurers`
- `POST /api/v1/mock-insurers/{insurer_id}/eligibility`
- `GET /api/v1/mock-insurers/{insurer_id}/benefits`
- `GET /api/v1/mock-insurers/{insurer_id}/pre-authorization/rules`
- `POST /api/v1/mock-insurers/{insurer_id}/pre-authorizations`
- `POST /api/v1/insurers/{insurer_id}/preauthorizations`
- `POST /api/v1/mock-insurers/{insurer_id}/primary-claims`
- `GET /api/v1/mock-insurers/{insurer_id}/claims/{claim_id}/eob`
- `POST /api/v1/mock-insurers/{insurer_id}/secondary-claims`
- `POST /api/v1/agent-workflows`
- `GET /api/v1/agent-workflows/{workflow_id}`
- `POST /api/v1/agent-workflows/{workflow_id}/review`
- `POST /api/v1/agent-workflows/{workflow_id}/approval`
- `POST /api/v1/agent-workflows/{workflow_id}/retry`
- `GET /api/v1/workflows`
- `GET /api/v1/workflows/{workflow_id}/graph`
- `POST /api/v1/workflows/{workflow_id}/authorization-evidence`
- `POST /api/v1/workflows/{workflow_id}/documents/preauthorization`
- `POST /api/v1/workflows/{workflow_id}/documents/reimbursement`
- `GET /api/v1/workflows/{workflow_id}/documents/preauthorization/pdf?insurer_id=...`
- `GET /api/v1/workflows/{workflow_id}/documents/reimbursement/pdf?insurer_id=...`

Interactive request/response schemas are available at `/docs`.

## Test

```powershell
python -m pytest
```
