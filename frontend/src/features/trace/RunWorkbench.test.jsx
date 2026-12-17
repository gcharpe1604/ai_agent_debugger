import { useEffect, useState } from 'react'
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import userEvent from '@testing-library/user-event'
import { createDurableAdapters } from '../../data/durableRepository.js'
import recording from '../public/recorded/refund-run.json'
import { createRecordedFetcher } from '../public/recorded/recordedFetcher.js'
import { TooltipProvider } from '../../components/ui/Tooltip.jsx'
import RunWorkbench from './RunWorkbench.jsx'
import { useTraceRead } from './useTraceRead.js'

const RUN = recording.run.run.trace_id
const ROOT = 'b7cc3593d30dd3a1', AGENT = '91c7f2ff978a1a0f', REFUND = 'ef11c46471ecbd04', REPLY = 'c64e1fb01562dda0'
const APPROVED = 'Your refund for order #1077 has been approved.'
const route = { projectId: 'default', runId: RUN }

// The workbench on the real adapters over the recording, as another page would mount it.
function Loaded({ adapters, ...props }) {
  const trace = useTraceRead(adapters.traceRepository, 'default', RUN)
  return <><button onClick={trace.retry}>Read again</button><RunWorkbench trace={trace} route={route} repository={adapters.traceRepository} investigationRepository={adapters.investigationRepository} receivedOnly pollMs={50} {...props}/></>
}
function Recorded({ name = 'one', investigated, ...props }) {
  const [adapters] = useState(() => createDurableAdapters(createRecordedFetcher(recording, { investigated })))
  const [ready, setReady] = useState(false)
  useEffect(() => { adapters.projectAdapter.listProjects().then(() => setReady(true)) }, [adapters])
  return <section aria-label={name}>{ready && <Loaded adapters={adapters} {...props}/>}</section>
}
const tree = (scope = screen) => scope.findByRole('tree', { name: 'Execution spans' })
const row = async (id, scope) => (await tree(scope)).querySelector(`[data-span-id="${id}"]`)
const selected = async scope => (await tree(scope)).querySelector('[aria-selected="true"]')?.dataset.spanId
const inspector = (scope = screen) => scope.queryByRole('region', { name: 'Span inspector' })
const panel = (scope = screen) => scope.queryByRole('region', { name: 'Investigation' })
// Narrower than the tree and one side pane: the inspector covers the tree.
const narrow = () => vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ width: 375, height: 600, top: 0, left: 0, right: 375, bottom: 600, x: 0, y: 0 })

let networkFetch
beforeEach(() => { networkFetch = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('network')) })
afterEach(() => { expect(networkFetch).not.toHaveBeenCalled(); vi.restoreAllMocks() })

describe('embedded workbench', () => {
  it('leaves the URL and the history alone', async () => {
    const changed = vi.fn(), replace = vi.spyOn(window.history, 'replaceState'), push = vi.spyOn(window.history, 'pushState')
    window.addEventListener('hashchange', changed)
    const { hash } = window.location, { length } = window.history
    const user = userEvent.setup()
    render(<Recorded embedded/>)
    await user.click(await row(AGENT))
    expect(await selected()).toBe(AGENT)
    await user.click(screen.getByRole('button', { name: 'Focus errors' }))
    expect(screen.getByRole('button', { name: 'Focus errors' }).getAttribute('aria-pressed')).toBe('true')
    await user.type(screen.getByRole('searchbox', { name: 'Search loaded spans' }), 'refund')
    await user.click(screen.getByRole('button', { name: 'Timeline' }))
    expect(screen.getByRole('button', { name: 'Timeline' }).getAttribute('aria-pressed')).toBe('true')
    await user.click(screen.getByRole('button', { name: 'Zoom in' }))
    await user.click(screen.getByRole('button', { name: 'Investigate' }))
    const proof = await within(panel()).findByRole('list', { name: 'Proof' })
    await user.click(within(proof).getByText(APPROVED))
    expect(await selected()).toBe(REPLY)
    await user.click(within(inspector()).getByRole('button', { name: 'Close span inspector' }))
    expect(inspector()).toBeNull()
    window.removeEventListener('hashchange', changed)
    expect(window.location.hash).toBe(hash)
    expect(window.history.length).toBe(length)
    expect(changed).not.toHaveBeenCalled()
    expect(replace).not.toHaveBeenCalled()
    expect(push).not.toHaveBeenCalled()
  })

  it.each([['wide', false], ['wide', true], ['narrow', false], ['narrow', true]])('moves no focus on mount, on a new read or on a resize (%s, panel open: %s)', async (size, panelOpen) => {
    if (size === 'narrow') narrow()
    const focus = vi.spyOn(HTMLElement.prototype, 'focus')
    render(<Recorded embedded initial={{ span: REFUND, panelOpen }}/>)
    await tree()
    // In the narrow layout the pane in front covers the tree.
    await waitFor(() => expect(panelOpen ? panel() : inspector()).toBeTruthy())
    fireEvent.click(screen.getByRole('button', { name: 'Read again' }))
    await act(async () => { await new Promise(resolve => setTimeout(resolve, 50)) })
    vi.spyOn(Element.prototype, 'getBoundingClientRect').mockReturnValue({ width: 500, height: 600, top: 0, left: 0, right: 500, bottom: 600, x: 0, y: 0 })
    act(() => { window.dispatchEvent(new Event('resize')) })
    expect(focus).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(document.body)
  })

  it('moves focus after the user opens a span where the inspector covers the tree, without scrolling', async () => {
    narrow()
    const focus = vi.spyOn(HTMLElement.prototype, 'focus')
    render(<Recorded embedded/>)
    fireEvent.click(await row(REFUND))
    await waitFor(() => expect(document.activeElement).toBe(inspector()))
    expect(focus.mock.calls.every(([options]) => options?.preventScroll)).toBe(true)
  })

  it('starts from the given span, view and panes, and not from the URL', async () => {
    window.history.replaceState(null, '', `/#/projects/default/runs/${RUN}?span=${AGENT}&view=tree&spanSearch=nothing`)
    render(<Recorded embedded initial={{ span: REFUND, view: 'timeline', inspectorOpen: false, panelOpen: true }}/>)
    expect(await selected()).toBe(REFUND)
    expect(screen.getByRole('button', { name: 'Timeline' }).getAttribute('aria-pressed')).toBe('true')
    expect(screen.getByRole('searchbox', { name: 'Search loaded spans' }).value).toBe('')
    expect(inspector()).toBeNull()
    expect(panel()).toBeTruthy()
  })

  it('reports the selected span, at the start and after each choice', async () => {
    const onSelect = vi.fn()
    render(<Recorded embedded initial={{ span: REFUND }} onSelect={onSelect}/>)
    fireEvent.click(await row(AGENT))
    expect(onSelect.mock.calls).toEqual([[REFUND], [AGENT]])
  })

  it('starts with nothing selected and both side panes closed by default', async () => {
    render(<Recorded embedded/>)
    expect(await selected()).toBeUndefined()
    expect(inspector()).toBeNull()
    expect(panel()).toBeNull()
  })

  it.each([[undefined, 1], [2, 2], [3, 3]])('headingLevel %s names the run in an h%i', async (headingLevel, level) => {
    render(<Recorded embedded headingLevel={headingLevel}/>)
    expect(await screen.findByRole('heading', { name: 'acme-support', level })).toBeTruthy()
    expect(screen.queryAllByRole('heading', { level: 1 })).toHaveLength(level === 1 ? 1 : 0)
  })

  it('two instances share no selection, widths, investigation or element ids', async () => {
    const user = userEvent.setup()
    const { container } = render(<><Recorded name="one" embedded/><Recorded name="two" embedded/></>)
    const one = within(screen.getByRole('region', { name: 'one' })), two = within(screen.getByRole('region', { name: 'two' }))
    await user.click(await row(REFUND, one))
    expect(await selected(one)).toBe(REFUND)
    expect(await selected(two)).toBeUndefined()
    await user.click(await row(AGENT, two))
    expect(await selected(one)).toBe(REFUND)

    const width = scope => scope.getByRole('separator', { name: 'Resize span inspector' }).getAttribute('aria-valuenow')
    const before = width(two)
    expect(width(one)).toBe(before)
    fireEvent.keyDown(one.getByRole('separator', { name: 'Resize span inspector' }), { key: 'ArrowLeft' })
    expect(width(one)).not.toBe(before)
    expect(width(two)).toBe(before)

    await user.click(one.getByRole('button', { name: 'Investigate' }))
    expect(await one.findByText('1 failure')).toBeTruthy()
    expect(panel(two)).toBeNull()
    await user.click(two.getByRole('button', { name: 'Read again' }))
    expect(two.getByRole('button', { name: 'Investigate' })).toBeTruthy()

    const ids = [...container.querySelectorAll('[id]')].map(element => element.id)
    expect(new Set(ids).size).toBe(ids.length)
  })

  it('widths start from the default again in a later instance', async () => {
    const user = userEvent.setup()
    const divider = () => screen.getByRole('separator', { name: 'Resize span inspector' })
    const first = render(<Recorded embedded/>)
    await user.click(await row(REFUND))
    const before = divider().getAttribute('aria-valuenow')
    fireEvent.keyDown(divider(), { key: 'ArrowLeft' })
    expect(divider().getAttribute('aria-valuenow')).not.toBe(before)
    first.unmount()
    render(<Recorded embedded/>)
    await user.click(await row(REFUND))
    expect(divider().getAttribute('aria-valuenow')).toBe(before)
  })
})

describe('demo state', () => {
  const OUTPUT = { field: 'output_payload', key: null, eventIndex: null, quote: APPROVED }
  const FINDING = { span: REFUND, panelOpen: true }, PROOF = { span: REPLY, panelOpen: true, cite: OUTPUT }
  const pressed = name => screen.getByRole('button', { name }).getAttribute('aria-pressed')
  const formatOf = label => within(within(inspector()).getByRole('region', { name: label })).getByRole('button', { name: 'Raw' }).getAttribute('aria-pressed')
  const settle = () => act(async () => { await new Promise(resolve => setTimeout(resolve, 60)) })

  it.each(['wide', 'narrow'])('shows each state the parent sets, moves no focus, scrolls no page and leaves the URL alone (%s)', async size => {
    if (size === 'narrow') narrow()
    const { hash } = window.location, { length } = window.history
    const replace = vi.spyOn(window.history, 'replaceState'), focus = vi.spyOn(HTMLElement.prototype, 'focus')
    const scrollTo = vi.spyOn(window, 'scrollTo').mockImplementation(() => {}), intoView = vi.spyOn(Element.prototype, 'scrollIntoView')
    const { rerender } = render(<Recorded embedded investigated demo={{ span: AGENT }}/>)
    expect(await selected()).toBe(AGENT)
    expect(inspector()).toBeTruthy()
    expect(panel()).toBeNull()
    rerender(<Recorded embedded investigated demo={{ span: REFUND, tab: 'Errors' }}/>)
    expect(await within(inspector()).findByRole('tab', { name: /Errors/, selected: true })).toBeTruthy()
    rerender(<Recorded embedded investigated demo={{ span: REFUND, format: 'Raw' }}/>)
    await settle()
    expect(formatOf('Result')).toBe('true')
    rerender(<Recorded embedded investigated demo={FINDING}/>)
    expect(await within(panel()).findByText('1 failure')).toBeTruthy()
    rerender(<Recorded embedded investigated demo={PROOF}/>)
    expect(await selected()).toBe(REPLY)
    await waitFor(() => expect(inspector().querySelector('.cited-quote')?.textContent).toBe(APPROVED))
    rerender(<Recorded embedded investigated demo={{ view: 'timeline' }}/>)
    expect(pressed('Timeline')).toBe('true')
    expect(await selected()).toBeUndefined()
    expect(inspector()).toBeNull()
    expect(panel()).toBeNull()
    await settle()
    for (const spy of [focus, scrollTo, intoView, replace]) expect(spy).not.toHaveBeenCalled()
    expect(document.activeElement).toBe(document.body)
    expect([window.location.hash, window.history.length]).toEqual([hash, length])
  })

  it('keeps what the visitor did until the parent sets a new state', async () => {
    const user = userEvent.setup(), demo = { span: REFUND, inspectorOpen: true }
    const { rerender } = render(<Recorded embedded investigated demo={demo}/>)
    await user.click(await row(AGENT))
    await user.click(screen.getByRole('button', { name: 'Timeline' }))
    rerender(<Recorded embedded investigated demo={demo}/>)
    await user.click(screen.getByRole('button', { name: 'Read again' }))
    await settle()
    expect(await selected()).toBe(AGENT)
    expect(pressed('Timeline')).toBe('true')
    rerender(<Recorded embedded investigated demo={{ ...demo }}/>)
    expect(await selected()).toBe(REFUND)
    expect(pressed('Tree')).toBe('true')
  })

  it('takes no focus when it reopens a panel the visitor had opened and closed', async () => {
    const user = userEvent.setup()
    const { rerender } = render(<Recorded embedded investigated demo={{ span: REFUND }}/>)
    await user.click(await screen.findByRole('button', { name: /^Investigation ·/ }))
    expect(document.activeElement).toBe(panel())
    await user.click(within(panel()).getByRole('button', { name: 'Close investigation' }))
    const before = document.activeElement
    rerender(<Recorded embedded investigated demo={{ ...FINDING }}/>)
    expect(panel()).toBeTruthy()
    expect(document.activeElement).toBe(before)
  })

  it('is ignored outside embedded mode', async () => {
    render(<TooltipProvider><Recorded cache={new Map()} demo={FINDING}/></TooltipProvider>)
    expect(await selected()).toBeUndefined()
    expect(panel()).toBeNull()
  })
})

describe('not embedded', () => {
  it('still writes the URL and the cache', async () => {
    window.history.replaceState(null, '', `/#/projects/default/runs/${RUN}`)
    const changed = vi.fn(), cache = new Map(), user = userEvent.setup()
    window.addEventListener('hashchange', changed)
    render(<TooltipProvider><Recorded cache={cache}/></TooltipProvider>)
    await user.click(await row(REFUND))
    expect(window.location.hash).toBe(`#/projects/default/runs/${RUN}?span=${REFUND}`)
    await user.click(screen.getByRole('button', { name: 'Timeline' }))
    await user.click(screen.getByRole('button', { name: 'Focus errors' }))
    await user.click(within(inspector()).getByRole('button', { name: 'Close span inspector' }))
    window.removeEventListener('hashchange', changed)
    const query = new URLSearchParams(window.location.hash.split('?')[1])
    expect(Object.fromEntries(query)).toEqual({ span: REFUND, view: 'timeline', spanStatus: 'ERROR', panel: 'closed' })
    expect(changed).toHaveBeenCalled()
    expect(cache.get(`default/${RUN}`).selected).toBe(REFUND)
  })

  it('still focuses an inspector that covers the tree on mount', async () => {
    narrow()
    const cache = new Map([[`default/${RUN}`, { selected: REFUND, active: REFUND, open: true }]])
    render(<TooltipProvider><Recorded cache={cache}/></TooltipProvider>)
    await waitFor(() => expect(inspector() && document.activeElement).toBe(inspector()))
  })
})

describe('the recorded run through the real adapters', () => {
  it('shows 8 spans with issue_refund as the error', async () => {
    render(<Recorded embedded/>)
    const rows = (await tree()).querySelectorAll('[role="treeitem"]')
    expect(rows).toHaveLength(8)
    expect([...rows].filter(item => item.querySelector('[data-state="ERROR"]')).map(item => item.dataset.spanId)).toEqual([REFUND])
    expect((await row(REFUND)).getAttribute('aria-label')).toContain('issue_refund')
    expect((await row(ROOT)).getAttribute('aria-label')).toContain('acme-support')
  })

  it('Investigate finds 1 failure in under a second, and its Output proof opens and marks the reply', async () => {
    const user = userEvent.setup()
    render(<Recorded embedded pollMs={300}/>)
    await tree()
    await user.click(await screen.findByRole('button', { name: 'Investigate' }))
    expect(await within(panel()).findByText('Investigating…')).toBeTruthy()
    expect(await within(panel()).findByText('1 failure', {}, { timeout: 1000 })).toBeTruthy()
    const proof = within(within(panel()).getByRole('list', { name: 'Proof' })).getByText('Output').closest('button')
    await user.click(proof)
    expect(await selected()).toBe(REPLY)
    expect((await row(REPLY)).getAttribute('aria-label')).toContain('messages.create')
    await waitFor(() => expect(inspector().querySelector('.cited-quote')?.textContent).toBe(APPROVED))
  })
})
