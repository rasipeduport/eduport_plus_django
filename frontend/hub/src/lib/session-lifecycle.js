// Where a normal session stands -- Start Session, its tutor's explicit Complete
// Session, Mark Attended and a recorded outcome (backend sessions.lifecycle).
// Notes are the tutor's own record of the class: they never complete it and
// never change its attendance.
// Every moment here is an instant from the API (UTC ISO), so the window is the
// same whatever zone the device is in; only labels are formatted, in the zone
// the Sessions table already reads in. The server decides every start,
// completion, attendance and outcome -- this only says what to offer.

import { PERMISSIONS, can } from './access';

const instant = (iso) => (iso ? new Date(iso).getTime() : NaN);
const ms = (now) => (now instanceof Date ? now.getTime() : now);
const statusOf = (session) => (session?.status || '').toLowerCase();

// The backend's START_EARLY, read only when an answer lacks `start_opens_at`.
const START_EARLY_MS = 5 * 60 * 1000;
// The backend's ATTENDANCE_FALLBACK: without its tutor's completion, a class may be marked attended this long after its end.
const ATTENDANCE_FALLBACK_MS = 60 * 60 * 1000;

/** The first moment its tutor may start the session, as a Date: the API's `start_opens_at`. */
export function startOpensAt(session) {
  const opens = instant(session?.start_opens_at);
  return new Date(Number.isFinite(opens) ? opens : instant(session?.start_time) - START_EARLY_MS);
}

/** Whether `user` is the tutor this session is assigned to (only they start it and complete it). */
export function isAssignedTutor(session, user) {
  const tutorId = session?.tutor_profile?.id ?? session?.tutor ?? null;
  return Boolean(user?.id) && tutorId != null && String(tutorId) === String(user.id);
}

/** Whether the session's scheduled end has passed. */
export function hasEnded(session, now) {
  return ms(now) >= instant(session?.end_time);
}

/**
 * Where the class stands now -- the backend's `class_state`, worked out from
 * the same fields so the page moves on with its clock: 'upcoming' (not
 * started, not ended -- under way with nobody having started it included),
 * 'in_progress' (started, not ended), 'notes_due' (started, ended, its tutor's
 * completion not in: "Awaiting Completion"), 'not_started' (ended with nobody
 * having started it), 'completed' (its tutor's Complete Session -- awaiting
 * attendance while scheduled, attended once attended), 'not_conducted'
 * (No-show / Not Conducted, as recorded) or 'cancelled'.
 */
export function classState(session, now) {
  const status = (session?.status || '').toLowerCase();
  if (status === 'cancelled') return 'cancelled';
  if (status === 'not_conducted') return 'not_conducted';
  if (session?.completed_at) return 'completed';
  if (!hasEnded(session, now)) return session?.started_at ? 'in_progress' : 'upcoming';
  return session?.started_at ? 'notes_due' : 'not_started';
}

/**
 * Whether an administrator or the student's mentor may record its outcome now:
 * once it has ended with no completion, and no homework set through it.
 */
export function mayRecordOutcome(session, now) {
  const state = classState(session, now);
  return (state === 'notes_due' || state === 'not_started') && !session?.homework;
}

/**
 * Whether it may still be cancelled: a scheduled class nobody has started, until its scheduled end. A started
 * class is completed, attended, or -- once it ends -- recorded as its outcome instead.
 */
export function mayCancel(session, now) {
  return statusOf(session) === 'scheduled' && !session?.started_at && !hasEnded(session, now);
}

/**
 * Whether its assigned tutor may complete it (Complete Session): once someone started it, any time -- before or
 * after its scheduled end -- until it is completed; never a cancelled class or one recorded as not conducted. A class
 * attended without its tutor's completion may still be completed.
 */
export function mayComplete(session) {
  const status = statusOf(session);
  return (status === 'scheduled' || status === 'attended') && Boolean(session?.started_at) && !session?.completed_at;
}

/** When it may be marked attended without its tutor's completion: an hour after its scheduled end. */
export function attendanceOpensAt(session) {
  return new Date(instant(session?.end_time) + ATTENDANCE_FALLBACK_MS);
}

/**
 * Whether an administrator or the student's mentor may mark it attended now: a scheduled class its tutor has
 * completed, whenever that was, or -- without that completion -- from an hour after its scheduled end.
 */
export function mayMarkAttended(session, now) {
  if (statusOf(session) !== 'scheduled') return false;
  return Boolean(session?.completed_at) || ms(now) >= attendanceOpensAt(session).getTime();
}

/** Whether staff may edit its resource links (recording, notes, homework): only once it is attended. */
export function mayEditResources(session) {
  return statusOf(session) === 'attended';
}

/** Whether a completed or attended class still lacks its tutor's notes ("Notes Pending"). */
export function notesPending(session) {
  const done = Boolean(session?.completed_at) || statusOf(session) === 'attended';
  return done && Boolean(session?.started_at) && !(session?.notes_link || '').trim();
}

/**
 * Where its tutor's Start stands, for a scheduled session: 'upcoming' (opens
 * at `start_opens_at`, 5 minutes before the class), 'ready', 'started', or
 * 'closed' (its time passed with no start). Null for any other status.
 */
export function startState(session, now) {
  if ((session?.status || '').toLowerCase() !== 'scheduled') return null;
  if (session.started_at) return 'started';
  if (hasEnded(session, now)) return 'closed';
  if (ms(now) >= startOpensAt(session).getTime()) return 'ready';
  return 'upcoming';
}

// How far ahead a student profile's Sessions row counts down to a class ("Starts in ...").
const COUNTDOWN_HORIZON_MS = 24 * 60 * 60 * 1000;

/**
 * The one role rule behind both the Sessions table's Meeting cell and a student profile's Sessions row, from
 * startState and classState: Start Session belongs to the class's assigned tutor alone; the student's mentor and
 * administrators (manage_session) never start it -- they join the tutor's room, in the same window, from 5 minutes
 * before the class until it ends or is completed.
 *  - 'not_open': nobody has started it and the window is not open yet;
 *  - 'start': its assigned tutor, the window open and nobody has started it;
 *  - 'continue': its assigned tutor, started and neither ended nor completed;
 *  - 'join': the student's mentor or an administrator, the window open or the class started, neither ended nor
 *    completed.
 * Null otherwise: completed, attended, ended, cancelled, not conducted -- and always for anyone else, such as a
 * tutor looking at a class assigned to another tutor.
 */
export function sessionRoleAction(session, user, now) {
  const tutor = isAssignedTutor(session, user);
  if (!tutor && !can(user, PERMISSIONS.manageSession)) return null;
  const start = startState(session, now);
  if (start === 'upcoming') return 'not_open';
  if (start === 'ready') return tutor ? 'start' : 'join';
  if (start === 'started' && classState(session, now) === 'in_progress') return tutor ? 'continue' : 'join';
  return null;
}

/**
 * What a student profile's Sessions row offers beside its arrow (sessionRoleAction) -- a pointer, never Start
 * Session itself, which stays on the Sessions page:
 *  - 'starts_in' (`at`: its start): the window not open yet, the class within the next 24 hours;
 *  - 'start_in_sessions': its assigned tutor, the window open and nobody has started it;
 *  - 'continue': its assigned tutor, started and neither ended nor completed;
 *  - 'join': the student's mentor or an administrator, the window open or started, neither ended nor completed.
 * Null otherwise.
 */
export function profileSessionAction(session, user, now) {
  const action = sessionRoleAction(session, user, now);
  if (action === 'not_open') {
    const at = new Date(instant(session.start_time));
    return at.getTime() - ms(now) <= COUNTDOWN_HORIZON_MS ? { kind: 'starts_in', at } : null;
  }
  if (action === 'start') return { kind: 'start_in_sessions' };
  return action ? { kind: action } : null;
}

/** "Starts in 45 min", "Starts in 2 h 10 min", "Starts in 3 h": the countdown to `at`, rounded up to the minute. */
export function startsInLabel(at, now) {
  const minutes = Math.max(1, Math.ceil((ms(at) - ms(now)) / 60000));
  if (minutes < 60) return `Starts in ${minutes} min`;
  const hours = Math.floor(minutes / 60);
  const rest = minutes % 60;
  return rest ? `Starts in ${hours} h ${rest} min` : `Starts in ${hours} h`;
}

/**
 * Whether the assigned tutor may write the class's notes now: 'not_started'
 * (nobody started the class: no notes yet), 'save' (started: submitted or
 * updated at any time -- before or after its completion or attendance; notes
 * never complete it), or null (cancelled, or recorded as not conducted: no
 * notes).
 */
export function notesMode(session) {
  const status = statusOf(session);
  if (status === 'cancelled' || status === 'not_conducted') return null;
  if (!session?.started_at) return 'not_started';
  return 'save';
}

// Why a class was not conducted (backend SessionOutcomeReason), and what it does to the student's credit.
export const OUTCOME_REASONS = [
  { value: 'STUDENT_NO_SHOW', label: 'Student no-show', hint: "The student didn't attend. The class's credit stays used." },
  { value: 'TUTOR_ABSENT', label: 'Tutor absent', hint: "The tutor didn't attend. The class's credit is returned." },
  { value: 'TECHNICAL_ISSUE', label: 'Technical issue', hint: "A technical problem stopped the class. The class's credit is returned." },
  { value: 'OTHER', label: 'Other', hint: "Anything else; add a note saying what happened. The class's credit is returned." },
];

/** The label of an outcome reason code. */
export function outcomeReasonLabel(code) {
  return OUTCOME_REASONS.find((reason) => reason.value === code)?.label || code || '';
}

// The backend's NOTE_MAX_LENGTH for outcome and correction notes.
export const OUTCOME_NOTE_MAX = 500;

/** "1 hour", "30 mins", "1.5 hours": the class as booked (`duration_hours`, end - start). */
export function bookedLength(session) {
  const hours = Number(session?.duration_hours ?? (instant(session?.end_time) - instant(session?.start_time)) / 3600000);
  if (!Number.isFinite(hours) || hours <= 0) return '';
  if (hours < 1) return `${Math.round(hours * 60)} mins`;
  return hours === 1 ? '1 hour' : `${hours} hours`;
}

// What a refused Start, completion or outcome says (backend sessions.lifecycle), by its code. Codes whose wording
// depends on the request (CLASS_NOT_ENDED, SESSION_NOT_STARTED) keep the server's own message.
const REFUSALS = {
  START_TOO_EARLY: 'It is too early to start. You can start from 5 minutes before the scheduled time.',
  START_WINDOW_CLOSED: "This session's scheduled time has passed, so it can no longer be started.",
  SESSION_CANCELLED: 'This session was cancelled.',
  SESSION_ATTENDED: 'This session is already attended.',
  SESSION_STARTED: 'This session has started, so it can no longer be cancelled. Once its scheduled time ends, record its outcome instead.',
  RESOURCES_AFTER_ATTENDANCE: 'Resource links can be added once the session is marked attended.',
  OUTCOME_RECORDED: "This class's outcome is already recorded.",
  SESSION_COMPLETED: 'This class was completed by its tutor.',
  HOMEWORK_EXISTS: 'This class has homework set through it, so it cannot be recorded as not conducted.',
  NO_OUTCOME: 'This class has no recorded outcome to correct.',
  SESSION_ENDED: "This class's scheduled time has ended, so it can no longer be cancelled. Record its outcome instead.",
};

/** `{ status, code, message }` from a failed Start, notes or outcome request, with the wording for each refusal. */
export function lifecycleError(err, fallback) {
  const data = err?.response?.data || {};
  const code = typeof data.code === 'string' ? data.code : null;
  const message = REFUSALS[code] || data.error || data.message || err?.message || fallback;
  return { status: err?.response?.status ?? null, code, message };
}
