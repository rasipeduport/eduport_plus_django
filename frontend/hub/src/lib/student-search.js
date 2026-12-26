/**
 * The Students list's search box. A row matches when what was typed (case and
 * surrounding spaces ignored) is part of:
 *
 *   - the name ("zayan"),
 *   - the Student ID ("EDP00046", "edp00046", "0046"), or
 *   - the mobile number, when the query looks like a phone number of at
 *     least MIN_PHONE_DIGITS digits. Spaces, dashes, brackets and "+" are
 *     ignored, and so is a leading trunk "0", so "+971 56 246 4411",
 *     "056 246 4411", "00971562464411" and "562464411" all find
 *     +971562464411. A shorter number ("46") is left to the Student ID,
 *     which would otherwise be drowned in mobiles that contain it.
 *
 * Tutors are not served mobile numbers (backend TUTOR_VISIBLE_FIELDS): their
 * columns use matchesNameOrStudentId, which never looks at one.
 *
 * TanStack Table filterFns, set on the full_name column the box filters.
 */
export const MIN_PHONE_DIGITS = 5;

// Digits with the separators people type or paste a phone number with.
const PHONE_LIKE = /^[\d\s+\-().]+$/;
const digitsOf = (value) => String(value ?? '').replace(/\D/g, '');

const queryOf = (value) => String(value ?? '').trim().toLowerCase();
const nameOrCodeHas = ({ full_name: name, student_code: code }, query) =>
  [name, code].some((field) => String(field ?? '').toLowerCase().includes(query));

export function matchesNameOrStudentId(row, _columnId, value) {
  const query = queryOf(value);
  return !query || nameOrCodeHas(row.original, query);
}

export function matchesStudentSearch(row, _columnId, value) {
  const query = queryOf(value);
  if (!query || nameOrCodeHas(row.original, query)) return true;
  const mobile = row.original.mobile_number;
  if (!mobile || !PHONE_LIKE.test(query)) return false;
  const digits = digitsOf(query).replace(/^0+/, '');
  return digits.length >= MIN_PHONE_DIGITS && digitsOf(mobile).includes(digits);
}

/** The box's placeholder: mobile numbers are searched only where the rows carry them. */
export function studentSearchPlaceholder(withMobile) {
  return withMobile ? 'Search by name, Student ID or mobile...' : 'Search by name or Student ID...';
}
