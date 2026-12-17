import { useState } from 'react'
import AppShell from '../components/AppShell.jsx'
import Icon from '../components/Icon.jsx'
import { runsHref } from '../app/routes.jsx'
import RunWorkbench from '../features/trace/RunWorkbench.jsx'
import { useTraceRead } from '../features/trace/useTraceRead.js'
import { returnQuery } from '../features/trace/traceState.js'
import { downloadTrace } from '../features/trace/download.js'

export default function RunDetailPage({ repository, investigationRepository, route, project, projects, cache }) {
  const live = project.dataSource === 'local'
  // Durable storage has a connected investigator; the in-memory local profile does not.
  const investigable = !live || project.storage === 'durable'
  const [limit, setLimit] = useState(() => {
    const value = Number(new URLSearchParams(route.search).get('loaded'))
    return value > 0 ? Math.min(2100, Math.floor(value)) : cache.get(`${project.id}/${route.runId}`)?.limit
  })
  const trace = useTraceRead(repository, project.id, route.runId, limit)
  const { data, busy, retry } = trace
  const [copyNotice, setCopyNotice] = useState('')
  const back = runsHref(project.id, returnQuery(route.search))
  async function copy() { try { await navigator.clipboard.writeText(data.run.traceId); setCopyNotice('Trace ID copied') } catch { setCopyNotice(`Copy unavailable. Trace ID: ${data.run.traceId}`) } }
  const traceId = data?.run.traceId
  const copyId = traceId && <button className="trace-copy mono" onClick={copy} title={traceId} aria-label="Copy trace ID">{traceId.slice(0, 8)}…{traceId.slice(-4)}<Icon name="copy"/></button>
  const crumbs = [<a key="traces" href={back} aria-label="Back to Traces">Tracing</a>, live && copyId ? copyId : route.runId]
  const actions = <>
    <button className="button small" onClick={retry} disabled={busy} title="Read this trace again"><Icon name="refresh"/><span className="button-label">{busy && data ? 'Refreshing…' : 'Refresh'}</span></button>
    <button className="button small" disabled={!data} onClick={() => downloadTrace(data)} title="Download this trace's run summary and span metadata as JSON"><Icon name="download"/><span className="button-label">Download JSON</span></button>
  </>
  return <AppShell projects={projects} project={project} route={{ ...route, search: returnQuery(route.search) }} crumbs={crumbs} actions={actions}>
    <RunWorkbench trace={trace} route={route} repository={repository} investigationRepository={investigationRepository} cache={cache} loadMore={setLimit} receivedOnly={live} investigable={investigable} headingAction={!live && copyId}>
      <span className="sr-only" aria-live="polite">{copyNotice}</span>
    </RunWorkbench>
  </AppShell>
}
