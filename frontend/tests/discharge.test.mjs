// Tests the real Phase 9 discharge presentation helpers in src/dischargeFormat.ts (Node strips TS types).
import test from 'node:test'
import assert from 'node:assert/strict'
import { billingLines, checkStatusLabel, checkTone, dischargeStateLabel, exceptionCandidates, groupChecks, insuranceLines, parseLineItems, patientReadinessLines } from '../src/dischargeFormat.ts'

const check = (code, category, passed, extra = {}) => ({ code, category, label: code, passed, message: `${code} message`, exception_allowed: false, exception: null, satisfied: passed, ...extra })

test('checks are grouped in clinical, billing, insurance, administrative order and exceptions are distinguished', () => {
  const checks = [check('PHARMACY_CLEARANCE', 'ADMINISTRATIVE', false, { exception_allowed: true }), check('CLINICALLY_READY', 'CLINICAL', true),
    check('INSURANCE', 'INSURANCE', false, { exception: { id: 'e', event_type: 'EXCEPTION_AUTHORIZED' }, satisfied: true }), check('BILLING_SETTLED', 'BILLING', false, { exception_allowed: true })]
  assert.deepEqual(groupChecks(checks).map(group => group.category), ['CLINICAL', 'BILLING', 'INSURANCE', 'ADMINISTRATIVE'])
  assert.deepEqual(exceptionCandidates(checks).map(item => item.code), ['PHARMACY_CLEARANCE', 'BILLING_SETTLED'])
  assert.equal(checkStatusLabel(checks[2]), 'Exception authorized')
  assert.equal(checkTone(checks[2]), 'neutral')
  assert.equal(checkTone(checks[3]), 'danger')
  assert.equal(checkStatusLabel(checks[1]), 'Satisfied')
})

test('billing lines apply the insurer amount only when it covers the bill', () => {
  const statement = { id: 's', version: 2, line_items: [], total_amount: 1000, notes: null, created_at: '' }
  assert.deepEqual(billingLines({ statement, total_amount: 1000, insurer_covered_amount: 450, patient_responsibility: 550, paid_amount: 300, balance: 250, payments: [] }),
    ['Total bill: 1,000 (version 2)', 'Covered by insurer: 450', 'Patient responsibility: 550', 'Paid: 300', 'Outstanding balance: 250'])
  assert.deepEqual(billingLines({ statement, total_amount: 1000, insurer_covered_amount: 0, patient_responsibility: 1000, paid_amount: 1000, balance: 0, payments: [] }),
    ['Total bill: 1,000 (version 2)', 'Patient responsibility: 1,000', 'Paid: 1,000', 'Balance settled'])
  assert.deepEqual(billingLines({ statement: null, total_amount: null, insurer_covered_amount: null, patient_responsibility: null, paid_amount: 0, balance: null, payments: [] }),
    ['No hospital bill has been recorded yet.'])
})

test('insurance lines keep insurer approval separate from self-pay and pending outcomes', () => {
  assert.deepEqual(insuranceLines({ outcome: 'APPROVED', decision_reference: 'SIM-DEC-1', claim_reference: 'SIM-CLM-1', approved_amount: 450, decision_reason: 'ok', conditions: ['Co-payment 10%'] }),
    ['Approved by insurer', 'Decision reference: SIM-DEC-1', 'Approved amount: 450', 'Conditions: Co-payment 10%'])
  assert.deepEqual(insuranceLines({ outcome: 'REJECTED', decision_reference: 'SIM-DEC-2', claim_reference: null, approved_amount: null, decision_reason: 'Excluded', conditions: [] }),
    ['Rejected by insurer', 'Decision reference: SIM-DEC-2', 'Reason: Excluded'])
  assert.deepEqual(insuranceLines({ outcome: 'NO_APPLICATION', decision_reference: null, claim_reference: null, approved_amount: null, decision_reason: null, conditions: [] }),
    ['No insurance application (self-pay)'])
})

test('billing line items are parsed strictly', () => {
  assert.deepEqual(parseLineItems('Room and board=600\nPharmacy = 150\n'), [{ description: 'Room and board', amount: 600 }, { description: 'Pharmacy', amount: 150 }])
  assert.match(parseLineItems(''), /at least one/)
  assert.match(parseLineItems('Room=12.5'), /Invalid line/)
  assert.match(parseLineItems('=100'), /Invalid line/)
  assert.match(parseLineItems('Room=-1'), /Invalid line/)
})

test('patient readiness lines describe the state without staff detail', () => {
  const base = { admission_id: 'a', reason: 'r', admission_status: 'ADMITTED', admitted_at: '', discharged_at: null, state: 'IN_TREATMENT', clinically_ready: false, discharged: false,
    outstanding: ['Your care team has not yet confirmed you are ready for discharge.', 'Outstanding balance to settle: 50.'], treatments: [], clinical_notes: {}, billing: {}, insurance: {}, discharge: null }
  assert.deepEqual(patientReadinessLines(base), ['You are still receiving treatment.', 'Outstanding balance to settle: 50.'])
  assert.deepEqual(patientReadinessLines({ ...base, clinically_ready: true, outstanding: [] }), ['Your care team has confirmed you are clinically ready for discharge.'])
  assert.deepEqual(patientReadinessLines({ ...base, discharged: true, discharge: { discharged_at: '2026-12-05T10:00:00Z', reference_number: 'DSC-1' } }),
    ['Discharged on 2026-12-05 (reference DSC-1).'])
  assert.equal(dischargeStateLabel('CLINICALLY_READY'), 'Clinically ready for discharge')
})
