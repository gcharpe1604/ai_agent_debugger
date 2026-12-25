import { useRef, useState } from 'react'
import { InstallChip, Reveal } from '../parts.jsx'
import { PROVENANCE, REFUND_SPAN, SPANS, spanCaption } from '../refundRun.js'
import SignalField from '../SignalField.jsx'
import WorkbenchFrame from '../WorkbenchFrame.jsx'

const START = { span: REFUND_SPAN, inspectorOpen: true }
const captions = new Map(SPANS.map(span => [span.id, spanCaption(span)]))

export default function Hero({ cta }) {
  const host = useRef(null), stage = useRef(null)
  const [tried, setTried] = useState(false), [selected, setSelected] = useState(REFUND_SPAN)
  // The visitor's own click on Investigate ends the invitation.
  const watchClick = event => { if (event.target.closest('.trace-run-actions .button')) setTried(true) }
  return <section ref={host} className="lp-hero" aria-labelledby="landing-title">
    <SignalField host={host} until={stage}/>
    <div className="lp-wrap">
      <Reveal as="p" className="lp-badge">v0.1.1 · Python SDK · Apache-2.0</Reveal>
      <Reveal as="h1" id="landing-title" className="lp-h1" data-field="text" delay={.06}>Every step.<br/>On the record.</Reveal>
      <Reveal as="p" className="lp-sub" data-field="text" delay={.12}>Trace every model call, tool call and retry in your Python agent. When a run goes wrong, find out exactly why, with the recorded data to prove it.</Reveal>
      <Reveal className="lp-actions" delay={.18}>{cta}<InstallChip/></Reveal>
    </div>
    <div ref={stage} className="lp-stage">
      <Reveal onLoad className={`lp-window${tried ? '' : ' is-inviting'}`} delay={.1} onClickCapture={watchClick}>
        <WorkbenchFrame initial={START} onSelect={setSelected} headingAction={tried ? null : <span className="lp-try">Try it → Investigate</span>}/>
      </Reveal>
      <div className="lp-stage-caption lp-caption"><span>{PROVENANCE}</span><span>{captions.get(selected)}</span></div>
    </div>
  </section>
}
