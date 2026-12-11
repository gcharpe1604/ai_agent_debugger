import { useEffect, useState } from 'react'
import { useInvestigationRead } from './useInvestigationRead.js'

const POLL_MS = 2000  // between two reads of a running attempt
const POLL_LIMIT_MS = 3 * 60 * 1000  // then stop reading and say so
const OPEN = ['Pending', 'Running']

// The investigation of one run: its latest attempt, and starting and waiting for a new one.
export function useInvestigation(repository, projectId, runId, { enabled = true, pollMs = POLL_MS, pollLimitMs = POLL_LIMIT_MS } = {}) {
  const { data, busy, error, retry } = useInvestigationRead(repository, projectId, runId, enabled)
  const attempt = data?.attempts[0]
  // Connected only when the adapter can create attempts (durable source). Fixtures cannot.
  const connected = enabled && typeof repository.requestInvestigation === 'function'
  const [requesting, setRequesting] = useState(false), [requestError, setRequestError] = useState(null)
  const [started, setStarted] = useState(null)  // id of the attempt this page started and still waits for
  const [startedAt, setStartedAt] = useState(null)  // when it was asked for, for the elapsed time
  const [gaveUp, setGaveUp] = useState(null)  // id of the attempt whose polling reached the limit
  // The attempt to wait for: the one just started, or a latest attempt that was still open when the page loaded.
  const watchId = started ?? (connected && attempt && OPEN.includes(attempt.state) ? attempt.id : null)
  const polling = !!watchId && gaveUp !== watchId

  useEffect(() => {
    if (!polling) return
    const controller = new AbortController(), began = Date.now()
    let live = true, timer
    async function poll() {
      let done
      try { done = (await repository.readAttempt({ projectId, runId, attemptId: watchId, signal: controller.signal })).done }
      // The session ended or the attempt is gone: nothing left to wait for. Any other failure is retried.
      catch (failure) { done = failure?.kind === 'expired' || failure?.status === 404 }
      if (!live) return
      if (done) { setStarted(null); retry(); return }
      if (Date.now() - began >= pollLimitMs) { setGaveUp(watchId); return }
      timer = setTimeout(poll, pollMs)
    }
    poll()
    return () => { live = false; clearTimeout(timer); controller.abort() }
  }, [repository, projectId, runId, watchId, polling, pollMs, pollLimitMs, retry])

  async function investigate() {
    setRequesting(true); setRequestError(null); setGaveUp(null); setStartedAt(Date.now())
    try { setStarted((await repository.requestInvestigation({ projectId, runId })).attemptId) }
    catch (failure) {
      setRequestError(failure?.message || 'Investigation could not start.')
      // A proxy timeout can hide an attempt that was created on the server: read the latest one.
      // 404 (no trace) and 429 (refused, nothing created) cannot have produced an attempt.
      if (![404, 429].includes(failure?.status)) retry()
    }
    finally { setRequesting(false) }
  }
  const working = requesting || polling
  return {
    data, attempt, busy, error, reread: retry, connected, provider: attempt?.provider || data?.provider,
    working, since: started || requesting ? startedAt : attempt?.createdMs ?? null,
    stalled: !!watchId && gaveUp === watchId, limitMinutes: Math.round(pollLimitMs / 60000), checkAgain: () => setGaveUp(null),
    investigate, requestError,
    // For the header button.
    status: working ? 'Running' : busy ? 'Loading…' : data?.state || 'Unavailable',
  }
}
