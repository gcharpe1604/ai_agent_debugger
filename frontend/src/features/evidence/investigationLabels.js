// Plain words for what the investigator returns. Every code the backend can send has
// an entry: investigationLabels.test.js reads the code lists from the backend source.

export const PRIORITIES = ['HIGH', 'MEDIUM', 'LOW']

export const CLAIM_LABELS = {
  observed_failure: 'Observed failure',
  recovered_failure: 'Recovered retry',
  inconsistency: 'Inconsistency',
  suspected_origin: 'Possible origin',
  completeness: 'Coverage note',
  reported_error: 'Reported an error',
}

// Evidence fields, as the row of a finding names them.
export const FIELD_LABELS = {
  status_code: 'Status',
  status_description: 'Status message',
  error_type: 'Error type',
  span_name: 'Span name',
  attempt: 'Attempt',
  retry_of_span_id: 'Retry of',
  attribute: 'Attribute',
  event: 'Event',
  input_payload: 'Input',
  output_payload: 'Output',
  error_payload: 'Error details',
}

// A claim that verification dropped.
export const REJECTION_LABELS = {
  unknown_span: 'cited a span that is not in this trace',
  unseen_span: 'cited a span it never read',
  ambiguous_version: 'did not say which version of a conflicting span it meant',
  unknown_event: 'cited an event that is not on the span',
  unknown_field: 'cited an attribute that is not on the span',
  field_not_recorded: 'cited a value that was not recorded',
  quote_mismatch: 'quote not found in what it read',
  unknown_relationship: 'claimed a link between spans that is not recorded',
  unsupported_suspect: 'blamed a span without citing any evidence from it',
  no_failure_evidence: 'claimed a failure without citing an error',
  no_reported_error: 'claimed a reported error the span\'s output does not show',
  insufficient_evidence: 'did not cite enough evidence for the claim',
  unsupported_suspicion: 'did not connect the suspected origin to a failing span',
  duplicate: 'repeated an earlier claim',
}

// A change verification made to a claim it kept.
export const ADJUSTMENT_LABELS = {
  relation_dropped: 'an unsupported link was removed',
  clamped_recovered_retry: 'priority lowered, because a retry recovered',
  clamped_suspicion: 'priority lowered, because it is a suspicion, not a recorded failure',
  clamped_priority: 'priority lowered, because the evidence is limited',
  clamped_claim_priority: 'priority lowered to the most this kind of claim can have',
  // Attempt-level, not per claim: the model's notes were over a length limit and were cut.
  trimmed_text: 'Some notes were shortened',
}

const upper = text => text.charAt(0).toUpperCase() + text.slice(1)
export const claimLabel = type => CLAIM_LABELS[type] || upper(String(type).replaceAll('_', ' '))
export const fieldLabel = field => FIELD_LABELS[field] || upper(String(field).replaceAll('_', ' '))
export const rejectionLabel = code => REJECTION_LABELS[code] || 'did not pass verification'
export const adjustmentLabel = code => ADJUSTMENT_LABELS[code] || 'adjusted by verification'

// Why the run was cut short and had to submit what it had.
export const FORCED_LABELS = {
  turns: 'Stopped early: it used all its model turns.',
  tool_calls: 'Stopped early: it used all its tool calls.',
  wall_clock: 'Stopped early: it ran out of time.',
  input_tokens: 'Stopped early: it read as much as it is allowed to.',
  end_turn: 'The model stopped without submitting, so it was asked to submit.',
  max_tokens: 'The model answer was cut off, so it was asked to submit.',
  malformed: 'The model answer could not be read, so it was asked to submit.',
}

const types = { run: 'run', agent: 'agent', model: 'model', tool: 'tool', retrieval: 'retrieval', api: 'API', state: 'state', custom: 'custom' }
const statuses = { ERROR: 'failing', OK: 'successful', UNSET: 'unset-status' }
const more = args => args.cursor ? ' (next page)' : ''
const STEPS = {
  list_spans: args => `Listed ${[statuses[args.status], types[args.operation_type], 'spans'].filter(Boolean).join(' ')}${args.name_contains ? ` named like '${args.name_contains}'` : ''}${more(args)}`,
  get_span: (args, span) => `Read ${span(args.span_id)}${args.fields?.length ? ` (${args.fields.join(', ')})` : ''}${args.offset ? ', continued' : ''}`,
  get_path: (args, span) => `Looked at what led to ${span(args.span_id)}`,
  get_children: (args, span) => `Listed the steps inside ${span(args.span_id)}${more(args)}`,
  search_trace: args => `Searched for '${args.text}'${more(args)}`,
  submit_findings: () => 'Submitted findings',
}
export const STEP_TOOLS = Object.keys(STEPS)
// One tool call, in plain words. `spanName` turns a span ID into a name.
export function stepLabel(step, spanName = id => id) {
  const write = Object.hasOwn(STEPS, step.tool) ? STEPS[step.tool] : null
  return write ? write(step.args || {}, id => id ? spanName(id) : 'a span') : `Used ${step.tool}`
}
