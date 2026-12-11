import { useState } from 'react'
import { afterEach, describe, it, expect, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import App from '../../app/App.jsx'
import { createApiAdapters } from '../../data/apiRepository.js'
import { createDurableInvestigations } from '../../data/durableInvestigations.js'
import InvestigationControl from './InvestigationControl.jsx'
import InvestigationPanel from './InvestigationPanel.jsx'
import Clamp from './Clamp.jsx'
import { useInvestigation } from './useInvestigation.js'
import { CITE_MS } from '../trace/quote.js'
import { BY_ID, ID, INV, ROOT, START, STEPS, TOOL, abstained, agentAttempt, attempt, bedrock, count, fail, failedAttempt, fetcher, ok, refused, traceId, wait } from '../../test/investigationBackend.js'

const NOTE = "No model was called: INVESTIGATOR_PROVIDER is 'scripted'."
const running = agentAttempt({ status: 'running', outcome: null, findings: [], rejected: [] })
const panel = () => screen.getByRole('region', { name: 'Investigation' })
const inPanel = () => within(panel())
const times = text => panel().textContent.split(text).length - 1

// The control and the panel on the real adapter, without the trace around them.
function Harness({ repository, openSpan, labels, ...timing }) {
  const investigation = useInvestigation(repository, 'default', traceId, timing)
  const [open, setOpen] = useState(false)
  return <>
    <InvestigationControl investigation={investigation} panelOpen={open} openPanel={() => setOpen(true)}/>
    {open && <InvestigationPanel investigation={investigation} repository={repository} projectId="default" runId={traceId} search="" labels={labels} openSpan={openSpan} close={() => setOpen(false)}/>}
  </>
}
function mount(fetch, props = {}) {
  const repository = createDurableInvestigations(fetch, { project: 'default', readRun: async () => ({ run: { id: traceId }, spanNames: new Map([[TOOL, 'LocalTools.invoke']]) }) })
  const openSpan = vi.fn()
  render(<Harness repository={repository} openSpan={openSpan} pollMs={10} pollLimitMs={60000} {...props}/>)
  return Object.assign(userEvent.setup(), { openSpan })
}
// A finished latest attempt, with the panel open.
async function shown(latest, options = {}, props) {
  const user = mount(fetcher({ latest: ok(latest), ...options }), props)
  await user.click(await screen.findByRole('button', { name: /^Investigation · (Completed|Failed)$/ }))
  await inPanel().findByRole('heading', { level: 2 })
  return user
}
const headline = () => inPanel().getByRole('heading', { level: 2 }).textContent
const section = name => inPanel().getByRole('button', { name, expanded: false })

describe('opening and running', () => {
  it('Investigate opens the panel and starts; [×] closes it; the status button opens it again', async () => {
    const fetch = fetcher({ polls: [running], result: agentAttempt() })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect(panel()).toBeTruthy()
    expect(await inPanel().findByRole('heading', { name: '1 failure found' })).toBeTruthy()
    await user.click(inPanel().getByRole('button', { name: 'Close investigation' }))
    expect(screen.queryByRole('region', { name: 'Investigation' })).toBeNull()
    const status = screen.getByRole('button', { name: 'Investigation · Completed' })
    expect(status.getAttribute('aria-expanded')).toBe('false')
    await user.click(status)
    expect(status.getAttribute('aria-expanded')).toBe('true')
    expect(headline()).toBe('1 failure found')
    expect(count(fetch, INV, 'POST')).toBe(1)  // opening again starts nothing
  })

  it('Run again starts a new attempt', async () => {
    const fetch = fetcher({ latest: ok(abstained()), result: agentAttempt() })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    await user.click(await inPanel().findByRole('button', { name: 'Run again' }))
    expect(await inPanel().findByRole('heading', { name: '1 failure found' })).toBeTruthy()
    expect(count(fetch, INV, 'POST')).toBe(1)
  })

  it('shows progress with the elapsed seconds while it runs, and no result', async () => {
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval', 'Date'] })
    const user = mount(fetcher({ latest: ok(abstained()), polls: Array(500).fill(running) }))
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    await user.click(await inPanel().findByRole('button', { name: 'Run again' }))
    expect(await inPanel().findByText('Investigating…')).toBeTruthy()
    expect(screen.getByRole('button', { name: 'Investigation · Running' })).toBeTruthy()
    expect(inPanel().getByText('0 s')).toBeTruthy()
    act(() => vi.advanceTimersByTime(3000))
    expect(inPanel().getByText('3 s')).toBeTruthy()
    expect(inPanel().queryByRole('button', { name: 'Run again' })).toBeNull()
    expect(inPanel().queryByText('Not enough evidence to conclude')).toBeNull()
  })
  afterEach(() => vi.useRealTimers())

  it('polls the attempt by id until it is completed, then stops', async () => {
    const fetch = fetcher({ polls: [agentAttempt({ status: 'pending' }), running, running], result: agentAttempt() })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect(await inPanel().findByRole('list', { name: 'Findings' })).toBeTruthy()
    expect([count(fetch, INV, 'POST'), count(fetch, BY_ID)]).toEqual([1, 4])  // three open reads, then the finished one
    await wait(120)
    expect(count(fetch, BY_ID)).toBe(4)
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
    expect(await inPanel().findByRole('list', { name: 'Findings' })).toBeTruthy()
    expect(count(fetch, BY_ID)).toBe(4)
  })

  it('resumes polling an attempt that was still running when the page loaded', async () => {
    const fetch = fetcher({ latest: ok(running), polls: [running], result: agentAttempt() })
    mount(fetch)
    expect(await screen.findByRole('button', { name: 'Investigation · Completed' })).toBeTruthy()
    expect([count(fetch, INV, 'POST'), count(fetch, BY_ID)]).toEqual([0, 2])
  })

  it('stops after the limit, says so, and checks again on request', async () => {
    let finished = false
    const fetch = fetcher({ result: () => finished ? agentAttempt() : running })
    const user = mount(fetch, { pollLimitMs: 80 })
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await screen.findByRole('alert')).textContent).toMatch(/still running after .* This page stopped checking\./)
    const reads = count(fetch, BY_ID)
    await wait(80)
    expect(count(fetch, BY_ID)).toBe(reads)  // no read after the limit
    finished = true
    await user.click(screen.getByRole('button', { name: 'Check again' }))
    expect(await inPanel().findByRole('list', { name: 'Findings' })).toBeTruthy()
    expect(screen.queryByRole('alert')).toBeNull()
  })

  it('shows a refused request in plain words and reads nothing more', async () => {
    const fetch = fetcher({ post: refused('user_daily_limit', 20) })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await inPanel().findByRole('alert')).textContent).toBe('You have used all 20 investigations for the last 24 hours. Try again later.')
    const reads = count(fetch, INV + '/latest')
    await wait(50)
    expect([count(fetch, INV + '/latest'), count(fetch, BY_ID)]).toEqual([reads, 0])
    expect(inPanel().getByRole('button', { name: 'Investigate' })).toBeTruthy()
  })

  it('after a proxy timeout still reads the latest attempt, so a finished one is shown', async () => {
    const user = mount(fetcher({ post: fail(504), finishedAnyway: attempt() }))
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect((await inPanel().findByRole('alert')).textContent).toMatch(/could not start/)
    expect(await inPanel().findByRole('list', { name: 'Findings' })).toBeTruthy()
  })

  it('offers to read again when the investigation cannot be read', async () => {
    const user = mount(fetcher({ latest: fail(503) }))
    await user.click(await screen.findByRole('button', { name: 'Investigation · Unavailable' }))
    expect((await inPanel().findByRole('alert')).textContent).toMatch(/Investigation read failed/)
    expect(inPanel().getByRole('button', { name: 'Retry investigation read' })).toBeTruthy()
  })
})

describe('header by outcome', () => {
  const empty = (outcome, limitations = []) => abstained({ outcome, limitations, provider: bedrock })
  const kind = () => panel().querySelector('.investigation-verdict .status-label').dataset.kind

  it('findings with a failure', async () => {
    await shown(agentAttempt())
    expect([headline(), kind()]).toEqual(['1 failure found', 'error'])
  })
  it('findings without one', async () => {
    await shown(agentAttempt({ findings: [{ ...agentAttempt().findings[0], claim_type: 'recovered_failure', priority: 'LOW' }] }))
    expect([headline(), kind()]).toEqual(['1 finding', 'warning'])
  })
  it('no issue found, with a green check and a caution', async () => {
    const user = await shown(empty('no_issue_found'))
    expect([headline(), kind()]).toEqual(['No issue found', 'ok'])
    await user.click(section("What it couldn't check (1)"))
    expect(inPanel().getByText('This does not establish that the run is correct.')).toBeTruthy()
  })
  it('not enough evidence', async () => {
    await shown(empty('insufficient_evidence'))
    expect([headline(), kind()]).toEqual(['Not enough evidence to conclude', 'unknown'])
    expect(inPanel().queryByRole('list', { name: 'Findings' })).toBeNull()
  })
  it('a failed attempt, with its reason and Retry, which starts a new one', async () => {
    const fetch = fetcher({ latest: ok(failedAttempt('provider_error', 'rate_limited')), result: agentAttempt() })
    const user = mount(fetch)
    await user.click(await screen.findByRole('button', { name: 'Investigation · Failed' }))
    expect(headline()).toBe('Investigation failed')
    expect(inPanel().getByRole('alert').textContent).toBe('The model provider failed: it is rate limited. No findings were stored. Trace data remains available.')
    expect(inPanel().queryByRole('button', { name: /Verification/ })).toBeNull()
    await user.click(inPanel().getByRole('button', { name: 'Retry' }))
    expect(await inPanel().findByRole('heading', { name: '1 failure found' })).toBeTruthy()
    expect(count(fetch, INV, 'POST')).toBe(1)
    expect(screen.queryByRole('alert')).toBeNull()
  })
  it('an attempt the server restart stopped', async () => {
    await shown(failedAttempt('interrupted'))
    expect(inPanel().getByRole('alert').textContent).toMatch(/^Stopped because the server restarted — run it again\./)
  })
  it('names provider, model, latency and time below the headline', async () => {
    await shown(agentAttempt({ provider: { kind: 'anthropic', name: 'anthropic', model_id: 'claude-x', region: null }, latency_ms: 8120, finished_at: '1792584009000000000' }))
    expect(panel().querySelector('.investigation-subline').textContent).toMatch(/^Anthropic · claude-x · 8\.12 s · \d\d \w+, \d\d:\d\d:\d\d$/)
  })
  it('says once that the scripted provider called no model, and nothing else there', async () => {
    const user = await shown(abstained({ limitations: [NOTE, 'Payloads were not captured.'] }))
    expect(panel().querySelector('.investigation-subline').textContent).toBe(NOTE)
    await user.click(section("What it couldn't check (1)"))
    expect([times('No model was called'), times('Scripted stub'), times('Payloads were not captured.')]).toEqual([1, 0, 1])
  })
})

describe('findings', () => {
  const [base] = agentAttempt().findings
  it('sorts the cards HIGH, MEDIUM, LOW, with the claim in plain words and the badge', async () => {
    await shown(agentAttempt({ findings: [
      { ...base, claim_type: 'recovered_failure', priority: 'LOW' }, { ...base, claim_type: 'suspected_origin', priority: 'MEDIUM' }, { ...base, priority: 'HIGH' },
    ] }))
    const cards = inPanel().getByRole('list', { name: 'Findings' }).querySelectorAll('.finding-card')
    expect([...cards].map(card => [card.querySelector('.priority-badge').dataset.priority, card.querySelector('.priority-badge').textContent, card.querySelector('.finding-claim').textContent])).toEqual([
      ['HIGH', 'High', 'Observed failure'], ['MEDIUM', 'Medium', 'Possible origin'], ['LOW', 'Low', 'Recovered retry'],
    ])
  })
  it('links the span and each evidence row to the trace, with the quote in full', async () => {
    const user = await shown(agentAttempt({ findings: [{ ...base, evidence: [...base.evidence, { ...base.evidence[0], span_id: ROOT, span_name: 'tool.run' }] }] }), {}, { labels: new Map([[TOOL, 'Reserve · attempt 1']]) })
    await user.click(inPanel().getByRole('button', { name: 'Reserve · attempt 1' }))
    expect(user.openSpan).toHaveBeenLastCalledWith(TOOL)
    const rows = within(inPanel().getByRole('list', { name: 'Evidence' }))
    expect(rows.getAllByRole('listitem').map(row => row.textContent)).toEqual(['StatusNo text quoted', 'Input"quantity":0', 'Status · tool.runNo text quoted'])
    await user.click(rows.getByRole('button', { name: 'Input' }))
    expect(user.openSpan).toHaveBeenLastCalledWith(TOOL, { field: 'input_payload', key: undefined, quote: '"quantity":0' })
    expect(inPanel().queryByRole('link')).toBeNull()  // every link stays in the trace
  })
  it('cuts a cited value at 120 characters, in full on "more"', async () => {
    const cited = quote => ({ ...base, evidence: [{ ...base.evidence[1], quote }] })
    const value = () => panel().querySelector('.finding-quote .mono').textContent
    const user = await shown(agentAttempt({ findings: [cited('x'.repeat(300))] }))
    expect(value()).toBe('x'.repeat(120) + '…')
    await user.click(inPanel().getByRole('button', { name: 'more' }))
    expect(value()).toBe('x'.repeat(300))
    await user.click(inPanel().getByRole('button', { name: 'less' }))
    expect(value()).toBe('x'.repeat(120) + '…')
    cleanup()
    await shown(agentAttempt({ findings: [cited('x'.repeat(120))] }))
    expect(value()).toBe('x'.repeat(120))
    expect(inPanel().queryByRole('button', { name: 'more' })).toBeNull()
  })
  it('writes the relations as one line', async () => {
    await shown(agentAttempt({ findings: [{ ...base, relations: [{ kind: 'parent_of', from_span_id: ROOT, to_span_id: TOOL }, { kind: 'retry_of', from_span_id: TOOL, to_span_id: 'ffffffffffffffff' }] }] }), {}, { labels: new Map([[ROOT, 'tool.run']]) })
    expect(inPanel().getByText('Under: tool.run · Retry of: span ffffffffffffffff')).toBeTruthy()
  })
  it('cuts a long text behind "more"', async () => {
    const height = (name, value) => vi.spyOn(HTMLElement.prototype, name, 'get').mockReturnValue(value)
    const spies = [height('clientHeight', 60), vi.spyOn(Element.prototype, 'scrollHeight', 'get').mockReturnValue(200)]
    const user = userEvent.setup()
    render(<Clamp>long text</Clamp>)
    await user.click(screen.getByRole('button', { name: 'more' }))
    expect(screen.getByText('long text').dataset.open).toBe('true')
    await user.click(screen.getByRole('button', { name: 'less' }))
    expect(screen.getByText('long text').dataset.open).toBeUndefined()
    spies.forEach(spy => spy.mockRestore())
  })
  it('shows no "more" for a text that fits', () => {
    render(<Clamp>short</Clamp>)
    expect(screen.queryByRole('button')).toBeNull()
  })
})

describe('collapsed sections', () => {
  it('are closed at first', async () => {
    await shown(agentAttempt({ limitations: ['Only the failed call was read.'] }))
    expect(inPanel().getAllByRole('button', { expanded: false }).map(button => button.textContent)).toEqual(["What it couldn't check (1)", 'Verification: 1 claim rejected', 'How it investigated · 3 turns · 2 tool calls'])
    expect(times('Only the failed call was read.')).toBe(0)
  })
  it('lists every limitation once, of the attempt and of its findings', async () => {
    const [first] = agentAttempt().findings
    const user = await shown(agentAttempt({ findings: [{ ...first, limitations: ['A', 'B'] }, { ...first, limitations: ['B'] }], limitations: ['A'] }))
    await user.click(section("What it couldn't check (2)"))
    expect(panel().querySelectorAll('.investigation-section-body li')).toHaveLength(2)
  })
  it('gives each rejected and adjusted claim its reason', async () => {
    const user = await shown(agentAttempt({ rejected: [{ candidate_index: 1, code: 'unseen_span' }, { candidate_index: 2, code: 'quote_mismatch' }], adjustments: [{ candidate_index: 0, code: 'relation_dropped' }] }))
    await user.click(section('Verification: 2 claims rejected'))
    expect([...panel().querySelectorAll('.investigation-section-body li')].map(item => item.textContent)).toEqual([
      'Claim 2 rejected: cited a span it never read', 'Claim 3 rejected: quote not found in what it read', 'Claim 1 kept: an unsupported link was removed',
    ])
    expect(inPanel().getByText(/^Grounding checked/)).toBeTruthy()
  })
  it('reads the steps only when opened, and lists the tool calls in plain words', async () => {
    const fetch = fetcher({ latest: ok(agentAttempt({ input_tokens: 5000, output_tokens: 400 })) })
    const user = mount(fetch, { labels: new Map([[TOOL, 'Reserve · attempt 1']]) })
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    expect(count(fetch, BY_ID + '/steps')).toBe(0)
    await user.click(section('How it investigated · 3 turns · 2 tool calls · 5.4k tokens'))
    const list = await inPanel().findByRole('list', { name: 'Investigation steps' })
    expect(within(list).getAllByRole('listitem').map(item => item.textContent)).toEqual([
      'Listed failing spans', 'Read Reserve · attempt 1 (status, input, output, error)', 'Read span ffffffffffffffff (status) · returned an error', 'Submitted findings',
    ])
    expect(count(fetch, BY_ID + '/steps')).toBe(1)
  })
  it('says why a run was cut short, and that no steps were stored', async () => {
    const user = await shown(abstained({ turns: 12, tool_calls: 20, forced_submit: true, forced_reason: 'turns' }), { steps: ok({ attempt_id: ID, steps: [] }) })
    await user.click(section('How it investigated · 12 turns · 20 tool calls'))
    expect(inPanel().getByText('Stopped early: it used all its model turns.')).toBeTruthy()
    expect(await inPanel().findByText('No steps were recorded for this attempt.')).toBeTruthy()
  })
  it('says so when the steps cannot be read, and reads again on Retry', async () => {
    let broken = true
    const user = await shown(agentAttempt(), { steps: () => broken ? fail(503) : ok({ attempt_id: ID, steps: STEPS }) })
    await user.click(section(/^How it investigated/))
    expect((await inPanel().findByRole('alert')).textContent).toBe('The step list could not be read.')
    broken = false
    await user.click(inPanel().getByRole('button', { name: 'Retry step read' }))
    expect(await inPanel().findByRole('list', { name: 'Investigation steps' })).toBeTruthy()
  })
  it('has no step section for a single-call attempt', async () => {
    await shown(attempt())
    expect(inPanel().queryByText(/How it investigated/)).toBeNull()
  })
})

describe('the panel in the trace', () => {
  async function open(options) {
    window.history.replaceState(null, '', `/?source=durable#/projects/default/runs/${traceId}`)
    const user = userEvent.setup()
    render(<App {...createApiAdapters(fetcher(options), { source: 'durable' })}/>)
    await screen.findByRole('tree', { name: 'Execution spans' })
    return user
  }
  const row = id => document.querySelector(`.trace-row[data-span-id="${id}"]`)
  const mockWidth = width => vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ width, height: 600, top: 0, left: 0, right: width, bottom: 600, x: 0, y: 0 })
  afterEach(() => vi.restoreAllMocks())

  it('flags the suspected span in the tree in the priority\'s colour', async () => {
    await open({ latest: ok(agentAttempt()) })
    await waitFor(() => expect(row(TOOL).querySelector('.finding-badge')?.dataset.priority).toBe('HIGH'))
    expect(row(TOOL).getAttribute('aria-label')).toContain('High priority finding')
    expect(row(ROOT).querySelector('.finding-badge')).toBeNull()
  })
  it('flags nothing without findings', async () => {
    await open({ latest: ok(abstained()) })
    await screen.findByRole('button', { name: 'Investigation · Completed' })
    expect(document.querySelector('.finding-badge')).toBeNull()
  })
  it('a span link selects the span in the tree and opens the inspector beside the panel', async () => {
    const user = await open({ latest: ok(agentAttempt()) })
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    expect(panel().hidden).toBe(false)
    await user.click(await inPanel().findByRole('button', { name: 'LocalTools.invoke' }))
    expect(row(TOOL).getAttribute('aria-selected')).toBe('true')
    expect(within(screen.getByRole('region', { name: 'Span inspector' })).getByRole('heading', { name: 'LocalTools.invoke' })).toBeTruthy()
    expect(panel().hidden).toBe(false)
    expect(screen.getByRole('separator', { name: 'Resize investigation panel' })).toBeTruthy()
  })
  it('an evidence row opens the cited field with the quote highlighted', async () => {
    const user = await open({ latest: ok(agentAttempt()) })
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    await user.click(await inPanel().findByRole('button', { name: 'Input' }))
    const inspector = within(screen.getByRole('region', { name: 'Span inspector' }))
    expect(inspector.getByRole('tab', { name: 'Input / Output' }).getAttribute('aria-selected')).toBe('true')
    const input = await inspector.findByRole('region', { name: 'Arguments' })
    expect(input.querySelector('mark').textContent).toBe('"quantity": 0')  // Raw is indented, the quote is not
    expect(within(input).getByRole('button', { name: 'Raw' }).getAttribute('aria-pressed')).toBe('true')
    await user.click(row(TOOL))
    expect(input.querySelector('mark')).toBeNull()  // a plain selection cites nothing
  })
  describe('an evidence row opens the place that holds the field and highlights it', () => {
    const tab = () => screen.getByRole('tab', { selected: true }).textContent
    const inspector = () => screen.getByRole('region', { name: 'Span inspector' })
    const highlighted = () => [...inspector().querySelectorAll('.cited-quote, [data-cited]:not(:has(.cited-quote))')].map(place => place.textContent)
    const span = {
      attempt: 2, retry_of_span_id: ROOT, attributes: { sku: 'SENSOR-KIT', note: 'x' }, output_payload: '{"code":"E42"}', output_state: 'captured',
      error_payload: '{"type":"ToolError","message":"quantity must be positive"}', error_state: 'captured',
      events: [{ name: 'started', time_unix_nano: START, attributes: {} }, { name: 'exception', time_unix_nano: START, attributes: { 'exception.message': 'quantity must be positive' } }],
    }
    const cite = async (evidence, options) => {
      const [finding] = agentAttempt().findings
      const user = await open({ span, latest: ok(agentAttempt({ findings: [{ ...finding, evidence: [{ ...finding.evidence[0], ...evidence }] }] })), ...options })
      await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
      const link = within(await inPanel().findByRole('list', { name: 'Evidence' })).getByRole('button')
      await user.click(link)
      await waitFor(() => expect(highlighted()).not.toEqual([]))
      return { user, link }
    }
    it.each([
      ['status_code', {}, 'Errors1', 'ERROR'],
      ['status_code', { span_id: ROOT }, 'Metadata', 'OK'],
      ['status_description', { quote: 'quantity' }, 'Errors1', 'quantity'],
      ['error_type', {}, 'Errors1', 'ToolError'],
      ['error_payload', { quote: 'must be positive' }, 'Errors1', 'must be positive'],
      ['input_payload', { quote: '"quantity":0' }, 'Input / Output', '"quantity": 0'],
      ['output_payload', { quote: 'E42' }, 'Input / Output', 'E42'],
      ['attribute', { key: 'sku', quote: 'SENSOR' }, 'Metadata', 'SENSOR'],
      ['attribute', { key: 'sku' }, 'Metadata', 'SENSOR-KIT'],
      ['event', { event_index: 1, quote: 'must be positive' }, 'Events', 'must be positive'],
      ['event', { event_index: 1, quote: 'exception' }, 'Events', 'exception'],
      ['span_name', {}, 'Metadata', 'LocalTools.invoke'],
      ['attempt', {}, 'Metadata', '2'],
      ['retry_of_span_id', {}, 'Metadata', ROOT],
    ])('%s %o', async (field, evidence, opened, text) => {
      await cite({ field, ...evidence })
      expect(row(evidence.span_id || TOOL).getAttribute('aria-selected')).toBe('true')
      expect(tab()).toBe(opened)
      expect(highlighted()).toEqual([text])
    })
    it('marks the whole payload when the quote is not in what is displayed, or there is none', async () => {
      await cite({ field: 'input_payload', quote: 'not there' })
      expect(inspector().querySelector('[data-cited]').getAttribute('aria-label')).toBe('Arguments')
      expect(inspector().querySelector('.cited-quote')).toBeNull()
      cleanup()
      await cite({ field: 'output_payload' })
      expect(inspector().querySelector('[data-cited]').getAttribute('aria-label')).toBe('Result')
    })
    it('marks only the cited event', async () => {
      await cite({ field: 'event', event_index: 0 })
      expect([...inspector().querySelectorAll('.recorded-event')].map(event => event.hasAttribute('data-cited'))).toEqual([true, false])
    })
    it('scrolls the cited place to the middle of the inspector', async () => {
      vi.spyOn(Element.prototype, 'getBoundingClientRect').mockImplementation(function () {
        const [top, height] = this.matches('.cited-quote') ? [900, 20] : this.matches('.inspector-body') ? [100, 400] : [0, 600]
        return { width: 1400, height, top, left: 0, right: 1400, bottom: top + height, x: 0, y: top }
      })
      vi.spyOn(Element.prototype, 'clientHeight', 'get').mockReturnValue(400)
      await cite({ field: 'output_payload', quote: 'E42' })
      expect(inspector().querySelector('.inspector-body').scrollTop).toBe(610)  // 900 - 100 - (400 - 20) / 2
    })
    it('drops the highlight after a few seconds, and shows it again on the next click', async () => {
      const { user, link } = await cite({ field: 'status_code' })
      await waitFor(() => expect(highlighted()).toEqual([]), { timeout: CITE_MS + 2000 })
      expect(tab()).toBe('Errors1')
      await user.click(link)
      expect(highlighted()).toEqual(['ERROR'])
    })
  })
  it('[×] gives the focus back to the header button', async () => {
    const user = await open({ latest: ok(agentAttempt()) })
    const button = await screen.findByRole('button', { name: 'Investigation · Completed' })
    await user.click(button)
    await user.click(inPanel().getByRole('button', { name: 'Close investigation' }))
    expect(screen.queryByRole('region', { name: 'Investigation' })).toBeNull()
    expect(document.activeElement).toBe(button)
  })
  it('an evidence row shows the field in plain words with the recorded value', async () => {
    const user = await open({ latest: ok(agentAttempt()) })
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    const rows = within(await inPanel().findByRole('list', { name: 'Evidence' })).getAllByRole('listitem')
    expect(rows.map(row => [row.querySelector('button').textContent, row.querySelector('.mono').textContent])).toEqual([['Status', 'ERROR'], ['Input', '"quantity":0']])
  })
  it('resizes with the divider and closes on Escape', async () => {
    const user = await open({ latest: ok(abstained()) })
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    const divider = screen.getByRole('separator', { name: 'Resize investigation panel' })
    const before = Number(divider.getAttribute('aria-valuenow'))
    fireEvent.keyDown(divider, { key: 'ArrowLeft' })
    expect(Number(divider.getAttribute('aria-valuenow'))).toBe(before + 16)
    panel().focus()
    await user.keyboard('{Escape}')
    expect(screen.queryByRole('region', { name: 'Investigation' })).toBeNull()
  })
  it('shows the pane opened last where only one fits, with a way back', async () => {
    mockWidth(784)
    const user = await open({ latest: ok(agentAttempt()) })
    await user.click(row(TOOL))
    expect(screen.getByRole('region', { name: 'Span inspector' })).toBeTruthy()
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    expect(panel().hidden).toBe(false)
    expect(screen.queryByRole('region', { name: 'Span inspector' })).toBeNull()  // the panel took its place
    await user.click(await inPanel().findByRole('button', { name: 'LocalTools.invoke' }))
    expect(document.getElementById('investigation-panel').hidden).toBe(true)
    await user.click(screen.getByRole('button', { name: 'Back to investigation' }))
    expect(panel().hidden).toBe(false)
    expect(screen.queryByRole('region', { name: 'Span inspector' })).toBeNull()
  })
  it('is still open after the evidence view', async () => {
    const user = await open({ latest: ok(agentAttempt()) })
    await user.click(await screen.findByRole('button', { name: 'Investigation · Completed' }))
    expect(screen.queryByRole('link', { name: /evidence/i })).toBeNull()
    window.location.hash = `#/projects/default/runs/${traceId}/evidence?evidenceFinding=F-01`  // an old link
    expect(await screen.findByRole('heading', { name: 'Observed failure · LocalTools.invoke' })).toBeTruthy()
    const paneB = screen.getByRole('region', { name: 'Source B' })
    expect((await within(paneB).findAllByText('"quantity":0')).length).toBeGreaterThan(0)
    expect(await within(screen.getByRole('region', { name: 'Source A' })).findByText(/no quoted text/)).toBeTruthy()
    await user.click(screen.getByRole('link', { name: 'Back to trace' }))
    expect(await screen.findByRole('region', { name: 'Investigation' })).toBeTruthy()
  })
})
