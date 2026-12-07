import { describe, expect, it } from 'vitest'
import { niceTicks } from './chartTicks.js'

describe('niceTicks', () => {
  it.each([
    [1, [0, 1, 2]],
    [3, [0, 1, 2, 3]],
    [7, [0, 2, 4, 6, 8]],
    [13, [0, 5, 10, 15]],
    [48, [0, 20, 40, 60]],
    [230, [0, 100, 200, 300]],
  ])('max %i gives %j', (max, ticks) => {
    expect(niceTicks(max)).toEqual(ticks)
  })

  it('always gives 3–5 integer ticks from 0 with the top at or above max', () => {
    for (let max = 1; max <= 5000; max++) {
      const ticks = niceTicks(max)
      expect(ticks.length).toBeGreaterThanOrEqual(3)
      expect(ticks.length).toBeLessThanOrEqual(5)
      expect(ticks[0]).toBe(0)
      expect(ticks.every(Number.isInteger)).toBe(true)
      expect(ticks.at(-1)).toBeGreaterThanOrEqual(max)
      const step = ticks[1]
      expect(step / 10 ** Math.floor(Math.log10(step))).toSatisfy(f => [1, 2, 5].includes(f))
    }
  })
})
