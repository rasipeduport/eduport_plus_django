// Normal Session lifecycle tests: where a class stands (Upcoming, In Progress,
// Notes Due, Not Started, Completed, No-show / Not Conducted, Cancelled), what
// its tutor's notes may do (nothing without a Start; once it has ended they
// complete it, however late -- no deadline, no approval), and what an administrator or the student's
// mentor may record or correct -- in the Hub's Sessions page and Learn's
// sessions list, rendered for real in jsdom (harness.jsx) with the API stood
// in for (api-stub.js). The backend decides; these check what is offered.
//
//   npm run test:sessions
import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as esbuild from 'esbuild';
import { JSDOM, VirtualConsole } from 'jsdom';

const require = createRequire(import.meta.url);
const here = path.dirname(fileURLToPath(import.meta.url));
const hubDir = path.resolve(here, '../..');
const src = path.join(hubDir, 'src');

// ------------------------------------------------------------------ bundle
const bundle = path.join(tmpdir(), `hub-sessions-${process.pid}.mjs`);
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
      // One React for the Hub and the Learn components alike.
      for (const dep of ['react', 'react-dom', 'react-router-dom']) build.onResolve({ filter: new RegExp('^' + dep + '(/.*)?$') }, (args) => ({ path: require.resolve(args.path, { paths: [hubDir] }) }));
      build.onResolve({ filter: /lib\/api$/ }, (args) => (args.importer.includes('/frontend/') ? { path: path.join(here, 'api-stub.js') } : undefined));
      build.onResolve({ filter: /^@\// }, (args) => build.resolve(`./${args.path.slice(2)}`, { resolveDir: src, kind: args.kind }));
    },
  }],
});

// ------------------------------------------------------------- browser env
const virtualConsole = new VirtualConsole();
const dom = new JSDOM('<!doctype html><html><head></head><body></body></html>', { url: 'http://localhost:3000/', pretendToBeVisual: true, virtualConsole });
const { window } = dom;
for (const key of Object.getOwnPropertyNames(window)) {
  if (!(key in globalThis)) {
    try { globalThis[key] = window[key]; } catch { /* read-only */ }
  }
}
for (const key of ['window', 'document', 'navigator', 'location', 'history', 'Event', 'CustomEvent', 'EventTarget', 'Node',
  'Element', 'HTMLElement', 'MouseEvent', 'KeyboardEvent', 'FocusEvent', 'getComputedStyle', 'requestAnimationFrame',
  'cancelAnimationFrame', 'localStorage', 'sessionStorage', 'MutationObserver', 'DOMRect', 'AbortController', 'AbortSignal']) {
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

const { mount, act, hub, learn, slots } = await import(pathToFileURL(bundle).href);

// ------------------------------------------------------------------ helpers
const tests = [];
let cleanup;
const test = (name, fn) => tests.push({ name, fn });
const settle = async () => { for (let i = 0; i < 6; i++) await act(async () => new Promise((resolve) => setTimeout(resolve, 0))); };
const click = async (el) => { assert.ok(el, 'nothing to click'); await act(async () => el.click()); await settle(); };
const text = () => document.body.textContent.replace(/\s+/g, ' ');
const buttons = (label) => [...document.querySelectorAll('button')].filter((el) => el.textContent.trim() === label);
const open = async (kind, props) => { cleanup = await mount(kind, props); await settle(); };
const serve = (routes) => {
  globalThis.__sessionsApi = {
    calls: [],
    handler: async (entry) => {
      const answer = routes[`${entry.method} ${entry.url}`];
      if (answer === undefined) return { data: {} };
      return { data: typeof answer === 'function' ? answer(entry) : answer };
    },
  };
};
const calls = (method, url) => globalThis.__sessionsApi.calls.filter((entry) => entry.method === method && entry.url === url);
const type = async (el, value) => {
  const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  await act(async () => el.dispatchEvent(new window.Event('input', { bubbles: true })));
  await settle();
};
// The row's actions menu: [{ label, disabled, title }] as offered.
const rowActions = async () => {
  await click(document.querySelector('button[aria-label="Row actions"]'));
  const menu = document.querySelector('.legacy-ui.animate-fadeIn');
  assert.ok(menu, 'the row actions open');
  return [...menu.querySelectorAll('button')].map((el) => ({ label: el.textContent.trim(), disabled: el.disabled, title: el.title, el }));
};
const tab = async (label) => click(buttons(label)[0]);
// The badges in the table's Status column, in order.
const badges = () => {
  const column = [...document.querySelectorAll('thead th')].findIndex((th) => th.textContent.trim() === 'Status');
  assert.ok(column >= 0, 'a Status column');
  return [...document.querySelectorAll('tbody tr')]
    .flatMap((tr) => [...(tr.children[column]?.querySelectorAll('[data-slot="badge"]') || [])])
    .map((el) => el.textContent.trim());
};
const AWAITING_NOTE = 'Tutor completed · Awaiting mentor attendance';

// ---------------------------------------------------------------- fixtures
const HOUR = 3600 * 1000;
const at = (offset) => new Date(Date.now() + offset).toISOString();
const TUTOR_PROFILE = { id: 't-a', full_name: 'Tutor A', email: 'a@hub.test' };
const session = (extra = {}) => {
  const start = extra.startIn ?? HOUR;
  const { startIn: _s, ...rest } = extra;
  const end = start + HOUR;
  return {
    id: 's-1', student_id: 'stu-1', title: 'Algebra', status: 'scheduled', series_id: null, class_number: null,
    start_time: at(start), end_time: at(end), start_opens_at: at(start - 5 * 60 * 1000),
    students: { student_code: 'EDP1', full_name: 'Riya', mentor_profile: null, avatar_url: null },
    tutor: 't-a', tutor_profile: TUTOR_PROFILE, tutor_meet_link: 'https://meet.google.com/aaa-aaaa-aaa',
    started_at: null, started_by_profile: null, completed_at: null, completed_by_profile: null, duration_hours: 1,
    recording_link: null, notes_link: null, homework_link: null, content_files: {}, homework: null, rating: null,
    outcome_reason: null, outcome_note: null, outcome_kind: null,
    consumes_credit: true,
    ...rest,
  };
};
const started = (startIn, extra = {}) => session({ startIn, started_at: at(startIn), started_by_profile: TUTOR_PROFILE, ...extra });
const ADMIN = {
  id: 'admin', role: 'ADMIN',
  permissions: ['accounts.view_all_sessions', 'accounts.manage_session', 'accounts.create_session', 'accounts.cancel_session',
    'accounts.correct_session_outcome'],
};
const MENTOR = {
  id: 'm-1', role: 'MENTOR',
  permissions: ['accounts.view_mentored_sessions', 'accounts.manage_session', 'accounts.create_session', 'accounts.cancel_session'],
};
const TUTOR = { id: 't-a', role: 'TUTOR', permissions: ['accounts.view_tutored_sessions', 'accounts.edit_session_notes'] };
const sessionsApi = (rows, extra = {}) => serve({ 'GET /api/students/': [], 'GET /api/sessions/': { sessions: rows }, ...extra });

// The states every class can be in, as the backend's ClassStateTests has them.
const CASES = [
  ['upcoming', session({ startIn: 24 * HOUR })],
  ['upcoming', session({ startIn: -10 * 60 * 1000 })],  // under way, nobody started it yet
  ['in_progress', started(-10 * 60 * 1000)],
  ['notes_due', started(-3 * HOUR)],
  ['notes_due', started(-5 * HOUR, { status: 'attended' })],
  ['not_started', session({ startIn: -7 * HOUR })],
  ['not_started', session({ startIn: -9 * HOUR, status: 'attended' })],  // staff attendance is operational only
  ['completed', started(-11 * HOUR, { status: 'attended', completed_at: at(-9 * HOUR) })],
  ['not_conducted', session({ startIn: -13 * HOUR, status: 'not_conducted', outcome_reason: 'STUDENT_NO_SHOW', outcome_kind: 'no_show' })],
  ['cancelled', session({ startIn: 48 * HOUR, status: 'cancelled' })],
];

// -------------------------------------------------------------------- tests
test('Hub and Learn put every class in the same one state, as the backend does', () => {
  const now = new Date();
  for (const [expected, row] of CASES) {
    assert.equal(hub.classState(row, now), expected, JSON.stringify(row));
    assert.equal(learn.sessionState(row, now), expected, JSON.stringify(row));
  }
});

test("The tutor's notes: none without a Start, then at any time -- they never complete the class", () => {
  assert.equal(hub.notesMode(session({ startIn: 24 * HOUR })), 'not_started');
  assert.equal(hub.notesMode(session({ startIn: -7 * HOUR })), 'not_started');
  assert.equal(hub.notesMode(session({ startIn: -7 * HOUR, status: 'attended' })), 'not_started');
  // From the start on -- under way, over, weeks later, completed, attended -- they are submitted or updated.
  for (const row of [started(-10 * 60 * 1000), started(-3 * HOUR), started(-30 * 24 * HOUR),
    started(-10 * 60 * 1000, { completed_at: at(-60 * 1000) }), started(-3 * HOUR, { status: 'attended', completed_at: at(-HOUR) })]) {
    assert.equal(hub.notesMode(row), 'save', JSON.stringify(row));
  }
  assert.equal(hub.notesMode(session({ status: 'cancelled' })), null);
  assert.equal(hub.notesMode(session({ startIn: -5 * HOUR, status: 'not_conducted' })), null);
  for (const gone of ['notesDueBy', 'lateNotesPending', 'notesOverdue']) assert.equal(hub[gone], undefined, gone);
});

test('Complete Session and Mark Attended: completion once started; attendance only once completed, never by the clock', () => {
  const now = new Date();
  assert.ok(!hub.mayComplete(session({ startIn: 24 * HOUR })), 'not before a start');
  assert.ok(!hub.mayComplete(session({ startIn: -10 * 60 * 1000 })), 'under way but nobody started it');
  assert.ok(hub.mayComplete(started(-10 * 60 * 1000)), 'in progress');
  assert.ok(hub.mayComplete(started(-3 * HOUR)), 'over, not completed');
  assert.ok(hub.mayComplete(started(-3 * HOUR, { status: 'attended' })), 'attended without its completion');
  assert.ok(!hub.mayComplete(started(-10 * 60 * 1000, { completed_at: at(-60 * 1000) })), 'once only');
  assert.ok(!hub.mayComplete(started(-3 * HOUR, { status: 'cancelled' })));
  assert.ok(!hub.mayComplete(started(-3 * HOUR, { status: 'not_conducted' })));
  // Mark Attended: at once after the completion, and only then -- the clock opens nothing.
  const inProgress = started(-10 * 60 * 1000);
  assert.ok(!hub.mayMarkAttended(inProgress));
  assert.ok(hub.mayMarkAttended({ ...inProgress, completed_at: at(-60 * 1000) }), 'immediately after completion');
  assert.ok(!hub.mayMarkAttended(started(-2 * HOUR)), 'not an hour after the end without the completion');
  assert.ok(!hub.mayMarkAttended(started(-3 * 24 * HOUR)), 'nor days later');
  assert.ok(!hub.mayMarkAttended(session({ startIn: -7 * HOUR })), 'never a class nobody started (Not Started)');
  assert.ok(!hub.mayMarkAttended(session({ startIn: -30 * 24 * HOUR })), 'however long ago it ended');
  assert.ok(hub.mayMarkAttended(started(-3 * 24 * HOUR, { completed_at: at(-HOUR) })), 'completed days later: at once');
  assert.ok(!hub.mayMarkAttended(started(-3 * HOUR, { status: 'attended' })), 'already attended');
  // Resource links only once attended; Notes Pending on a completed or attended class still without notes.
  assert.ok(!hub.mayEditResources(started(-10 * 60 * 1000)), 'not once started');
  assert.ok(!hub.mayEditResources(started(-10 * 60 * 1000, { completed_at: at(-60 * 1000) })), 'not once completed');
  assert.ok(!hub.mayEditResources(session({ startIn: -7 * HOUR })), 'not once ended');
  assert.ok(hub.mayEditResources(started(-3 * HOUR, { status: 'attended' })));
  assert.ok(hub.notesPending(started(-10 * 60 * 1000, { completed_at: at(-60 * 1000) })));
  assert.ok(hub.notesPending(started(-3 * HOUR, { status: 'attended' })));
  assert.ok(!hub.notesPending(started(-10 * 60 * 1000, { completed_at: at(-60 * 1000), notes_link: 'https://n.test/1' })));
  assert.ok(!hub.notesPending(started(-10 * 60 * 1000)), 'not before completion or attendance');
});

test('Outcomes and cancelling: recorded once ended without a completion; cancelled until a start, before or after the end', () => {
  const now = new Date();
  assert.ok(hub.mayRecordOutcome(session({ startIn: -7 * HOUR }), now));
  assert.ok(hub.mayRecordOutcome(started(-3 * HOUR), now));
  assert.ok(!hub.mayRecordOutcome(session({ startIn: -10 * 60 * 1000 }), now), 'not before the end');
  assert.ok(!hub.mayRecordOutcome(started(-3 * HOUR, { status: 'attended', completed_at: at(-HOUR) }), now));
  assert.ok(!hub.mayRecordOutcome(started(-3 * HOUR, { status: 'attended', homework: { id: 'h-1', status: 'assigned' } }), now));
  assert.ok(hub.mayCancel(session({ startIn: -10 * 60 * 1000 }), now), 'under way with nobody having started it, it may still be cancelled');
  assert.ok(hub.mayCancel(session({ startIn: 24 * HOUR }), now), 'upcoming as before');
  assert.ok(!hub.mayCancel(started(-10 * 60 * 1000), now), 'never once someone started it');
  assert.ok(!hub.mayCancel(started(-10 * 60 * 1000, { completed_at: at(-60 * 1000) }), now), 'nor once completed');
  assert.ok(hub.mayCancel(session({ startIn: -2 * HOUR }), now), 'and once it has ended with nobody having started it (Not Started)');
  assert.ok(!hub.mayCancel(session({ startIn: -2 * HOUR, status: 'attended' }), now), 'never an attended class, started or not');
  assert.ok(!hub.mayCancel(session({ startIn: -2 * HOUR, status: 'cancelled' }), now), 'nor one already cancelled');
});

test('Learn tells the student what happened, never the staff reason', () => {
  const now = new Date();
  const label = (row) => learn.sessionBadge(row, now).label;
  assert.equal(label(session({ startIn: 24 * HOUR })), 'Scheduled');
  assert.equal(label(started(-10 * 60 * 1000)), 'In progress');
  assert.equal(label(started(-3 * HOUR)), 'Awaiting update');
  assert.equal(label(started(-10 * 60 * 1000, { completed_at: at(-60 * 1000) })), 'Completed');
  assert.equal(label(session({ startIn: -7 * HOUR })), 'Awaiting update');
  assert.equal(label(session({ startIn: -7 * HOUR, status: 'attended' })), 'Attended');
  assert.equal(label(started(-11 * HOUR, { status: 'attended', completed_at: at(-9 * HOUR) })), 'Attended');
  assert.equal(label(session({ startIn: -13 * HOUR, status: 'not_conducted', outcome_kind: 'no_show' })), 'Missed');
  assert.equal(label(session({ startIn: -13 * HOUR, status: 'not_conducted', outcome_kind: 'not_conducted' })), 'Not held');
});

test('Sessions page: the tabs follow where each class stands, Needs Action counted beside its tab', async () => {
  sessionsApi(CASES.map(([, row], i) => ({ ...row, id: `s-${i}`, title: `Class ${i}` })));
  await open('sessions', { user: ADMIN });
  for (const label of ['Upcoming', 'Needs Action', 'Completed', 'No-show / Not Conducted', 'Cancelled']) {
    assert.equal(buttons(label).length, 1, label);
  }
  const titles = () => [...document.querySelectorAll('tbody tr')].map((tr) => tr.querySelector('td').textContent.trim());
  assert.deepEqual(titles().sort(), ['Class 0', 'Class 1', 'Class 2']);
  assert.ok(text().includes('Not started yet'), 'a class under way that nobody started says so');
  await tab('Needs Action');
  assert.deepEqual(titles().sort(), ['Class 3', 'Class 4', 'Class 5', 'Class 6']);
  assert.ok(document.querySelector('[aria-label="4 need action"]'), 'Needs Action counts its classes');
  assert.ok(text().includes('Nobody started this class'));
  assert.ok(text().includes("Awaiting the tutor's completion"));
  assert.ok(text().includes('Awaiting Completion'));
  await tab('Completed');
  assert.deepEqual(titles(), ['Class 7']);
  await tab('No-show / Not Conducted');
  assert.deepEqual(titles(), ['Class 8']);
  assert.ok(text().includes('No-show') && text().includes('Student no-show'));
  await tab('Cancelled');
  assert.deepEqual(titles(), ['Class 9']);
});

test('Sessions page: Upcoming lists the nearest class first and the furthest last, for every role and student filter; the other tabs keep the API order', async () => {
  const DAY = 24 * HOUR;
  // Three classes share a start: the one that ends first leads, then by id -- whatever order the API sends them in.
  const tieStart = at(3 * HOUR);
  const tieEnd = at(4 * HOUR);
  const other = { student_id: 'stu-2', students: { student_code: 'EDP2', full_name: 'Kiran', mentor_profile: null, avatar_url: null } };
  // As the API sends them: newest first, two students mixed.
  const rows = [
    session({ id: 'u-far', title: 'Far', startIn: 6 * DAY, ...other }),
    session({ id: 'c-later', title: 'Cancel later', startIn: 2 * DAY, status: 'cancelled', cancellation_reason: 'Moved' }),
    session({ id: 'u-tomorrow', title: 'Tomorrow', startIn: DAY }),
    session({ id: 'u-tie-b', title: 'Tie B', startIn: 3 * HOUR, start_time: tieStart, end_time: tieEnd }),
    session({ id: 'u-tie-a', title: 'Tie A', startIn: 3 * HOUR, start_time: tieStart, end_time: tieEnd, ...other }),
    session({ id: 'u-tie-z', title: 'Tie short', startIn: 3 * HOUR, start_time: tieStart, end_time: at(3.5 * HOUR) }),
    session({ id: 'u-soon', title: 'Soon', startIn: HOUR, ...other }),
    session({ id: 'u-due', title: 'Under way', startIn: -5 * 60 * 1000 }),  // under way, nobody started it yet
    started(-20 * 60 * 1000, { id: 'u-live', title: 'In progress' }),
    started(-3 * HOUR, { id: 'n-recent', title: 'Due recent' }),
    started(-5 * HOUR, { id: 'd-recent', title: 'Done recent', status: 'attended', completed_at: at(-4 * HOUR) }),
    session({ id: 'x-recent', title: 'No-show recent', startIn: -6 * HOUR, status: 'not_conducted', outcome_kind: 'no_show', outcome_reason: 'STUDENT_NO_SHOW' }),
    session({ id: 'n-old', title: 'Not started old', startIn: -30 * HOUR, ...other }),
    started(-2 * DAY, { id: 'd-old', title: 'Done old', status: 'attended', completed_at: at(-2 * DAY + HOUR) }),
    session({ id: 'x-old', title: 'Not held old', startIn: -3 * DAY, status: 'not_conducted', outcome_kind: 'not_conducted', outcome_reason: 'TUTOR_ABSENT' }),
    session({ id: 'c-old', title: 'Cancel old', startIn: -4 * DAY, status: 'cancelled', cancellation_reason: 'Ill' }),
  ];
  const titles = () => [...document.querySelectorAll('tbody tr')].map((tr) => tr.querySelector('td').textContent.trim());
  const UPCOMING = ['In progress', 'Under way', 'Soon', 'Tie short', 'Tie A', 'Tie B', 'Tomorrow', 'Far'];
  const OTHER_TABS = [
    ['Needs Action', ['Due recent', 'Not started old']],
    ['Completed', ['Done recent', 'Done old']],
    ['No-show / Not Conducted', ['No-show recent', 'Not held old']],
    ['Cancelled', ['Cancel later', 'Cancel old']],
  ];
  const kiran = new Set(rows.filter((row) => row.student_id === 'stu-2').map((row) => row.title));
  for (const user of [ADMIN, MENTOR, TUTOR]) {
    for (const path of ['/sessions', '/sessions?student_id=stu-1']) {
      const shown = path.includes('student_id') ? (list) => list.filter((title) => !kiran.has(title)) : (list) => list;
      sessionsApi(rows);
      await open('sessions', { user, path });
      assert.deepEqual(titles(), shown(UPCOMING), `${user.role} ${path}: Upcoming nearest first`);
      for (const [label, expected] of OTHER_TABS) {
        await tab(label);
        assert.deepEqual(titles(), shown(expected), `${user.role} ${path}: ${label} as the API sends it`);
      }
      // Back on Upcoming the order holds, also under the search box.
      await tab('Upcoming');
      assert.deepEqual(titles(), shown(UPCOMING), `${user.role} ${path}: Upcoming again`);
      await type(document.querySelector('input[placeholder="Filter by session title or student..."]'), 'Tie');
      assert.deepEqual(titles(), shown(['Tie short', 'Tie A', 'Tie B']), `${user.role} ${path}: searched`);
      await cleanup(); cleanup = null;
    }
  }
});

test('Tutor: only Complete Session until they complete the class; then Submit Notes, or Update Notes once notes are in', async () => {
  const rowMenu = () => document.querySelector('button[aria-label="Row actions"]');
  // Before anyone started it (to come, or over): nothing to do yet.
  for (const [row, path] of [[session({ startIn: 24 * HOUR }), '/sessions'], [session({ startIn: -7 * HOUR }), '/sessions?tab=needs_action']]) {
    sessionsApi([row]);
    await open('sessions', { user: TUTOR, path });
    assert.equal(rowMenu(), null, 'no actions before a start');
    assert.equal(buttons('Complete Session').length, 0);
    await cleanup(); cleanup = null;
  }
  // In progress: Complete Session beside the room, and no row menu repeating it; no notes yet.
  sessionsApi([started(-10 * 60 * 1000)]);
  await open('sessions', { user: TUTOR });
  assert.equal(document.querySelectorAll('button[aria-label^="Complete Session:"]').length, 1, 'Complete Session beside the room');
  assert.equal(rowMenu() === null, true, 'no row menu repeating it');
  // With the Meeting column hidden there is no button beside a room, so the row menu offers it instead.
  const columnsButton = buttons('Columns')[0];
  await act(async () => columnsButton.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
  await settle();
  await click([...document.querySelectorAll('[role="menuitemcheckbox"]')].find((el) => el.textContent.trim() === 'meeting'));
  assert.equal(document.querySelectorAll('button[aria-label^="Complete Session:"]').length, 0, 'the Meeting column is hidden');
  assert.deepEqual((await rowActions()).map((item) => [item.label, item.disabled]), [['Complete Session', false]]);
  await cleanup(); cleanup = null;
  // Over and not completed yet, or attended without its completion: still Complete Session only.
  for (const row of [started(-3 * HOUR), started(-5 * HOUR, { status: 'attended' })]) {
    sessionsApi([row]);
    await open('sessions', { user: TUTOR, path: '/sessions?tab=needs_action' });
    assert.deepEqual((await rowActions()).map((item) => item.label), ['Complete Session']);
    await cleanup(); cleanup = null;
  }
  // Completed: Submit Notes while none are in, Update Notes once they are -- also once attended. No second completion.
  for (const [row, label] of [
    [started(-10 * 60 * 1000, { completed_at: at(-60 * 1000) }), 'Submit Notes'],
    [started(-10 * 60 * 1000, { completed_at: at(-60 * 1000), notes_link: 'https://n.test/1' }), 'Update Notes'],
    [started(-11 * HOUR, { status: 'attended', completed_at: at(-9 * HOUR) }), 'Submit Notes'],
    [started(-11 * HOUR, { status: 'attended', completed_at: at(-9 * HOUR), notes_link: 'https://n.test/1' }), 'Update Notes'],
  ]) {
    sessionsApi([row]);
    await open('sessions', { user: TUTOR, path: '/sessions?tab=completed' });
    assert.deepEqual((await rowActions()).map((item) => [item.label, item.disabled]), [[label, false]], JSON.stringify(row));
    assert.equal(buttons('Complete Session').length, 0);
    await cleanup(); cleanup = null;
  }
  // Cancelled or recorded as not conducted: nothing.
  for (const row of [started(-3 * HOUR, { status: 'cancelled' }), started(-3 * HOUR, { status: 'not_conducted', outcome_kind: 'no_show' })]) {
    sessionsApi([row]);
    await open('sessions', { user: TUTOR, path: row.status === 'cancelled' ? '/sessions?tab=cancelled' : '/sessions?tab=not_conducted' });
    assert.equal(rowMenu(), null);
    await cleanup(); cleanup = null;
  }
});

test('Tutor: Complete Session asks first; notes are optional, sent only after the completion, and never complete it themselves', async () => {
  const row = started(-10 * 60 * 1000);
  const run = async (handler) => {
    const order = [];
    serve({ 'GET /api/students/': [], 'GET /api/sessions/': { sessions: [row] } });
    const fallback = globalThis.__sessionsApi.handler;
    globalThis.__sessionsApi.handler = async (entry) => {
      order.push(`${entry.method} ${entry.url}`);
      const answer = handler(entry);
      return answer === undefined ? fallback(entry) : answer;
    };
    await open('sessions', { user: TUTOR });
    // An in-progress class: Complete Session is the button beside its room (the row has no menu then).
    await click(document.querySelector('button[aria-label^="Complete Session:"]'));
    return order;
  };
  const dialogTitled = (title) => [...document.querySelectorAll('[role="dialog"]')].find((el) => el.querySelector('h2')?.textContent.trim() === title);
  const completed = { data: { success: true, completed: true, session: { ...row, completed_at: at(0) } } };

  // Without notes: confirmed, completed; nothing else sent.
  let order = await run((entry) => (entry.method === 'POST' ? completed : undefined));
  let dialog = dialogTitled('Complete Session?');
  assert.ok(dialog, 'the confirmation opens');
  assert.match(dialog.textContent, /Are you sure you have completed this session\?/);
  assert.match(dialog.textContent, /Session Notes \(optional\)/);
  assert.match(dialog.textContent, /Notes are not required to complete the session\. You can also submit them later from Submit Notes\./);
  assert.ok(buttons('Cancel').length >= 1);
  await click(buttons('Confirm Completion')[0]);
  assert.deepEqual(order.filter((call) => !call.startsWith('GET')), [`POST /api/sessions/${row.id}/complete/`]);
  assert.equal(dialogTitled('Complete Session?'), undefined, 'it closes');
  await cleanup(); cleanup = null;

  // Cancel sends nothing.
  order = await run(() => undefined);
  await click(buttons('Cancel')[0]);
  assert.deepEqual(order.filter((call) => !call.startsWith('GET')), []);
  await cleanup(); cleanup = null;

  // With a notes link: the completion first, then the notes.
  order = await run((entry) => (entry.method === 'POST' ? completed : entry.method === 'PUT' ? { data: { success: true, completed: false } } : undefined));
  await type(dialogTitled('Complete Session?').querySelector('input[type="url"]'), 'https://docs.example/notes');
  await click(buttons('Confirm Completion')[0]);
  assert.deepEqual(order.filter((call) => !call.startsWith('GET')), [`POST /api/sessions/${row.id}/complete/`, 'PUT /api/sessions/']);
  assert.deepEqual(globalThis.__sessionsApi.calls.find((call) => call.method === 'PUT').data, { id: row.id, notes_link: 'https://docs.example/notes' });
  await cleanup(); cleanup = null;

  // Notes that fail: the completion stands, and the dialog says the notes can come later.
  order = await run((entry) => {
    if (entry.method === 'POST') return completed;
    if (entry.method === 'PUT') throw Object.assign(new Error('HTTP 500'), { response: { status: 500, data: { error: 'Storage is unavailable' } } });
    return undefined;
  });
  await type(dialogTitled('Complete Session?').querySelector('input[type="url"]'), 'https://docs.example/notes');
  await click(buttons('Confirm Completion')[0]);
  dialog = dialogTitled('Complete Session?');
  assert.ok(dialog, 'it stays open to say so');
  assert.match(dialog.textContent, /Session completed, but your notes could not be saved: Storage is unavailable\. You can submit them later from Submit Notes\./);
  assert.equal(buttons('Confirm Completion').length, 0);
  assert.equal(order.filter((call) => call.startsWith('POST')).length, 1, 'completed once');
  await cleanup(); cleanup = null;

  // A refused completion (nobody started it, say) says why and leaves the dialog open.
  order = await run((entry) => {
    if (entry.method === 'POST') throw Object.assign(new Error('HTTP 409'), { response: { status: 409, data: { error: 'This session has not been started, so it cannot be completed yet. Start it first.', code: 'SESSION_NOT_STARTED' } } });
    return undefined;
  });
  await click(buttons('Confirm Completion')[0]);
  assert.match(dialogTitled('Complete Session?').textContent, /cannot be completed yet\. Start it first\./);
});

test('Tutor: Submit Notes, once completed, saves the notes alone -- never another completion', async () => {
  const row = started(-10 * 60 * 1000, { completed_at: at(-60 * 1000), completed_by_profile: TUTOR_PROFILE });
  sessionsApi([row], { 'PUT /api/sessions/': { success: true, completed: false } });
  await open('sessions', { user: TUTOR, path: '/sessions?tab=completed' });
  assert.ok(badges().includes('Completed'), badges().join(', '));
  assert.ok(text().includes(AWAITING_NOTE), text());
  const item = (await rowActions()).find((entry) => entry.label === 'Submit Notes');
  await click(item.el);
  assert.equal(buttons('Submit & Complete').length, 0);
  assert.match(text(), /Paste a link to your notes or upload the file \(PDF, image, or video\)\. You can update them later\./);
  await type(document.querySelector('input[type="url"]'), 'https://docs.example/notes');
  await click(buttons('Submit Notes').find((el) => el.type === 'submit'));
  assert.deepEqual(calls('PUT', '/api/sessions/').map((call) => call.data), [{ id: row.id, notes_link: 'https://docs.example/notes' }]);
  assert.equal(globalThis.__sessionsApi.calls.filter((call) => call.url.endsWith('/complete/')).length, 0);
});

test('Staff: an ended class nobody started offers Reschedule, Record Outcome and Cancel Session -- never Mark Attended; one still to come only Cancel', async () => {
  sessionsApi([session({ startIn: -7 * HOUR })]);
  await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
  let labels = (await rowActions()).map((item) => item.label);
  // No Mark Attended: nobody started it, so its tutor can never complete it. Resource links wait for the attendance.
  assert.deepEqual(labels, ['Reschedule', 'Record Outcome', 'Cancel Session']);
  // The hint under its badge says so (a tooltip).
  assert.ok(document.querySelector('[title="It cannot be completed by its tutor; its outcome can be recorded, or it can be cancelled."]'), 'the Not Started hint names both');
  await cleanup(); cleanup = null;

  // The same class as an administrator, and one a mentor marked attended through the fallback: attended, so no Cancel.
  sessionsApi([session({ startIn: -7 * HOUR })]);
  await open('sessions', { user: ADMIN, path: '/sessions?tab=needs_action' });
  assert.ok((await rowActions()).map((item) => item.label).includes('Cancel Session'));
  await cleanup(); cleanup = null;
  sessionsApi([session({ startIn: -9 * HOUR, status: 'attended' })]);
  await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
  labels = (await rowActions()).map((item) => item.label);
  assert.ok(!labels.includes('Cancel Session') && !labels.includes('Mark Attended'), labels.join(', '));
  await cleanup(); cleanup = null;

  // Without cancel_session: no Cancel Session, whatever the class.
  sessionsApi([session({ startIn: -7 * HOUR })]);
  await open('sessions', { user: { ...MENTOR, permissions: MENTOR.permissions.filter((p) => p !== 'accounts.cancel_session') }, path: '/sessions?tab=needs_action' });
  labels = (await rowActions()).map((item) => item.label);
  assert.deepEqual(labels, ['Reschedule', 'Record Outcome']);
  await cleanup(); cleanup = null;

  sessionsApi([session({ startIn: 24 * HOUR })]);
  await open('sessions', { user: MENTOR });
  labels = (await rowActions()).map((item) => item.label);
  assert.ok(labels.includes('Cancel Session') && !labels.includes('Record Outcome'), labels.join(', '));
  assert.ok(!labels.includes('Edit Resource Links'), labels.join(', '));
});

test('Staff: Cancel Session on a Not Started class asks why, says the hours come back, and sends the cancellation once', async () => {
  const row = session({ id: 's-ns', startIn: -7 * HOUR, duration_hours: 1.5, end_time: at(-7 * HOUR + 1.5 * HOUR) });
  const put = [];
  sessionsApi([row], {
    'PUT /api/sessions/': (entry) => { put.push(entry.data); return { success: true, session: { ...row, status: 'cancelled', cancellation_reason: entry.data.cancellation_reason } }; },
  });
  await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
  await click((await rowActions()).find((item) => item.label === 'Cancel Session').el);
  const heading = [...document.querySelectorAll('h3')].find((el) => el.textContent.trim() === 'Cancel Session');
  assert.ok(heading, 'the Cancel Session dialog opens');
  const dialog = heading.closest('form')?.parentElement || heading.parentElement;
  assert.match(dialog.textContent, /Reason for Cancellation/);
  assert.match(dialog.textContent, /Nobody started this class and its scheduled time has passed\. Cancelling it returns 1\.5 hours to the student's class quota\./);
  const reason = dialog.querySelector('textarea');
  assert.ok(reason.required, 'the reason is mandatory');
  // Confirming with no reason sends nothing.
  await click(buttons('Confirm Cancel')[0]);
  assert.deepEqual(put, []);
  await type(reason, 'Tutor unavailable');
  await click(buttons('Confirm Cancel')[0]);
  assert.deepEqual(put, [{ id: 's-ns', status: 'CANCELLED', cancellation_reason: 'Tutor unavailable' }]);
  assert.equal(globalThis.__sessionsApi.calls.filter((call) => call.url.endsWith('/cancel/')).length, 0, 'a class on its own never goes through the series path');
  assert.equal([...document.querySelectorAll('h3')].find((el) => el.textContent.trim() === 'Cancel Session'), undefined, 'the dialog closes');
  await cleanup(); cleanup = null;

  // An upcoming class: the dialog, with no such note.
  sessionsApi([session({ startIn: 24 * HOUR })]);
  await open('sessions', { user: MENTOR });
  await click((await rowActions()).find((item) => item.label === 'Cancel Session').el);
  assert.ok(!text().includes('Nobody started this class'));
});

test('Staff: Mark Attended only once the tutor completes -- waiting from a start, never for a class nobody started; no Cancel once started; links once attended', async () => {
  const menu = async (row, path = '/sessions') => {
    sessionsApi([row]);
    await open('sessions', { user: MENTOR, path });
    const items = await rowActions();
    await cleanup(); cleanup = null;
    return Object.fromEntries(items.map((item) => [item.label, item]));
  };
  // In progress: no Cancel, Mark Attended waiting -- saying why.
  let items = await menu(started(-10 * 60 * 1000));
  assert.ok(!('Cancel Session' in items) && !('Edit Resource Links' in items), Object.keys(items).join(', '));
  assert.ok(items['Mark Attended'].disabled);
  assert.equal(items['Mark Attended'].title, 'Available once the tutor completes the session');
  // Completed by its tutor, notes still pending: Mark Attended at once.
  items = await menu(started(-10 * 60 * 1000, { completed_at: at(-60 * 1000), completed_by_profile: TUTOR_PROFILE }), '/sessions?tab=needs_action');
  assert.equal(items['Mark Attended'].disabled, false);
  assert.ok(!('Cancel Session' in items) && !('Edit Resource Links' in items), Object.keys(items).join(', '));
  // Ended without the completion -- 59 minutes, 61 minutes or three days ago: still waiting. The clock opens nothing.
  for (const ago of [HOUR + 59 * 60 * 1000, HOUR + 61 * 60 * 1000, 3 * 24 * HOUR]) {
    items = await menu(started(-ago), '/sessions?tab=needs_action');
    assert.ok(items['Mark Attended'].disabled, `${ago / 60000} minutes ago`);
    assert.equal(items['Mark Attended'].title, 'Available once the tutor completes the session');
  }
  // Nobody started it and it ended three days ago (Not Started): no Mark Attended at all -- it can never be completed.
  items = await menu(session({ startIn: -3 * 24 * HOUR }), '/sessions?tab=needs_action');
  assert.deepEqual(Object.keys(items), ['Reschedule', 'Record Outcome', 'Cancel Session']);
  // Upcoming with nobody having started it: no Mark Attended either.
  items = await menu(session({ startIn: 24 * HOUR }));
  assert.ok(!('Mark Attended' in items), Object.keys(items).join(', '));
  // Attended: Edit Resource Links, and no more Mark Attended.
  items = await menu(started(-11 * HOUR, { status: 'attended', completed_at: at(-9 * HOUR) }), '/sessions?tab=completed');
  assert.ok('Edit Resource Links' in items && !('Mark Attended' in items), Object.keys(items).join(', '));
});

test('Sessions page: a completed class awaits attendance in Needs Action for staff and under Completed for its tutor', async () => {
  const row = started(-10 * 60 * 1000, { completed_at: at(-60 * 1000), completed_by_profile: TUTOR_PROFILE });
  sessionsApi([row]);
  await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
  assert.deepEqual(badges(), ['Completed', 'Notes Pending']);
  assert.ok(document.querySelector('[aria-label="1 need action"]'));
  await cleanup(); cleanup = null;
  // For its tutor it is done: under Completed.
  sessionsApi([row]);
  await open('sessions', { user: TUTOR, path: '/sessions?tab=completed' });
  assert.deepEqual(badges(), ['Completed', 'Notes Pending']);
  await cleanup(); cleanup = null;
  // Attended without its tutor's completion: never labelled as completed.
  sessionsApi([started(-5 * HOUR, { status: 'attended' })]);
  await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
  assert.ok(text().includes('Attended · Not completed'), text());
  assert.ok(!text().includes('Completed by tutor'), text());
});

test('Status: "Completed" + Notes Pending (only while notes are missing) + "Tutor completed · Awaiting mentor attendance" until attended, then "Attended"', async () => {
  const NOTES = { notes_link: 'https://docs.example/notes' };
  const completed = (extra = {}) => started(-10 * 60 * 1000, { completed_at: at(-60 * 1000), completed_by_profile: TUTOR_PROFILE, ...extra });
  const attended = (extra = {}) => started(-11 * HOUR, { status: 'attended', completed_at: at(-9 * HOUR), completed_by_profile: TUTOR_PROFILE, ...extra });
  const seen = async (kind, row, props = {}) => {
    if (kind === 'sessions') sessionsApi([row]);
    await open(kind, kind === 'sessions' ? props : { sessions: [row] });
    const shown = { badges: badges(), text: text() };
    await cleanup(); cleanup = null;
    return shown;
  };
  // Every view that badges a class: the Sessions page for its tutor, the student's mentor and an administrator,
  // and the student profile's Sessions tab.
  const views = [
    ['tutor', 'sessions', { user: TUTOR, path: '/sessions?tab=completed' }, { user: TUTOR, path: '/sessions?tab=completed' }],
    ['mentor', 'sessions', { user: MENTOR, path: '/sessions?tab=needs_action' }, { user: MENTOR, path: '/sessions?tab=completed' }],
    ['admin', 'sessions', { user: ADMIN, path: '/sessions?tab=needs_action' }, { user: ADMIN, path: '/sessions?tab=completed' }],
    ['profile', 'profile-sessions', {}, {}],
  ];
  for (const [who, kind, awaiting, done] of views) {
    // 1. Completed by its tutor, notes missing.
    let shown = await seen(kind, completed(), awaiting);
    assert.deepEqual(shown.badges, ['Completed', 'Notes Pending'], `${who}: ${shown.badges}`);
    assert.ok(shown.text.includes(AWAITING_NOTE), `${who}: ${shown.text}`);
    assert.ok(!shown.text.includes('Completed · Awaiting attendance') && !shown.text.includes('awaiting attendance'), `${who}: ${shown.text}`);
    // 2. Completed, notes in: no Notes Pending, still awaiting the mentor.
    shown = await seen(kind, completed(NOTES), awaiting);
    assert.deepEqual(shown.badges, ['Completed'], `${who}: ${shown.badges}`);
    assert.ok(shown.text.includes(AWAITING_NOTE), `${who}: ${shown.text}`);
    // 3. Attended: "Attended", the awaiting line gone; Notes Pending stays while the notes are missing.
    shown = await seen(kind, attended(), done);
    assert.deepEqual(shown.badges, ['Attended', 'Notes Pending'], `${who}: ${shown.badges}`);
    assert.ok(!shown.text.includes(AWAITING_NOTE), `${who}: ${shown.text}`);
    shown = await seen(kind, attended(NOTES), done);
    assert.deepEqual(shown.badges, ['Attended'], `${who}: ${shown.badges}`);
    assert.ok(!shown.text.includes(AWAITING_NOTE), `${who}: ${shown.text}`);
  }
  // On the Sessions page an attended class still says when its tutor completed it.
  const page = await seen('sessions', attended(NOTES), { user: MENTOR, path: '/sessions?tab=completed' });
  assert.ok(page.text.includes('Completed by tutor ·'), page.text);
});

// ------------------------------------------------- student profile -> Sessions
const MIN = 60 * 1000;
const OTHER_TUTOR = { id: 't-b', role: 'TUTOR', permissions: ['accounts.view_tutored_sessions', 'accounts.edit_session_notes'] };
const MEET = 'https://meet.google.com/aaa-aaaa-aaa';
// The profile row titled `title`, and what its last cell offers besides the arrow.
const profileRow = (title) => [...document.querySelectorAll('tbody tr')].find((tr) => tr.querySelector('td:nth-child(2) span')?.textContent === title);
const offers = (title) => {
  const cell = profileRow(title).lastElementChild.firstElementChild;
  return [...cell.children].slice(0, -1).map((el) => el.textContent.trim());
};
const PROFILE_ROWS = () => [
  session({ id: 'p-soon', title: 'Soon', startIn: 10 * MIN }),
  session({ id: 'p-window', title: 'Window', startIn: 3 * MIN }),
  started(-10 * MIN, { id: 'p-live', title: 'Live' }),
  started(-10 * MIN, { id: 'p-done', title: 'Done early', completed_at: at(-MIN), completed_by_profile: TUTOR_PROFILE }),
  started(-11 * HOUR, { id: 'p-attended', title: 'Taught', status: 'attended', completed_at: at(-9 * HOUR) }),
  started(-3 * HOUR, { id: 'p-over', title: 'Over' }),
  session({ id: 'p-cancelled', title: 'Called off', startIn: HOUR, status: 'cancelled' }),
  session({ id: 'p-nc', title: 'Not held', startIn: -13 * HOUR, status: 'not_conducted', outcome_reason: 'TUTOR_ABSENT', outcome_kind: 'not_conducted' }),
  session({ id: 'p-later', title: 'Next week', startIn: 7 * 24 * HOUR }),
];

test('Profile action: a countdown within 24 hours, then from 5 minutes before -- Start in Sessions / Continue for its tutor, Join Meet for staff', () => {
  const now = Date.now();
  // [its tutor, the mentor, an administrator, another tutor]
  const all = (row, when = now) => [TUTOR, MENTOR, ADMIN, OTHER_TUTOR].map((user) => hub.profileSessionAction(row, user, when)?.kind ?? null);
  assert.deepEqual(all(session({ startIn: 10 * MIN })), ['starts_in', 'starts_in', 'starts_in', null]);
  assert.deepEqual(all(session({ startIn: 23 * HOUR })), ['starts_in', 'starts_in', 'starts_in', null]);
  assert.deepEqual(all(session({ startIn: 25 * HOUR })), [null, null, null, null]);
  // The window opens exactly at start_opens_at (start - 5 minutes), not a moment before.
  const edge = session({ startIn: 5 * MIN });
  const opens = new Date(edge.start_opens_at).getTime();
  assert.deepEqual(all(edge, opens - 1), ['starts_in', 'starts_in', 'starts_in', null]);
  assert.deepEqual(all(edge, opens), ['start_in_sessions', 'join', 'join', null]);
  assert.deepEqual(all(session({ startIn: 3 * MIN })), ['start_in_sessions', 'join', 'join', null]);
  assert.deepEqual(all(session({ startIn: -10 * MIN })), ['start_in_sessions', 'join', 'join', null]);  // under way, nobody started it
  assert.deepEqual(all(started(-10 * MIN)), ['continue', 'join', 'join', null]);
  // Nothing once it has ended, been completed (early too) or attended, nor when cancelled, not conducted or never started.
  for (const row of [
    started(-3 * HOUR),
    started(-10 * MIN, { completed_at: at(-MIN) }),
    started(-11 * HOUR, { status: 'attended', completed_at: at(-9 * HOUR) }),
    session({ startIn: HOUR, status: 'cancelled' }),
    session({ startIn: 3 * MIN, status: 'cancelled' }),
    session({ startIn: -13 * HOUR, status: 'not_conducted', outcome_reason: 'STUDENT_NO_SHOW', outcome_kind: 'no_show' }),
    session({ startIn: -7 * HOUR }),
  ]) {
    assert.deepEqual(all(row), [null, null, null, null], JSON.stringify(row));
  }
  assert.equal(hub.profileSessionAction(session({ startIn: 10 * MIN }), MENTOR, now).at.getTime(), new Date(session({ startIn: 10 * MIN }).start_time).getTime());
  assert.equal(hub.startsInLabel(now + 10 * MIN, now), 'Starts in 10 min');
  assert.equal(hub.startsInLabel(now + 130 * MIN, now), 'Starts in 2 h 10 min');
  assert.equal(hub.startsInLabel(now + 3 * HOUR, now), 'Starts in 3 h');
  assert.equal(hub.startsInLabel(now + 20 * 1000, now), 'Starts in 1 min');
});

test('Profile Sessions: every row has an arrow to its own row on the Sessions page; Start Session is never offered here', async () => {
  const rows = PROFILE_ROWS();
  for (const user of [TUTOR, MENTOR, ADMIN, OTHER_TUTOR]) {
    await open('profile-sessions', { sessions: rows, user });
    assert.ok([...document.querySelectorAll('thead th')].some((th) => th.textContent.trim() === 'Actions'), 'the column is named for screen readers');
    for (const row of rows) {
      const arrow = document.querySelector(`a[aria-label="Open ${row.title} in Sessions"]`);
      assert.ok(arrow, `${user.id}: an arrow for ${row.title}`);
      assert.equal(arrow.getAttribute('href'), `/sessions?student_id=stu-1&session=${row.id}`);
      assert.ok(profileRow(row.title).lastElementChild.contains(arrow));
    }
    assert.ok(![...document.querySelectorAll('a, button')].some((el) => el.textContent.trim() === 'Start Session'), user.id);
    await cleanup(); cleanup = null;
  }
});

test('Profile Sessions: what each row offers -- by its state, the clock, and whether the viewer is its tutor or staff', async () => {
  const expectFor = {
    staff: { Soon: ['Starts in 10 min'], Window: ['Join Meet'], Live: ['Join Meet'] },
    tutor: { Soon: ['Starts in 10 min'], Window: ['Start in Sessions'], Live: ['Continue Session'] },
    other: {},
  };
  for (const [user, who] of [[MENTOR, 'staff'], [ADMIN, 'staff'], [TUTOR, 'tutor'], [OTHER_TUTOR, 'other']]) {
    await open('profile-sessions', { sessions: PROFILE_ROWS(), user });
    for (const { title } of PROFILE_ROWS()) {
      assert.deepEqual(offers(title), expectFor[who][title] || [], `${user.id} ${title}`);
    }
    if (who === 'staff') {
      for (const title of ['Window', 'Live']) {
        const join = profileRow(title).querySelector('a[aria-label^="Join Meet"]');
        assert.equal(join.getAttribute('href'), MEET);
        assert.equal(join.getAttribute('target'), '_blank');
      }
    }
    if (who === 'tutor') {
      // Both lead to the class's own row on the Sessions page, where Start, Join Meet and Complete Session are.
      assert.equal(profileRow('Window').querySelector('a[aria-label="Start in Sessions: Window"]').getAttribute('href'), '/sessions?student_id=stu-1&session=p-window');
      assert.equal(profileRow('Live').querySelector('a[aria-label="Continue Session: Live"]').getAttribute('href'), '/sessions?student_id=stu-1&session=p-live');
      assert.ok(!text().includes('Join Meet'), text());
    }
    await cleanup(); cleanup = null;
  }
  // Staff without a room to join are told why, as everywhere else.
  await open('profile-sessions', {
    sessions: [
      session({ id: 'p-a', title: 'No link', startIn: 3 * MIN, tutor_meet_link: null }),
      session({ id: 'p-b', title: 'No tutor', startIn: 3 * MIN, tutor: null, tutor_profile: null, tutor_meet_link: null }),
    ],
    user: MENTOR,
  });
  assert.deepEqual(offers('No link'), ["Tutor's Meet link not set"]);
  assert.deepEqual(offers('No tutor'), ['No tutor assigned']);
  assert.equal(document.querySelectorAll('a[aria-label^="Join Meet"]').length, 0);
});

test('Profile Sessions: the countdown moves with the clock, and Join Meet appears as the 5-minute window opens', async () => {
  const ticks = [];
  const realSetInterval = globalThis.setInterval;
  const realNow = Date.now;
  globalThis.setInterval = (fn, delay, ...rest) => {
    if (delay === 15000) ticks.push(fn);
    return realSetInterval(fn, delay, ...rest);
  };
  try {
    await open('profile-sessions', { sessions: [session({ id: 'p-edge', title: 'Edge', startIn: 5 * MIN + 30 * 1000 })], user: MENTOR });
    assert.deepEqual(offers('Edge'), ['Starts in 6 min']);
    assert.ok(ticks.length > 0, 'the tab keeps a clock');
    Date.now = () => realNow() + MIN;
    await act(async () => ticks.forEach((tick) => tick()));
    await settle();
    assert.deepEqual(offers('Edge'), ['Join Meet']);
  } finally {
    globalThis.setInterval = realSetInterval;
    Date.now = realNow;
  }
});

test("Profile Sessions: the arrow opens the Sessions page on that class's own tab, its row in view and highlighted", async () => {
  const rows = [
    session({ id: 'p-soon', title: 'Soon', startIn: 10 * MIN }),
    started(-10 * MIN, { id: 'p-done', title: 'Done early', completed_at: at(-MIN), completed_by_profile: TUTOR_PROFILE }),
  ];
  sessionsApi(rows);
  await open('profile-sessions', { sessions: rows, user: MENTOR });
  await click(document.querySelector('a[aria-label="Open Done early in Sessions"]'));
  // For the mentor it awaits attendance: Needs Action, not Upcoming.
  assert.deepEqual([...document.querySelectorAll('tbody tr')].map((tr) => tr.dataset.sessionId), ['p-done']);
  assert.equal(document.querySelector('tr[data-session-id="p-done"]').dataset.highlighted, 'true');
});

test('Sessions page: ?session= opens the tab its class is filed under for the viewer, outranks ?tab=, scrolls to it and highlights it', async () => {
  const awaiting = started(-10 * MIN, { id: 's-awaiting', title: 'Awaiting', completed_at: at(-MIN), completed_by_profile: TUTOR_PROFILE });
  const rows = [...CASES.map(([, row], i) => ({ ...row, id: `s-${i}`, title: `Class ${i}` })), awaiting];
  const GROUPS = {
    upcoming: ['s-0', 's-1', 's-2'],
    needs_action: ['s-3', 's-4', 's-5', 's-6'],
    completed: ['s-7'],
    not_conducted: ['s-8'],
    cancelled: ['s-9'],
  };
  const scrolled = [];
  const realScroll = window.HTMLElement.prototype.scrollIntoView;
  window.HTMLElement.prototype.scrollIntoView = function record() { scrolled.push(this.dataset?.sessionId); };
  try {
    for (const [user, focus, tabId, extra = ''] of [
      [MENTOR, 's-0', 'upcoming'],              // upcoming
      [MENTOR, 's-2', 'upcoming'],              // in progress
      [MENTOR, 's-3', 'needs_action'],          // awaiting completion
      [MENTOR, 's-4', 'needs_action'],          // attended, not completed
      [MENTOR, 's-5', 'needs_action'],          // not started
      [MENTOR, 's-7', 'completed'],             // completed and attended
      [MENTOR, 's-8', 'not_conducted'],
      [MENTOR, 's-9', 'cancelled'],
      [MENTOR, 's-awaiting', 'needs_action'],   // completed, awaiting the mentor's attendance
      [ADMIN, 's-awaiting', 'needs_action'],
      [TUTOR, 's-awaiting', 'completed'],       // done, for its tutor
      [MENTOR, 's-7', 'completed', '&tab=cancelled'],
    ]) {
      sessionsApi(rows);
      scrolled.length = 0;
      await open('sessions', { user, path: `/sessions?student_id=stu-1${extra}&session=${focus}` });
      const awaitingTab = user === TUTOR ? 'completed' : 'needs_action';
      const expected = [...GROUPS[tabId], ...(awaitingTab === tabId ? ['s-awaiting'] : [])].sort();
      assert.deepEqual([...document.querySelectorAll('tbody tr')].map((tr) => tr.dataset.sessionId).sort(), expected, `${user.id} ${focus}${extra}`);
      assert.equal(document.querySelector(`tr[data-session-id="${focus}"]`).dataset.highlighted, 'true', focus);
      assert.equal(document.querySelectorAll('tr[data-highlighted]').length, 1);
      assert.deepEqual(scrolled, [focus]);
      assert.ok(!text().includes('could not be found'));
      await cleanup(); cleanup = null;
    }
  } finally {
    window.HTMLElement.prototype.scrollIntoView = realScroll;
  }
});

test('Sessions page: an unknown ?session= says so and shows the list as usual; the student name leads back to the profile', async () => {
  const students = { 'GET /api/students/': [{ id: 'stu-1', full_name: 'Riya' }] };
  // The Mentor role views its students' profiles (accounts.view_mentored_students).
  const mentor = { ...MENTOR, permissions: [...MENTOR.permissions, 'accounts.view_mentored_students'] };
  sessionsApi([session({ id: 's-up', title: 'Up', startIn: HOUR })], students);
  await open('sessions', { user: mentor, path: '/sessions?student_id=stu-1&session=s-gone' });
  assert.match(text(), /The session you opened could not be found in your list, so the full list is shown instead\./);
  assert.deepEqual([...document.querySelectorAll('tbody tr')].map((tr) => tr.dataset.sessionId), ['s-up']);
  assert.equal(document.querySelectorAll('tr[data-highlighted]').length, 0);
  const back = [...document.querySelectorAll('a')].find((a) => a.textContent.trim() === 'Riya');
  assert.ok(back, 'the student name is a link');
  assert.equal(back.getAttribute('href'), '/students/stu-1?tab=sessions');
  await cleanup(); cleanup = null;
  // Without ?session= there is nothing to say; and whoever may not open student profiles gets the name as text.
  sessionsApi([session({ id: 's-up', title: 'Up', startIn: HOUR })], students);
  await open('sessions', { user: MENTOR, path: '/sessions?student_id=stu-1' });
  assert.ok(!text().includes('could not be found'));
  assert.equal(document.querySelectorAll('tr[data-highlighted]').length, 0);
  assert.ok(text().includes('Sessions for Riya'));
  assert.ok(![...document.querySelectorAll('a')].some((a) => a.textContent.trim() === 'Riya'));
});

test('Sessions page: Back to Student Profile shows only on a student-filtered list, beside the name link, and leads to the profile Sessions tab', async () => {
  const backLink = () => [...document.querySelectorAll('a')].find((a) => a.textContent.trim() === 'Back to Student Profile');
  const students = { 'GET /api/students/': [{ id: 'stu-1', full_name: 'Riya' }] };
  const mentor = { ...MENTOR, permissions: [...MENTOR.permissions, 'accounts.view_mentored_students'] };
  const rows = [session({ id: 'b-up', title: 'Up', startIn: HOUR })];
  // From the profile's arrow: the focused row is still highlighted, and the link sits beside the banner's name link.
  sessionsApi(rows, students);
  await open('profile-sessions', { sessions: rows, user: mentor });
  assert.equal(backLink(), undefined, 'not on the profile itself');
  await click(document.querySelector('a[aria-label="Open Up in Sessions"]'));
  assert.equal(document.querySelector('tr[data-session-id="b-up"]').dataset.highlighted, 'true');
  assert.equal(backLink()?.getAttribute('href'), '/students/stu-1?tab=sessions');
  assert.equal([...document.querySelectorAll('a')].find((a) => a.textContent.trim() === 'Riya')?.getAttribute('href'), '/students/stu-1?tab=sessions');
  await click(backLink());
  assert.ok(document.querySelector('a[aria-label="Open Up in Sessions"]'), 'back on the profile Sessions tab');
  assert.equal(backLink(), undefined);
  await cleanup(); cleanup = null;
  // The unfiltered list has no student to go back to.
  sessionsApi(rows, students);
  await open('sessions', { user: mentor, path: '/sessions' });
  assert.equal(backLink(), undefined);
  await cleanup(); cleanup = null;
  // Whoever may not open student profiles (no STUDENT_VIEW, as for the name link) gets no link to one.
  sessionsApi(rows, students);
  await open('sessions', { user: MENTOR, path: '/sessions?student_id=stu-1' });
  assert.equal(backLink(), undefined);
  assert.ok(text().includes('Sessions for Riya'));
});

test('Exams tab: Back to Student Profile too, to the profile Exams tab -- the Sessions tab keeps its own; only on a student-filtered list', async () => {
  const backLink = () => [...document.querySelectorAll('a')].find((a) => a.textContent.trim() === 'Back to Student Profile');
  const switcher = (label) => [...document.querySelectorAll('a')].find((a) => a.textContent.trim() === label);
  let router = null;
  const onRouter = (r) => { router = r; };
  const landed = () => {
    assert.ok(document.querySelector('[data-testid="profile-stand-in"]'), 'on the student profile');
    return `${router.state.location.pathname}${router.state.location.search}`;
  };
  const api = {
    'GET /api/students/': [{ id: 'stu-1', full_name: 'Riya' }],
    'GET /api/exams/': { exams: [] },
    'GET /api/additional-exams/': { additional_exams: [] },
  };
  const admin = { ...ADMIN, permissions: [...ADMIN.permissions, 'accounts.view_all_exams', 'accounts.view_all_students'] };
  // Sessions -> Exams through the switcher: each tab's link returns to its own profile tab, for the same student.
  sessionsApi([], api);
  await open('student-pages', { user: admin, path: '/sessions?student_id=stu-1', onRouter });
  assert.equal(backLink()?.getAttribute('href'), '/students/stu-1?tab=sessions');
  await click(switcher('Exams'));
  assert.ok(text().includes('Exams for Riya'), 'the Exams tab, filtered on the same student');
  assert.equal(backLink()?.getAttribute('href'), '/students/stu-1?tab=exams');
  await click(backLink());
  assert.equal(landed(), '/students/stu-1?tab=exams');
  await cleanup(); cleanup = null;
  // Exams -> Sessions, then back: the profile's Sessions tab.
  sessionsApi([], api);
  await open('student-pages', { user: admin, path: '/exams?student_id=stu-1', onRouter });
  await click(switcher('Sessions'));
  assert.ok(text().includes('Sessions for Riya'));
  await click(backLink());
  assert.equal(landed(), '/students/stu-1?tab=sessions');
  await cleanup(); cleanup = null;
  // No student filter: no link.
  sessionsApi([], api);
  await open('student-pages', { user: admin, path: '/exams' });
  assert.equal(backLink(), undefined);
  await cleanup(); cleanup = null;
  // Whoever may not open student profiles gets no link to one.
  sessionsApi([], api);
  await open('student-pages', { user: { ...ADMIN, permissions: [...ADMIN.permissions, 'accounts.view_all_exams'] }, path: '/exams?student_id=stu-1' });
  assert.ok(text().includes('Exams for Riya'));
  assert.equal(backLink(), undefined);
});

// The Sessions table's Meeting cell for the row `id`, and the links and buttons in it.
const meetingCell = (id) => {
  const column = [...document.querySelectorAll('thead th')].findIndex((th) => th.textContent.trim() === 'Meeting');
  assert.ok(column >= 0, 'a Meeting column');
  return document.querySelector(`tr[data-session-id="${id}"]`).children[column];
};
const cellOffers = (cell) => [...cell.querySelectorAll('a, button')].map((el) => el.textContent.trim());

test("Role rule: Start Session is its assigned tutor's alone; the mentor and administrators only ever join, in the same window", () => {
  const now = Date.now();
  const TEACHING_ADMIN = { ...ADMIN, id: 't-a' };  // an administrator who is also the class's assigned tutor
  // [its tutor, the mentor, an administrator, another tutor, an administrator teaching it]
  const all = (row, when = now) => [TUTOR, MENTOR, ADMIN, OTHER_TUTOR, TEACHING_ADMIN].map((user) => hub.sessionRoleAction(row, user, when));
  assert.deepEqual(all(session({ startIn: 10 * MIN })), ['not_open', 'not_open', 'not_open', null, 'not_open']);
  const edge = session({ startIn: 5 * MIN });
  const opens = new Date(edge.start_opens_at).getTime();
  assert.deepEqual(all(edge, opens - 1), ['not_open', 'not_open', 'not_open', null, 'not_open']);
  assert.deepEqual(all(edge, opens), ['start', 'join', 'join', null, 'start']);
  assert.deepEqual(all(session({ startIn: -10 * MIN })), ['start', 'join', 'join', null, 'start']);  // under way, nobody started it
  assert.deepEqual(all(started(-10 * MIN)), ['continue', 'join', 'join', null, 'continue']);
  for (const row of [
    started(-3 * HOUR),
    started(-10 * MIN, { completed_at: at(-MIN) }),
    started(-11 * HOUR, { status: 'attended', completed_at: at(-9 * HOUR) }),
    session({ startIn: 3 * MIN, status: 'cancelled' }),
    session({ startIn: -13 * HOUR, status: 'not_conducted', outcome_reason: 'STUDENT_NO_SHOW', outcome_kind: 'no_show' }),
    session({ startIn: -7 * HOUR }),
  ]) {
    assert.deepEqual(all(row), [null, null, null, null, null], JSON.stringify(row));
  }
});

test('Sessions page: Start Session only for its assigned tutor; the mentor and administrators get Join Meet in the same window, never Start', async () => {
  const rows = [
    session({ id: 'm-soon', title: 'Soon', startIn: 10 * MIN }),
    session({ id: 'm-window', title: 'Window', startIn: 3 * MIN }),
    started(-10 * MIN, { id: 'm-live', title: 'Live' }),
  ];
  const expected = {
    tutor: { 'm-soon': [], 'm-window': ['Start Session'], 'm-live': ['Join Meet', 'Complete Session'] },
    staff: { 'm-soon': [], 'm-window': ['Join Meet'], 'm-live': ['Join Meet'] },
    other: { 'm-soon': [], 'm-window': [], 'm-live': [] },
  };
  for (const [user, who] of [[TUTOR, 'tutor'], [MENTOR, 'staff'], [ADMIN, 'staff'], [OTHER_TUTOR, 'other']]) {
    sessionsApi(rows);
    await open('sessions', { user, path: '/sessions?tab=upcoming' });
    for (const row of rows) {
      assert.deepEqual(cellOffers(meetingCell(row.id)), expected[who][row.id], `${user.id} ${row.title}`);
    }
    const soon = meetingCell('m-soon').textContent.trim();
    if (who === 'tutor') assert.match(soon, /^Start opens \d/);
    else if (who === 'staff') assert.match(soon, /^Join opens \d/);
    else assert.equal(soon, '—');
    if (who === 'staff') {
      for (const id of ['m-window', 'm-live']) {
        const join = meetingCell(id).querySelector('a');
        assert.equal(join.getAttribute('href'), MEET);
        assert.equal(join.getAttribute('target'), '_blank');
      }
    }
    assert.equal(buttons('Start Session').length, who === 'tutor' ? 1 : 0, user.id);
    await cleanup(); cleanup = null;
  }
});

test('Sessions page: completed, attended, cancelled and not-conducted classes offer nobody Start Session or Join Meet', async () => {
  const rows = [
    started(-10 * MIN, { id: 'x-done', title: 'Done early', completed_at: at(-MIN), completed_by_profile: TUTOR_PROFILE }),
    started(-11 * HOUR, { id: 'x-attended', title: 'Taught', status: 'attended', completed_at: at(-9 * HOUR) }),
    session({ id: 'x-cancelled', title: 'Called off', startIn: 3 * MIN, status: 'cancelled' }),  // in what was its window
    session({ id: 'x-nc', title: 'Not held', startIn: -13 * HOUR, status: 'not_conducted', outcome_reason: 'TUTOR_ABSENT', outcome_kind: 'not_conducted' }),
  ];
  for (const user of [TUTOR, MENTOR, ADMIN]) {
    for (const tab of ['needs_action', 'completed', 'not_conducted', 'cancelled']) {
      sessionsApi(rows);
      await open('sessions', { user, path: `/sessions?tab=${tab}` });
      assert.equal(buttons('Start Session').length, 0, `${user.id} ${tab}`);
      assert.ok(![...document.querySelectorAll('a')].some((a) => a.textContent.trim() === 'Join Meet'), `${user.id} ${tab}`);
      if (tab === 'cancelled') assert.equal(meetingCell('x-cancelled').textContent.trim(), '—');
      await cleanup(); cleanup = null;
    }
  }
});

test('Profile → Sessions page: a class offers each role the same step on both pages', async () => {
  const rows = [session({ id: 'c-window', title: 'Window', startIn: 3 * MIN }), started(-10 * MIN, { id: 'c-live', title: 'Live' })];
  // Its tutor: Start in Sessions leads to its row, where Start Session is; Continue Session to Join Meet + Complete Session.
  sessionsApi(rows);
  await open('profile-sessions', { sessions: rows, user: TUTOR });
  await click(document.querySelector('a[aria-label="Start in Sessions: Window"]'));
  assert.equal(document.querySelector('tr[data-session-id="c-window"]').dataset.highlighted, 'true');
  assert.deepEqual(cellOffers(meetingCell('c-window')), ['Start Session']);
  assert.deepEqual(cellOffers(meetingCell('c-live')), ['Join Meet', 'Complete Session']);
  await cleanup(); cleanup = null;
  // The mentor and an administrator: Join Meet on the profile, Join Meet on the Sessions page -- never Start Session.
  for (const user of [MENTOR, ADMIN]) {
    sessionsApi(rows);
    await open('profile-sessions', { sessions: rows, user });
    assert.deepEqual(offers('Window'), ['Join Meet']);
    assert.deepEqual(offers('Live'), ['Join Meet']);
    await click(document.querySelector('a[aria-label="Open Window in Sessions"]'));
    assert.equal(document.querySelector('tr[data-session-id="c-window"]').dataset.highlighted, 'true');
    assert.deepEqual(cellOffers(meetingCell('c-window')), ['Join Meet']);
    assert.deepEqual(cellOffers(meetingCell('c-live')), ['Join Meet']);
    assert.equal(buttons('Start Session').length, 0, user.id);
    await cleanup(); cleanup = null;
  }
});

test('Mark Attended saves the attendance first, then uploads its files; a failed file leaves the attendance saved', async () => {
  const row = started(-10 * 60 * 1000, { completed_at: at(-60 * 1000), completed_by_profile: TUTOR_PROFILE });
  const order = [];
  serve({ 'GET /api/students/': [], 'GET /api/sessions/': { sessions: [row] } });
  const fallback = globalThis.__sessionsApi.handler;
  globalThis.__sessionsApi.handler = async (entry) => {
    if (entry.method === 'PUT' && entry.url === '/api/sessions/') { order.push(`PUT ${entry.data.status}`); return { data: { success: true } }; }
    if (entry.method === 'POST' && entry.url === `/api/sessions/${row.id}/files/recording/`) {
      order.push('POST recording');
      throw Object.assign(new Error('HTTP 500'), { response: { status: 500, data: { error: 'Storage is unavailable' } } });
    }
    return fallback(entry);
  };
  await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
  const [attend] = (await rowActions()).filter((item) => item.label === 'Mark Attended');
  await click(attend.el);
  // The recording as an upload.
  await click([...document.querySelectorAll('[role="tab"]')].find((el) => el.textContent.trim() === 'Upload File'));
  const file = new File(['%PDF-rec'], 'rec.pdf', { type: 'application/pdf' });
  const picker = document.querySelector('input[type="file"]');
  Object.defineProperty(picker, 'files', { configurable: true, value: [file] });
  await act(async () => picker.dispatchEvent(new window.Event('change', { bubbles: true })));
  await settle();
  await click(buttons('Mark Attended').find((el) => el.type === 'submit'));
  assert.deepEqual(order, ['PUT ATTENDED', 'POST recording']);
  assert.ok(text().includes('Marked attended, but this file could not be uploaded: Recording (Storage is unavailable). Add it from Edit Resource Links.'), text());
  assert.equal(buttons('Close').length >= 1, true);
  assert.equal(buttons('Mark Attended').filter((el) => el.type === 'submit').length, 0, 'the attendance is not offered again');
});

test('Record Outcome: a reason from the list, Other only with its note, posted as chosen', async () => {
  const row = session({ startIn: -7 * HOUR });
  sessionsApi([row], { [`POST /api/sessions/${row.id}/outcome/`]: { success: true, session: { ...row, status: 'not_conducted' } } });
  await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
  const item = (await rowActions()).find((entry) => entry.label === 'Record Outcome');
  await click(item.el);
  const confirm = () => buttons('Record outcome').at(-1);
  assert.ok(confirm().disabled, 'nothing chosen yet');
  await click(document.querySelector('input[value="OTHER"]'));
  assert.ok(confirm().disabled, 'Other needs its note');
  await type(document.querySelector('#session-outcome-note'), 'Power cut at the student’s home');
  assert.ok(!confirm().disabled);
  await click(confirm());
  assert.deepEqual(calls('POST', `/api/sessions/${row.id}/outcome/`).map((c) => c.data), [{ reason: 'OTHER', note: 'Power cut at the student’s home' }]);
});

test('Staff: no late-notes review -- an ended, started class without its notes offers Record Outcome', async () => {
  const row = started(-50 * HOUR, { notes_link: null });
  sessionsApi([row]);
  await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
  const labels = (await rowActions()).map((entry) => entry.label);
  assert.ok(labels.includes('Record Outcome') && !labels.includes('Review Late Notes'), labels.join(', '));
  assert.ok(!text().includes('Late notes awaiting approval'), text());
});

test('Correct Outcome: administrators only, always saying why; removing it is a revocation', async () => {
  const row = session({
    startIn: -13 * HOUR, status: 'not_conducted', outcome_reason: 'STUDENT_NO_SHOW', outcome_kind: 'no_show',
    outcome_recorded_at: at(-HOUR), outcome_recorded_by_profile: { id: 'm-1', full_name: 'Mentor One' }, consumes_credit: true,
  });
  sessionsApi([row]);
  await open('sessions', { user: MENTOR, path: '/sessions?tab=not_conducted' });
  let labels = (await rowActions()).map((entry) => entry.label);
  assert.ok(!labels.includes('Correct Outcome') && !labels.includes('Edit Resource Links'), labels.join(', '));
  await cleanup(); cleanup = null;

  sessionsApi([row], { [`POST /api/sessions/${row.id}/outcome/revoke/`]: { success: true, session: { ...row, status: 'scheduled' } } });
  await open('sessions', { user: ADMIN, path: '/sessions?tab=not_conducted' });
  labels = (await rowActions()).map((entry) => entry.label);
  assert.ok(labels.includes('Correct Outcome'), labels.join(', '));
  await click(buttons('Correct Outcome')[0]);
  await click([...document.querySelectorAll('input[name="session-outcome-correction"]')][1]);
  const confirm = () => buttons('Remove outcome').at(-1);
  assert.ok(confirm().disabled, 'a correction always says why');
  await type(document.querySelector('#session-outcome-correction-note'), 'Recorded against the wrong class');
  await click(confirm());
  assert.deepEqual(calls('POST', `/api/sessions/${row.id}/outcome/revoke/`).map((c) => c.data), [{ correction_note: 'Recorded against the wrong class' }]);
});

test('Learn: Upcoming and Past, each class labelled for the student', async () => {
  const rows = [
    session({ id: 'l-0', title: 'Next', startIn: 24 * HOUR }),
    started(-3 * HOUR, { id: 'l-1', title: 'Started' }),
    started(-5 * HOUR, { id: 'l-6', title: 'Done early', completed_at: at(-4.5 * HOUR) }),
    session({ id: 'l-2', title: 'Unstarted', startIn: -7 * HOUR }),
    session({ id: 'l-3', title: 'Missed one', startIn: -13 * HOUR, status: 'not_conducted', outcome_kind: 'no_show' }),
    session({ id: 'l-4', title: 'Not held one', startIn: -15 * HOUR, status: 'not_conducted', outcome_kind: 'not_conducted' }),
    session({ id: 'l-5', title: 'Called off', startIn: 30 * HOUR, status: 'cancelled' }),
  ];
  serve({});
  await open('learn-sessions', { sessions: rows });
  assert.ok(text().includes('Next') && !text().includes('Unstarted'), text());
  await tab('Past');
  for (const words of ['Awaiting update', 'Completed', 'Missed', 'Not held']) assert.ok(text().includes(words), words);
  assert.ok(!text().includes('Called off'));
});

// ------------------------------------------------- New Session: plan details
// "View plan details" shows the student's own tuition plan PDF (GET /api/sales/students/<id>/plan/pdf/) over the
// drawer -- never a Drive folder -- and an empty state when no quoted plan is in their quota.
const STUDENTS = [
  { id: 'stu-1', full_name: 'Riya', student_code: 'EDP1', total_class_quota: 10, tutor_profile: TUTOR_PROFILE, timezone: 'Asia/Kolkata' },
  { id: 'stu-2', full_name: 'Arjun', student_code: 'EDP2', total_class_quota: 10, tutor_profile: TUTOR_PROFILE, timezone: 'Asia/Dubai' },
];
const planUrl = (id) => `/api/sales/students/${id}/plan/pdf/`;
const refused = (status, body) => Object.assign(new Error(`HTTP ${status}`), { response: { status, data: body } });
// Each student's answer: the text of their PDF, or a refusal to throw.
const servePlans = (plans) => {
  serve({ 'GET /api/students/': STUDENTS, 'GET /api/sessions/': { sessions: [] } });
  const fallback = globalThis.__sessionsApi.handler;
  globalThis.__sessionsApi.handler = async (entry) => {
    const id = entry.method === 'GET' && Object.keys(plans).find((key) => entry.url === planUrl(key));
    if (!id) return fallback(entry);
    if (plans[id] instanceof Error) throw plans[id];
    return { data: new Blob([plans[id]], { type: 'application/pdf' }) };
  };
};
// The PDFs the preview was given, in memory as the page holds them.
async function previewingPdfs(run) {
  const shown = [];
  const { createObjectURL, revokeObjectURL } = URL;
  URL.createObjectURL = (blob) => { shown.push(blob); return `blob:plan/${shown.length}`; };
  URL.revokeObjectURL = () => {};
  try { await run(shown); } finally { Object.assign(URL, { createObjectURL, revokeObjectURL }); }
}
const dialogs = () => [...document.querySelectorAll('[role="dialog"]')];
const dialogTitled = (title) => dialogs().find((el) => el.querySelector('h2')?.textContent.trim() === title);
const openDrawer = async (user, studentId) => {
  await open('sessions', { user, path: `/sessions?student_id=${studentId}` });
  await click(buttons('New Session')[0]);
  assert.ok(dialogTitled('New Session'), 'the New Session drawer opens');
};

test('New Session: View plan details opens the student’s own plan PDF over the drawer, which keeps what was entered', async () => {
  await previewingPdfs(async (shown) => {
    servePlans({ 'stu-1': '%PDF-riya', 'stu-2': '%PDF-arjun' });
    await openDrawer(MENTOR, 'stu-1');
    const drawer = dialogTitled('New Session');
    assert.equal(drawer.querySelector('a[href*="drive.google"]'), null, 'no Drive link');
    assert.ok(!text().includes('in Drive'));
    await type(document.getElementById('session-title'), 'Fractions revision');
    await click(buttons('View plan details')[0]);
    assert.deepEqual(calls('GET', planUrl('stu-1')).map((entry) => entry.params), [{ disposition: 'inline' }]);
    assert.equal(calls('GET', planUrl('stu-2')).length, 0);
    const preview = dialogTitled('PDF preview');
    assert.ok(preview, 'the PDF opens in the preview dialog');
    assert.equal(preview.querySelector('iframe').getAttribute('src'), 'blob:plan/1');
    assert.equal(await shown[0].text(), '%PDF-riya');
    await click([...preview.querySelectorAll('button')].find((el) => el.textContent.trim() === 'Close'));
    assert.equal(dialogTitled('PDF preview'), undefined, 'the preview closes');
    assert.ok(dialogTitled('New Session'), 'the drawer stays open');
    assert.equal(document.getElementById('session-title').value, 'Fractions revision', 'what was entered is kept');
  });
});

test('New Session: each student opens their own plan PDF', async () => {
  await previewingPdfs(async (shown) => {
    servePlans({ 'stu-1': '%PDF-riya', 'stu-2': '%PDF-arjun' });
    await openDrawer(ADMIN, 'stu-2');
    await click(buttons('View plan details')[0]);
    assert.equal(calls('GET', planUrl('stu-1')).length, 0);
    assert.equal(calls('GET', planUrl('stu-2')).length, 1);
    assert.equal(await shown[0].text(), '%PDF-arjun');
  });
});

test('New Session: a student with no quoted plan gets an empty state, never another document', async () => {
  await previewingPdfs(async (shown) => {
    servePlans({ 'stu-1': refused(404, { error: 'NO_PLAN_PDF', message: 'This student has no tuition plan PDF.' }) });
    await openDrawer(MENTOR, 'stu-1');
    await type(document.getElementById('session-title'), 'Kept title');
    await click(buttons('View plan details')[0]);
    const empty = dialogTitled('Plan details');
    assert.ok(empty, 'an empty state opens');
    assert.match(empty.textContent, /No plan PDF for this student/);
    assert.equal(document.querySelector('iframe'), null, 'no document is shown');
    assert.equal(shown.length, 0);
    assert.equal(dialogTitled('PDF preview'), undefined);
    await click([...empty.querySelectorAll('button')].find((el) => el.textContent.trim() === 'Close'));
    assert.equal(dialogTitled('Plan details'), undefined);
    assert.ok(dialogTitled('New Session'));
    assert.equal(document.getElementById('session-title').value, 'Kept title');
  });
});

test('New Session: a plan PDF that cannot be fetched says why, and offers Try again only when it can help', async () => {
  await previewingPdfs(async () => {
    servePlans({ 'stu-1': refused(404, { error: 'NOT_FOUND', message: 'No such student among yours.' }) });
    await openDrawer(MENTOR, 'stu-1');
    await click(buttons('View plan details')[0]);
    let problem = dialogTitled('Plan details');
    assert.match(problem.textContent, /This student is not among yours\./);
    assert.ok(!problem.textContent.includes('No plan PDF'));
    assert.equal(buttons('Try again').length, 0);
    await click([...problem.querySelectorAll('button')].find((el) => el.textContent.trim() === 'Close'));
    // A connection that failed can be tried again.
    globalThis.__sessionsApi.handler = async () => { throw new Error('Network Error'); };
    await click(buttons('View plan details')[0]);
    problem = dialogTitled('Plan details');
    assert.match(problem.textContent, /Could not reach the server/);
    assert.equal(buttons('Try again').length, 1);
  });
});

// ------------------------------------------- Only a time still to come (START_IN_PAST)
// New Session, Reschedule and the make-up class offer only a start strictly later than now, judged in the student's
// zone -- never the device's (lib/future-slots). The clock is held at Tue 8 Dec 2026, 4:09 AM IST (10:39 PM UTC on
// 7 Dec; 2:39 AM in Dubai; 5:39 PM on 7 Dec in New York).
const FIXED_NOW = Date.parse('2026-12-07T22:39:00Z');
let fixedNow = FIXED_NOW;  // moved on by a test to let a picked time pass
async function atFixedClock(run, deviceZone) {
  const RealDate = globalThis.Date;
  class FixedDate extends RealDate {
    constructor(...args) { super(...(args.length ? args : [fixedNow])); }
    static now() { return fixedNow; }
  }
  const zoneBefore = process.env.TZ;
  fixedNow = FIXED_NOW;
  globalThis.Date = FixedDate;
  if (deviceZone) process.env.TZ = deviceZone;
  try { await run(); } finally {
    globalThis.Date = RealDate;
    if (deviceZone) { if (zoneBefore === undefined) delete process.env.TZ; else process.env.TZ = zoneBefore; }
  }
}
const SCHEDULING_STUDENTS = [
  ...STUDENTS,
  { id: 'stu-ny', full_name: 'Maya', student_code: 'EDP3', total_class_quota: 10, tutor_profile: TUTOR_PROFILE, timezone: 'America/New_York' },
];
const dayButton = (day) => document.querySelector(`[data-day="${day}"]`);
const dayIsOff = (day) => { const el = dayButton(day); assert.ok(el, `day ${day} is shown`); return el.disabled || el.getAttribute('aria-disabled') === 'true'; };
const openCalendar = async (scope = document) => click(scope.querySelector('button[aria-haspopup="dialog"]'));
// A Radix select's options as offered: [{ value, disabled }]. Opens it, reads them, and leaves it open.
const selectOptions = async (label) => {
  await click(document.querySelector(`[role="combobox"][aria-label="${label}"]`));
  return [...document.querySelectorAll('[role="option"]')].map((el) => ({ value: el.textContent.trim(), disabled: el.getAttribute('aria-disabled') === 'true' || el.hasAttribute('data-disabled'), el }));
};
const closeSelect = async () => {
  const content = document.querySelector('[role="listbox"]');
  if (content) await act(async () => content.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  await settle();
};
const pick = async (label, value) => {
  const option = (await selectOptions(label)).find((o) => o.value === value);
  assert.ok(option && !option.disabled, `${label} ${value} can be picked`);
  await click(option.el);
};
const offDays = (days) => days.filter(dayIsOff);
// The day the open calendar marks as today (react-day-picker's data-today).
const markedToday = () => document.querySelector('[data-today] button[data-day]')?.dataset.day ?? null;
const atSlot = (date, hour, minute, meridiem) => ({ date, hour, minute, meridiem });

test('Future-only slots: a start strictly later than now, in the student\'s zone (the backend\'s table)', () => {
  const now = FIXED_NOW;
  const IST = 'Asia/Kolkata';
  const cases = [
    [atSlot(new Date(2026, 11, 7), '5', '00', 'PM'), true],
    [atSlot(new Date(2026, 11, 8), '3', '00', 'AM'), true],
    [atSlot(new Date(2026, 11, 8), '4', '00', 'AM'), true],
    [atSlot(new Date(2026, 11, 8), '4', '09', 'AM'), true],  // exactly now
    [atSlot(new Date(2026, 11, 8), '4', '10', 'AM'), false],
    [atSlot(new Date(2026, 11, 8), '5', '00', 'AM'), false],
    [atSlot(new Date(2026, 11, 9), '10', '00', 'AM'), false],
  ];
  for (const [slot, passed] of cases) assert.equal(slots.slotHasPassed(slot, IST, now), passed, JSON.stringify(slot));
  assert.equal(slots.slotHasPassed(atSlot(new Date(2026, 11, 8), '4', '', 'AM'), IST, now), false, 'an incomplete slot is not judged');

  // Today in each student's zone, never the device's.
  assert.equal(slots.todayIn(IST, now), '2026-12-08');
  assert.equal(slots.todayIn('America/New_York', now), '2026-12-07');
  assert.equal(slots.calendarDayOf(slots.futureCalendarRange(IST, now).first), '2026-12-08');
  assert.equal(slots.calendarDayOf(slots.futureCalendarRange('America/New_York', now).first), '2026-12-07');
  assert.equal(slots.calendarDayOf(slots.futureCalendarRange(IST, now).last), '2028-12-31', 'later years stay reachable');

  const HOURS = Array.from({ length: 12 }, (_, i) => ({ value: String(i + 1), label: String(i + 1) }));
  const MINUTES = Array.from({ length: 12 }, (_, i) => ({ value: String(i * 5).padStart(2, '0') }));
  const off = (list) => list.filter((o) => o.disabled).map((o) => o.value);
  // Today in India, morning: 12-3 AM gone; at 4 AM only :10 on.
  let offer = slots.futureSlotOptions(atSlot(new Date(2026, 11, 8), '4', '', 'AM'), IST, now, { hours: HOURS, minutes: MINUTES });
  assert.deepEqual(off(offer.hours), ['1', '2', '3', '12']);
  assert.deepEqual(off(offer.minutes), ['00', '05']);
  assert.equal(offer.amDisabled, false);
  assert.equal(offer.pmDisabled, false);
  // Tomorrow: nothing gone. Yesterday: everything.
  offer = slots.futureSlotOptions(atSlot(new Date(2026, 11, 9), '4', '', 'AM'), IST, now, { hours: HOURS, minutes: MINUTES });
  assert.deepEqual([off(offer.hours), off(offer.minutes), offer.amDisabled, offer.pmDisabled], [[], [], false, false]);
  offer = slots.futureSlotOptions(atSlot(new Date(2026, 11, 7), '', '', ''), IST, now, { hours: HOURS, minutes: MINUTES });
  assert.equal(off(offer.hours).length, 12);
  assert.deepEqual([offer.amDisabled, offer.pmDisabled], [true, true]);
  // New York, 5:39 PM on 7 Dec: the morning and 12-4 PM are gone; at 5 PM only :40 on.
  offer = slots.futureSlotOptions(atSlot(new Date(2026, 11, 7), '5', '', 'PM'), 'America/New_York', now, { hours: HOURS, minutes: MINUTES });
  assert.deepEqual(off(offer.hours), ['1', '2', '3', '4', '12']);
  assert.deepEqual(off(offer.minutes), ['00', '05', '10', '15', '20', '25', '30', '35']);
  assert.deepEqual([offer.amDisabled, offer.pmDisabled], [true, false]);

  // keepFuture: whatever order the parts were picked in, the part that would leave a past time selected is cleared.
  const keep = (slot, zone = IST, minutes) => slots.keepFuture(slot, zone, now, minutes);
  const parts = (slot) => [slot.date ? slots.calendarDayOf(slot.date) : '', slot.hour, slot.minute, slot.meridiem];
  const today = new Date(2026, 11, 8);
  assert.deepEqual(parts(keep(atSlot(today, '3', '00', 'AM'))), ['2026-12-08', '', '', 'AM'], '3 AM today: the hour and minute go');
  assert.deepEqual(parts(keep(atSlot(today, '4', '05', 'AM'))), ['2026-12-08', '4', '', 'AM'], '4:05 AM: the minute goes, 4 AM keeps :10 on');
  assert.deepEqual(parts(keep(atSlot(today, '4', '10', 'AM'))), ['2026-12-08', '4', '10', 'AM'], '4:10 AM is still to come');
  assert.deepEqual(parts(keep(atSlot(today, '4', '05', ''))), ['2026-12-08', '4', '05', ''], 'no half yet: 4:05 PM is still to come');
  const minutesWithNine = [...MINUTES, { value: '09' }].sort((a, b) => a.value.localeCompare(b.value));
  assert.deepEqual(parts(keep(atSlot(today, '4', '09', 'AM'), IST, minutesWithNine)), ['2026-12-08', '4', '', 'AM'], 'the exact current minute goes');
  assert.deepEqual(parts(keep(atSlot(new Date(2026, 11, 7), '3', '00', 'AM'))), ['', '3', '00', 'AM'], 'a day before today goes, the time stays');
  assert.deepEqual(parts(keep(atSlot(new Date(2026, 11, 9), '3', '00', 'AM'))), ['2026-12-09', '3', '00', 'AM'], 'tomorrow is kept as it is');
  // New York, 5:39 PM on 7 Dec: AM has gone altogether there; 5:30 PM loses its minute.
  assert.deepEqual(parts(keep(atSlot(new Date(2026, 11, 7), '9', '00', 'AM'), 'America/New_York')), ['2026-12-07', '9', '00', ''], 'AM goes; 9 PM is still to come');
  assert.deepEqual(parts(keep(atSlot(new Date(2026, 11, 7), '5', '30', 'PM'), 'America/New_York')), ['2026-12-07', '5', '', 'PM']);
  assert.match(slots.startInPastMessage('Class 2', new Date('2026-12-07T21:30:00Z'), IST),
    /^Class 2 cannot start in the past: 3:00 AM IST on Tue, 8 Dec 2026 has already passed\. Choose a date and time later than now\.$/);
});

test('New Session: days before today in the student\'s zone are disabled, later months stay reachable, and today\'s past times cannot be picked', async () => {
  await atFixedClock(async () => {
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] } });
    await openDrawer(MENTOR, 'stu-1');
    await openCalendar(dialogTitled('New Session'));
    assert.deepEqual(offDays(['12/1/2026', '12/7/2026', '12/8/2026', '12/9/2026', '12/31/2026']), ['12/1/2026', '12/7/2026']);
    const next = document.querySelector('button[aria-label="Go to the Next Month"]');
    assert.ok(next && !next.disabled && next.getAttribute('aria-disabled') !== 'true', 'January is reachable from December');
    await click(dayButton('12/8/2026'));
    // Today, before a half of the day is chosen: every hour still has a PM time to come.
    assert.deepEqual((await selectOptions('Hour')).filter((o) => o.disabled).map((o) => o.value), []);
    await closeSelect();
    // AM: 12-3 AM have gone.
    await click(buttons('AM')[0]);
    const hours = await selectOptions('Hour');
    assert.deepEqual(hours.filter((o) => o.disabled).map((o) => o.value), ['1', '2', '3', '12']);
    await click(hours.find((o) => o.value === '3').el);
    await closeSelect();
    assert.notEqual(document.querySelector('[role="combobox"][aria-label="Hour"]').textContent.trim(), '3', 'a gone hour is not taken');
    await pick('Hour', '4');
    // 4 AM: :00 and :05 have gone, :10 on is still to come.
    assert.deepEqual((await selectOptions('Minute')).filter((o) => o.disabled).map((o) => o.value), ['00', '05']);
    await closeSelect();
    await pick('Minute', '10');
    assert.equal(document.querySelector('[data-testid="slot-passed"]'), null, '4:10 AM is still to come');
    await type(document.getElementById('session-title'), 'Fractions');
    await click(buttons('Create Session')[0]);
    assert.deepEqual(calls('POST', '/api/sessions/').map((c) => c.data.items), [[{ local_date: '2026-12-08', local_time: '04:10', duration_hours: 1 }]]);
  });
});

test('New Session: whatever order the day, hour, minute and AM/PM are picked in, a past time is never left selected', async () => {
  await atFixedClock(async () => {
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] } });
    await openDrawer(MENTOR, 'stu-1');
    await type(document.getElementById('session-title'), 'Fractions');
    const shown = (label) => document.querySelector(`[role="combobox"][aria-label="${label}"]`).textContent.trim();
    // The time first (nothing is gone without a day), then today: 3:00 AM has passed, so its hour and minute go.
    await pick('Hour', '3');
    await pick('Minute', '00');
    await click(buttons('AM')[0]);
    await openCalendar(dialogTitled('New Session'));
    await click(dayButton('12/8/2026'));
    assert.deepEqual([shown('Hour'), shown('Minute')], ['HH', 'MM'], '3:00 AM is not kept once today is picked');
    assert.equal(document.querySelector('[data-testid="slot-passed"]'), null);
    // The minute before the hour: :05, then 4 (AM) -- 4:05 has gone, so the minute goes and 4 stays.
    await pick('Minute', '05');
    await pick('Hour', '4');
    assert.deepEqual([shown('Hour'), shown('Minute')], ['4', 'MM']);
    // PM first, then AM: 3:00 PM is still to come, 3:00 AM is not -- switching to AM clears it.
    await click(buttons('PM')[0]);
    await pick('Hour', '3');
    await pick('Minute', '00');
    assert.deepEqual([shown('Hour'), shown('Minute')], ['3', '00']);
    await click(buttons('AM')[0]);
    assert.deepEqual([shown('Hour'), shown('Minute')], ['HH', 'MM']);
    await click(buttons('Create Session')[0]);
    assert.match(text(), /Please complete date, hour, minute, and AM\/PM for this session\./);
    assert.equal(calls('POST', '/api/sessions/').length, 0, 'nothing is sent');
    // A time still to come, then the clock passes it while the sheet is open: Create refuses it.
    await pick('Hour', '4');
    await pick('Minute', '10');
    fixedNow = Date.parse('2026-12-07T22:45:00Z');  // 4:15 AM IST
    await click(buttons('Create Session')[0]);
    assert.match(text(), /This session cannot start in the past: 4:10 AM IST on Tue, 8 Dec 2026 has already passed\. Choose a date and time later than now\./);
    assert.equal(calls('POST', '/api/sessions/').length, 0, 'nothing is sent');
    await cleanup(); cleanup = null;
    fixedNow = FIXED_NOW;

    // A series: Class 2 (the day before) has passed -- nothing is sent for any class.
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] } });
    await openDrawer(MENTOR, 'stu-1');
    await type(document.getElementById('session-title'), 'Fractions');
    await click(document.getElementById('series-toggle'));
    await openCalendar(dialogTitled('New Session'));
    await click(dayButton('12/9/2026'));
    await pick('Hour', '10');
    await pick('Minute', '00');
    await click(buttons('AM')[0]);
    await click(buttons('Add Class 2')[0]);  // prefilled the day after, 10 Dec
    const dateButtons = () => [...dialogTitled('New Session').querySelectorAll('button[aria-haspopup="dialog"]')];
    await click(dateButtons()[1]);
    assert.ok(dayIsOff('12/7/2026'), 'the day before cannot be picked in a series either');
    await click(dayButton('12/8/2026'));
    // 10 AM on 8 Dec is still to come; make Class 2 3 AM, which has passed.
    const hours = () => [...document.querySelectorAll('[role="combobox"][aria-label="Hour"]')];
    await click(hours()[1]);
    const gone = [...document.querySelectorAll('[role="option"]')].find((el) => el.textContent.trim() === '3');
    assert.ok(gone.getAttribute('aria-disabled') === 'true' || gone.hasAttribute('data-disabled'), 'Class 2 cannot take 3 AM today');
    await click([...document.querySelectorAll('[role="option"]')].find((el) => el.textContent.trim() === '5'));
    assert.equal(document.querySelector('[data-testid="slot-passed"]'), null);
    await click(buttons('Create 2 Classes')[0]);
    assert.deepEqual(calls('POST', '/api/sessions/').map((c) => c.data.items.map((i) => `${i.local_date} ${i.local_time}`)), [['2026-12-09 10:00', '2026-12-08 05:00']]);
  });
});

test('New Session: "today" is the student\'s, whatever zone the device is in', async () => {
  // A device in Los Angeles (2:39 PM on 7 Dec): an Indian student's today is still 8 Dec.
  await atFixedClock(async () => {
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] } });
    await openDrawer(MENTOR, 'stu-1');
    await openCalendar(dialogTitled('New Session'));
    assert.deepEqual(offDays(['12/7/2026', '12/8/2026']), ['12/7/2026']);
    assert.equal(markedToday(), '12/8/2026', "the calendar marks the student's today, not the device's");
  }, 'America/Los_Angeles');
  await cleanup(); cleanup = null;
  // A New York student (5:39 PM on 7 Dec there): 7 Dec is still open -- in its evening only.
  await atFixedClock(async () => {
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] } });
    await openDrawer(MENTOR, 'stu-ny');
    await openCalendar(dialogTitled('New Session'));
    assert.deepEqual(offDays(['12/6/2026', '12/7/2026', '12/8/2026']), ['12/6/2026']);
    await click(dayButton('12/7/2026'));
    assert.equal(buttons('AM')[0].disabled, true, 'the New York morning has gone');
    assert.equal(buttons('PM')[0].disabled, false);
    await pick('Hour', '6');
    await pick('Minute', '00');
    await click(buttons('PM')[0]);
    await type(document.getElementById('session-title'), 'Fractions');
    await click(buttons('Create Session')[0]);
    assert.deepEqual(calls('POST', '/api/sessions/').map((c) => [c.data.timezone, c.data.items[0].local_date, c.data.items[0].local_time]),
      [['America/New_York', '2026-12-07', '18:00']]);
  });
  await cleanup(); cleanup = null;
  // Switching the zone to India after picking 6 PM on 7 Dec in New York: 7 Dec has gone there, so the day goes.
  await atFixedClock(async () => {
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] } });
    await openDrawer(MENTOR, 'stu-ny');
    await openCalendar(dialogTitled('New Session'));
    await click(dayButton('12/7/2026'));
    await click(buttons('PM')[0]);
    await pick('Hour', '6');
    await pick('Minute', '00');
    await click(document.querySelector('[role="combobox"][aria-label="Student timezone"]'));
    await click([...document.querySelectorAll('[role="option"]')].find((el) => el.textContent.trim() === 'India'));
    const drawer = dialogTitled('New Session');
    assert.match(drawer.querySelector('button[aria-haspopup="dialog"]').textContent, /Select date/, 'the day is cleared');
    assert.equal(document.querySelector('[role="combobox"][aria-label="Hour"]').textContent.trim(), '6', 'the time is kept for another day');
  });
});

test('Reschedule: an ended class opens without its past day (its time kept), past days and today\'s gone times cannot be picked, and it moves to a time still to come', async () => {
  await atFixedClock(async () => {
    const ended = session({ id: 's-ended', startIn: -24 * HOUR });  // 4:09 AM IST on 7 Dec
    const put = [];
    serve({
      'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [ended] },
      'PUT /api/sessions/': (entry) => { put.push(entry.data); return { success: true, session: ended }; },
    });
    await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
    await click((await rowActions()).find((item) => item.label === 'Reschedule').el);
    const dialog = dialogTitled('Reschedule Session');
    assert.ok(dialog, 'the Reschedule dialog opens');
    assert.match(dialog.querySelector('button[aria-haspopup="dialog"]').textContent, /Select date/, 'its past day is not selected');
    assert.equal(dialog.querySelector('[role="combobox"][aria-label="Hour"]').textContent.trim(), '4', 'its time is kept');
    assert.match(dialog.textContent, /Current schedule.*Mon, 7 Dec 2026/, 'the old time stays under Current schedule');
    assert.equal(dialog.querySelector('[data-testid="slot-passed"]'), null);
    await click(buttons('Reschedule').find((el) => dialog.contains(el)));
    assert.match(dialog.textContent, /Please complete date, hour, minute, and AM\/PM\./);
    assert.deepEqual(put, [], 'nothing is sent');
    await openCalendar(dialog);
    assert.deepEqual(offDays(['12/7/2026', '12/8/2026', '12/9/2026']), ['12/7/2026']);
    // Today: 4:09 AM -- its own (off-grid) minute -- is exactly now, so picking today clears the minute.
    await click(dayButton('12/8/2026'));
    assert.equal(dialog.querySelector('[role="combobox"][aria-label="Minute"]').textContent.trim(), 'MM', 'the exact current minute is not kept');
    const minutes = await selectOptions('Minute');
    assert.deepEqual(minutes.filter((o) => o.disabled).map((o) => o.value), ['00', '05', '09'], 'gone minutes, the current one included');
    await closeSelect();
    await openCalendar(dialog);
    await click(dayButton('12/9/2026'));
    await pick('Minute', '09');
    await click(buttons('Reschedule').find((el) => dialog.contains(el)));
    assert.deepEqual(put, [{ id: 's-ended', start_time: '2026-12-08T22:39:00.000Z', duration_hours: 1 }]);
  });
});

test('Make-up class: the same picker in the student\'s zone -- past days and today\'s gone times cannot be picked, whatever zone the device is in', async () => {
  // The device in Los Angeles (2:39 PM on 7 Dec); the student in Dubai (2:39 AM on 8 Dec).
  await atFixedClock(async () => {
    const first = session({ id: 's-ser1', student_id: 'stu-2', series_id: 'ser-1', class_number: 1, title: 'Algebra - Class 1', startIn: 24 * HOUR });
    const posted = [];
    serve({
      'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [first] },
      'POST /api/sessions/cancel/': (entry) => { posted.push(entry.data); return { success: true }; },
    });
    await open('sessions', { user: MENTOR });
    await click((await rowActions()).find((item) => item.label === 'Cancel Session').el);
    await type(document.querySelector('form textarea'), 'Tutor unavailable');
    await click(document.getElementById('need-makeup'));
    const field = document.querySelector('[data-testid="makeup-slot"]');
    assert.match(field.textContent, /In the student's time zone \(UAE\)\./);
    assert.equal(field.querySelector('input[type="datetime-local"]'), null, 'no free-typed date and time any more');
    // Nothing picked: nothing is sent.
    await click(buttons('Confirm Cancel')[0]);
    assert.match(text(), /Please complete the make-up class date, hour, minute and AM\/PM\./);
    assert.deepEqual(posted, []);
    await openCalendar(field);
    assert.deepEqual(offDays(['12/6/2026', '12/7/2026', '12/8/2026']), ['12/6/2026', '12/7/2026'], "Dubai's today is 8 Dec, though it is still 7 Dec on the device");
    assert.equal(markedToday(), '12/8/2026', "the calendar marks the student's today, not the device's");
    await click(dayButton('12/8/2026'));
    await click(buttons('AM').find((el) => field.contains(el)));
    assert.deepEqual((await selectOptions('Hour')).filter((o) => o.disabled).map((o) => o.value), ['1', '12'], '12 and 1 AM have gone in Dubai');
    await closeSelect();
    await pick('Hour', '2');
    assert.deepEqual((await selectOptions('Minute')).filter((o) => o.disabled).map((o) => o.value), ['00', '05', '10', '15', '20', '25', '30', '35']);
    await closeSelect();
    await pick('Minute', '40');
    await click(buttons('Confirm Cancel')[0]);
    assert.deepEqual(posted.map((p) => [p.new_last_start_time, p.new_last_duration_hours]), [['2026-12-07T22:40:00.000Z', 1]],
      '2:40 AM in Dubai, whatever the device zone');
  }, 'America/Los_Angeles');
});

test('Chapter exams: the shared slot editor without futureOnly offers every day and time as before', async () => {
  await atFixedClock(async () => {
    // A complete slot already gone (3 AM yesterday): an exam form neither flags nor restricts it.
    await open('slot-editor', { slot: { date: new Date(2026, 11, 7), hour: '3', minute: '00', meridiem: 'AM', duration: 1 } });
    assert.equal(document.querySelector('[data-testid="slot-passed"]'), null);
    await openCalendar();
    assert.deepEqual(offDays(['12/1/2026', '12/7/2026', '12/8/2026']), []);
    await click(dayButton('12/8/2026'));
    assert.deepEqual(['Hour', 'Minute'].map((l) => document.querySelector(`[role="combobox"][aria-label="${l}"]`).textContent.trim()), ['3', '00'],
      'its 3:00 AM is kept on today -- nothing is cleared');
    assert.deepEqual((await selectOptions('Hour')).filter((o) => o.disabled).map((o) => o.value), []);
    await closeSelect();
    assert.deepEqual((await selectOptions('Minute')).filter((o) => o.disabled).map((o) => o.value), []);
    await closeSelect();
    assert.equal(buttons('AM')[0].disabled || buttons('PM')[0].disabled, false);
    assert.equal(document.querySelector('[data-testid="slot-passed"]'), null);
    assert.equal(document.querySelectorAll('[aria-invalid], [aria-describedby]').length, 0, 'nothing marked or described');
  });
});

// ----------------------------------------- Scheduling errors where they are caused (Bug 2)
// New Session, Reschedule and the make-up class show each error once, where it is caused (lib/scheduling-errors):
// above the field it is about -- marked aria-invalid, focused and brought into view -- or, about no one field, right
// above the form's primary action. Refusals from the API about a class's time (it has passed, or clashes) go above
// that class; anything else by the action.
const errorBoxes = () => [...document.querySelectorAll('[data-scheduling-error]')];
const invalids = (scope = document) => [...scope.querySelectorAll('[aria-invalid="true"]')];
async function watchingScroll(run) {
  const seen = [];
  const proto = window.HTMLElement.prototype;
  const before = proto.scrollIntoView;
  proto.scrollIntoView = function scrollIntoView() { seen.push(this); };
  try { await run(seen); } finally { proto.scrollIntoView = before; }
}
const conflictBody = (label) => ({
  error: `${label} conflicts with "Algebra": this student already has a session scheduled from 10:00 AM to 11:00 AM IST on Wed 9 Dec 2026. Choose a different time.`,
  code: 'STUDENT_SESSION_CONFLICT',
  conflict: { type: 'student', title: 'Algebra', start_time: '2026-12-09T04:30:00Z', end_time: '2026-12-09T05:30:00Z', student_name: 'Riya', timezone: 'Asia/Kolkata' },
});
// A single class on 9 Dec, 10:00 AM in the New Session drawer.
async function fillSingleClass() {
  await type(document.getElementById('session-title'), 'Fractions');
  await openCalendar(dialogTitled('New Session'));
  await click(dayButton('12/9/2026'));
  await pick('Hour', '10');
  await pick('Minute', '00');
  await click(buttons('AM')[0]);
}

test('Scheduling errors, New Session: a missing title shows right above the title, marked invalid, focused and brought into view -- once', async () => {
  await atFixedClock(async () => {
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] } });
    await openDrawer(MENTOR, 'stu-1');
    await watchingScroll(async (scrolled) => {
      await click(buttons('Create Session')[0]);
      const [box, ...more] = errorBoxes();
      assert.equal(more.length, 0, 'one error, shown once');
      assert.equal(box.textContent.trim(), 'Please enter a session title.');
      const input = document.getElementById('session-title');
      assert.equal(box.nextElementSibling, input, 'right above the title field');
      assert.equal(input.getAttribute('aria-invalid'), 'true');
      assert.equal(input.getAttribute('aria-describedby'), box.id);
      assert.equal(document.activeElement, input, 'the title field takes the focus');
      assert.ok(scrolled.includes(box.closest('[data-error-scope]')), 'the title and its error are brought into view');
      assert.ok(!document.getElementById('new-session-form').lastElementChild.matches('[data-scheduling-error]'), 'nothing at the bottom of the form');
    });
    await type(document.getElementById('session-title'), 'Fractions');
    assert.deepEqual([errorBoxes().length, invalids().length], [0, 0], 'typing a title clears it');
  });
});

test('Scheduling errors, New Session: an incomplete class in a series shows above that class, its missing parts marked; editing it clears it', async () => {
  await atFixedClock(async () => {
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] } });
    await openDrawer(MENTOR, 'stu-1');
    await type(document.getElementById('session-title'), 'Fractions');
    await click(document.getElementById('series-toggle'));
    await openCalendar(dialogTitled('New Session'));
    await click(dayButton('12/9/2026'));
    await click(buttons('Add Class 2')[0]);  // a day later, its time still to pick
    await pick('Hour', '10');  // Class 1's
    await pick('Minute', '00');
    await click(buttons('AM')[0]);
    await watchingScroll(async (scrolled) => {
      await click(buttons('Create 2 Classes')[0]);
      const [box, ...more] = errorBoxes();
      assert.equal(more.length, 0);
      assert.equal(box.textContent.trim(), 'Please complete date, hour, minute, and AM/PM for Class 2.');
      const row = box.closest('[data-error-scope]');
      assert.match(row.textContent, /^Class 2/, 'above Class 2, under its name');
      const parts = (el) => [el.getAttribute('aria-label') || el.textContent.trim()];
      assert.deepEqual(invalids().flatMap(parts), ['Hour', 'Minute', 'AM', 'PM'], "only Class 2's missing time is marked");
      assert.ok(invalids().every((el) => row.contains(el) && el.getAttribute('aria-describedby') === box.id));
      assert.equal(document.activeElement, row.querySelector('[aria-label="Hour"]'), 'its first missing part takes the focus');
      assert.ok(scrolled.includes(row), 'Class 2 and its error are brought into view');
    });
    const hours = [...document.querySelectorAll('[role="combobox"][aria-label="Hour"]')];
    await click(hours[1]);
    await click([...document.querySelectorAll('[role="option"]')].find((el) => el.textContent.trim() === '11'));
    assert.deepEqual([errorBoxes().length, invalids().length], [0, 0], 'editing Class 2 clears it');
  });
});

test('Scheduling errors, New Session: API refusals -- a clash or a past time above the class it names, anything else right above Create', async () => {
  await atFixedClock(async () => {
    const answers = [
      refused(409, conflictBody('This session')),
      refused(400, { error: 'This session cannot start in the past: 10:00 AM IST on Wed 9 Dec 2026 has already passed. Choose a date and time later than now.', code: 'START_IN_PAST' }),
      refused(400, { error: 'This session needs 1.0 credits but only 0.00 remain.' }),
      Object.assign(new Error('socket hang up'), { request: {} }),
    ];
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] }, 'POST /api/sessions/': () => { throw answers.shift(); } });
    await openDrawer(MENTOR, 'stu-1');
    await fillSingleClass();
    const form = document.getElementById('new-session-form');
    // A clash: above the class, with what it clashes with; its date and time marked.
    await click(buttons('Create Session')[0]);
    let [box, ...more] = errorBoxes();
    assert.equal(more.length, 0);
    assert.equal(box.id, 'class-1-error');
    assert.match(box.textContent, /^Session conflict.*This session conflicts with "Algebra".*“Algebra” · Riya/);
    assert.ok(form.contains(box) && box.nextElementSibling.textContent.includes('Date'), 'above the date and time');
    assert.deepEqual(invalids().map((el) => el.getAttribute('aria-label') || el.textContent.trim()), ['December 9th, 2026', 'Hour', 'Minute', 'AM', 'PM']);
    // A time the server finds has passed: the same place.
    await click(buttons('Create Session')[0]);
    [box, ...more] = errorBoxes();
    assert.deepEqual([box.id, more.length, box.textContent.includes('cannot start in the past')], ['class-1-error', 0, true]);
    // About no one field (the quota), and a lost connection: right above Create, outside the scrolling form.
    for (const expected of [/needs 1\.0 credits but only 0\.00 remain/, /Network error\. Please try again\./]) {
      await watchingScroll(async (scrolled) => {
        await click(buttons('Create Session')[0]);
        [box, ...more] = errorBoxes();
        assert.equal(more.length, 0);
        assert.match(box.textContent, expected);
        assert.ok(!form.contains(box), 'not in the scrolling form');
        const create = buttons('Create Session')[0];
        assert.ok(box.compareDocumentPosition(create) & window.Node.DOCUMENT_POSITION_FOLLOWING, 'right above Create');
        assert.equal(invalids().length, 0, 'no field marked');
        assert.ok(scrolled.includes(box));
      });
    }
  });
});

test('Scheduling errors, New Session: the tutor unavailable -- their other class or a Demo booking above the class, headed, naming what blocks it; a tutor no longer active by Create', async () => {
  await atFixedClock(async () => {
    const window = { start_time: '2026-12-09T04:30:00Z', end_time: '2026-12-09T05:30:00Z', timezone: 'Asia/Kolkata' };
    const tutorClass = (label) => refused(409, {
      error: `${label} conflicts with "Physics": tutor Tutor A is already scheduled with Arjun from 10:00 AM to 11:00 AM IST on Wed 9 Dec 2026. Choose a different time or tutor.`,
      code: 'TUTOR_SESSION_CONFLICT', conflict: { type: 'tutor', title: 'Physics', student_name: 'Arjun', tutor_name: 'Tutor A', ...window },
    });
    const answers = [
      tutorClass('This session'),
      refused(409, {
        error: 'This session conflicts with a Demo booking: tutor Tutor A is teaching it from 10:00 AM to 11:00 AM IST on Wed 9 Dec 2026. Choose a different time or tutor.',
        code: 'TUTOR_BOOKING_CONFLICT', conflict: { type: 'tutor_booking', booking_type: 'DEMO', booking_id: 'b-1', tutor_name: 'Tutor A', ...window },
      }),
      refused(400, { error: 'This session cannot be scheduled: its tutor is not an active tutor. Assign an active tutor first.', code: 'INACTIVE_TUTOR' }),
      tutorClass('Class 2'),
    ];
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [] }, 'POST /api/sessions/': () => { throw answers.shift(); } });
    await openDrawer(MENTOR, 'stu-1');
    await fillSingleClass();
    const form = document.getElementById('new-session-form');
    // The tutor's other class: above the class, headed, with the class and who it is with.
    await click(buttons('Create Session')[0]);
    let [box, ...more] = errorBoxes();
    assert.deepEqual([box.id, more.length], ['class-1-error', 0]);
    assert.match(box.textContent, /^Tutor unavailable.*tutor Tutor A is already scheduled with Arjun.*“Physics” · Tutor A with Arjun · Wed, 9 Dec 2026 · 10:00 AM – 11:00 AM IST$/);
    assert.equal(invalids().length, 5);
    // A Demo booking the tutor is teaching: the same place, naming the booking -- never "Existing session".
    await click(buttons('Create Session')[0]);
    [box, ...more] = errorBoxes();
    assert.deepEqual([box.id, more.length], ['class-1-error', 0]);
    assert.match(box.textContent, /^Tutor unavailable.*teaching it from.*Demo booking · Tutor A · Wed, 9 Dec 2026 · 10:00 AM – 11:00 AM IST$/);
    assert.ok(!box.textContent.includes('Existing session'));
    // A tutor no longer active: about no one field -- right above Create, headed.
    await click(buttons('Create Session')[0]);
    [box, ...more] = errorBoxes();
    assert.equal(more.length, 0);
    assert.match(box.textContent, /^Tutor not active.*its tutor is not an active tutor/);
    assert.ok(!form.contains(box));
    assert.equal(invalids().length, 0);
    // In a series, above the class the tutor is busy for.
    await click(document.getElementById('series-toggle'));
    await click(buttons('Add Class 2')[0]);
    await click(buttons('Create 2 Classes')[0]);
    [box, ...more] = errorBoxes();
    assert.deepEqual([box.id, more.length], ['class-2-error', 0]);
    assert.match(box.closest('[data-error-scope]').textContent, /^Class 2Tutor unavailable/);
  });
});

test('Scheduling errors, Reschedule: the new date and time are marked and focused for their errors and the API\'s clashes; anything else by Reschedule', async () => {
  await atFixedClock(async () => {
    const ended = session({ id: 's-ended', startIn: -24 * HOUR });
    const answers = [
      refused(400, { error: 'This session cannot start in the past: 4:09 AM IST on Wed 9 Dec 2026 has already passed. Choose a date and time later than now.', code: 'START_IN_PAST' }),
      refused(409, { error: 'Time conflict with the exam "Real Numbers". Choose a different time.' }),
      refused(409, { error: 'This session has been started, so it can no longer be rescheduled.', code: 'SESSION_STARTED' }),
    ];
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [ended] }, 'PUT /api/sessions/': () => { throw answers.shift(); } });
    await open('sessions', { user: MENTOR, path: '/sessions?tab=needs_action' });
    await click((await rowActions()).find((item) => item.label === 'Reschedule').el);
    const dialog = dialogTitled('Reschedule Session');
    const confirm = () => click(buttons('Reschedule').find((el) => dialog.contains(el)));
    await watchingScroll(async (scrolled) => {
      await confirm();  // its past day was cleared on opening
      const [box, ...more] = errorBoxes();
      assert.equal(more.length, 0);
      assert.equal(box.id, 'reschedule-slot-error');
      assert.equal(box.textContent.trim(), 'Please complete date, hour, minute, and AM/PM.');
      const dateButton = dialog.querySelector('button[aria-haspopup="dialog"]');
      assert.deepEqual(invalids(dialog), [dateButton], 'only the missing day is marked');
      assert.equal(document.activeElement, dateButton);
      assert.ok(scrolled.includes(box.closest('[data-error-scope]')));
      assert.ok(box.compareDocumentPosition(dateButton) & window.Node.DOCUMENT_POSITION_FOLLOWING, 'above the date and time');
    });
    await openCalendar(dialog);
    await click(dayButton('12/9/2026'));
    assert.equal(errorBoxes().length, 0, 'picking a day clears it');
    // The API: a past time and an exam clash go above the date and time; a started class by Reschedule.
    for (const [expected, at] of [[/cannot start in the past/, 'slot'], [/Time conflict with the exam/, 'slot'], [/has been started/, 'form']]) {
      await confirm();
      const [box, ...more] = errorBoxes();
      assert.equal(more.length, 0);
      assert.match(box.textContent, expected);
      if (at === 'slot') {
        assert.equal(box.id, 'reschedule-slot-error');
        assert.equal(invalids(dialog).length, 5, 'its date, hour, minute and AM/PM');
      } else {
        assert.equal(box.id, '');
        assert.equal(box.parentElement.lastElementChild, box, 'last, right above Reschedule');
        assert.equal(invalids(dialog).length, 0);
      }
    }
  });
});

test('Scheduling errors, make-up class: its errors and the API\'s clashes above its picker, marked and focused; anything else by Confirm Cancel', async () => {
  await atFixedClock(async () => {
    const first = session({ id: 's-ser1', student_id: 'stu-1', series_id: 'ser-1', class_number: 1, title: 'Algebra - Class 1', startIn: 24 * HOUR });
    const answers = [
      refused(409, conflictBody('The make-up class')),
      refused(403, { error: 'Forbidden', message: 'You can only cancel sessions for your allocated students.' }),
    ];
    serve({ 'GET /api/students/': SCHEDULING_STUDENTS, 'GET /api/sessions/': { sessions: [first] }, 'POST /api/sessions/cancel/': () => { throw answers.shift(); } });
    await open('sessions', { user: MENTOR });
    await click((await rowActions()).find((item) => item.label === 'Cancel Session').el);
    await type(document.querySelector('form textarea'), 'Tutor unavailable');
    await click(document.getElementById('need-makeup'));
    const field = document.querySelector('[data-testid="makeup-slot"]');
    await watchingScroll(async (scrolled) => {
      await click(buttons('Confirm Cancel')[0]);
      const [box, ...more] = errorBoxes();
      assert.equal(more.length, 0);
      assert.equal(box.id, 'makeup-error');
      assert.equal(box.textContent.trim(), 'Please complete the make-up class date, hour, minute and AM/PM.');
      assert.ok(field.contains(box), 'in the make-up class, above its picker');
      assert.deepEqual(invalids().map((el) => el.getAttribute('aria-label') || el.textContent.trim()), ['Select date', 'Hour', 'Minute', 'AM', 'PM']);
      assert.equal(document.activeElement, field.querySelector('button[aria-haspopup="dialog"]'));
      assert.ok(scrolled.includes(field));
    });
    await openCalendar(field);
    await click(dayButton('12/9/2026'));
    assert.equal(errorBoxes().length, 0, 'picking a day clears it');
    await pick('Hour', '10');
    await pick('Minute', '00');
    await click(buttons('AM').find((el) => field.contains(el)));
    // A clash: above the picker. Anything else: right above the buttons.
    await click(buttons('Confirm Cancel')[0]);
    let [box, ...more] = errorBoxes();
    assert.deepEqual([box.id, more.length], ['makeup-error', 0]);
    assert.match(box.textContent, /^Session conflict.*The make-up class conflicts with "Algebra"/);
    assert.equal(invalids(field).length, 5);
    await watchingScroll(async (scrolled) => {
      await click(buttons('Confirm Cancel')[0]);
      [box, ...more] = errorBoxes();
      assert.equal(more.length, 0);
      assert.match(box.textContent, /Forbidden/);
      assert.ok(!field.contains(box));
      assert.ok(box.nextElementSibling.textContent.includes('Confirm Cancel'), 'right above the buttons');
      assert.equal(invalids().length, 0);
      assert.ok(scrolled.includes(box));
    });
  });
});

// ---------------------------------------------------------------------- run
let failures = 0;
for (const { name, fn } of tests) {
  try { await fn(); console.log(`PASS ${name}`); }
  catch (err) { failures++; console.log(`FAIL ${name}: ${err.stack}`); }
  finally { if (cleanup) await cleanup(); cleanup = null; await settle(); }
}
console.error = quiet;
console.log(`${tests.length - failures}/${tests.length} session lifecycle tests passed.`);
window.close(); process.exit(failures ? 1 : 0);
