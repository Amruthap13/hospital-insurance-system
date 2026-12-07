// Tests the real Phase 8 insurer presentation helpers in src/insurerFormat.ts (Node strips TS types).
import test from 'node:test'
import assert from 'node:assert/strict'
import { canRecordManualDecision, decisionLabel, decisionSource, decisionTone, errorDetailMessage, patientInsurerLines, submissionStatusLabel } from '../src/insurerFormat.ts'

const base = { submission_status: 'COMPLETED', insurer_name: 'Sim', submission_count: 1, claim_reference: 'SIM-CLM-1', submitted_at: '2026-12-05T10:00:00Z',
  decision: 'APPROVED', decision_reason: 'All 7 configured insurer rules passed.', approved_amount: 450, conditions: ['Patient co-payment of 10% (50)'],
  reference_number: 'SIM-DEC-1', responded_at: '2026-12-05T10:00:01Z', additional_requirements: [], next_steps: ['Keep your reference number.'] }

test('approved decisions show the amount and conditions but not the internal reason', () => {
  const lines = patientInsurerLines(base)
  assert.deepEqual(lines, ['Insurer: Insurer decision received', 'Decision: Approved (reference SIM-DEC-1)', 'Approved amount: 450', 'Conditions: Patient co-payment of 10% (50)'])
  assert.equal(decisionTone('APPROVED'), 'success')
})

test('rejections show the reason and additional-information requests list only outstanding items', () => {
  assert.ok(patientInsurerLines({ ...base, decision: 'REJECTED', approved_amount: null, conditions: [], decision_reason: 'Cosmetic exclusion.' }).includes('Reason: Cosmetic exclusion.'))
  const info = patientInsurerLines({ ...base, submission_status: 'INFORMATION_REQUESTED', decision: 'ADDITIONAL_INFORMATION_REQUIRED', approved_amount: null, conditions: [], decision_reason: 'Bill unreadable.',
    additional_requirements: [{ code: 'DOCUMENT_FIELD_UNREADABLE', document_type: 'HOSPITAL_BILL', reason: 'Upload a clearer copy', resolved: false }, { code: 'DOCUMENT_REQUIRED', document_type: 'DIAGNOSTIC_REPORT', resolved: true }] })
  assert.ok(info.includes('Requested: HOSPITAL_BILL — Upload a clearer copy'))
  assert.ok(!info.join(' ').includes('DIAGNOSTIC_REPORT'))
  assert.equal(decisionLabel('ADDITIONAL_INFORMATION_REQUIRED'), 'Additional information required')
  assert.equal(decisionTone('REJECTED'), 'danger')
  assert.deepEqual(patientInsurerLines(null), [])
})

test('submission status and decision source labels', () => {
  assert.equal(submissionStatusLabel('NOT_SUBMITTED'), 'Not yet submitted to the insurer')
  assert.equal(submissionStatusLabel('IN_REVIEW'), 'With the insurer for manual review')
  assert.equal(decisionSource('MANUAL_REVIEWER'), 'insurer manual reviewer')
  assert.equal(decisionSource('DECISION_ENGINE'), 'insurer rules engine')
  assert.equal(decisionLabel(null), 'No decision yet')
})

test('manual decisions are offered only while the latest decision is MANUAL_REVIEW', () => {
  const state = (decisions) => ({ application_id: 'a', application_status: 'UNDER_REVIEW', summary: base, submissions: [{ id: 's', submission_number: 1, claim_reference: 'c', insurer_name: 'Sim', requested_amount: 1, submitted_at: '', previous_submission_id: null, decisions }] })
  assert.equal(canRecordManualDecision(state([{ decision: 'MANUAL_REVIEW' }])), true)
  assert.equal(canRecordManualDecision(state([{ decision: 'MANUAL_REVIEW' }, { decision: 'APPROVED' }])), false)
  assert.equal(canRecordManualDecision({ ...state([]), submissions: [] }), false)
  assert.equal(canRecordManualDecision(null), false)
})

test('API error details are readable for strings, validation lists and submission blockers', () => {
  assert.equal(errorDetailMessage('Not found', 404), 'Not found')
  assert.equal(errorDetailMessage([{ msg: 'Field required' }, { msg: 'Too long' }], 422), 'Field required; Too long')
  assert.equal(errorDetailMessage({ message: 'Application cannot be submitted to the insurer', blockers: [{ code: 'NOT_ELIGIBLE', message: 'Not eligible.' }, { code: 'DOCUMENT_MISSING', message: 'Bill missing.' }] }, 409),
    'Application cannot be submitted to the insurer: Not eligible. Bill missing.')
  assert.equal(errorDetailMessage(undefined, 500), 'Request failed (500)')
})

test('open insurer requests drive the patient documents page', async () => {
  const { openInsurerRequests, insurerFlaggedDocumentIds } = await import('../src/insurerFormat.ts')
  const applications = [
    { id: 'app-1', insurer: { ...base, decision: 'ADDITIONAL_INFORMATION_REQUIRED', additional_requirements: [
      { code: 'DOCUMENT_FIELD_UNREADABLE', document_type: 'HOSPITAL_BILL', document_id: 'doc-bill', field: 'bill_amount', reason: 'Unreadable', resolved: false },
      { code: 'DOCUMENT_REQUIRED', document_type: 'DIAGNOSTIC_REPORT', reason: 'Needed', resolved: false },
      { code: 'DOCUMENT_REQUIRED', document_type: 'PRESCRIPTION', resolved: true }] } },
    { id: 'app-2', insurer: null }, { id: 'app-3' },
  ]
  assert.deepEqual(openInsurerRequests(applications).map(item => `${item.application_id}:${item.document_type}`), ['app-1:HOSPITAL_BILL', 'app-1:DIAGNOSTIC_REPORT'])
  assert.deepEqual([...insurerFlaggedDocumentIds(applications)], ['doc-bill'])
  assert.deepEqual(openInsurerRequests(null), [])
})
