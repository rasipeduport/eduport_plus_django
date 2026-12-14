// Turns an axios error from the sessions API into something a form can show.
//
// The API answers every failure as `{ error: <text> }`; scheduling conflicts
// also carry `code` (TUTOR_SESSION_CONFLICT / STUDENT_SESSION_CONFLICT /
// TUTOR_BOOKING_CONFLICT / SERIES_ITEMS_OVERLAP) and, for the clashes, a
// `conflict` object naming the class -- or the Demo/Diagnostic booking the
// tutor is teaching -- that blocks the slot. A tutor who is no longer active
// is refused with INACTIVE_TUTOR. The backend is the only place these rules
// live -- this module only renders what it says.
import { DEFAULT_TIMEZONE, formatDateInZone, formatTimeInZone, timezoneShortLabel } from './timezone';

const CONFLICT_TITLES = {
  TUTOR_SESSION_CONFLICT: 'Tutor unavailable',
  TUTOR_BOOKING_CONFLICT: 'Tutor unavailable',
  STUDENT_SESSION_CONFLICT: 'Session conflict',
  SERIES_ITEMS_OVERLAP: 'Classes overlap',
  INACTIVE_TUTOR: 'Tutor not active',
};

// What a booking that blocks the tutor is called (the API names no child or parent: they are a BDE's lead).
const BOOKING_LABELS = { DEMO: 'Demo booking', DIAGNOSTIC: 'Diagnostic booking' };

/** Best human-readable line from an API error body. */
export function apiErrorMessage(err, fallback) {
  const data = err?.response?.data;
  return data?.error || data?.message || fallback;
}

/**
 * `{ code, title, message, conflict }` for display. `title` is set only for
 * a recognised scheduling code; `conflict` is `{ who, when, title, label }`
 * for the blocking session -- or, for a booking the tutor is teaching, with
 * `label` naming it ("Demo booking") and `who` its tutor -- with times
 * rendered in the zone the API named (the zone the mentor was scheduling in).
 */
export function describeApiError(err, fallback) {
  const data = err?.response?.data || {};
  const code = typeof data.code === 'string' ? data.code : null;
  const message = apiErrorMessage(err, fallback);
  const title = code ? CONFLICT_TITLES[code] || null : null;

  let conflict = null;
  const c = data.conflict;
  if (c && c.start_time && c.end_time) {
    const zone = c.timezone || DEFAULT_TIMEZONE;
    const start = new Date(c.start_time);
    const end = new Date(c.end_time);
    if (!Number.isNaN(start.getTime()) && !Number.isNaN(end.getTime())) {
      const booking = c.type === 'tutor_booking';
      const who = booking
        ? c.tutor_name || null
        : c.type === 'tutor'
          ? [c.tutor_name, c.student_name].filter(Boolean).join(' with ')
          : c.student_name || null;
      conflict = {
        type: c.type || null,
        title: c.title || null,
        label: booking ? BOOKING_LABELS[c.booking_type] || 'Booking' : null,
        who,
        when: `${formatDateInZone(start, zone)} · ${formatTimeInZone(start, zone)} – ${formatTimeInZone(end, zone)} ${timezoneShortLabel(zone)}`,
      };
    }
  }

  return { code, title, message, conflict };
}
