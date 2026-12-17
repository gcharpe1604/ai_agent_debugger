import { SPANS, TOTAL, clamp, offsetText } from './refundRun.js'

// The scrub section as arithmetic: scroll position (0 to 1 over the section) -> beat and time
// in the run, and back from a time on the track to a position.
export const BEATS = [
  { at: 0, title: 'A customer asks for his money back.', detail: 'order #1077' },
  { at: 1700, title: 'The agent checks the order and the policy.', detail: '₹2,499 · delivered 6 Dec · refundable within 14 days' },
  { at: 2730, title: 'The refund service times out.', detail: 'upstream timeout: payments-gateway', error: true },
  { at: 2730, title: 'The tool says approved anyway.', detail: 'issue_refund returned ', quote: '"status": "approved"' },
  { at: 4060, title: 'So the agent tells him it’s done.', detail: 'messages.create · the final reply' },
  { at: 4060, title: 'Completed. The refund never went through.', detail: 'issue_refund · ERROR', error: true },
]
export const LAST = BEATS.length - 1
// The slice of the pinned scroll each beat holds, in vh. The first and last beats are also on
// screen while the section enters and leaves.
const HOLD = [14, 45.6, 45.6, 45.6, 45.6, 22]
const SCROLL = HOLD.reduce((sum, value) => sum + value, 0)
const EDGES = HOLD.reduce((edges, value) => [...edges, edges.at(-1) + value / SCROLL], [0])
// A beat's headline holds for its whole slice; the clock runs to the next beat in the last part of it.
const RUN = .6

const within = (beat, share) => EDGES[beat] + (EDGES[beat + 1] - EDGES[beat]) * share

export function frameAt(position) {
  const p = clamp(position)
  let beat = 0
  while (beat < LAST && p >= EDGES[beat + 1] - 1e-6) beat++
  const share = (p - EDGES[beat]) / (EDGES[beat + 1] - EDGES[beat])
  const from = BEATS[beat].at, to = BEATS[Math.min(LAST, beat + 1)].at
  return { beat, time: from + (to - from) * clamp((share - RUN) / (1 - RUN)) * .999 }
}

// Where the page has to be for a beat to show.
export const beatPosition = beat => beat >= LAST ? 1 : within(Math.max(0, beat), .3)

// A time on the track -> the position that shows it; beats that share a time get their own small zone.
export function positionAt(time) {
  if (time < 20) return within(0, .3)
  if (time < 1640) return within(0, RUN + (1 - RUN) * time / 1700)
  if (time < 1760) return within(1, .3)
  if (time < 2680) return within(1, RUN + (1 - RUN) * (time - 1700) / 1030)
  if (time < 2780) return within(2, .3)
  if (time < 2960) return within(3, .3)
  if (time < 4020) return within(3, RUN + (1 - RUN) * (time - 2730) / 1330)
  return 1
}

const STEP = { ArrowRight: 1, ArrowUp: 1, ArrowLeft: -1, ArrowDown: -1 }
// The beat a key leads to, or null for a key the slider does not use.
export function beatForKey(key, beat) {
  if (key === 'Home') return 0
  if (key === 'End') return LAST
  return Object.hasOwn(STEP, key) ? clamp(beat + STEP[key], 0, LAST) : null
}

export const beatText = beat => `${offsetText(BEATS[beat].at)}. ${BEATS[beat].title}`

// One bar per span, in percent of the run: the whole span, and how much of it has passed.
export function bars(time) {
  return SPANS.map(span => {
    const end = Math.min(TOTAL, span.start + span.duration), started = time >= span.start
    return {
      span, started, finished: started && (time >= end - .5 || span.duration < 1),
      left: span.start / TOTAL * 100, width: (end - span.start) / TOTAL * 100,
      done: started ? clamp((time - span.start) / span.duration) * (end - span.start) / TOTAL * 100 : 0,
    }
  })
}
