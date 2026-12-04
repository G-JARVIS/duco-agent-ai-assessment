# Contributing

## Branches and pull requests

- Start from an up-to-date `main` and work on a feature branch; do not push
  directly to `main`.
- Use a descriptive prefix such as `feat/`, `fix/`, `docs/`, `test/`, or
  `chore/`, for example `feat/document-validation`.
- Open a pull request from the feature branch into `main`. Describe the
  behavior change, link relevant context, and wait for review and CI before
  merging.

## Commit messages

Use Conventional Commit-style messages with a short, imperative summary:

- `feat: add document validation review`
- `fix: preserve MRI evidence as clinical support`
- `docs: clarify simulated insurer decisions`
- `test: cover reimbursement approval gates`

## Local verification

Before submitting a pull request, run the checks relevant to your changes:

```powershell
# Backend, from backend/
python -m pytest -q

# Frontend type check and production build, from frontend/
npm ci
npm run build

# Browser assessment journeys, from frontend/
npx playwright install chromium
npm run test:e2e
```

Image-based extraction tests require the Tesseract executable. Keep assessment
fixtures and insurer results clearly labelled as simulated, never commit
credentials or local data, and call out any unrun checks in the pull request.
