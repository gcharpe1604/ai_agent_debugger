import { verdict } from './investigationModel.js'

// An attempt without findings, on the evidence page: its headline, by state and outcome, and what limits it.
export default function InvestigationState({ data }) {
  const attempt = data.attempts[0]
  if (data.state === 'Not requested') return <><h2>Investigation not requested</h2><p>Open the trace to run the investigator on it.</p></>
  if (data.state === 'Pending') return <><h2>Investigation pending</h2><p>No findings are available yet.</p></>
  if (data.state === 'Running') return <><h2>Investigation running</h2><p>No findings are available yet.</p></>
  if (data.state === 'Failed') return <><h2>Investigation failed</h2><p>{attempt?.error}</p></>
  if (data.state !== 'Completed') return <><h2>Investigation unavailable</h2><p>Supplied state: {data.state || 'Unknown'}. Trace inspection remains available.</p></>
  return <><h2>{verdict(attempt).text}</h2>{attempt?.limitations && <p>{attempt.limitations}</p>}</>
}
