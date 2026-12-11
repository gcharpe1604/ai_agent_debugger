import { describe, it, expect, vi } from 'vitest'
import { fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from '../app/App.jsx'
import { createApiAdapters } from './apiRepository.js'
import { createDurableAdapters } from './durableRepository.js'
import { countersLabel, createDurableInvestigations, shortArgs, sizeLabel } from './durableInvestigations.js'
import InvestigationControl from '../features/evidence/InvestigationControl.jsx'
import { resolveCitation } from '../features/evidence/evidenceState.js'

const traceId = '1234567890abcdef1234567890abcdef'
const ROOT = 'aaaaaaaaaaaaaaaa', TOOL = 'cccccccccccccccc'
const START = '1792584000000000000'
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
const scripted = { kind: 'scripted', name: 'stub-scripted', model_id: 'scripted-1', region: null }
const bedrock = { kind: 'bedrock', name: 'bedrock', model_id: 'us.example.model-v1:0', region: 'us-east-1' }
const ID = '7f000000-0000-4000-8000-000000000001'
const CITED = '{"tool":"reserve_inventory","arguments":{"quantity":0}}'
// An attempt of the single-call path (INVESTIGATOR_MODE=single): the analyzed value comes with each citation.
function attempt(overrides = {}) {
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
function agentAttempt(overrides = {}) {
  const base = attempt()
  return {
    ...base, mode: 'bounded_read_only', provider: { ...scripted, name: 'stub-scripted-loop' }, prompt_version: 'agent-v5', model_id: 'scripted-1',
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
const abstained = overrides => agentAttempt({ outcome: 'insufficient_evidence', findings: [], rejected: [], candidate_count: 0, limitations: ["No model was called: INVESTIGATOR_PROVIDER is 'scripted'."], has_failure_findings: false, ...overrides })
const failedAttempt = (code, detail = '') => agentAttempt({ status: 'failed', outcome: null, failure_code: code, failure_detail: detail, findings: [], rejected: [] })
const STEPS = [
  { step_no: 1, kind: 'model_turn', tool: null, args: null, stop_reason: 'tool_use', result_chars: null, is_error: false, latency_ms: 412 },
  { step_no: 2, kind: 'tool_call', tool: 'list_spans', args: { operation_type: null, status: 'ERROR', name_contains: null, cursor: null }, stop_reason: null, result_chars: 318, is_error: false, latency_ms: 0 },
  { step_no: 3, kind: 'model_turn', tool: null, args: null, stop_reason: 'tool_use', result_chars: null, is_error: false, latency_ms: 390 },
  { step_no: 4, kind: 'tool_call', tool: 'get_span', args: { span_id: TOOL, fields: ['status', 'input', 'output', 'error'], offset: null }, stop_reason: null, result_chars: 1240, is_error: false, latency_ms: 2 },
  { step_no: 5, kind: 'tool_call', tool: 'get_span', args: { span_id: 'ffffffffffffffff', fields: ['status'], offset: null }, stop_reason: null, result_chars: 96, is_error: true, latency_ms: 1 },
  { step_no: 6, kind: 'model_turn', tool: null, args: null, stop_reason: 'tool_use', result_chars: null, is_error: false, latency_ms: 655 },
  { step_no: 7, kind: 'tool_call', tool: 'submit_findings', args: null, stop_reason: null, result_chars: null, is_error: false, latency_ms: 0 },
]
const ok = (body, status = 200) => ({ ok: true, status, json: async () => body })
const fail = (status, detail = 'server text that must not be shown sk-secret') => ({ ok: false, status, json: async () => ({ detail }) })
const refused = (reason, limit) => fail(429, { reason, message: 'server text that must not be shown sk-secret', ...(limit === undefined ? {} : { limit }) })
const INV = `/api/v1/projects/default/runs/${traceId}/investigations`
const BY_ID = `/api/v1/investigations/${ID}`

// A stand-in backend. POST answers 202 with the attempt id; each GET by id answers the next entry of
// `polls`, then `result`, which from then on is also the latest attempt.
function fetcher({ latest = fail(404), post = ok({ attempt_id: ID }, 202), result = attempt(), polls = [], provider = ok(scripted), steps = ok({ attempt_id: ID, steps: STEPS }), finishedAnyway = null } = {}) {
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
    if (url.includes('/default/runs?')) return ok({ project: 'default', runs: [run], next_cursor: null })
    throw new Error('unexpected read: ' + url)
  })
}
async function connected(fetch) {
  const adapters = createDurableAdapters(fetch)
  await adapters.projectAdapter.listProjects()
  return adapters
}
const count = (fetch, url, method) => fetch.mock.calls.filter(([called, init]) => called === url && (!method || init?.method === method)).length
const args = { projectId: 'default', runId: traceId }
const wait = ms => new Promise(resolve => setTimeout(resolve, ms))

describe('durable investigation adapter', () => {
  it('reports no attempt as not requested and names the configured provider', async () => {
    const { investigationRepository } = await connected(fetcher())
    const data = await investigationRepository.readInvestigation(args)
    expect(data.state).toBe('Not requested')
    expect(data.attempts).toEqual([])
    expect(data.provider).toEqual({ kind: 'scripted', label: 'Scripted stub · no model called' })
    expect(data.run).toMatchObject({ id: traceId, outcome: 'Failed' })
  })

  it('starts an attempt with POST and returns only its id', async () => {
    const fetch = fetcher()
    const { investigationRepository } = await connected(fetch)
    expect(await investigationRepository.requestInvestigation(args)).toEqual({ attemptId: ID })
    expect(fetch).toHaveBeenCalledWith(INV, expect.objectContaining({ method: 'POST' }))
    expect(count(fetch, BY_ID)).toBe(0)  // polling is the caller's job
  })

  it('polls one attempt by id and says when it is done', async () => {
    const fetch = fetcher({ polls: [agentAttempt({ status: 'pending' }), agentAttempt({ status: 'running' })], result: agentAttempt() })
    const { investigationRepository } = await connected(fetch)
    const reads = []
    for (let i = 0; i < 3; i += 1) reads.push(await investigationRepository.readAttempt({ ...args, attemptId: ID }))
    expect(reads).toEqual([{ attemptId: ID, state: 'Pending', done: false }, { attemptId: ID, state: 'Running', done: false }, { attemptId: ID, state: 'Completed', done: true }])
    const failed = await connected(fetcher({ result: failedAttempt('provider_refused') }))
    expect(await failed.investigationRepository.readAttempt({ ...args, attemptId: ID })).toEqual({ attemptId: ID, state: 'Failed', done: true })
    const gone = await connected(fetcher({ polls: [fail(404)] }))
    await expect(gone.investigationRepository.readAttempt({ ...args, attemptId: ID })).rejects.toMatchObject({ status: 404 })
  })

  it('maps a single-call attempt with its cited values, quotes and rejection codes', async () => {
    const { investigationRepository } = await connected(fetcher({ latest: ok(attempt()) }))
    const data = await investigationRepository.readInvestigation(args)
    const [latest] = data.attempts
    expect(data.state).toBe('Completed')
    expect(latest.provider.label).toBe('Scripted stub · no model called')
    expect(latest.referenceState).toBe('Grounded: 1 kept, 1 rejected (unknown_span)')
    expect([latest.counters, latest.hasSteps]).toEqual([null, false])
    const [finding] = latest.findings
    expect(finding).toMatchObject({ id: 'F-01', priority: 'High', category: 'Tool failure', title: 'Observed failure · LocalTools.invoke' })
    expect(finding.citations.map(citation => [citation.spanId, citation.field])).toEqual([[TOOL, 'status_code'], [TOOL, 'input_payload']])

    const source = await investigationRepository.readSource({ ...args, attemptId: latest.id, citationId: finding.citations[1].id })
    expect(source).toMatchObject({ snapshotId: latest.snapshotId, state: 'captured', value: CITED, displayValue: '"quantity":0' })
    expect(resolveCitation(finding.citations[1], source, latest.snapshotId)).toEqual({ available: true, resolved: true })
  })

  it('maps a tool-loop attempt: span names from the server, the quote only, counters', async () => {
    const repository = createDurableInvestigations(fetcher({ latest: ok(agentAttempt()) }), { project: 'default', readRun: async () => ({ run: { id: traceId }, spanNames: new Map([[TOOL, 'a name the trace read gave']]) }) })
    const [latest] = (await repository.readInvestigation(args)).attempts
    expect([latest.counters, latest.hasSteps, latest.snapshotId]).toEqual(['3 turns · 2 tool calls · forced submit: no', true, ID.slice(0, 8)])
    const [finding] = latest.findings
    expect(finding.title).toBe('Observed failure · LocalTools.invoke')
    expect(finding.citations.map(citation => citation.title)).toEqual(['LocalTools.invoke', 'LocalTools.invoke'])
    expect(finding.limitation).toMatch(/what the investigation read from this trace/)

    const quoted = await repository.readSource({ ...args, attemptId: latest.id, citationId: finding.citations[1].id })
    expect(quoted).toMatchObject({ state: 'captured', value: '"quantity":0', displayValue: '"quantity":0', reason: 'Only the quoted text is returned. Open the span to read the full value.' })
    expect(resolveCitation(finding.citations[1], quoted, latest.snapshotId)).toEqual({ available: true, resolved: true })
    const status = await repository.readSource({ ...args, attemptId: latest.id, citationId: finding.citations[0].id })
    expect(status).toMatchObject({ state: 'unavailable', reason: expect.stringMatching(/no quoted text/) })
    expect(resolveCitation(finding.citations[0], status, latest.snapshotId).available).toBe(false)  // no current value is substituted
  })

  it('names a Bedrock provider with model and region', async () => {
    const { investigationRepository } = await connected(fetcher({ latest: ok(attempt({ provider: bedrock })), provider: ok(bedrock) }))
    const data = await investigationRepository.readInvestigation(args)
    expect(data.attempts[0].provider.label).toBe('Bedrock · us.example.model-v1:0 · us-east-1')
    expect(data.provider.label).toBe('Bedrock · us.example.model-v1:0 · us-east-1')
  })

  it.each([
    ['provider_error', 'rate_limited', 'The model provider failed: it is rate limited. No findings were stored.'],
    ['provider_error', 'something-new', 'The model provider failed: unknown error. No findings were stored.'],
    ['provider_refused', '', 'The model declined to answer. No findings were stored.'],
    ['context_exceeded', '', 'The investigation read more than the model can hold at once. No findings were stored.'],
    ['invalid_output', 'no_submit_call', 'The model answer did not match the findings format. No findings were stored.'],
    ['input_too_large', 'spans=100001,max=100000', 'The trace is too large to investigate. Nothing was sent to the model.'],
    ['trace_not_found', '', 'The trace was not found in durable storage.'],
    ['internal_error', 'persist_failed', 'The investigator failed unexpectedly. No findings were stored.'],
    ['interrupted', '', 'Stopped because the server restarted — run it again.'],
    ['a_code_from_a_newer_server', '', 'The investigator failed unexpectedly. No findings were stored.'],
  ])('shows a failed attempt (%s %s) in plain words', async (code, detail, message) => {
    const { investigationRepository } = await connected(fetcher({ latest: ok(failedAttempt(code, detail)) }))
    const data = await investigationRepository.readInvestigation(args)
    expect(data.state).toBe('Failed')
    expect(data.attempts[0]).toMatchObject({ failureCode: code, error: `${message} Trace data remains available.` })
  })

  it('surfaces a failed request without server text', async () => {
    const { investigationRepository } = await connected(fetcher({ post: fail(503) }))
    const request = investigationRepository.requestInvestigation(args)
    await expect(request).rejects.toThrow('Investigation could not start: the trace store or the investigator provider is unavailable or not configured.')
    await expect(request).rejects.not.toThrow(/sk-secret/)
  })

  it('maps the step log to rows: tool, short arguments, result size, latency', async () => {
    const { investigationRepository } = await connected(fetcher())
    const steps = await investigationRepository.readSteps({ ...args, attemptId: ID })
    expect(steps.map(step => [step.no, step.title, step.detail, step.size, step.isError, step.latencyMs])).toEqual([
      [1, 'Model turn', 'stop reason: tool_use', null, false, 412],
      [2, 'list_spans', 'status=ERROR', '318 chars', false, 0],
      [3, 'Model turn', 'stop reason: tool_use', null, false, 390],
      [4, 'get_span', `span_id=${TOOL} fields=status,input,output,error`, '1.2k chars', false, 2],
      [5, 'get_span', 'span_id=ffffffffffffffff fields=status', '96 chars', true, 1],
      [6, 'Model turn', 'stop reason: tool_use', null, false, 655],
      [7, 'submit_findings', '', null, false, 0],
    ])
    expect(steps[3].fullArgs).toBe(JSON.stringify(STEPS[3].args))
    const broken = await connected(fetcher({ steps: fail(503) }))
    await expect(broken.investigationRepository.readSteps({ ...args, attemptId: ID })).rejects.toThrow('The step list could not be read. Retry.')
  })

  it('keeps step arguments short and sizes readable', () => {
    expect(shortArgs(null)).toBe('')
    expect(shortArgs({ text: 'x'.repeat(60), cursor: null })).toBe(`text=${'x'.repeat(39)}…`)
    expect(shortArgs({ offset: 0, nested: { a: 1 } })).toBe('offset=0 nested={"a":1}')
    expect(shortArgs({ fields: ['status'], offset: null, span_id: TOOL })).toBe(`span_id=${TOOL} fields=status`)  // as jsonb returns the keys
    expect([sizeLabel(0), sizeLabel(999), sizeLabel(1000), sizeLabel(12000), sizeLabel(null)]).toEqual(['0 chars', '999 chars', '1.0k chars', '12.0k chars', null])
  })

  it('writes the counters line, with the reason of a forced submit', () => {
    expect(countersLabel({ mode: 'bounded_read_only', turns: 1, tool_calls: 1, forced_submit: false })).toBe('1 turn · 1 tool call · forced submit: no')
    expect(countersLabel({ mode: 'bounded_read_only', turns: 12, tool_calls: 20, forced_submit: true, forced_reason: 'tool_calls' })).toBe('12 turns · 20 tool calls · forced submit: yes (tool call budget reached)')
    expect(countersLabel({ mode: 'bounded_read_only', turns: 0, tool_calls: 0, forced_submit: true, forced_reason: 'new_reason' })).toBe('0 turns · 0 tool calls · forced submit: yes')
    expect(countersLabel({ mode: 'direct' })).toBeNull()
  })
})

describe('durable investigation session', () => {
  it('sends the session cookie on every investigation call', async () => {
    const fetch = fetcher()
    const { investigationRepository } = await connected(fetch)
    await investigationRepository.readInvestigation(args)
    await investigationRepository.requestInvestigation(args)
    await investigationRepository.readAttempt({ ...args, attemptId: ID })
    await investigationRepository.readSteps({ ...args, attemptId: ID })
    const calls = fetch.mock.calls.filter(([url]) => url.includes('/investigat'))
    expect(calls.map(([url]) => url)).toEqual([INV + '/latest', '/api/v1/projects/default/investigator', INV, BY_ID, BY_ID + '/steps'])
    expect(calls.every(([, init]) => init.credentials === 'same-origin')).toBe(true)
  })

  it('treats 401 as an ended session on every call, not as a provider failure', async () => {
    const onUnauthorized = vi.fn()
    const adapters = createDurableAdapters(fetcher({ latest: fail(401), post: fail(401), polls: [fail(401)], steps: fail(401) }), { onUnauthorized })
    await adapters.projectAdapter.listProjects()
    const repository = adapters.investigationRepository
    await expect(repository.readInvestigation(args)).rejects.toMatchObject({ kind: 'expired' })
    await expect(repository.requestInvestigation(args)).rejects.toMatchObject({ kind: 'expired', status: 401 })
    await expect(repository.readAttempt({ ...args, attemptId: ID })).rejects.toMatchObject({ kind: 'expired' })
    await expect(repository.readSteps({ ...args, attemptId: ID })).rejects.toMatchObject({ kind: 'expired' })
    expect(onUnauthorized).toHaveBeenCalledTimes(4)
  })
})

describe('durable investigation request errors', () => {
  it.each([
    ['busy', undefined, 'Another investigation is already running on the server. Wait for it to finish, then select Investigate again.'],
    ['user_daily_limit', 20, 'You have used all 20 investigations for the last 24 hours. Try again later.'],
    ['global_daily_limit', 200, 'The service has reached its investigation limit for the last 24 hours. Try again later.'],
  ])('gives a refused request (429 %s) its own plain message', async (reason, limit, message) => {
    const { investigationRepository } = await connected(fetcher({ post: refused(reason, limit) }))
    const request = investigationRepository.requestInvestigation(args)
    await expect(request).rejects.toThrow(message)
    await expect(request).rejects.toMatchObject({ status: 429, reason })
    await expect(request).rejects.not.toThrow(/sk-secret/)
  })

  it('reads a 429 without a known reason as busy and never shows its text', async () => {
    for (const post of [fail(429), refused('made_up_reason'), { ok: false, status: 429, json: async () => { throw new Error('not json') } }]) {
      const { investigationRepository } = await connected(fetcher({ post }))
      await expect(investigationRepository.requestInvestigation(args)).rejects.toMatchObject({ status: 429, reason: 'busy', message: expect.stringMatching(/already running/) })
    }
    const { investigationRepository } = await connected(fetcher({ post: refused('user_daily_limit', 'twenty') }))
    await expect(investigationRepository.requestInvestigation(args)).rejects.toThrow('You have used all of your investigations for the last 24 hours. Try again later.')
  })
})

describe('durable investigation UI', () => {
  const open = () => window.history.replaceState(null, '', `/?source=durable#/projects/default/runs/${traceId}`)

  it('runs an investigation from a run, labels the provider and opens the grounded finding', async () => {
    const fetch = fetcher()
    open()
    const user = userEvent.setup()
    render(<App {...createApiAdapters(fetch, { source: 'durable' })}/>)
    expect(await screen.findByText('Provider: Scripted stub · no model called')).toBeTruthy()
    await user.click(screen.getByRole('button', { name: 'Investigate' }))
    const link = await screen.findByRole('link', { name: 'View 1 finding' })
    expect(count(fetch, INV, 'POST')).toBe(1)
    expect(count(fetch, BY_ID)).toBe(1)  // polled at once; it had already finished
    expect(screen.getByRole('button', { name: 'Investigate again' })).toBeTruthy()

    await user.click(link)
    expect(await screen.findByRole('heading', { name: 'Observed failure · LocalTools.invoke' })).toBeTruthy()
    expect(screen.getByText('reserve_inventory failed; it was called with quantity 0.')).toBeTruthy()
    const paneB = screen.getByRole('region', { name: 'Source B' })
    expect((await within(paneB).findAllByText('"quantity":0')).length).toBeGreaterThan(0)
    expect(paneB.querySelector('.evidence-passage mark').textContent).toBe('"quantity":0')
    expect(screen.getAllByText(/Scripted stub · no model called/).length).toBeGreaterThan(0)
  })

  it('shows a tool-loop finding with the quote as its evidence', async () => {
    open()
    const user = userEvent.setup()
    render(<App {...createApiAdapters(fetcher({ result: agentAttempt() }), { source: 'durable' })}/>)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    await user.click(await screen.findByRole('link', { name: 'View 1 finding' }))
    expect(await screen.findByRole('heading', { name: 'Observed failure · LocalTools.invoke' })).toBeTruthy()
    const paneB = screen.getByRole('region', { name: 'Source B' })
    expect((await within(paneB).findAllByText('"quantity":0')).length).toBeGreaterThan(0)
    expect(within(paneB).getByText('Only the quoted text is returned. Open the span to read the full value.')).toBeTruthy()
    expect(within(paneB).queryByText('Unresolved')).toBeNull()
    expect(await within(screen.getByRole('region', { name: 'Source A' })).findByText(/no quoted text/)).toBeTruthy()
  })

  it('after a proxy timeout still reads the latest attempt, so a finished one is shown', async () => {
    const fetch = fetcher({ post: fail(504), finishedAnyway: attempt() })
    open()
    const user = userEvent.setup()
    render(<App {...createApiAdapters(fetch, { source: 'durable' })}/>)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await screen.findByRole('alert')).textContent).toMatch(/could not start/)
    expect(await screen.findByRole('link', { name: 'View 1 finding' })).toBeTruthy()
  })

  it('does not re-read or poll after a 429: nothing new can exist', async () => {
    const fetch = fetcher({ post: refused('user_daily_limit', 20) })
    open()
    const user = userEvent.setup()
    render(<App {...createApiAdapters(fetch, { source: 'durable' })}/>)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await screen.findByRole('alert')).textContent).toBe('You have used all 20 investigations for the last 24 hours. Try again later.')
    const reads = count(fetch, INV + '/latest')
    await wait(50)
    expect([count(fetch, INV + '/latest'), count(fetch, BY_ID)]).toEqual([reads, 0])
    expect(screen.getByRole('button', { name: 'Investigate' })).toBeTruthy()
  })

  it('shows a request failure as an alert and stores nothing', async () => {
    open()
    const user = userEvent.setup()
    render(<App {...createApiAdapters(fetcher({ post: fail(503) }), { source: 'durable' })}/>)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await screen.findByRole('alert')).textContent).toMatch(/could not start/)
    expect(screen.queryByRole('link', { name: /finding/ })).toBeNull()
  })
})

// The control alone on the real adapter, with a short poll interval.
describe('investigation control: polling, failure, retry, steps', () => {
  function mount(fetch, props = {}) {
    const repository = createDurableInvestigations(fetch, { project: 'default', readRun: async () => ({ run: { id: traceId }, spanNames: new Map() }) })
    const user = userEvent.setup()
    render(<InvestigationControl repository={repository} projectId="default" runId={traceId} search="" pollMs={10} pollLimitMs={60000} {...props}/>)
    return user
  }
  const running = agentAttempt({ status: 'running', outcome: null, findings: [], rejected: [] })

  it('polls the attempt by id until it is completed, then shows its findings', async () => {
    const fetch = fetcher({ polls: [agentAttempt({ status: 'pending' }), running, running], result: agentAttempt() })
    const user = mount(fetch, { pollMs: 40 })
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    const button = await screen.findByRole('button', { name: 'Investigating…' })
    expect([button.disabled, button.getAttribute('aria-busy')]).toEqual([true, 'true'])
    expect(screen.getByRole('status').textContent).toMatch(/Investigation running/)
    expect(await screen.findByRole('link', { name: 'View 1 finding' })).toBeTruthy()
    expect([count(fetch, INV, 'POST'), count(fetch, BY_ID)]).toEqual([1, 4])  // three open reads, then the finished one
    expect(screen.getByRole('button', { name: 'Investigate again' }).disabled).toBe(false)
    await wait(120)
    expect(count(fetch, BY_ID)).toBe(4)  // polling stopped
  })

  it('reads at once, then waits the interval between two reads', async () => {
    const fetch = fetcher({ polls: Array(50).fill(running), result: agentAttempt() })
    const user = mount(fetch, { pollMs: 600 })
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    await waitFor(() => expect(count(fetch, BY_ID)).toBe(1), { timeout: 300 })  // not after the first interval
    await wait(300)
    expect(count(fetch, BY_ID)).toBe(1)  // nor again before it has passed
    await waitFor(() => expect(count(fetch, BY_ID)).toBe(2), { timeout: 1000 })
  })

  it('keeps polling through a failed read', async () => {
    const fetch = fetcher({ polls: [running, fail(503), running], result: agentAttempt() })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect(await screen.findByRole('link', { name: 'View 1 finding' })).toBeTruthy()
    expect(count(fetch, BY_ID)).toBe(4)
  })

  it('resumes polling an attempt that was still running when the page loaded', async () => {
    const fetch = fetcher({ latest: ok(running), polls: [running], result: agentAttempt() })
    mount(fetch)
    expect(await screen.findByRole('link', { name: 'View 1 finding' })).toBeTruthy()
    expect([count(fetch, INV, 'POST'), count(fetch, BY_ID)]).toEqual([0, 2])
  })

  it('stops after the limit, says so, and checks again on request', async () => {
    let finished = false
    const fetch = fetcher({ result: () => finished ? agentAttempt() : running })
    const user = mount(fetch, { pollMs: 10, pollLimitMs: 80 })
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await screen.findByRole('alert')).textContent).toMatch(/still running after .* This page stopped checking\./)
    const reads = count(fetch, BY_ID)
    expect(reads).toBeGreaterThan(1)
    await wait(80)
    expect(count(fetch, BY_ID)).toBe(reads)  // no read after the limit
    finished = true
    await user.click(screen.getByRole('button', { name: 'Check again' }))
    expect(await screen.findByRole('link', { name: 'View 1 finding' })).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows a failed attempt in plain words with a Retry button, and Retry starts a new attempt', async () => {
    let failing = true
    const fetch = fetcher({ result: () => failing ? failedAttempt('provider_error', 'rate_limited') : agentAttempt() })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await screen.findByRole('alert')).textContent).toBe('Investigation failed. The model provider failed: it is rate limited. No findings were stored. Trace data remains available.')
    expect(screen.queryByRole('link', { name: /finding/ })).toBeNull()
    failing = false
    await user.click(screen.getByRole('button', { name: 'Retry' }))
    expect(await screen.findByRole('link', { name: 'View 1 finding' })).toBeTruthy()
    expect(count(fetch, INV, 'POST')).toBe(2)
    expect(screen.queryByRole('alert')).toBeNull()
    expect(screen.queryByRole('button', { name: 'Retry' })).toBeNull()
  })

  it('offers Retry for a latest attempt that had already failed', async () => {
    mount(fetcher({ latest: ok(failedAttempt('context_exceeded')) }))
    expect((await screen.findByRole('alert')).textContent).toMatch(/read more than the model can hold at once/)
    expect(screen.getByRole('button', { name: 'Retry' }).disabled).toBe(false)
  })

  it('says an attempt was stopped by a server restart and offers Retry', async () => {
    const fetch = fetcher({ latest: ok(failedAttempt('interrupted')), result: agentAttempt() })
    const user = mount(fetch)
    expect((await screen.findByRole('alert')).textContent).toBe('Investigation failed. Stopped because the server restarted — run it again. Trace data remains available.')
    await user.click(screen.getByRole('button', { name: 'Retry' }))
    await waitFor(() => expect(count(fetch, INV, 'POST')).toBe(1))
  })

  it('stops polling with the restart message when the attempt it waits for was interrupted', async () => {
    const fetch = fetcher({ polls: [running], result: failedAttempt('interrupted') })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await screen.findByRole('alert')).textContent).toMatch(/Stopped because the server restarted/)
    expect(screen.getByRole('button', { name: 'Retry' }).disabled).toBe(false)
  })

  it('shows a 429 reason in plain words and keeps the failed attempt retryable', async () => {
    const fetch = fetcher({ latest: ok(failedAttempt('provider_refused')), post: refused('global_daily_limit', 200) })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Retry' }))
    expect((await screen.findByRole('alert')).textContent).toBe('The service has reached its investigation limit for the last 24 hours. Try again later.')
    expect(count(fetch, BY_ID)).toBe(0)
    expect(screen.getByRole('button', { name: 'Retry' })).toBeTruthy()
  })

  // jsdom does not open <details> on a click of its summary: open it and send the toggle event.
  async function openSteps(user) {
    await user.click(await screen.findByLabelText('Investigation details'))
    const panel = (await screen.findByText('How it investigated')).closest('details')
    panel.open = true
    fireEvent(panel, new Event('toggle'))
    return panel
  }

  it('lists the steps in a collapsible panel that is read only when opened, with the counters line', async () => {
    const fetch = fetcher({ latest: ok(abstained()) })
    const user = mount(fetch)
    await user.click(await screen.findByLabelText('Investigation details'))
    expect(await screen.findByText('3 turns · 2 tool calls · forced submit: no')).toBeTruthy()
    const panel = screen.getByText('How it investigated').closest('details')
    expect(panel.open).toBe(false)
    expect(count(fetch, BY_ID + '/steps')).toBe(0)

    panel.open = true
    fireEvent(panel, new Event('toggle'))
    const rows = within(await within(panel).findByRole('list', { name: 'Investigation steps' })).getAllByRole('listitem')
    expect(rows.map(row => row.textContent)).toEqual([
      'Model turn412.0 msstop reason: tool_use',
      'list_spans318 chars · <1 msstatus=ERROR',
      'Model turn390.0 msstop reason: tool_use',
      `get_span1.2k chars · 2.00 msspan_id=${TOOL} fields=status,input,output,error`,
      'get_spanerror · 96 chars · 1.00 msspan_id=ffffffffffffffff fields=status',
      'Model turn655.0 msstop reason: tool_use',
      'submit_findings<1 ms',
    ])
    expect(rows[4].className).toContain('is-error')
    expect(within(rows[3]).getByText(/^span_id=/).getAttribute('title')).toBe(JSON.stringify(STEPS[3].args))
    expect(count(fetch, BY_ID + '/steps')).toBe(1)
  })

  it('says so when the step list cannot be read and reads again on Retry', async () => {
    let broken = true
    const user = mount(fetcher({ latest: ok(abstained()), steps: () => broken ? fail(503) : ok({ attempt_id: ID, steps: STEPS }) }))
    const panel = await openSteps(user)
    expect((await within(panel).findByRole('alert')).textContent).toBe('The step list could not be read.')
    expect(panel.textContent).not.toMatch(/sk-secret/)
    broken = false
    await user.click(within(panel).getByRole('button', { name: 'Retry step read' }))
    expect((await within(panel).findAllByRole('listitem')).length).toBe(7)
  })

  async function popover(latest) {
    const user = mount(fetcher({ latest: ok(latest) }))
    await user.click(await screen.findByLabelText('Investigation details'))
    const headline = await screen.findByRole('heading', { level: 2 })  // throws when there is more than one
    return { headline: headline.textContent, dialog: headline.closest('.investigation-popover') }
  }
  const times = (dialog, text) => dialog.textContent.split(text).length - 1
  const NOTE = "No model was called: INVESTIGATOR_PROVIDER is 'scripted'."
  const empty = (outcome, limitations) => abstained({ outcome, limitations, provider: bedrock })

  it.each([
    ['no_issue_found', 'No issue found'],
    ['insufficient_evidence', 'Not enough evidence to conclude'],
  ])('headlines %s as "%s" and shows the limitations once', async (outcome, text) => {
    const { headline, dialog } = await popover(empty(outcome, ['Payloads were not captured.', 'Two spans are missing.']))
    expect(headline).toBe(text)
    expect(times(dialog, 'Payloads were not captured. Two spans are missing.')).toBe(1)
    expect(times(dialog, NOTE)).toBe(0)
    expect(within(dialog).queryByRole('list', { name: 'Findings' })).toBeNull()
  })

  it('says that no issue found does not mean the run is correct, when the attempt gave no limitations', async () => {
    const { dialog } = await popover(empty('no_issue_found', []))
    expect(times(dialog, 'This does not establish that the run is correct.')).toBe(1)
  })

  it('lists the findings, each linked to its evidence, with the limitations once', async () => {
    const [first] = agentAttempt().findings
    const second = { ...first, candidate_index: 1, claim_type: 'recovered_failure', priority: 'LOW' }
    const { headline, dialog } = await popover(agentAttempt({ findings: [first, second], limitations: ['Only the failed call was read.'], provider: bedrock }))
    expect(headline).toBe('2 findings')
    const rows = within(within(dialog).getByRole('list', { name: 'Findings' })).getAllByRole('listitem')
    expect(rows.map(row => row.textContent)).toEqual(['Observed failure · LocalTools.invokeHigh', 'Recovered failure · LocalTools.invokeLow'])
    const href = within(rows[1]).getByRole('link').getAttribute('href')
    expect(href).toContain('/evidence')
    expect(href).toContain('evidenceFinding=F-02')
    expect(times(dialog, 'Only the failed call was read.')).toBe(1)
  })

  it('shows a failed attempt with its failure message and no limitations', async () => {
    const { headline, dialog } = await popover({ ...failedAttempt('provider_refused'), provider: bedrock })
    expect(headline).toBe('Investigation failed')
    expect(times(dialog, 'The model declined to answer. No findings were stored. Trace data remains available.')).toBe(1)
    expect(dialog.textContent).not.toMatch(/Grounding checked/)
  })

  it('keeps the scripted-provider note as one muted line', async () => {
    const { headline, dialog } = await popover(abstained({ limitations: [NOTE, 'Payloads were not captured.'] }))
    expect(headline).toBe('Not enough evidence to conclude')
    expect(within(dialog).getByText(NOTE).className).toBe('muted')
    expect(times(dialog, 'No model was called')).toBe(1)
    expect(times(dialog, 'Scripted stub')).toBe(0)
    expect(times(dialog, 'Payloads were not captured.')).toBe(1)
  })

  it('has no step panel and no counters for a single-call attempt', async () => {
    const user = mount(fetcher({ latest: ok(attempt({ findings: [], rejected: [], outcome: 'insufficient_evidence' })) }))
    await user.click(await screen.findByLabelText('Investigation details'))
    expect(await screen.findByText('ab'.repeat(6))).toBeTruthy()  // "Analyzed <snapshot>"
    expect(screen.queryByText('How it investigated')).toBeNull()
    expect(screen.queryByText(/forced submit/)).toBeNull()
  })

  it('shows the forced-submit reason and an empty step list', async () => {
    const forced = abstained({ turns: 12, tool_calls: 20, forced_submit: true, forced_reason: 'turns' })
    const user = mount(fetcher({ latest: ok(forced), steps: ok({ attempt_id: ID, steps: [] }) }))
    const panel = await openSteps(user)
    expect(screen.getByText('12 turns · 20 tool calls · forced submit: yes (turn budget reached)')).toBeTruthy()
    expect(await within(panel).findByText('No steps were recorded for this attempt.')).toBeTruthy()
  })
})
