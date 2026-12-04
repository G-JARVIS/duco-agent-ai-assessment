import { expect, test, type Page } from "@playwright/test";
import { stat } from "node:fs/promises";
import { resolve } from "node:path";

const apiUrl = "http://127.0.0.1:8001";
const workspaceRoot = resolve(process.cwd(), "..");

type BrowserFailures = {
  consoleErrors: string[];
  failedRequests: string[];
  badResponses: string[];
};

function watchBrowser(page: Page): BrowserFailures {
  const failures: BrowserFailures = {
    consoleErrors: [],
    failedRequests: [],
    badResponses: [],
  };
  page.on("console", (message) => {
    if (message.type() === "error") failures.consoleErrors.push(message.text());
  });
  page.on("requestfailed", (request) => {
    if (request.url().startsWith(apiUrl)) {
      failures.failedRequests.push(`${request.method()} ${request.url()}: ${request.failure()?.errorText}`);
    }
  });
  page.on("response", (response) => {
    if (response.url().startsWith(apiUrl) && response.status() >= 400) {
      failures.badResponses.push(`${response.status()} ${response.url()}`);
    }
  });
  return failures;
}

function expectNoBrowserFailures(failures: BrowserFailures) {
  expect(failures.consoleErrors).toEqual([]);
  expect(failures.failedRequests).toEqual([]);
  expect(failures.badResponses).toEqual([]);
}

async function uploadSample(page: Page, fileName: string) {
  const uploaded = page.waitForResponse((response) =>
    response.url().includes("/api/v1/documents/extract")
    && response.request().method() === "POST",
  );
  await page.getByLabel("Choose PDF, PNG, or JPG document").setInputFiles(
    resolve(workspaceRoot, "sample_inputs", fileName),
  );
  const response = await uploaded;
  expect(response.status()).toBe(201);
  return response.json();
}

async function approveWorkflow(page: Page, workflowId: string) {
  const claimApproval = page.waitForResponse((response) =>
    response.url().endsWith(`/api/v1/agent-workflows/${workflowId}/approval`)
    && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Approve & continue" }).click();
  const submitted = await claimApproval;
  expect((await submitted.json()).status).toBe("AWAITING_DOCUMENT_APPROVAL");

  const documentApproval = page.waitForResponse((response) =>
    response.url().endsWith(`/api/v1/agent-workflows/${workflowId}/approval`)
    && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Approve & continue" }).click();
  const completed = await documentApproval;
  expect((await completed.json()).status).toBe("COMPLETED");
}

async function startWorkflow(page: Page, buttonName: string) {
  const start = page.waitForResponse((response) =>
    response.url().endsWith("/api/v1/agent-workflows")
    && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: buttonName }).click();
  const response = await start;
  expect(response.status()).toBe(202);
  let workflow = await response.json();
  if (workflow.status === "NEEDS_HUMAN_REVIEW") {
    expect(workflow.state.stage_statuses.validation).toBe("needs_human_review");
    const review = page.waitForResponse((result) =>
      result.url().endsWith(`/api/v1/agent-workflows/${workflow.workflow_id}/review`)
      && result.request().method() === "POST",
    );
    await page.getByRole("button", { name: "Save corrections & approve" }).click();
    const reviewed = await review;
    expect(reviewed.ok()).toBeTruthy();
    workflow = await reviewed.json();
  }
  expect(workflow.status).toBe("AWAITING_CLAIM_APPROVAL");
  return workflow.workflow_id as string;
}

async function verifyFinancialFlow(page: Page, workflowId: string) {
  const response = await page.request.get(
    `${apiUrl}/api/v1/agent-workflows/${workflowId}`,
  );
  expect(response.ok()).toBeTruthy();
  const workflow = await response.json();
  const result = workflow.state.financial_result;
  expect(workflow.state.request.user_query_file_name).toBe("user_query.txt");
  expect(workflow.state.request.user_query).toContain("list the explicitly quoted CPT codes");
  expect(workflow.state.reconciliation_report.passed).toBe(true);

  await page.getByRole("button", { name: "COB financials" }).click();
  const chart = page.getByTestId("cost-flow-chart");
  await expect(chart).toBeVisible();
  expect(JSON.parse((await chart.getAttribute("data-flow-values")) ?? "{}")).toMatchObject({
    bill: result.billed_amount,
    primary: result.primary_payment,
    secondary: result.secondary_payment,
    patient: result.final_out_of_pocket,
    adjustment: result.adjustments,
  });
  await expect(page.getByTestId("flow-amount-bill")).toHaveAttribute("data-amount", result.billed_amount);
  await expect(page.getByTestId("flow-amount-deductible")).toHaveAttribute(
    "data-amount",
    result.primary_eob.deductible_applied,
  );
  await expect(page.getByTestId("flow-amount-primary")).toHaveAttribute("data-amount", result.primary_payment);
  await expect(page.getByTestId("flow-amount-secondary")).toHaveAttribute("data-amount", result.secondary_payment);
  await expect(page.getByTestId("flow-amount-patient")).toHaveAttribute("data-amount", result.final_out_of_pocket);
  await expect(page.getByTestId("flow-amount-bill")).toHaveText(
    new Intl.NumberFormat("en-IN", {
      style: "currency",
      currency: "INR",
      maximumFractionDigits: 2,
    }).format(Number(result.billed_amount)),
  );
  return result;
}

async function verifyAudioTranscript(page: Page, workflowId: string) {
  const responsePromise = page.waitForResponse((response) =>
    response.url().endsWith(`/api/v1/workflows/${workflowId}/audio-script`),
  );
  await page.getByRole("button", { name: "Patient briefing" }).click();
  const response = await responsePromise;
  expect(response.ok()).toBeTruthy();
  const audio = await response.json();
  const transcript = page.getByTestId("audio-transcript");
  await expect(transcript).toBeVisible();
  await expect(transcript).toHaveText(audio.script);
  expect(audio.audit_status).toBe("passed");
  return audio;
}

async function generateAndDownloadPdf(page: Page, fileName: string) {
  const generation = page.waitForResponse((response) =>
    response.url().includes("/documents/")
    && response.request().method() === "POST",
  );
  await page.getByRole("button", { name: "Generate letters" }).click();
  const response = await generation;
  expect(response.ok()).toBeTruthy();
  await expect(page.getByRole("link", { name: "Download PDF" })).toBeVisible();

  const downloadPromise = page.waitForEvent("download");
  await page.getByRole("link", { name: "Download PDF" }).click();
  const download = await downloadPromise;
  const destination = test.info().outputPath(fileName);
  await download.saveAs(destination);
  expect((await stat(destination)).size).toBeGreaterThan(500);
}

test("Aarav surgery journey reconciles, previews a letter, and narrates the estimate", async ({ page }) => {
  const failures = watchBrowser(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Document intelligence" }).click();

  const estimate = await uploadSample(page, "surgeon_estimate.jpg");
  expect(estimate.patient_name).toContain("Aarav");
  expect(estimate.total_amount).toBe("450000");
  await uploadSample(page, "aarav_mri_report.pdf");
  await page.getByRole("button", { name: /surgeon_estimate\.jpg/ }).click();
  await page.getByRole("button", { name: "Start pre-authorization" }).click();
  await page.getByLabel("Synthetic assessment patient ID").fill("SIM-AARAV");
  await page.getByLabel("Synthetic member ID (not a real policy ID)").fill("SIM-AARAV-MEMBER");
  await page.getByRole("checkbox").check();
  await page.getByLabel("Natural-language intake brief (.txt)").setInputFiles(
    resolve(workspaceRoot, "sample_inputs", "user_query.txt"),
  );

  const workflowId = await startWorkflow(page, "Start pre-authorization workflow");
  await approveWorkflow(page, workflowId);
  await generateAndDownloadPdf(page, "aarav-preauthorization.pdf");
  const result = await verifyFinancialFlow(page, workflowId);
  expect(result.billed_amount).toBe("450000.00");

  const audio = await verifyAudioTranscript(page, workflowId);
  expect(audio.script).toContain("four lakh fifty thousand rupees");
  expect(audio.script).toContain("wait for the real insurer's approval");
  expectNoBrowserFailures(failures);
});

test("Priya PT journey reconciles, previews a letter, and narrates the invoice", async ({ page }) => {
  const failures = watchBrowser(page);
  await page.goto("/");
  await page.getByRole("button", { name: "Document intelligence" }).click();

  const invoice = await uploadSample(page, "priya_pt_invoice.png");
  expect(invoice.patient_name).toContain("Priya");
  expect(invoice.total_amount).toBe("30000");
  await page.getByRole("button", { name: /priya_pt_invoice\.png/ }).click();
  await page.getByRole("button", { name: "Start reimbursement" }).click();
  await page.getByLabel("Synthetic assessment patient ID").fill("SIM-PRIYA");
  await page.getByLabel("Synthetic member ID (not a real policy ID)").fill("SIM-PRIYA-MEMBER");
  await page.getByRole("checkbox").check();
  await page.getByLabel("Natural-language intake brief (.txt)").setInputFiles(
    resolve(workspaceRoot, "sample_inputs", "user_query.txt"),
  );
  await page.getByLabel("Secondary insurer").selectOption("insurer2");

  const workflowId = await startWorkflow(page, "Start reimbursement workflow");
  await approveWorkflow(page, workflowId);
  await generateAndDownloadPdf(page, "priya-reimbursement.pdf");
  const result = await verifyFinancialFlow(page, workflowId);
  expect(result.billed_amount).toBe("30000.00");

  const audio = await verifyAudioTranscript(page, workflowId);
  expect(audio.script).toContain("thirty thousand rupees");
  expect(audio.script).toContain("birthday rule");
  expectNoBrowserFailures(failures);
});
