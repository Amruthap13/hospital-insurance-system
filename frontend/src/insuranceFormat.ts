// Presentation helpers for the insurance screens. Framework-free so they can be
// unit-tested directly with `node --test` (Node strips the type annotations).
import { statusLabel } from './agentFormat.ts'

export type EligibilitySummaryInput = { status: string; details: { reasons: string[] } }

// Eligibility is a deterministic rule check and is always shown separately from the
// application (insurer) status: the two must never be merged into one label.
export function eligibilitySummary(eligibility: EligibilitySummaryInput | null | undefined) {
  if (!eligibility) return 'Eligibility not checked'
  const reasons = eligibility.details.reasons.length ? eligibility.details.reasons.join('; ') : 'No rule failures'
  return `Eligibility: ${statusLabel(eligibility.status)} · ${reasons}`
}

// Simulated development fixtures must be visibly distinguishable from real packages.
export function simulatedBadge(pkg: { is_simulated?: boolean | null }) { return pkg.is_simulated ? 'Simulated' : null }
