import { useRef } from 'react'
import { GitHubLink, InstallChip, Reveal } from '../parts.jsx'
import SignalField from '../SignalField.jsx'

export default function FinalCta({ cta }) {
  const host = useRef(null)
  return <section ref={host} className="lp-section lp-final" aria-labelledby="final-title">
    <SignalField host={host} rest/>
    <div className="lp-wrap">
      <div className="lp-head">
        <Reveal as="p" className="lp-eyebrow"><span className="adbg-wordmark"><span className="adbg-mark" aria-hidden="true">▸</span>agent-debugger</span></Reveal>
        <Reveal as="h2" id="final-title" className="lp-h2" data-field="text">Find the step that broke.</Reveal><Reveal as="p" className="lp-sub" data-field="text">Open source. Ready when your agent isn’t.</Reveal>
      </div>
      <Reveal className="lp-actions">{cta}<span data-field="solid"><GitHubLink className="lp-button">View on GitHub</GitHubLink></span></Reveal>
      <Reveal className="lp-final-install"><InstallChip/></Reveal>
    </div>
  </section>
}
