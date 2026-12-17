# Auth page screenshot

The sign-in and sign-up pages show one real screenshot of the trace view from 1024 px up: `frontend/public/landing/auth-trace-{light,dark}.webp`, 1388×1034 px (2× device scale). `AccountPage.jsx` picks the file for the resolved theme and holds the pixel size: update it when the capture changes.

The landing page has no screenshots since 2026-12-17. It embeds the real workbench with a recorded run (`landing-spec.md`).

## Data

A local account named `Demo` with email `demo@example.com` (never a personal address) and a generated password. The image shows the live run that failed on `ORD-404` (7 spans, 2.96 s), captured 2026-11-26. Make a new one with:

```powershell
$env:AGENT_DEBUGGER_ENDPOINT = 'http://127.0.0.1:8008/api/v1/traces'
$env:AGENT_DEBUGGER_API_KEY = '<demo key>'
uv run --directory examples/tool_task_agent --locked python -m tool_task_agent ask 'Please fulfill order ORD-404 for 3 sensor kits'
```

Never fake a duration or a failure. Do not delete stored runs to tidy the data without asking.

## Capture

1. Start the durable stack (`docs/local-development.md`, "Durable pipeline"): `docker compose up -d`, the backend on 8008, the trace writer, and `npm.cmd run dev` in `frontend/` (5175). Reuse running processes.
2. Sign in as Demo in a browser driven by Playwright. For each theme, open a new context with `deviceScaleFactor: 2`, viewport 1440×740 and `localStorage['agent-debugger.frontend.v1.theme']` set to `light` or `dark` before the page loads.
3. Open the run with its first error selected. Move the pointer to a corner and blur the focused element, so no hover or focus ring is in the image. Clip the tree and waterfall, from the top of the page content to y 517, measuring the boxes in the page.
4. Convert to WebP at quality 80 with `sharp` (in `docs-site/node_modules`), save under the names above and look at both on the built sign-in page at 1440 px.
