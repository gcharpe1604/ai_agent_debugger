import { useEffect, useRef, useState } from 'react'
import { useReducedMotion, watchOnScreen } from '../hooks.js'
import { Message } from '../parts.jsx'
import { REPLY, REQUEST, TOTAL, clamp, offsetText } from '../refundRun.js'
import { BEATS, LAST, bars, beatForKey, beatPosition, beatText, frameAt, positionAt } from '../scrub.js'

// The run by scroll: the section is pinned, and scrolling, dragging or the arrow keys move from beat
// to beat while the clock shows recorded time. With reduced motion nothing is pinned.
export default function Scrub({ askWhy }) {
  const section = useRef(null), track = useRef(null), dragging = useRef(false)
  const reduced = useReducedMotion()
  const [position, setPosition] = useState(0), [sought, setSought] = useState(null)
  const shown = reduced ? sought ?? 1 : position
  const { beat, time } = frameAt(shown), { title, detail, quote, error } = BEATS[beat]
  const said = beat >= 4

  useEffect(() => {
    if (reduced) return
    let request = 0
    const read = () => {
      request = 0
      const box = section.current.getBoundingClientRect(), span = box.height - window.innerHeight
      setPosition(span > 0 ? clamp(-box.top / span) : 0)
    }
    const schedule = () => { request ||= requestAnimationFrame(read) }
    const listen = on => {
      window[on ? 'addEventListener' : 'removeEventListener']('scroll', schedule, { passive: true })
      window[on ? 'addEventListener' : 'removeEventListener']('resize', schedule)
    }
    // Entering or leaving the screen reads once more, so a fast scroll ends on the right beat.
    const stop = watchOnScreen(section.current, seen => { listen(seen); schedule() })
    return () => { stop(); listen(false); cancelAnimationFrame(request) }
  }, [reduced])

  function seek(next) {
    const target = clamp(next)
    if (reduced) { setSought(target); return }
    const box = section.current.getBoundingClientRect()
    window.scrollTo({ top: box.top + window.scrollY + target * (box.height - window.innerHeight), behavior: 'instant' })
    setPosition(target)
  }
  const seekPointer = event => { const box = track.current.getBoundingClientRect(); if (box.width) seek(positionAt((event.clientX - box.left) / box.width * TOTAL)) }
  return <section ref={section} id="scrub" className="lp-scrub" aria-label="Scrub through the recorded refund run">
    <div className="lp-pin"><div className="lp-wrap">
      <div className="lp-clock">{offsetText(time)}</div>
      <p className={`lp-beat${beat === 2 ? ' is-error' : ''}`}>{title}</p>
      <div className="lp-beat-detail">
        <span className={error ? 'is-error' : undefined}>{detail}{quote && <span className="lp-cited">{quote}</span>}</span>
        {beat === LAST && <button type="button" className="lp-button is-primary" onClick={askWhy}>Ask why</button>}
      </div>
      <div className="lp-scrub-grid">
        <div>
          <p className="lp-scrub-label">What the customer saw</p>
          <div className={`lp-chat${said ? ' is-said' : ''}`}>
            <Message from="Customer">{REQUEST}</Message>
            <div><div className="lp-typing" aria-hidden="true"><i/><i/><i/></div><Message from="Support agent" className="is-reply" aria-hidden={!said}>{REPLY}</Message></div>
          </div>
        </div>
        <div>
          <p className="lp-scrub-label">What happened</p>
          <div id="scrub-slider" className={`lp-track${beat === LAST ? ' is-done' : ''}`} role="slider" tabIndex="0" aria-label="Step in the run" aria-valuemin={1} aria-valuemax={BEATS.length} aria-valuenow={beat + 1} aria-valuetext={beatText(beat)}
            onPointerDown={event => { dragging.current = true; event.currentTarget.setPointerCapture(event.pointerId); seekPointer(event) }}
            onPointerMove={event => { if (dragging.current) seekPointer(event) }}
            onPointerUp={() => { dragging.current = false }} onPointerCancel={() => { dragging.current = false }}
            onKeyDown={event => { const next = beatForKey(event.key, beat); if (next !== null) { event.preventDefault(); seek(beatPosition(next)) } }}>
            {bars(time).map(({ span, left, width, done, started, finished }) => <div key={span.key} className={`lp-track-row${span.error ? ' is-bad' : ''}${started ? ' is-on' : ''}${finished ? ' is-finished' : ''}`} data-type={span.type}>
              <span className="lp-track-name">{span.name}</span>
              <div className="lp-track-bar"><i className="is-ghost" style={{ left: `${left}%`, width: `${width}%` }}/>{started && <i className="is-full" style={{ left: `${left}%`, width: `${done}%` }}/>}</div>
            </div>)}
            <div ref={track} className="lp-track-head" style={{ '--at': `${time / TOTAL * 100}%` }}/>
          </div>
          <div className="lp-track-foot lp-caption"><span>{reduced ? 'Drag, or use the arrow keys' : 'Scroll, drag, or use the arrow keys'}</span><span>4.06 s</span></div>
        </div>
      </div>
    </div></div>
  </section>
}
