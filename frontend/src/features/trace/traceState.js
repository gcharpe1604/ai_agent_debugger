import { citedView } from './quote.js'

export const traceKeys = ['span', 'spanSearch', 'spanType', 'spanStatus', 'loaded', 'panel', 'view', 'from', 'to', 'evidenceAttempt', 'evidenceFinding', 'evidenceA', 'evidenceB', 'evidenceFocus']
export function returnQuery(search) {
  const params = new URLSearchParams(search)
  traceKeys.forEach(key => params.delete(key))
  return params.toString()
}
export function initialTraceState(search, cached) {
  const p = new URLSearchParams(search)
  const from = p.has('from') ? Number(p.get('from')) : NaN, to = p.has('to') ? Number(p.get('to')) : NaN
  return {
    collapsed: [], search: '', type: '', status: '', selected: null, active: null, open: false,
    tab: 'Content', formats: { input: 'Readable', output: 'Readable' }, attributeSearch: '', scrollTop: 0, anchor: null,
    reading: {}, reveal: null, pending: null, notice: '', view: 'tree', timeWindow: null, ...cached,
    ...(p.has('view') ? { view: p.get('view') === 'timeline' ? 'timeline' : 'tree' } : {}),
    ...(p.has('from') || p.has('to') ? { timeWindow: Number.isFinite(from) && Number.isFinite(to) && to > from ? { start: from, end: to } : null } : {}),
    ...(p.has('span') ? { selected: p.get('span'), active: p.get('span'), open: p.get('panel') !== 'closed' } : {}),
    ...(p.has('spanSearch') ? { search: p.get('spanSearch') } : {}),
    ...(p.has('spanType') ? { type: p.get('spanType') } : {}),
    ...(p.has('spanStatus') ? { status: p.get('spanStatus') } : {}),
  }
}
// An embedded workbench starts from `initial`, with nothing read from a URL or an earlier visit.
export function embeddedTraceState({ span = null, view, inspectorOpen = true } = {}) {
  return { ...initialTraceState('', { view: view === 'timeline' ? 'timeline' : 'tree' }), selected: span, active: span, open: !!span && inspectorOpen, anchor: span ? { id: span, offset: 0 } : null }
}
// The state an embedded workbench shows for a `demo`: { span, view, inspectorOpen, panelOpen, tab, format, cite }.
// `tab` is an inspector tab key, `format` 'Formatted' or 'Raw', and `cite` a cited place on `span` as a
// proof row passes it: { field, key, eventIndex, quote }. What is left out is reset. `opening` is not
// in it: that counts the spans the user opened, and moves focus.
export function demoTraceState({ tab = 'Content', format = 'Formatted', cite, ...demo }, span, revision) {
  const shown = format === 'Raw' ? 'JSON' : 'Readable'
  const state = { ...embeddedTraceState(demo), tab, formats: { input: shown, output: shown }, cite: null, over: null, rawAttributes: false, showIds: false }
  if (!cite?.field || !span) return state
  // Like a click on the proof: the cited place, in front of the investigation panel.
  return { ...state, open: true, over: revision, cite: { spanId: span.id, ...cite }, ...citedView(cite, span, state) }
}
// A failed run opened without span= starts on its first error (earliest ERROR span
// with no ERROR children). An explicit span= and a remembered selection always win.
export function autoSelectedSpan(search, cached, run) {
  if (new URLSearchParams(search).has('span') || cached?.selected) return null
  return run?.outcome === 'Failed' && run.firstError?.spanId ? run.firstError.spanId : null
}
export function traceReducer(state, action) {
  if (action.type === 'patch') return { ...state, ...action.value }
  if (action.type === 'toggle') return { ...state, collapsed: state.collapsed.includes(action.id) ? state.collapsed.filter(id => id !== action.id) : [...state.collapsed, action.id] }
  if (action.type === 'filter') return { ...state, ...action.value, reveal: null, scrollTop: 0, anchor: null }
  if (action.type === 'read-position') return { ...state, reading: { ...state.reading, [action.key]: action.top } }
  return state
}
