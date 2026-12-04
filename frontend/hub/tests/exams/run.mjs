// Chapter-exam lifecycle tests (backend exams.lifecycle): Scheduled -> In
// Progress -> Completed (Result Pending) -> Scored, and what the student's
// mentor and an administrator are offered at each step -- "Starts in ...",
// Start Exam from 5 minutes before, Join Meet + Mark as Completed once started,
// Record Result once completed, Edit Result once scored -- in the Hub's Exams
// page and a student profile's Exams tab, rendered for real in jsdom
// (harness.jsx) with the API stood in for (api-stub.js). The additional exams
// beside them must look exactly as before. The backend decides; these check
// what is offered.
//
//   npm run test:exams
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
const bundle = path.join(tmpdir(), `hub-exams-${process.pid}.mjs`);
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

const { mount, act, examAction, examState, examStatusLabel } = await import(pathToFileURL(bundle).href);
const lib = { examAction, examState, examStatusLabel };

// ------------------------------------------------------------------ helpers
const tests = [];
let cleanup;
const test = (name, fn) => tests.push({ name, fn });
const settle = async () => { for (let i = 0; i < 6; i++) await act(async () => new Promise((resolve) => setTimeout(resolve, 0))); };
const click = async (el) => { assert.ok(el, 'nothing to click'); await act(async () => el.click()); await settle(); };
const buttons = (label) => [...document.querySelectorAll('button')].filter((el) => el.textContent.trim() === label);
const open = async (kind, props) => { cleanup = await mount(kind, props); await settle(); };
const serve = (routes) => {
  globalThis.__examsApi = {
    calls: [],
    handler: async (entry) => {
      const answer = routes[`${entry.method} ${entry.url}`];
      if (answer === undefined) return { data: {} };
      return { data: typeof answer === 'function' ? answer(entry) : answer };
    },
  };
};
const calls = (method, url) => globalThis.__examsApi.calls.filter((entry) => entry.method === method && entry.url === url);
const dialogTitled = (title) => [...document.querySelectorAll('[role="dialog"]')].find((d) => d.textContent.includes(title));

// window.open, recorded; the blank tab Start Exam opens before the API answers.
let opened;
let replaced;
const stubWindowOpen = () => {
  opened = [];
  replaced = [];
  window.open = (url, target, features) => {
    opened.push([url, target, features]);
    return { closed: false, opener: {}, close() { this.closed = true; }, location: { replace: (link) => replaced.push(link) } };
  };
};

// ---------------------------------------------------------------- fixtures
const MIN = 60 * 1000;
const HOUR = 60 * MIN;
const at = (offset) => new Date(Date.now() + offset).toISOString();
const MENTOR_LINK = 'https://meet.google.com/mmm-mone-mmm';
const STUDENT_LINK = 'https://meet.google.com/sss-ssss-sss';
const TUTOR_LINK = 'https://meet.google.com/ttt-tttt-ttt';
const MENTOR_PROFILE = { id: 'm-1', full_name: 'Mentor One', email: 'm@hub.test' };
// A chapter exam as the API returns it (exams.serializers.ExamSerializer), `startIn` from now, 1 h long.
const exam = (extra = {}) => {
  const start = extra.startIn ?? 2 * HOUR;
  const { startIn: _s, ...rest } = extra;
  return {
    id: 'e-1', student_id: 'stu-1', chapter_name: 'Fractions', status: 'scheduled', type: 'chapter',
    start_time: at(start), end_time: at(start + HOUR), start_opens_at: at(start - 5 * MIN),
    started_at: null, started_by_profile: null, completed_at: null, completed_by_profile: null,
    score: null, max_score: null, recording_link: null, cancellation_reason: null, files: [], file_count: 0,
    mentor: 'm-1', mentor_profile: MENTOR_PROFILE, mentor_meet_link: MENTOR_LINK, tutor_meet_link: TUTOR_LINK,
    students: { full_name: 'Riya', student_code: 'EDP1', meet_link: STUDENT_LINK, mentor_profile: MENTOR_PROFILE },
    created_at: at(-24 * HOUR), updated_at: at(-HOUR),
    ...rest,
  };
};
const started = (startIn, extra = {}) => exam({ startIn, started_at: at(startIn), started_by_profile: MENTOR_PROFILE, ...extra });
const completed = (extra = {}) => started(-2 * HOUR, { status: 'attended', completed_at: at(-70 * MIN), completed_by_profile: MENTOR_PROFILE, ...extra });

// Every state the table shows, with what the mentor or an administrator is offered there.
const ROWS = () => [
  exam({ id: 'e-far', chapter_name: 'Far Ahead', startIn: 3 * 24 * HOUR }),
  exam({ id: 'e-soon', chapter_name: 'Soon', startIn: 10 * MIN }),
  exam({ id: 'e-window', chapter_name: 'Window', startIn: 3 * MIN }),
  started(-10 * MIN, { id: 'e-live', chapter_name: 'Live' }),
  started(-3 * HOUR, { id: 'e-over', chapter_name: 'Overrun' }),
  exam({ id: 'e-missed', chapter_name: 'Missed', startIn: -3 * HOUR }),
  completed({ id: 'e-done', chapter_name: 'Done' }),
  completed({ id: 'e-scored', chapter_name: 'Scored One', score: 8, max_score: 10 }),
  exam({ id: 'e-cancelled', chapter_name: 'Called Off', status: 'cancelled', cancellation_reason: 'Student unwell' }),
];
const EXPECTED = {
  'Far Ahead': { status: ['Scheduled'], action: [] },
  Soon: { status: ['Scheduled'], action: ['Starts in 10 min'] },
  Window: { status: ['Scheduled'], action: ['Start Exam'] },
  Live: { status: ['In Progress'], action: ['Join Meet', 'Mark as Completed'] },
  Overrun: { status: ['Awaiting Completion'], action: ['Join Meet', 'Mark as Completed'] },
  Missed: { status: ['Not Started'], action: [] },
  Done: { status: ['Completed', 'Result Pending'], action: ['Record Result'] },
  'Scored One': { status: ['Scored'], action: ['Edit Result'] },
  'Called Off': { status: ['Cancelled'], action: [] },
};

const ADMIN = {
  id: 'admin', role: 'ADMIN',
  permissions: ['accounts.view_all_exams', 'accounts.create_exam', 'accounts.manage_exam', 'accounts.cancel_exam',
    'accounts.record_exam_result', 'accounts.score_additional_exam', 'accounts.view_all_students'],
};
const MENTOR = {
  id: 'm-1', role: 'MENTOR',
  permissions: ['accounts.view_mentored_exams', 'accounts.create_exam', 'accounts.manage_exam', 'accounts.cancel_exam',
    'accounts.record_exam_result', 'accounts.score_additional_exam', 'accounts.view_mentored_students'],
};
// Someone who may read every exam but not run them (an extra permission alone).
const READER = { id: 'r-1', role: 'ADMIN', permissions: ['accounts.view_all_exams'] };
const STUDENTS = [{ id: 'stu-1', full_name: 'Riya', timezone: 'Asia/Kolkata' }];
const ADDITIONAL = [
  { id: 'a-1', student_id: 'stu-1', title: 'Worksheet A', status: 'assigned', score: null, max_score: null, created_at: at(-48 * HOUR), students: { full_name: 'Riya' } },
  { id: 'a-2', student_id: 'stu-1', title: 'Worksheet B', status: 'submitted', score: null, max_score: null, created_at: at(-48 * HOUR), students: { full_name: 'Riya' } },
  { id: 'a-3', student_id: 'stu-1', title: 'Worksheet C', status: 'scored', score: 9, max_score: 10, created_at: at(-48 * HOUR), students: { full_name: 'Riya' } },
];
const examsApi = (rows, extra = {}) => serve({
  'GET /api/students/': STUDENTS,
  'GET /api/exams/': { exams: rows },
  'GET /api/additional-exams/': { additional_exams: ADDITIONAL },
  'GET /api/exams/chapter-names/': { chapter_names: ['Fractions'] },
  ...extra,
});

// The chapter-exam table (the first table on the page), its row for `chapter`, and the cell under `header`.
const chapterTable = () => document.querySelectorAll('table')[0];
const rowFor = (chapter) => [...chapterTable().querySelectorAll('tbody tr')].find((tr) => tr.children[0].textContent.trim() === chapter);
const cellFor = (chapter, header) => {
  const column = [...chapterTable().querySelectorAll('thead th')].findIndex((th) => th.textContent.trim() === header);
  assert.ok(column >= 0, `a ${header} column`);
  return rowFor(chapter).children[column];
};
const badgesIn = (cell) => [...cell.querySelectorAll('[data-slot="badge"]')].map((el) => el.textContent.trim());
const offersIn = (cell) => {
  const items = [...cell.querySelectorAll('a, button')].map((el) => el.textContent.trim());
  const note = cell.textContent.trim();
  return items.length ? items : note && note !== '—' ? [note] : [];
};
// The row's actions menu: [{ label, disabled, el }].
const rowMenu = async (chapter) => {
  await click(rowFor(chapter).querySelector('button[aria-label="Row actions"]'));
  const menu = document.querySelector('.legacy-ui.animate-fadeIn');
  assert.ok(menu, 'the row actions open');
  return [...menu.querySelectorAll('button')].map((el) => ({ label: el.textContent.trim(), disabled: el.disabled, el }));
};
const closeMenus = async () => { await act(async () => document.body.dispatchEvent(new window.MouseEvent('mousedown', { bubbles: true }))); await settle(); };

// -------------------------------------------------------------------- tests
test('State: Scheduled, In Progress, Awaiting Completion, Not Started, Completed, Scored, Cancelled -- from the stored status, the start and the completion', () => {
  const now = Date.now();
  const states = Object.fromEntries(ROWS().map((row) => [row.chapter_name, lib.examState(row, now)]));
  assert.deepEqual(states, {
    'Far Ahead': 'scheduled', Soon: 'scheduled', Window: 'scheduled', Live: 'in_progress', Overrun: 'awaiting_completion',
    Missed: 'not_started', Done: 'completed', 'Scored One': 'scored', 'Called Off': 'cancelled',
  });
  // An exam scored before the lifecycle existed (no start or completion recorded) is simply Scored.
  assert.equal(lib.examState(exam({ status: 'attended', score: 3, max_score: 5, startIn: -30 * 24 * HOUR }), now), 'scored');
  assert.equal(lib.examStatusLabel(completed(), now), 'Completed');
});

test('Action: Starts in (a day ahead at most), Start Exam from exactly start_opens_at, then Mark as Completed, Record Result, Edit Result -- for the mentor and an administrator only', () => {
  const now = Date.now();
  const kinds = (user, when = now) => Object.fromEntries(ROWS().map((row) => [row.chapter_name, lib.examAction(row, user, when)?.kind ?? null]));
  const expected = {
    'Far Ahead': null, Soon: 'starts_in', Window: 'start', Live: 'complete', Overrun: 'complete', Missed: null,
    Done: 'record_result', 'Scored One': 'edit_result', 'Called Off': null,
  };
  assert.deepEqual(kinds(MENTOR), expected);
  assert.deepEqual(kinds(ADMIN), expected);
  assert.deepEqual(Object.values(kinds(READER)).filter(Boolean), [], 'a reader without Record Exam Results runs nothing');
  // The window opens exactly at the server's start_opens_at, not a moment before; it closes at the scheduled end.
  const edge = exam({ startIn: 30 * MIN });
  const opens = new Date(edge.start_opens_at).getTime();
  assert.equal(lib.examAction(edge, MENTOR, opens - 1).kind, 'starts_in');
  assert.equal(lib.examAction(edge, MENTOR, opens).kind, 'start');
  const ends = new Date(edge.end_time).getTime();
  assert.equal(lib.examAction(edge, MENTOR, ends - 1).kind, 'start');
  assert.equal(lib.examAction(edge, MENTOR, ends), null, 'never started by its end: Not Started, nothing to do but cancel');
  // The 24-hour countdown horizon.
  assert.equal(lib.examAction(exam({ startIn: 23 * HOUR }), ADMIN, now).kind, 'starts_in');
  assert.equal(lib.examAction(exam({ startIn: 25 * HOUR }), ADMIN, now), null);
});

test('Exams table: every state shows its status and the action the mentor and an administrator are offered, in the student view and the all-students view', async () => {
  for (const user of [MENTOR, ADMIN]) {
    for (const path of ['/exams?student_id=stu-1', '/exams']) {
      examsApi(ROWS());
      await open('exams', { user, path });
      for (const [chapter, { status, action }] of Object.entries(EXPECTED)) {
        assert.deepEqual(badgesIn(cellFor(chapter, 'Status')), status, `${user.id} ${path} ${chapter} status`);
        assert.deepEqual(offersIn(cellFor(chapter, 'Action')), action, `${user.id} ${path} ${chapter} action`);
      }
      // Join Meet is the mentor's room, in a new tab; never the student's or a tutor's.
      for (const chapter of ['Live', 'Overrun']) {
        const join = cellFor(chapter, 'Action').querySelector('a');
        assert.equal(join.getAttribute('href'), MENTOR_LINK);
        assert.equal(join.getAttribute('target'), '_blank');
      }
      assert.ok(![...document.querySelectorAll('a')].some((a) => [STUDENT_LINK, TUTOR_LINK].includes(a.getAttribute('href'))));
      await cleanup(); cleanup = null;
    }
  }
  // Without Record Exam Results there is nothing to run.
  examsApi(ROWS());
  await open('exams', { user: READER, path: '/exams' });
  for (const chapter of Object.keys(EXPECTED)) assert.deepEqual(offersIn(cellFor(chapter, 'Action')), [], chapter);
  assert.equal(buttons('Start Exam').length, 0);
});

test('Start Exam: asks first, says the mentor\'s room opens, then starts it and opens that room -- for an administrator too', async () => {
  for (const user of [MENTOR, ADMIN]) {
    stubWindowOpen();
    const row = exam({ id: 'e-window', chapter_name: 'Window', startIn: 3 * MIN });
    examsApi([row], { [`POST /api/exams/${row.id}/start/`]: { success: true, changed: true, exam: { ...row, started_at: at(0) } } });
    await open('exams', { user, path: '/exams?student_id=stu-1' });
    await click(buttons('Start Exam')[0]);
    const dialog = dialogTitled('Start Exam?');
    assert.ok(dialog, 'a confirmation first');
    assert.ok(dialog.textContent.includes('Window · Riya'));
    assert.ok(dialog.textContent.includes("Google Meet opens in a new tab, in the mentor's room."));
    assert.equal(calls('POST', `/api/exams/${row.id}/start/`).length, 0, 'nothing sent before confirming');
    await click([...dialog.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Start Exam'));
    assert.equal(calls('POST', `/api/exams/${row.id}/start/`).length, 1, user.id);
    assert.deepEqual(replaced, [MENTOR_LINK], 'the mentor\'s room, never the student\'s or a tutor\'s');
    assert.ok(calls('GET', '/api/exams/').length >= 2, 'the list is read again');
    await cleanup(); cleanup = null;
  }
  // Refused (the window closed meanwhile, say): the reason stays in the dialog and no room opens.
  stubWindowOpen();
  const row = exam({ id: 'e-window', chapter_name: 'Window', startIn: 3 * MIN });
  examsApi([row]);
  globalThis.__examsApi.handler = async (entry) => {
    if (entry.method === 'POST') {
      const err = new Error('409');
      err.response = { status: 409, data: { error: "This exam's scheduled time has passed, so it can no longer be started.", code: 'EXAM_START_WINDOW_CLOSED' } };
      throw err;
    }
    return { data: entry.url === '/api/exams/' ? { exams: [row] } : entry.url === '/api/students/' ? STUDENTS : { additional_exams: [] } };
  };
  await open('exams', { user: MENTOR, path: '/exams?student_id=stu-1' });
  await click(buttons('Start Exam')[0]);
  await click([...dialogTitled('Start Exam?').querySelectorAll('button')].find((b) => b.textContent.trim() === 'Start Exam'));
  assert.ok(dialogTitled('Start Exam?').textContent.includes('can no longer be started'));
  assert.deepEqual(replaced, []);
});

test('Mark as Completed: a confirmation naming the exam and the student, then the completion, and the row read again', async () => {
  const live = started(-10 * MIN, { id: 'e-live', chapter_name: 'Live' });
  examsApi([live], { [`POST /api/exams/${live.id}/complete/`]: { success: true, changed: true, exam: { ...live, status: 'attended', completed_at: at(0) } } });
  await open('exams', { user: ADMIN, path: '/exams?student_id=stu-1' });
  await click(buttons('Mark as Completed')[0]);
  const dialog = dialogTitled('Mark as Completed?');
  assert.ok(dialog);
  assert.ok(dialog.textContent.includes('Live · Riya'));
  assert.ok(dialog.textContent.includes('recorded afterwards with Record Result'));
  assert.equal(calls('POST', `/api/exams/${live.id}/complete/`).length, 0);
  const reads = calls('GET', '/api/exams/').length;
  // The list comes back completed.
  globalThis.__examsApi.handler = (() => {
    const base = globalThis.__examsApi.handler;
    return async (entry) => (entry.method === 'GET' && entry.url === '/api/exams/'
      ? { data: { exams: [{ ...live, status: 'attended', completed_at: at(0), completed_by_profile: { id: 'admin' } }] } }
      : base(entry));
  })();
  await click([...dialog.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Mark as Completed'));
  assert.equal(calls('POST', `/api/exams/${live.id}/complete/`).length, 1);
  assert.ok(!dialogTitled('Mark as Completed?'), 'the dialog closes');
  assert.ok(calls('GET', '/api/exams/').length > reads);
  assert.deepEqual(badgesIn(cellFor('Live', 'Status')), ['Completed', 'Result Pending']);
  assert.deepEqual(offersIn(cellFor('Live', 'Action')), ['Record Result']);
});

test('Row menu: Record Result only once completed, Edit Result once scored; Reschedule and Cancel only until the exam is started', async () => {
  examsApi(ROWS());
  await open('exams', { user: MENTOR, path: '/exams?student_id=stu-1' });
  const expected = {
    Soon: { 'Record Result': true, Reschedule: false, 'Cancel Exam': false },
    Live: { 'Record Result': true, Reschedule: true, 'Cancel Exam': true },
    Overrun: { 'Record Result': true, Reschedule: true, 'Cancel Exam': true },
    Missed: { 'Record Result': true, Reschedule: false, 'Cancel Exam': false },
    Done: { 'Record Result': false, Reschedule: true, 'Cancel Exam': true },
    'Scored One': { 'Edit Result': false, Reschedule: true, 'Cancel Exam': true },
    'Called Off': { 'Record Result': true, Reschedule: true, 'Cancel Exam': true },
  };
  for (const [chapter, disabled] of Object.entries(expected)) {
    const items = await rowMenu(chapter);
    assert.deepEqual(Object.fromEntries(items.map((i) => [i.label, i.disabled])), disabled, chapter);
    await closeMenus();
  }
  // Record Result opens the result form for a completed exam, Edit Result the same form to change it.
  await click(cellFor('Done', 'Action').querySelector('button'));
  let dialog = dialogTitled('Record Result');
  assert.ok(dialog, 'Record Result dialog');
  assert.ok([...dialog.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Record Result'));
  await click([...dialog.querySelectorAll('button')].find((b) => b.textContent.trim() === 'Cancel'));
  await settle();
  await click(cellFor('Scored One', 'Action').querySelector('button'));
  dialog = dialogTitled('Edit Result');
  assert.ok(dialog, 'Edit Result dialog');
  assert.equal(dialog.querySelector('#exam-score').value, '8');
  assert.ok([...dialog.querySelectorAll('button')].some((b) => b.textContent.trim() === 'Save Changes'));
});

test('Clock: "Starts in" counts down and Start Exam appears at start_opens_at without a reload', async () => {
  const ticks = [];
  const realSetInterval = globalThis.setInterval;
  const realNow = Date.now;
  globalThis.setInterval = (fn, delay, ...rest) => {
    if (delay === 15000) ticks.push(fn);
    return realSetInterval(fn, delay, ...rest);
  };
  try {
    const edge = exam({ id: 'e-edge', chapter_name: 'Edge', startIn: 5 * MIN + 30 * 1000 });
    examsApi([edge]);
    await open('exams', { user: MENTOR, path: '/exams?student_id=stu-1' });
    assert.deepEqual(offersIn(cellFor('Edge', 'Action')), ['Starts in 6 min']);
    assert.ok(ticks.length > 0, 'the page keeps a clock');
    Date.now = () => realNow() + MIN;
    await act(async () => ticks.forEach((tick) => tick()));
    await settle();
    assert.deepEqual(offersIn(cellFor('Edge', 'Action')), ['Start Exam']);
  } finally {
    globalThis.setInterval = realSetInterval;
    Date.now = realNow;
  }
});

test('Student profile Exams tab: the same statuses, Result Pending beside Completed, the cancellation reason on hover', async () => {
  await open('profile-exams', { exams: ROWS() });
  const statuses = Object.fromEntries([...document.querySelectorAll('tbody tr')]
    .filter((tr) => tr.children.length === 6)
    .map((tr) => [tr.children[1].textContent.trim(), [...tr.children[2].querySelectorAll('[data-slot="badge"]')].map((b) => b.textContent.trim())]));
  assert.deepEqual(statuses, Object.fromEntries(Object.entries(EXPECTED).map(([chapter, { status }]) => [chapter, status])));
  const cancelledRow = [...document.querySelectorAll('tbody tr')].find((tr) => tr.children[1]?.textContent.trim() === 'Called Off');
  assert.ok(cancelledRow.children[2].querySelector('.cursor-help'), 'the reason is behind the Cancelled badge');
  assert.ok(document.querySelector('a[href="/exams?student_id=stu-1"]'), 'Manage in Exams still leads to the student\'s exams');
});

test('Additional exams: the same table, statuses and buttons as before -- no lifecycle action reaches them', async () => {
  examsApi(ROWS());
  await open('exams', { user: MENTOR, path: '/exams?student_id=stu-1' });
  const additional = document.querySelectorAll('table')[1];
  assert.ok(additional, 'the additional exams table');
  assert.deepEqual([...additional.querySelectorAll('thead th')].map((th) => th.textContent.trim()), ['Title', 'Status', 'Score', 'Created', '']);
  const rows = [...additional.querySelectorAll('tbody tr')].map((tr) => [
    tr.children[0].textContent.trim(), [...tr.querySelectorAll('[data-slot="badge"]')].map((b) => b.textContent.trim()),
    [...tr.querySelectorAll('button')].map((b) => b.textContent.trim()),
  ]);
  assert.deepEqual(rows, [
    ['Worksheet A', ['Assigned'], ['View']],
    ['Worksheet B', ['Submitted'], ['Review & score']],
    ['Worksheet C', ['Scored'], ['View']],
  ]);
  for (const label of ['Start Exam', 'Mark as Completed', 'Record Result', 'Join Meet']) {
    assert.ok(![...additional.querySelectorAll('a, button')].some((el) => el.textContent.trim() === label), label);
  }
});

// ---------------------------------------------------------------------- run
let failures = 0;
for (const { name, fn } of tests) {
  try { await fn(); console.log(`PASS ${name}`); }
  catch (err) { failures++; console.log(`FAIL ${name}: ${err.stack}`); }
  finally { if (cleanup) await cleanup(); cleanup = null; await settle(); }
}
console.error = quiet;
console.log(`${tests.length - failures}/${tests.length} chapter exam lifecycle tests passed.`);
window.close(); process.exit(failures ? 1 : 0);
