// Homework grading tests (backend homework: POST .../score/ grades a
// submitted homework, PATCH .../score/ corrects a scored one). What the Hub's
// grade sheet and /homework page offer a grader (the student's tutor or an
// admin) and everyone else: the 0..200 limits, Edit score on a scored
// homework, the correction's request and the refreshed result, the activity
// log's wording -- and that the Learn views (homework detail, Library ->
// Homework, Scorecard recent scores) show the score they are given. Rendered
// for real in jsdom (harness.jsx) with the API stood in for (api-stub.js).
// The backend decides; these check what is offered and sent.
//
//   npm run test:homework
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
const bundle = path.join(tmpdir(), `hub-homework-${process.pid}.mjs`);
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

const { mount, act, HOMEWORK_MAX_SCORE, homeworkScoreProblem, actionLabel, describeActivity } = await import(pathToFileURL(bundle).href);

// ------------------------------------------------------------------ helpers
const tests = [];
let cleanup;
const test = (name, fn) => tests.push({ name, fn });
const settle = async () => { for (let i = 0; i < 6; i++) await act(async () => new Promise((resolve) => setTimeout(resolve, 0))); };
const click = async (el) => { assert.ok(el, 'nothing to click'); await act(async () => el.click()); await settle(); };
const type = async (el, value) => {
  assert.ok(el, 'no field to type in');
  const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  await act(async () => el.dispatchEvent(new window.Event('input', { bubbles: true })));
  await settle();
};
const button = (label) => [...document.querySelectorAll('button')].find((el) => el.textContent.trim() === label);
const open = async (kind, props) => { cleanup = await mount(kind, props); await settle(); };
const serve = (routes) => {
  globalThis.__homeworkApi = {
    calls: [],
    handler: async (entry) => {
      const answer = routes[`${entry.method} ${entry.url}`];
      if (answer === undefined) return { data: {} };
      return { data: typeof answer === 'function' ? await answer(entry) : answer };
    },
  };
};
const calls = (method, url) => globalThis.__homeworkApi.calls.filter((entry) => entry.method === method && entry.url === url);
const writes = () => globalThis.__homeworkApi.calls.filter((entry) => entry.method !== 'GET');
const scoreField = () => document.querySelector('input[aria-label="Score"]');
const maxField = () => document.querySelector('input[aria-label="Maximum"]');
const feedbackField = () => document.querySelector('#homework-feedback');
const problem = () => document.querySelector('[data-testid="score-problem"]')?.textContent.trim() ?? null;
const sheetText = () => document.querySelector('[role="dialog"]')?.textContent ?? '';
const grade = async (score, max) => { await type(scoreField(), score); await type(maxField(), max); };

// ---------------------------------------------------------------- fixtures
const HOUR = 60 * 60 * 1000;
const at = (offset) => new Date(Date.now() + offset).toISOString();
const TUTOR_PROFILE = { id: 't-1', full_name: 'Tutor One', email: 't@hub.test' };
const URL_DETAIL = '/api/homework/hw-1/';
const URL_SCORE = '/api/homework/hw-1/score/';
// A homework as the API returns it (homework.serializers.HomeworkSerializer).
const homework = (extra = {}) => ({
  id: 'hw-1', session_id: 'ses-1',
  session: { id: 'ses-1', title: 'Real Numbers', start_time: at(-48 * HOUR), end_time: at(-47 * HOUR), status: 'attended' },
  student_id: 'stu-1', students: { full_name: 'Riya', student_code: 'EDP1' }, tutor_profile: TUTOR_PROFILE,
  status: 'submitted', assigned_by: null, assigned_by_profile: null, assigned_at: at(-48 * HOUR), submitted_at: at(-24 * HOUR),
  scored_by: null, scored_by_profile: null, scored_at: null, score: null, max_score: null, feedback: null,
  assignment: { url: 'https://hw.test/1', file: null }, submission: [], submission_visible: true,
  created_at: at(-48 * HOUR), updated_at: at(-HOUR),
  ...extra,
});
const scored = (score, max, extra = {}) => homework({
  status: 'scored', score, max_score: max, feedback: 'Good', scored_by: 't-1', scored_by_profile: TUTOR_PROFILE, scored_at: at(-HOUR), ...extra,
});
const TUTOR = { id: 't-1', role: 'TUTOR', permissions: ['accounts.view_tutored_homework', 'accounts.view_homework_submissions', 'accounts.score_homework'] };

// -------------------------------------------------------------------- tests
test('Rule: whole numbers, 0 <= score <= maximum <= 200 -- the backend\'s limits, with its reasons', () => {
  assert.equal(HOMEWORK_MAX_SCORE, 200);
  const cases = [
    [['0', '200'], null],
    [['200', '200'], null],
    [['0', '1'], null],
    [[' 7 ', ' 10 '], null],
    [['201', '201'], 'Maximum cannot be more than 200.'],
    [['1000000000', '1000000000'], 'Maximum cannot be more than 200.'],
    [['201', '200'], 'Score cannot exceed the maximum.'],
    [['11', '10'], 'Score cannot exceed the maximum.'],
    [['-1', '10'], 'Score cannot be negative.'],
    [['0', '0'], 'Maximum must be at least 1.'],
    [['1.5', '10'], 'Use whole numbers.'],
    [['', '10'], 'Enter both the score and the maximum.'],
    [['5', ''], 'Enter both the score and the maximum.'],
  ];
  for (const [[score, max], expected] of cases) assert.equal(homeworkScoreProblem(score, max), expected, `${score}/${max}`);
});

test('Grade: out-of-range values are explained and cannot be saved; 200/200 is sent and the result replaces the form', async () => {
  let saved = 0;
  serve({ [`GET ${URL_DETAIL}`]: { homework: homework() }, [`POST ${URL_SCORE}`]: { success: true, homework: scored(200, 200, { feedback: null }) } });
  await open('sheet', { homeworkId: 'hw-1', canScore: true, onSaved: () => { saved += 1; } });
  assert.equal(scoreField().getAttribute('max'), '200');
  assert.equal(maxField().getAttribute('max'), '200');
  assert.ok(button('Save Score').disabled, 'nothing entered yet');
  for (const [score, max, reason] of [
    ['201', '201', 'Maximum cannot be more than 200.'],
    ['1000000000', '1000000000', 'Maximum cannot be more than 200.'],
    ['201', '200', 'Score cannot exceed the maximum.'],
    ['-1', '10', 'Score cannot be negative.'],
    ['0', '0', 'Maximum must be at least 1.'],
  ]) {
    await grade(score, max);
    assert.equal(problem(), reason, `${score}/${max}`);
    assert.ok(button('Save Score').disabled, `${score}/${max} cannot be saved`);
  }
  assert.equal(writes().length, 0, 'nothing invalid reached the API');

  await grade('200', '200');
  assert.equal(problem(), null);
  assert.ok(!button('Save Score').disabled);
  await click(button('Save Score'));
  const [post] = calls('POST', URL_SCORE);
  assert.deepEqual([post.data.score, post.data.max_score], [200, 200]);
  assert.equal(saved, 1, 'the host refreshes its list');
  assert.ok(sheetText().includes('200/200'), 'the result is shown');
  assert.ok(!scoreField(), 'the form is gone');
  assert.ok(button('Edit score'), 'and the grade can be corrected');
});

test('Correct: Edit score opens the form prefilled; an unchanged or out-of-range correction cannot be saved; Save changes PATCHes the same homework', async () => {
  let saved = 0;
  serve({ [`GET ${URL_DETAIL}`]: { homework: scored(8, 10) }, [`PATCH ${URL_SCORE}`]: { success: true, homework: scored(9, 12) } });
  await open('sheet', { homeworkId: 'hw-1', canScore: true, onSaved: () => { saved += 1; } });
  assert.ok(sheetText().includes('8/10'));
  assert.ok(!scoreField(), 'a scored homework opens on its result');

  await click(button('Edit score'));
  assert.deepEqual([scoreField().value, maxField().value, feedbackField().value], ['8', '10', 'Good']);
  assert.ok(sheetText().includes('Correct the score'));
  assert.ok(button('Save changes').disabled, 'nothing changed yet');

  await grade('9', '201');
  assert.equal(problem(), 'Maximum cannot be more than 200.');
  assert.ok(button('Save changes').disabled);

  await grade('9', '12');
  assert.ok(!button('Save changes').disabled);
  await click(button('Save changes'));
  assert.equal(calls('POST', URL_SCORE).length, 0, 'a correction never grades again');
  const [patch] = calls('PATCH', URL_SCORE);
  assert.deepEqual(patch.data, { score: 9, max_score: 12, feedback: 'Good' });
  assert.equal(saved, 1);
  assert.ok(sheetText().includes('9/12'), 'the corrected result is shown');
  assert.ok(!scoreField());
  assert.ok(button('Edit score'), 'and can be corrected again');
});

test('Correct: clearing the feedback sends it blank; Cancel leaves the result untouched and sends nothing', async () => {
  serve({ [`GET ${URL_DETAIL}`]: { homework: scored(8, 10) }, [`PATCH ${URL_SCORE}`]: { success: true, homework: scored(8, 10, { feedback: null }) } });
  await open('sheet', { homeworkId: 'hw-1', canScore: true });
  await click(button('Edit score'));
  await grade('3', '4');
  await click(button('Cancel'));
  assert.equal(writes().length, 0);
  assert.ok(sheetText().includes('8/10'));
  assert.ok(!scoreField());

  await click(button('Edit score'));
  assert.deepEqual([scoreField().value, maxField().value], ['8', '10'], 'the form starts again from the stored grade');
  await type(feedbackField(), '');
  await click(button('Save changes'));
  assert.deepEqual(calls('PATCH', URL_SCORE)[0].data, { score: 8, max_score: 10, feedback: '' });
});

test('Correct: an API refusal is shown and the form stays open with what was typed', async () => {
  serve({
    [`GET ${URL_DETAIL}`]: { homework: scored(8, 10) },
    [`PATCH ${URL_SCORE}`]: () => { throw Object.assign(new Error('400'), { response: { status: 403, data: { error: 'Forbidden', message: 'x' } } }); },
  });
  await open('sheet', { homeworkId: 'hw-1', canScore: true });
  await click(button('Edit score'));
  await grade('9', '10');
  await click(button('Save changes'));
  assert.ok(sheetText().includes('Forbidden'));
  assert.equal(scoreField().value, '9');
  assert.ok(button('Save changes'));
});

test('No grader (a mentor): a scored homework shows its result with no Edit score; a submitted one awaits the tutor', async () => {
  serve({ [`GET ${URL_DETAIL}`]: { homework: scored(8, 10) } });
  await open('sheet', { homeworkId: 'hw-1', canScore: false });
  assert.ok(sheetText().includes('8/10'));
  assert.ok(!button('Edit score'));
  assert.ok(!scoreField());
  await cleanup();
  cleanup = null;

  serve({ [`GET ${URL_DETAIL}`]: { homework: homework() } });
  await open('sheet', { homeworkId: 'hw-1', canScore: false });
  assert.ok(sheetText().includes('Awaiting tutor review.'));
  assert.ok(!scoreField());
  assert.ok(!button('Save Score'));
});

test('/homework: a tutor corrects a scored homework from the Scored tab and the table shows the new score', async () => {
  let current = scored(8, 10);
  serve({
    'GET /api/homework/': () => ({ homework: [current] }),
    [`GET ${URL_DETAIL}`]: () => ({ homework: current }),
    [`PATCH ${URL_SCORE}`]: (entry) => {
      current = scored(entry.data.score, entry.data.max_score);
      return { success: true, homework: current };
    },
  });
  await open('page', { user: TUTOR });
  await click([...document.querySelectorAll('button')].find((el) => el.textContent.trim().startsWith('Scored')));
  const scoreCell = () => document.querySelector('tbody tr').children[5].textContent.trim();
  assert.equal(scoreCell(), '8/10');
  await click(button('View'));
  await click(button('Edit score'));
  await grade('9', '12');
  await click(button('Save changes'));
  assert.equal(calls('GET', '/api/homework/').length, 2, 'the list is read again after the correction');
  assert.equal(scoreCell(), '9/12');
});

test('Activity log: a correction reads "Homework score corrected" -- from X/Y to X/Y', () => {
  assert.equal(actionLabel('homework.correct_score'), 'Homework score corrected');
  assert.equal(
    describeActivity({ action: 'homework.correct_score', changes: { score: { old: 8, new: 9 }, max_score: { old: 10, new: 12 } } }),
    'Corrected the homework score from 8/10 to 9/12'
  );
  assert.equal(
    describeActivity({ action: 'homework.correct_score', changes: { score: { old: 8, new: 10 }, max_score: { old: 10, new: 10 } } }),
    'Corrected the homework score from 8/10 to 10/10'
  );
  assert.equal(describeActivity({ action: 'homework.correct_score', changes: {} }), 'Corrected the homework score');
});

test('Learn: the homework detail, Library -> Homework and the Scorecard show the score the API gives', async () => {
  serve({ [`GET ${URL_DETAIL}`]: { homework: scored(9, 12, { feedback: 'Well done' }) } });
  await open('learn-detail', { id: 'hw-1' });
  const detail = document.body.textContent;
  assert.ok(detail.includes('Your score'), 'the score card');
  assert.ok(detail.includes('9/12'), 'the corrected score');
  assert.ok(detail.includes('Well done'));
  await cleanup();
  cleanup = null;

  serve({});
  const session = { id: 'ses-1', title: 'Real Numbers', start_time: at(-48 * HOUR), homework_link: 'https://hw.test/1',
    homework: { id: 'hw-1', status: 'scored', score: 9, max_score: 12, submitted_at: at(-24 * HOUR) } };
  await open('learn-library', { sessions: [session] });
  await click(button('Homework'));
  assert.ok(document.body.textContent.includes('Scored 9/12'));
  assert.ok(document.querySelector('a[href="/homework/hw-1"]'), 'the row opens the homework');
  await cleanup();
  cleanup = null;

  await open('learn-scores', { entries: [{ id: 'hw-1', category: 'homework', label: 'Homework', score: 9, max_score: 12, pct: 75, scored_at: at(-HOUR) }] });
  assert.ok(document.body.textContent.includes('9/12 · 75%'));
});

// ---------------------------------------------------------------------- run
let failures = 0;
for (const { name, fn } of tests) {
  try { await fn(); console.log(`PASS ${name}`); }
  catch (err) { failures++; console.log(`FAIL ${name}: ${err.stack}`); }
  finally { if (cleanup) await cleanup(); cleanup = null; await settle(); document.body.innerHTML = ''; }
}
console.error = quiet;
console.log(`${tests.length - failures}/${tests.length} homework grading tests passed.`);
window.close(); process.exit(failures ? 1 : 0);
