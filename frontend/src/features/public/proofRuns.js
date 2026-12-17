// The two controlled example runs of the proof section (synthetic data, 13 Dec 2026).
// Times in ms. `quotes` are the rows on the right: the span each one opens, and its recorded text.
export const PROOF_RUNS = [
  {
    tab: 'Wrong answer', title: 'No errors. Wrong answer.',
    text: 'Every span in this run is OK. The investigator still found the problem, and shows the text that proves it.',
    run: 'rag-agent · Completed · 7 spans · 0 errors · 15.1 ms', total: 15.1, count: '7 operations', idle: 'Every span is OK. Nothing looks wrong yet.', linked: true,
    spans: [
      { id: 'run', name: 'rag-agent', type: 'run', start: 0, duration: 15.1, depth: 0 },
      { id: 'agent', name: 'RAGAgent.run', type: 'agent', start: 1.68, duration: 13.4, depth: 1 },
      { id: 'classify', name: 'controlled.classify_question', type: 'custom', start: 9.46, duration: .668, depth: 2 },
      { id: 'formulate', name: 'controlled.formulate_query', type: 'custom', start: 10.2, duration: .475, depth: 2 },
      { id: 'search', name: 'ScenarioAwareRetriever.search', type: 'retrieval', start: 10.8, duration: 1.43, depth: 2 },
      { id: 'assess', name: 'controlled.assess_evidence', type: 'custom', start: 12.3, duration: .486, depth: 2 },
      { id: 'answer', name: 'controlled.generate_answer', type: 'custom', start: 12.9, duration: 1.34, depth: 2, flagged: true },
    ],
    question: 'I deleted my NovaCloud workspace. How long do I have to restore it?',
    label: 'Finding', finding: 'The final answer states a 30-day restore window and cites KB-01 as support.',
    quotes: [
      { span: 'answer', source: 'Output · controlled.generate_answer', before: 'You can restore the workspace for up to ', quote: '30 days', after: ' after deletion.' },
      { span: 'search', source: 'Output · ScenarioAwareRetriever.search (KB-01)', before: 'Deleted NovaCloud workspaces can be restored for ', quote: '14 days', after: ' after deletion.' },
    ],
  },
  {
    tab: 'Recovered retry', title: 'One error. No failure.',
    text: 'The first payment attempt failed and the retry worked, so the investigator does not report a failure.',
    run: 'tool-task-agent · Completed · 10 spans · 1 error · 8.65 ms', total: 8.65, count: '10 operations', idle: 'One span failed, then the same step ran again.',
    spans: [
      { id: 'run', name: 'tool-task-agent', type: 'run', start: 0, duration: 8.65, depth: 0 },
      { id: 'agent', name: 'TaskAgent.run', type: 'agent', start: .27, duration: 8.34, depth: 1 },
      { id: 'plan', name: 'controlled.plan', type: 'custom', start: .43, duration: 1.4, depth: 2 },
      { id: 'order', name: 'Order', attempt: 1, type: 'tool', start: 2, duration: .599, depth: 2 },
      { id: 'reserve', name: 'Reserve', attempt: 1, type: 'tool', start: 2.76, duration: .715, depth: 2 },
      { id: 'pay1', name: 'Pay', attempt: 1, type: 'tool', start: 3.64, duration: .371, depth: 2, error: true },
      { id: 'pay2', name: 'Pay', attempt: 2, type: 'tool', start: 4.1, duration: .556, depth: 2, more: ' · retry of attempt 1' },
      { id: 'ship', name: 'Ship', attempt: 1, type: 'tool', start: 4.8, duration: .632, depth: 2 },
      { id: 'inspect', name: 'Inspect', attempt: 1, type: 'tool', start: 5.62, duration: 1.24, depth: 2 },
      { id: 'respond', name: 'controlled.respond', type: 'custom', start: 7.21, duration: 1.26, depth: 2 },
    ],
    label: 'No failures · 1 related', finding: 'The first attempt of the pay step (charge_payment for ORD-100, 5000 cents) failed with a TransientToolError.',
    more: 'The retry (attempt 2) succeeded and returned payment PAY-100.',
    quotes: [
      { span: 'pay1', source: '+3.64 ms · 371 µs', text: 'Pay · attempt 1', error: true },
      { span: 'pay2', source: '+4.10 ms · 556 µs', text: 'Pay · attempt 2' },
    ],
  },
]

// The line from one quote to the other, under their two cards (or around them when stacked).
// Boxes are { left, top, right, bottom } relative to the drawing.
export function wirePath([first, second], [firstCard, secondCard]) {
  const from = (first.left + first.right) / 2, to = (second.left + second.right) / 2
  const start = `M${from} ${first.bottom + 1}`, end = `H${to}V${second.bottom + 1}`, gap = 16
  const low = Math.max(firstCard.bottom, secondCard.bottom) - gap
  return secondCard.top < firstCard.bottom ? `${start}V${low}${end}` : `${start}V${firstCard.bottom - gap}H${firstCard.right - 7}V${low}${end}`
}
