// Investigation API, mapped onto the evidence UI's view model:
//   POST /api/v1/projects/default/runs/{id}/investigations         202 { attempt_id }
//   GET  /api/v1/projects/default/runs/{id}/investigations/latest  the newest attempt
//   GET  /api/v1/investigations/{attempt_id}                       one attempt (polled)
//   GET  /api/v1/investigations/{attempt_id}/steps                 what the loop did
// Read failures are thrown; nothing here substitutes fixture data. Every call sends
// the session cookie; a 401 calls onUnauthorized and throws kind 'expired', like the
// durable read adapter. Server error text is never shown: only messages chosen here
// from the status, the failure code or the 429 reason.
import { claimLabel, fieldLabel } from '../features/evidence/investigationLabels.js'

const BASE = '/api/v1/projects'
const ATTEMPTS = '/api/v1/investigations'
const STATES = { pending: 'Pending', running: 'Running', completed: 'Completed', failed: 'Failed' }
const PRIORITY = { HIGH: 'High', MEDIUM: 'Medium', LOW: 'Low' }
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
const SNAPSHOT_LIMITATION = 'Grounding checked that every cited span, field and quote exists in the analyzed snapshot. It does not prove the explanation or a cause.'
const LEDGER_LIMITATION = 'Grounding checked that every cited span, field and quote is in what the investigation read from this trace. It does not prove the explanation or a cause.'
// The scripted provider abstains with this limitation. It describes the provider, not the trace, so it is shown apart.
const SCRIPTED_NOTE = "No model was called: INVESTIGATOR_PROVIDER is 'scripted'."
const QUOTE_ONLY = 'Only the quoted text is returned. Open the span to read the full value.'
const NO_QUOTE = 'This citation has no quoted text: it points at a recorded field of the span. Open the span to read it.'

const sentence = text => text.charAt(0).toUpperCase() + text.slice(1).replaceAll('_', ' ')
const PROVIDERS = { bedrock: 'Bedrock', anthropic: 'Anthropic' }

export function providerLabel(provider) {
  if (!provider) return 'Unknown provider'
  if (provider.kind === 'scripted') return 'Scripted stub · no model called'
  return [PROVIDERS[provider.kind] || provider.name, provider.model_id, provider.region].filter(Boolean).join(' · ')
}
const providerView = provider => ({ kind: provider.kind, label: providerLabel(provider) })

// What limits a finished attempt, one text per entry.
function limitationList(attempt) {
  if (attempt.status !== 'completed') return []
  const given = attempt.limitations.filter(text => text !== SCRIPTED_NOTE)
  return !given.length && attempt.outcome === 'no_issue_found' ? ['This does not establish that the run is correct.'] : given
}

// What the tool loop spent; null for an attempt without one.
function effortView(attempt) {
  if (attempt.mode !== 'bounded_read_only') return null
  const counts = [attempt.input_tokens, attempt.output_tokens, attempt.cache_read_tokens, attempt.cache_write_tokens]
  return {
    turns: attempt.turns ?? 0, toolCalls: attempt.tool_calls ?? 0,
    tokens: counts.reduce((total, count) => total + (count || 0), 0),
    forcedReason: attempt.forced_submit ? attempt.forced_reason || 'unknown' : null,
  }
}
// Unix ns string -> ms, or null.
const millis = ns => /^\d{1,20}$/.test(ns ?? '') ? Number(BigInt(ns) / 1000000n) : null

// What the trace records in a field cited without a quote, or undefined. Not for payloads: the trace
// read has no payload text. A span with several versions has no one value unless the citation names one.
function recordedValue(evidence, versions) {
  const stored = (versions?.get(evidence.span_id) || []).filter(item => !evidence.content_hash || item.content_hash === evidence.content_hash)
  if (stored.length !== 1) return undefined
  const [span] = stored
  const value = {
    status_code: () => span.status?.code, status_description: () => span.status?.description, error_type: () => span.error_type,
    span_name: () => span.name, attempt: () => span.attempt, retry_of_span_id: () => span.retry_of_span_id,
    attribute: () => span.attributes?.[evidence.key], event: () => span.events?.[evidence.event_index]?.name,
  }[evidence.field]?.()
  return value == null || value === '' ? undefined : String(value)
}

function citationView(evidence, index, { spanNames, versions }, findingId) {
  // The single-call path returns the analyzed value; the agent path returns the quote only.
  const value = typeof evidence.cited_value === 'string' ? evidence.cited_value : evidence.quote
  const quote = evidence.quote ?? evidence.cited_value
  const start = typeof value === 'string' && quote != null ? value.indexOf(quote) : -1
  const detail = evidence.key ? ` · ${evidence.key}` : evidence.event_index != null ? ` · ${evidence.event_index}` : ''
  return {
    id: `${findingId}-e${index + 1}`, label: `${fieldLabel(evidence.field)}${detail}`,
    title: evidence.span_name || spanNames.get(evidence.span_id) || `Span ${evidence.span_id}`, kind: 'Span', field: evidence.field + detail,
    // What the trace inspector needs to show the cited place.
    recordedField: evidence.field, key: evidence.key ?? undefined, eventIndex: evidence.event_index ?? undefined, text: typeof quote === 'string' ? quote : undefined,
    value: typeof quote === 'string' ? quote : recordedValue(evidence, versions),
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

function attemptView(attempt, trace) {
  const { spanNames } = trace
  const agent = attempt.mode === 'bounded_read_only'
  // What the evidence was checked against: the snapshot of a single call, or this attempt's own reads.
  const snapshotId = attempt.snapshot_hash ? attempt.snapshot_hash.slice(0, 12) : agent ? attempt.attempt_id.slice(0, 8) : 'not built'
  const provider = providerView(attempt.provider)
  const codes = [...new Set(attempt.rejected.map(entry => entry.code))]
  const fallback = agent ? LEDGER_LIMITATION : SNAPSHOT_LIMITATION
  const limits = limitationList(attempt)
  const view = {
    id: attempt.attempt_id, label: `Latest attempt · ${provider.label}`, state: STATES[attempt.status] || 'Unknown', provider, snapshotId,
    outcome: attempt.outcome, effort: effortView(attempt), hasSteps: agent, latencyMs: attempt.latency_ms ?? null, finishedAt: attempt.finished_at, createdMs: millis(attempt.created_at),
    rejected: attempt.rejected.map(entry => ({ claim: entry.candidate_index + 1, code: entry.code })), adjusted: (attempt.adjustments || []).map(entry => ({ claim: entry.candidate_index + 1, code: entry.code })),
    groundingNote: fallback, limitationList: limits,
    referenceState: attempt.status === 'completed' ? `Grounded: ${attempt.findings.length} kept, ${attempt.rejected.length} rejected${codes.length ? ` (${codes.join(', ')})` : ''}` : 'Not grounded',
    limitations: limits.join(' ') || (attempt.outcome === 'findings' ? fallback : ''), providerNote: provider.kind === 'scripted' ? SCRIPTED_NOTE : null,
    findings: [], sources: {},
  }
  if (attempt.status === 'failed') {
    view.failureCode = attempt.failure_code
    view.error = `${(FAILURES[attempt.failure_code] || FAILURES.internal_error)(attempt.failure_detail)} Trace data remains available.`
  }
  view.findings = attempt.findings.map((finding, index) => {
    const id = `F-${String(index + 1).padStart(2, '0')}`
    const citations = finding.evidence.map((evidence, j) => citationView(evidence, j, trace, id))
    finding.evidence.forEach((evidence, j) => { view.sources[citations[j].id] = sourceView(evidence, snapshotId) })
    const suspect = finding.suspicious_span_id ? finding.suspicious_span_name || spanNames.get(finding.suspicious_span_id) || finding.suspicious_span_id : 'No single span'
    return {
      id, title: `${claimLabel(finding.claim_type)} · ${suspect}`, claimType: finding.claim_type, spanId: finding.suspicious_span_id || null, spanName: suspect, category: sentence(finding.category),
      priority: PRIORITY[finding.priority] || finding.priority, explanation: finding.explanation,
      limitation: finding.limitations.join(' ') || fallback, limitations: finding.limitations, citations,
      relations: (finding.relations || []).map(item => ({ kind: item.kind, from: item.from_span_id, to: item.to_span_id })),
    }
  })
  return view
}

const stepView = step => ({ no: step.step_no, kind: step.kind, tool: step.tool, args: step.args, isError: !!step.is_error })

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
    const { run, ...trace } = await readRun(runId, signal)
    const view = attempt ? attemptView(attempt, trace) : null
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
