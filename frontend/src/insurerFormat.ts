// Presentation helpers for the Phase 8 simulated insurer screens. Framework-free so they can
// be unit-tested directly with `node --test` (Node strips the type annotations).
import { statusLabel } from './agentFormat.ts'

export type InsurerRequest = { code: string; document_type: string; document_id?: string; field?: string; reason?: string; resolved?: boolean }
export type InsurerSummary = {
  submission_status: 'NOT_SUBMITTED' | 'IN_REVIEW' | 'INFORMATION_REQUESTED' | 'COMPLETED'
  insurer_name: string | null; submission_count: number; claim_reference: string | null; submitted_at: string | null
  decision: string | null; decision_reason: string | null; approved_amount: number | null; conditions: string[]
  reference_number: string | null; responded_at: string | null; additional_requirements: InsurerRequest[]; next_steps: string[]
}
export type InsurerRuleResult = { rule: string; outcome: string; explanation: string }
export type InsurerDecisionRecord = {
  id: string; sequence: number; decision: string; reason: string; approved_amount: number | null; conditions: string[]
  missing_requirements: InsurerRequest[]; reference_number: string; decided_by: string; responded_at: string; rule_results: InsurerRuleResult[]
}
export type InsurerSubmissionRecord = {
  id: string; submission_number: number; claim_reference: string; insurer_name: string; requested_amount: number
  submitted_at: string; previous_submission_id: string | null; decisions: InsurerDecisionRecord[]; rules_version?: number
}
export type InsurerBlocker = { code: string; message: string }
export type InsurerState = {
  application_id: string; application_status: string; summary: InsurerSummary; submissions: InsurerSubmissionRecord[]
  readiness?: { ready: boolean; blockers: InsurerBlocker[] }
}

const SUBMISSION_STATUS_LABELS: Record<InsurerSummary['submission_status'], string> = {
  NOT_SUBMITTED: 'Not yet submitted to the insurer',
  IN_REVIEW: 'With the insurer for manual review',
  INFORMATION_REQUESTED: 'Insurer requested more information',
  COMPLETED: 'Insurer decision received',
}

export function submissionStatusLabel(status: InsurerSummary['submission_status']) { return SUBMISSION_STATUS_LABELS[status] ?? statusLabel(status) }

export function decisionTone(decision: string | null | undefined) {
  if (decision === 'APPROVED') return 'success'
  if (decision === 'REJECTED') return 'danger'
  return 'neutral'
}

export function decisionLabel(decision: string | null | undefined) {
  if (!decision) return 'No decision yet'
  return decision === 'ADDITIONAL_INFORMATION_REQUIRED' ? 'Additional information required' : statusLabel(decision)
}

// Patient-facing lines: what the insurer decided and why, without internal rule details.
export function patientInsurerLines(summary: InsurerSummary | null | undefined): string[] {
  if (!summary) return []
  const lines = [`Insurer: ${submissionStatusLabel(summary.submission_status)}`]
  if (summary.decision) lines.push(`Decision: ${decisionLabel(summary.decision)}${summary.reference_number ? ` (reference ${summary.reference_number})` : ''}`)
  if (summary.approved_amount != null) lines.push(`Approved amount: ${summary.approved_amount}`)
  if (summary.decision && summary.decision !== 'APPROVED' && summary.decision_reason) lines.push(`Reason: ${summary.decision_reason}`)
  if (summary.conditions.length) lines.push(`Conditions: ${summary.conditions.join('; ')}`)
  const pending = summary.additional_requirements.filter(item => !item.resolved)
  if (pending.length) lines.push(`Requested: ${pending.map(item => `${item.document_type}${item.reason ? ` — ${item.reason}` : ''}`).join('; ')}`)
  return lines
}

export function decisionSource(decidedBy: string) { return decidedBy === 'MANUAL_REVIEWER' ? 'insurer manual reviewer' : 'insurer rules engine' }

export function latestSubmission(state: InsurerState | null | undefined) {
  return state && state.submissions.length ? state.submissions[state.submissions.length - 1] : undefined
}

export function canRecordManualDecision(state: InsurerState | null | undefined) {
  const submission = latestSubmission(state)
  const latest = submission ? submission.decisions[submission.decisions.length - 1] : undefined
  return latest?.decision === 'MANUAL_REVIEW'
}

// FastAPI errors may carry a string, a validation list, or {message, blockers}.
export function errorDetailMessage(detail: unknown, status: number): string {
  if (typeof detail === 'string') return detail
  if (Array.isArray(detail)) return detail.map(item => (item && typeof item === 'object' && 'msg' in item ? String((item as { msg: unknown }).msg) : String(item))).join('; ')
  if (detail && typeof detail === 'object') {
    const value = detail as { message?: unknown; blockers?: InsurerBlocker[] }
    const blockers = Array.isArray(value.blockers) ? value.blockers.map(item => item.message).join(' ') : ''
    return [typeof value.message === 'string' ? value.message : '', blockers].filter(Boolean).join(': ') || `Request failed (${status})`
  }
  return `Request failed (${status})`
}

// Open (unresolved) insurer information requests across a patient's applications.
export type OpenInsurerRequest = InsurerRequest & { application_id: string }
export function openInsurerRequests(applications: { id: string; insurer?: InsurerSummary | null }[] | null | undefined): OpenInsurerRequest[] {
  return (applications ?? []).flatMap(application => (application.insurer?.additional_requirements ?? [])
    .filter(item => !item.resolved)
    .map(item => ({ ...item, application_id: application.id })))
}

// Documents the insurer explicitly asked to replace (e.g. an unreadable bill); these may be resubmitted.
export function insurerFlaggedDocumentIds(applications: { id: string; insurer?: InsurerSummary | null }[] | null | undefined): Set<string> {
  return new Set(openInsurerRequests(applications).map(item => item.document_id).filter((id): id is string => Boolean(id)))
}
