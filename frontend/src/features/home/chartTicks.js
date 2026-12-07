// Y-axis ticks for trace counts: a step of 1, 2 or 5 × 10^k (integers only) and
// 3–5 ticks from 0. The axis top is the first tick at or above max, but at
// least two steps, so a tiny max (1) still gets three ticks.
export function niceTicks(max) {
  const value = Math.max(1, Math.ceil(max))
  for (let power = 1; ; power *= 10) {
    for (const factor of [1, 2, 5]) {
      const step = factor * power
      const intervals = Math.max(2, Math.ceil(value / step))
      if (intervals <= 4) return Array.from({ length: intervals + 1 }, (_, index) => index * step)
    }
  }
}
