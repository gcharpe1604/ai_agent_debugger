import { APPROVED, REFUND_SPAN, REPLY_SPAN, SPANS } from './refundRun.js'

// The four workflow tiles: their captions and the scripted demo each one plays.
export const TILES = [
  { tab: 'Record', title: 'Record every step.', text: 'Model calls, tool calls and retries arrive as spans while your agent runs. It never waits on us.' },
  { tab: 'Open', title: 'Open any step.', text: 'See exactly what it received, what it returned and how it failed.' },
  { tab: 'Ask why', title: 'Ask why, in one click.', text: 'The investigator reads an overview, opens only the spans it needs and returns a verdict in seconds.' },
  { tab: 'Check', title: 'Check every claim.', text: 'Each finding opens the recorded text it quotes, matched character for character by code.' },
]
export const ASK_WHY = 2
export const DURATION = [6500, 6500, 6500, 7500]

// What a workbench shows: its `demo` state, and how many spans have arrived (undefined: all).
const PROOF = { span: REPLY_SPAN, panelOpen: true, cite: { field: 'output_payload', key: null, eventIndex: null, quote: APPROVED } }
const FINAL = [{ demo: {} }, { demo: { span: REFUND_SPAN, format: 'Raw' } }, { demo: { span: REFUND_SPAN, panelOpen: true } }, { demo: PROOF }]
const START = [{ demo: {}, arrived: 1 }, { demo: {} }, { demo: { span: REFUND_SPAN } }, { demo: { span: REFUND_SPAN, panelOpen: true } }]
// A new object each time: that is what makes the workbench take the state over.
const fresh = ({ demo, ...rest }) => ({ ...rest, demo: { ...demo } })
export const finalState = tile => fresh(FINAL[tile])
export const startState = tile => fresh(START[tile])

// The cursor glides to a target, presses, and the state changes. The cursor is a drawing: nothing is clicked.
const press = (at, target, demo) => [{ at, point: target }, { at: at + 500, press: target }, { at: at + 620, release: target, state: { demo } }]
const SCRIPTS = [
  SPANS.slice(1).map((span, index) => ({ at: 650 + index * 400, state: { arrived: index + 2 } })),  // the first span is there from the start
  [...press(300, 'refund', { span: REFUND_SPAN }), ...press(3400, 'raw', { span: REFUND_SPAN, format: 'Raw' })],
  press(300, 'investigate', { span: REFUND_SPAN, panelOpen: true }),
  [...press(300, 'proof', PROOF), ...press(4400, 'back', { span: REPLY_SPAN, panelOpen: true })],
]
// The steps of a tile's demo that fall in (from, to], in order.
export const stepsBetween = (tile, from, to) => SCRIPTS[tile].filter(step => step.at > from && step.at <= to)

// Where the drawn cursor goes, inside a workbench.
export const TARGETS = {
  refund: `[data-span-id="${REFUND_SPAN}"]`,
  raw: '[data-payload="input"] .segmented button:last-child',
  investigate: '.trace-run-actions .button',
  proof: '.investigation-panel [aria-label="Proof"] li:last-child button',
  back: '.inspector-back',
}
