import { useId, useMemo, useRef, useState } from 'react'
import Icon from '../../components/Icon.jsx'
import StatusLabel from '../../components/StatusLabel.jsx'
import { TooltipProvider } from '../../components/ui/Tooltip.jsx'
import InvestigationControl from '../evidence/InvestigationControl.jsx'
import InvestigationPanel from '../evidence/InvestigationPanel.jsx'
import { useInvestigation } from '../evidence/useInvestigation.js'
import { spanPriorities } from '../evidence/investigationModel.js'
import { buildIndex, operationLabel } from './treeModel.js'
import TraceFacts from './TraceFacts.jsx'
import { traceStats } from './traceStats.js'
import TraceWorkspace from './TraceWorkspace.jsx'
import './trace.css'

// One run: its heading, the trace workspace and the investigation panel, without the app around them.
// `trace` is what useTraceRead returned for `route` ({ projectId, runId, search }).
//
// `embedded` puts the workbench inside another page. It then never touches the URL, `cache` or the
// session's pane widths, and moves focus only after an action of the user inside it. `initial`
// ({ span, view, inspectorOpen, panelOpen }) is its starting state; `route.search` is not read.
// `demo` sets the state from outside, also later: a new object replaces what is shown (see demoTraceState),
// without moving focus, scrolling the page or changing the URL. What the user does after that stays until
// the next new object. `onSelect` is told the selected span ID (or null) whenever it changes.
export default function RunWorkbench({
  trace, route, repository, investigationRepository, cache, loadMore, receivedOnly = false, investigable = true,
  headingAction, headingLevel = 1, embedded = false, initial, demo, onSelect, pollMs, children,
}) {
  const { data, busy, error, retry } = trace
  const instance = useId()
  const idPrefix = embedded ? `${instance}-` : ''  // several embedded workbenches can share a page
  const stats = useMemo(() => data ? traceStats(data.spans) : null, [data])
  const investigation = useInvestigation(investigationRepository, route.projectId, route.runId, { enabled: investigable, pollMs })
  // `revision` counts the openings: the trace shows the panel in front of an inspector opened before it.
  const [panel, setPanel] = useState(() => ({ open: investigable && !!(embedded ? initial?.panelOpen : cache.get(`${route.projectId}/${route.runId}`)?.investigation), revision: 0 }))
  const [shownDemo, setShownDemo] = useState(null)
  // Revision 0: the panel takes focus only for an opening the user made.
  if (embedded && demo && demo !== shownDemo) { setShownDemo(demo); setPanel({ open: investigable && !!demo.panelOpen, revision: 0 }) }
  const openPanel = () => setPanel(previous => ({ open: true, revision: previous.revision + 1 }))
  const panelButton = useRef(null)
  const closePanel = () => { setPanel(previous => ({ ...previous, open: false })); panelButton.current?.focus({ preventScroll: true }) }
  const tree = useMemo(() => data ? buildIndex(data.spans) : null, [data])
  const labels = useMemo(() => new Map(data?.spans.map(span => [span.id, operationLabel(span)])), [data])
  const findings = investigation.attempt?.findings
  const badges = useMemo(() => spanPriorities(findings), [findings])
  const outcome = data?.run.outcome
  const Heading = `h${headingLevel}`
  const page = <div className="trace-page">
    {data ? <>
      <header className="trace-heading">
        <div className="trace-title">
          <span className="trace-title-icon" aria-hidden="true"><Icon name="branch"/></span>
          <Heading title={data.run.service && data.run.service !== data.run.name ? `${data.run.name} · ${data.run.service}` : undefined}>{data.run.name || route.runId}</Heading>
          {outcome && <StatusLabel state={outcome}/>}
          {investigable && <div className="trace-run-actions">
            {headingAction}
            <InvestigationControl investigation={investigation} panelOpen={panel.open} openPanel={openPanel} buttonRef={panelButton} idPrefix={idPrefix}/>
          </div>}
        </div>
        {stats && <TraceFacts run={data.run} stats={stats} spansNote={receivedOnly ? `${data.spans.length.toLocaleString('en')} ${data.spans.length === 1 ? 'span' : 'spans'} received · completeness unknown` : `Capture ${data.run.completeness}${data.run.investigation ? ` · Investigation ${data.run.investigation}` : ''}`}/>}
      </header>
      {data.quality && <div className="trace-quality"><Icon name="error"/>{data.quality}</div>}
      <TraceWorkspace data={data} route={route} repository={repository} cache={cache} busy={busy} error={error} retryRead={retry} loadMore={loadMore} receivedOnly={receivedOnly} embedded={embedded} initial={initial} demo={demo} onSelect={onSelect} idPrefix={idPrefix} investigation={investigable ? {
        ...panel, close: closePanel, badges,
        render: pane => <InvestigationPanel {...pane} investigation={investigation} repository={investigationRepository} labels={labels} tree={tree} close={closePanel} focusKey={panel.revision} idPrefix={idPrefix}/>,
      } : undefined}/>
    </>
      : <section className="boundary" aria-busy={busy}>{busy ? <p role="status">Loading captured trace structure…</p> : <><h2>Trace unavailable</h2><p role="alert">{error}</p><button className="button" onClick={retry}>Retry trace read</button></>}</section>}
    {children}
  </div>
  return embedded ? <TooltipProvider>{page}</TooltipProvider> : page  // in the app, AppShell provides it
}
