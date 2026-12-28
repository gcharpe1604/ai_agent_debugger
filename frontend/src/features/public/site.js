import { docsUrl } from '../../app/routes.jsx'

// Facts and links used by the landing page.
export const REPO_URL = 'https://github.com/gcharpe1604/ai_agent_debugger'
export const PYPI_URL = 'https://pypi.org/project/ai-agent-debugger-sdk/'
// The SDK with what init() needs to trace the OpenAI library. The extra does not install that library.
export const SDK_INSTALL = 'pip install "ai-agent-debugger-sdk[openai]"'
// What agentSnippet imports: the SDK, the OpenAI library, and dotenv to read .env.
export const SETUP_INSTALL = `${SDK_INSTALL} openai python-dotenv`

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

// The last line is for agentSnippet's own OpenAI call; the SDK does not read it.
export const envSnippet = () => `AGENT_DEBUGGER_ENDPOINT=${ingestEndpoint()}
AGENT_DEBUGGER_API_KEY=adbg_sk_...
OPENAI_API_KEY=sk-...`

// The same code as the docs quickstart and the first example of sdk/python/README.md (tested).
export const agentSnippet = `from dotenv import load_dotenv
from openai import OpenAI
from ai_agent_debugger_sdk import init

load_dotenv()  # AGENT_DEBUGGER_ENDPOINT, AGENT_DEBUGGER_API_KEY, OPENAI_API_KEY
debugger = init("my-agent")

client = OpenAI()
with debugger.run("support-question"):
    answer = client.chat.completions.create(
        model="gpt-4.1-mini",
        messages=[{"role": "user", "content": "How long do refunds take?"}],
    )
    print(answer.choices[0].message.content)`
