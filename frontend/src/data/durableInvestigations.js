// Investigation API, mapped onto the evidence UI's view model:
//   POST /api/v1/projects/default/runs/{id}/investigations         202 { attempt_id }
//   GET  /api/v1/projects/default/runs/{id}/investigations/latest  the newest attempt
//   GET  /api/v1/investigations/{attempt_id}                       one attempt (polled)
//   GET  /api/v1/investigations/{attempt_id}/steps                 what the loop did
// Read failures are thrown; nothing here substitutes fixture data. Every call sends
// the session cookie; a 401 calls onUnauthorized and throws kind 'expired', like the
// durable read adapter. Server error text is never shown: only messages chosen here
// from the status, the failure code or the 429 reason.

const BASE = '/api/v1/projects'
const ATTEMPTS = '/api/v1/investigations'
const STATES = { pending: 'Pending', running: 'Running', completed: 'Completed', failed: 'Failed' }
const PRIORITY = { HIGH: 'High', MEDIUM: 'Medium', LOW: 'Low' }
const CLAIMS = { observed_failure: 'Observed failure', suspected_origin: 'Suspected origin', recovered_failure: 'Recovered failure', inconsistency: 'Inconsistency', completeness: 'Completeness' }
const FIELDS = { status_code: 'Status', status_description: 'Status description', error_type: 'Error type', span_name: 'Span name', attempt: 'Attempt', retry_of_span_id: 'Retry of', attribute: 'Attribute', event: 'Event', input_payload: 'Input', output_payload: 'Output', error_payload: 'Error payload' }
const PROVIDER_ERRORS = { timeout: 'it timed out', rate_limited: 'it is rate limited', unavailable: 'it is unavailable', auth: 'its credentials were refused', bad_response: 'it returned an unusable answer' }
// A failed attempt, in plain words. The code and kind come from the server; the sentences are ours.
const FAILURES = {
  provider_error: detail => `The model provider failed: ${PROVIDER_ERRORS[detail] || 'unknown error'}. No findings were stored.`,
  provider_refused: () => 'The model declined to answer. No findings were stored.',
  context_exceeded: () => 'The investigation read more than the model can hold at once. No findings were stored.',
  invalid_output: () => 'The model answer did not match the findings format. No findings were stored.',
  input_too_large: () => 'The trace is too large to investigate. Nothing was sent to the model.',
  trace_not_found: () => 'The trace was not found in durable storage.',
  internal_error: () => 'The investigator failed unexpectedly. No findings were stored.',
  interrupted: () => 'Stopped because the server restarted — run it again.',
}
// A refused request (429), by its reason.
const REFUSALS = {
  busy: () => 'Another investigation is already running on the server. Wait for it to finish, then select Investigate again.',
  user_daily_limit: limit => `You have used all ${limit ?? 'of your'} investigations for the last 24 hours. Try again later.`,
  global_daily_limit: () => 'The service has reached its investigation limit for the last 24 hours. Try again later.',
}
const FORCED = { turns: 'turn budget reached', tool_calls: 'tool call budget reached', wall_clock: 'time budget reached', input_tokens: 'input budget reached', end_turn: 'the model stopped without submitting', max_tokens: 'the model answer was cut off', malformed: 'the model answer was malformed' }
const SNAPSHOT_LIMITATION = 'Grounding checked that every cited span, field and quote exists in the analyzed snapshot. It does not prove the explanation or a cause.'
const LEDGER_LIMITATION = 'Grounding checked that every cited span, field and quote is in what the investigation read from this trace. It does not prove the explanation or a cause.'
// The scripted provider abstains with this limitation. It describes the provider, not the trace, so it is shown apart.
const SCRIPTED_NOTE = "No model was called: INVESTIGATOR_PROVIDER is 'scripted'."
const QUOTE_ONLY = 'Only the quoted text is returned. Open the span to read the full value.'
const NO_QUOTE = 'This citation has no quoted text: it points at a recorded field of the span. Open the span to read it.'

const sentence = text => text.charAt(0).toUpperCase() + text.slice(1).replaceAll('_', ' ')
const plural = (count, word) => `${count} ${word}${count === 1 ? '' : 's'}`

export function providerLabel(provider) {
  if (!provider) return 'Unknown provider'
  if (provider.kind === 'scripted') return 'Scripted stub · no model called'
  const name = provider.kind === 'bedrock' ? 'Bedrock' : provider.name
  return [name, provider.model_id, provider.region].filter(Boolean).join(' · ')
}
const providerView = provider => ({ kind: provider.kind, label: providerLabel(provider) })

// What limits a finished attempt, as one text ('' when there is nothing to say).
function limitationsText(attempt, grounded) {
  if (attempt.status !== 'completed') return ''
  const given = attempt.limitations.filter(text => text !== SCRIPTED_NOTE).join(' ')
  if (given) return given
  if (attempt.outcome === 'findings') return grounded
  return attempt.outcome === 'no_issue_found' ? 'This does not establish that the run is correct.' : ''
}

// "3 turns · 2 tool calls · forced submit: no"; null for an attempt without a tool loop.
export function countersLabel(attempt) {
  if (attempt.mode !== 'bounded_read_only') return null
  const forced = attempt.forced_submit ? `yes${FORCED[attempt.forced_reason] ? ` (${FORCED[attempt.forced_reason]})` : ''}` : 'no'
  return `${plural(attempt.turns ?? 0, 'turn')} · ${plural(attempt.tool_calls ?? 0, 'tool call')} · forced submit: ${forced}`
}

function citationView(evidence, index, spanNames, findingId) {
  // The single-call path returns the analyzed value; the agent path returns the quote only.
  const value = typeof evidence.cited_value === 'string' ? evidence.cited_value : evidence.quote
  const quote = evidence.quote ?? evidence.cited_value
  const start = typeof value === 'string' && quote != null ? value.indexOf(quote) : -1
  const detail = evidence.key ? ` · ${evidence.key}` : evidence.event_index != null ? ` · ${evidence.event_index}` : ''
  return {
    id: `${findingId}-e${index + 1}`, label: `${FIELDS[evidence.field] || evidence.field}${detail}`,
    title: evidence.span_name || spanNames.get(evidence.span_id) || `Span ${evidence.span_id}`, kind: 'Span', field: evidence.field + detail,
    spanId: evidence.span_id, contentHash: evidence.content_hash ?? undefined,
    ...(start >= 0 ? { quote, range: { start, end: start + quote.length } } : {}),
  }
}
function sourceView(evidence, snapshotId) {
  if (typeof evidence.cited_value === 'string') {
    const shown = evidence.quote ?? evidence.cited_value
    return { snapshotId, state: 'captured', value: evidence.cited_value, citedValue: shown, displayValue: shown }
  }
  if (!Object.hasOwn(evidence, 'cited_value')) {  // agent path
    if (typeof evidence.quote === 'string') return { snapshotId, state: 'captured', value: evidence.quote, citedValue: evidence.quote, displayValue: evidence.quote, reason: QUOTE_ONLY }
    return { state: 'unavailable', snapshotId, reason: NO_QUOTE }
  }
  return { state: 'unavailable', snapshotId, reason: 'The cited value is not in the analyzed snapshot.' }
}

function attemptView(attempt, spanNames) {
  const agent = attempt.mode === 'bounded_read_only'
  // What the evidence was checked against: the snapshot of a single call, or this attempt's own reads.
  const snapshotId = attempt.snapshot_hash ? attempt.snapshot_hash.slice(0, 12) : agent ? attempt.attempt_id.slice(0, 8) : 'not built'
  const provider = providerView(attempt.provider)
  const codes = [...new Set(attempt.rejected.map(entry => entry.code))]
  const fallback = agent ? LEDGER_LIMITATION : SNAPSHOT_LIMITATION
  const view = {
    id: attempt.attempt_id, label: `Latest attempt · ${provider.label}`, state: STATES[attempt.status] || 'Unknown', provider, snapshotId,
    outcome: attempt.outcome, counters: countersLabel(attempt), hasSteps: agent,
    referenceState: attempt.status === 'completed' ? `Grounded: ${attempt.findings.length} kept, ${attempt.rejected.length} rejected${codes.length ? ` (${codes.join(', ')})` : ''}` : 'Not grounded',
    limitations: limitationsText(attempt, fallback), providerNote: provider.kind === 'scripted' ? SCRIPTED_NOTE : null,
    findings: [], sources: {},
  }
  if (attempt.status === 'failed') {
    view.failureCode = attempt.failure_code
    view.error = `${(FAILURES[attempt.failure_code] || FAILURES.internal_error)(attempt.failure_detail)} Trace data remains available.`
  }
  view.findings = attempt.findings.map((finding, index) => {
    const id = `F-${String(index + 1).padStart(2, '0')}`
    const citations = finding.evidence.map((evidence, j) => citationView(evidence, j, spanNames, id))
    finding.evidence.forEach((evidence, j) => { view.sources[citations[j].id] = sourceView(evidence, snapshotId) })
    const suspect = finding.suspicious_span_id ? finding.suspicious_span_name || spanNames.get(finding.suspicious_span_id) || finding.suspicious_span_id : 'No single span'
    return {
      id, title: `${CLAIMS[finding.claim_type] || sentence(finding.claim_type)} · ${suspect}`, category: sentence(finding.category),
      priority: PRIORITY[finding.priority] || finding.priority, explanation: finding.explanation,
      limitation: finding.limitations.join(' ') || fallback, citations,
    }
  })
  return view
}

// One argument as the model sent it, short enough for a row: lists joined, long text cut.
function argText(value) {
  const text = Array.isArray(value) ? value.join(',') : typeof value === 'object' ? JSON.stringify(value) : String(value)
  return text.length > 40 ? `${text.slice(0, 39)}…` : text
}
// The span comes first: the server stores arguments as jsonb, which does not keep the model's key order.
export function shortArgs(args) {
  if (!args) return ''
  const entries = Object.entries(args).filter(([, value]) => value != null)
  entries.sort(([a], [b]) => (b === 'span_id') - (a === 'span_id'))
  return entries.map(([key, value]) => `${key}=${argText(value)}`).join(' ')
}
export function sizeLabel(chars) {
  if (!Number.isFinite(chars)) return null
  return chars < 1000 ? `${chars} chars` : `${(chars / 1000).toFixed(1)}k chars`
}
function stepView(step) {
  const model = step.kind === 'model_turn'
  return {
    no: step.step_no, kind: step.kind, title: model ? 'Model turn' : step.tool, tool: model ? null : step.tool,
    detail: model ? (step.stop_reason ? `stop reason: ${step.stop_reason}` : '') : shortArgs(step.args),
    fullArgs: !model && step.args ? JSON.stringify(step.args) : null,
    size: sizeLabel(step.result_chars), isError: !!step.is_error, latencyMs: step.latency_ms,
  }
}

export function createDurableInvestigations(fetcher, { readRun, project, onUnauthorized }) {
  const attempts = new Map()  // attempt id -> view, for readSource
  async function get(url, init, signal) {
    const response = await fetcher(url, { signal, cache: 'no-store', credentials: 'same-origin', headers: { Accept: 'application/json' }, ...init })
    if (response.status === 401) {
      onUnauthorized?.()
      throw Object.assign(new Error('Your session has ended. Sign in again.'), { kind: 'expired', status: 401 })
    }
    return response
  }
  const call = (path, init, signal) => get(`${BASE}/${project}${path}`, init, signal)
  async function configured(signal) {
    const response = await call('/investigator', {}, signal)
    return response.ok ? providerView(await response.json()) : { kind: 'unknown', label: 'Not configured on the server' }
  }
  async function result(runId, attempt, signal) {
    const { run, spanNames } = await readRun(runId, signal)
    const view = attempt ? attemptView(attempt, spanNames) : null
    if (view) attempts.set(view.id, view)
    return { run, state: view ? view.state : 'Not requested', attempts: view ? [view] : [], provider: view ? view.provider : await configured(signal) }
  }
  // Why a POST was refused or failed, without any server text.
  async function refusal(response) {
    if (response.status === 404) return { message: 'Investigation could not start: this trace is not in durable storage.' }
    if (response.status !== 429) return { message: 'Investigation could not start: the trace store or the investigator provider is unavailable or not configured.' }
    const detail = (await response.json().catch(() => null))?.detail
    const reason = Object.hasOwn(REFUSALS, detail?.reason) ? detail.reason : 'busy'
    return { reason, message: REFUSALS[reason](Number.isInteger(detail?.limit) ? detail.limit : null) }
  }
  return {
    async readInvestigation({ runId, signal }) {
      const response = await call(`/runs/${encodeURIComponent(runId)}/investigations/latest`, {}, signal)
      if (response.status === 404) return result(runId, null, signal)
      if (!response.ok) throw new Error('Investigation read failed. Check the backend on 127.0.0.1:8008 and retry.')
      return result(runId, await response.json(), signal)
    },
    // Starts an attempt. The server answers before it has run: poll readAttempt for the result.
    async requestInvestigation({ runId, signal }) {
      const response = await call(`/runs/${encodeURIComponent(runId)}/investigations`, { method: 'POST' }, signal)
      if (!response.ok) {
        const { message, reason } = await refusal(response)
        throw Object.assign(new Error(message), { status: response.status, reason })
      }
      const body = await response.json()
      return { attemptId: body.attempt_id }
    },
    // One poll: where the attempt stands. `done` once it is completed or failed.
    async readAttempt({ attemptId, signal }) {
      const response = await get(`${ATTEMPTS}/${encodeURIComponent(attemptId)}`, {}, signal)
      if (!response.ok) throw Object.assign(new Error('Investigation read failed.'), { status: response.status })
      const body = await response.json()
      return { attemptId: body.attempt_id, state: STATES[body.status] || 'Unknown', done: body.status === 'completed' || body.status === 'failed' }
    },
    async readSteps({ attemptId, signal }) {
      const response = await get(`${ATTEMPTS}/${encodeURIComponent(attemptId)}/steps`, {}, signal)
      if (!response.ok) throw Object.assign(new Error('The step list could not be read. Retry.'), { status: response.status })
      return (await response.json()).steps.map(stepView)
    },
    async readSource({ runId, attemptId, citationId, signal }) {
      let attempt = attempts.get(attemptId)
      if (!attempt) { await this.readInvestigation({ runId, signal }); attempt = attempts.get(attemptId) }
      const source = attempt?.sources[citationId]
      if (!source) throw new Error('Analyzed evidence unavailable: only the latest attempt is shown.')
      return source
    },
  }
}
