// A recording of our own API, replayed from memory: pass the returned function to
// createDurableAdapters(fetcher). `recording` is { run, spans, latest, steps }: the trace read,
// the span reads by span ID, the newest investigation attempt and its steps.
// Until it is asked for, there is no investigation; then the attempt reads as running once
// and completed after that. With `investigated` it is completed from the start. Each fetcher has its own state. Nothing goes to the network:
// a request the recording cannot answer throws.
const PROJECT = '/api/v1/projects/default'

export function createRecordedFetcher(recording, { investigated = false } = {}) {
  const { run, spans, latest, steps } = recording
  const runPath = `${PROJECT}/runs/${run.run.trace_id}`
  const attemptPath = `/api/v1/investigations/${latest.attempt_id}`
  let requested = investigated, running = false
  const answers = new Map([
    ['GET /api/v1/projects', () => [{ id: 'default', name: 'default' }]],
    [`GET ${PROJECT}/runs`, () => ({ project: 'default', runs: [run.run], next_cursor: null })],
    [`GET ${PROJECT}/investigator`, () => latest.provider],
    [`GET ${runPath}`, () => run],
    ...Object.entries(spans).map(([id, span]) => [`GET ${runPath}/spans/${id}`, () => span]),
    [`GET ${runPath}/investigations/latest`, () => requested ? latest : null],
    [`POST ${runPath}/investigations`, () => { requested = running = true; return { attempt_id: latest.attempt_id } }],
    [`GET ${attemptPath}`, () => {
      if (!running) return requested ? latest : null
      running = false
      return { ...latest, status: 'running' }
    }],
    [`GET ${attemptPath}/steps`, () => requested ? steps : null],
  ])
  return async function recordedFetch(url, { method = 'GET', signal } = {}) {
    signal?.throwIfAborted()
    const answer = answers.get(`${method} ${String(url).split('?')[0]}`)
    if (!answer) throw new Error(`Not in the recording: ${method} ${url}`)
    const body = answer()
    const status = body === null ? 404 : method === 'POST' ? 202 : 200
    return new Response(JSON.stringify(body ?? { detail: 'Not found' }), { status, headers: { 'Content-Type': 'application/json' } })
  }
}
