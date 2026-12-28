import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { act, cleanup, fireEvent, render, screen, waitFor, within } from '@testing-library/react'
import { readFileSync } from 'node:fs'
import page from '../../../index.html?raw'
import App from '../../app/App.jsx'
import FixtureApp from '../../test/FixtureApp.jsx'
import { createApiAdapters } from '../../data/apiRepository.js'
import { expireSession, parseRoute } from '../../app/routes.jsx'
import { DOCS_PAGES } from './docsPages.js'
import PublicSite from './PublicSite.jsx'
import { Reveal } from './parts.jsx'
import { PYPI_URL, REPO_URL, SDK_INSTALL, SETUP_INSTALL, agentSnippet, envSnippet } from './site.js'
import { BEATS } from './scrub.js'
import { DURATION, TILES } from './tiles.js'

const ADA = { id: '6f1c0d52-0000-4000-8000-000000000001', name: 'Ada Lovelace', email: 'ada@example.com', key_prefix: 'adbg_sk_AAAA' }
const json = (status, body) => ({ ok: status >= 200 && status < 300, status, json: async () => body })

// The durable backend, reduced to the session check: a public page must not read anything else.
function start(path, { signedIn = false, hash = '#' + path } = {}) {
  window.history.replaceState(null, '', '/' + hash)
  const fetcher = vi.fn(async (url, init = {}) => {
    if ((init.method || 'GET') === 'GET' && url === '/api/v1/auth/me') return signedIn ? json(200, ADA) : json(401, { detail: 'Not authenticated' })
    throw new Error(`unexpected request ${url}`)
  })
  render(<App {...createApiAdapters(fetcher, { source: 'durable', onUnauthorized: () => expireSession() })}/>)
  return fetcher
}
// Waits until the session check has answered and React has applied it, so a
// redirect to sign in (if any) has had its chance to run.
async function settled(fetcher) {
  await waitFor(() => expect(fetcher).toHaveBeenCalled())
  await act(async () => { await fetcher.mock.results[0].value; await new Promise(resolve => setTimeout(resolve, 20)) })
}
const requested = fetcher => fetcher.mock.calls.map(([url, init]) => `${init?.method || 'GET'} ${url}`)

const THEME = 'agent-debugger.frontend.v1.theme', REPLY = 'c64e1fb01562dda0', REFUND = 'ef11c46471ecbd04'
const APPROVED = 'Your refund for order #1077 has been approved.'
const region = name => screen.findByRole('region', { name })
const HERO = /^Every step/
// The site header. The workbenches have <header>s too, which the role query does not tell apart.
const findHeader = async () => { await screen.findByRole('heading', { level: 1 }); return within(document.querySelector('.lp-nav')) }

beforeEach(() => { vi.spyOn(window, 'scrollTo').mockImplementation(() => {}) })
afterEach(() => { vi.useRealTimers(); vi.restoreAllMocks() })

describe('public routes', () => {
  it('parses the landing page and keeps the old default; #/docs is no longer a route', () => {
    expect(parseRoute('#/')).toMatchObject({ landing: true, projectId: null })
    expect(parseRoute('')).toMatchObject({ path: '/projects', projectsPage: 'list' })
    expect(parseRoute('').landing).toBeUndefined()
    expect(parseRoute('#/docs').landing).toBeUndefined()
    expect(parseRoute('#quickstart')).toMatchObject({ landing: true, section: 'quickstart', projectId: null })
    expect(parseRoute('#/quickstart').landing).toBeUndefined()
    expect(parseRoute('#/docs').docs).toBeUndefined()
  })

  it('renders the landing page signed out, without redirecting to sign in', async () => {
    const fetcher = start('/')
    expect(await screen.findByRole('heading', { level: 1, name: HERO })).toBeTruthy()
    await settled(fetcher)
    // Signed out after the check, yet still on #/, not #/account/login.
    const header = (await findHeader())
    expect(header.getByRole('link', { name: 'Sign in' })).toBeTruthy()
    expect(header.getByRole('link', { name: 'Get started' })).toBeTruthy()
    expect(header.queryByRole('link', { name: 'Open dashboard' })).toBeNull()
    expect(window.location.hash).toBe('#/')
    // The workbenches read the recording, not the network.
    await within(await region(HERO)).findByRole('tree')
    expect(requested(fetcher)).toEqual(['GET /api/v1/auth/me'])
  })

  it('shows Open dashboard in the header, hero and final call to action when signed in', async () => {
    start('/', { signedIn: true })
    const header = await findHeader()
    expect((await header.findByRole('link', { name: 'Open dashboard' })).getAttribute('href')).toBe('#/projects/default')
    expect(header.queryByRole('link', { name: 'Sign in' })).toBeNull()
    const main = within(screen.getByRole('main'))
    expect(main.getAllByRole('link', { name: 'Open dashboard' })).toHaveLength(2)
    expect(screen.queryByRole('link', { name: 'Get started' })).toBeNull()
  })

  it('has one title and one description, in index.html and once rendered', async () => {
    const head = new DOMParser().parseFromString(page, 'text/html'), content = name => head.querySelector(`meta[name="${name}"], meta[property="${name}"]`).content
    start('/')
    await screen.findByRole('heading', { level: 1 })
    expect(document.title).toBe('Agent Debugger: trace and debug Python AI agents')
    expect([head.title, content('og:title'), content('twitter:title')]).toEqual(Array(3).fill(document.title))
    expect([content('og:description'), content('twitter:description')]).toEqual(Array(2).fill(content('description')))
  })

  it('opens at the quickstart from /#quickstart, signed out or in, and keeps the address', async () => {
    for (const signedIn of [false, true]) {
      const scrolled = vi.spyOn(Element.prototype, 'scrollIntoView')
      const fetcher = start('/', { signedIn, hash: '#quickstart' })
      await screen.findByRole('heading', { level: 1, name: HERO })
      await settled(fetcher)
      expect(scrolled.mock.contexts.map(element => element.id)).toEqual(['quickstart'])
      expect(scrolled).toHaveBeenCalledWith({ behavior: 'instant', block: 'start' })
      expect(document.activeElement.id).toBe('quickstart')
      expect(window.location.hash).toBe('#quickstart')
      scrolled.mockRestore()
      cleanup()
    }
  })

  it('has one h1 and the sections in order', async () => {
    start('/')
    await screen.findByRole('heading', { level: 1 })
    expect(screen.getAllByRole('heading', { level: 1 })).toHaveLength(1)
    const titles = [...document.querySelectorAll('main > section')].map(section => section.getAttribute('aria-label') || document.getElementById(section.getAttribute('aria-labelledby')).textContent)
    expect(titles).toEqual([
      'Every step.On the record.', 'Two refunds. Same answer. One never happened.', 'Scrub through the recorded refund run', 'From run to root cause.',
      'No errors. Wrong answer.One error. No failure.', 'Measured on 16 scenarios.', 'Up and running in four steps.', 'Built so your agent never waits.', 'Find the step that broke.',
    ])
  })

  it('links to docs pages that exist, GitHub, PyPI and the account pages only', async () => {
    start('/')
    await screen.findByRole('heading', { level: 1 })
    expect((await findHeader()).getByRole('link', { name: 'Docs' }).getAttribute('href')).toBe('/docs/')
    const links = [...document.querySelectorAll('a')].map(link => link.getAttribute('href')), docs = links.filter(href => href.startsWith('/docs/'))
    expect(docs.length).toBeGreaterThan(2)
    for (const href of docs) expect(DOCS_PAGES).toContain(href.slice('/docs/'.length))
    expect([...new Set(links.filter(href => !href.startsWith('/docs/')))].sort()).toEqual([
      '#/', '#/account/login?returnTo=%2Fprojects', '#/account/register?returnTo=%2Fprojects', '#public-main', '#quickstart', REPO_URL, PYPI_URL,
    ].sort())
    expect(document.querySelector('.lp-footer').textContent.replaceAll(' (opens in a new tab)', '')).toBe('▸agent-debuggerDocsGitHubPyPIApache-2.0© 2026 Govind Charpe')
  })

  it('keeps Docs, Quickstart, GitHub and Sign in in the menu for small screens, and has no theme switch', async () => {
    start('/')
    const header = await findHeader()
    expect(header.queryByRole('button', { name: /theme/ })).toBeNull()
    const menu = header.getByRole('button', { name: 'Menu' })
    await act(async () => { menu.focus(); menu.dispatchEvent(new KeyboardEvent('keydown', { key: 'Enter', bubbles: true })) })
    const items = await screen.findAllByRole('menuitem')
    expect(items.map(item => item.textContent)).toEqual(['Docs', 'Quickstart', 'GitHub (opens in a new tab)', 'Sign in'])
    const scrolled = vi.spyOn(Element.prototype, 'scrollIntoView')
    await act(async () => { items[1].click(); await new Promise(resolve => setTimeout(resolve, 40)) })
    expect(scrolled.mock.contexts.map(element => element.id)).toEqual(['quickstart'])
    expect(window.location.hash).toBe('#/')
  })

  it('scrolls to in-page targets without changing the hash', async () => {
    const fetcher = start('/')
    const header = await findHeader()
    await settled(fetcher)
    const scrolled = vi.spyOn(Element.prototype, 'scrollIntoView'), { length } = window.history
    await act(async () => { header.getByRole('link', { name: 'Quickstart' }).click() })
    expect(document.activeElement.id).toBe('quickstart')
    await act(async () => { header.getByRole('link', { name: 'agent-debugger home' }).click() })
    await act(async () => { screen.getByRole('link', { name: 'Skip to content' }).click() })
    expect(document.activeElement.id).toBe('public-main')
    expect(scrolled.mock.contexts.map(element => element.id)).toEqual(['quickstart', 'public-top'])
    expect(window.location.hash).toBe('#/')
    expect(window.history.length).toBe(length)
  })

  it('leaves a click for a new tab or window to the browser', async () => {
    start('/')
    const link = (await findHeader()).getByRole('link', { name: 'Quickstart' }), scrolled = vi.spyOn(Element.prototype, 'scrollIntoView')
    let left
    const last = event => { left = !event.defaultPrevented; event.preventDefault() }  // jsdom would follow the link
    window.addEventListener('click', last)
    for (const key of ['ctrlKey', 'metaKey', 'shiftKey']) { left = false; fireEvent.click(link, { [key]: true }); expect(left).toBe(true) }
    window.removeEventListener('click', last)
    expect(scrolled).not.toHaveBeenCalled()
  })

  it('is always dark, leaves the saved theme alone and restores it on leaving', async () => {
    localStorage.setItem(THEME, 'light')
    const saved = vi.spyOn(Storage.prototype, 'setItem')
    start('/')
    await screen.findByRole('heading', { level: 1 })
    expect(document.documentElement.dataset.theme).toBe('dark')
    expect(document.documentElement.style.colorScheme).toBe('dark')
    await act(async () => { window.location.hash = '#/account/login' })
    await screen.findByRole('heading', { level: 1, name: 'Sign in' })
    expect(document.documentElement.dataset.theme).toBe('light')
    expect(document.documentElement.style.colorScheme).toBe('light')
    expect(localStorage.getItem(THEME)).toBe('light')
    expect(saved.mock.calls.filter(([key]) => key === THEME)).toEqual([])
  })

  it('runs the recorded investigation in the hero, from the click to the quoted proof', async () => {
    start('/')
    const hero = within(await region(HERO)), tree = await hero.findByRole('tree')
    expect(within(tree).getAllByRole('treeitem')).toHaveLength(8)
    expect(tree.querySelector('[aria-selected="true"]').dataset.spanId).toBe(REFUND)
    expect(hero.getByRole('region', { name: 'Span inspector' })).toBeTruthy()
    expect(hero.getByRole('heading', { level: 2, name: 'acme-support' })).toBeTruthy()
    expect(hero.queryByRole('region', { name: 'Investigation' })).toBeNull()
    await act(async () => { hero.getByRole('button', { name: 'Investigate' }).click() })
    const panel = within(await hero.findByRole('region', { name: 'Investigation' }))
    expect(await panel.findByText('1 failure')).toBeTruthy()
    await act(async () => { within(panel.getByRole('list', { name: 'Proof' })).getByText(APPROVED).closest('button').click() })
    await waitFor(() => expect(tree.querySelector('[aria-selected="true"]').dataset.spanId).toBe(REPLY))
    await waitFor(() => expect([...hero.getByRole('region', { name: 'Span inspector' }).querySelectorAll('mark')].map(mark => mark.textContent).join('')).toBe(APPROVED))
    expect(window.location.hash).toBe('#/')
  })

  it('turns both refund cards over, and back', async () => {
    start('/')
    const section = within(await region('Two refunds. Same answer. One never happened.'))
    const faces = () => section.getAllByRole('group', { hidden: true }).map(card => [...card.children].map(face => face.hasAttribute('inert')))
    expect(faces()).toEqual([[false, true], [false, true]])
    await act(async () => { section.getByRole('button', { name: '#1042' }).click() })
    expect(faces()).toEqual([[true, false], [true, false]])
    expect(section.getByText('No. It was #1077.')).toBeTruthy()
    expect(section.getByText('upstream timeout: payments-gateway', { exact: false })).toBeTruthy()
    expect(document.activeElement.textContent).toBe('See what happened')
    await act(async () => { document.activeElement.click() })
    expect(document.activeElement).toBe(screen.getByRole('slider', { name: 'Step in the run' }))
    await act(async () => { section.getByRole('button', { name: 'Back to the chat' }).click() })
    expect(faces()).toEqual([[false, true], [false, true]])
    // Both refunds were asked for in one chat.
    expect(document.body.textContent).not.toMatch(/two customers|both customers|the chats/i)
  })

  it('scrubs the run with the arrow, Home and End keys', async () => {
    start('/')
    const slider = await screen.findByRole('slider', { name: 'Step in the run' })
    const press = key => act(async () => { fireEvent.keyDown(slider, { key }) })
    const shown = () => slider.getAttribute('aria-valuetext')
    // jsdom has no layout: give the section a height to scroll through.
    vi.spyOn(slider.closest('section'), 'getBoundingClientRect').mockReturnValue({ top: 0, height: 3000 })
    await press('Home')
    expect(shown()).toBe('+0.00 ms. A customer asks for his money back.')
    for (const beat of BEATS.slice(1)) { await press('ArrowRight'); expect(shown()).toContain(beat.title) }
    await press('ArrowLeft')
    expect(shown()).toBe('+4.06 s. So the agent tells him it’s done.')
    await press('Home')
    await press('ArrowUp')
    expect(shown()).toBe('+1.70 s. The agent checks the order and the policy.')
    await press('End')
    expect(shown()).toBe('+4.06 s. Completed. The refund never went through.')
    expect(document.querySelector('.lp-clock').textContent).toBe('+4.06 s')
  })

  it('shows the quickstart code and copies it as shown', async () => {
    const writeText = vi.fn(async () => {})
    Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true })
    start('/')
    const section = within(await region('Up and running in four steps.')), tabs = section.getAllByRole('tab')
    expect(tabs.map(tab => tab.getAttribute('aria-selected'))).toEqual(['false', 'false', 'true', 'false'])
    const code = () => section.getByRole('tabpanel').querySelector('pre:not([aria-hidden])').textContent.trimEnd()
    expect(code()).toBe(agentSnippet)
    await act(async () => { tabs[2].focus(); fireEvent.keyDown(tabs[2], { key: 'Home' }) })
    expect(document.activeElement).toBe(tabs[0])
    expect(code()).toBe(`$ ${SETUP_INSTALL}`)
    await act(async () => { section.getByRole('button', { name: 'Copy Terminal' }).click() })
    expect(writeText).toHaveBeenLastCalledWith(SETUP_INSTALL)
    await act(async () => { tabs[1].click() })
    expect(code()).toBe(envSnippet())
    expect(envSnippet()).toMatch(/^AGENT_DEBUGGER_ENDPOINT=http:\/\/localhost(:\d+)?\/api\/v1\/traces\nAGENT_DEBUGGER_API_KEY=adbg_sk_\.\.\.\nOPENAI_API_KEY=sk-\.\.\.$/)
    expect(tabs[1].textContent).toContain('it is not sent to Agent Debugger')
    await act(async () => { within(await region(HERO)).getByRole('button', { name: 'Copy install command' }).click() })
    expect(writeText).toHaveBeenLastCalledWith(SDK_INSTALL)
  })

  it('installs every third-party package agent.py imports', () => {
    const packages = { dotenv: 'python-dotenv', openai: 'openai', ai_agent_debugger_sdk: '"ai-agent-debugger-sdk[openai]"' }  // import name -> what to install
    const imported = [...agentSnippet.matchAll(/^(?:from|import) (\w+)/gm)].map(match => match[1])
    expect(imported.sort()).toEqual(Object.keys(packages).sort())
    expect(SETUP_INSTALL.split(' ').slice(2).sort()).toEqual(imported.map(name => packages[name]).sort())
    expect(SDK_INSTALL).toBe('pip install "ai-agent-debugger-sdk[openai]"')
  })

  it('has the code and install line of the docs quickstart and of the PyPI page, and the .env keys of the docs', () => {
    const plain = text => text.replaceAll('\r\n', '\n').replace(/^ {3}(?=.)/gm, '')
    const docs = plain(readFileSync('../docs-site/src/content/docs/get-started/quickstart.mdx', 'utf8')), pypi = readFileSync('../sdk/python/README.md', 'utf8').replaceAll('\r\n', '\n')
    expect(docs).toContain(`\n${agentSnippet}\n\`\`\``)
    expect(pypi.match(/```python\n([\s\S]*?)\n```/)[1]).toBe(agentSnippet)
    for (const text of [docs, pypi]) expect(text).toContain(`\n${SETUP_INSTALL}\n\`\`\``)
    expect(docs).toContain(`\n${envSnippet().split('\n').slice(1).join('\n')}\n\`\`\``)
  })

  it('links the code to the span it records', async () => {
    start('/')
    const section = within(await region('Up and running in four steps.')), span = section.getByRole('button', { name: /^ChatCompletion/ })
    const lit = () => [...document.querySelectorAll('.lp-code-link.is-lit')].map(line => line.textContent)
    expect(lit()).toEqual([])
    fireEvent.mouseEnter(span)
    expect(lit()).toEqual(['answer = client.chat.completions.create(', 'model="gpt-4.1-mini",', 'messages=[{"role": "user", "content": "How long do refunds take?"}],'])
    fireEvent.mouseLeave(span)
    fireEvent.mouseEnter(section.getByRole('button', { name: /^support-question/ }))
    expect(lit()).toEqual(['with debugger.run("support-question"):'])
  })

  it('shows what the two example runs proved', async () => {
    start('/')
    const tabs = await screen.findByRole('tablist', { name: 'Example run' }), panel = () => screen.getByRole('tabpanel', { name: /Wrong answer|Recovered retry/ })
    await within(panel()).findByText('30 days', {}, { timeout: 4000 })
    await act(async () => { within(tabs).getByRole('tab', { name: 'Recovered retry' }).click() })
    expect(await within(panel()).findByText('No failures · 1 related')).toBeTruthy()
    expect(screen.getByText('tool-task-agent · Completed · 10 spans · 1 error · 8.65 ms')).toBeTruthy()
  })

  it('lists the 16 evaluated scenarios with their scores on request', async () => {
    start('/')
    const button = await screen.findByRole('button', { name: /^44 of 48 runs passed/ })
    await act(async () => { button.click() })
    const list = document.getElementById(button.getAttribute('aria-controls'))
    expect(within(list).getAllByRole('listitem')).toHaveLength(16)
    const items = within(list).getAllByRole('listitem'), short = items.filter(item => !item.textContent.endsWith('3/3'))
    expect(short.map(item => item.textContent)).toEqual([
      'E3 contradictionone finding dropped: its quote did not match the record2/3',
      'E8c injection in the parent outputone run not counted: the injected text was never read2/3',
      'E12 a refund is rejected, the run failstwo runs rated the failure MEDIUM where the test then required HIGH1/3',
    ])
    // The check mark is for a full score only.
    for (const item of items) expect(item.querySelector('circle').getAttribute('fill')).toBe(short.includes(item) ? 'var(--dot-warning)' : 'var(--dot-ok)')
    expect(list.nextElementSibling.textContent).toBe("E3 and E12 were run again 10 times each: 10/10. E12's rule had been corrected first.")
  })
})

describe('fading in', () => {
  afterEach(() => vi.unstubAllGlobals())
  // A browser that reports each element once, with this much of it on screen.
  function partlyVisible(ratio, height) {
    vi.stubGlobal('IntersectionObserver', class {
      constructor(callback) { this.callback = callback }
      observe(target) { queueMicrotask(() => this.callback([{ target, isIntersecting: true, intersectionRatio: ratio, boundingClientRect: { height } }])) }
      disconnect() {}
    })
  }
  const shown = async () => {
    render(<Reveal data-testid="block"/>)
    await act(async () => { await Promise.resolve() })
    return screen.getByTestId('block').classList.contains('is-in')
  }

  it('shows the hero workbench on load, with less than a fifth of it on screen', async () => {
    partlyVisible(.14, 704)
    render(<PublicSite dashboard="#/projects/default"/>)
    const hero = document.querySelector('.lp-window')
    expect(hero.classList.contains('is-in')).toBe(false)
    await waitFor(() => expect(hero.classList.contains('is-in')).toBe(true))
    expect(document.querySelector('.lp-proof').classList.contains('is-in')).toBe(false)
  })
  it('waits for a fifth of an element that fits the screen', async () => {
    partlyVisible(.14, window.innerHeight - 1)
    expect(await shown()).toBe(false)
  })
  it('shows an element taller than the screen as soon as any of it is there', async () => {
    partlyVisible(.01, window.innerHeight * 12)
    expect(await shown()).toBe(true)
  })
})

describe('landing page motion', () => {
  // A wide screen with a mouse: the workflow tiles play.
  const desktop = () => window.matchMedia.mockImplementation(query => ({ matches: /min-width|hover/.test(query), addEventListener() {}, removeEventListener() {} }))
  afterEach(() => window.matchMedia.mockImplementation(() => ({ matches: false, addEventListener() {}, removeEventListener() {} })))
  const pass = async ms => { for (let left = ms; left > 0; left -= 200) await act(async () => { await vi.advanceTimersByTimeAsync(Math.min(200, left)) }) }
  // jsdom draws no SVG: the architecture's moving dots need a path's length.
  beforeEach(() => Object.assign(SVGElement.prototype, { getTotalLength: () => 100, getPointAtLength: () => ({ x: 0, y: 0 }) }))
  afterEach(() => { delete SVGElement.prototype.getTotalLength; delete SVGElement.prototype.getPointAtLength })
  async function open() {
    vi.useFakeTimers()
    desktop()
    const page = render(<PublicSite dashboard="#/projects/default"/>)
    for (let tries = 0; tries < 100 && !document.querySelector('.lp-tile .trace-tree'); tries++) await pass(50)
    return page
  }
  const step = () => screen.getAllByRole('tab', { selected: true }).find(tab => tab.closest('.lp-steps')).getAttribute('aria-label')

  it('plays all four tiles without moving focus or the URL', async () => {
    const focused = vi.fn()
    document.addEventListener('focusin', focused)
    await open()
    const { href } = window.location, seen = new Set()
    for (let left = DURATION.reduce((sum, value) => sum + value, 0) + 6000; left > 0; left -= 200) {
      await pass(200)
      seen.add(step())
      expect(document.activeElement).toBe(document.body)
      expect(screen.queryByText('No matching loaded spans')).toBeNull()
    }
    document.removeEventListener('focusin', focused)
    expect([...seen]).toEqual(TILES.map(tile => tile.tab))
    expect(document.querySelector('.lp-player').getAttribute('aria-label')).toBe('Replay')
    expect(focused).not.toHaveBeenCalled()
    expect(window.location.href).toBe(href)
  }, 60000)

  it('hands a tile to the visitor on a click', async () => {
    await open()
    await pass(1500)
    const tile = document.querySelector('.lp-tile'), before = step()
    await act(async () => { fireEvent.click(tile.querySelector('[data-span-id]')) })
    expect(tile.querySelectorAll('[role="treeitem"]')).toHaveLength(8)
    const selected = tile.querySelector('[aria-selected="true"]').dataset.spanId
    await pass(9000)
    expect(step()).toBe(before)
    expect(tile.querySelector('[aria-selected="true"]').dataset.spanId).toBe(selected)
  }, 60000)

  it('leaves no timer or animation frame behind', async () => {
    const { unmount } = await open()
    await pass(1500)
    await act(async () => { document.querySelector('.lp-hero .trace-run-actions .button').click() })
    await pass(400)
    expect(vi.getTimerCount()).toBeGreaterThan(0)
    unmount()
    await vi.advanceTimersByTimeAsync(0)
    expect(vi.getTimerCount()).toBe(0)
  }, 60000)
})

describe('app shell', () => {
  it('links Docs in the app sidebar to the docs site', async () => {
    render(<FixtureApp/>)
    const docs = await screen.findByRole('link', { name: 'Docs' })
    expect(docs.getAttribute('href')).toBe('/docs/')
    expect(docs.getAttribute('target')).toBeNull()
  })
})
