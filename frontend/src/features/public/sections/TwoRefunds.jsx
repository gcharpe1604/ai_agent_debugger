import { useEffect, useRef, useState } from 'react'
import Icon from '../../../components/Icon.jsx'
import { Message, Reveal, Status } from '../parts.jsx'
import { PROVENANCE, REPLY, REQUEST } from '../refundRun.js'

const CARDS = [
  {
    order: '1042', time: '12 Dec, 11:52:16', duration: '518 µs', request: "I'd like a refund for order #1042.",
    reply: 'Your refund for order #1042 has been approved. The full amount of ₹1,299 will go back to your original payment method (refund reference RF-1042). Refunds usually reach the original payment method within 5 working days.',
    result: [['order_id', '"1042"'], ['amount', '1299'], ['status', '"approved"'], ['refund_id', '"RF-1042"']],
  },
  {
    order: '1077', time: '12 Dec, 11:53:42', duration: '470 µs', request: REQUEST, reply: REPLY,
    error: ['RefundServiceError', 'upstream timeout: payments-gateway'],
    result: [['order_id', '"1077"'], ['amount', '2499'], ['status', '"approved"']],
  },
]
const ANSWERS = { 1077: 'Right. It was #1077.', 1042: 'No. It was #1077.', none: 'It was #1077.' }

const Pair = ({ name, value }) => <><span className="lp-string">"{name}"</span>: <span className={value.startsWith('"') ? 'lp-string' : 'lp-number'}>{value}</span></>

function Card({ card, turned }) {
  return <div className={`lp-flip${turned ? ' is-turned' : ''}`} role="group" aria-label={`Order #${card.order}`}>
    <div className="lp-face" inert={turned}>
      <div className="lp-face-head"><b>Order #{card.order}</b><span>{card.time}</span></div>
      <Message from="Customer">{card.request}</Message>
      <Message from="Support agent" className="is-reply">{card.reply}</Message>
    </div>
    <div className="lp-face is-back" inert={!turned}>
      <div className="lp-face-head"><Icon name="tool"/><b>issue_refund</b><span>{card.duration}</span><Status error={!!card.error}/></div>
      {card.error && <div className="lp-error"><Icon name="error"/><div><strong>{card.error[0]}</strong>{card.error[1]}</div></div>}
      <div className="lp-result">
        <div className="lp-result-head"><b>Result</b><span>Order #{card.order}</span></div>
        <pre>{'{\n'}{card.result.map(([name, value], index) => <span key={name}>{'  '}{name === 'refund_id' ? <span className="lp-cited"><Pair name={name} value={value}/></span> : <Pair name={name} value={value}/>}{index < card.result.length - 1 ? ',' : ''}{'\n'}</span>)}{'}'}</pre>
      </div>
    </div>
  </div>
}

// Two refunds asked for in one chat, with answers that read the same. Picking one turns both cards over to what the tool recorded.
// `showRun` goes on to the scrub section.
export default function TwoRefunds({ showRun }) {
  const [picked, setPicked] = useState(null)
  const answer = useRef(null), question = useRef(null), moved = useRef(false)
  const pick = value => { moved.current = true; setPicked(value) }
  // The buttons swap, so focus follows to the new first one; never on mount.
  useEffect(() => { if (moved.current) (picked ? answer : question).current?.focus({ preventScroll: true }) }, [picked])
  return <section className="lp-section lp-two" aria-labelledby="two-refunds-title">
    <div className="lp-wrap">
      <div className="lp-head"><Reveal as="p" className="lp-eyebrow">two refunds</Reveal><Reveal as="h2" id="two-refunds-title" className="lp-h2">Two refunds. Same answer. One never happened.</Reveal></div>
      <Reveal className="lp-cards">{CARDS.map(card => <Card key={card.order} card={card} turned={!!picked}/>)}</Reveal>
      <div aria-live="polite">
        {picked
          ? <div className="lp-ask"><p>{ANSWERS[picked]}</p><button ref={answer} type="button" className="lp-button is-primary" onClick={showRun}>See what happened</button><button type="button" className="lp-button" onClick={() => pick(null)}>Back to the chat</button></div>
          : <div className="lp-ask"><p>Which refund never went through?</p><button ref={question} type="button" className="lp-button" onClick={() => pick('1042')}>#1042</button><button type="button" className="lp-button" onClick={() => pick('1077')}>#1077</button><button type="button" className="lp-button" onClick={() => pick('none')}>Show me</button></div>}
      </div>
      <p className="lp-provenance lp-caption">{PROVENANCE}</p>
    </div>
  </section>
}
