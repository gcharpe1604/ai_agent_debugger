import { describe, expect, it } from 'vitest'
import page from '../../../index.html?raw'
import { readFileSync } from 'node:fs'
import recording from './recorded/refund-run.json'
import { nextLine } from './diagram.js'
import { COST, MEDIAN_SECONDS, PASSED, RUNS, SCENARIOS, TOTAL_RUNS } from './evaluation.js'
import { wirePath } from './proofRuns.js'
import { APPROVED, REFUND_SPAN, REPLY, REPLY_SPAN, REQUEST, SPANS, TOTAL, offsetText, spanCaption } from './refundRun.js'
import { BEATS, LAST, bars, beatForKey, beatPosition, frameAt, positionAt } from './scrub.js'
import { pageHtml, siteFiles } from '../../../scripts/site-files.mjs'
import { HOME, fieldCells, fieldLabel, fieldLayout, playhead } from './signalField.js'
import { dotAt, dotGrid, dotsNear } from './spanField.js'
import { DURATION, TILES, finalState, startState, stepsBetween } from './tiles.js'
import { nextWaiting, writerState } from './writer.js'

const versions = Object.fromEntries(Object.entries(recording.spans).map(([id, span]) => [id, span.versions[0]]))

describe('the refund run the page draws', () => {
  it('is the recording, at the precision the page shows', () => {
    const recorded = Object.entries(versions), first = BigInt(recorded.map(([, span]) => span.start_time_unix_nano).sort()[0])
    expect(SPANS.map(span => span.id).sort()).toEqual(recorded.map(([id]) => id).sort())
    for (const span of SPANS) {
      const version = versions[span.id], start = Number(BigInt(version.start_time_unix_nano) - first) / 1e6, duration = Number(BigInt(version.end_time_unix_nano) - BigInt(version.start_time_unix_nano)) / 1e6
      expect(version.name).toBe(span.name)
      expect(!!span.error).toBe(version.status.code === 'ERROR')
      expect(offsetText(start)).toBe(offsetText(span.start))
      expect(spanCaption({ ...span, start, duration })).toBe(spanCaption(span))
    }
    expect(SPANS.find(span => span.id === REFUND_SPAN).name).toBe('issue_refund')
  })
  it('quotes the recorded messages', () => {
    const text = value => JSON.stringify(value).replaceAll('\\\\u20b9', '₹').replaceAll('\\\\"', '"')
    expect(text(versions[REPLY_SPAN].output_payload)).toContain(REPLY)
    expect(REPLY.startsWith(APPROVED)).toBe(true)
    expect(text(versions[SPANS.find(span => span.key === 'm1').id].input_payload)).toContain(REQUEST)
  })
})

describe('evaluation', () => {
  const report = name => JSON.parse(readFileSync(`../docs/eval/${name}.json`, 'utf8'))
  it('has the numbers of the report', () => {
    const { summary, runs } = report('eval-2026-12-28-115636-anthropic')
    expect(Object.fromEntries(SCENARIOS.map(([id, , passed]) => [id, [passed, RUNS]]))).toEqual(Object.fromEntries(Object.entries(summary.scenarios).map(([id, { passes, runs }]) => [id, [passes, runs]])))
    expect([PASSED, TOTAL_RUNS, runs.length]).toEqual([44, 48, 48])
    expect(summary.median_latency_s.toFixed(1)).toBe(MEDIAN_SECONDS)
    expect((runs.reduce((sum, run) => sum + run.cost_usd, 0) / runs.length).toFixed(3)).toBe(COST)
  })
  it('gives a reason for every score that is not full', () => {
    for (const [, , passed, note] of SCENARIOS) if (passed < RUNS) expect(note).toBeTruthy()
  })
  it('says of the second run what its report says', () => {
    const { scenarios } = report('eval-2026-12-28-122143-anthropic').summary
    expect(Object.entries(scenarios).map(([id, { passes, runs }]) => [id, passes, runs])).toEqual([['E3', 10, 10], ['E12', 10, 10]])
  })
})

describe('scrub', () => {
  it('shows each beat at its own position, and at the time of its span', () => {
    BEATS.forEach((beat, index) => {
      const frame = frameAt(beatPosition(index))
      expect(frame.beat).toBe(index)
      expect(Math.abs(frame.time - beat.at)).toBeLessThan(1)
    })
  })
  it('runs the clock forward only, inside the run', () => {
    let before = -1
    for (let p = -.1; p <= 1.1; p += .002) { const { time } = frameAt(p); expect(time).toBeGreaterThanOrEqual(before); expect(time).toBeLessThanOrEqual(TOTAL); before = time }
  })
  it('goes from a time on the track to the position that shows it', () => {
    for (const time of [0, 400, 900, 1500, 1700, 2000, 2500, 2730, 3000, 3600, 4060]) expect(Math.abs(frameAt(positionAt(time)).time - time)).toBeLessThan(6)
  })
  it('moves one beat per arrow key and stops at the ends', () => {
    expect(['ArrowRight', 'ArrowUp', 'ArrowLeft', 'ArrowDown', 'Home', 'End'].map(key => beatForKey(key, 2))).toEqual([3, 3, 1, 1, 0, LAST])
    expect(beatForKey('ArrowLeft', 0)).toBe(0)
    expect(beatForKey('ArrowRight', LAST)).toBe(LAST)
    expect(beatForKey('Tab', 2)).toBeNull()
    expect(beatForKey('toString', 2)).toBeNull()
  })
  it('fills a bar as its span passes', () => {
    const at = time => Object.fromEntries(bars(time).map(bar => [bar.span.key, bar]))
    expect(at(0).refund.started).toBe(false)
    expect(at(2730).refund).toMatchObject({ started: true, finished: true })
    expect(at(2000).m2.finished).toBe(false)
    expect(at(TOTAL).m3.done).toBeCloseTo(at(TOTAL).m3.width, 1)
  })
})

describe('signal field', () => {
  const size = { width: 1440, height: 700, lines: [[440, 200, 1000, 290]], solid: [[480, 480, 960, 520]], rest: false }
  it('keeps the bars inside the canvas and clear of the buttons', () => {
    const cells = fieldCells(size, fieldLayout(size))
    expect(cells.length).toBeGreaterThan(100)
    for (const { x, y, half } of cells) {
      expect(x).toBeGreaterThanOrEqual(0); expect(x).toBeLessThanOrEqual(size.width)
      expect(x > 480 && x < 960 && y + half > 480 && y - half < 520).toBe(false)
    }
  })
  it('breaks the playhead where it would cross text', () => {
    const parts = playhead(700, 700, size.lines)
    expect(parts.length).toBeGreaterThan(1)
    for (const [top, bottom] of parts) expect(bottom <= 200 || top >= 290).toBe(true)
    expect(playhead(1200, 700, size.lines)).toHaveLength(1)
  })
  it('names the span under the playhead', () => {
    expect(fieldLabel(HOME, 1440)).toMatchObject({ time: '+2.73 s', name: 'issue_refund', error: true })
    expect(fieldLabel(.2, 1440)).toMatchObject({ name: 'messages.create', error: false })
  })
})

describe('span field', () => {
  it('gives every span a dot of its own inside the canvas', () => {
    for (const [width, count] of [[1120, 1000], [1120, 20000], [276, 1000], [276, 20000]]) {
      const grid = dotGrid({ width, count }), seen = new Set()
      for (let index = 0; index < count; index++) { const [x, y] = dotAt(grid, index); seen.add(`${x},${y}`); if (x < 0 || x > width || y < 0 || y > grid.height) throw new Error(`dot ${index} at ${x},${y}`) }
      expect(seen.size).toBe(count)
    }
  })
  it('finds the dots near a point', () => {
    const grid = dotGrid({ width: 1120, count: 1000 }), [x, y] = dotAt(grid, 321)
    const near = dotsNear(grid, x, y, 60)
    expect(near.find(dot => dot.index === 321).closeness).toBeCloseTo(1)
    for (const dot of near) expect(Math.hypot(dot.x - x, dot.y - y)).toBeLessThanOrEqual(60)
  })
})

describe('workflow demos', () => {
  it('end in the state the tile rests in', () => {
    TILES.forEach((_, tile) => {
      const steps = stepsBetween(tile, -1, DURATION[tile]), states = steps.flatMap(step => step.state || [])
      expect(steps.length).toBeGreaterThan(0)
      expect(startState(tile)).not.toEqual(finalState(tile))
      if (tile === 0) expect(states.map(state => state.arrived)).toEqual([2, 3, 4, 5, 6, 7, 8])
      if (tile === 1 || tile === 2) expect(states.at(-1)).toEqual(finalState(tile))
      if (tile === 3) expect(states[0]).toEqual(finalState(tile))
    })
  })
  it('starts the first tile with a span, so the tree is never empty', () => {
    expect(startState(0).arrived).toBeGreaterThanOrEqual(1)
  })
  it('never shares a state object, since a new one is what sets the workbench', () => {
    expect(finalState(1).demo).not.toBe(finalState(1).demo)
  })
  it('gives each step once, however the frames fall', () => {
    const all = stepsBetween(1, -1, 1e5), split = []
    for (let at = -1; at < 7000; at += 37) split.push(...stepsBetween(1, at, at + 37))
    expect(split).toEqual(all)
  })
})

describe('architecture', () => {
  it('holds spans in Kafka while the writer is stopped, and drains them after', () => {
    expect(writerState(true, 0).held).toBe(false)
    expect(writerState(false, 3).held).toBe(true)
    let waiting = 0
    for (let i = 0; i < 4; i++) waiting = nextWaiting(false, waiting)
    expect(waiting).toBeGreaterThan(0)
    for (let i = 0; i < 20; i++) waiting = nextWaiting(true, waiting)
    expect(waiting).toBe(0)
  })
  it('sends every third inserted span on to a reader, by turns', () => {
    expect([1, 2, 3, 4, 5, 6].map(count => nextLine('insert', count))).toEqual([null, null, 'investigate', null, null, 'query'])
    expect(nextLine('publish', 0)).toBeNull()
  })
})

describe('what the build takes from VITE_SITE_URL', () => {
  const URL = 'https://example.com'
  it('has a canonical link and og:url only with an origin', () => {
    expect(pageHtml(page, URL)).toContain('<link rel="canonical" href="https://example.com/" />')
    expect(pageHtml(page, URL)).toContain('<meta property="og:url" content="https://example.com/" />')
    expect(pageHtml(page, '')).not.toMatch(/rel="canonical"|property="og:url"/)
    expect(pageHtml(page, '')).toContain('<meta property="og:image" content="/og-image.jpg" />')
    for (const url of [URL, '']) expect(pageHtml(page, url)).not.toContain('__SITE_URL__')
  })
  it('writes robots.txt always, and sitemaps only with an origin', () => {
    expect(siteFiles('')).toEqual({ 'robots.txt': 'User-agent: *\nAllow: /\nDisallow: /api/\n' })
    const files = siteFiles(URL), urls = name => [...new DOMParser().parseFromString(files[name], 'application/xml').querySelectorAll('loc')].map(loc => loc.textContent)
    expect(files['robots.txt']).toBe('User-agent: *\nAllow: /\nDisallow: /api/\n\nSitemap: https://example.com/sitemap.xml\n')
    expect(urls('sitemap.xml')).toEqual(['https://example.com/sitemap-landing.xml', 'https://example.com/docs/sitemap-0.xml'])
    expect(urls('sitemap-landing.xml')).toEqual(['https://example.com/'])
  })
})

describe('the theme before the first paint (index.html)', () => {
  const KEY = 'agent-debugger.frontend.v1.theme'
  const script = page.match(/<script id="first-theme">([\s\S]*?)<\/script>/)[1]
  // Runs the inline script for one address. Its storage can only be read.
  function firstTheme(address, { saved = null, systemDark = false, storage = { getItem: key => key === KEY ? saved : null } } = {}) {
    const root = { dataset: {}, style: {} }
    new Function('location', 'localStorage', 'matchMedia', 'document', script)(new URL(address, 'https://example.com'), storage, () => ({ matches: systemDark }), { documentElement: root })
    expect(root.style.colorScheme).toBe(root.dataset.theme)
    return root.dataset.theme
  }
  it('is dark on the landing page, whatever is saved', () => {
    for (const address of ['/', '/#', '/#/', '/?source=durable', '/#/?from=mail', '/#quickstart', '/?source=local#quickstart']) expect(firstTheme(address, { saved: 'light' })).toBe('dark')
  })
  it('is the saved theme everywhere else', () => {
    for (const address of ['/#/projects/default', '/#/account/login', '/#quickstarts', '/?source=local', '/?source=local#/projects/local']) {
      expect(firstTheme(address, { saved: 'light', systemDark: true })).toBe('light')
      expect(firstTheme(address, { saved: 'dark' })).toBe('dark')
    }
  })
  it('follows the system when nothing valid is saved or storage is blocked', () => {
    const blocked = { getItem() { throw new Error('blocked') } }
    for (const options of [{}, { saved: 'system' }, { saved: 'purple' }, { storage: blocked }]) {
      expect(firstTheme('/#/projects/default', { ...options, systemDark: true })).toBe('dark')
      expect(firstTheme('/#/projects/default', { ...options, systemDark: false })).toBe('light')
    }
  })
  it('runs before anything is fetched, over the page colours of tokens.css', () => {
    expect(page.indexOf('id="first-theme"')).toBeLessThan(page.search(/<link|<script type="module"/))
    const tokens = readFileSync('src/styles/tokens.css', 'utf8')  // vitest blanks imported CSS
    const [light, dark] = [...tokens.matchAll(/--color-bg: ([^;]+);/g)].map(match => match[1])
    expect(page).toContain(`html { background: ${light}; }`)
    expect(page).toContain(`html[data-theme="dark"] { background: ${dark}; }`)
  })
})

it('joins the two quotes under their cards, side by side or stacked', () => {
  const box = (left, top, right, bottom) => ({ left, top, right, bottom })
  expect(wirePath([box(10, 40, 50, 60), box(210, 40, 250, 60)], [box(0, 0, 180, 100), box(200, 0, 380, 100)])).toBe('M30 61V84H230V61')
  expect(wirePath([box(10, 40, 50, 60), box(10, 140, 50, 160)], [box(0, 0, 180, 100), box(0, 110, 180, 200)])).toBe('M30 61V84H173V184H30V161')
})
