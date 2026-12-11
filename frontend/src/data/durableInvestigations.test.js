import { describe, it, expect, vi } from 'vitest'
import { createDurableAdapters } from './durableRepository.js'
import { createDurableInvestigations } from './durableInvestigations.js'
import { resolveCitation } from '../features/evidence/evidenceState.js'
import { BY_ID, CITED, ID, INV, ROOT, START, STEPS, TOOL, agentAttempt, args, attempt, bedrock, connected, count, fail, failedAttempt, fetcher, ok, refused, traceId } from '../test/investigationBackend.js'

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
    expect([latest.effort, latest.hasSteps]).toEqual([null, false])
    expect(latest.rejected).toEqual([{ claim: 2, code: 'unknown_span' }])
    const [finding] = latest.findings
    expect(finding).toMatchObject({ id: 'F-01', priority: 'High', category: 'Tool failure', title: 'Observed failure · LocalTools.invoke' })
    expect(finding.citations.map(citation => [citation.spanId, citation.field])).toEqual([[TOOL, 'status_code'], [TOOL, 'input_payload']])

    const source = await investigationRepository.readSource({ ...args, attemptId: latest.id, citationId: finding.citations[1].id })
    expect(source).toMatchObject({ snapshotId: latest.snapshotId, state: 'captured', value: CITED, displayValue: '"quantity":0' })
    expect(resolveCitation(finding.citations[1], source, latest.snapshotId)).toEqual({ available: true, resolved: true })
  })

  it('maps a tool-loop attempt: span names from the server, the quote only, what it spent', async () => {
    const repository = createDurableInvestigations(fetcher({ latest: ok(agentAttempt()) }), { project: 'default', readRun: async () => ({ run: { id: traceId }, spanNames: new Map([[TOOL, 'a name the trace read gave']]) }) })
    const [latest] = (await repository.readInvestigation(args)).attempts
    expect([latest.effort, latest.hasSteps, latest.snapshotId]).toEqual([{ turns: 3, toolCalls: 2, tokens: 0, forcedReason: null }, true, ID.slice(0, 8)])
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

  it('gives each citation its quote, or the value the trace records', async () => {
    const span = { span_id: TOOL, content_hash: 'h1', name: 'Reserve', status: { code: 'ERROR', description: 'bad quantity' }, error_type: 'ToolError', attempt: 2, retry_of_span_id: ROOT, attributes: { sku: 'KIT', blank: '' }, events: [{ name: 'start' }, { name: 'exception' }] }
    const values = async (evidence, versions) => {
      const [finding] = agentAttempt().findings
      const body = agentAttempt({ findings: [{ ...finding, evidence: evidence.map(item => ({ span_id: TOOL, content_hash: null, key: null, event_index: null, quote: null, ...item })) }] })
      const repository = createDurableInvestigations(fetcher({ latest: ok(body) }), { project: 'default', readRun: async () => ({ run: { id: traceId }, spanNames: new Map(), versions }) })
      return (await repository.readInvestigation(args)).attempts[0].findings[0].citations.map(citation => citation.value)
    }
    const one = new Map([[TOOL, [span]]])
    expect(await values([
      { field: 'status_code' }, { field: 'status_description' }, { field: 'error_type' }, { field: 'span_name' }, { field: 'attempt' }, { field: 'retry_of_span_id' },
      { field: 'attribute', key: 'sku' }, { field: 'event', event_index: 1 }, { field: 'input_payload', quote: '"quantity":0' }, { field: 'status_code', quote: 'ERR' },
    ], one)).toEqual(['ERROR', 'bad quantity', 'ToolError', 'Reserve', '2', ROOT, 'KIT', 'exception', '"quantity":0', 'ERR'])
    // nothing recorded, no such key, event or span, and payloads, whose text the trace read does not hold
    expect(await values([{ field: 'attribute', key: 'blank' }, { field: 'attribute', key: 'none' }, { field: 'event', event_index: 9 }, { field: 'input_payload' }, { field: 'status_code', span_id: ROOT }], one)).toEqual(Array(5).fill(undefined))
    // several versions: only the one the citation names
    const two = new Map([[TOOL, [span, { ...span, content_hash: 'h2', status: { code: 'OK' } }]]])
    expect(await values([{ field: 'status_code' }, { field: 'status_code', content_hash: 'h2' }], two)).toEqual([undefined, 'OK'])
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

  it('maps the step log: which tool, with which arguments', async () => {
    const { investigationRepository } = await connected(fetcher())
    const steps = await investigationRepository.readSteps({ ...args, attemptId: ID })
    expect(steps.map(step => [step.no, step.tool, step.isError])).toEqual([[1, null, false], [2, 'list_spans', false], [3, null, false], [4, 'get_span', false], [5, 'get_span', true], [6, null, false], [7, 'submit_findings', false]])
    expect(steps[3].args).toEqual(STEPS[3].args)
    const broken = await connected(fetcher({ steps: fail(503) }))
    await expect(broken.investigationRepository.readSteps({ ...args, attemptId: ID })).rejects.toThrow('The step list could not be read. Retry.')
  })

  it('carries what the panel shows: claim, span, relations, limits, adjustments, time and tokens', async () => {
    const body = agentAttempt({
      provider: { kind: 'anthropic', name: 'anthropic', model_id: 'claude-x', region: null }, limitations: ['Payloads were not captured.'], adjustments: [{ candidate_index: 0, code: 'relation_dropped' }],
      input_tokens: 1000, output_tokens: 200, cache_read_tokens: 3000, cache_write_tokens: null, latency_ms: 8120, created_at: START, finished_at: '1792584009000000000', forced_submit: true, forced_reason: 'turns',
    })
    body.findings[0] = { ...body.findings[0], limitations: ['Only one attempt was read.'], relations: [{ kind: 'parent_of', from_span_id: ROOT, to_span_id: TOOL }] }
    const { investigationRepository } = await connected(fetcher({ latest: ok(body) }))
    const [latest] = (await investigationRepository.readInvestigation(args)).attempts
    expect(latest).toMatchObject({
      provider: { label: 'Anthropic · claude-x' }, effort: { tokens: 4200, forcedReason: 'turns' }, latencyMs: 8120, finishedAt: '1792584009000000000', createdMs: Number(START) / 1e6,
      limitationList: ['Payloads were not captured.'], adjusted: [{ claim: 1, code: 'relation_dropped' }],
    })
    expect(latest.findings[0]).toMatchObject({ claimType: 'observed_failure', spanId: TOOL, spanName: 'LocalTools.invoke', limitations: ['Only one attempt was read.'], relations: [{ kind: 'parent_of', from: ROOT, to: TOOL }] })
    expect(latest.findings[0].citations[1]).toMatchObject({ recordedField: 'input_payload', text: '"quantity":0', spanId: TOOL })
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
