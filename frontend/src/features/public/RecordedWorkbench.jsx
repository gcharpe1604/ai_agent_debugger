import { useEffect, useMemo, useState } from 'react'
import { createDurableAdapters } from '../../data/durableRepository.js'
import RunWorkbench from '../trace/RunWorkbench.jsx'
import { useTraceRead } from '../trace/useTraceRead.js'
import recording from './recorded/refund-run.json'
import { createRecordedFetcher } from './recorded/recordedFetcher.js'

const RUN = recording.run.run.trace_id
const route = { projectId: 'default', runId: RUN }

function Loaded({ adapters, arrived, onReady, ...props }) {
  const read = useTraceRead(adapters.traceRepository, 'default', RUN)
  const { data } = read
  // Spans come parent first, so any start of the list is a tree.
  const shown = useMemo(() => data && arrived !== undefined ? { ...data, spans: data.spans.slice(0, arrived) } : data, [data, arrived])
  useEffect(() => { if (data) onReady?.() }, [data, onReady])
  return <RunWorkbench trace={{ ...read, data: shown }} route={route} repository={adapters.traceRepository} investigationRepository={adapters.investigationRepository} receivedOnly embedded headingLevel={2} pollMs={600} {...props}/>
}

// The app's trace workbench over the recorded refund run, with adapters of its own. Loaded lazily:
// it brings the workbench and the recording. `investigated`: its investigation has already run.
// `arrived`: show only the first spans.
export default function RecordedWorkbench({ investigated = false, ...props }) {
  const [adapters] = useState(() => createDurableAdapters(createRecordedFetcher(recording, { investigated })))
  const [ready, setReady] = useState(false)
  useEffect(() => {
    let current = true
    adapters.projectAdapter.listProjects().then(() => { if (current) setReady(true) })
    return () => { current = false }
  }, [adapters])
  return ready && <Loaded adapters={adapters} {...props}/>
}
