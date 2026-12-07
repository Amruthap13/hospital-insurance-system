// Tests the real agent presentation helpers in src/agentFormat.ts (Node strips TS types).
import test from 'node:test'
import assert from 'node:assert/strict'
import { canResume, sourceLabel, statusLabel, workflowSteps, workflowSummary } from '../src/agentFormat.ts'

const run = (overrides = {}) => ({ id: 'run-1', status: 'COMPLETED', parent_run_id: null, started_at: '2026-12-05T00:00:00Z', completed_at: null, error: null, result: null, actions: [], ...overrides })

test('citations show source number, policy version, section, and relevance', () => {
  const label = sourceLabel({ source_number: 2, chunk_id: 'c', policy_version_id: '12345678-aaaa-bbbb-cccc-000000000000', section: 'chunk-3', similarity: 0.876 })
  assert.equal(label, '[SOURCE 2] policy version 12345678 · chunk-3 · relevance 88%')
  assert.equal(sourceLabel({ policy_version_id: null, section: null }), '[SOURCE ?] policy version unknown · section')
})

test('only waiting workflow runs can be resumed', () => {
  for (const status of ['WAITING_HUMAN', 'WAITING_PROCESSING', 'WAITING_PATIENT']) assert.equal(canResume(run({ status })), true)
  for (const status of ['COMPLETED', 'FAILED', 'RESUMED', 'RUNNING']) assert.equal(canResume(run({ status })), false)
  assert.equal(canResume(undefined), false)
})

test('workflow summary reports missing items, review routing, and deterministic eligibility', () => {
  const waiting = run({ status: 'WAITING_PATIENT', result: { missing_documents: ['IDENTITY_PROOF'], missing_information: ['requested_amount'], documents_requiring_review: ['d1', 'd2'], notifications_created: 1 } })
  assert.equal(workflowSummary(waiting), 'Missing documents: IDENTITY_PROOF · Missing information: requested_amount · 2 document(s) awaiting staff review · Patient notified')
  const done = run({ result: { eligibility: { id: 'e', status: 'INELIGIBLE', reasons: ['Patient age 17 is below 18'] } } })
  assert.equal(workflowSummary(done), 'Deterministic eligibility: Ineligible (Patient age 17 is below 18)')
  assert.equal(workflowSummary(run({ result: {} })), 'No further action required')
  assert.equal(workflowSummary(run({ status: 'FAILED', error: 'RuntimeError: boom' })), 'Failed: RuntimeError: boom')
})

test('workflow steps expose retries and failures from the execution history', () => {
  const actions = [{ node_name: 'load_application', status: 'COMPLETED' }, { node_name: 'coordinate_processing', status: 'RETRYING' }, { node_name: 'coordinate_processing', status: 'COMPLETED' }, { node_name: 'runtime', status: 'FAILED' }]
  assert.equal(workflowSteps(run({ actions })), 'load_application → coordinate_processing (retried) → coordinate_processing → runtime (failed)')
})

test('status labels are human readable', () => {
  assert.equal(statusLabel('WAITING_HUMAN'), 'Waiting Human')
  assert.equal(statusLabel('READY_FOR_DISCHARGE'), 'Ready For Discharge')
})
