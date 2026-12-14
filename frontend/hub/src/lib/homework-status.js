// Homework status vocabulary (the Hub's lib/homework.ts labels), mirroring
// backend/homework: ASSIGNED -> SUBMITTED -> SCORED.
export const HOMEWORK_STATUS_LABEL = { assigned: 'Assigned', submitted: 'Awaiting review', scored: 'Scored' };

// The largest "out of" a homework may be graded on (backend homework.models.HOMEWORK_MAX_SCORE).
export const HOMEWORK_MAX_SCORE = 200;

/**
 * Why a homework grade cannot be saved, or null when it can: whole numbers,
 * 0 <= score <= maximum <= HOMEWORK_MAX_SCORE -- the backend's rule, so the
 * form refuses what the API would.
 */
export function homeworkScoreProblem(score, maxScore) {
  const s = String(score ?? '').trim();
  const m = String(maxScore ?? '').trim();
  if (s === '' || m === '') return 'Enter both the score and the maximum.';
  const sv = Number(s);
  const mv = Number(m);
  if (!Number.isInteger(sv) || !Number.isInteger(mv)) return 'Use whole numbers.';
  if (sv < 0) return 'Score cannot be negative.';
  if (mv < 1) return 'Maximum must be at least 1.';
  if (mv > HOMEWORK_MAX_SCORE) return `Maximum cannot be more than ${HOMEWORK_MAX_SCORE}.`;
  if (sv > mv) return 'Score cannot exceed the maximum.';
  return null;
}
export const HOMEWORK_STATUS_VARIANT = { assigned: 'info', submitted: 'warning', scored: 'success' };

/** Status-only label for tables that have a Score column (same split as exams). */
export function homeworkStatusLabel(hw) {
  const status = (hw?.status || '').toLowerCase();
  return HOMEWORK_STATUS_LABEL[status] || 'Assigned';
}

/** Badge label for places with no Score column beside it: "Scored 40/50". */
export function homeworkBadgeLabel(hw) {
  const status = (hw?.status || '').toLowerCase();
  if (status === 'scored' && hw.score != null && hw.max_score != null) {
    return `Scored ${hw.score}/${hw.max_score}`;
  }
  return homeworkStatusLabel(hw);
}
