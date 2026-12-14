// Where the session scheduling forms -- New Session, Reschedule and a series' make-up class -- show what was refused,
// so it is seen where it was caused: beside a class's date and time when it is about that time (it has already
// passed, START_IN_PAST, or it clashes with another class, a Demo/Diagnostic booking or an exam), and otherwise as a
// general error beside the form's primary action. The API's words are shown as they came; this only places them.

const TIME_CODES = new Set([
  'START_IN_PAST',
  'STUDENT_SESSION_CONFLICT',
  'TUTOR_SESSION_CONFLICT',
  'TUTOR_BOOKING_CONFLICT',
  'SERIES_ITEMS_OVERLAP',
]);
// An exam clash carries no code: "Class 2 conflicts with the exam ...", "Time conflict with the exam ...".
const EXAM_CLASH = /\bconflicts? with the exam\b/i;

/** Whether a refusal (describeApiError's `{ code, message }`) is about the date and time that was sent. */
export function isTimeRefusal(described) {
  if (!described || typeof described !== 'object') return false;
  return TIME_CODES.has(described.code) || EXAM_CLASH.test(described.message || '');
}

/** The class of a series a refusal names, as an index ("Class 3 conflicts ..." -> 2); null when it names none. */
export function classIndexIn(message) {
  const match = /^Class (\d+)\b/.exec(message || '');
  return match ? Number(match[1]) - 1 : null;
}

/**
 * Which parts of a class's date and time an error about it marks invalid, as `part => boolean` for 'date', 'hour',
 * 'minute' and 'meridiem': the ones still missing when some are (Please complete ...), otherwise all four (the time
 * has passed, or clashes).
 */
export function invalidParts(slot) {
  const missing = { date: !slot?.date, hour: !slot?.hour, minute: !slot?.minute, meridiem: !slot?.meridiem };
  const incomplete = Object.values(missing).some(Boolean);
  return (part) => (incomplete ? missing[part] : true);
}

/**
 * Brings a shown error into view inside `scope` and puts the focus where it points: a field's error
 * (`[data-error-scope]`, the message together with its controls) is scrolled into view and its first control marked
 * aria-invalid is focused; a general error, about no one field, is scrolled into view on its own.
 */
export function revealError(scope) {
  if (!scope) return;
  const target = scope.querySelector('[data-error-scope]') || scope.querySelector('[data-scheduling-error]');
  target?.scrollIntoView?.({ block: 'nearest' });
  scope.querySelector('[aria-invalid="true"]')?.focus?.({ preventScroll: true });
}
