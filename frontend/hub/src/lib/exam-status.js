// Exam status vocabulary and file limits, mirroring backend/exams (services.py,
// lifecycle.py, settings EXAM_FILE_MAX_BYTES / EXAM_MAX_FILES_PER_UPLOAD). Keep in step.
import { PERMISSIONS, can } from './access';
import { startOpensAt } from './session-lifecycle';

const toMs = (value) => (typeof value === 'number' ? value : new Date(value).getTime());
const DAY_MS = 24 * 60 * 60 * 1000;

/**
 * Where a chapter exam stands (backend exams.lifecycle), from its stored
 * status and its Start Exam / Mark as Completed -- Scheduled -> In Progress ->
 * Completed (its result pending) -> Scored:
 *  - 'scheduled': SCHEDULED, nobody started it, its scheduled end still ahead;
 *  - 'in_progress': started, before its scheduled end;
 *  - 'awaiting_completion': started, its scheduled end passed, not yet marked completed;
 *  - 'not_started': nobody started it by its scheduled end (only cancelling is left);
 *  - 'completed': ATTENDED, its score still to record ("Result Pending");
 *  - 'scored': ATTENDED with its score (exams scored before the lifecycle too);
 *  - 'cancelled'.
 */
export function examState(exam, now = Date.now()) {
  const status = (exam?.status || '').toLowerCase();
  if (status === 'cancelled') return 'cancelled';
  if (status === 'attended') return exam.score != null && exam.max_score != null ? 'scored' : 'completed';
  const ended = toMs(now) >= toMs(exam?.end_time);
  if (exam?.started_at) return ended ? 'awaiting_completion' : 'in_progress';
  return ended ? 'not_started' : 'scheduled';
}

export const EXAM_STATE_LABEL = {
  scheduled: 'Scheduled',
  in_progress: 'In Progress',
  awaiting_completion: 'Awaiting Completion',
  not_started: 'Not Started',
  completed: 'Completed',
  scored: 'Scored',
  cancelled: 'Cancelled',
};
export const EXAM_STATE_VARIANT = {
  scheduled: 'secondary',
  in_progress: 'info',
  awaiting_completion: 'warning',
  not_started: 'warning',
  completed: 'info',
  scored: 'success',
  cancelled: 'destructive',
};

/**
 * Status-only label for a chapter exam (examState). The marks never appear
 * here -- the tables have their own Score column; a completed exam still to be
 * scored also gets a "Result Pending" chip (components/exams/exam-status-badge).
 */
export function examStatusLabel(exam, now = Date.now()) {
  return EXAM_STATE_LABEL[examState(exam, now)];
}

/**
 * What a chapter exam offers `user` in the Exams table's action column, for
 * whoever holds Record Exam Results -- the student's mentor and the
 * administrators; the API also checks the student is theirs:
 *  - 'starts_in' (`at`, its start): nobody started it, the 5-minute window is
 *    not open yet and the exam is within the next 24 hours;
 *  - 'start': from `start_opens_at` (the server's 5 minutes before the start)
 *    until its scheduled end, nobody has started it -- Start Exam;
 *  - 'complete': started and not completed, before or after its scheduled end
 *    -- Join Meet and Mark as Completed;
 *  - 'record_result': completed, its result still to record; 'edit_result': scored.
 * Null otherwise: not started by its end (it can only be cancelled), cancelled,
 * further than a day away, or a viewer without the permission.
 */
export function examAction(exam, user, now = Date.now()) {
  if (!can(user, PERMISSIONS.recordExamResult)) return null;
  const state = examState(exam, now);
  if (state === 'scheduled') {
    if (toMs(now) >= startOpensAt(exam).getTime()) return { kind: 'start' };
    const at = new Date(exam.start_time);
    return at.getTime() - toMs(now) <= DAY_MS ? { kind: 'starts_in', at } : null;
  }
  if (state === 'in_progress' || state === 'awaiting_completion') return { kind: 'complete' };
  if (state === 'completed') return { kind: 'record_result' };
  if (state === 'scored') return { kind: 'edit_result' };
  return null;
}

/** Whether a chapter exam may still be rescheduled or cancelled: scheduled, and nobody has started it. */
export function examChangeable(exam) {
  return (exam?.status || '').toLowerCase() === 'scheduled' && !exam?.started_at;
}

export const ADDITIONAL_STATUS_LABEL = { assigned: 'Assigned', submitted: 'Submitted', scored: 'Scored' };
export const ADDITIONAL_STATUS_VARIANT = { assigned: 'info', submitted: 'warning', scored: 'success' };

/**
 * Performance colour for an X/Y result, on the Learn app's thresholds:
 * >= 80% success, >= 60% warning, else destructive. Null when there is no
 * usable score, so the caller keeps its empty display.
 */
export function scoreToneClass(score, maxScore) {
  if (score == null || maxScore == null || Number(maxScore) <= 0) return null;
  const pct = (Number(score) / Number(maxScore)) * 100;
  if (pct >= 80) return 'text-success';
  if (pct >= 60) return 'text-warning';
  return 'text-destructive';
}

/** Status-only label for an additional exam; the Score column carries the marks. */
export function additionalExamStatusLabel(exam) {
  const status = (exam?.status || '').toLowerCase();
  return ADDITIONAL_STATUS_LABEL[status] || 'Assigned';
}

export const EXAM_ALLOWED_MIME = [
  'application/pdf',
  'image/png',
  'image/jpeg',
  'image/webp',
  'image/heic',
  'image/heif',
];
export const EXAM_ACCEPT = EXAM_ALLOWED_MIME.join(',');
export const EXAM_MAX_FILE_BYTES = 25 * 1024 * 1024;
export const EXAM_MAX_FILES = 10;

export const isAllowedExamMime = (mime) => EXAM_ALLOWED_MIME.includes((mime || '').toLowerCase());
export const isHttpsUrl = (value) => /^https:\/\/\S+$/i.test((value || '').trim());

export function formatBytes(bytes) {
  if (bytes == null) return '';
  if (bytes < 1024) return `${bytes} B`;
  if (bytes < 1024 * 1024) return `${Math.round(bytes / 1024)} KB`;
  return `${(bytes / (1024 * 1024)).toFixed(1)} MB`;
}

// The largest "out of" a chapter or additional exam may be marked on (backend exams.models.EXAM_MAX_SCORE).
export const EXAM_MAX_SCORE = 200;

/**
 * Why an exam score cannot be saved, or null when it can: whole numbers,
 * 0 <= score <= maximum <= EXAM_MAX_SCORE -- the backend's rule, so the form
 * refuses what the API would.
 */
export function examScoreProblem(score, maxScore) {
  const s = String(score ?? '').trim();
  const m = String(maxScore ?? '').trim();
  if (s === '' || m === '') return 'Enter both the score and the maximum.';
  const sv = Number(s);
  const mv = Number(m);
  if (!Number.isInteger(sv) || !Number.isInteger(mv)) return 'Use whole numbers.';
  if (sv < 0) return 'Score cannot be negative.';
  if (mv < 1) return 'Maximum must be at least 1.';
  if (mv > EXAM_MAX_SCORE) return `Maximum cannot be more than ${EXAM_MAX_SCORE}.`;
  if (sv > mv) return 'Score cannot exceed the maximum.';
  return null;
}

/** Score form rule shared by the result dialog and the grade sheet. */
export function isScoreValid(score, maxScore) {
  return examScoreProblem(score, maxScore) === null;
}
