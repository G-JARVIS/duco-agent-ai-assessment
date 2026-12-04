# DuCO-Agent Assessment QA Report

**Assessment date:** 2026-12-03
**Overall readiness:** **NOT READY FOR FINAL SUBMISSION**

## Executive summary

The application has a substantial working foundation: FastAPI endpoints, SQLite persistence, evidence-grounded PDF extraction, a deterministic INR COB engine, resumable LangGraph nodes, approval gates, and a React workspace are present. The backend suite and frontend production build pass. The actual Aarav MRI PDF was uploaded through the browser and rendered with the correct patient and findings.

The most important release blocker is financial integrity. In a real completed workflow probe, the COB ledger reported `INR 400.00` primary, `INR 600.00` secondary, and `INR 0.00` patient responsibility, while the actual mock insurer claim responses paid `400.00` and `480.00`, leaving `120.00` patient responsibility. The workflow's financial audit still returned `passed`. In addition, the configured insurer schedules are denominated in USD while workflow COB treats their numeric amounts as INR. Do not rely on workflow financial totals, generated patient briefings, or the “passed” audit until currency and adjudication reconciliation are corrected.

Other important gaps: the local Tesseract executable is absent, so real PNG/JPG OCR fails with HTTP 503; image fixture assertions substitute OCR text and therefore do not validate actual image reading. The configured Plan B excludes surgery, and the workflow cannot submit prior-authorization evidence or produce the requested patient-specific surgical/reimbursement letters. Browser PDF download and speech playback were not exercised.

## Scope, evidence, and status definitions

- Inspected source, schemas, API routes, persistence, mock policies, extraction, COB, all workflow nodes, frontend pages, existing tests, README files, and Git/GitHub metadata.
- Ran the backend suite (`34 passed`), `npm run build` (TypeScript check and Vite production build passed), direct API probes, real sample-file uploads, a completed in-process workflow, and browser navigation/upload checks.
- The mock insurer is simulated; no real insurer adjudication was performed. Gemini was not used as a financial calculator. No external provider response is represented as tested.
- The browser uses `http://127.0.0.1:5173`; its initial CORS failure was reproduced and corrected in the default configuration, example, and local development configuration. The backend then returned the matching CORS header and the browser connected.
- The browser session had one previously saved extraction/workflow ID that no longer exists on the backend; the frontend reported this as a recoverable saved-record alert.
- **PASS:** directly tested and behaved as required. **FAIL:** contradicted by observed behavior or does not meet the stated requirement. **PARTIAL:** present, but incomplete, isolated, or constrained. **NOT TESTED:** no execution evidence.

## Requirement-to-implementation matrix

### Phase 1 — Codebase and architecture

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| FastAPI app, routes, and error handling | [main.py](../backend/app/main.py#L25), [routes.py](../backend/app/api/routes.py#L56) | Exercised health, policy, claim, document, and workflow routes; malformed and missing inputs | Versioned routes and consistent error envelopes exist. Missing upload returned 422; unsupported text returned 415; invalid PDF signature returned 422; missing records returned 404. | PASS | Continue adding endpoint-level contract tests for boundary cases and claim failures. |
| SQLite claim, extraction, workflow, and event persistence | [connection.py](../backend/app/database/connection.py#L37), [repository.py](../backend/app/database/repository.py#L14), [document_repository.py](../backend/app/database/document_repository.py#L11), [workflow_repository.py](../backend/app/database/workflow_repository.py#L13) | Existing claim/EOB tests, extraction GET-after-POST, workflow GET-after-run | Four tables are initialized; claim/EOB, extraction, workflow state, and ordered events are persisted and retrievable. | PASS | COB accumulator state itself is not persisted; see financial section. |
| Configurable mock Insurer1/Insurer2 policies | [policies.json](../backend/app/mock_insurers/policies.json#L1), [registry.py](../backend/app/mock_insurers/registry.py) | Insurer list, benefits, eligibility, authorization, claim adjudication, custom-policy test | Both configured insurers return the expected plans and policy-driven decisions. Existing tests verify policy overrides and common errors. | PASS | These are mock policies, not evidence of real payer behavior. |
| Document intake, extraction, OCR, PDF processing | [document_ingestion.py](../backend/app/services/document_ingestion.py#L410), [routes.py](../backend/app/api/routes.py#L67) | Uploaded existing PDF, PNG, and JPG through isolated API clients; invalid format probes | PDF text path works. Image path fails explicitly because Tesseract is unavailable. Format/signature/page/upload-size guards exist. | PARTIAL | Install/configure Tesseract and then test actual fixture pixels without monkeypatching OCR. |
| Deterministic COB separated from LLM | [financial_engine.py](../backend/app/services/financial_engine.py#L313), [cob_engine.py](../backend/app/services/cob_engine.py#L22), [controlled_llm.py](../backend/app/services/controlled_llm.py) | Read calculation path and ran INR engine tests | Financial calculation is deterministic Decimal code; LLM service does not calculate payments. | PASS | Keep financial inputs/outputs typed with explicit currency and reconcile against adjudications. |
| Seven-stage LangGraph and human checkpoints | [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L32), [agent_state.py](../backend/app/workflows/agent_state.py) | Existing successful workflow test and direct completed workflow probe | Intake, Extraction, Validation, Policy, COB, Claims, Audit/Output nodes execute; approvals resume from persisted state. | PASS | The audit currently passes a materially inconsistent financial result; see Phase 5. |
| Frontend pages and backend integration | [App.tsx](../frontend/src/App.tsx#L89), [api.ts](../frontend/src/services/api.ts#L16) | Navigated all seven pages and uploaded the existing Aarav PDF | All page views render; API connectivity and PDF upload/display worked after CORS correction. | PARTIAL | Several outcome-dependent controls (completed-workflow PDF, chart, approval, speech playback) were not exercised in browser. |
| Documentation and fixtures | [README.md](../README.md), [backend README](../backend/README.md), [architecture.md](./architecture.md), [sample_inputs/](../sample_inputs) | Inspected docs and fixture inventory | Setup and API/workflow behavior are described; four existing synthetic fixtures exist. `docs/architecture.md` is empty. | PARTIAL | Add an architecture diagram/description and document PR/release workflow; do not treat fixture-mocked OCR as image verification. |

### Phase 2 — Backend API

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| Health | [routes.py](../backend/app/api/routes.py#L56) | `GET /health`, including live backend | HTTP 200; `{"status":"ok","service":"duco-agent-backend"}`. | PASS | — |
| Insurer listing, eligibility, benefits, pre-authorization rules | [routes.py](../backend/app/api/routes.py#L158), [policies.json](../backend/app/mock_insurers/policies.json#L1) | Existing API tests and live frontend fetch after CORS fix | HTTP 200 with configured insurer data; eligibility and rule values match config. | PASS | Rules are informational; no pre-authorization submission endpoint is implemented. |
| Primary claim submission and persisted EOB retrieval | [routes.py](../backend/app/api/routes.py#L209), [claims_service.py](../backend/app/services/claims_service.py#L22) | Existing test submits primary claim, then retrieves its EOB | HTTP 201 claim and HTTP 200 EOB; claim persistence verified. | PASS | No idempotency key/duplicate-request protection on this API path. |
| Secondary claim submission using primary EOB | [claims_service.py](../backend/app/services/claims_service.py#L83), [claims_workflow.py](../backend/app/workflows/claims_workflow.py#L35) | Existing primary/EOB/secondary flow test | HTTP 201; secondary response links the primary claim and uses its remaining responsibility. | PASS | The secondary endpoint's result did not match the workflow's COB secondary amount in the completed workflow probe. |
| Document upload and extraction retrieval | [routes.py](../backend/app/api/routes.py#L61), [document_repository.py](../backend/app/database/document_repository.py#L11) | PDF POST then extraction GET; browser upload | PDF returned HTTP 201 and a saved result; browser displayed response values. | PASS | Original uploaded binaries are not retained, only extraction data. |
| Workflow start, status/history, approval, and resume | [routes.py](../backend/app/api/routes.py#L103), [workflow_repository.py](../backend/app/database/workflow_repository.py#L13) | Existing tests plus full synthetic workflow with both approvals | HTTP 202 start, HTTP 200 approval/status, persisted ordered history, completion after both gates. | PASS | No workflow-list endpoint; browser restores only IDs stored in the current session. |
| Error handling, missing fields, invalid input, and unknown IDs | [main.py](../backend/app/main.py#L75), [routes.py](../backend/app/api/routes.py#L84) | Missing file, unsupported `.txt`, bad PDF signature, unknown extraction/workflow, invalid claim | Returned 422/415/404 with explicit error codes; no success-shaped fallback. | PASS | Add explicit tests for oversized uploads and invalid approval transitions. |
| PDF or audio generation API endpoint | [routes.py](../backend/app/api/routes.py) | Inspected registered routes and OpenAPI surface | No backend PDF-letter or audio endpoint. PDF is generated client-side; audio is browser speech synthesis. | PARTIAL | If server-generated artifacts are rubric requirements, add dedicated endpoints; otherwise score the explicitly client-side implementation. |
| HTTP CORS for the actual Vite browser origin | [config.py](../backend/app/core/config.py#L27), [main.py](../backend/app/main.py#L70) | Reproduced denied preflight for `127.0.0.1:5173`; retested after fix and refreshed browser | Before fix: no allow-origin header. After fix: HTTP 200 preflight with `Access-Control-Allow-Origin: http://127.0.0.1:5173`; browser showed Backend connected. | PASS | Change includes a regression test; ensure deployed `DUCO_CORS_ORIGINS` includes each real frontend origin. |

### Phase 3 — Multimodal extraction and validation

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| Aarav MRI PDF patient and findings | [document_ingestion.py](../backend/app/services/document_ingestion.py#L169), [test_document_ingestion.py](../backend/tests/test_document_ingestion.py#L32) | Uploaded generated `aarav_mri_report.pdf` through the isolated API | Aarav Sen; diagnosis says complete ACL tear with medial meniscus tear; findings state complete ACL tear and medial meniscus posterior-horn tear. No invoice total or CPT estimate is in this MRI result. | PASS | Keep MRI findings distinct from estimate/procedure data. |
| Priya PT invoice amount, services, dates, and invoice number | [document_ingestion.py](../backend/app/services/document_ingestion.py#L141), [test_document_ingestion.py](../backend/tests/test_document_ingestion.py#L56) | Mocked OCR tests and targeted Tesseract integration test against the corrected PNG | Actual image extraction identified Priya Sen, ₹30,000, the service dates, and Tesseract provenance; it correctly leaves the unstated invoice number empty. | PASS | Re-run the integration test where Tesseract is installed. |
| Priya chronic back pain and code suggestions 97161/97110 | [document_ingestion.py](../backend/app/services/document_ingestion.py#L270), [models/documents.py](../backend/app/models/documents.py) | Extracted the generated invoice with local OCR | The image states chronic back pain and service descriptions but prints no codes; code suggestions remain separate and unverified. | PASS | Verify suggestions only through the lookup path; do not present them as source-extracted codes. |
| Aarav surgical estimate CPT 29888/29881 and ₹4,50,000 | [document_ingestion.py](../backend/app/services/document_ingestion.py#L185), [test_document_ingestion.py](../backend/tests/test_document_ingestion.py#L103) | Existing test substituted OCR text; separately attempted actual JPG upload | Mocked transcript yields explicit codes and ₹3,50,000 + ₹1,00,000 = ₹4,50,000. Actual JPG upload returns HTTP 503 (`LOCAL_OCR_UNAVAILABLE`), so the real image facts remain unverified. | PARTIAL | Install/configure Tesseract, then test the unchanged JPG and assert extraction result and evidence. |
| Text input handling | [document_ingestion.py](../backend/app/services/document_ingestion.py#L410), [sample_inputs/user_query.txt](../sample_inputs/user_query.txt) | Uploaded existing text fixture as `user_query.txt` | HTTP 415 `UNSUPPORTED_DOCUMENT_FORMAT`; the text file is a synthetic prompt fixture, not an accepted document format. | FAIL | Add a documented text-input path only if required by the original rubric. |
| Missing fields, confidence, code origin, no invented clinical content | [document_ingestion.py](../backend/app/services/document_ingestion.py#L224), [models/documents.py](../backend/app/models/documents.py#L14) | Existing incomplete-extraction and evidence-merge tests; checked MRI UI result | Missing MRI fields are enumerated and review status is represented. Explicit versus AI-suggested CPT origins are modeled. No diagnosis was added to the MRI sample beyond source-supported text. | PARTIAL | Image validation remains unproven without real OCR; add source-evidence assertions for every high-risk extracted field. |
| OCR failure handling | [document_ingestion.py](../backend/app/services/document_ingestion.py#L515) | Actual PNG and JPG POST requests | Both return HTTP 503 with `LOCAL_OCR_UNAVAILABLE`; no silent extraction is returned. | FAIL | Provide Tesseract in the runtime image or configure `TESSERACT_CMD`; rerun true image tests. |

### Phase 4 — Financial and COB behavior

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| Aarav illustrative primary calculation | [test_financial_engine.py](../backend/tests/test_financial_engine.py#L291), [financial_engine.py](../backend/app/services/financial_engine.py#L313) | Existing deterministic test: ₹4,50,000, ₹15,000 deductible, 10% coinsurance | Primary payment ₹3,91,500; patient share ₹58,500; paise rounding test passes. This test configures `PlanRules` directly. | PASS | It does not show that live Plan B policy config produces these inputs. |
| Priya Plan A primary / Plan B secondary and Aarav reverse roles | [WorkflowStartRequest](../backend/app/models/agent_workflow.py#L20), [WorkflowStartForm](../frontend/src/App.tsx#L768) | Inspected request and frontend plan controls | Roles are user-selected, not derived from patient identity or a patient coverage record; no Priya/Aarav mapping is configured. | PARTIAL | Add explicit verified patient-to-plan coordination data or require/review role confirmation before calculation. |
| Currency and mock-policy-to-INR mapping | [policies.json](../backend/app/mock_insurers/policies.json#L12), [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L602) | Compared policy configuration to `_to_plan_rules`; completed real mock workflow | Plan A/B benefits declare USD, but `_to_plan_rules` drops currency and workflow COB uses the values as INR. A ₹30,000/₹4,50,000 document amount is passed to the USD mock claim APIs without conversion. | FAIL | Make currency explicit end-to-end; define INR workflow rules or an approved conversion policy; reject incompatible currencies rather than silently mixing units. |
| Primary and secondary EOB reconciliation and final patient responsibility | [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L611), [claims_service.py](../backend/app/services/claims_service.py#L83) | Completed workflow with Plan A primary / Plan B secondary, ₹1,000 synthetic claim | COB: 400 + 600, final 0. Mock adjudications: primary 400, secondary 480, remaining 120. Workflow audit reports `passed`. | FAIL | Audit must compare each claim/EOB payer payment, currency, and responsibility with the intended COB result; fail closed on mismatch. Add a regression test for this observed case. |
| Separate deductible accumulators and persistence lifetime | [cob_engine.py](../backend/app/services/cob_engine.py#L27), [test_financial_engine.py](../backend/tests/test_financial_engine.py#L248) | Existing direct-engine accumulator tests | Accumulators are maintained in-memory by policy ID; tests verify distinct configured IDs. Workflow creates a fresh `COBEngine` for each workflow/claim and does not persist accumulator state. | PARTIAL | Persist or explicitly declare per-claim-only accumulators; ensure policy IDs cannot accidentally combine separate patients. |
| Deductibles, coinsurance, exclusions, adjustments, policy caps, and secondary cap | [financial_engine.py](../backend/app/services/financial_engine.py#L313), [cob_engine.py](../backend/app/services/cob_engine.py#L120), [test_financial_engine.py](../backend/tests/test_financial_engine.py) | Focused tests for deductible, coinsurance, exclusions, adjustment, primary limit, secondary maximum, and COB ceiling | Direct `PlanRules` engine tests cover these mechanisms and keep payments within eligible expense. Live policy mapping does not pass policy limit/OOP remaining into `PlanRules`. | PARTIAL | Wire actual configured limits into workflow calculations and test their live policy effect. |
| Primary EOB then secondary processing | [claims_service.py](../backend/app/services/claims_service.py#L83), [test_mock_insurers.py](../backend/tests/test_mock_insurers.py#L61) | Existing API flow fetches primary EOB then submits secondary claim | Secondary claim references primary claim and bases its calculation on primary patient responsibility. | PASS | Reconcile this adjudication against the separately calculated COB output. |
| Duplicate-claim protection | [cob_engine.py](../backend/app/services/cob_engine.py#L27), [test_financial_engine.py](../backend/tests/test_financial_engine.py#L162) | Repeated same claim ID in one engine instance | Duplicate is returned as `duplicate_claim`, without another payment or accumulator update. | PARTIAL | Mock claim API has no idempotency key; COB duplicate tracking is in-memory and each workflow generates a new UUID. |
| INR precision and rounding | [financial_engine.py](../backend/app/services/financial_engine.py#L16), [test_financial_engine.py](../backend/tests/test_financial_engine.py#L291) | Decimal/float rejection and `1.005` half-up rounding test | Decimal arithmetic, INR strings, paise precision, and `ROUND_HALF_UP` behave as expected in the standalone engine. | PASS | Ensure workflow amounts are genuinely INR before formatting/presenting them as INR. |
| Priya retrospective reimbursement vs prospective authorization | [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L315), [policies.json](../backend/app/mock_insurers/policies.json#L22) | Inspected service-date selection, policy routing, and authorization rules | No retrospective/reimbursement claim mode or PT-session completion handling. Workflow blocks any configured authorization-required service without supplied evidence; no pre-auth request/evidence endpoint exists. | FAIL | Model completed services as retrospective reimbursement and do not route completed PT as a prospective authorization request. |
| Financial outcomes never delegated to LLM | [financial_engine.py](../backend/app/services/financial_engine.py#L270), [controlled_llm.py](../backend/app/services/controlled_llm.py) | Code-path inspection and engine tests | COB amounts are computed by deterministic Decimal services; optional LLM use is limited to extraction metadata review. | PASS | Preserve this boundary and test it when optional Gemini integration changes. |

### Phase 5 — Agentic workflow

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| Intake, Extraction, Validation, Policy, COB, Claims, Audit/Output stages | [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L202) | Existing successful workflow test asserts all seven agent names; real in-process workflow produced tool events | Seven named stages execute and persist decisions; insurer tool calls include HTTP status and response data. | PASS | Execution trace is real app-internal HTTP via `ASGITransport`, not an external insurer call. |
| Successful workflow, approvals, resume, persisted history | [test_agentic_workflow.py](../backend/tests/test_agentic_workflow.py#L83), [workflow_repository.py](../backend/app/database/workflow_repository.py#L13) | Test completed both approval gates and re-fetched workflow | Starts at `AWAITING_CLAIM_APPROVAL`, resumes through claims and second gate, then completes with persisted history. | PASS | “COMPLETED” currently overstates assurance because the financial audit can pass despite the observed discrepancy. |
| Missing document, invalid extraction, missing policy information | [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L202), [test_agentic_workflow.py](../backend/tests/test_agentic_workflow.py#L139) | Existing missing/incomplete extraction and unknown insurer tests | Missing/invalid information routes to review or `POLICY_DATA_MISSING`; no claim is submitted before claim approval. | PASS | Add cases for missing amounts/dates through the public API and ensure users can correct and resume them. |
| Bounded policy API retry | [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L29), [test_agentic_workflow.py](../backend/tests/test_agentic_workflow.py#L154) | Injected recoverable eligibility failure | Exactly three attempts; retry events record attempt 1 and 2, then status is `API_FAILURE`. | PASS | Retry is limited to policy checks; claims submission has no bounded retry/recovery path. |
| Insurer API failure handling | [mock_insurer_tools.py](../backend/app/services/mock_insurer_tools.py#L100), [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L497) | Policy failure test and successful actual mock tool events | Policy API errors are classified and persisted. Claim API failure routes to `API_FAILURE`, but no claim retry is implemented/tested. | PARTIAL | Add idempotent claim submission and tests for primary, EOB, and secondary failures/resumption. |
| Human rejection and approval errors | [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L62), [test_agentic_workflow.py](../backend/tests/test_agentic_workflow.py#L200) | Existing claim-stage rejection test | Claim rejection ends in `REJECTED` without primary claim submission. Document-stage rejection and invalid/double approval cases were not tested. | PARTIAL | Test both gates, stale approvals, and repeated approval requests. |
| Failed financial audit and claim consistency | [agentic_workflow.py](../backend/app/agents/agentic_workflow.py#L611) | Injected no synthetic data: compared real workflow COB and mock EOB values from an isolated test run | The observed mismatch was not detected; audit returned `passed` and output generation proceeded. | FAIL | Validate payment totals/currency and patient balance across COB, primary EOB, secondary EOB, and submitted claim before passing audit. |

### Phase 6 — Frontend and browser integration

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| Dashboard, navigation, loading/error/empty states | [App.tsx](../frontend/src/App.tsx#L178), [ui.tsx](../frontend/src/components/ui.tsx#L93) | Browser navigated Overview, Patients, Documents, Agent, Financials, Claims, and Briefing; backend outage and stale ID states observed | All seven page headings rendered; API outage/error was surfaced. After CORS fix the browser connected and loaded insurer data. One stale saved record remains reported as unavailable. | PASS | Consider a remove/forget control for stale IDs; no console error was observed in the post-fix PDF upload. |
| Document upload and extracted field display | [App.tsx](../frontend/src/App.tsx#L582), [api.ts](../frontend/src/services/api.ts#L44) | Browser uploaded existing Aarav MRI PDF | Upload succeeded; patient, diagnosis, findings, confidence, and validation status matched backend response. | PASS | Browser OCR upload for PNG/JPG is blocked by missing Tesseract. |
| Patient coverage and real workflow history | [PatientsPage](../frontend/src/App.tsx#L479), [WorkflowPage](../frontend/src/App.tsx#L855) | Inspected API-derived rendering and browsed page in empty/stale-session state | Pages use workflow/API responses and do not invent patient directory entries. No completed workflow was loaded into the browser for full coverage/history verification. | PARTIAL | Add/verify an end-to-end browser workflow and role display after financial mapping is corrected. |
| Financial figures and charts match backend results | [FinancialPage](../frontend/src/App.tsx#L998), [getFinancial](../frontend/src/App.tsx#L166) | Inspected data flow; compared backend workflow COB with actual mock EOBs | UI charts are sourced from workflow `financial_result`, but this result can disagree with real adjudications and is formatted as INR despite USD mock policies. | FAIL | Block chart/audio/PDF claims of final responsibility until currency and audit reconciliation pass. |
| Agent monitor, approvals, and workflow refresh | [WorkflowPage](../frontend/src/App.tsx#L855), [api.ts](../frontend/src/services/api.ts#L76) | Browser inspected page; backend approval/resume covered by pytest | UI controls call real API actions; no workflow with pending approvals was exercised in browser. | PARTIAL | Add Playwright tests for pending approval, rejection, resume, stale workflow, and API error states. |
| PDF letter download | [GeneratedLetters](../frontend/src/App.tsx#L1263) | Inspected `jsPDF`/`doc.save`; no completed browser workflow was available | Client-side generic coordination PDF is implemented, but actual download was not generated/opened. It omits MRI findings, CPT line items, medical justification, retrospective reimbursement language, and code warnings. | FAIL | Produce requirement-specific content from validated extraction and reconciled adjudication data; open and inspect generated PDFs in browser tests. |
| Patient audio briefing | [AudioPage](../frontend/src/App.tsx#L1194) | Inspected `speechSynthesis` implementation; playback not run | Browser synthesizes a transcript from COB amounts; no audio endpoint/file exists. The transcript can repeat a financial value that does not match insurer EOBs. | PARTIAL | Verify browser voice support and correct financial reconciliation before presenting these figures to a patient. |
| Critical browser console/network errors | [api.ts](../frontend/src/services/api.ts#L30) | Browser initially showed blocked CORS/fetch errors; after fix, health and PDF upload succeeded | The CORS cause was fixed. The stale record returns a handled 404 alert; upload completed without a UI error. A full console/network audit remains outstanding. | PARTIAL | Keep the 127.0.0.1 origin in runtime deployment configuration and add browser console/network assertions to E2E tests. |

### Phase 7 — Output quality

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| Aarav surgical pre-authorization request includes MRI, codes, estimate, justification, and no false approval | [generated_document](../backend/app/agents/agentic_workflow.py#L563), [GeneratedLetters](../frontend/src/App.tsx#L1263) | Inspected backend output shape and client PDF source | Backend output is generic workflow/claim JSON; PDF is a generic coordination letter. Neither composes the required clinical request. Plan B excludes `SURGERY`; Plan A requires authorization for `SURGERY`; no authorization submission exists. | FAIL | Implement a distinct reviewable pre-authorization artifact grounded in MRI/estimate source fields; never label it approved. |
| Priya retrospective request includes ₹30,000 PT, unverified codes, and missing diagnosis warning | [document_ingestion.py](../backend/app/services/document_ingestion.py#L141), [GeneratedLetters](../frontend/src/App.tsx#L1263) | Inspected extraction/output schemas; image extraction itself failed | No retrospective reimbursement output exists; generic PDF does not include service lines, diagnosis warning, or CPT suggestion warning. | FAIL | Add a retrospective document type/output, include exact invoice rows, mark code suggestions unverified, and flag absent diagnosis. |
| Generated documents opened and reviewed | [frontend/src/App.tsx](../frontend/src/App.tsx#L1263) | No completed artifact could be downloaded in browser; `outputs/` contains no generated file | No output document or audio artifact was available to open. | NOT TESTED | After fixing financial consistency, run browser download and inspect both patient-specific outputs and the audio transcript. |

### Phase 8 — GitHub and security posture

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| `.env` ignored and not tracked | [.gitignore](../.gitignore#L1) | `git check-ignore -v backend/.env`; checked tracked files | Backend `.env` is ignored and absent from tracked-file listing. | PASS | Preserve ignore rules and keep secrets only in local/deployment secret storage. |
| Example environment has placeholders | [backend/.env.example](../backend/.env.example#L1), [root .env.example](../.env.example) | Inspected both files | Backend example contains blank secret placeholders and non-secret settings; root-level `.env.example` is empty. | PARTIAL | Either remove the empty root template or provide a correct root-level template; do not copy credentials. |
| No committed API keys/secrets | Tracked repository files | Searched tracked source for common Gemini/OpenAI/AWS key formats; no hits | No matching high-confidence key patterns were found. This is not a full secret scanner or dependency audit. | PASS (limited) | Run a dedicated secret scanner and dependency vulnerability audit before release. |
| Main branch protection | GitHub branch metadata | Queried GitHub branch list for `G-JARVIS/duco-agent-ai-assessment` | GitHub reports `main` as protected. Specific required checks/review settings were not inspectable with available evidence. | PASS (limited) | Verify required reviewers/status checks in repository settings. |
| Feature branch and local change discipline | Local Git status and GitHub branches | Checked branch/status/log and remote branch list | Work is on local `feature/backend-setup`; numerous changes are uncommitted. Remote currently lists `main` and `feature/project-setup`, not this local branch. No push or history change was made. | PARTIAL | Commit only after fixes/tests, push a feature branch, and submit a PR; keep assessment changes out of main. |
| Semantic commits and PR workflow | Local `git log`; repository docs and GitHub PR list | Inspected two local commit subjects, `.github`, README docs, and PR list | One commit uses `feat:`; another is “initialize DuCO-Agent project structure”. No `.github` workflow/PR guidance was found and GitHub reports no pull requests. | FAIL | Document branch/PR/check workflow, add CI for tests/build, and use consistent conventional commit subjects. |
| Sensitive data in sample inputs/logs | [sample_inputs/](../sample_inputs), test logs | Inspected fixture labels and emitted test logs | Fixtures identify themselves as synthetic; errors logged contained request path/code, not document contents. | PASS (limited) | Ensure production logs never include uploaded medical text or personal identifiers. |

### Phase 9 — Automated tests and build

| Requirement | Implementation location | Test performed | Actual result | Status | Evidence / recommended correction |
|---|---|---|---|---|---|
| Backend automated suite | [backend/tests/](../backend/tests) | `Set-Location backend; ..\\.venv\\Scripts\\python.exe -m pytest -q` | **34 passed in 4.87s** after the CORS regression test was added. | PASS | Add cases for false-pass financial audit, image OCR without monkeypatch, claims API failure, document-stage rejection, and API idempotency. |
| Frontend type check and production build | [frontend/package.json](../frontend/package.json#L7) | `Set-Location frontend; npm run build` | `tsc --noEmit` passed; Vite transformed 2,247 modules and generated the production bundle. | PASS | — |
| Integration tests | Backend API/workflow test files | Ran full backend suite; additionally exercised a full workflow and invalid API requests with temporary SQLite databases | In-process API/workflow integration passed its current assertions; the manual cross-calculation probe exposed the audit discrepancy. | PARTIAL | Add reconciliation assertions to the integration suite; do not treat current green suite as financial sign-off. |
| Browser E2E suite | Frontend package/config | Inspected package scripts and exercised shared browser manually | No configured browser E2E test runner/script. Manual navigation and an actual PDF upload were performed; approval, PDF output, audio, and image OCR were not browser-tested. | PARTIAL | Add deterministic Playwright coverage and CI execution. |

## Assessment rubric coverage

| Rubric area | Coverage | Assessment |
|---|---|---|
| Backend/API | All declared route families inspected and exercised through tests or direct requests. | Strong structural coverage; currency and output correctness remain blockers. |
| Persistence | Claim, extraction, workflow, and event persistence verified. | COB accumulators and workflow-list discovery are not persistent/server-enumerable. |
| Multimodal | Actual PDF tested; actual image formats attempted; text rejection verified. | Image OCR is unavailable; OCR fixture tests substitute text. |
| COB | Standalone calculation features and Aarav arithmetic tested. | Workflow-to-policy wiring is not financially trustworthy and audit false-passes. |
| Agents | Seven nodes, real internal tool calls, retry, human gates, and history exercised. | Audit/reconciliation, claims retry, and some rejection cases incomplete. |
| Frontend | All page navigation rendered; backend connectivity and PDF upload verified. | Outcome-dependent pages and generated outputs need browser E2E. |
| Output | Client-side generation mechanisms inspected. | Requested patient-specific outputs were not produced or inspected. |
| Security/Git | Ignore rules, tracked-file patterns, branch metadata, and PR evidence checked. | Main protected; local branch dirty/unpublished; no CI/PR workflow; security scan was limited. |

## Defects and missing features

### Critical defects

1. **Financial currency/model mismatch and false-pass audit.** Mock schedules are USD, while workflow COB labels their unconverted values INR; the audit does not compare calculated amounts with actual mock EOB payer amounts. Observed run: COB final responsibility `0.00`; actual EOB final responsibility `120.00`; audit still `passed`.
2. **Required clinical outputs cannot be produced.** No patient-specific pre-authorization/reimbursement document builder, no prior-authorization submission/evidence input, and no Aarav surgery coverage path in the current Plan B configuration. The generic PDF omits the required clinical source data.

### High-priority defects

1. **PNG/JPG processing unavailable.** Real image requests return `503 LOCAL_OCR_UNAVAILABLE`; required sample image contents are not actually verified.
2. **Patient coverage roles are not configured per patient.** Priya/Aarav primary/secondary plans depend on manual selection.
3. **No retrospective PT reimbursement flow.** Completed PT services are not represented as a separate reimbursement intent.
4. **No HTTP claim idempotency.** Duplicate prevention only exists inside one in-memory COB engine and does not protect API resubmissions.
5. **Current local work is not submission-ready.** Many files are uncommitted on a local feature branch; no PR or CI workflow exists.

### Minor gaps

- Empty root `.env.example` and empty `docs/architecture.md`.
- Browser keeps a stale saved record ID and displays a handled 404 alert.
- Browser stores workflow/extraction IDs in session storage; there is no server-side workflow-list endpoint.
- Generated PDF and speech playback rely on browser APIs and have no automated artifact inspection.
- No complete dependency/security scan was run.

## Manual browser verification still required

- Exercise pending claim approval, claim rejection, document approval/rejection, and workflow refresh through the UI.
- After financial fixes, verify chart values and patient responsibility against both EOBs.
- Generate, download, open, and inspect Aarav and Priya-specific outputs; confirm clinical text, codes/origin warnings, dates, and INR amounts.
- Test browser speech playback and compare the spoken figures with reconciled backend data.
- Install Tesseract, upload the unchanged Priya PNG and Aarav estimate JPG in the UI, and verify extracted patient, amount, findings, codes, confidence, and review flags.
- Verify loading, failure, empty, and review-required interactions in browser E2E; confirm no unexpected console errors or failed requests.

## Final submission readiness

**Not ready.** A passing unit suite and production build are not sufficient while the financial workflow can report a false zero balance and the audit approves it. Complete currency treatment and claim/EOB reconciliation first, then implement the two required output types and enable real OCR. Add regression/integration and browser tests around those requirements before preparing a PR.

### Genuine outcome summary

- **Genuinely works:** API health and mock-insurer endpoints; SQLite claim/extraction/workflow persistence; PDF text extraction for the Aarav MRI; deterministic standalone COB features and the illustrative Aarav arithmetic; persisted seven-stage workflow with human approval/resumption; frontend page navigation; real PDF upload/display; CORS after configuration correction; backend tests and frontend production build.
- **Partially works:** Priya and estimate extraction (tests replace OCR text); insurer workflow policy checks and bounded policy retries; coverage/financial UI; secondary COB calculations in isolation; client-side PDF and browser speech implementations; repository secret/config hygiene.
- **Broken or unsafe to rely on:** Financial totals in the integrated workflow, its “passed” financial audit, USD-to-INR handling, real PNG/JPG OCR, requested pre-authorization/reimbursement documents, and Priya/Aarav policy-role association.
- **Still requires manual verification:** Image OCR after Tesseract setup; actual PDF download/open and speech playback; browser approval lifecycle and financial charts after the audit defect is fixed; detailed GitHub branch-protection rules and a dedicated secret/dependency scan.

## Implementation follow-up

This follow-up records the implementation and verification performed after the 2026-12-03 baseline above. The earlier observations describe the pre-change system and are retained as history; this section is the current status for the requirements it covers. The existing browser session contains an old Aarav MRI workflow created before these changes. It still shows a rejected-history event beside a stale `Needs Human Review` status and treats the MRI as a claim, so it is not evidence that the new workflow works and was not rewritten.

### Implemented

- Human corrections are saved to the extraction and re-normalized into patient/claim data before Validation runs again. Approval resumes the existing workflow at Validation; rejection persists `REJECTED`. Human review decisions and workflow stage/tool events are stored in SQLite.
- Workflows support reimbursement and pre-authorization separately. Linked evidence must match the estimate's patient. MRI reports are clinical support only and do not require an invoice amount or service date. A pre-authorization submits the surgery estimate and linked MRI to the simulator, not as an incurred claim.
- The Aarav test path uses the estimate's documented CPT 29888 (INR 350,000) and CPT 29881 (INR 100,000), total INR 450,000. The Priya test path uses the PT invoice amount of INR 30,000 and its documented service dates. Handwritten notes are separated from service lines and flagged for human verification; inferred CPT mappings remain distinct from verified codes.
- Default insurer fixtures now use INR and are explicitly `simulated_assessment` data. They accept only synthetic `SIM-` member IDs. The workflow rejects a currency mismatch instead of silently converting amounts. No actual member IDs, policy documents, verified coverage terms, or external payer responses were available; fixture benefit values are illustrative and must not be presented as real coverage.
- Seven stage states are persisted from backend workflow decisions. A frontend status alone does not mark a backend stage complete.
- Older persisted extraction snapshots without `document_notes` no longer crash the Human Review UI; the field is treated as optional for display and editing.

### Current verification evidence

| Check | Result |
|---|---|
| Backend regression suite | `Push-Location backend; ..\\.venv\\Scripts\\python.exe -m pytest -q` — **50 passed in 6.97s**. Includes correction propagation, approval/resume, rejection status, patient/document association, separate Aarav/Priya workflow types, INR, and simulated insurer coverage. |
| Frontend type check and production build | `npm --prefix frontend run build` — `tsc --noEmit` passed; Vite production build passed (2,247 modules). |
| Whitespace validation | `git diff --check` — no errors. |
| Live browser smoke check | Reloaded `http://localhost:5173/`; Overview showed backend connected. Opened Agent execution and Document intelligence. The old MRI record rendered without the prior missing-`document_notes` runtime exception; its MRI display showed the documented findings and no extracted total. |
| Local OCR availability | No `tesseract` executable is installed (`Get-Command tesseract` returned no path). Image extraction tests use mocked OCR text and do not prove that the provided PNG/JPG files can be read in this environment. |

### Incomplete or not browser-verified

- No fresh, complete Aarav or Priya journey was completed in the browser. The legacy saved workflow is rejected historical data with an inconsistent stale status, not a valid new-run demonstration.
- Actual PNG/JPG OCR is blocked locally without Tesseract. Do not claim the estimate or PT image has been extracted from its pixels here. If Gemini vision is enabled, verify that its use is approved for the sample documents before enabling it; otherwise use local Tesseract with remote Gemini processing disabled.
- Browser approval/correction/rejection, full policy-to-COB-to-claim/EOB results, both human approval gates, final generated PDF contents/download, cost visualization, and audio playback were not exercised end to end. Backend regression tests are not a substitute for these browser checks.
- No genuine payer response or policy/member data was supplied. Every insurer response and coverage result from the default fixture is simulated.

### Browser demonstration steps

Use fresh uploads and fresh workflows; do not use the historical `aarav_mri_report.pdf` workflow currently saved in this browser session.

1. Start the existing FastAPI backend and Vite frontend using the repository's development instructions, then open `http://localhost:5173/`. Confirm the left footer says **Backend connected**.
2. Open **Document intelligence**. Upload `sample_inputs\\aarav_mri_report.pdf` as an **MRI report**. Confirm the extraction shows Aarav Sen, the stated ACL/medial-meniscus findings, and no document total. Do not correct the MRI into a bill.
3. Upload `sample_inputs\\surgeon_estimate.jpg` as a **Surgical estimate** after local Tesseract is available and remote Gemini processing is disabled unless specifically approved. Select the estimate extraction and choose **Start pre-authorization**. Link only Aarav's MRI, select `SURGERY`, use clearly synthetic `SIM-` patient/member IDs, and optionally attach `sample_inputs\\user_query.txt`. Confirm the request is labelled simulated, is INR 450,000, and does not ask for a service date. Start the workflow, review the human approval checkpoint, and inspect the simulated response and generated output.
4. Upload `sample_inputs\\priya_pt_invoice.png` as a **Physiotherapy invoice** under the same OCR prerequisite. Select the Priya extraction and choose **Start reimbursement**. Use clearly synthetic `SIM-` IDs, choose `PHYSIOTHERAPY`, and optionally enable insurer 2 as secondary. Attach `sample_inputs\\user_query.txt`. Confirm the INR 30,000 invoice and only the documented service dates, inspect handwritten notes and CPT provenance, then review the simulated primary/secondary results and human approval checkpoints.
5. In **Agent execution**, use a fresh pending document review to change a field from the source, click **Save corrections & approve**, and confirm Validation resumes with the normalized value. For rejection, use a separate fresh pending review and click **Reject review**; confirm the new workflow status is `REJECTED` in the backend response/history. Do not infer this from a frontend badge alone.
6. Only after a workflow has actually completed both approval gates, inspect and download its PDF output, open **COB financials** to verify INR amounts against both EOBs, and open **Patient briefing** to test audio. These output checks remain outstanding until performed.

### Submission status

**Partially implemented; end-to-end assessment sign-off remains incomplete.** The targeted backend suite and frontend production build pass, and the historical-payload browser crash is fixed. Real image OCR and the fresh browser journeys/output checks remain unverified. Default insurer data is simulated only; obtain authoritative member IDs and policy terms from an approved source before making any real coverage claim.

## Finalization pass — 2026-12-04

This section records checks actually run during the final engineering pass. The
assessment above is retained as historical evidence; this addendum supersedes
its earlier statements about OCR and fresh browser journeys where new tests
were executed.

### Tests and local validation

| Check | Exact command | Observed result |
|---|---|---|
| Backend suite | `Push-Location backend; ..\.venv\Scripts\python.exe -m pytest -q` | **74 passed** in 57.63s. |
| OCR integration tests | `Push-Location backend; ..\.venv\Scripts\python.exe -m pytest -q -rs tests\test_document_ingestion.py` | **19 passed** in 15.00s, including the two sample-image OCR integration tests. Local Tesseract 5.5.3 was found at the standard Windows install path. |
| Frontend type check and production build | `npm --prefix frontend run build` | **Passed**: `tsc --noEmit`; Vite built 2,000 modules. |
| Browser journeys | `Push-Location frontend; npm run test:e2e` | **2 passed** in 36.9s. The Aarav and Priya journeys uploaded their estimate/invoice and MRI evidence, loaded `user_query.txt`, checked the persisted query, passed approval gates, reconciled, and downloaded PDFs. |
| Frontend dependency audit | `Push-Location frontend; npm audit` | **0 vulnerabilities** reported. |
| Workflow YAML syntax | `.\.venv\Scripts\python.exe -c "import yaml; yaml.load(open('.github/workflows/ci.yml', encoding='utf-8'), Loader=yaml.BaseLoader); print('Workflow YAML parsed successfully')"` | **Passed**; parsed successfully. |
| Whitespace | `git diff --check` | **Passed**; no whitespace errors. |
| Tracked-file credential-pattern scan | PowerShell scan over Git-tracked text files for common cloud/API/private-key token formats | No matching patterns found. This targeted scan is not a substitute for a full secret scanner. |

### Security and dependency findings

- `.\.venv\Scripts\python.exe -m pip_audit -r backend\requirements-dev.txt`
  reported **78 known vulnerability records across Pillow 11.3.0 and pytest
  8.4.2**. The report contains repeated advisory records; no packages or
  declared constraints were changed in this pass. Review compatible fixes
  before submission.
- Gitleaks was not installed and was not run.
- The `.env` files and local SQLite databases are ignored by Git. The supplied
  `.env.example` files contain blank optional credentials or local placeholder
  configuration. No real `.env` values were read.
- No local database or Playwright output is tracked. Playwright result/report
  directories are now ignored.

### CI and GitHub settings

- The repository had **no GitHub Actions workflow or run** when checked. A
  pull-request workflow has now been added locally, but it has not run on
  GitHub because no commit or push was made.
- GitHub repository metadata reports the repository as private and named
  `duco-agent-ai-assessment`. Branch protection/rulesets and collaborator
  membership could not be inspected with the available read-only access;
  verify the `main` rules and evaluator access in repository Settings.
- The Priya invoice image, OCR fixtures, intake brief, and coverage registry now
  identify Priya Sen. Patient ID and member ID are verified as a pair, and the
  extracted patient name must match that configured record before policy lookup.

### Remaining limitations

- No authenticated remote CI run is available yet. The workflow must be
  committed and pushed through the approved feature-branch/PR process before
  GitHub Actions can validate its Linux environment.
- Confirm that `main` disallows direct pushes and requires the intended review
  and CI checks. Confirm evaluator access manually; no invitation or permission
  change was made.
- Simulated policy terms and insurer decisions remain illustrative. They are
  not actual coverage guarantees.
