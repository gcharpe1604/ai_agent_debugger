// Durable ingest (protocol "1"): FastAPI -> Kafka -> trace-writer -> ClickHouse.
// Same origin as this page: Caddy (and the Vite dev proxy) route /api to the backend,
// so a deployed app shows its own public address, not a loopback one.
export function durableEndpoint() {
  const origin = typeof window === 'undefined' ? 'https://ai-agent-debugger.duckdns.org' : window.location.origin
  return `${origin}/api/v1/traces`
}
