import { useEffect, useEffectEvent, useLayoutEffect, useRef, useState } from 'react'
import Icon from '../../../components/Icon.jsx'
import { formatSpanDuration } from '../../../app/format.js'
import { useReducedMotion, useTimers, watchOnScreen, watchSize } from '../hooks.js'
import { Reveal, Status } from '../parts.jsx'
import { PROOF_RUNS, wirePath } from '../proofRuns.js'
import { offsetText } from '../refundRun.js'
import { tabKeys } from '../tabs.js'

const FEATURES = [
  { title: 'Cites only what it read.', text: 'Every span it points to exists in this run, and the investigator actually opened it.', icon: <><rect x="5" y="5" width="22" height="22" rx="5"/><path d="M10 12h12M10 16h8M10 20h10"/></> },
  { title: 'Quotes, never paraphrases.', text: 'A quote that isn’t an exact match of the recorded text is thrown out before you see it.', icon: <path d="M8 11h6v6H8zM18 11h6v6h-6zM8 17c0 3 1.5 5 4 5M18 17c0 3 1.5 5 4 5"/> },
  { title: 'Knows when it doesn’t know.', text: 'A retry that recovered isn’t a failure, and too little recorded data means “not enough evidence”.', icon: <><circle cx="16" cy="16" r="11"/><path d="M12.5 13a3.5 3.5 0 1 1 4.4 3.4c-.6.2-.9.7-.9 1.3v1M16 22v.6"/></> },
]
// Identifiers stay on one line; a dotted name may break before its dot.
const Text = ({ children }) => children.split(/(\(?[A-Z]{2,3}-\d+[),]?|(?=\.[a-z]))/).map((part, index) => /^\(?[A-Z]{2,3}-\d/.test(part) ? <span key={index} className="lp-nowrap">{part}</span> : <span key={index}><wbr/>{part}</span>)

function Row({ span, total, selected, flagged, select }) {
  const type = span.type[0].toUpperCase() + span.type.slice(1)
  return <li><button type="button" className={`lp-proof-row${selected ? ' is-selected' : ''}`} aria-pressed={selected} onClick={select}>
    <span className="lp-proof-name" style={{ '--depth': span.depth }}>
      <span className="lp-dot" data-error={span.error || undefined}/><Icon name={span.type}/>
      <span><b>{span.name}{span.attempt && <span> · attempt {span.attempt}</span>}</b><small>{type} · {offsetText(span.start)}{span.more}{span.error && <span className="sr-only"> · error</span>}</small></span>
      {span.flagged && <span className={`lp-flag${flagged ? ' is-on' : ''}`} title="Investigation finding"><Icon name="finding"/></span>}
    </span>
    <span className="lp-proof-duration"><span className="lp-bar" data-error={span.error || undefined} aria-hidden="true"><i style={{ left: `${span.start / total * 100}%`, width: `${Math.min(1 - span.start / total, span.duration / total) * 100}%` }}/></span>{formatSpanDuration(span.duration)}</span>
  </button></li>
}

function Result({ run, active, stage, selected, select }) {
  const box = useRef(null), cards = useRef(null), [path, setPath] = useState('')
  useLayoutEffect(() => {
    if (!run.linked) return
    const measure = () => {
      const origin = box.current.getBoundingClientRect()
      const place = element => { const { left, top, right, bottom } = element.getBoundingClientRect(); return { left: left - origin.left, top: top - origin.top, right: right - origin.left, bottom: bottom - origin.top } }
      setPath(wirePath([...cards.current.querySelectorAll('.lp-cited')].map(place), [...cards.current.children].map(place)))
    }
    measure()
    let current = true
    document.fonts?.ready.then(() => { if (current) measure() })
    const stop = watchSize(box.current, measure)
    return () => { current = false; stop() }
  }, [run])
  return <div className={`lp-proof-result${active ? ' is-active' : ''}`} data-stage={stage} inert={!active} aria-hidden={!active || undefined}>
    {run.question && <div className="lp-proof-question"><h3>Question</h3>{run.question}</div>}
    <div ref={box} className="lp-proof-answer">
      <p className="lp-proof-idle" aria-hidden={stage > 0}>{run.idle}</p>
      <div className="lp-proof-finding" aria-hidden={!stage}><h3>{run.label}</h3><p className="lp-proof-claim"><Text>{run.finding}</Text></p>{run.more && <p><Text>{run.more}</Text></p>}</div>
      <div ref={cards} className="lp-quotes" inert={!stage}>{run.quotes.map(quote => <button key={quote.span} type="button" className={`lp-quote${selected === quote.span ? ' is-selected' : ''}`} aria-pressed={selected === quote.span} onClick={() => select(quote.span)}>
        <span className="lp-quote-source"><Text>{quote.source}</Text></span>
        {quote.text ? <><span className="lp-quote-text">{quote.text}</span><Status error={quote.error}/></> : <span className="lp-quote-text">“{quote.before}<span className="lp-cited">{quote.quote}</span>{quote.after}”</span>}
      </button>)}</div>
      {run.linked && <svg className="lp-wire" aria-hidden="true"><path pathLength="1" d={path}/></svg>}
    </div>
  </div>
}

// Two controlled runs, investigated: the finding and the recorded text that proves it. Each tab
// plays once by itself; the button plays it again.
export default function Proof() {
  const figure = useRef(null), seen = useRef([false, false])
  const reduced = useReducedMotion(), { later, clear } = useTimers()
  const [tab, setTab] = useState(0), [played, setPlayed] = useState(0), [pressed, setPressed] = useState(false)
  const [selected, setSelected] = useState(null), [hidden, setHidden] = useState(false)  // hidden: the span has no payload here
  const run = PROOF_RUNS[tab], stage = reduced ? 3 : played

  function investigate() {
    clear(); setPressed(false); setPlayed(0)
    later(60, () => setPlayed(1)); later(700, () => setPlayed(2)); later(1300, () => setPlayed(3))
  }
  function open(index) {
    clear(); setPressed(false); setTab(index); setSelected(null); setHidden(false)
    const first = !seen.current[index]
    seen.current[index] = true
    setPlayed(first ? 0 : 3)
    if (first) { later(1300, () => setPressed(true)); later(1650, investigate) }
  }
  const begin = useEffectEvent(() => { if (!seen.current[0] && tab === 0) open(0) })
  useEffect(() => watchOnScreen(figure.current, on => { if (on) begin() }, { threshold: .45 }), [])
  const select = id => { setSelected(id); setHidden(!run.quotes.some(quote => quote.span === id)) }

  const headings = key => PROOF_RUNS.map((item, index) => <span key={item.tab} className={index === tab ? 'is-on' : undefined} aria-hidden={index !== tab || undefined}>{item[key]}</span>)
  return <section className="lp-section lp-light" data-theme="light" aria-labelledby="proof-title">
    <div className="lp-wrap">
      <div className="lp-head"><Reveal as="p" className="lp-eyebrow">investigation</Reveal><Reveal as="h2" id="proof-title" className="lp-h2 lp-switch">{headings('title')}</Reveal><Reveal as="p" className="lp-sub lp-switch">{headings('text')}</Reveal></div>
      <Reveal className="lp-proof"><div ref={figure}>
        <div className="lp-proof-bar">
          <div className="lp-segments" role="tablist" aria-label="Example run" onKeyDown={event => tabKeys(event, open)}>{PROOF_RUNS.map((item, index) => <button key={item.tab} type="button" role="tab" aria-selected={index === tab} aria-controls="proof-result" tabIndex={index === tab ? 0 : -1} onClick={() => open(index)}>{item.tab}</button>)}</div>
          <span className="lp-caption">{run.run}</span>
          <button type="button" className={`lp-button${pressed ? ' is-pressed' : ''}`} onClick={investigate}>{stage ? 'Replay' : 'Investigate'}</button>
        </div>
        <div className="lp-proof-panes">
          <div className="lp-proof-tree">
            <div className="lp-proof-columns"><span>Name</span><span>Duration</span></div>
            <ul aria-label="Spans">{run.spans.map(span => <Row key={span.id} span={span} total={run.total} selected={selected === span.id} flagged={stage > 0} select={() => select(span.id)}/>)}</ul>
            <p className="lp-proof-note" role="status">{hidden ? 'This span’s payload is not shown in this demo.' : run.count}</p>
          </div>
          <div id="proof-result" className="lp-proof-results" role="tabpanel" aria-label={run.tab}>{PROOF_RUNS.map((item, index) => <Result key={item.tab} run={item} active={index === tab} stage={index === tab ? stage : 0} selected={selected} select={select}/>)}</div>
        </div>
      </div></Reveal>
      <p className="lp-provenance lp-caption">Controlled example runs on synthetic data, 13 Dec 2026. Investigated by Claude Haiku 5.5.</p>
      <div className="lp-features">{FEATURES.map(({ title, text, icon }, index) => <Reveal key={title} delay={index * .08}><svg width="28" height="28" viewBox="0 0 32 32" fill="none" stroke="currentColor" strokeWidth="1.6" aria-hidden="true">{icon}</svg><h3>{title}</h3><p>{text}</p></Reveal>)}</div>
    </div>
  </section>
}
