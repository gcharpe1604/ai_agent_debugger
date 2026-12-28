import { useEffect, useEffectEvent, useRef, useState } from 'react'
import Icon from '../../../components/Icon.jsx'
import { COST, MEASURED, MEDIAN_SECONDS, PASSED, RERUN, RUNS, SCENARIOS, TOTAL_RUNS } from '../evaluation.js'
import { useReducedMotion, useTimers, watchOnScreen } from '../hooks.js'
import { Reveal, StatusMark } from '../parts.jsx'
import SpanField from '../SpanField.jsx'

const HEALTHY = '20,000 spans, nothing wrong. No false alarm in 3 of 3 runs.'
const ASKED = 'One span failed. Can you see it?'
const FOUND = 'Found. The investigator did it in 3 of 3 runs.'
const YOURS = 'Your turn. Find the failed span.'
const hide = () => 180 + Math.floor(Math.random() * 640)

export default function Evaluation() {
  const figure = useRef(null), field = useRef(null), touched = useRef(false), played = useRef(false)
  const reduced = useReducedMotion(), { later, clear } = useTimers()
  const [bad, setBad] = useState(hide)  // index of the failed span; -1: the healthy run
  const [found, setFound] = useState(false), [turn, setTurn] = useState(false), [list, setList] = useState(false)
  const healthy = bad < 0

  function show(index) { clear(); setBad(index); setFound(false); setTurn(true) }
  function find() { setFound(true); field.current.find(reduced) }
  const take = () => { touched.current = true; clear() }  // the visitor takes over
  // The search plays once, then a new error is hidden for the visitor.
  const play = useEffectEvent(() => {
    if (played.current || touched.current || reduced) return
    played.current = true
    later(900, find); later(4200, () => show(hide()))
  })
  useEffect(() => watchOnScreen(figure.current, on => { if (on) play() }, { threshold: .6 }), [])
  return <section className="lp-section" aria-labelledby="evaluation-title">
    <div className="lp-wrap">
      <div className="lp-head"><Reveal as="p" className="lp-eyebrow">evaluation</Reveal><Reveal as="h2" id="evaluation-title" className="lp-h2">Measured on {SCENARIOS.length} scenarios.</Reveal><Reveal as="p" className="lp-sub">An evaluation harness throws seeded failures, prompt-injection traps and huge healthy runs at the investigator. This is the latest baseline.</Reveal></div>
      <Reveal className="lp-spans">
        <div className="lp-spans-bar">
          <div className="lp-segments" role="group" aria-label="Test run"><button type="button" aria-pressed={!healthy} onClick={() => { take(); show(hide()) }}>1,000 with one error</button><button type="button" aria-pressed={healthy} onClick={() => { take(); show(-1) }}>20,000 healthy</button></div>
          {!healthy && <button type="button" className="lp-button" onClick={() => { take(); if (found) show(hide()); else find() }}>{found ? 'Hide another' : 'Show me'}</button>}
        </div>
        <div ref={figure}><SpanField ref={field} count={healthy ? 20000 : 1000} bad={bad} onHit={() => { take(); if (!found) find() }}/></div>
        <div className="lp-spans-foot lp-caption"><b aria-live="polite">{healthy ? HEALTHY : found ? FOUND : turn || reduced ? YOURS : ASKED}</b><span>One dot is one span. Positions are illustrative.</span></div>
      </Reveal>
      <div className="lp-numbers">
        <Reveal><div className="lp-number-value">{MEDIAN_SECONDS}<span>s</span></div><p>median time from click to verdict</p></Reveal>
        <Reveal delay={.06}><div className="lp-number-value"><span className="is-before">$</span>{COST}</div><p>roughly what one investigation costs</p></Reveal>
        <Reveal delay={.12}><button type="button" className="lp-number-value" aria-expanded={list} aria-controls={list ? 'evaluation-scenarios' : undefined} aria-label={`${PASSED} of ${TOTAL_RUNS} runs passed. Show every scenario`} onClick={() => setList(!list)}>{PASSED}/{TOTAL_RUNS}<Icon name="chevron-down"/></button><p>runs passed: {SCENARIOS.length} scenarios, three runs each</p></Reveal>
        <Reveal delay={.18}><div className="lp-number-value">20,000</div><p>spans in the largest run tested, with no false alarm</p></Reveal>
      </div>
      {list && <><ol id="evaluation-scenarios" className="lp-scenarios">{SCENARIOS.map(([id, name, passed, note]) => <li key={id}><StatusMark partial={passed < RUNS}/><span><small className="lp-scenario-id">{id}</small> {name}{note && <small>{note}</small>}</span><b>{passed}/{RUNS}</b></li>)}</ol><p className="lp-rerun lp-caption">{RERUN}</p></>}
      <p className="lp-caveat lp-caption">Claude Haiku 5.5, 3 runs per scenario on seeded traces, {MEASURED}. One model on seeded data, not a general accuracy figure.</p>
    </div>
  </section>
}
