import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest'
import { createDurableAdapters } from '../../../data/durableRepository.js'
import recording from './refund-run.json'
import { createRecordedFetcher } from './recordedFetcher.js'
import { parseQuery } from '../../runs/query.js'

const runId = recording.run.run.trace_id, attemptId = recording.latest.attempt_id
const RUN = `/api/v1/projects/default/runs/${runId}`, ATTEMPT = `/api/v1/investigations/${attemptId}`
const json = async response => (await response).json()
const status = async response => (await response).status

let networkFetch
beforeEach(() => { networkFetch = vi.spyOn(globalThis, 'fetch').mockRejectedValue(new Error('network')) })
afterEach(() => { expect(networkFetch).not.toHaveBeenCalled(); vi.restoreAllMocks() })

describe('recorded fetcher', () => {
  it('has no investigation until one is requested, then one running read, then the recording', async () => {
    const fetcher = createRecordedFetcher(recording)
    expect(await status(fetcher(`${RUN}/investigations/latest`))).toBe(404)
    expect(await status(fetcher(ATTEMPT))).toBe(404)
    const posted = await fetcher(`${RUN}/investigations`, { method: 'POST' })
    expect([posted.status, await posted.json()]).toEqual([202, { attempt_id: attemptId }])
    expect((await json(fetcher(ATTEMPT))).status).toBe('running')
    expect(await json(fetcher(ATTEMPT))).toEqual(recording.latest)
    expect(await json(fetcher(`${RUN}/investigations/latest`))).toEqual(recording.latest)
    expect(await json(fetcher(`${ATTEMPT}/steps`))).toEqual(recording.steps)
  })

  it('starts with the finished investigation when asked to, and can still run it again', async () => {
    const fetcher = createRecordedFetcher(recording, { investigated: true })
    expect(await json(fetcher(`${RUN}/investigations/latest`))).toEqual(recording.latest)
    expect(await json(fetcher(ATTEMPT))).toEqual(recording.latest)
    expect(await json(fetcher(`${ATTEMPT}/steps`))).toEqual(recording.steps)
    await fetcher(`${RUN}/investigations`, { method: 'POST' })
    expect((await json(fetcher(ATTEMPT))).status).toBe('running')
    expect((await json(fetcher(ATTEMPT))).status).toBe('completed')
  })

  it('runs again on a second request, and each instance has its own state', async () => {
    const one = createRecordedFetcher(recording), two = createRecordedFetcher(recording)
    for (let round = 0; round < 2; round++) {
      await one(`${RUN}/investigations`, { method: 'POST' })
      expect((await json(one(ATTEMPT))).status).toBe('running')
      expect((await json(one(ATTEMPT))).status).toBe('completed')
    }
    expect(await status(two(`${RUN}/investigations/latest`))).toBe(404)
  })

  it('answers every read the durable adapters make, and never calls the real fetch', async () => {
    const { repository, traceRepository, investigationRepository, projectAdapter } = createDurableAdapters(createRecordedFetcher(recording))
    const [{ id: projectId }] = await projectAdapter.listProjects()
    expect((await repository.listRuns({ projectId, query: parseQuery('') })).total).toBe(1)
    const { spans } = await traceRepository.readTrace({ projectId, runId })
    expect(spans).toHaveLength(8)
    for (const { id } of spans) expect((await traceRepository.readSpan({ projectId, runId, spanId: id })).id).toBe(id)
    const before = await investigationRepository.readInvestigation({ runId })
    expect([before.state, before.provider.kind]).toEqual(['Not requested', 'anthropic'])
    await investigationRepository.requestInvestigation({ runId })
    expect((await investigationRepository.readAttempt({ attemptId })).done).toBe(false)
    expect((await investigationRepository.readAttempt({ attemptId })).done).toBe(true)
    expect((await investigationRepository.readInvestigation({ runId })).attempts[0].findings).toHaveLength(1)
    expect(await investigationRepository.readSteps({ attemptId })).toHaveLength(recording.steps.steps.length)
  })

  it.each([
    ['an unknown path', '/api/v1/health'], ['another run', `/api/v1/projects/default/runs/${'0'.repeat(32)}`],
    ['another span', `${RUN}/spans/${'0'.repeat(16)}`], ['another method', RUN, { method: 'DELETE' }],
  ])('throws for %s', async (_, url, init) => {
    await expect(createRecordedFetcher(recording)(url, init)).rejects.toThrow('Not in the recording')
  })

  it('rejects an aborted request without using up the running read', async () => {
    const fetcher = createRecordedFetcher(recording)
    await fetcher(`${RUN}/investigations`, { method: 'POST' })
    await expect(fetcher(ATTEMPT, { signal: AbortSignal.abort() })).rejects.toMatchObject({ name: 'AbortError' })
    expect((await json(fetcher(ATTEMPT))).status).toBe('running')
  })
})
