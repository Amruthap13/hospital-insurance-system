// Presentation helpers for the Phase 7 agent screens. Framework-free so they can be
// unit-tested directly with `node --test` (Node strips the type annotations).

export type AgentSource = { source_number?: number | null; chunk_id?: string | null; policy_version_id: string | null; section: string | null; similarity?: number | null }
export type AgentActionRecord = { id: string; node_name: string; tool_name: string | null; status: string; error: string | null; created_at: string }
export type WorkflowResult = { route?: string; status?: string; missing_documents?: string[]; missing_information?: string[]; documents_requiring_review?: string[]; documents_processing?: string[]; eligibility?: { id: string; status: string; reasons: string[] } | null; notifications_created?: number; limitations?: string[] }
export type AgentRunRecord = { id: string; status: string; parent_run_id: string | null; started_at: string; completed_at: string | null; error: string | null; result: WorkflowResult | null; actions: AgentActionRecord[] }

export const WAITING_RUN_STATUSES = ['WAITING_HUMAN', 'WAITING_PROCESSING', 'WAITING_PATIENT']

export function statusLabel(status: string) { return status.replace(/_/g, ' ').toLowerCase().replace(/(^|\s)\S/g, (char: string) => char.toUpperCase()) }

export function sourceLabel(source: AgentSource) {
  const version = source.policy_version_id ? source.policy_version_id.slice(0, 8) : 'unknown'
  const relevance = source.similarity != null ? ` · relevance ${Math.round(source.similarity * 100)}%` : ''
  return `[SOURCE ${source.source_number ?? '?'}] policy version ${version} · ${source.section ?? 'section'}${relevance}`
}

export function canResume(run: AgentRunRecord | undefined) { return Boolean(run && WAITING_RUN_STATUSES.includes(run.status)) }

export function workflowSteps(run: AgentRunRecord) {
  return run.actions.map(action => `${action.node_name}${action.status === 'RETRYING' ? ' (retried)' : action.status === 'FAILED' ? ' (failed)' : ''}`).join(' → ')
}

export function workflowSummary(run: AgentRunRecord) {
  if (run.error) return `Failed: ${run.error}`
  const result = run.result ?? {}
  const parts: string[] = []
  if (result.missing_documents?.length) parts.push(`Missing documents: ${result.missing_documents.join(', ')}`)
  if (result.missing_information?.length) parts.push(`Missing information: ${result.missing_information.join(', ')}`)
  if (result.documents_processing?.length) parts.push(`${result.documents_processing.length} document(s) still processing`)
  if (result.documents_requiring_review?.length) parts.push(`${result.documents_requiring_review.length} document(s) awaiting staff review`)
  if (result.eligibility) parts.push(`Deterministic eligibility: ${statusLabel(result.eligibility.status)}${result.eligibility.reasons.length ? ` (${result.eligibility.reasons.join('; ')})` : ''}`)
  if (result.notifications_created) parts.push('Patient notified')
  return parts.join(' · ') || 'No further action required'
}
