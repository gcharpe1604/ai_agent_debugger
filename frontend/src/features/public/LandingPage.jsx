import { useRef } from 'react'
import { scrollToId } from './inPage.js'
import Architecture from './sections/Architecture.jsx'
import Evaluation from './sections/Evaluation.jsx'
import FinalCta from './sections/FinalCta.jsx'
import Hero from './sections/Hero.jsx'
import Proof from './sections/Proof.jsx'
import Quickstart from './sections/Quickstart.jsx'
import Scrub from './sections/Scrub.jsx'
import TwoRefunds from './sections/TwoRefunds.jsx'
import Workflow from './sections/Workflow.jsx'
import { ASK_WHY } from './tiles.js'

// The landing page's sections, in order. `cta` is the main action: Get started, or Open dashboard.
export default function LandingPage({ cta }) {
  const workflow = useRef(null)
  const showRun = () => { scrollToId('scrub'); document.getElementById('scrub-slider').focus({ preventScroll: true }) }
  return <>
    <Hero cta={cta}/>
    <TwoRefunds showRun={showRun}/>
    <Scrub askWhy={() => workflow.current.show(ASK_WHY)}/>
    <Workflow ref={workflow}/>
    <Proof/>
    <Evaluation/>
    <Quickstart/>
    <Architecture/>
    <FinalCta cta={cta}/>
  </>
}
