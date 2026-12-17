import { useEffect, useRef, useState } from 'react'
import { CHIPS, LINES, NODES, VIEW, nextLine, travelTime } from '../diagram.js'
import { useActive, useFrames, useOnScreen, useReducedMotion } from '../hooks.js'
import { Reveal } from '../parts.jsx'
import { nextWaiting, writerState } from '../writer.js'

const LABEL = 'Write path: your agent with the Python SDK sends spans to the Ingest API, which publishes to Kafka; the trace writer consumes from Kafka and inserts into ClickHouse. Read path: the API reads spans from ClickHouse for the Web UI; the investigator reads spans from ClickHouse; PostgreSQL sits beside the API for accounts and investigations.'

function Node({ node, className = '', note = node.note }) {
  const { x, y, width, height, title, icon, hub } = node
  return <g className={`lp-node${hub ? ' is-hub' : ''}${className}`}>
    <rect x={x + .5} y={y + .5} width={width - 1} height={height} rx="8"/>
    <rect className="lp-node-icon" x={x + 14.5} y={y + 16.5} width="32" height="32" rx="8"/>
    <g className="lp-node-glyph" transform={`translate(${x + 18} ${y + 20})`}>{icon.map(path => <path key={path} d={path}/>)}</g>
    <text className="lp-node-title" x={x + 58} y={y + 29}>{title}</text><text className="lp-node-note" x={x + 58} y={y + 47}>{note}</text>
  </g>
}

// The moving dots, drawn straight into the SVG: one per span on its way.
function createPackets(layer, paths) {
  const dots = [], lengths = new Map([...paths].map(([id, path]) => [id, path.getTotalLength()]))
  let inserts = 0
  const place = dot => { const point = paths.get(dot.line).getPointAtLength(Math.min(1, dot.share) * lengths.get(dot.line)); dot.node.setAttribute('cx', point.x); dot.node.setAttribute('cy', point.y) }
  function send(line) {
    const node = document.createElementNS('http://www.w3.org/2000/svg', 'circle')
    node.setAttribute('r', 3.5); node.setAttribute('class', 'lp-packet')
    layer.appendChild(node)
    const dot = { line, share: 0, node }
    place(dot); dots.push(dot)
  }
  return {
    send,
    // Moves every dot; returns how many reached Kafka.
    move(elapsed) {
      let arrived = 0
      for (const dot of [...dots]) {
        dot.share += elapsed / travelTime(dot.line)
        if (dot.share < 1) { place(dot); continue }
        dot.node.remove(); dots.splice(dots.indexOf(dot), 1)
        if (dot.line === 'publish') arrived++
        if (dot.line === 'insert') inserts++
        const next = nextLine(dot.line, inserts)
        if (next) send(next)
      }
      return arrived
    },
    clear() { layer.replaceChildren() },
  }
}

// How a span travels, with a trace writer the visitor can stop: spans then wait in Kafka. Wide screens
// draw it; narrow ones get the same as a list, with plain counts (also used for reduced motion).
export default function Architecture() {
  const diagram = useRef(null), list = useRef(null), layer = useRef(null), lines = useRef(new Map())
  const packets = useRef(null), clock = useRef({ age: 0, emit: 0, take: 0 }), kafka = useRef(0)
  const reduced = useReducedMotion()
  const drawn = useOnScreen(diagram, { threshold: .4, once: true }), showing = useActive(diagram), listed = useActive(list)
  const [up, setUp] = useState(true), [waiting, setWaiting] = useState(0)
  const state = writerState(up, waiting), moving = showing && drawn && !reduced
  const setKafka = value => { kafka.current = value; setWaiting(value) }

  useFrames(moving, elapsed => {
    const time = clock.current
    time.age += elapsed
    if (time.age < 2600) return  // the lines are still being drawn
    packets.current ??= createPackets(layer.current, lines.current)
    time.emit += elapsed; time.take += elapsed
    if (time.emit > 650) { time.emit = 0; packets.current.send('send') }
    if (up && kafka.current && time.take > (kafka.current > 2 ? 130 : 400)) { time.take = 0; setKafka(kafka.current - 1); packets.current.send('consume') }
    const arrived = packets.current.move(elapsed)
    if (arrived) setKafka(kafka.current + arrived)
  })
  useEffect(() => () => { packets.current?.clear(); packets.current = null }, [reduced])

  const counting = (listed || (showing && reduced)) && (!up || waiting > 0)
  useEffect(() => {
    if (!counting) return
    const timer = setInterval(() => { kafka.current = nextWaiting(up, kafka.current); setWaiting(kafka.current) }, 600)
    return () => clearInterval(timer)
  }, [counting, up])

  const toggle = <button type="button" className="lp-button" onClick={() => setUp(!up)}>{up ? 'Stop the trace writer' : 'Start it again'}</button>
  const marks = { kafka: [state.held ? ' is-held' : '', state.kafka], writer: [up ? '' : ' is-off', state.writer] }
  const item = id => { const { title, note, hub } = NODES.find(node => node.id === id), [className, text] = marks[id] || ['', note]; return <li className={`${hub ? 'is-hub' : ''}${className}`}><b>{title}</b><span>{id === 'ingest' ? 'FastAPI · HTTPS' : id === 'api' ? 'FastAPI · PostgreSQL for accounts and investigations' : text}</span></li> }
  return <section className="lp-section" aria-labelledby="architecture-title">
    <div className="lp-wrap">
      <div className="lp-head"><Reveal as="p" className="lp-eyebrow">architecture</Reveal><Reveal as="h2" id="architecture-title" className="lp-h2">Built so your agent never waits.</Reveal><Reveal as="p" className="lp-sub">Spans are sent in the background. Stop the trace writer and watch them wait in Kafka until it is back.</Reveal></div>
      <div ref={diagram} className={`lp-diagram${drawn || reduced ? ' is-drawn' : ''}`} role="group" aria-label={LABEL}>
        <div className="lp-diagram-bar"><span className="lp-caption">{state.status}</span>{toggle}</div>
        <svg viewBox={`0 0 ${VIEW.width} ${VIEW.height}`} aria-hidden="true">
          <text className="lp-path-name" x="0" y="20">write path</text><text className="lp-path-name" x="0" y="216">read path</text>
          {LINES.map(line => <g key={line.id}><path ref={element => { if (element) lines.current.set(line.id, element) }} className="lp-line" pathLength="1" style={{ transitionDelay: `${line.delay}s` }} d={line.path}/>{line.arrow && <path className="lp-arrow" style={{ transitionDelay: `${line.delay + .75}s` }} d={line.arrow}/>}</g>)}
          {CHIPS.map(([text, x, y]) => { const width = text.length * 7 + 12; return <g key={text} className="lp-line-name"><rect x={x - width / 2} y={y} width={width} height="18" rx="4"/><text x={x} y={y + 12.7} textAnchor="middle">{text}</text></g> })}
          {NODES.map(node => <Node key={node.id} node={node} className={marks[node.id]?.[0]} note={marks[node.id]?.[1]}/>)}
          <g ref={layer}/>
        </svg>
      </div>
      <div ref={list} className="lp-path-list">
        <div className="lp-path-control">{toggle}<span className="lp-caption" aria-live="polite">{state.status}</span></div>
        <p>write path</p><ol>{item('agent')}{item('ingest')}{item('kafka')}{item('writer')}{item('store')}</ol>
        <p>read path</p><ol>{item('store')}{item('api')}{item('web')}</ol>
        <ol><li><b>Investigator</b><span>reads ClickHouse with read-only tools</span></li></ol>
      </div>
    </div>
  </section>
}
