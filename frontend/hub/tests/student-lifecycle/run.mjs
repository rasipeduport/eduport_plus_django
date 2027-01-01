// Student account lifecycle: the Hub's Students list (status column, filter,
// sorting), the profile's status actions and their confirmation, the history's
// wording, and how Learn treats a paused (inactive) or archived (expired)
// account. The API is a stub each test answers (api-stub.js), apart from
// Learn's own client, which is exercised through a fake axios adapter.
//
//   node tests/student-lifecycle/run.mjs
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as esbuild from 'esbuild';
import { JSDOM, VirtualConsole } from 'jsdom';

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const hub = path.resolve(here, '../..');
const src = path.join(hub, 'src');

// ------------------------------------------------------------------ bundle
const bundle = path.join(tmpdir(), `hub-student-lifecycle-${process.pid}.mjs`);
await esbuild.build({
  entryPoints: [path.join(here, 'harness.jsx')],
  outfile: bundle,
  bundle: true,
  format: 'esm',
  platform: 'browser',
  jsx: 'automatic',
  loader: { '.css': 'empty', '.svg': 'dataurl', '.png': 'dataurl' },
  define: {
    'process.env.NODE_ENV': '"development"',
    'import.meta.env': JSON.stringify({ VITE_LEARN_URL: 'http://learn.test', VITE_HUB_URL: 'http://localhost:3000', MODE: 'test', DEV: true, PROD: false }),
  },
  banner: { js: "import { createRequire as __hubCreateRequire } from 'node:module'; const require = __hubCreateRequire(import.meta.url);" },
  logLevel: 'warning',
  plugins: [{
    name: 'hub-resolve',
    setup(build) {
      for (const dep of ['react', 'react-dom', 'react-router-dom']) build.onResolve({ filter: new RegExp('^' + dep + '(/.*)?$') }, (args) => ({ path: require.resolve(args.path, { paths: [hub] }) }));
      build.onResolve({ filter: /lib\/api$/ }, (args) => (args.importer.includes('/frontend/') ? { path: path.join(here, 'api-stub.js') } : undefined));
      build.onResolve({ filter: /^@\// }, (args) => build.resolve(`./${args.path.slice(2)}`, { resolveDir: src, kind: args.kind }));
    },
  }],
});

// ------------------------------------------------------------- browser env
// jsdom does not navigate: a full-page redirect (location.replace) is reported
// as "Not implemented: navigation", which is how the tests see one happen.
const virtualConsole = new VirtualConsole();
let navigations = 0;
virtualConsole.on('jsdomError', (error) => {
  if (String(error?.message).includes('navigation')) navigations++;
});
const dom = new JSDOM('<!doctype html><html><head></head><body></body></html>', { url: 'http://localhost:3000/', pretendToBeVisual: true, virtualConsole });
const { window } = dom;
for (const key of Object.getOwnPropertyNames(window)) {
  if (!(key in globalThis)) {
    try { globalThis[key] = window[key]; } catch { /* read-only */ }
  }
}
for (const key of ['window', 'document', 'navigator', 'location', 'history', 'Event', 'CustomEvent', 'EventTarget', 'Node',
  'Element', 'HTMLElement', 'MouseEvent', 'KeyboardEvent', 'FocusEvent', 'getComputedStyle', 'requestAnimationFrame',
  'cancelAnimationFrame', 'localStorage', 'sessionStorage', 'MutationObserver', 'DOMRect']) {
  try { Object.defineProperty(globalThis, key, { value: window[key], configurable: true, writable: true }); } catch { /* fixed */ }
}
window.matchMedia = (media) => ({ matches: false, media, onchange: null, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {}, dispatchEvent() { return false; } });
class ResizeObserverStub { observe() {} unobserve() {} disconnect() {} }
window.ResizeObserver = globalThis.ResizeObserver = ResizeObserverStub;
window.scrollTo = () => {};
window.HTMLElement.prototype.scrollIntoView = () => {};
window.HTMLElement.prototype.hasPointerCapture = () => false;
window.HTMLElement.prototype.releasePointerCapture = () => {};
globalThis.IS_REACT_ACT_ENVIRONMENT = true;
const quiet = console.error;
console.error = () => {};
process.on('unhandledRejection', () => {});

const harness = await import(pathToFileURL(bundle).href);
const { mount, act, describeActivity, learnApi } = harness;

// ----------------------------------------------------------------- helpers
const tests = [];
let cleanup;
const test = (name, fn) => tests.push({ name, fn });
const settle = async () => { for (let i = 0; i < 6; i++) await act(async () => new Promise((resolve) => setTimeout(resolve, 0))); };
const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();
const text = () => clean(document.body.textContent);
const click = async (el) => { assert.ok(el, 'nothing to click'); await act(async () => el.click()); await settle(); };
const keyDown = async (el, key) => { await act(async () => el.dispatchEvent(new window.KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }))); await settle(); };
const setValue = async (el, value) => {
  assert.ok(el, 'no field');
  const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
    el.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  await settle();
};
const button = (label, root = document.body) => [...root.querySelectorAll('button')].find((el) => clean(el.textContent) === label);
const open = async (kind, props) => { cleanup = await mount(kind, props); await settle(); };
const where = () => globalThis.__lifecycleLocation;

const serve = (fn) => { globalThis.__lifecycleApi = { calls: [], handler: async (entry) => ({ data: await fn(entry) }) }; };
const fail = (status, data) => Promise.reject({ response: { status, data } });
const calls = () => globalThis.__lifecycleApi.calls;

const rows = () => [...document.querySelectorAll('tbody tr')];
const codes = () => rows().map((tr) => (tr.textContent.match(/EDP\d+/) ?? [''])[0]);
const headers = () => [...document.querySelectorAll('th')].map((th) => clean(th.textContent));
const badgeOf = (tr) => tr.querySelector('[data-slot="badge"]');
const searchBox = () => document.querySelector('input[placeholder^="Search by name"]');

async function optionsOf(label) {
  const trigger = document.querySelector(`[aria-label="${label}"]`);
  assert.ok(trigger, `no select labelled ${label}`);
  trigger.focus();
  await keyDown(trigger, 'Enter');
  const options = [...document.querySelectorAll('[role="option"]')].map((el) => clean(el.textContent));
  await keyDown(document.activeElement, 'Escape');
  return options;
}
async function choose(label, option) {
  const trigger = document.querySelector(`[aria-label="${label}"]`);
  assert.ok(trigger, `no select labelled ${label}`);
  trigger.focus();
  await keyDown(trigger, 'Enter');
  const item = [...document.querySelectorAll('[role="option"]')].find((el) => clean(el.textContent) === option);
  assert.ok(item, `no option ${option}`);
  await click(item);
}
async function menuItems(root = document.body) {
  const trigger = root.querySelector('button[aria-haspopup="menu"]');
  assert.ok(trigger, 'a row menu');
  trigger.focus();
  await keyDown(trigger, 'Enter');
  return [...document.querySelectorAll('[role="menuitem"]')].map((el) => clean(el.textContent));
}
const menuItem = (label) => [...document.querySelectorAll('[role="menuitem"]')].find((el) => clean(el.textContent) === label);
const dialog = () => document.querySelector('[role="dialog"]');

// ------------------------------------------------------------------ fixtures
const admin = { id: 'admin', role: 'ADMIN', permissions: ['accounts.view_all_students', 'accounts.view_full_student_record',
  'accounts.change_student_details', 'accounts.change_student_status'] };
// Editing details and changing the account status are both the admins'; a mentor reads the record and schedules.
const mentor = { id: 'mentor', role: 'MENTOR', permissions: ['accounts.view_full_student_record', 'accounts.view_mentored_sessions',
  'accounts.create_session', 'accounts.view_mentored_exams', 'accounts.create_exam'] };
const tutor = { id: 'tutor', role: 'TUTOR', permissions: [] };
const student = (code, name, status, extra = {}) => ({ id: code.toLowerCase(), student_code: code, full_name: name, status,
  status_note: null, restores_to: null, created_at: '2026-11-01T06:00:00Z', ...extra });
const ROSTER = [
  student('EDP4', 'Dev', 'expired', { status_note: 'Left the programme', restores_to: 'activated' }),
  student('EDP2', 'Anu', 'activated'),
  student('EDP3', 'Bala', 'inactive', { status_note: 'Fees pending', restores_to: 'pending' }),
  student('EDP1', 'Cara', 'pending'),
];
const ACTIONS = ['Activate', 'Inactivate', 'Expire', 'Reactivate', 'Restore'];

// ============================================================ Hub: the list
test('Students list: a Status column with one badge style per status; All includes Expired', async () => {
  serve(() => ({}));
  await open('students', { students: ROSTER, user: admin, onChanged() {}, path: '/students' });
  assert.ok(headers().includes('Status'), headers().join(', '));
  assert.ok(!headers().includes('Email'), 'the always-blank Email column is hidden');
  assert.deepEqual(codes(), ['EDP1', 'EDP2', 'EDP3', 'EDP4']);
  const badges = Object.fromEntries(rows().map((tr) => [codes()[rows().indexOf(tr)], badgeOf(tr)]));
  assert.deepEqual(Object.fromEntries(Object.entries(badges).map(([code, el]) => [code, [clean(el.textContent), el.dataset.variant]])), {
    EDP1: ['Pending', 'info'], EDP2: ['Activated', 'success'], EDP3: ['Inactive', 'warning'], EDP4: ['Expired', 'secondary'],
  });
  assert.ok(!text().includes('Expired Students'), 'no separate expired section');
});

test('Students list: the columns in the agreed order (Country after Mobile, Remarks and Autopay before the dates)', async () => {
  serve(() => ({}));
  const seller = { ...admin, permissions: [...admin.permissions, 'accounts.manage_initial_sales'] };
  await open('students', { students: ROSTER, user: seller, onChanged() {}, path: '/students' });
  assert.deepEqual(headers().filter(Boolean), ['Student ID', 'Name', 'Status', 'Mobile', 'Country', 'Mentor', 'Tutor', 'Class Quota',
    'State', 'School', 'Grade', 'Syllabus', 'Remarks for Mentor', 'Autopay', 'Admission Date', 'Joined At']);
});

test('Students list: the filter counts the rows it was given and narrows the list, kept in ?status=', async () => {
  serve(() => ({}));
  await open('students', { students: ROSTER, user: admin, onChanged() {}, path: '/students?tab=x' });
  assert.deepEqual(await optionsOf('Filter by status'), ['All (4)', 'Pending (1)', 'Activated (1)', 'Inactive (1)', 'Expired (1)']);
  await choose('Filter by status', 'Expired (1)');
  assert.deepEqual(codes(), ['EDP4']);
  assert.equal(where(), '/students?tab=x&status=expired', 'other parameters are kept');
  await choose('Filter by status', 'Inactive (1)');
  assert.deepEqual(codes(), ['EDP3']);
  await choose('Filter by status', 'All (4)');
  assert.deepEqual(codes(), ['EDP1', 'EDP2', 'EDP3', 'EDP4']);
  assert.equal(where(), '/students?tab=x');
});

test('Students list: ?status= opens filtered; an unknown value shows All; an empty status says so', async () => {
  serve(() => ({}));
  await open('students', { students: ROSTER, user: admin, onChanged() {}, path: '/students?status=pending' });
  assert.deepEqual(codes(), ['EDP1']);
  await cleanup(); cleanup = null;
  await open('students', { students: ROSTER, user: admin, onChanged() {}, path: '/students?status=active' });
  assert.deepEqual(codes(), ['EDP1', 'EDP2', 'EDP3', 'EDP4']);
  await cleanup(); cleanup = null;
  await open('students', { students: ROSTER.filter((s) => s.status !== 'inactive'), user: admin, onChanged() {}, path: '/students?status=inactive' });
  assert.ok(text().includes('No inactive students found.'));
});

test('Students list: sorts by status both ways, and the sort, the filter and the name search work together', async () => {
  serve(() => ({}));
  const roster = [...ROSTER, student('EDP5', 'Cara Two', 'pending')];
  await open('students', { students: roster, user: admin, onChanged() {}, path: '/students' });
  const statusHeader = button('Status', document.querySelector('thead'));
  await click(statusHeader);
  assert.deepEqual(codes(), ['EDP1', 'EDP5', 'EDP2', 'EDP3', 'EDP4'], 'ascending: Pending, Activated, Inactive, Expired');
  await click(statusHeader);
  assert.deepEqual(codes(), ['EDP4', 'EDP3', 'EDP2', 'EDP1', 'EDP5'], 'descending');
  await choose('Filter by status', 'Pending (2)');
  assert.deepEqual(codes(), ['EDP1', 'EDP5']);
  await setValue(searchBox(), 'Two');
  assert.deepEqual(codes(), ['EDP5'], 'search within the filter');
  await choose('Filter by status', 'All (5)');
  assert.deepEqual(codes(), ['EDP5'], 'the search stays when the filter changes');
});

test('Students list: tutors see the status, and no Expired filter (they are never served expired students)', async () => {
  serve(() => ({}));
  await open('students', { students: ROSTER.filter((s) => s.status !== 'expired'), user: tutor, path: '/students' });
  assert.ok(headers().includes('Status'), headers().join(', '));
  assert.deepEqual(await optionsOf('Filter by status'), ['All (3)', 'Pending (1)', 'Activated (1)', 'Inactive (1)']);
  assert.equal(document.querySelectorAll('tbody button[aria-haspopup="menu"]').length, 0, 'no admin row menu');
});

test('Students search: finds a student by name or by Student ID, any case, whole or part, spaces ignored', async () => {
  serve(() => ({}));
  const roster = [...ROSTER, student('EDP00046', 'Zayan Asif', 'pending'), student('EDP00146', 'Omar', 'activated')];
  await open('students', { students: roster, user: admin, onChanged() {}, path: '/students' });
  assert.equal(searchBox()?.placeholder, 'Search by name, Student ID or mobile...');
  await setValue(searchBox(), 'EDP00046');
  assert.deepEqual(codes(), ['EDP00046'], 'the full Student ID');
  await setValue(searchBox(), '  edp00046 ');
  assert.deepEqual(codes(), ['EDP00046'], 'lower case, with spaces around it');
  await setValue(searchBox(), '0046');
  assert.deepEqual(codes(), ['EDP00046'], 'part of the Student ID');
  await setValue(searchBox(), '46');
  assert.deepEqual(codes(), ['EDP00046', 'EDP00146'], 'every ID that contains it');
  await setValue(searchBox(), 'zayan');
  assert.deepEqual(codes(), ['EDP00046'], 'names still match');
  await setValue(searchBox(), 'EDP99999');
  assert.ok(text().includes('No students found.'));
  await setValue(searchBox(), '');
  assert.equal(codes().length, roster.length, 'clearing the box shows everyone');
});

test('Students search: the Student ID search works with the status filter, and for tutors', async () => {
  serve(() => ({}));
  await open('students', { students: ROSTER, user: admin, onChanged() {}, path: '/students?status=inactive' });
  await setValue(searchBox(), 'EDP3');
  assert.deepEqual(codes(), ['EDP3']);
  await setValue(searchBox(), 'EDP2');
  assert.ok(text().includes('No inactive students found.'), 'an ID outside the filter is not shown');
  await cleanup(); cleanup = null;
  await open('students', { students: ROSTER.filter((s) => s.status !== 'expired'), user: tutor, path: '/students' });
  assert.equal(searchBox()?.placeholder, 'Search by name or Student ID...', 'tutors are not served mobiles, so not offered them');
  await setValue(searchBox(), 'edp1');
  assert.deepEqual(codes(), ['EDP1']);
  await setValue(searchBox(), 'Bala');
  assert.deepEqual(codes(), ['EDP3']);
});

test('Students search: finds a student by mobile number, however it is typed or pasted', async () => {
  serve(() => ({}));
  const roster = [...ROSTER, student('EDP00046', 'Zayan Asif', 'pending', { mobile_number: '+971562464411' }),
    student('EDP00007', 'Advaith', 'activated', { mobile_number: '+919946121072' }),
    student('EDP00008', 'Vaiga', 'inactive', { mobile_number: '971504614460' })];
  await open('students', { students: roster, user: admin, onChanged() {}, path: '/students' });
  for (const typed of ['+971562464411', '+971 56 246 4411', '+971-56-246-4411', '971562464411', '00971562464411',
    '0562464411', '056 246 4411', '562464411', '(056) 246-4411']) {
    await setValue(searchBox(), typed);
    assert.deepEqual(codes(), ['EDP00046'], typed);
  }
  await setValue(searchBox(), '09946121072');
  assert.deepEqual(codes(), ['EDP00007'], 'an Indian number with its trunk 0');
  await setValue(searchBox(), '+971 50 461 4460');
  assert.deepEqual(codes(), ['EDP00008'], 'a stored number without its +');
  await setValue(searchBox(), '44114');
  assert.ok(text().includes('No students found.'), 'five digits search mobiles, but only where they appear in order');
  await setValue(searchBox(), '24644');
  assert.deepEqual(codes(), ['EDP00046'], 'five digits from the middle of a mobile');
  await setValue(searchBox(), '46');
  assert.deepEqual(codes(), ['EDP00046'], 'a short number is a Student ID search: the mobiles containing 46 are left out');
  await setValue(searchBox(), '0046');
  assert.deepEqual(codes(), ['EDP00046'], 'its leading zeros are not dropped for the Student ID');
  await setValue(searchBox(), 'Zayan 562464411');
  assert.ok(text().includes('No students found.'), 'a name and digits together are not a phone number');
});

test('Students search: tutors cannot find a student by a mobile they are not served', async () => {
  serve(() => ({}));
  const roster = [student('EDP00046', 'Zayan Asif', 'pending', { mobile_number: '+971562464411' }), ...ROSTER.filter((s) => s.status !== 'expired')];
  await open('students', { students: roster, user: tutor, path: '/students' });
  await setValue(searchBox(), '+971562464411');
  assert.ok(text().includes('No students found.'), 'the tutor columns ignore the number even if a row carried it');
  await setValue(searchBox(), 'EDP00046');
  assert.deepEqual(codes(), ['EDP00046']);
});

// ============================================================ Hub: the cards
const cards = () => [...document.querySelectorAll('[aria-label="Students by status"] button')];
const cardSummary = () => cards().map((card) => [clean(card.querySelector('p:last-child').textContent), clean(card.querySelector('p').textContent),
  card.getAttribute('aria-pressed')]);
const card = (label) => cards().find((el) => clean(el.querySelector('p:last-child').textContent) === label);
const statusTrigger = () => document.querySelector('[aria-label="Filter by status"]');

test('Students cards: one per status with its count and badge colour; tutors are not offered Expired', async () => {
  serve(() => ({}));
  const roster = [...ROSTER, student('EDP5', 'Esha', 'pending'), student('EDP6', 'Farah', 'pending')];
  await open('students', { students: roster, user: admin, onChanged() {}, path: '/students' });
  assert.deepEqual(cardSummary(), [['Pending', '3', 'false'], ['Activated', '1', 'false'], ['Inactive', '1', 'false'], ['Expired', '1', 'false']]);
  const tones = cards().map((el) => el.querySelector('span').className);
  for (const [i, colour] of ['text-info', 'text-success', 'text-warning', 'text-foreground'].entries()) assert.ok(tones[i].includes(colour), tones[i]);
  await cleanup(); cleanup = null;
  await open('students', { students: roster.filter((s) => s.status !== 'expired'), user: tutor, path: '/students' });
  assert.deepEqual(cardSummary().map(([label, count]) => [label, count]), [['Pending', '3'], ['Activated', '1'], ['Inactive', '1']]);
});

test('Students cards: a card filters the table, another switches it, the same one again shows all; the dropdown follows', async () => {
  serve(() => ({}));
  await open('students', { students: ROSTER, user: admin, onChanged() {}, path: '/students' });
  await click(card('Inactive'));
  assert.deepEqual(codes(), ['EDP3']);
  assert.equal(where(), '/students?status=inactive');
  assert.equal(card('Inactive').getAttribute('aria-pressed'), 'true');
  assert.equal(clean(statusTrigger().textContent), 'Inactive (1)', 'the dropdown shows the card picked');
  await click(card('Expired'));
  assert.deepEqual(codes(), ['EDP4']);
  assert.deepEqual(cardSummary().map(([, , pressed]) => pressed), ['false', 'false', 'false', 'true']);
  await click(card('Expired'));
  assert.deepEqual(codes(), ['EDP1', 'EDP2', 'EDP3', 'EDP4']);
  assert.equal(where(), '/students');
  assert.equal(clean(statusTrigger().textContent), 'All (4)');
  await choose('Filter by status', 'Pending (1)');
  assert.equal(card('Pending').getAttribute('aria-pressed'), 'true', 'the card shows the dropdown pick');
  assert.deepEqual(codes(), ['EDP1']);
});

test('Students toolbar: search, then Columns, then the status filter right after it', async () => {
  serve(() => ({}));
  await open('students', { students: ROSTER, user: admin, onChanged() {}, path: '/students' });
  const search = searchBox();
  const toolbar = [...search.parentElement.children];
  const columnsButton = toolbar.find((el) => clean(el.textContent) === 'Columns');
  assert.deepEqual([toolbar.indexOf(search), toolbar.indexOf(columnsButton), toolbar.indexOf(statusTrigger())], [0, 1, 2]);
  assert.ok(!statusTrigger().closest('.ml-auto'), 'not pushed to the far end');
});

test('Students: a card, the name search, sorting and hiding a column all work together', async () => {
  serve(() => ({}));
  const roster = [...ROSTER, student('EDP5', 'Cara Two', 'pending')];
  await open('students', { students: roster, user: admin, onChanged() {}, path: '/students' });
  await click(card('Pending'));
  await setValue(searchBox(), 'Two');
  assert.deepEqual(codes(), ['EDP5']);
  await setValue(searchBox(), '');
  assert.deepEqual(codes(), ['EDP1', 'EDP5'], 'Student ID ascending, as the table opens');
  await click(button('Student ID', document.querySelector('thead')));
  assert.deepEqual(codes(), ['EDP5', 'EDP1'], 'sorted descending within the card');
  const columnsButton = button('Columns');
  columnsButton.focus();
  await keyDown(columnsButton, 'Enter');
  await click([...document.querySelectorAll('[role="menuitemcheckbox"]')].find((el) => clean(el.textContent) === 'grade'));
  assert.ok(!headers().includes('Grade'), headers().join(', '));
  assert.deepEqual(codes(), ['EDP5', 'EDP1'], 'hiding a column keeps the filter and the sort');
  assert.equal(card('Pending').getAttribute('aria-pressed'), 'true');
});

// ================================================ Hub: Overview card edits
const reassigner = { ...admin, permissions: [...admin.permissions, 'accounts.reassign_student_staff'] };
const INEZ = student('EDP00001', 'Inez Asif', 'expired', {
  profile: { email: null }, mobile_number: '+971562464411', country: 'United Arab Emirates', state: 'Dubai',
  school_name: 'TMS', grade: '10', syllabus: 'CBSE', admission_date: '2025-12-14', timezone: 'Asia/Dubai',
  remarks_for_mentor: 'Prefers evenings', meet_link: null,
  mentor_profile: { id: 'm1', full_name: 'Rahina', email: 'rahina@example.com' },
  tutor_profile: { id: 't1', full_name: 'ABHIRAM SG', email: 'abhiram@example.com' },
});
const cardNamed = (title) => [...document.querySelectorAll('[data-slot="card"]')]
  .find((el) => clean(el.querySelector('[data-slot="card-title"]')?.textContent) === title);
const editIn = (title) => cardNamed(title)?.querySelector('button[aria-label^="Edit"], button[aria-label^="Reassign"]');
const field = (id) => document.getElementById(id);
const puts = () => calls().filter((c) => c.method === 'PUT');
// Every editor is a centred dialog, as Reassign Mentor / Tutor is; none is a side sheet.
const assertCentredDialog = (title) => {
  const content = document.querySelector('[data-slot="dialog-content"]');
  assert.ok(content, `${title}: a centred dialog`);
  assert.equal(document.querySelector('[data-slot="sheet-content"]'), null, `${title}: not a side sheet`);
  assert.equal(clean(content.querySelector('[data-slot="dialog-title"]')?.textContent), title);
};

test('Overview: Contact, Academic and Assigned staff each have an edit for whoever may change them', async () => {
  serve(() => ({}));
  await open('overview', { student: INEZ, user: reassigner, onChanged() {} });
  assert.deepEqual(['Contact', 'Academic', 'Assigned staff'].map((t) => editIn(t)?.getAttribute('aria-label')),
    ['Edit contact', 'Edit academic details', 'Reassign mentor / tutor']);
  assert.ok(cardNamed('Contact').querySelector('a[aria-label="Call student"]'), 'the call button stays');
  await cleanup(); cleanup = null;
  // Mentors and tutors change nothing; a mentor still sees the details and the call button.
  await open('overview', { student: INEZ, user: mentor, onChanged() {} });
  assert.deepEqual(['Contact', 'Academic', 'Assigned staff'].map((t) => editIn(t)?.getAttribute('aria-label') ?? null),
    [null, null, null]);
  assert.ok(cardNamed('Contact').querySelector('a[aria-label="Call student"]'), 'the call button stays');
  await cleanup(); cleanup = null;
  const { mobile_number, country, state, remarks_for_mentor, ...served } = INEZ;
  await open('overview', { student: served, user: tutor, onChanged() {} });
  assert.equal(document.querySelectorAll('button[aria-label^="Edit"], button[aria-label^="Reassign"]').length, 0);
});

test('Overview: Edit contact shows and sends only the contact fields, then the profile is read again', async () => {
  serve(() => ({ status: 'updated' }));
  let changed = 0;
  await open('overview', { student: INEZ, user: admin, onChanged() { changed++; } });
  await click(editIn('Contact'));
  assertCentredDialog('Edit Contact');
  assert.ok(text().includes('Update the contact details for EDP00001.'));
  assert.deepEqual(['profile-mobile_number', 'profile-country', 'profile-state'].map((id) => field(id)?.value),
    ['+971562464411', 'United Arab Emirates', 'Dubai']);
  for (const id of ['profile-full_name', 'profile-school_name', 'profile-remarks', 'profile-timezone']) assert.equal(field(id), null, id);
  await setValue(field('profile-mobile_number'), ' +971500000001 ');
  await setValue(field('profile-state'), '');
  await click(button('Save changes'));
  assert.deepEqual(puts().map((c) => [c.url, c.data]), [['/api/students/',
    { id: 'edp00001', mobile_number: '+971500000001', country: 'United Arab Emirates', state: null }]]);
  assert.equal(changed, 1);
  assert.equal(dialog(), null, 'the dialog closes');
});

test('Overview: Edit academic details sends its fields, and the time zone only when it changed', async () => {
  serve(() => ({ status: 'updated' }));
  await open('overview', { student: INEZ, user: admin, onChanged() {} });
  await click(editIn('Academic'));
  assertCentredDialog('Edit Academic Details');
  assert.deepEqual(['profile-school_name', 'profile-grade', 'profile-syllabus', 'profile-admission_date'].map((id) => field(id)?.value),
    ['TMS', '10', 'CBSE', '2025-12-14']);
  assert.ok(field('profile-timezone'), 'the time zone the card shows');
  assert.equal(field('profile-mobile_number'), null);
  await setValue(field('profile-grade'), '11');
  await click(button('Save changes'));
  assert.deepEqual(puts().at(-1).data, { id: 'edp00001', school_name: 'TMS', grade: '11', syllabus: 'CBSE', admission_date: '2025-12-14' },
    'an unchanged time zone is not sent');
  await click(editIn('Academic'));
  assert.equal(field('profile-grade').value, '10', 'reopened from the student as served, not the last form');
  field('profile-timezone').focus();
  await keyDown(field('profile-timezone'), 'Enter');
  await click([...document.querySelectorAll('[role="option"]')].find((el) => clean(el.textContent) === 'Not set'));
  await click(button('Save changes'));
  assert.equal(puts().at(-1).data.timezone, null, '"Not set" clears it');
});

test('Overview: a refused save stays open with the message', async () => {
  serve((entry) => (entry.method === 'PUT' ? fail(403, { message: 'You can only update details for your allocated students.' }) : {}));
  let changed = 0;
  await open('overview', { student: INEZ, user: admin, onChanged() { changed++; } });
  await click(editIn('Contact'));
  await click(button('Save changes'));
  assert.ok(dialog(), 'still open');
  assert.ok(text().includes('You can only update details for your allocated students.'));
  assert.equal(changed, 0);
});

test('Overview: the Assigned staff edit opens Reassign Mentor / Tutor and saves through it', async () => {
  serve((entry) => entry.url === '/api/mentors/' ? { mentors: [{ id: 'm1', full_name: 'Rahina' }, { id: 'm2', full_name: 'Sana' }] }
    : entry.url === '/api/tutors/' ? { tutors: [{ id: 't1', full_name: 'ABHIRAM SG' }] } : { success: true });
  let changed = 0;
  await open('overview', { student: INEZ, user: reassigner, onChanged() { changed++; } });
  await click(editIn('Assigned staff'));
  assertCentredDialog('Reassign Mentor / Tutor');
  field('reassign-mentor').focus();
  await keyDown(field('reassign-mentor'), 'Enter');
  await click([...document.querySelectorAll('[role="option"]')].find((el) => clean(el.textContent) === 'Sana'));
  await click(button('Save'));
  assert.deepEqual(calls().filter((c) => c.method === 'POST').map((c) => [c.url, c.data]),
    [['/api/students/reassign/', { id: 'edp00001', mentor: 'm2', tutor: 't1' }]]);
  assert.equal(changed, 1);
});

test('Profile header: Edit Profile in the menu is the same centred dialog, with every field, sending them all', async () => {
  serve(() => ({ status: 'updated' }));
  let changed = 0;
  await open('header', { student: INEZ, user: admin, onChanged() { changed++; }, path: '/students/edp00001' });
  await menuItems();
  await click(menuItem('Edit Profile'));
  assertCentredDialog('Edit Profile');
  assert.deepEqual(['profile-full_name', 'profile-mobile_number', 'profile-school_name', 'profile-remarks'].map((id) => field(id)?.value),
    ['Inez Asif', '+971562464411', 'TMS', 'Prefers evenings']);
  assert.equal(field('profile-timezone'), null, 'the time zone stays with the Academic card');
  await setValue(field('profile-full_name'), '');
  await click(button('Save changes'));
  // The browser's own required check stops the save before it is sent.
  assert.equal(field('profile-full_name').validity.valueMissing, true);
  assert.equal(puts().length, 0, 'a blank name is not sent');
  assert.ok(dialog(), 'still open');
  await setValue(field('profile-full_name'), 'Inez  Asif ');
  await click(button('Save changes'));
  assert.deepEqual(puts().map((c) => c.data), [{ id: 'edp00001', full_name: 'Inez  Asif', mobile_number: '+971562464411',
    country: 'United Arab Emirates', state: 'Dubai', school_name: 'TMS', grade: '10', syllabus: 'CBSE',
    admission_date: '2025-12-14', remarks_for_mentor: 'Prefers evenings' }]);
  assert.equal(changed, 1);
  assert.equal(dialog(), null);
});

// ==================================================== Hub: profile actions
test('Profile: the badge beside the name, and only the actions the status allows', async () => {
  const expected = {
    pending: ['Activate', 'Inactivate', 'Expire'],
    activated: ['Inactivate', 'Expire'],
    inactive: ['Reactivate', 'Expire'],
    expired: ['Restore'],
  };
  for (const [status, allowed] of Object.entries(expected)) {
    serve(() => ({}));
    await open('header', { student: student('EDP2', 'Anu', status), user: admin, onChanged() {}, path: '/students/edp2' });
    const heading = document.querySelector('h1');
    assert.equal(clean(heading.parentElement.querySelector('[data-slot="badge"]').textContent), status.charAt(0).toUpperCase() + status.slice(1));
    const items = await menuItems();
    assert.deepEqual(items.filter((item) => ACTIONS.includes(item)), allowed, `${status}: ${items.join(', ')}`);
    assert.ok(!items.includes('Change Status'), 'the old free-form change is gone');
    await keyDown(document.activeElement, 'Escape');
    await cleanup(); cleanup = null;
  }
});

test('Profile: mentors are offered neither Edit Profile nor a status action, and keep the rest of the menu', async () => {
  serve(() => ({}));
  await open('header', { student: student('EDP2', 'Anu', 'activated'), user: mentor, onChanged() {}, path: '/students/edp2' });
  const items = await menuItems();
  assert.deepEqual(items, ['Manage Sessions', 'Manage Exams']);
});

test('Confirm: a reason is required; the API gets the action, the trimmed reason and the status the admin saw', async () => {
  const message = 'Anu is now Inactive and cannot sign in to Learn until reactivated.';
  serve((entry) => (entry.method === 'POST' ? { status: 'updated', message, student: student('EDP2', 'Anu', 'inactive') } : {}));
  const changed = [];
  await open('header', { student: student('EDP2', 'Anu', 'activated'), user: admin, onChanged: (m) => changed.push(m), path: '/students/edp2' });
  await menuItems();
  await click(menuItem('Inactivate'));
  const body = clean(dialog().textContent);
  assert.ok(body.includes('Inactivate Anu?'), body);
  assert.ok(body.includes('will be signed out of Learn') && body.includes('Nothing is deleted, and scheduled classes and exams are not cancelled.'), body);
  const confirm = button('Inactivate', dialog());
  assert.ok(confirm.disabled, 'no reason yet');
  await setValue(dialog().querySelector('textarea'), '   ');
  assert.ok(button('Inactivate', dialog()).disabled, 'blank is not a reason');
  await setValue(dialog().querySelector('textarea'), '  Fees pending  ');
  assert.ok(!button('Inactivate', dialog()).disabled);
  await click(button('Inactivate', dialog()));
  const posts = calls().filter((entry) => entry.method === 'POST');
  assert.deepEqual(posts.map((entry) => [entry.url, entry.data]), [
    ['/api/students/edp2/status/', { action: 'inactivate', reason: 'Fees pending', current_status: 'activated' }],
  ]);
  assert.deepEqual(changed, [message]);
  assert.equal(dialog(), null, 'closed after success');
});

test('Confirm: Restore and Reactivate say where the student returns to', async () => {
  serve(() => ({}));
  await open('header', { student: student('EDP3', 'Bala', 'expired', { restores_to: 'pending' }), user: admin, onChanged() {}, path: '/' });
  await menuItems();
  await click(menuItem('Restore'));
  let body = clean(dialog().textContent);
  assert.ok(body.includes('comes back with all its records. Their status returns to Pending.'), body);
  assert.ok(body.includes('They still need to finish their first sign-in to Learn.'), body);
  await click(button('Cancel', dialog()));
  assert.equal(calls().length, 0, 'Cancel sends nothing');
  await cleanup(); cleanup = null;

  await open('header', { student: student('EDP2', 'Anu', 'inactive', { restores_to: 'activated' }), user: admin, onChanged() {}, path: '/' });
  await menuItems();
  await click(menuItem('Reactivate'));
  body = clean(dialog().textContent);
  assert.ok(body.includes('can use Learn again. Their status returns to Activated.'), body);
  assert.ok(!body.includes('first sign-in'), body);
  await click(button('Cancel', dialog()));
  await cleanup(); cleanup = null;

  await open('header', { student: student('EDP1', 'Cara', 'pending'), user: admin, onChanged() {}, path: '/' });
  await menuItems();
  await click(menuItem('Expire'));
  body = clean(dialog().textContent);
  assert.ok(body.includes('Every record is kept') && body.includes('can be restored later'), body);
  assert.equal(button('Expire', dialog()).dataset.variant, 'destructive');
});

test('Confirm: a refusal stays in the dialog; a status changed meanwhile re-reads the student, other refusals do not', async () => {
  const changed = [];
  serve((entry) => (entry.method === 'POST'
    ? fail(409, { error: 'STATUS_CHANGED', status: 'inactive', message: 'This student is now Inactive. Review the change and try again.' })
    : {}));
  await open('header', { student: student('EDP2', 'Anu', 'activated'), user: admin, onChanged: (m) => changed.push(m), path: '/' });
  await menuItems();
  await click(menuItem('Expire'));
  await setValue(dialog().querySelector('textarea'), 'Left');
  await click(button('Expire', dialog()));
  assert.ok(clean(dialog().textContent).includes('This student is now Inactive. Review the change and try again.'));
  assert.deepEqual(changed, [undefined], 're-read, with no confirmation');
  await cleanup(); cleanup = null;

  changed.length = 0;
  serve((entry) => (entry.method === 'POST'
    ? fail(503, { error: 'AUDIT_FAILED', message: 'The change could not be recorded, so it was not made. Please try again.' })
    : {}));
  await open('header', { student: student('EDP2', 'Anu', 'activated'), user: admin, onChanged: (m) => changed.push(m), path: '/' });
  await menuItems();
  await click(menuItem('Inactivate'));
  await setValue(dialog().querySelector('textarea'), 'Paused');
  await click(button('Inactivate', dialog()));
  assert.ok(clean(dialog().textContent).includes('The change could not be recorded, so it was not made.'));
  assert.deepEqual(changed, []);
});

test('Students page: the confirmation is shown and the list is read again with the new status', async () => {
  let status = 'activated';
  serve((entry) => {
    if (entry.method === 'POST') { status = 'inactive'; return { status: 'updated', message: 'Anu is now Inactive and cannot sign in to Learn until reactivated.' }; }
    return [student('EDP2', 'Anu', status)];
  });
  await open('students-page', { user: admin, path: '/students' });
  assert.equal(clean(badgeOf(rows()[0]).textContent), 'Activated');
  await menuItems(rows()[0]);
  await click(menuItem('Inactivate'));
  await setValue(dialog().querySelector('textarea'), 'Fees pending');
  await click(button('Inactivate', dialog()));
  assert.equal(calls().filter((entry) => entry.method === 'GET' && entry.url === '/api/students/').length, 2);
  assert.equal(clean(badgeOf(rows()[0]).textContent), 'Inactive');
  assert.equal(clean(document.querySelector('[role="status"]').textContent), 'Anu is now Inactive and cannot sign in to Learn until reactivated.');
  assert.deepEqual(cardSummary().map(([label, count]) => [label, count]), [['Pending', '0'], ['Activated', '0'], ['Inactive', '1'], ['Expired', '0']],
    'the cards count the list as read again');
});

test('Dashboard: Active Students still counts everyone who may use Learn (Pending and Activated)', async () => {
  serve(() => ({}));
  await open('kpi', { stats: { students: 4 }, signups: null, students: ROSTER, sessions: [], attentionTotal: 0, path: '/' });
  assert.ok(text().includes('Active Students'));
  assert.ok(text().includes('50% of total'), text());
});

test('History: an admin change shows its reason, the first sign-in its automatic activation, and Learn refusals their cause', () => {
  assert.equal(describeActivity({ action: 'student.update_status', context: { action: 'inactivate' },
    changes: { status: { old: 'ACTIVATED', new: 'INACTIVE' }, reason: { new: 'Fees pending' } } }),
  'Changed status from "ACTIVATED" to "INACTIVE" — Fees pending');
  assert.equal(describeActivity({ action: 'student.update_status', context: { action: 'first_sign_in', automatic: true },
    changes: { status: { old: 'PENDING', new: 'ACTIVATED' } } }), 'Account activated by the first sign-in to Learn');
  assert.equal(describeActivity({ action: 'student.update_status', context: {},
    changes: { status: { old: 'ACTIVE', new: 'EXPIRED' }, status_note: { new: 'Left' } } }),
  'Changed status from "ACTIVE" to "EXPIRED" — Left', 'entries from before keep their note');
  assert.equal(describeActivity({ action: 'user.sign_in_failed', context: { reason: 'student_inactive' } }), 'Learn sign-in refused: the student account is inactive');
  assert.equal(describeActivity({ action: 'user.sign_in_failed', context: { reason: 'student_expired' } }), 'Learn sign-in refused: the student account has expired');
});

// =============================================================== Hub: invitations
const inviter = { id: 'admin', role: 'ADMIN', permissions: ['accounts.view_invitations', 'accounts.change_invitation', 'accounts.view_all_students'] };
const invitation = (n, status, studentStatus, extra = {}) => ({
  id: `inv-${n}`, student_id: studentStatus ? `stu-${n}` : null, student_name: `Student ${String(n).padStart(2, '0')}`,
  student_code: `EDP${String(n).padStart(5, '0')}`, username: `edp${String(n).padStart(5, '0')}`, role: 'STUDENT', status,
  student_status: studentStatus, legacy: false, credentials_available: status === 'PENDING', created_at: '2026-11-10T00:00:00Z', ...extra,
});
const INVITES = [
  invitation(1, 'PENDING', 'pending'),
  invitation(2, 'ACCEPTED', 'inactive'),
  invitation(3, 'ACCEPTED', 'activated'),
  invitation(4, 'ACCEPTED', 'expired'),
  invitation(5, 'PENDING', 'activated'),
  // A historical row with no student record behind it.
  invitation(6, 'PENDING', null, { legacy: true, username: null, credentials_available: false }),
];
const invitedNames = () => rows().map((tr) => (tr.textContent.match(/Student \d\d/) ?? [''])[0]);
const cellUnder = (tr, header) => tr.querySelectorAll('td')[headers().indexOf(header)];

test('Invitations: a Student Status column beside Invitation Status, with the Students badges; none without a student', async () => {
  serve(() => ({}));
  await open('invitations', { data: INVITES, user: inviter, onChanged() {}, path: '/invitations' });
  const columns = headers();
  assert.equal(columns.indexOf('Student Status'), columns.indexOf('Invitation Status') + 1, columns.join(', '));
  const shown = Object.fromEntries(rows().map((tr) => {
    const badge = badgeOf(cellUnder(tr, 'Student Status'));
    return [invitedNames()[rows().indexOf(tr)], [clean(badgeOf(cellUnder(tr, 'Invitation Status'))?.textContent),
      badge ? [clean(badge.textContent), badge.dataset.variant] : clean(cellUnder(tr, 'Student Status').textContent)]];
  }));
  assert.deepEqual(shown, {
    'Student 01': ['Pending', ['Pending', 'info']],
    'Student 02': ['Activated', ['Inactive', 'warning']],
    'Student 03': ['Activated', ['Activated', 'success']],
    'Student 04': ['Activated', ['Expired', 'secondary']],
    'Student 05': ['Pending', ['Activated', 'success']],
    'Student 06': ['Credentials not issued', '—'],
  });
});

test('Invitations: one status filter (the invitation\'s); a stale student_status in the URL filters nothing', async () => {
  serve(() => ({}));
  await open('invitations', { data: INVITES, user: inviter, onChanged() {}, path: '/invitations' });
  assert.equal(document.querySelector('[aria-label="Filter by student status"]'), null, 'no student status filter');
  assert.deepEqual(await optionsOf('Filter by invitation status'), ['All Invitation Statuses', 'Credentials not issued', 'Pending', 'Activated', 'Expired']);
  await choose('Filter by invitation status', 'Pending');
  assert.deepEqual(invitedNames(), ['Student 01', 'Student 05'], 'by the invitation, whatever the student record says');
  assert.equal(where(), '/invitations?status=PENDING');
  await click(button('Clear all filters'));
  assert.equal(rows().length, 6);
  assert.equal(where(), '/invitations');
  await cleanup(); cleanup = null;

  await open('invitations', { data: INVITES, user: inviter, onChanged() {}, path: '/invitations?student_status=inactive' });
  assert.equal(rows().length, 6, 'an old student_status link shows every invitation');
  assert.equal(button('Clear all filters'), undefined, 'and does not count as a filter');
});

test('Invitations page: each read shows the student status as it is now; the invitation counts still count invitations', async () => {
  let studentNow = 'activated';
  serve((entry) => (entry.url === '/api/invitations/' ? [invitation(2, 'ACCEPTED', studentNow)] : {}));
  await open('invitations-page', { user: inviter, path: '/invitations' });
  assert.equal(clean(badgeOf(cellUnder(rows()[0], 'Student Status')).textContent), 'Activated');
  const activatedCount = () => clean([...document.querySelectorAll('[aria-label="Invitation counts"] li')]
    .find((li) => li.textContent.includes('Activated')).querySelector('p').textContent);
  assert.equal(activatedCount(), '1');
  await cleanup(); cleanup = null;
  // An admin inactivated the student on the Students page; Invitations is opened again.
  studentNow = 'inactive';
  await open('invitations-page', { user: inviter, path: '/invitations' });
  assert.equal(clean(badgeOf(cellUnder(rows()[0], 'Student Status')).textContent), 'Inactive');
  assert.equal(clean(badgeOf(cellUnder(rows()[0], 'Invitation Status')).textContent), 'Activated', 'the invitation is untouched');
  assert.equal(activatedCount(), '1', 'an accepted invitation still counts as activated');
});

// ===================================================================== Learn
const signedIn = (extra = {}) => ({
  user: { role: 'STUDENT', must_change_password: false }, must_change_password: false, access_ended: null,
  student_profiles: [{ id: 's1', full_name: 'Anu', status: 'ACTIVATED' }],
  student_profile: { id: 's1', full_name: 'Anu', status: 'ACTIVATED' },
  ...extra,
});
const learnServe = (me, dashboard = () => ({ student_id: 's1' })) => serve((entry) => {
  if (entry.url === '/api/auth/me/') return typeof me === 'function' ? me() : me;
  if (entry.url === '/api/student/dashboard/') return dashboard();
  return {};
});
const dashboardRead = () => calls().some((entry) => entry.url === '/api/student/dashboard/');

test('Learn: an inactive account opens on Account Paused, before any learning data is read', async () => {
  learnServe(signedIn({ access_ended: 'inactive', student_profiles: [{ id: 's1', full_name: 'Anu', status: 'INACTIVE' }], student_profile: null }));
  await open('learn', { path: '/dashboard' });
  assert.equal(where(), '/access-ended');
  assert.ok(text().includes('Account Paused') && text().includes('Your account is inactive'), text());
  assert.ok(text().includes('Your classes, homework and results are all kept.'));
  assert.ok(!text().includes('Learning content'));
  assert.ok(!dashboardRead());
  const help = [...document.querySelectorAll('a')].find((a) => a.textContent.includes('support team'));
  assert.ok(decodeURIComponent(help.href).includes('My Eduport Plus account is inactive'), help.href);
});

test('Learn: an expired account opens on Access Ended', async () => {
  learnServe(signedIn({ access_ended: 'expired', student_profiles: [{ id: 's1', full_name: 'Anu', status: 'EXPIRED' }], student_profile: null }));
  await open('learn', { path: '/sessions' });
  assert.equal(where(), '/access-ended');
  assert.ok(text().includes('Access Ended') && text().includes('Your enrollment is no longer active'), text());
  assert.ok(!dashboardRead());
});

test('Learn: a blocked account still on its temporary password is shown why, not asked to change it', async () => {
  learnServe(signedIn({ access_ended: 'expired', must_change_password: true, user: { role: 'STUDENT', must_change_password: true },
    student_profiles: [], student_profile: null }));
  await open('learn', { path: '/dashboard' });
  assert.equal(where(), '/access-ended');
  assert.ok(text().includes('Access Ended'));
  assert.ok(!text().includes('Password change required'));
});

test('Learn: Pending and Activated students use Learn; an inactive sibling is left out', async () => {
  learnServe(signedIn({ student_profiles: [
    { id: 's1', full_name: 'Anu', status: 'ACTIVATED' },
    { id: 's2', full_name: 'Bala', status: 'INACTIVE' },
    { id: 's3', full_name: 'Cara', status: 'PENDING' },
    { id: 's4', full_name: 'Dev', status: 'EXPIRED' },
  ] }));
  await open('learn', { path: '/dashboard' });
  assert.equal(where(), '/dashboard');
  assert.ok(text().includes('Learning content for Anu, Cara'), text());
});

test('Learn: paused while signed in -- the next read is refused and the paused page is shown', async () => {
  learnServe(signedIn(), () => fail(403, { error: 'STUDENT_ACCESS_ENDED', status: 'inactive', message: 'Your Eduport Plus account is inactive.' }));
  await open('learn', { path: '/dashboard' });
  assert.equal(where(), '/access-ended');
  assert.ok(text().includes('Account Paused'), text());
});

test('Learn: Check Again follows a reactivation, and a restored Pending student goes on to set their password', async () => {
  let me = signedIn({ access_ended: 'inactive', student_profiles: [{ id: 's1', full_name: 'Anu', status: 'INACTIVE' }], student_profile: null });
  learnServe(() => me);
  await open('learn', { path: '/dashboard' });
  assert.equal(where(), '/access-ended');
  await click(button('Check Again'));
  assert.ok(text().includes('Your account is still inactive. Contact your mentor or our support team to reactivate it.'), text());
  me = signedIn();
  await click(button('Check Again'));
  assert.equal(where(), '/dashboard');
  assert.ok(text().includes('Learning content for Anu'));
  await cleanup(); cleanup = null;

  me = signedIn({ access_ended: 'expired', student_profiles: [{ id: 's1', full_name: 'Anu', status: 'EXPIRED' }], student_profile: null });
  await open('learn', { path: '/dashboard' });
  me = signedIn({ must_change_password: true, user: { role: 'STUDENT', must_change_password: true },
    student_profiles: [{ id: 's1', full_name: 'Anu', status: 'PENDING' }] });
  await click(button('Check Again'));
  assert.equal(where(), '/change-password');
  assert.ok(text().includes('Password change required'));
});

test('Learn sign-in: a blocked account is told why', async () => {
  const message = 'Your Eduport Plus account is inactive. Please contact your mentor or our support team to reactivate it.';
  serve(() => fail(403, { error: 'STUDENT_ACCESS_ENDED', status: 'inactive', message }));
  await open('learn-login', { path: '/login' });
  await setValue(document.querySelector('[name="username"]'), 'edp00001');
  await setValue(document.querySelector('[name="password"]'), 'a-test-password');
  await act(async () => document.querySelector('form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true })));
  await settle();
  assert.ok(text().includes(message), text());
});

test('Learn password change: a blocked account is sent to the access-ended page instead of the form', async () => {
  serve(() => ({ user: { role: 'STUDENT', must_change_password: true }, must_change_password: true, access_ended: 'inactive' }));
  navigations = 0;
  await open('learn-change', { path: '/change-password' });
  assert.equal(navigations, 1, 'a full-page redirect');
  assert.ok(!document.querySelector('input[type="password"]'), 'no password form');
});

test("Learn's API client: a refused request goes to the access-ended page; a refused sign-in stays to show its message", async () => {
  const answers = [];
  learnApi.defaults.adapter = async (config) => {
    const answer = config.url.includes('/api/auth/csrf/') ? { status: 200, data: { csrf_token: 'token' } } : answers.shift();
    if (answer.status >= 400) return Promise.reject({ response: { status: answer.status, data: answer.data }, config });
    return { data: answer.data, status: answer.status, statusText: 'OK', headers: {}, config };
  };
  const ended = { status: 403, data: { error: 'STUDENT_ACCESS_ENDED', status: 'expired', message: 'Your access to Eduport Plus has ended.' } };

  navigations = 0;
  answers.push(ended);
  await assert.rejects(learnApi.get('/api/sessions/'));
  assert.equal(navigations, 1, 'a read after the account was closed');

  navigations = 0;
  answers.push(ended);
  await assert.rejects(learnApi.post('/api/auth/learn/login/', { username: 'edp00001', password: 'x' }));
  assert.equal(navigations, 0, 'the sign-in page shows the refusal itself');

  navigations = 0;
  answers.push({ status: 200, data: { ok: true } });
  await learnApi.get('/api/student/dashboard/');
  assert.equal(navigations, 0);
});

// ================================== Hub: notes from before and after enrollment
const profileNote = (id, body, extra) => ({ id, body, author_id: id, author_name: 'Mia', author_role: 'MENTOR',
  created_at: '2026-12-20T06:00:00Z', edited_at: null, can_edit: true, can_delete: true, before_enrollment: false, ...extra });
const ENQUIRY_NOTE = profileNote('n1', 'Asked for evenings', { author_name: 'Bina', author_role: 'BDE', can_edit: false,
  can_delete: false, before_enrollment: true });

test('Notes tab: the notes of the enquiry sit beside the profile\'s own, marked and read-only', async () => {
  serve(() => ({ notes: [profileNote('n2', 'Weak in algebra'), ENQUIRY_NOTE], shared_with_bde: true }));
  await open('notes', { studentId: 's1', studentName: 'Riya' });
  const [own, enquiry] = [...document.querySelectorAll('ul > li')];
  assert.match(clean(own.textContent), /Mia ?Mentor.*Weak in algebra/);
  assert.ok(!own.textContent.includes('Before enrollment'));
  assert.ok(button('Edit', own) && button('Delete', own));
  assert.match(clean(enquiry.textContent), /Bina ?BDE ?Before enrollment.*Asked for evenings/);
  assert.ok(!button('Edit', enquiry) && !button('Delete', enquiry));
  assert.ok(text().includes('2 notes') && text().includes('including the BDE of their enquiry'));
});

test('Notes tab: a student without an enquiry is not said to be shared with a BDE', async () => {
  serve(() => ({ notes: [profileNote('n2', 'Weak in algebra')], shared_with_bde: false }));
  await open('notes', { studentId: 's1', studentName: 'Omar' });
  assert.ok(text().includes('Visible to Hub staff only — never to the student.'));
  assert.ok(!text().includes('Before enrollment'));
});

test('Enquiry notes: the student\'s later notes are listed, with the mentor who wrote them and whether they were edited', async () => {
  const row = (id, name, role, label, extra) => ({ id, body: `Note ${id}`, author: { full_name: name }, author_role: role,
    author_role_label: label, created_at: '2026-12-20T06:00:00+00:00', edited: false, before_enrollment: false, ...extra });
  const url = '/api/bde/enquiries/l1/notes/';
  serve(() => ({ results: [row('n1', 'Bina', 'BDE', 'BDE', { before_enrollment: true }), row('n2', 'Mia', 'MENTOR', 'Mentor', { edited: true }),
    row('n3', 'Unknown', '', '')], count: 3 }));
  await open('lead-notes', { url, emptyDescription: 'None', placeholder: 'Write', loadError: 'Failed' });
  const notes = [...document.querySelectorAll('ol > li')].map((li) => clean(li.textContent));
  assert.match(notes[0], /Bina ?BDE ?Before enrollment.*Note n1/);
  assert.match(notes[1], /Mia ?Mentor.*· edited ?Note n2/);
  assert.ok(!notes[1].includes('Before enrollment'));
  assert.equal(document.querySelectorAll('ol > li:nth-child(3) [data-slot="badge"]').length, 0, 'no empty role badge');
  assert.deepEqual(calls().map((c) => [c.method, c.url]), [['GET', url]]);
});

// ---------------------------------------------------------------------- run
let failures = 0;
for (const { name, fn } of tests) {
  try { await fn(); console.log(`PASS ${name}`); }
  catch (err) { failures++; console.log(`FAIL ${name}: ${err.stack}`); }
  finally { if (cleanup) await cleanup(); cleanup = null; await settle(); }
}
console.error = quiet;
console.log(`${tests.length - failures}/${tests.length} student lifecycle tests passed.`);
process.exit(failures ? 1 : 0);
