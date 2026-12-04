# DuCO-Agent

DuCO-Agent is an assessment prototype for coordinating two separate insurance
journeys: Priya's retrospective ₹30,000 physiotherapy reimbursement and Aarav's
prospective ₹4,50,000 ACL reconstruction and meniscectomy pre-authorization. It
extracts evidence from supplied documents, applies configurable simulated
insurance rules, calculates coordination of benefits (COB) deterministically,
and pauses for human approval before claim submission and final document
generation.

**All insurer integrations, policy terms, eligibility results, and decisions
are simulated assessment data. Calculated amounts are illustrative, not
coverage guarantees or actual insurer decisions.**

## Features

- Extracts PDF text and locally OCRs PNG/JPG documents; validates extracted
  fields, source evidence, and line-item totals.
- Keeps the MRI report as clinical evidence, not a bill. Inferred medical
  codes are suggestions that require verification.
- Runs reimbursement and pre-authorization as distinct workflow types.
- Coordinates simulated primary and secondary claims with a deterministic INR
  COB engine and reconciliation checks.
- Pauses at human review, claim-submission, and final-document approval gates.
- Persists extractions, claims, workflow state, events, and generated documents
  in SQLite.
- Provides a React dashboard, financial visualization, generated PDF letters,
  and a patient briefing script with browser speech playback.

## Technology

- Frontend: React, TypeScript, Vite, Tailwind CSS, Playwright.
- Backend: Python, FastAPI, Pydantic, LangGraph, SQLite.
- Documents: PyMuPDF, Pillow, Tesseract OCR, ReportLab.
- Optional Gemini image extraction is disabled by default and is not used to
  calculate insurance payouts.

## Architecture

The frontend calls the versioned FastAPI API. The backend extracts and
validates documents, runs a resumable LangGraph coordination workflow, calls
the application's own simulated insurer endpoints, calculates COB with
deterministic rules, and persists state and audit events to SQLite. See
[docs/architecture.md](docs/architecture.md) for the component and workflow
details and [backend/README.md](backend/README.md) for the API and configuration
reference.

## Prerequisites

- Python 3.10 or later.
- Node.js 20 or later and npm.
- Tesseract OCR for PNG/JPG and scanned-PDF extraction. On Windows, install a
  Tesseract distribution and set `TESSERACT_CMD` if it is not found at the
  standard install path.
- Gemini credentials are not required for the default deterministic workflow.

## Install and run

In PowerShell, create the backend environment and configure its local settings:

```powershell
cd backend
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements-dev.txt
Copy-Item .env.example .env
uvicorn app.main:app --reload --env-file .env
```

In a second terminal, install the locked frontend dependencies and start Vite:

```powershell
cd frontend
Copy-Item .env.example .env
npm ci
npm run dev
```

Open `http://localhost:5173`. The frontend example points to the local API at
`http://localhost:8000`. The backend example contains empty optional Gemini and
Tesseract overrides; do not put real credentials in tracked files.

## Assessment demonstration

Start both services, then use **Document intelligence**:

1. Upload `sample_inputs/aarav_mri_report.pdf` as an MRI report. Confirm that it
   is clinical evidence and has no bill total; do not treat it as an invoice.
2. Upload `sample_inputs/surgeon_estimate.jpg` as Aarav's surgical estimate.
   Start **pre-authorization**, link only Aarav's MRI, select `SURGERY`, use
   synthetic `SIM-` patient/member identifiers, and load
   `sample_inputs/user_query.txt` in the natural-language intake field. The
   estimate is request evidence, not an incurred claim.
3. Upload `sample_inputs/priya_pt_invoice.png` as Priya's physiotherapy invoice.
   Start **reimbursement**, select `PHYSIOTHERAPY`, use synthetic `SIM-`
   identifiers, and load the same intake text file. Secondary coverage can be
   enabled for this journey when desired.
4. Review any validation corrections, then explicitly approve each pending
   workflow action in the UI. Inspect the simulated response and generated
   output only after the workflow completes its approval gates.

The estimate and invoice are labelled ₹4,50,000 and ₹30,000 respectively in
the supplied fixtures. The simulator may return different authorization
statuses; it does not contact a real insurer or guarantee a payout. The
Priya invoice and intake brief identify Priya Sen. The workflow verifies
the document name against the configured patient/member ID pair before using
the selected coverage record.

## Verification

Run the backend tests from `backend/`:

```powershell
python -m pytest -q
```

Run the frontend type check and production build from `frontend/`:

```powershell
npm run build
```

Run the configured browser demonstration from `frontend/` (install the
Playwright browser once with `npx playwright install chromium`):

```powershell
npm run test:e2e
```

The Playwright suite starts its own local API and Vite servers and exercises
both assessment journeys. Tests requiring image OCR need the Tesseract
executable installed. For dependency installation, use `npm ci` so the
committed `frontend/package-lock.json` is respected.