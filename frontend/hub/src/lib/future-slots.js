// The session scheduling pickers' one rule -- New Session, Reschedule and a series' make-up class: a class starts
// strictly later than now, the rule the API holds every path to (sessions START_IN_PAST). "Today" is the student's
// today, in the zone the times are entered in, never the device's; every check compares instants, so a 6 PM class
// is still to come in New York while it is already past 6 PM in India. The server decides; this only says what to
// offer, and `now` is passed in so the clock the page ticks with is the one used.

import { formatDateInZone, formatTimeInZone, timezoneShortLabel, utcToZonedWallTime, zonedWallTimeToUtc } from './timezone';

const pad = (n) => String(n).padStart(2, '0');
const ms = (now) => (now instanceof Date ? now.getTime() : now);

/** "YYYY-MM-DD" for the calendar day a picked Date shows (its local parts: the calendar hands back local midnight). */
export function calendarDayOf(date) {
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`;
}

/** The calendar's Date (local midnight) for a "YYYY-MM-DD" day. */
export function calendarDateOf(day) {
  const [y, m, d] = day.split('-').map(Number);
  return new Date(y, m - 1, d);
}

/** Today in `zone`, "YYYY-MM-DD". */
export function todayIn(zone, now) {
  return utcToZonedWallTime(new Date(ms(now)), zone).date;
}

/**
 * The days a future-only calendar offers: from today in `zone` to the end of the year after next. The end is set on
 * purpose -- with its year dropdown and no end, the calendar stops at the end of the current year, so in December no
 * class could be booked for January.
 */
export function futureCalendarRange(zone, now) {
  const first = calendarDateOf(todayIn(zone, now));
  return { first, last: new Date(first.getFullYear() + 2, 11, 31) };
}

function to24Hour(hour12, meridiem) {
  if (meridiem === 'AM') return hour12 === 12 ? 0 : hour12;
  return hour12 === 12 ? 12 : hour12 + 12;
}

function startsAfter(day, hour12, minute, meridiem, zone, now) {
  try {
    const at = zonedWallTimeToUtc({ date: day, time: `${pad(to24Hour(Number(hour12), meridiem))}:${minute}` }, zone);
    return at.getTime() > ms(now);
  } catch {
    return false; // inside a DST gap: never a time that can be booked
  }
}

/** The instant a 12-hour slot ({date, hour, minute, meridiem}) names in `zone`; null while incomplete or in a DST gap. */
export function slotInstant(slot, zone) {
  if (!slot?.date || !slot.hour || !slot.minute || !slot.meridiem) return null;
  const time = `${pad(to24Hour(Number(slot.hour), slot.meridiem))}:${slot.minute}`;
  try {
    return zonedWallTimeToUtc({ date: calendarDayOf(slot.date), time }, zone);
  } catch {
    return null;
  }
}

/** Whether a complete slot starts at or before `now` -- it can no longer be scheduled. */
export function slotHasPassed(slot, zone, now) {
  const at = slotInstant(slot, zone);
  return at !== null && at.getTime() <= ms(now);
}

/**
 * What a slot's pickers may still offer on its day: each hour option disabled when no minute of it (in the chosen
 * half of the day, or either half before one is chosen) starts later than `now`; each minute option disabled when,
 * with the chosen hour, it does not; AM or PM disabled when no time in that half does. Nothing is disabled for a day
 * after today in `zone`, and everything for a day before it.
 */
export function futureSlotOptions(slot, zone, now, { hours, minutes }) {
  const open = { hours, minutes, amDisabled: false, pmDisabled: false };
  if (!slot?.date) return open;
  const day = calendarDayOf(slot.date);
  if (day > todayIn(zone, now)) return open;
  const lastMinute = minutes[minutes.length - 1]?.value ?? '55';
  const halves = slot.meridiem ? [slot.meridiem] : ['AM', 'PM'];
  const any = (hour, minute, list) => list.some((half) => startsAfter(day, hour, minute, half, zone, now));
  return {
    hours: hours.map((o) => ({ ...o, disabled: !any(o.value, lastMinute, halves) })),
    minutes: minutes.map((o) => ({ ...o, disabled: slot.hour ? !any(slot.hour, o.value, halves) : false })),
    amDisabled: !hours.some((o) => startsAfter(day, o.value, lastMinute, 'AM', zone, now)),
    pmDisabled: !hours.some((o) => startsAfter(day, o.value, lastMinute, 'PM', zone, now)),
  };
}

const HOUR_VALUES = Array.from({ length: 12 }, (_, i) => String(i + 1));
const MINUTE_GRID = Array.from({ length: 12 }, (_, i) => ({ value: String(i * 5).padStart(2, '0') }));

/**
 * `slot` after any change (a day, an hour, a minute, AM/PM, the zone, a pre-filled time), with whatever part would
 * make it start at or before `now` cleared -- so a past time is never left selected, whatever order the parts were
 * picked in: a day before today in `zone` loses the day; on today, a half of the day with nothing still to come loses
 * AM/PM, an hour with no minute still to come loses its hour and minute, and a minute already gone loses the minute.
 * A day after today is kept as it is. (`minutes`: the minute options offered, the 5-minute grid by default.)
 */
export function keepFuture(slot, zone, now, minutes = MINUTE_GRID) {
  if (!slot?.date) return slot;
  const day = calendarDayOf(slot.date);
  const today = todayIn(zone, now);
  if (day > today) return slot;
  if (day < today) return { ...slot, date: undefined };
  const next = { ...slot };
  const lastMinute = minutes[minutes.length - 1]?.value ?? '55';
  if (next.meridiem && !HOUR_VALUES.some((h) => startsAfter(day, h, lastMinute, next.meridiem, zone, now))) next.meridiem = '';
  const halves = next.meridiem ? [next.meridiem] : ['AM', 'PM'];
  const ahead = (hour, minute) => halves.some((half) => startsAfter(day, hour, minute, half, zone, now));
  if (next.hour && !ahead(next.hour, lastMinute)) {
    next.hour = '';
    next.minute = '';
  }
  if (next.hour && next.minute && !ahead(next.hour, next.minute)) next.minute = '';
  return next;
}

/** "4:09 AM IST on Tue, 8 Dec 2026": a start as the student reads it. */
export function startInZoneLabel(instant, zone) {
  return `${formatTimeInZone(instant, zone)} ${timezoneShortLabel(zone)} on ${formatDateInZone(instant, zone)}`;
}

/** The refusal for a start that has passed, worded as the API's START_IN_PAST. */
export function startInPastMessage(label, instant, zone) {
  return `${label} cannot start in the past: ${startInZoneLabel(instant, zone)} has already passed. Choose a date and time later than now.`;
}
