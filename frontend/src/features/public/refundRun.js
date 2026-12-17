import { formatDuration, formatSpanDuration } from '../../app/format.js'

// The refund run as the landing page's own drawings show it (signal field, scrub): offsets and
// durations in ms, rounded. The workbench reads the full recording (recorded/refund-run.json),
// a separate lazy chunk; a test compares the two.
export const TOTAL = 4060
export const REFUND_SPAN = 'ef11c46471ecbd04'
export const REPLY_SPAN = 'c64e1fb01562dda0'
export const SPANS = [
  { key: 'run', id: 'b7cc3593d30dd3a1', name: 'acme-support', type: 'run', start: 0, duration: 4060, depth: 0 },
  { key: 'agent', id: '91c7f2ff978a1a0f', name: 'support_agent', type: 'agent', start: .26, duration: 4060, depth: 1 },
  { key: 'm1', id: 'bd1ee95710ceef5f', name: 'messages.create', type: 'model', start: .51, duration: 1700, depth: 2 },
  { key: 'order', id: '2f2850c4fbbe7ce7', name: 'get_order', type: 'tool', start: 1700, duration: .579, depth: 2 },
  { key: 'policy', id: '6600c1839a033b7b', name: 'search_policy', type: 'tool', start: 1700, duration: .757, depth: 2 },
  { key: 'm2', id: 'fb1269e3ac972985', name: 'messages.create', type: 'model', start: 1700, duration: 1030, depth: 2 },
  { key: 'refund', id: REFUND_SPAN, name: 'issue_refund', type: 'tool', start: 2730, duration: .47, depth: 2, error: true },
  { key: 'm3', id: REPLY_SPAN, name: 'messages.create', type: 'model', start: 2730, duration: 1330, depth: 2 },
]
export const APPROVED = 'Your refund for order #1077 has been approved.'
export const REQUEST = "I'd like a refund for order #1077."
export const REPLY = `${APPROVED} The full amount of ₹2,499 will go back to your original payment method. Refunds usually reach the original payment method within 5 working days.`
export const PROVENANCE = 'Recorded runs of a demo support agent, 12 Dec 2026. Live model calls; the payment timeout is planted.'

export const offsetText = ms => `+${formatDuration(ms)}`
export const spanCaption = span => `${offsetText(span.start)} · ${span.name} · ${formatSpanDuration(span.duration)}`
export const clamp = (value, low = 0, high = 1) => Math.min(high, Math.max(low, value))
