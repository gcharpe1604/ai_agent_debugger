import { vi } from 'vitest'
import { createDurableAdapters } from '../data/durableRepository.js'

// A stand-in for the investigation API and the run it reads, for the adapter and the UI tests.
export const traceId = '1234567890abcdef1234567890abcdef'
export const ROOT = 'aaaaaaaaaaaaaaaa', TOOL = 'cccccccccccccccc'
export const START = '1792584000000000000'
// GET /api/v1/projects: a bare list with the signed-in user's one project.
const projects = [{ id: 'default', name: 'Durable traces' }]
const me = { id: '6f1c0d52-0000-4000-8000-000000000001', name: 'Ada Lovelace', email: 'ada@example.com', key_prefix: 'adbg_sk_AbCd' }
const run = { trace_id: traceId, name: 'tool.run', missing_root: false, status: 'ERROR', service: 'tool_agent', execution_mode: 'controlled', start_time_unix_nano: START, end_time_unix_nano: '1792584000250000000', span_count: 2, error_span_count: 1, root_span_id: ROOT, conflicted: false, recorded_recovered_retry: false, first_error: null }
function version(overrides) {
  return {
    trace_id: traceId, span_id: ROOT, parent_span_id: null, name: 'tool.run', operation_type: 'run', service: 'tool_agent', execution_mode: 'controlled',
    status: { code: 'OK', description: '' }, error_type: null, start_time_unix_nano: START, end_time_unix_nano: '1792584000250000000',
    attempt: null, retry_of_span_id: null, model: null, provider: null, input_tokens: null, output_tokens: null, total_tokens: null, cost: null,
    input_state: 'unavailable', output_state: 'unavailable', error_state: 'unavailable', attributes: {}, events: [], links: [],
    content_hash: 'h-' + (overrides.span_id || ROOT), received_at_unix_nano: '1792584001000000000', ...overrides,
  }
}
const tool = version({ span_id: TOOL, parent_span_id: ROOT, name: 'LocalTools.invoke', operation_type: 'tool', status: { code: 'ERROR', description: 'bad quantity' }, error_type: 'ToolError', start_time_unix_nano: '1792584000010000000', end_time_unix_nano: '1792584000090000000' })
const traceBody = {
  run,
  tree: { top_level: [ROOT], warnings: [], nodes: [
    { span_id: ROOT, parent_span_id: null, recorded_parent_span_id: null, depth: 0, children: [TOOL], flags: [], versions: ['h-' + ROOT] },
    { span_id: TOOL, parent_span_id: ROOT, recorded_parent_span_id: ROOT, depth: 1, children: [], flags: [], versions: ['h-' + TOOL] },
  ] },
  spans: [version({}), tool],
}
export const scripted = { kind: 'scripted', name: 'stub-scripted', model_id: 'scripted-1', region: null }
export const bedrock = { kind: 'bedrock', name: 'bedrock', model_id: 'us.example.model-v1:0', region: 'us-east-1' }
export const ID = '7f000000-0000-4000-8000-000000000001'
export const CITED = '{"tool":"reserve_inventory","arguments":{"quantity":0}}'
// An attempt of the single-call path (INVESTIGATOR_MODE=single): the analyzed value comes with each citation.
export function attempt(overrides = {}) {
  return {
    attempt_id: ID, project: 'default', trace_id: traceId, mode: 'direct', status: 'completed', outcome: 'findings',
    failure_code: null, failure_detail: '', provider: scripted, prompt_version: 'investigator-v2', snapshot_hash: 'ab'.repeat(32),
    candidate_count: 2,
    findings: [{
      candidate_index: 0, category: 'tool_failure', claim_type: 'observed_failure', suspicious_span_id: TOOL, priority: 'HIGH',
      explanation: 'reserve_inventory failed; it was called with quantity 0.', relations: [], limitations: [],
      evidence: [
        { span_id: TOOL, content_hash: null, field: 'status_code', key: null, event_index: null, quote: null, cited_value: 'ERROR' },
        { span_id: TOOL, content_hash: null, field: 'input_payload', key: null, event_index: null, quote: '"quantity":0', cited_value: CITED },
      ],
    }],
    rejected: [{ candidate_index: 1, code: 'unknown_span' }], adjustments: [], limitations: [], has_failure_findings: true,
    provider_calls: 1, input_tokens: null, output_tokens: null, latency_ms: 0, created_at: '1', started_at: '2', finished_at: '3',
    ...overrides,
  }
}
// The same finding as the tool loop returns it: span names from the server, the quote only, counters.
export function agentAttempt(overrides = {}) {
  const base = attempt()
  return {
    ...base, mode: 'bounded_read_only', provider: { ...scripted, name: 'stub-scripted-loop' }, prompt_version: 'agent-v6', model_id: 'scripted-1',
    turns: 3, tool_calls: 2, forced_submit: false, forced_reason: null, snapshot_hash: undefined, provider_calls: undefined,
    findings: [{
      ...base.findings[0], suspicious_span_name: 'LocalTools.invoke',
      evidence: [
        { span_id: TOOL, content_hash: null, field: 'status_code', key: null, event_index: null, quote: null, span_name: 'LocalTools.invoke' },
        { span_id: TOOL, content_hash: null, field: 'input_payload', key: null, event_index: null, quote: '"quantity":0', span_name: 'LocalTools.invoke' },
      ],
    }],
    ...overrides,
  }
}
export const abstained = overrides => agentAttempt({ outcome: 'insufficient_evidence', findings: [], rejected: [], candidate_count: 0, limitations: ["No model was called: INVESTIGATOR_PROVIDER is 'scripted'."], has_failure_findings: false, ...overrides })
export const failedAttempt = (code, detail = '') => agentAttempt({ status: 'failed', outcome: null, failure_code: code, failure_detail: detail, findings: [], rejected: [] })
export const STEPS = [
  { step_no: 1, kind: 'model_turn', tool: null, args: null, stop_reason: 'tool_use', result_chars: null, is_error: false, latency_ms: 412 },
  { step_no: 2, kind: 'tool_call', tool: 'list_spans', args: { operation_type: null, status: 'ERROR', name_contains: null, cursor: null }, stop_reason: null, result_chars: 318, is_error: false, latency_ms: 0 },
  { step_no: 3, kind: 'model_turn', tool: null, args: null, stop_reason: 'tool_use', result_chars: null, is_error: false, latency_ms: 390 },
  { step_no: 4, kind: 'tool_call', tool: 'get_span', args: { span_id: TOOL, fields: ['status', 'input', 'output', 'error'], offset: null }, stop_reason: null, result_chars: 1240, is_error: false, latency_ms: 2 },
  { step_no: 5, kind: 'tool_call', tool: 'get_span', args: { span_id: 'ffffffffffffffff', fields: ['status'], offset: null }, stop_reason: null, result_chars: 96, is_error: true, latency_ms: 1 },
  { step_no: 6, kind: 'model_turn', tool: null, args: null, stop_reason: 'tool_use', result_chars: null, is_error: false, latency_ms: 655 },
  { step_no: 7, kind: 'tool_call', tool: 'submit_findings', args: null, stop_reason: null, result_chars: null, is_error: false, latency_ms: 0 },
]
export const ok = (body, status = 200) => ({ ok: true, status, json: async () => body })
export const fail = (status, detail = 'server text that must not be shown sk-secret') => ({ ok: false, status, json: async () => ({ detail }) })
export const refused = (reason, limit) => fail(429, { reason, message: 'server text that must not be shown sk-secret', ...(limit === undefined ? {} : { limit }) })
export const INV = `/api/v1/projects/default/runs/${traceId}/investigations`
export const BY_ID = `/api/v1/investigations/${ID}`

// A stand-in backend. POST answers 202 with the attempt id; each GET by id answers the next entry of
// `polls`, then `result`, which from then on is also the latest attempt. `span` adds to the stored TOOL span.
export function fetcher({ latest = fail(404), post = ok({ attempt_id: ID }, 202), result = attempt(), polls = [], provider = ok(scripted), steps = ok({ attempt_id: ID, steps: STEPS }), finishedAnyway = null, span = {} } = {}) {
  const state = { latest, polls: [...polls] }
  return vi.fn(async (url, init = {}) => {
    if (url === '/api/v1/auth/me') return ok(me)
    if (url === '/api/v1/projects') return ok(projects)
    if (url === '/api/v1/projects/default/investigator') return provider
    if (url === INV && init.method === 'POST') {
      if (!post.ok && finishedAnyway) state.latest = ok(finishedAnyway)  // the server created it after the proxy gave up
      return post
    }
    if (url === BY_ID) {
      const next = state.polls.shift()
      if (next) return next.status && typeof next.json === 'function' ? next : ok(next)
      const body = typeof result === 'function' ? result() : result
      state.latest = ok(body)
      return ok(body)
    }
    if (url === BY_ID + '/steps') return typeof steps === 'function' ? steps() : steps
    if (url === INV + '/latest') return state.latest
    if (url.endsWith('/runs/' + traceId)) return ok(traceBody)
    if (url.endsWith(`/runs/${traceId}/spans/${TOOL}`)) return ok({ run, span_id: TOOL, parent_span_id: ROOT, recorded_parent_span_id: ROOT, flags: [], versions: [{ ...tool, input_payload: CITED, input_state: 'captured', ...span }], retry_of: null, retries: [] })
    if (url.endsWith(`/runs/${traceId}/spans/${ROOT}`)) return ok({ run, span_id: ROOT, parent_span_id: null, recorded_parent_span_id: null, flags: [], versions: [version({})], retry_of: null, retries: [] })
    if (url.includes('/default/runs?')) return ok({ project: 'default', runs: [run], next_cursor: null })
    throw new Error('unexpected read: ' + url)
  })
}
export async function connected(fetch) {
  const adapters = createDurableAdapters(fetch)
  await adapters.projectAdapter.listProjects()
  return adapters
}
export const count = (fetch, url, method) => fetch.mock.calls.filter(([called, init]) => called === url && (!method || init?.method === method)).length
export const args = { projectId: 'default', runId: traceId }
export const wait = ms => new Promise(resolve => setTimeout(resolve, ms))
