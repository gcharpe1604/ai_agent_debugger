# Landing page spec

Design: v23, approved 2026-12-17 (user decision; it replaces the Direction C page of 2026-11-27). Reference: `docs/frontend/design-preview/landing-v23-reference.html`. The code is in `frontend/src/features/public`.

**Type decision, 2026-12-17 (user):** monospace section labels are allowed on the landing page only: the small label over a heading, captions, step tabs and lane names, in lower or sentence case, no wide letter-spacing. Everywhere else the decision of 2026-11-29 stands: Inter for UI text, JetBrains Mono for code, file contents, API paths, identifiers and the wordmark.

## 1. Files

| What | Where |
|---|---|
| Header, small-screen menu, footer, dark document | `PublicSite.jsx` |
| Section order | `LandingPage.jsx` |
| One component per section | `sections/*.jsx` |
| Embedded workbench: adapters, demo state, Replay, loading frame | `RecordedWorkbench.jsx`, `WorkbenchFrame.jsx` |
| Pure logic, unit-tested in `landing.test.js` | `scrub.js`, `signalField.js`, `spanField.js`, `tiles.js`, `writer.js`, `diagram.js`, `tabs.js` |
| Data | `recorded/refund-run.json`, `refundRun.js`, `proofRuns.js`, `site.js` |
| CSS (`lp-` classes) | `landing.css`, `landing-sections.css` |

## 2. Layout

- Content is 1120 px wide; the hero workbench is `min(1240px, viewport minus gutters)`. Gutters: 22 px, 16 px up to 340 px wide.
- Section order: hero, two refunds, scrub, workflow tiles, proof, evaluation, quickstart, architecture, final call to action, footer.
- No sideways scroll from 320 px up. No text under 11 px. Code wraps; it never scrolls sideways.

## 3. Rules

**Header.** The docs site's header uses the same wordmark and 56 px bar (`frontend/src/styles/chrome.css`). Links: Docs, Quickstart, GitHub, Sign in, Get started. Signed in: Open dashboard instead of the last two. On small screens the links move into the menu. No theme switch on this page.

**Footer.** One line: wordmark, Docs, GitHub, PyPI, licence, copyright. The docs site keeps its own column footer.

**Theme.** The document is dark while the page is mounted, so popovers match. The saved preference is never written and comes back on leaving (`useFixedTheme`). Before the first paint an inline script in `frontend/index.html` sets the same theme; its two colours must equal `--color-bg` in `tokens.css` (tested). A light section sets `data-theme="light"` with its own `color` and `background`.

**Links inside the page** scroll and move focus without changing `location.hash` (`inPage.js`): the app uses hash routes. `/#quickstart` is the one exception as an address: opened directly or in a new tab it is the landing page at that section (`routes.jsx`, and the theme script in `index.html`).

**Search and link previews.** One title and one description, the same in `index.html` (page, Open Graph, Twitter) and in `PublicSite.jsx` (tested). The build takes the canonical link, `og:url`, `robots.txt` and the sitemaps from `VITE_SITE_URL` (`frontend/scripts/site-files.mjs`). `frontend/public/og-image.jpg` (1200×630, under 200 kB) is a capture of the built page's hero at 940 px wide: the headline on one line above the unchanged workbench, with the other hero text, the header and the moving background hidden. Make a new one, and its alt text, when the hero changes.

**Workbench.** It is the app's own `RunWorkbench` over recorded data, at its real size. Never scale it with CSS: it measures itself. Demos set its state through the `demo` prop and never click or focus. A visitor's click or key press stops the demo. Up to 420 px wide the page hides the duration bars and keeps the tab labels on one line inside the frame, because a frame is narrower than a phone.

**Loading.** The workbench and the recording are a separate lazy chunk with the height reserved. Tiles mount when they come near the screen.

**Motion.** Timers, loops and canvases stop off screen and in a hidden tab, and are removed on unmount. With reduced motion every section shows its final state, the scrub does not pin, and all controls still work.

**Copy and numbers.**
- Both refunds were asked for in one chat. No text may say or imply two customers.
- The evaluation numbers, scores and caveats come from `docs/eval/eval-2026-12-28-115636-anthropic.md` (`evaluation.js`, tested against the report); only the sentence below the list is from `eval-2026-12-28-122143-anthropic.md`. A new evaluation file means new numbers and a new date here. A check mark is for a full score only.
- The refund run is a recording of the API. Do not edit `refund-run.json`; record a new run instead.
- `SDK_INSTALL` is the short install line, with the `openai` extra. `SETUP_INSTALL` (quickstart step 1) also installs `openai` and `python-dotenv`, because `agent.py` imports them and the extra does not bring the library. A test keeps them in step.
- The quickstart's code is that of the docs quickstart and of the PyPI page (tested). Its span list shows only what an export of that code holds.
- `ingestEndpoint()` gives the host. No production host in the JSX.

## 4. Code colours

The quickstart's code uses `tokens.css` variables only: keywords in bold text colour, strings and numbers in the `--json-*` colours. The docs site's syntax themes are generated from the same file (`docs-site/src/code-themes.mjs`): keywords `--type-agent`, strings `--json-string`, comments `--color-muted`, numbers `--json-number`.

## 5. Checks before merging a change

1. `npm.cmd test`, `npm.cmd run lint`, `npm.cmd run build` in `frontend`.
2. The production build in a browser at 1440×900, 1440×789, 1366×680, 1280×800, 1024×768, 375×812 and 320×640, and once with reduced motion: no console error except the expected 401 from `/auth/me` when signed out, no sideways scroll, no cut text.
