// Where a cited quote sits in a displayed text: [start, end), or null. The quote comes from the
// stored text, so the same characters are looked for, also as JSON escapes them, and then with
// whitespace ignored (a stored payload is compact, the Raw view is indented). Nothing closer than
// that counts as a match: a quote that is not there gets no highlight.
export function findQuote(text, quote) {
  if (typeof text !== 'string' || !quote) return null
  for (const form of [quote, JSON.stringify(quote).slice(1, -1)]) {
    const at = text.indexOf(form)
    if (at >= 0) return [at, at + form.length]
    const wanted = form.replace(/\s/g, '')
    if (!wanted) continue
    const positions = []  // positions[i]: where the i-th non-blank character of the text is
    for (let i = 0; i < text.length; i++) if (!/\s/.test(text[i])) positions.push(i)
    const found = positions.map(i => text[i]).join('').indexOf(wanted)
    if (found >= 0) return [positions[found], positions[found + wanted.length - 1] + 1]
  }
  return null
}

// How long a cited place stays highlighted.
export const CITE_MS = 4000

// Inspector state that shows a cited field: its tab, and its payload as Raw text so the quote can be marked.
const payloads = { input_payload: ['input', 'Content'], output_payload: ['output', 'Content'], error_payload: ['error', 'Errors'] }
export function citedView(cite, span, ui) {
  const [slot, tab] = payloads[cite.field] || []
  if (slot) return { tab, ...(cite.quote ? { formats: { ...ui.formats, [slot]: 'JSON' } } : {}) }
  if (cite.field === 'event') return { tab: 'Events' }
  if (cite.field === 'attribute') return { tab: 'Attributes', rawAttributes: true, attributeSearch: '' }
  // The Errors tab exists only on a span with an error; Metadata lists the status too.
  if (['status_code', 'status_description', 'error_type'].includes(cite.field)) return { tab: span?.status === 'ERROR' ? 'Errors' : 'Attributes' }
  return { tab: 'Attributes' }
}
