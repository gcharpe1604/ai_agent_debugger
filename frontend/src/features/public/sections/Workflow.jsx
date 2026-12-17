import { useEffect, useEffectEvent, useImperativeHandle, useRef, useState } from 'react'
import { useActive, useFrames, useMedia, useOnScreen, useReducedMotion, useTimers, watchOnScreen } from '../hooks.js'
import { scrollToId } from '../inPage.js'
import { clamp, PROVENANCE } from '../refundRun.js'
import { DOCS } from '../site.js'
import { tabKeys } from '../tabs.js'
import { DURATION, TARGETS, TILES, finalState, startState, stepsBetween } from '../tiles.js'
import WorkbenchFrame from '../WorkbenchFrame.jsx'

const LAST = TILES.length - 1
const finals = () => TILES.map((_, tile) => finalState(tile))
const PLAYER = {
  Pause: <svg width="14" height="14" viewBox="0 0 14 14" fill="currentColor" aria-hidden="true"><rect x="2" y="1" width="3.5" height="12" rx="1"/><rect x="8.5" y="1" width="3.5" height="12" rx="1"/></svg>,
  Play: <svg width="14" height="14" viewBox="0 0 14 14" fill="currentColor" aria-hidden="true"><path d="M3 1.5v11l9.5-5.5z"/></svg>,
  Replay: <svg width="16" height="16" viewBox="0 0 16 16" fill="none" stroke="currentColor" strokeWidth="1.8" aria-hidden="true"><path d="M2.5 8a5.5 5.5 0 1 0 1.7-4"/><path d="M2.5 2.5v3h3"/></svg>,
}

// Brings a target into view inside its own scrolling pane, never the page.
function revealInPane(target, stop) {
  for (let pane = target.parentElement; pane && pane !== stop; pane = pane.parentElement) {
    if (!/auto|scroll/.test(getComputedStyle(pane).overflowY) || pane.scrollHeight <= pane.clientHeight + 2) continue
    const top = target.getBoundingClientRect().top - pane.getBoundingClientRect().top
    if (top < 8 || top + target.offsetHeight > pane.clientHeight - 8) pane.scrollTop += top - pane.clientHeight / 2 + target.offsetHeight / 2
    return
  }
}

// Four views of the recorded run, each in a workbench of its own. On a wide screen with a mouse they play
// short demos: a demo sets the workbench's state, and the moving cursor is only drawn. A click or key press
// in a tile hands it to the visitor. `ref.show(tile)` scrolls here and opens a tile.
export default function Workflow({ ref }) {
  const section = useRef(null), track = useRef(null), tiles = useRef([]), cursors = useRef([]), fills = useRef([]), tabs = useRef(null)
  const reduced = useReducedMotion(), wide = useMedia('(min-width: 1101px)'), mouse = useMedia('(hover: hover) and (pointer: fine)')
  const demo = wide && mouse && !reduced
  const near = useOnScreen(section, { rootMargin: '800px', once: true }), active = useActive(track, { threshold: .45 })
  const [current, setCurrent] = useState(0)
  const [states, setStates] = useState(finals)
  const [reached, setReached] = useState([true, true, false, false])  // tiles whose workbench may load
  const [ready, setReady] = useState([false, false, false, false])
  const [run, setRun] = useState(null)  // the demo that plays: { tile, once }
  const [paused, setPaused] = useState(false), [ended, setEnded] = useState(false)
  const [hovered, setHovered] = useState(null)
  const [hoverIgnored, setHoverIgnored] = useState(false)  // after a tab or Replay click, until the mouse leaves
  const auto = useRef(true), started = useRef(false), clock = useRef(0)
  const settle = useTimers()

  const [demoBefore, setDemoBefore] = useState(demo)
  if (demo !== demoBefore) { setDemoBefore(demo); setRun(null); setPaused(false); setStates(finals()) }

  const setState = (tile, value) => setStates(previous => previous.map((state, index) => index === tile ? value(state) : state))
  const fill = (tile, share) => { const bar = fills.current[tile]; if (bar) bar.style.transform = `scaleX(${share})` }
  const hideCursor = tile => { const cursor = cursors.current[tile]; cursor?.classList.remove('is-on', 'is-pressed') }

  function play(tile, { once = false, ignoreHover = false } = {}) {
    clock.current = 0
    setState(tile, () => startState(tile))
    setRun({ tile, once }); setPaused(false); setEnded(false); setHoverIgnored(once || ignoreHover)
    const cursor = cursors.current[tile], box = cursor?.parentElement
    if (cursor) {
      cursor.classList.remove('is-on', 'is-pressed')
      cursor.style.transform = `translate(${box.clientWidth * .62}px,${box.clientHeight * .82}px)`
    }
  }
  function activate(tile, { scroll = true, ignoreHover = false } = {}) {
    if (run) hideCursor(run.tile)
    setRun(null)
    if (tile !== current) setState(current, () => finalState(current))
    setCurrent(tile)
    setReached(previous => previous.map((value, index) => value || Math.abs(index - tile) <= 1))
    TILES.forEach((_, index) => fill(index, 0))
    if (scroll) {
      const left = tiles.current[tile].offsetLeft - (parseFloat(getComputedStyle(track.current).scrollPaddingLeft) || 0)
      track.current.scrollTo?.({ left, behavior: reduced ? 'auto' : 'smooth' })
    }
    if (demo) play(tile, { ignoreHover })
    else setState(tile, () => finalState(tile))
  }
  // The visitor took over: what they see stays, and nothing plays on by itself.
  function stop() {
    if (!run) return
    auto.current = false
    hideCursor(run.tile); fill(run.tile, 1)
    setState(run.tile, state => ({ ...state, arrived: undefined }))
    setRun(null)
  }
  function perform(tile, step) {
    const cursor = cursors.current[tile], frame = cursor.parentElement
    const target = frame.querySelector(TARGETS[step.point || step.press || step.release])
    if (step.point && target) {
      revealInPane(target, frame)
      const box = target.getBoundingClientRect(), origin = frame.getBoundingClientRect()
      cursor.style.transform = `translate(${box.left - origin.left + Math.min(box.width / 2, 70)}px,${box.top - origin.top + box.height / 2}px)`
      cursor.classList.add('is-on')
    }
    if (step.press) { cursor.classList.add('is-pressed'); target?.setAttribute('data-demo-press', '') }
    if (step.release) { cursor.classList.remove('is-pressed'); target?.removeAttribute('data-demo-press') }
    if (step.state) setState(tile, state => step.state.demo ? { demo: { ...step.state.demo } } : { ...state, ...step.state })
  }
  // One clock drives the script and the bar under the tab, so a pause stops both.
  const holding = paused || (run && hovered === run.tile && !hoverIgnored) || (run && !ready[run.tile])
  useFrames(demo && active && !!run && !holding, elapsed => {
    const { tile, once } = run, before = clock.current, now = clock.current = before + elapsed
    for (const step of stepsBetween(tile, before, now)) perform(tile, step)
    fill(tile, clamp(now / DURATION[tile]))
    if (now < DURATION[tile]) return
    hideCursor(tile)
    if (auto.current && !once && tile < LAST) { activate(tile + 1, { ignoreHover: hoverIgnored }); return }
    if (auto.current && !once) { auto.current = false; setEnded(true) }
    setRun(null)
  })

  const begin = useEffectEvent(() => { if (!started.current) { started.current = true; activate(0, { scroll: false }) } })
  useEffect(() => watchOnScreen(track.current, seen => { if (seen) begin() }, { threshold: .45 }), [])

  // Swiping or scrolling the row sideways makes the nearest tile the current one.
  function onScroll() {
    settle.clear()
    settle.later(140, () => {
      const left = track.current.scrollLeft + (parseFloat(getComputedStyle(track.current).scrollPaddingLeft) || 0)
      const distance = tiles.current.map(tile => Math.abs(tile.offsetLeft - left)), nearest = distance.indexOf(Math.min(...distance))
      if (nearest !== current) { auto.current = false; setEnded(false); activate(nearest, { scroll: false }) }
    })
  }
  useImperativeHandle(ref, () => ({
    show(tile) {
      started.current = true; auto.current = false
      scrollToId('workflow-track', { block: 'center' })
      activate(tile, { ignoreHover: true })
      tabs.current.children[tile].focus({ preventScroll: true })
    },
  }))
  const player = ended ? 'Replay' : run && !paused ? 'Pause' : 'Play'
  function onPlayer() {
    if (ended) { auto.current = true; activate(0) }
    else if (run) setPaused(!paused)
    else { auto.current = true; play(current) }
  }
  return <section ref={section} id="workflow" className="lp-section" aria-labelledby="workflow-title">
    <div className="lp-wrap lp-head">
      <p className="lp-eyebrow">workflow</p><h2 id="workflow-title" className="lp-h2">From run to root cause.</h2>
      <p className="lp-sub">Four views of the same recorded run. <a className="lp-link" href={DOCS.home}>Read the docs</a></p>
    </div>
    <div ref={track} id="workflow-track" className="lp-tiles" role="group" aria-roledescription="carousel" aria-label="Workflow" tabIndex="0" onScroll={onScroll} onKeyDown={event => {
      if (event.target !== event.currentTarget) return
      const next = current + ({ ArrowRight: 1, ArrowLeft: -1 }[event.key] || 0)
      if (next !== current && next >= 0 && next <= LAST) { event.preventDefault(); activate(next) }
    }}>
      {TILES.map(({ tab, title, text }, tile) => <div key={tab} ref={element => { tiles.current[tile] = element }} className="lp-tile" role="group" aria-label={title} inert={tile !== current}
        onMouseEnter={() => setHovered(tile)} onMouseLeave={() => { setHovered(null); setHoverIgnored(false) }}
        onClickCapture={event => { if (!event.target.closest('[data-replay]')) stop() }}
        onKeyDownCapture={event => { if (event.key !== 'Tab' && event.key !== 'Shift') stop() }}>
        <p className="lp-tile-caption"><b>{title}</b> {text}</p>
        <div className="lp-tile-view">
          <WorkbenchFrame {...states[tile]} mounted={near && reached[tile]} investigated={tile >= 2} headingLevel={3}
            onReady={() => setReady(previous => previous[tile] ? previous : previous.map((value, index) => value || index === tile))}
            tools={demo && <>{tile === 0 && run?.tile === 0 && states[0].arrived !== undefined && <span className="lp-live">live · {states[0].arrived} {states[0].arrived === 1 ? 'span' : 'spans'}</span>}<button type="button" className="lp-replay" data-replay="" onClick={() => play(tile, { once: true })}>Replay</button></>}/>
          <div ref={element => { cursors.current[tile] = element }} className="lp-cursor" aria-hidden="true"><svg viewBox="0 0 14 20"><path d="M1.2 1.2v15.2l3.9-3.7 2.7 5.9 2.5-1.1-2.7-5.8h5.4z" fill="#fff" stroke="#0e0e0e" strokeWidth="1.3" strokeLinejoin="round"/></svg></div>
        </div>
      </div>)}
    </div>
    <div className="lp-controls">
      <div ref={tabs} className="lp-steps" role="tablist" aria-label="Choose a view" onKeyDown={event => tabKeys(event, tile => { setEnded(false); activate(tile, { ignoreHover: true }) })}>
        {TILES.map(({ tab }, tile) => <button key={tab} type="button" role="tab" aria-label={tab} aria-selected={tile === current} tabIndex={tile === current ? 0 : -1} className="lp-step" onClick={() => { setEnded(false); activate(tile, { ignoreHover: true }) }}>
          <span className="lp-step-number">0{tile + 1}</span><span className="lp-step-name">{tab}</span><i ref={element => { fills.current[tile] = element }}/>
        </button>)}
      </div>
      {demo && <button type="button" className="lp-player" aria-label={player} onClick={onPlayer}>{PLAYER[player]}</button>}
    </div>
    <p className="lp-provenance lp-caption lp-wrap">{PROVENANCE}</p>
  </section>
}
