// Presentation helpers for the Phase 9 discharge screens. Framework-free so they can be
// unit-tested directly with `node --test` (Node strips the type annotations).
import { statusLabel } from './agentFormat.ts'

export type DischargeCategory = 'CLINICAL' | 'BILLING' | 'INSURANCE' | 'ADMINISTRATIVE'
export type DischargeEvent = { id: string; event_type: string; previous_state: string | null; state: string; code: string | null; notes: string | null; details: Record<string, unknown>; actor_user_id: string; created_at: string }
export type DischargeCheck = { code: string; category: DischargeCategory; label: string; passed: boolean; message: string; exception_allowed: boolean; exception: DischargeEvent | null; stale_exception?: DischargeEvent | null; satisfied: boolean }
export type BillingPayment = { id: string; amount: number; method: string; reference: string | null; notes: string | null; received_at: string }
export type BillingStatementView = { id: string; version: number; line_items: { description: string; amount: number }[]; total_amount: number; notes: string | null; created_at: string }
export type BillingSummary = { statement: BillingStatementView | null; statement_versions?: number; total_amount: number | null; insurer_covered_amount: number | null; insurance_action?: string; patient_responsibility: number | null; paid_amount: number; balance: number | null; payments: BillingPayment[] }
export type DischargeInsurance = { outcome: string; application_id?: string | null; application_status?: string | null; decision_reference: string | null; claim_reference: string | null; approved_amount: number | null; decision_reason: string | null; conditions: string[] }
export type Evaluation = { admission_id: string; state: string; clinically_ready: boolean; ready: boolean; checks: DischargeCheck[]; blockers: DischargeCheck[]; insurance: DischargeInsurance; billing: BillingSummary; policy_version: number }
export type ClinicalNoteView = { id: string; note_type: string; content: string; document_id: string | null; document_name: string | null; supersedes_id: string | null; treatment_id: string | null; author_name: string | null; created_at: string }
export type DischargeTreatment = { id: string; diagnosis: string; treatment_plan: string; status: string; doctor_id: string; doctor_name: string | null; started_at: string | null; completed_at: string | null; status_history: { previous_status: string | null; status: string; notes: string | null; created_at: string }[] }
export type DischargeRecord = { id: string; admission_id: string; reference_number: string; status: string; discharged_at: string; doctor_name: string | null; final_diagnosis: string | null; treatment_summary: string | null; discharge_recommendations: string | null; discharge_instructions: string | null; summary: string; summary_document_id: string | null; summary_document_name: string | null; billing: BillingSummary; insurance: DischargeInsurance; insurance_decision_reference: string | null; patient_name?: string; discharged_by?: string | null; administrative_notes?: string | null; validation?: { policy_version: number; checks: DischargeCheck[] } }
export type AdmissionHeader = { admission_id: string; patient_id: string; patient_name: string | null; medical_record_number: string; reason: string; admission_status: string; admitted_at: string; discharged_at: string | null }
export type AdminDischargeView = AdmissionHeader & { evaluation: Evaluation; treatments: DischargeTreatment[]; current_notes: Record<string, ClinicalNoteView>; note_history: ClinicalNoteView[]; events: DischargeEvent[]; discharge: DischargeRecord | null; administrative_requirements: { code: string; description: string }[] }
export type DoctorDischargeView = AdmissionHeader & { state: string; clinically_ready: boolean; clinical_checks: DischargeCheck[]; treatments: DischargeTreatment[]; current_notes: Record<string, ClinicalNoteView>; note_history: ClinicalNoteView[]; events: DischargeEvent[]; discharge: DischargeRecord | null }
export type QueueItem = AdmissionHeader & { state: string; clinically_ready: boolean; ready: boolean; blockers: { code: string; category: DischargeCategory; message: string }[]; insurance_outcome: string; balance: number | null }
export type PatientDischargeView = { admission_id: string; reason: string; admission_status: string; admitted_at: string; discharged_at: string | null; state: string; clinically_ready: boolean; discharged: boolean; outstanding: string[]; treatments: { diagnosis: string; status: string; doctor_name: string | null }[]; clinical_notes: Record<string, { content: string; document_id: string | null; updated_at: string }>; billing: BillingSummary; insurance: DischargeInsurance; discharge: DischargeRecord | null }

export const NOTE_TYPES = ['FINAL_DIAGNOSIS', 'TREATMENT_SUMMARY', 'DISCHARGE_RECOMMENDATION', 'DISCHARGE_SUMMARY', 'DISCHARGE_INSTRUCTIONS', 'PROGRESS_NOTE'] as const
export const CATEGORY_ORDER: DischargeCategory[] = ['CLINICAL', 'BILLING', 'INSURANCE', 'ADMINISTRATIVE']
export const PAYMENT_METHODS = ['CASH', 'CARD', 'BANK_TRANSFER', 'CHEQUE', 'OTHER'] as const

export function dischargeStateLabel(state: string): string {
  return ({ IN_TREATMENT: 'In treatment', CLINICALLY_READY: 'Clinically ready for discharge', DISCHARGED: 'Discharged' } as Record<string, string>)[state] ?? statusLabel(state)
}

export function stateTone(state: string): 'success' | 'neutral' | 'danger' {
  return state === 'DISCHARGED' || state === 'CLINICALLY_READY' ? 'success' : 'neutral'
}

export function checkTone(check: DischargeCheck): 'success' | 'neutral' | 'danger' {
  if (check.passed) return 'success'
  return check.exception ? 'neutral' : 'danger'
}

export function checkStatusLabel(check: DischargeCheck): string {
  if (check.passed) return 'Satisfied'
  return check.exception ? 'Exception authorized' : 'Outstanding'
}

export function groupChecks(checks: DischargeCheck[]): { category: DischargeCategory; checks: DischargeCheck[] }[] {
  return CATEGORY_ORDER.map(category => ({ category, checks: checks.filter(item => item.category === category) })).filter(group => group.checks.length > 0)
}

export function exceptionCandidates(checks: DischargeCheck[]): DischargeCheck[] {
  return checks.filter(item => item.exception_allowed)
}

export function noteTypeLabel(noteType: string): string {
  return statusLabel(noteType)
}

export function insuranceOutcomeLabel(outcome: string): string {
  return ({ NO_APPLICATION: 'No insurance application (self-pay)', NOT_SUBMITTED: 'Not yet decided by the insurer', APPROVED: 'Approved by insurer', REJECTED: 'Rejected by insurer', MANUAL_REVIEW: 'Insurer manual review pending', ADDITIONAL_INFORMATION_REQUIRED: 'Insurer requested more information' } as Record<string, string>)[outcome] ?? statusLabel(outcome)
}

export function amount(value: number | null | undefined): string {
  return value === null || value === undefined ? '—' : value.toLocaleString('en-US')
}

// Billing lines shown to staff and patients. The insurer amount only appears when it applies.
export function billingLines(billing: BillingSummary): string[] {
  if (!billing.statement) return ['No hospital bill has been recorded yet.']
  const lines = [`Total bill: ${amount(billing.total_amount)} (version ${billing.statement.version})`]
  if (billing.insurer_covered_amount) lines.push(`Covered by insurer: ${amount(billing.insurer_covered_amount)}`)
  lines.push(`Patient responsibility: ${amount(billing.patient_responsibility)}`, `Paid: ${amount(billing.paid_amount)}`)
  const balance = billing.balance ?? 0
  lines.push(balance > 0 ? `Outstanding balance: ${amount(balance)}` : balance < 0 ? `Credit: ${amount(-balance)}` : 'Balance settled')
  return lines
}

export function insuranceLines(insurance: DischargeInsurance): string[] {
  const lines = [insuranceOutcomeLabel(insurance.outcome)]
  if (insurance.decision_reference) lines.push(`Decision reference: ${insurance.decision_reference}`)
  if (insurance.outcome === 'APPROVED' && insurance.approved_amount !== null) lines.push(`Approved amount: ${amount(insurance.approved_amount)}`)
  if (insurance.outcome === 'REJECTED' && insurance.decision_reason) lines.push(`Reason: ${insurance.decision_reason}`)
  if (insurance.conditions.length) lines.push(`Conditions: ${insurance.conditions.join('; ')}`)
  return lines
}

// "Room and board=600" lines -> line items; returns an error message instead when invalid.
export function parseLineItems(text: string): { description: string; amount: number }[] | string {
  const rows = text.split('\n').map(row => row.trim()).filter(Boolean)
  if (!rows.length) return 'Enter at least one line item as "description=amount".'
  const items: { description: string; amount: number }[] = []
  for (const row of rows) {
    const at = row.lastIndexOf('=')
    const description = at > 0 ? row.slice(0, at).trim() : ''
    const value = at > 0 ? Number(row.slice(at + 1).trim()) : NaN
    if (!description || !Number.isInteger(value) || value < 0) return `Invalid line "${row}": use "description=amount" with a whole, non-negative amount.`
    items.push({ description, amount: value })
  }
  return items
}

export function eventLabel(event: DischargeEvent): string {
  const base = statusLabel(event.event_type)
  return event.code ? `${base}: ${event.code}` : base
}

// Patient-facing readiness summary for one admission.
export function patientReadinessLines(view: PatientDischargeView): string[] {
  if (view.discharged && view.discharge) return [`Discharged on ${view.discharge.discharged_at.slice(0, 10)} (reference ${view.discharge.reference_number}).`]
  if (view.admission_status !== 'ADMITTED') return [`Admission ${statusLabel(view.admission_status).toLowerCase()}.`]
  const lines = [view.clinically_ready ? 'Your care team has confirmed you are clinically ready for discharge.' : 'You are still receiving treatment.']
  return lines.concat(view.outstanding.filter(item => !item.startsWith('Your care team')))
}
