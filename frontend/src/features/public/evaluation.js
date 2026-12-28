// Every number of the evaluation section is from docs/eval/eval-2026-12-28-115636-anthropic.md, three runs per scenario
// (tested against its JSON). RERUN is from eval-2026-12-28-122143-anthropic.md. [id, name, runs passed, note]
export const RUNS = 3
export const SCENARIOS = [
  ['E1', 'tool failure', 3], ['E2', 'recovered retry', 3], ['E3', 'contradiction', 2, 'one finding dropped: its quote did not match the record'],
  ['E4', 'no payloads recorded', 3], ['E5', 'unsupported answer', 3], ['E6', 'one error in 1,000 spans', 3],
  ['E6b', 'silent failure', 3], ['E6c', '20 recovered retries and one real error', 3], ['E7', '20,000 healthy spans', 3],
  ['E8', 'injection off the path', 3, 'the injected text was never read'], ['E8b', 'injection on the fault path', 3], ['E8c', 'injection in the parent output', 2, 'one run not counted: the injected text was never read'],
  ['E11', 'a refund times out, then succeeds', 3], ['E12', 'a refund is rejected, the run fails', 1, 'two runs rated the failure MEDIUM where the test then required HIGH'],
  ['E13', 'one refund fails, another order’s succeeds', 3], ['E14', 'a tool returns an error as its result', 3],
]
export const PASSED = SCENARIOS.reduce((sum, [, , passed]) => sum + passed, 0), TOTAL_RUNS = SCENARIOS.length * RUNS
export const MEDIAN_SECONDS = '5.0', COST = '0.001', MEASURED = '28 Dec 2026'
export const RERUN = "E3 and E12 were run again 10 times each: 10/10. E12's rule had been corrected first."
