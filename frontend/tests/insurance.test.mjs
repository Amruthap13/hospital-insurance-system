// Tests the real insurance presentation helpers in src/insuranceFormat.ts (Node strips TS types).
import test from 'node:test'
import assert from 'node:assert/strict'
import { eligibilitySummary, simulatedBadge } from '../src/insuranceFormat.ts'
import { statusLabel } from '../src/agentFormat.ts'

test('patient insurance UI keeps eligibility separate from insurer status', () => {
  const application = { status: 'SUBMITTED', latest_eligibility: { status: 'INELIGIBLE', details: { reasons: ['Waiting period has not elapsed', 'Missing HOSPITAL_BILL'] } } }
  const summary = eligibilitySummary(application.latest_eligibility)
  assert.equal(summary, 'Eligibility: Ineligible · Waiting period has not elapsed; Missing HOSPITAL_BILL')
  assert.equal(statusLabel(application.status), 'Submitted')
  assert.ok(!summary.includes('Submitted'), 'the application status must not leak into the eligibility label')
  assert.ok(!/approved/i.test(summary), 'eligibility is never presented as an approval')
  assert.equal(eligibilitySummary({ status: 'ELIGIBLE', details: { reasons: [] } }), 'Eligibility: Eligible · No rule failures')
  assert.equal(eligibilitySummary(null), 'Eligibility not checked')
})

test('simulated development package data is visibly distinguishable', () => {
  assert.equal(simulatedBadge({ name: 'Development Package', is_simulated: true }), 'Simulated')
  assert.equal(simulatedBadge({ name: 'Real Package', is_simulated: false }), null)
  assert.equal(simulatedBadge({ name: 'Legacy Package' }), null)
})
