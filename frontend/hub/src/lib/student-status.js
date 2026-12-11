/**
 * A student's account status, as the API serves it (backend
 * students.models.Student.StatusChoices, lower-cased).
 *
 *   pending    enrolled; the student has not finished their first sign-in
 *   activated  the student has signed in and set their own password
 *   inactive   paused by an admin; Learn is closed until it is reactivated
 *   expired    archived by an admin; Learn is closed, every record is kept
 *
 * Listed in lifecycle order, which is also the order the Students table sorts
 * them in.
 */
export const STUDENT_STATUSES = [
  { value: 'pending', label: 'Pending', variant: 'info' },
  { value: 'activated', label: 'Activated', variant: 'success' },
  { value: 'inactive', label: 'Inactive', variant: 'warning' },
  { value: 'expired', label: 'Expired', variant: 'secondary' },
];

const BY_VALUE = Object.fromEntries(STUDENT_STATUSES.map((status, rank) => [status.value, { ...status, rank }]));

/** The status's entry; an unknown value is shown as it is, after the known ones. */
export function studentStatus(value) {
  const key = String(value ?? '').toLowerCase();
  return BY_VALUE[key] ?? { value: key, label: key ? key.charAt(0).toUpperCase() + key.slice(1) : '—', variant: 'secondary', rank: STUDENT_STATUSES.length };
}

/** The statuses that close Learn to the student. */
export const BLOCKED_STATUSES = new Set(['inactive', 'expired']);

/**
 * What an admin may do from each status (backend students.lifecycle.ACTIONS).
 * Reactivate and Restore return the student to the status they had before
 * (`restores_to` on the student), so a student who never signed in goes back
 * to Pending.
 */
export const STATUS_ACTIONS = {
  pending: ['activate', 'inactivate', 'expire'],
  activated: ['inactivate', 'expire'],
  inactive: ['reactivate', 'expire'],
  expired: ['restore'],
};

export const ACTION_LABELS = {
  activate: 'Activate',
  inactivate: 'Inactivate',
  expire: 'Expire',
  reactivate: 'Reactivate',
  restore: 'Restore',
};
