import { docsUrl } from '../../app/routes.jsx'

// Facts and links used by the landing page.
export const REPO_URL = 'https://github.com/gcharpe1604/ai_agent_debugger'
export const PYPI_URL = 'https://pypi.org/project/ai-agent-debugger-sdk/'
export const SDK_INSTALL = 'pip install ai-agent-debugger-sdk'
// What agentSnippet imports: the SDK, and dotenv to read .env.
export const SETUP_INSTALL = `${SDK_INSTALL} python-dotenv`

// Docs-site pages linked from the landing page. Every path must be in
// DOCS_PAGES (docsPages.js); `npm run build` checks it.
export const DOCS = {
  home: docsUrl(),
}

// The ingest endpoint of the site the reader is on (production, a self-hosted VM or
// localhost), so copied snippets point at a real server. Production is the fallback
// when there is no page origin (tests, prerendering).
export function ingestEndpoint() {
  const origin = typeof window !== 'undefined' && /^https?:/.test(window.location.origin) ? window.location.origin : 'https://ai-agent-debugger.duckdns.org'
  return `${origin}/api/v1/traces`
}

export const envSnippet = () => `AGENT_DEBUGGER_ENDPOINT=${ingestEndpoint()}
AGENT_DEBUGGER_API_KEY=adbg_sk_...`

export const agentSnippet = `from dotenv import load_dotenv
from ai_agent_debugger_sdk import TraceSession

load_dotenv()

class Tools:
    def search(self, query):
        return {"hits": 3}

with TraceSession("my-agent") as tracing:
    tools = tracing.instrument(
        Tools(),
        {"search": ("tool", "Tools.search")},
        payloads={
            "search": (
                lambda query: {"query": query},
                lambda result: result,
            ),
        },
    )
    with tracing.operation("agent", "MyAgent.run"):
        tools.search("refund policy")`
