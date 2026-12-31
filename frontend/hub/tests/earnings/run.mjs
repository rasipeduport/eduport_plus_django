// Tutor Earnings tests: the rupee figures as the Hub writes them, who is
// offered which page and sidebar item, a tutor's My Earnings showing their own
// figures and no administrator control, the Admin's overview and one tutor's
// page, and the actions there -- recording a payment once (its request key,
// the duplicate warning), voiding it, a tutor's own rates and the initial
// pricing -- rendered for real in jsdom (harness.jsx) with the API stood in
// for (api-stub.js). The backend decides; these check what is offered and sent.
//
//   npm run test:earnings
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
const bundle = path.join(tmpdir(), `hub-earnings-${process.pid}.mjs`);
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

const { mount, act, earnings, access, navigation, payments, activity, TEAM_ROLES, usesRefreshedDesign } = await import(pathToFileURL(bundle).href);

// ------------------------------------------------------------------ helpers
const tests = [];
let cleanup;
const test = (name, fn) => tests.push({ name, fn });
const settle = async () => { for (let i = 0; i < 6; i++) await act(async () => new Promise((resolve) => setTimeout(resolve, 0))); };
const click = async (el) => { assert.ok(el, 'nothing to click'); await act(async () => el.click()); await settle(); };
const text = () => document.body.textContent.replace(/\s+/g, ' ');
const buttons = (label) => [...document.querySelectorAll('button')].filter((el) => el.textContent.trim() === label);
const open = async (kind, props) => { cleanup = await mount(kind, props); await settle(); };
const refusal = (status, data) => Object.assign(new Error(`answered ${status}`), { response: { status, data } });
// The overview's list of payment requests, with none: what a test that is not about them is answered.
const NO_REQUESTS = { count: 0, page: 1, page_size: 10, results: [], totals: { PENDING_FINANCE: { count: 0, amount: '0.00' },
  UNDER_REVIEW: { count: 0, amount: '0.00' }, PAID: { count: 0, amount: '0.00' }, CANCELLED: { count: 0, amount: '0.00' } } };
const serve = (routes) => {
  globalThis.__earningsApi = {
    calls: [],
    handler: async (entry) => {
      const answer = routes[`${entry.method} ${entry.url}`];
      if (answer === undefined) return { data: entry.url === '/api/earnings/payment-requests/' ? NO_REQUESTS : {} };
      const value = typeof answer === 'function' ? answer(entry) : answer;
      if (value instanceof Error) throw value;
      return { data: value };
    },
  };
};
const calls = (method, url) => globalThis.__earningsApi.calls.filter((entry) => entry.method === method && entry.url === url);
const type = async (el, value) => {
  assert.ok(el, 'no field to type in');
  const proto = el.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
  Object.getOwnPropertyDescriptor(proto, 'value').set.call(el, value);
  await act(async () => el.dispatchEvent(new window.Event('input', { bubbles: true })));
  await settle();
};
const check = async (el) => { assert.ok(el, 'no checkbox'); await act(async () => el.click()); await settle(); };
// A row menu (Radix dropdown): opened from its trigger, its items as offered.
const menuItems = async (trigger) => {
  await act(async () => trigger.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
  await settle();
  return [...document.querySelectorAll('[role="menuitem"]')];
};

// ---------------------------------------------------------------- fixtures
const user = (role, permissions, extra = {}) => ({ id: `${role.toLowerCase()}-1`, role, permissions, full_name: role, ...extra });
const PROCESS_PERMS = ['accounts.view_tutor_earnings', 'accounts.process_tutor_payments', 'accounts.manage_tutor_bank_details'];
const ADMIN_PERMS = [...PROCESS_PERMS, 'accounts.request_tutor_payments', 'accounts.manage_tutor_rates', 'accounts.manage_tutor_payments',
  'accounts.correct_tutor_earnings', 'accounts.view_all_students', 'accounts.view_all_sessions', 'accounts.manage_team'];
const ADMIN = user('ADMIN', ADMIN_PERMS);
const TUTOR = user('TUTOR', ['accounts.view_own_earnings', 'accounts.view_staff_dashboard', 'accounts.view_tutored_sessions']);
// All Finance holds (backend accounts.permission_catalogue).
const FINANCE = user('FINANCE', PROCESS_PERMS);
const MENTOR = user('MENTOR', ['accounts.view_staff_dashboard', 'accounts.view_mentored_sessions', 'accounts.manage_session']);
const SUPERUSER = user('ADMIN', [...ADMIN_PERMS, 'accounts.view_own_earnings'], { is_superuser: true });
const TUTOR_ID = 'tutor-a';
const PERSON = { id: 'admin-1', name: 'Asha Admin' };
const STATUS = {
  currency: 'INR', activated_at: '2026-11-15T16:53:53+00:00', months: ['2026-12', '2026-11'],
  pricing: { started_at: '2026-11-20T05:00:00+00:00', started_by: PERSON },
  last_sync: { started_at: '2026-12-10T05:06:00+00:00', finished_at: '2026-12-10T05:06:01+00:00', status: 'SUCCEEDED', earned_count: 0, waiting_count: 0 },
};
const COUNTS = { diagnostic: 0, demo: 1, sessions: 1, session_hours: '1.50', classes: 2 };
const entry = (id, classType, extra) => ({ id, kind: 'EARNING', class_type: classType, source_id: `${id}-src`,
  class_start: '2026-11-25T10:30:00+00:00', class_end: '2026-11-25T12:00:00+00:00', month: '2026-11', reason: null,
  created_at: '2026-11-25T12:06:00+00:00', reverses_id: null, reversed: false, reversal: null,
  details: { student_name: 'Riya', started_at: '2026-11-25T10:31:00+00:00', completed_at: '2026-11-25T13:00:00+00:00' }, ...extra });
const ENTRIES = [
  entry('e-session', 'SESSION', { units: '1.50', unit: 'HOUR', rate: '450.00', amount: '675.00', rate_source: 'TUTOR', created_by: null }),
  entry('e-demo', 'DEMO', { units: '1.00', unit: 'CLASS', rate: '300.00', amount: '300.00', rate_source: 'GLOBAL', created_by: null }),
];
const payment = (id, extra) => ({ id, amount: '500.00', currency: 'INR', paid_on: '2026-12-05', method: 'ACCOUNT_TRANSFER',
  method_label: 'Account Transfer', reference: `UTR ${id}`, notes: '', recorded_at: '2026-12-05T06:00:00+00:00', voided: false,
  voided_at: null, void_reason: null, recorded_by: PERSON, voided_by: null, ...extra });
const breakdown = (admin) => [
  { class_type: 'DIAGNOSTIC', unit: 'CLASS', classes: 0, units: '0.00', amount: '0.00', lines: [] },
  { class_type: 'DEMO', unit: 'CLASS', classes: 1, units: '1.00', amount: '300.00', lines: [{ rate: '300.00', classes: 1, units: '1.00', amount: '300.00', ...(admin ? { rate_source: 'GLOBAL' } : {}) }] },
  { class_type: 'SESSION', unit: 'HOUR', classes: 1, units: '1.50', amount: '675.00', lines: [{ rate: '450.00', classes: 1, units: '1.50', amount: '675.00', ...(admin ? { rate_source: 'TUTOR' } : {}) }] },
];
const rates = (admin) => [['DIAGNOSTIC', 'CLASS', '300.00', 'GLOBAL', '300.00'], ['DEMO', 'CLASS', '300.00', 'GLOBAL', '300.00'], ['SESSION', 'HOUR', '450.00', 'TUTOR', '400.00']]
  .map(([classType, unit, amount, source, global]) => ({ class_type: classType, unit, amount, ...(admin ? { source, global_amount: global, effective_from: STATUS.activated_at } : {}) }));
// A tutor reads when pricing started and the sync last ran -- not who started it, or how the sync went.
const TUTOR_STATUS = { ...STATUS, pricing: { started_at: STATUS.pricing.started_at },
  last_sync: { started_at: STATUS.last_sync.started_at, finished_at: STATUS.last_sync.finished_at } };
const detail = (admin, extra = {}) => ({
  ...(admin ? STATUS : TUTOR_STATUS), period: { month: null },
  tutor: { id: TUTOR_ID, name: 'Tutor A', email: 'a@hub.test', active: true, is_tutor: true },
  summary: { earned: '975.00', paid: '500.00', outstanding: '475.00', balance_state: 'pending', earned_all_time: '975.00',
    paid_all_time: '500.00', payments: 1, voided_payments: 1, last_paid_on: '2026-12-05', ...COUNTS },
  breakdown: breakdown(admin), adjustments: '0.00', months_breakdown: [{ month: '2026-11', earned: '975.00', ...COUNTS }],
  rates: rates(admin),
  not_counted: [{ class_type: 'SESSION', source_id: 'ses-due', reason: 'NOTES_DUE', class_start: '2026-12-09T10:30:00+00:00',
    class_end: '2026-12-09T11:30:00+00:00', title: 'Algebra', student_name: 'Riya', student_id: 'stu-x' }],
  payments: [payment('pay-1'), payment('pay-0', { amount: '50.00', voided: true, voided_at: '2026-12-05T06:10:00+00:00', void_reason: 'Typed wrongly', voided_by: PERSON })]
    .map((row) => (admin ? row : (({ recorded_by: _r, voided_by: _v, ...rest }) => rest)(row))),
  ...(admin ? { own_rates: true, rate_history: { tutor: [], global: [] }, review: [] } : {}),
  ...extra,
});
const page = (results) => ({ count: results.length, page: 1, page_size: 25, results });
const OVERVIEW = {
  ...STATUS, period: { month: null },
  totals: { earned: '111425.00', paid: '82900.00', pending: '28525.00', overpaid: '0.00', tutors: 2, tutors_with_balance: 1, payments: 11, ...COUNTS },
  not_counted: { NOTES_DUE: 6, REPORT_DUE: 0, SLOT_NOT_ENDED: 1, BEING_ADDED: 0 },
  review_count: 1,
  tutors: [
    { id: TUTOR_ID, name: 'Tutor A', email: 'a@hub.test', active: true, ...COUNTS, earned: '27625.00', paid: '20000.00', outstanding: '7625.00', balance_state: 'pending', own_rates: true },
    { id: 'tutor-b', name: 'Tutor B', email: 'b@hub.test', active: true, diagnostic: 0, demo: 0, sessions: 0, session_hours: '0.00', classes: 0, earned: '0.00', paid: '0.00', outstanding: '0.00', balance_state: 'none', own_rates: false },
  ],
};
const DETAIL_URL = `/api/earnings/tutors/${TUTOR_ID}/`;

// ------------------------------------------------------------------ tests
test('Rupees as the Hub writes them: Indian grouping, paise only when there are some', () => {
  const { formatInr, countsLine, rateLabel, unitsLabel, balanceLabel, dayLabel, stampLabel } = earnings;
  assert.equal(formatInr('27625.00'), '₹27,625');
  assert.equal(formatInr('111425.00'), '₹1,11,425');
  assert.equal(formatInr('675.50'), '₹675.50');
  assert.equal(formatInr('-400.00'), '−₹400');
  assert.equal(formatInr('600.00', { signed: true }), '+₹600');
  assert.equal(formatInr(null), '—');
  assert.equal(countsLine(COUNTS), '0 Diagnostic · 1 Demo · 1 session · 1.5 payable hours');
  // Class times in India time, whatever the device's zone; a payment date as the calendar day it is.
  assert.equal(stampLabel('2026-11-30T18:45:00+00:00'), '1 Dec 2026, 12:15 AM');
  assert.equal(dayLabel('2026-12-05'), '5 Dec 2026');
  assert.equal(rateLabel('450.00', 'HOUR'), '₹450 / hour');
  assert.equal(rateLabel('300.00', 'CLASS'), '₹300 / class');
  assert.equal(unitsLabel('1.50', 'HOUR'), '1.5 h');
  assert.equal(balanceLabel('overpaid', '-450.00'), 'Overpaid ₹450');
  assert.deepEqual(earnings.PAYMENT_METHODS.map((m) => m.value), ['ACCOUNT_TRANSFER', 'UPI']);
});

test('Who opens what: Tutor Earnings for administrators, My Earnings for tutors, nothing for mentors', () => {
  const { canOpenPage } = access;
  assert.ok(canOpenPage(ADMIN, '/tutor-earnings'));
  assert.ok(!canOpenPage(ADMIN, '/my-earnings'));
  assert.ok(canOpenPage(TUTOR, '/my-earnings'));
  assert.ok(!canOpenPage(TUTOR, '/tutor-earnings'));
  assert.ok(!canOpenPage(MENTOR, '/tutor-earnings') && !canOpenPage(MENTOR, '/my-earnings'));
  // A superuser holds a tutor's permission too, but My Earnings is a tutor's page.
  assert.ok(canOpenPage(SUPERUSER, '/tutor-earnings') && !canOpenPage(SUPERUSER, '/my-earnings'));
  assert.equal(canOpenPage(TUTOR, '/hourly-earnings'), false, 'the old address is only a redirect now');
  const urls = (who) => navigation.workspaceFor(who).sections.flatMap((section) => section.items.map((item) => item.url));
  assert.ok(urls(TUTOR).includes('/my-earnings') && !urls(TUTOR).includes('/hourly-earnings'));
  assert.ok(urls(ADMIN).includes('/tutor-earnings'));
  const item = navigation.workspaceFor(ADMIN).sections.flatMap((section) => section.items).find((entry) => entry.url === '/tutor-earnings');
  assert.equal(item.badge, undefined, 'no longer Coming Soon');
});

test("My Earnings: the tutor's own figures, sessions and hours apart, and no administrator control", async () => {
  serve({ 'GET /api/earnings/me/': detail(false), 'GET /api/earnings/me/entries/': page(ENTRIES.map(({ rate_source: _s, created_by: _c, ...row }) => row)) });
  await open('mine');
  const shown = text();
  for (const words of ['₹975', '₹500', '₹475', 'Pending amount', '1 session · 1.5 payable hours', '₹450 / hour', 'Your current rates',
    'Completion due', 'Typed wrongly', 'How a class counts']) {
    assert.ok(shown.includes(words), `${words} in ${shown}`);
  }
  for (const words of ['Record payment', 'Void payment', 'Reverse earning', 'Add adjustment', 'Rate source', 'Global rate', 'Tutor rate',
    'Edit tutor rates', 'Asha Admin']) {
    assert.ok(!shown.includes(words), `no ${words}`);
  }
  assert.equal(document.querySelectorAll('button[aria-label^="Actions for"]').length, 0, 'no row actions');
  assert.ok(document.querySelector('a[href="/sessions?tab=needs_action"]'), 'a way to complete the sessions due');
  // Only ever the tutor's own endpoints, naming no tutor.
  const urls = globalThis.__earningsApi.calls.map((c) => c.url);
  assert.ok(urls.every((url) => url.startsWith('/api/earnings/me/')), urls.join(', '));
  assert.ok(globalThis.__earningsApi.calls.every((c) => !JSON.stringify(c.params || {}).includes('tutor')));
});

test('Admin overview: every tutor, balances, the not-counted note and what needs review', async () => {
  const item = { problem: 'TUTOR_CHANGED', entry: ENTRIES[1], tutor: { id: TUTOR_ID, name: 'Tutor A' },
    current: { tutor_id: 'tutor-b', class_start: ENTRIES[1].class_start, class_end: ENTRIES[1].class_end, eligible: false },
    current_tutor: { id: 'tutor-b', name: 'Tutor B' } };
  serve({ 'GET /api/earnings/overview/': OVERVIEW, 'GET /api/earnings/review/': { items: [item] },
    'POST /api/earnings/entries/e-demo/keep/': { success: true, review: { id: 'rev-2', entry_id: 'e-demo' } } });
  await open('overview', { user: ADMIN });
  const shown = text();
  for (const words of ['₹1,11,425', '₹82,900', '₹28,525', 'Tutor A', '₹7,625', 'Nothing earned yet', 'Tutor rate', 'Global rate',
    'Session hours', '6 completion due', '1 slot not over yet', 'Needs review']) {
    assert.ok(shown.includes(words), `${words} in ${shown}`);
  }
  assert.ok(document.querySelector(`a[href="/tutor-earnings/${TUTOR_ID}"]`));
  // The review list: reverse or keep as earned, each with its reason.
  await click(buttons('Needs review1')[0]);
  assert.ok(text().includes("now assigned to another tutor. It is now Tutor B's."), text());
  await click(buttons('Keep as earned…')[0]);
  await type(document.querySelector('#keep-reason'), 'Reassigned after the class; Tutor A taught it');
  await click(buttons('Keep as earned').at(-1));
  assert.deepEqual(calls('POST', '/api/earnings/entries/e-demo/keep/').map((c) => c.data),
    [{ reason: 'Reassigned after the class; Tutor A taught it', seen: { problem: item.problem, current: item.current } }]);
  assert.equal(calls('GET', '/api/earnings/review/').length, 2, 'the list reloads');
});

test('Admin overview before pricing: the initial rates are asked for, and start pricing once confirmed', async () => {
  const rates = { ...STATUS, pricing: null, rates: [], history: [], tutors: [{ id: TUTOR_ID, name: 'Tutor A', email: 'a@hub.test', active: true, own_rates: [] }] };
  serve({ 'GET /api/earnings/overview/': { ...OVERVIEW, pricing: null }, 'GET /api/earnings/rates/': rates,
    'POST /api/earnings/rates/initial/': { ...rates, pricing: STATUS.pricing } });
  await open('overview', { user: ADMIN });
  assert.ok(text().includes('Set the initial rates to start pricing'));
  await click(buttons('Set initial rates')[0]);
  const start = () => buttons('Start pricing')[0];
  assert.ok(start().disabled);
  await type(document.querySelector('#initial-DIAGNOSTIC'), '300');
  await type(document.querySelector('#initial-DEMO'), '300');
  await type(document.querySelector('#initial-SESSION'), '400.50');
  await check([...document.querySelectorAll('input[type="checkbox"]')].at(-1));
  assert.ok(start().disabled, 'every global rate first, Demo Conversion included');
  await check([...document.querySelectorAll('input[type="checkbox"]')].at(-1));
  await type(document.querySelector('#initial-DEMO_CONVERSION'), '450');
  assert.ok(start().disabled, 'pricing starts only once confirmed');
  await check([...document.querySelectorAll('input[type="checkbox"]')].at(-1));
  assert.ok(!start().disabled);
  await click(start());
  assert.deepEqual(calls('POST', '/api/earnings/rates/initial/').map((c) => c.data),
    [{ global: { DIAGNOSTIC: '300', DEMO: '300', SESSION: '400.50', DEMO_CONVERSION: '450' }, tutors: [], reason: '', confirm: true }]);
});

test('Tutor page: Record payment -- checked, reviewed, sent once with its key, and confirmed when it may be a duplicate', async () => {
  let attempts = 0;
  serve({
    [`GET ${DETAIL_URL}`]: detail(true),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    [`POST ${DETAIL_URL}payments/`]: (call) => {
      attempts += 1;
      if (!call.data.confirm_duplicate) return refusal(409, { code: 'POSSIBLE_DUPLICATE', error: 'A payment of ₹475.00 to Tutor A dated 5 Dec 2026 was already recorded by Asha Admin.' });
      return { success: true, created: true, payment: payment('pay-2', { amount: '475.00' }), outstanding: '0.00' };
    },
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  for (const words of ['Tutor-specific rates', 'Earnings by class type', 'Rate source', 'Recorded by', 'Asha Admin', 'Overrides the global ₹400 / hour']) {
    assert.ok(text().includes(words), words);
  }
  await click(buttons('Record payment')[0]);
  const amount = document.querySelector('#payment-amount');
  await type(amount, '500');
  await type(document.querySelector('#payment-reference'), 'NEFT N0362');
  await click(buttons('Review payment')[0]);
  assert.ok(text().includes('at most the ₹475 outstanding'), text());
  await type(document.querySelector('#payment-amount'), '475');
  await click(buttons('Review payment')[0]);
  assert.ok(text().includes('Record ₹475 for Tutor A?'), text());
  await click(buttons('Record payment').at(-1));
  assert.ok(text().includes('Possible duplicate'), text());
  assert.ok(buttons('Record payment').at(-1).disabled, 'confirmed as a separate payment first');
  // Confirmed, then changed: the changed payment is asked about afresh.
  await check([...document.querySelectorAll('[role="dialog"] input[type="checkbox"]')][0]);
  await click(buttons('Back')[0]);
  await type(document.querySelector('#payment-amount'), '470');
  await click(buttons('Review payment')[0]);
  assert.ok(!text().includes('Possible duplicate'), 'no confirmation carried over');
  await click(buttons('Record payment').at(-1));
  assert.ok(text().includes('Possible duplicate'), text());
  await check([...document.querySelectorAll('[role="dialog"] input[type="checkbox"]')][0]);
  await click(buttons('Record payment').at(-1));
  const sent = calls('POST', `${DETAIL_URL}payments/`).map((c) => c.data);
  assert.equal(attempts, 3);
  assert.deepEqual(sent.map((c) => c.confirm_duplicate), [false, false, true]);
  assert.ok(sent.every((c) => c.request_id === sent[0].request_id), 'one key for the dialog: never recorded twice');
  assert.match(sent[0].request_id, /^[0-9a-f-]{36}$/);
  assert.deepEqual({ ...sent[2], request_id: 'key', paid_on: 'today' },
    { request_id: 'key', amount: '470', paid_on: 'today', method: 'ACCOUNT_TRANSFER', reference: 'NEFT N0362', notes: '', confirm_duplicate: true });
});

test('Tutor page: void a payment with its reason; reverse an earning with its reason', async () => {
  serve({
    [`GET ${DETAIL_URL}`]: detail(true),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    'POST /api/earnings/payments/pay-1/void/': { success: true, payment: payment('pay-1', { voided: true }), outstanding: '975.00' },
    'POST /api/earnings/entries/e-session/reverse/': { success: true, entry: { ...ENTRIES[0], kind: 'REVERSAL', amount: '-675.00' } },
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  const voidTrigger = document.querySelector('button[aria-label="Actions for the payment of 5 Dec 2026"]');
  const [voidItem] = await menuItems(voidTrigger);
  assert.equal(voidItem.textContent.trim(), 'Void payment…');
  await click(voidItem);
  assert.ok(buttons('Void payment').at(-1).disabled, 'a reason first');
  await type(document.querySelector('#void-reason'), 'Typed the wrong amount');
  await click(buttons('Void payment').at(-1));
  assert.deepEqual(calls('POST', '/api/earnings/payments/pay-1/void/').map((c) => c.data), [{ reason: 'Typed the wrong amount' }]);

  const [reverseTrigger] = document.querySelectorAll('button[aria-label="Actions for this earning"]');
  const [reverseItem] = await menuItems(reverseTrigger);
  await click(reverseItem);
  await type(document.querySelector('#reverse-reason'), 'Taught by someone else');
  await click(buttons('Reverse earning').at(-1));
  assert.deepEqual(calls('POST', '/api/earnings/entries/e-session/reverse/').map((c) => c.data), [{ reason: 'Taught by someone else' }]);
});

test('Needs review: an earning kept as earned with its reason leaves the list; the tutor page offers keep and reverse', async () => {
  const item = { problem: 'TIMES_CHANGED', entry: ENTRIES[0], tutor: { id: TUTOR_ID, name: 'Tutor A' },
    current: { tutor_id: TUTOR_ID, class_start: '2026-11-25T10:30:00+00:00', class_end: '2026-11-25T12:30:00+00:00', eligible: true },
    current_tutor: { id: TUTOR_ID, name: 'Tutor A' } };
  let kept = false;
  serve({
    [`GET ${DETAIL_URL}`]: () => detail(true, { review: kept ? [] : [item] }),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    'POST /api/earnings/entries/e-session/keep/': (call) => {
      kept = true;
      return { success: true, review: { id: 'rev-1', entry_id: 'e-session', problem: item.problem, current: item.current,
        reason: call.data.reason, created_at: '2026-12-10T06:00:00+00:00', created_by: PERSON } };
    },
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  assert.ok(text().includes('1 earning needs review'), text());
  assert.ok(text().includes('rescheduled after it earned. It now reads 25 Nov 2026, 4:00 PM – 25 Nov 2026, 6:00 PM.'), text());
  assert.equal(buttons('Reverse earning…').length, 1);
  await click(buttons('Keep as earned…')[0]);
  assert.ok(text().includes('Keep ₹675 as earned for Tutor A?'), text());
  assert.ok(buttons('Keep as earned').at(-1).disabled, 'a reason first');
  await type(document.querySelector('#keep-reason'), 'The class ran two hours, as paid');
  await click(buttons('Keep as earned').at(-1));
  assert.deepEqual(calls('POST', '/api/earnings/entries/e-session/keep/').map((c) => c.data),
    [{ reason: 'The class ran two hours, as paid', seen: { problem: 'TIMES_CHANGED', current: item.current } }]);
  assert.ok(!text().includes('needs review'), 'gone from the list');
  assert.ok(text().includes('Kept as earned.'), text());
  await cleanup(); cleanup = null;

  // Without the corrections permission, the item is listed with no action.
  serve({ [`GET ${DETAIL_URL}`]: detail(true, { review: [item] }), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: user('ADMIN', ['accounts.view_tutor_earnings']), tutorId: TUTOR_ID });
  assert.ok(text().includes('1 earning needs review'));
  for (const label of ['Keep as earned…', 'Reverse earning…']) assert.equal(buttons(label).length, 0, label);
});

test('Needs review: a class changed since it was shown is not kept, and the tutor page is read again', async () => {
  const item = { problem: 'TIMES_CHANGED', entry: ENTRIES[0], tutor: { id: TUTOR_ID, name: 'Tutor A' },
    current: { tutor_id: TUTOR_ID, class_start: '2026-11-25T10:30:00+00:00', class_end: '2026-11-25T12:30:00+00:00', eligible: true },
    current_tutor: { id: TUTOR_ID, name: 'Tutor A' } };
  serve({
    [`GET ${DETAIL_URL}`]: detail(true, { review: [item] }),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    'POST /api/earnings/entries/e-session/keep/': () =>
      refusal(409, { code: 'REVIEW_CHANGED', error: 'This class changed since you opened it. Review it again.' }),
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Keep as earned…')[0]);
  await type(document.querySelector('#keep-reason'), 'Ran as paid');
  await click(buttons('Keep as earned').at(-1));
  assert.ok(text().includes('This class changed since you opened it. Review it again.'), text());
  assert.equal(calls('GET', DETAIL_URL).length, 2, 'the tutor page is read again');
});

// The tutor as the API names them on their page, with their Tutor ID.
const withTutorId = (extra = {}) => detail(true, { tutor: { ...detail(true).tutor, tutor_code: 'EPT0007' }, ...extra });
const dialogText = () => (document.querySelector('[role="dialog"]')?.textContent || '').replace(/\s+/g, ' ');
// Record Payment's line above the buttons while a field is highlighted.
const flaggedLine = () => dialogText().includes('Check the highlighted fields.');
const dialogButton = (label) => [...document.querySelectorAll('[role="dialog"] button')].find((el) => el.textContent.trim() === label);
// Whether a mouse press on `el` keeps the focus where it is (the press's default prevented).
const keepsFocus = (el) => {
  const press = new window.MouseEvent('mousedown', { bubbles: true, cancelable: true });
  el.dispatchEvent(press);
  return press.defaultPrevented;
};

test('Tutor page: an adjustment is confirmed -- tutor, type and amount -- before it deducts with its sign, month and reason', async () => {
  serve({
    [`GET ${DETAIL_URL}`]: withTutorId(),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    [`POST ${DETAIL_URL}adjustments/`]: (call) => ({ success: true,
      entry: { ...ENTRIES[0], id: 'adj-1', kind: 'ADJUSTMENT', amount: call.data.amount, reason: call.data.reason } }),
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  await check(document.querySelectorAll('input[name="adjustment-direction"]')[1]);
  await type(document.querySelector('#adjustment-amount'), '150.50');
  await type(document.querySelector('#adjustment-reason'), 'Class cut short by 20 minutes');
  await click(buttons('Review adjustment')[0]);
  // Nothing is saved yet: the second step shows the tutor, their ID, the type and the signed amount -- and only those.
  assert.equal(calls('POST', `${DETAIL_URL}adjustments/`).length, 0);
  for (const words of ['Confirm adjustment', 'Tutor A', 'EPT0007', 'Deduct from earnings', '−₹150.50']) {
    assert.ok(dialogText().includes(words), `${words}: ${dialogText()}`);
  }
  for (const words of ['Class cut short', 'Counts in', 'Reason']) assert.ok(!dialogText().includes(words), `${words} shown`);
  // Back keeps what was typed.
  await click(buttons('Back')[0]);
  assert.equal(document.querySelector('#adjustment-amount').value, '150.50');
  assert.equal(document.querySelector('#adjustment-reason').value, 'Class cut short by 20 minutes');
  assert.equal(calls('POST', `${DETAIL_URL}adjustments/`).length, 0);
  await click(buttons('Review adjustment')[0]);
  await click(buttons('Confirm adjustment')[0]);
  assert.deepEqual(calls('POST', `${DETAIL_URL}adjustments/`).map((c) => c.data),
    [{ amount: '-150.50', month: '2026-12', reason: 'Class cut short by 20 minutes', entry: null }]);
  assert.ok(text().includes('Adjustment of −₹150.50 added.'), text());
});

test('Tutor page: an adjustment above ₹10,000, of ₹0 or with a sign is refused on the form, and ₹10,000 is allowed', async () => {
  serve({ [`GET ${DETAIL_URL}`]: withTutorId(), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  await type(document.querySelector('#adjustment-reason'), 'Bonus');
  const amount = () => document.querySelector('#adjustment-amount');
  for (const [typed, message] of [
    ['10000.01', 'An adjustment can be at most ₹10,000.'],
    ['100000000', 'An adjustment can be at most ₹10,000.'],
    ['0', 'Enter an amount above ₹0.'],
    ['0.00', 'Enter an amount above ₹0.'],
    ['-500', 'Enter the amount without a minus sign.'],
    ['10,000', 'Enter the amount in rupees, such as 2500 or 2500.50.'],
    ['12.345', 'Enter the amount in rupees, such as 2500 or 2500.50.'],
    ['abc', 'Enter the amount in rupees, such as 2500 or 2500.50.'],
  ]) {
    await type(amount(), typed);
    assert.ok(byId('adjustment-amount-message').textContent.startsWith(message), `${typed}: under the amount: ${text()}`);
    assert.equal(amount().getAttribute('aria-invalid'), 'true', typed);
    assert.ok(flaggedLine(), `${typed}: said above the buttons`);
    assert.equal(buttons('Review adjustment')[0].disabled, true, typed);
  }
  await type(amount(), '10000');
  assert.ok(text().includes('Maximum adjustment: ₹10,000.'), text());
  assert.equal(amount().getAttribute('aria-invalid'), null);
  assert.ok(!flaggedLine(), 'corrected: no longer said');
  await click(buttons('Review adjustment')[0]);
  for (const words of ['Add to earnings', '+₹10,000', 'EPT0007']) assert.ok(dialogText().includes(words), `${words}: ${dialogText()}`);
  await click(buttons('Back')[0]);
  assert.equal(calls('POST', `${DETAIL_URL}adjustments/`).length, 0);
});

test('Tutor page: an adjustment reason left empty is said under it once the field is left, until one is entered', async () => {
  serve({ [`GET ${DETAIL_URL}`]: withTutorId(), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  const reason = () => byId('adjustment-reason');
  const review = () => buttons('Review adjustment')[0];
  await type(byId('adjustment-amount'), '500');
  assert.equal(fieldError('adjustment-reason'), null, 'not before the field is left');
  assert.ok(!flaggedLine());
  assert.ok(review().disabled);
  // Pressing Cancel or Close keeps the focus in the field: nothing is said that would move the button before the click.
  assert.ok(keepsFocus(dialogButton('Cancel')) && keepsFocus(dialogButton('Close')));
  assert.ok(!keepsFocus(byId('adjustment-amount')) && !keepsFocus(review()), 'any other press as before');
  await leave(reason());
  assert.equal(fieldError('adjustment-reason'), 'Enter a reason.');
  assert.ok(reason().parentElement.contains(byId('adjustment-reason-error')), 'under the reason, after its hint');
  assert.equal(reason().getAttribute('aria-invalid'), 'true');
  assert.equal(reason().getAttribute('aria-describedby'), 'adjustment-reason-error');
  assert.ok(flaggedLine(), 'said above the buttons');
  assert.ok(review().disabled);
  // The amount to correct as well: both highlighted, said once.
  await type(byId('adjustment-amount'), '0');
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 2);
  assert.equal(dialogText().split('Check the highlighted fields.').length - 1, 1);
  await type(byId('adjustment-amount'), '500');
  await type(reason(), 'Bonus');
  assert.equal(fieldError('adjustment-reason'), null, 'cleared as soon as a reason is entered');
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 0);
  assert.ok(!flaggedLine());
  assert.ok(!review().disabled);
  // Emptied again once left: said at once.
  await type(reason(), '   ');
  assert.equal(fieldError('adjustment-reason'), 'Enter a reason.');
  // Opened afresh: nothing said until the field is left again.
  await click(buttons('Cancel')[0]);
  await click(buttons('Add adjustment')[0]);
  assert.equal(fieldError('adjustment-reason'), null);
  assert.ok(!flaggedLine());
});

test('Tutor page: the click or key press that opens the confirmation never saves the adjustment', async () => {
  serve({ [`GET ${DETAIL_URL}`]: withTutorId(), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  await type(document.querySelector('#adjustment-amount'), '150');
  await type(document.querySelector('#adjustment-reason'), 'Bonus');
  const review = buttons('Review adjustment')[0];
  await click(review);
  // Confirm is a button of its own, not the Review button relabelled -- and the focus is on Back.
  const confirm = buttons('Confirm adjustment')[0];
  assert.notEqual(confirm, review);
  assert.equal(document.activeElement, buttons('Back')[0]);
  // The second click of a double-click, landing where Review was, sends nothing.
  await act(async () => confirm.dispatchEvent(new window.MouseEvent('click', { bubbles: true, detail: 2 })));
  await settle();
  assert.equal(calls('POST', `${DETAIL_URL}adjustments/`).length, 0);
  assert.ok(dialogText().includes('Confirm adjustment'), dialogText());
});

test('Tutor page: an adjustment amount the API refuses goes back to the form with its message', async () => {
  serve({
    [`GET ${DETAIL_URL}`]: withTutorId(),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    [`POST ${DETAIL_URL}adjustments/`]: () =>
      refusal(400, { code: 'INVALID_INPUT', field: 'amount', error: 'An adjustment can be at most ₹10,000.' }),
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  await type(document.querySelector('#adjustment-amount'), '500');
  await type(document.querySelector('#adjustment-reason'), 'Bonus');
  await click(buttons('Review adjustment')[0]);
  await click(buttons('Confirm adjustment')[0]);
  assert.equal(calls('POST', `${DETAIL_URL}adjustments/`).length, 1);
  assert.equal(document.querySelector('#adjustment-amount').value, '500');
  assert.ok(text().includes('An adjustment can be at most ₹10,000.'), text());
});

test("Tutor page: a deduction is at most the tutor's available earnings (earned − paid) -- within, exactly, beyond, none once overpaid", async () => {
  // ₹975 earned and ₹500 paid all time (the fixture's summary): ₹475 available.
  serve({
    [`GET ${DETAIL_URL}`]: withTutorId(),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    [`POST ${DETAIL_URL}adjustments/`]: (call) => ({ success: true,
      entry: { ...ENTRIES[0], id: 'adj-2', kind: 'ADJUSTMENT', amount: call.data.amount, reason: call.data.reason } }),
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  const amount = () => document.querySelector('#adjustment-amount');
  const message = () => document.querySelector('#adjustment-amount-message').textContent.trim();
  const direction = (index) => check(document.querySelectorAll('input[name="adjustment-direction"]')[index]);
  await type(document.querySelector('#adjustment-reason'), 'Correction');
  await direction(1);
  assert.equal(message(), "You can deduct up to ₹475 from the tutor's available unpaid earnings.");
  for (const [typed, allowed] of [['300', true], ['475', true], ['475.01', false], ['975', false]]) {
    await type(amount(), typed);
    assert.equal(buttons('Review adjustment')[0].disabled, !allowed, typed);
    assert.equal(amount().getAttribute('aria-invalid'), allowed ? null : 'true', typed);
    if (!allowed) assert.equal(message(), "This deduction exceeds the tutor's available earnings.", typed);
  }
  // Add to earnings is not limited by the earnings.
  await direction(0);
  assert.equal(message(), 'Maximum adjustment: ₹10,000.');
  assert.equal(buttons('Review adjustment')[0].disabled, false);
  // Exactly the available earnings, deducted through the confirmation.
  await direction(1);
  await type(amount(), '475');
  await click(buttons('Review adjustment')[0]);
  assert.ok(dialogText().includes('−₹475'), dialogText());
  await click(buttons('Confirm adjustment')[0]);
  assert.deepEqual(calls('POST', `${DETAIL_URL}adjustments/`).map((c) => c.data.amount), ['-475']);
  await cleanup(); cleanup = null;

  // A tutor already overpaid (earned − paid below zero): nothing can be deducted, and an addition still can be made.
  serve({ [`GET ${DETAIL_URL}`]: withTutorId({ summary: { ...detail(true).summary, outstanding: '-100.00', balance_state: 'overpaid' } }),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  await type(document.querySelector('#adjustment-reason'), 'Correction');
  await direction(1);
  await type(amount(), '');
  assert.equal(message(), "You can deduct up to ₹0 from the tutor's available unpaid earnings.");
  await type(amount(), '1');
  assert.equal(message(), "This deduction exceeds the tutor's available earnings.");
  assert.equal(buttons('Review adjustment')[0].disabled, true);
  await direction(0);
  assert.equal(buttons('Review adjustment')[0].disabled, false);
  assert.equal(calls('POST', `${DETAIL_URL}adjustments/`).length, 0);
  await cleanup(); cleanup = null;

  // ₹25,000 unpaid: one deduction still takes at most ₹10,000, and the hint says so.
  serve({ [`GET ${DETAIL_URL}`]: withTutorId({ summary: { ...detail(true).summary, outstanding: '25000.00' } }),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  await direction(1);
  assert.equal(message(), "You can deduct up to ₹10,000 from the tutor's available unpaid earnings.");
});

test('Tutor page: a deduction the API refuses on its amount goes back to the form, the message under the amount', async () => {
  // The earnings changed since the page was read: the API has the last word.
  serve({
    [`GET ${DETAIL_URL}`]: withTutorId(),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    [`POST ${DETAIL_URL}adjustments/`]: () => refusal(409, { code: 'EXCEEDS_EARNINGS', field: 'amount', available: '100.00',
      error: "This deduction exceeds the tutor's available earnings." }),
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Add adjustment')[0]);
  await check(document.querySelectorAll('input[name="adjustment-direction"]')[1]);
  await type(document.querySelector('#adjustment-amount'), '400');
  await type(document.querySelector('#adjustment-reason'), 'Correction');
  await click(buttons('Review adjustment')[0]);
  await click(buttons('Confirm adjustment')[0]);
  assert.equal(calls('POST', `${DETAIL_URL}adjustments/`).length, 1);
  assert.equal(document.querySelector('#adjustment-amount').value, '400');
  assert.equal(document.querySelector('#adjustment-amount-message').textContent.trim(), "This deduction exceeds the tutor's available earnings.");
  assert.equal(buttons('Review adjustment')[0].disabled, true);
  // A new amount clears it.
  await type(document.querySelector('#adjustment-amount'), '50');
  assert.equal(document.querySelector('#adjustment-amount-message').textContent.trim(), "You can deduct up to ₹475 from the tutor's available unpaid earnings.");
  assert.equal(buttons('Review adjustment')[0].disabled, false);
});

// ------------------------------------------------------- the rate reviews
// Global Rates and a tutor's own rates are saved only from their review: Review changes (or Enter in the form) sends
// nothing; Confirm new rates / Confirm tutor rates sends the changes.
const reviewRates = () => click(buttons('Review changes')[0]);
const confirmRates = (label) => click(buttons(label)[0]);
// The review's changes, a row a class type: its label, old → new as a screen reader reads it, the difference, who it reaches.
const reviewRows = () => [...(document.querySelector('ul[aria-label="Rate changes"]')?.children || [])]
  .map((row) => [...row.querySelectorAll('p')].map((p) => p.textContent.replace(/\s+/g, ' ').trim()));
// Enter in a field: the form submitted as the browser submits it.
const pressEnterIn = async (field) => { await act(async () => field.form.requestSubmit()); await settle(); };
// A tap on the overlay, outside an open dialog or sheet.
const tapOutside = async (slot) => {
  const overlay = document.querySelector(`[data-slot="${slot}"]`);
  for (const kind of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
    await act(async () => overlay.dispatchEvent(new window.MouseEvent(kind, { bubbles: true, cancelable: true, button: 0 })));
  }
  await settle();
};
const pressEscape = async () => {
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  await settle();
};
/** Hold every POST from now on until the returned `release` is called: a save under way. */
const holdPosts = () => {
  let open;
  const gate = new Promise((resolve) => { open = resolve; });
  const answer = globalThis.__earningsApi.handler;
  globalThis.__earningsApi.handler = async (entry) => { if (entry.method === 'POST') await gate; return answer(entry); };
  return async () => { await act(async () => open()); await settle(); };
};

test('Global rates: only a changed rate is sent, with its reason', async () => {
  const ratesData = { ...STATUS, history: [], tutors: [],
    rates: [['DIAGNOSTIC', 'CLASS', '300.00'], ['DEMO', 'CLASS', '300.00'], ['SESSION', 'HOUR', '400.00']]
      .map(([classType, unit, amount]) => ({ class_type: classType, unit, amount, effective_from: STATUS.activated_at })) };
  serve({ 'GET /api/earnings/overview/': OVERVIEW, 'GET /api/earnings/rates/': ratesData, 'POST /api/earnings/rates/': ratesData });
  await open('overview', { user: ADMIN });
  await click(buttons('Global rates')[0]);
  await type(document.querySelector('#global-SESSION'), '425');
  await type(document.querySelector('#global-reason'), 'Annual revision');
  await reviewRates();
  assert.equal(calls('POST', '/api/earnings/rates/').length, 0, 'the review sends nothing');
  await confirmRates('Confirm new rates');
  assert.deepEqual(calls('POST', '/api/earnings/rates/').map((c) => c.data), [{ rates: { SESSION: '425' }, reason: 'Annual revision' }]);
});

test("Tutor page: a tutor's own rates -- only what changed is sent, None for back to the global rate", async () => {
  serve({
    [`GET ${DETAIL_URL}`]: detail(true),
    [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
    [`POST ${DETAIL_URL}rates/`]: detail(true),
  });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Edit tutor rates')[0]);
  const review = () => buttons('Review changes')[0];
  assert.ok(review().disabled, 'nothing changed yet');
  await check(document.querySelector('input[name="rate-SESSION"]'));  // Global for Normal Sessions
  await check([...document.querySelectorAll('input[name="rate-DEMO"]')][1]);  // a Demo rate of their own
  await type(document.querySelector('input[aria-label="Demo tutor rate in rupees"]'), '350');
  assert.ok(review().disabled, 'a reason first');
  await type(document.querySelector('#tutor-rates-reason'), 'Senior tutor');
  await click(review());
  assert.equal(calls('POST', `${DETAIL_URL}rates/`).length, 0, 'the review sends nothing');
  await confirmRates('Confirm tutor rates');
  assert.deepEqual(calls('POST', `${DETAIL_URL}rates/`).map((c) => c.data), [{ rates: { DEMO: '350', SESSION: null }, reason: 'Senior tutor' }]);
});

const rateVersion = (id, classType, unit, amount, effectiveFrom, extra = {}) => ({ id, class_type: classType, unit, amount,
  tutor_id: null, effective_from: effectiveFrom, initial: false, reason: '', created_at: effectiveFrom, created_by: PERSON, ...extra });
const INITIAL_AT = '2026-11-20T05:00:00+00:00';
const RATE_HISTORY = {
  tutor: [
    rateVersion('t-3', 'SESSION', 'HOUR', '250.00', '2026-12-09T13:30:00+00:00', { tutor_id: TUTOR_ID, reason: 'Senior tutor' }),
    rateVersion('t-2', 'SESSION', 'HOUR', null, '2026-12-01T05:00:00+00:00', { tutor_id: TUTOR_ID, reason: 'Trial over' }),
    rateVersion('t-1', 'DEMO', 'CLASS', '350.00', '2026-11-25T05:00:00+00:00', { tutor_id: TUTOR_ID, reason: 'Strong demos' }),
  ],
  global: [
    // Saved after the tutor's own ₹250: the newest Normal Session version, but not what this tutor is paid.
    rateVersion('g-6', 'SESSION', 'HOUR', '220.00', '2026-12-10T05:00:00+00:00', { reason: 'Mid-year revision' }),
    rateVersion('g-5', 'SESSION', 'HOUR', '200.00', '2026-11-28T05:00:00+00:00', { reason: 'Annual revision' }),
    rateVersion('g-4', 'DEMO_CONVERSION', 'CONVERSION', '450.00', INITIAL_AT, { initial: true, reason: 'Initial rates' }),
    rateVersion('g-3', 'SESSION', 'HOUR', '400.00', INITIAL_AT, { initial: true, reason: 'Initial rates' }),
    rateVersion('g-2', 'DEMO', 'CLASS', '300.00', INITIAL_AT, { initial: true, reason: 'Initial rates' }),
    rateVersion('g-1', 'DIAGNOSTIC', 'CLASS', '300.00', INITIAL_AT, { initial: true, reason: 'Initial rates', created_by: null }),
  ],
};
// The rates in effect now, as the API reads them from that history.
const RATES_NOW = [
  { class_type: 'DIAGNOSTIC', unit: 'CLASS', amount: '300.00', source: 'GLOBAL', global_amount: '300.00', effective_from: INITIAL_AT },
  { class_type: 'DEMO', unit: 'CLASS', amount: '350.00', source: 'TUTOR', global_amount: '300.00', effective_from: '2026-11-25T05:00:00+00:00' },
  { class_type: 'SESSION', unit: 'HOUR', amount: '250.00', source: 'TUTOR', global_amount: '220.00', effective_from: '2026-12-09T13:30:00+00:00' },
  { class_type: 'DEMO_CONVERSION', unit: 'CONVERSION', amount: '450.00', source: 'GLOBAL', global_amount: '450.00', effective_from: INITIAL_AT },
];

test('Tutor page: the rate history opens in its own dialog -- a section per rate type, the rate in effect, what changed -- and closes every way', async () => {
  serve({ [`GET ${DETAIL_URL}`]: withTutorId({ rate_history: RATE_HISTORY, rates: RATES_NOW }), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  // The rates card keeps the rates and a single row for the history -- no history in it.
  assert.ok(text().includes('Overrides the global ₹220 / hour'), text());
  for (const words of ['Senior tutor', 'Trial over', 'Back to the global rate', 'back to the global rate', 'Initial pricing',
    'initial pricing', 'keep the rate stored with them', 'Current rate', 'Rate changed']) {
    assert.ok(!text().includes(words), `no ${words} on the page`);
  }
  assert.ok(![...document.querySelectorAll('details summary')].some((s) => s.textContent.includes('Rate history')), 'no expandable history in the card');
  const row = () => buttons('Rate history')[0];
  assert.equal(row().getAttribute('aria-haspopup'), 'dialog');

  const dialog = () => document.querySelector('[role="dialog"]');
  await click(row());
  assert.ok(dialog(), 'the history opens in a dialog');
  assert.equal(dialog().querySelector('h2').textContent, 'Rate history');
  assert.ok(dialogText().includes('Tutor A · Tutor ID EPT0007'), dialogText());
  // A section per rate type, the most recently changed first; those changed since the initial rates are open.
  const sections = () => [...dialog().querySelectorAll('section')];
  const toggle = (label) => sections().map((s) => s.querySelector('h3 button')).find((b) => b.textContent.startsWith(label));
  assert.deepEqual(sections().map((s) => s.querySelector('h3').textContent),
    ['Normal Sessions5 changes', 'Demo2 changes', 'Diagnostic1 change', 'Demo Conversion1 change']);
  assert.deepEqual(sections().map((s) => s.querySelector('h3 button').getAttribute('aria-expanded')), ['true', 'true', 'false', 'false']);
  const entries = (label) => {
    const list = document.getElementById(toggle(label).getAttribute('aria-controls'));
    return list ? [...list.children].map((li) => li.textContent.replace(/\s+/g, ' ')) : [];
  };
  const has = (line, words) => words.forEach((w) => assert.ok(line.includes(w), `${w} in ${line}`));
  const lacks = (line, words) => words.forEach((w) => assert.ok(!line.includes(w), `no ${w} in ${line}`));
  const session = entries('Normal Sessions');
  assert.equal(session.length, 5, 'every version, newest first');
  // The newest version is a global change the tutor's own rate overrides: not current, and nothing changed for them.
  has(session[0], ['₹220 / hour', 'Global rate', `${earnings.stampLabel('2026-12-10T05:00:00+00:00')}`, 'By Asha Admin', 'Reason: Mid-year revision',
    'Not applied to this tutor: their own rate was in effect.']);
  lacks(session[0], ['Current rate', 'Rate changed']);
  assert.equal([...session, ...entries('Demo')].filter((line) => line.includes('Not applied')).length, 1, 'only where their own rate overrode it');
  has(session[1], ['₹250 / hour', 'Current rate', 'Tutor rate', earnings.stampLabel('2026-12-09T13:30:00+00:00'), 'By Asha Admin',
    'Reason: Senior tutor', 'Rate changed: ₹200 / hour → ₹250 / hour']);
  has(session[2], ['Back to the global rate', 'Tutor rate', 'Reason: Trial over']);
  lacks(session[2], ['Current rate', 'Rate changed']);
  has(session[3], ['₹200 / hour', 'Global rate', 'Reason: Annual revision', 'Rate changed: ₹400 / hour → ₹200 / hour']);
  has(session[4], ['₹400 / hour', 'Global rate', 'Initial pricing', 'Reason: Initial rates']);
  lacks(session[4], ['Current rate', 'Rate changed']);
  assert.equal(session.filter((line) => line.includes('Current rate')).length, 1);
  const demo = entries('Demo');
  assert.equal(demo.length, 2);
  has(demo[0], ['₹350 / class', 'Current rate', 'Tutor rate', 'Reason: Strong demos', 'Rate changed: ₹300 / class → ₹350 / class']);
  has(demo[1], ['₹300 / class', 'Global rate', 'Initial pricing']);
  // A closed section opens on its header, and closes again.
  assert.deepEqual(entries('Diagnostic'), []);
  await click(toggle('Diagnostic'));
  assert.equal(toggle('Diagnostic').getAttribute('aria-expanded'), 'true');
  const [diagnostic] = entries('Diagnostic');
  has(diagnostic, ['₹300 / class', 'Current rate', 'Global rate', 'Initial pricing', 'Reason: Initial rates']);
  lacks(diagnostic, ['By ', 'Rate changed']);  // who saved it, only where it is known
  await click(toggle('Demo Conversion'));
  has(entries('Demo Conversion')[0], ['₹450 / converted Demo', 'Current rate']);
  await click(toggle('Normal Sessions'));
  assert.equal(entries('Normal Sessions').length, 0, 'closed again');
  assert.ok(dialog().querySelector('[role="note"]').textContent.includes('Earned classes and conversions keep the rate stored with them.'));

  // The X button.
  await click(buttons('Close')[0]);
  assert.ok(dialog() === null, 'closed by its X');
  assert.ok(document.activeElement === row(), 'focus is back on the history row');
  // Escape.
  await click(row());
  assert.ok(dialog());
  assert.equal(toggle('Normal Sessions').getAttribute('aria-expanded'), 'true', 'opened afresh');
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  await settle();
  assert.ok(dialog() === null, 'closed by Escape');
  // A click outside it.
  await click(row());
  assert.ok(dialog());
  // Radix acts on a whole click outside (pointer down, then the click), as a real one is.
  const overlay = document.querySelector('[data-slot="dialog-overlay"]');
  for (const kind of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
    await act(async () => overlay.dispatchEvent(new window.MouseEvent(kind, { bubbles: true, cancelable: true, button: 0 })));
  }
  await settle();
  assert.ok(dialog() === null, 'closed by a click outside it');
  assert.equal(calls('GET', DETAIL_URL).length, 1, 'only read once: the history is what the page already has');
});

test('Tutor page: a rate history with nothing in it says so', async () => {
  serve({ [`GET ${DETAIL_URL}`]: withTutorId(), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Rate history')[0]);
  assert.ok(dialogText().includes('No rates have been set yet.'), dialogText());
  assert.equal(document.querySelector('[role="dialog"]').querySelectorAll('li').length, 0);
});

test('Tutor page actions follow their own permissions; nothing to pay while nothing is owed', async () => {
  serve({ [`GET ${DETAIL_URL}`]: detail(true), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: user('ADMIN', ['accounts.view_tutor_earnings']), tutorId: TUTOR_ID });
  for (const label of ['Record payment', 'Add adjustment', 'Edit tutor rates']) assert.equal(buttons(label).length, 0, label);
  assert.equal(document.querySelectorAll('button[aria-label^="Actions for"]').length, 0, 'no row actions');
  await cleanup(); cleanup = null;

  const paid = detail(true, { summary: { ...detail(true).summary, outstanding: '0.00', balance_state: 'paid' } });
  serve({ [`GET ${DETAIL_URL}`]: paid, [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  assert.ok(buttons('Record payment').every((el) => el.disabled), 'Record payment waits for an outstanding balance');
  await cleanup(); cleanup = null;

  // A former tutor is still paid what they are owed, but has no rates to change.
  const former = detail(true, { tutor: { ...detail(true).tutor, active: false, is_tutor: false } });
  serve({ [`GET ${DETAIL_URL}`]: former, [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  for (const label of ['Edit tutor rates', 'Edit']) assert.equal(buttons(label).length, 0, label);
  assert.ok(buttons('Record payment').some((el) => !el.disabled), 'still paid');
  assert.ok(text().includes('All time · 1 payment · 1 voided, not counted'), text());
});

// -------------------------------------------------------- Demo conversion
const CONVERSION_ENTRY = entry('e-conv', 'DEMO_CONVERSION', {
  source_id: 'sale-1', units: '1.00', unit: 'CONVERSION', rate: '350.00', amount: '150.00', rate_source: 'GLOBAL',
  created_by: null, month: '2026-12', converts_id: 'e-demo',
  details: { sale_id: 'sale-1', student_name: 'Riya', student_code: 'EDP00051', converted_at: '2026-12-04T12:00:00+00:00', demo_amount: '300.00',
    conversion_rate: '350.00', incentive: '50.00', final_amount: '350.00', is_redemo: false },
});
const CONVERTED_DEMO = { ...ENTRIES[1], conversion: { id: 'e-conv', amount: '150.00', month: '2026-12', converted_at: '2026-12-04T12:00:00+00:00', reversed: false } };
const CONVERTED_COUNTS = { ...COUNTS, conversions: 1, demo_earned: '300.00', conversion_earned: '150.00' };
const conversionDetail = (admin) => detail(admin, {
  summary: { ...detail(admin).summary, earned: '1125.00', ...CONVERTED_COUNTS },
  breakdown: [...breakdown(admin), { class_type: 'DEMO_CONVERSION', unit: 'CONVERSION', classes: 1, units: '1.00', amount: '150.00',
    lines: [{ rate: '350.00', classes: 1, units: '1.00', amount: '150.00', ...(admin ? { rate_source: 'GLOBAL' } : {}) }] }],
  months_breakdown: [{ month: '2026-12', earned: '150.00', ...COUNTS, demo: 0, sessions: 0, session_hours: '0.00', classes: 0,
    conversions: 1, demo_earned: '0.00', conversion_earned: '150.00' }, { month: '2026-11', earned: '975.00', ...COUNTS }],
  rates: [...rates(admin), { class_type: 'DEMO_CONVERSION', unit: 'CONVERSION', amount: '350.00',
    ...(admin ? { source: 'GLOBAL', global_amount: '350.00', effective_from: STATUS.activated_at } : {}) }],
  // A tutor reads no source for a conversion: its sale is an administrator's.
  not_counted: [['sale-2', 'Kabir'], ['sale-3', 'Meera']].map(([sale, student]) => ({ class_type: 'DEMO_CONVERSION',
    source_id: admin ? sale : null, reason: 'WAITING_FOR_DEMO', class_start: '2026-12-09T10:30:00+00:00',
    class_end: '2026-12-09T11:30:00+00:00', title: null, student_name: student, is_redemo: true, converted_at: '2026-12-09T11:00:00+00:00' })),
});
// The ledger as a tutor reads it: no rate source or author, and no sale on a conversion line.
const asTutor = (row) => {
  const { rate_source: _s, created_by: _c, ...rest } = row;
  if (rest.class_type !== 'DEMO_CONVERSION') return rest;
  const { sale_id: _sale, ...details } = rest.details;
  return { ...rest, source_id: null, details };
};

test('Demo conversion as the Hub writes it: per converted Demo, apart from the class count', () => {
  const { rateLabel, unitsLabel, countsLine, whyItCounts, classTypeLabel, unitPhrase, CLASS_TYPES } = earnings;
  assert.deepEqual(CLASS_TYPES.map((t) => t.value), ['DIAGNOSTIC', 'DEMO', 'SESSION', 'DEMO_CONVERSION']);
  assert.equal(rateLabel('350.00', 'CONVERSION'), '₹350 / converted Demo');
  assert.equal(unitsLabel('2.00', 'CONVERSION'), '2 conversions');
  assert.equal(unitPhrase('CONVERSION'), 'per converted Demo');
  assert.equal(classTypeLabel('DEMO_CONVERSION', { singular: true }), 'Demo conversion');
  assert.equal(countsLine(CONVERTED_COUNTS), '0 Diagnostic · 1 Demo · 1 session · 1.5 payable hours · 1 converted');
  assert.equal(whyItCounts(CONVERSION_ENTRY), 'Enrolled 4 Dec 2026, 5:30 PM · Demo earned ₹300 → ₹350 converted');
});

test('Admin overview: the Demo conversions -- Demos, conversions, what each earned -- and a Converted column', async () => {
  serve({ 'GET /api/earnings/overview/': { ...OVERVIEW, totals: { ...OVERVIEW.totals, ...CONVERTED_COUNTS },
    tutors: [{ ...OVERVIEW.tutors[0], ...CONVERTED_COUNTS, conversions: 3 }, OVERVIEW.tutors[1]] } });
  await open('overview', { user: ADMIN });
  const shown = text();
  for (const words of ['Demo conversions', 'Eligible Demos', 'Converted Demos', 'Demo earnings', '₹300', 'Conversion incentives', '+₹150',
    'Total earnings', '₹1,11,425', 'Converted', '1 session · 1.5 payable hours · 1 converted']) {
    assert.ok(shown.includes(words), `${words} in ${shown}`);
  }
  const headers = [...document.querySelectorAll('th')].map((th) => th.textContent.trim());
  const at = headers.indexOf('Converted');
  assert.ok(at > headers.indexOf('Demo'), headers.join(' | '));
  const cells = [...document.querySelectorAll('tbody tr')][0].querySelectorAll('td');
  assert.equal(cells[at].textContent.trim(), '3');
});

test('Tutor page: the Demo Conversion row, the conversion in the ledger, and a converted Demo marked as such', async () => {
  serve({ [`GET ${DETAIL_URL}`]: conversionDetail(true), [`GET ${DETAIL_URL}entries/`]: page([CONVERSION_ENTRY, CONVERTED_DEMO, ENTRIES[0]]),
    'POST /api/earnings/entries/e-demo/reverse/': { success: true, entry: { ...CONVERTED_DEMO, kind: 'REVERSAL', amount: '-300.00' } } });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  const shown = text();
  for (const words of ['Demo Conversion', '₹350 / converted Demo', '1 conversion', '+₹150', 'Demo conversion',
    'Enrolled 4 Dec 2026, 5:30 PM · Demo earned ₹300 → ₹350 converted', 'Converted', 'Waiting for its Demo', 'Kabir',
    'In all, for a converted Demo', 'Conversions']) {
    assert.ok(shown.includes(words), `${words} in ${shown}`);
  }
  // The class total leaves the conversion out: 1 Demo + 1 session.
  const footer = document.querySelector('table[aria-label="Earnings by class type"] tfoot tr');
  assert.equal(footer.querySelectorAll('td')[1].textContent.trim(), '2');
  // Reversing a converted Demo says its conversion is a line of its own.
  const triggers = document.querySelectorAll('button[aria-label="Actions for this earning"]');
  const [item] = await menuItems(triggers[1]);
  await click(item);
  assert.ok(text().includes('This Demo converted (+₹150). Its conversion is a separate line'), text());
});

test("Tutor page: a tutor's own Demo Conversion rate -- global, or their own amount -- sent with the others", async () => {
  serve({ [`GET ${DETAIL_URL}`]: conversionDetail(true), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES), [`POST ${DETAIL_URL}rates/`]: conversionDetail(true) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Edit tutor rates')[0]);
  assert.ok(text().includes('Demo Conversion · per converted Demo'), text());
  assert.equal(document.querySelectorAll('input[name="rate-DEMO_CONVERSION"]').length, 2, 'global or tutor rate');
  await check([...document.querySelectorAll('input[name="rate-DEMO_CONVERSION"]')][1]);
  await type(document.querySelector('input[aria-label="Demo Conversion tutor rate in rupees"]'), '400');
  await type(document.querySelector('#tutor-rates-reason'), 'Strong converter');
  await reviewRates();
  assert.equal(calls('POST', `${DETAIL_URL}rates/`).length, 0, 'the review sends nothing');
  await confirmRates('Confirm tutor rates');
  assert.deepEqual(calls('POST', `${DETAIL_URL}rates/`).map((c) => c.data), [{ rates: { DEMO_CONVERSION: '400' }, reason: 'Strong converter' }]);
});

test('Global rates: a Demo Conversion rate not set yet may stay blank, and is sent once entered', async () => {
  const ratesData = { ...STATUS, history: [], tutors: [],
    rates: [['DIAGNOSTIC', 'CLASS', '300.00'], ['DEMO', 'CLASS', '300.00'], ['SESSION', 'HOUR', '400.00'], ['DEMO_CONVERSION', 'CONVERSION', null]]
      .map(([classType, unit, amount]) => ({ class_type: classType, unit, amount, effective_from: amount ? STATUS.activated_at : null })) };
  serve({ 'GET /api/earnings/overview/': OVERVIEW, 'GET /api/earnings/rates/': ratesData, 'POST /api/earnings/rates/': ratesData });
  await open('overview', { user: ADMIN });
  await click(buttons('Global rates')[0]);
  assert.ok(text().includes('Not set yet'), text());
  assert.equal(document.querySelector('#global-DEMO_CONVERSION').getAttribute('aria-invalid'), null, 'blank is fine while it is not set');
  await type(document.querySelector('#global-SESSION'), '425');
  await type(document.querySelector('#global-reason'), 'Annual revision');
  assert.ok(!buttons('Review changes')[0].disabled, 'another rate changes without it');
  await type(document.querySelector('#global-DEMO_CONVERSION'), '350');
  await reviewRates();
  assert.equal(calls('POST', '/api/earnings/rates/').length, 0, 'the review sends nothing');
  await confirmRates('Confirm new rates');
  assert.deepEqual(calls('POST', '/api/earnings/rates/').map((c) => c.data),
    [{ rates: { SESSION: '425', DEMO_CONVERSION: '350' }, reason: 'Annual revision' }]);
});

// ------------------------------------------------ the rate forms' own checks
// Global Rates, a tutor's own rates and the initial pricing check a rate as the API does (earnings.rates: rupees to
// the paisa, above ₹0, at most MAX_RATE -- ₹10,000 -- when newly set or changed; a Demo Conversion at least the Demo
// it pairs with) before Save, under the field -- and put a refusal of the API under the field it names.
const RATE_MAX_MESSAGE = 'A rate can be at most ₹10,000.';
const RATE_LIMIT_HINT = 'Maximum rate: ₹10,000.';
const byId = (id) => document.getElementById(id);
const fieldError = (id) => byId(`${id}-error`)?.textContent.trim() ?? null;
// The message sits right under its field: after the input, or after the row the input is in.
const underField = (id) => [byId(id).nextElementSibling, byId(id).parentElement.nextElementSibling].includes(byId(`${id}-error`));
const leave = async (el) => { await act(async () => el.dispatchEvent(new window.FocusEvent('focusout', { bubbles: true }))); await settle(); };
const globalRates = (extra = {}) => ({ ...STATUS, history: [], tutors: [],
  rates: [['DIAGNOSTIC', 'CLASS', '300.00'], ['DEMO', 'CLASS', '300.00'], ['SESSION', 'HOUR', '400.00'], ['DEMO_CONVERSION', 'CONVERSION', '450.00']]
    .map(([classType, unit, amount]) => ({ class_type: classType, unit, amount, effective_from: STATUS.activated_at })), ...extra });
const openGlobalRates = async (ratesData, post = ratesData) => {
  serve({ 'GET /api/earnings/overview/': OVERVIEW, 'GET /api/earnings/rates/': ratesData, 'POST /api/earnings/rates/': post });
  await open('overview', { user: ADMIN });
  await click(buttons('Global rates')[0]);
};
const openTutorRates = async (answer, post) => {
  serve({ [`GET ${DETAIL_URL}`]: answer, [`GET ${DETAIL_URL}entries/`]: page(ENTRIES), [`POST ${DETAIL_URL}rates/`]: post });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Edit tutor rates')[0]);
};
/** Choose `name` for the initial pricing's tutor row `index`, as the keyboard opens its dropdown. */
const chooseTutor = async (index, name) => {
  const trigger = byId(`initial-tutor-${index}`);
  trigger.focus();
  await act(async () => trigger.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
  await settle();
  await click([...document.querySelectorAll('[role="option"]')].find((el) => el.textContent.trim() === name));
};

test('Global rates: each rate checked as the API checks it -- its format, above ₹0, at most ₹10,000 -- under its field, Review changes off meanwhile', async () => {
  await openGlobalRates(globalRates());
  const review = () => buttons('Review changes')[0];
  // One line says the maximum, as the adjustment form says its own; each rate field points to it.
  assert.equal(byId('global-rates-limit').textContent.trim(), RATE_LIMIT_HINT);
  assert.equal(byId('global-SESSION').getAttribute('aria-describedby'), 'global-rates-limit');
  await type(byId('global-reason'), 'Annual revision');
  for (const [value, message] of [
    ['10000.01', RATE_MAX_MESSAGE],
    ['10001', RATE_MAX_MESSAGE],
    ['100000000', RATE_MAX_MESSAGE],
    ['10000.001', 'Rates go to the paisa at most (two decimals).'],
    ['10,000', 'Enter the rate in rupees, such as 450 or 450.50.'],
    ['0', 'Enter a rate above ₹0.'],
    ['0.00', 'Enter a rate above ₹0.'],
    ['-5', 'Enter a rate above ₹0.'],
    ['12.345', 'Rates go to the paisa at most (two decimals).'],
    ['1e3', 'Enter the rate in rupees, such as 450 or 450.50.'],
    ['abc', 'Enter the rate in rupees, such as 450 or 450.50.'],
  ]) {
    await type(byId('global-SESSION'), value);
    assert.equal(fieldError('global-SESSION'), message, value);
    assert.ok(underField('global-SESSION'), `${value}: under the field`);
    assert.equal(byId('global-SESSION').getAttribute('aria-invalid'), 'true', value);
    assert.equal(byId('global-SESSION').getAttribute('aria-describedby'), 'global-SESSION-error global-rates-limit', value);
    assert.ok(review().disabled, `${value}: not sent`);
  }
  for (const value of ['10000', '10000.00']) {
    await type(byId('global-SESSION'), value);
    assert.equal(fieldError('global-SESSION'), null, `${value}: the maximum itself is a rate`);
    assert.ok(!review().disabled, value);
  }
  // A rate in effect cannot be removed: said once the field is left, Review changes off before that.
  await type(byId('global-SESSION'), '');
  assert.ok(review().disabled);
  assert.equal(fieldError('global-SESSION'), null, 'not while still in the field');
  await leave(byId('global-SESSION'));
  assert.equal(fieldError('global-SESSION'), 'Enter a rate in rupees.');
  await type(byId('global-SESSION'), '425');
  assert.equal(fieldError('global-SESSION'), null);
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 0);
  await click(review());
  assert.equal(calls('POST', '/api/earnings/rates/').length, 0, 'the review sends nothing');
  await confirmRates('Confirm new rates');
  assert.deepEqual(calls('POST', '/api/earnings/rates/').map((c) => c.data), [{ rates: { SESSION: '425' }, reason: 'Annual revision' }]);
});

test('Global rates: Demo Conversion at least Demo -- the global pair, and each current tutor whose own rate pairs with it', async () => {
  await openGlobalRates(globalRates({ tutors: [
    { id: TUTOR_ID, name: 'Tutor A', email: 'a@hub.test', active: true, own_rates: [{ class_type: 'DEMO', amount: '400.00' }] },
    { id: 'tutor-b', name: 'Tutor B', email: 'b@hub.test', active: true, own_rates: [{ class_type: 'SESSION', amount: '500.00' }] },
    { id: 'tutor-gone', name: 'Former Tutor', email: 'f@hub.test', active: false, own_rates: [{ class_type: 'DEMO', amount: '900.00' }] },
  ] }));
  const review = () => buttons('Review changes')[0];
  await type(byId('global-reason'), 'Revision');
  await type(byId('global-DEMO_CONVERSION'), '250');
  assert.equal(fieldError('global-DEMO_CONVERSION'), 'The Demo Conversion rate (₹250) must be at least the Demo rate (₹300).');
  assert.ok(underField('global-DEMO_CONVERSION'));
  assert.ok(review().disabled);
  // A Demo raised above the Demo Conversion: the same rule, under Demo Conversion as the API names it.
  await type(byId('global-DEMO_CONVERSION'), '450');
  await type(byId('global-DEMO'), '500');
  assert.equal(fieldError('global-DEMO_CONVERSION'), 'The Demo Conversion rate (₹450) must be at least the Demo rate (₹500).');
  assert.equal(fieldError('global-DEMO'), null);
  assert.ok(review().disabled);
  await type(byId('global-DEMO'), '300');
  // Tutor A's own Demo (₹400) pairs with the global Demo Conversion; Tutor B's own Normal Sessions rate pairs nothing.
  await type(byId('global-DEMO_CONVERSION'), '350');
  assert.equal(fieldError('global-DEMO_CONVERSION'), 'For Tutor A: the Demo Conversion rate (₹350) must be at least the Demo rate (₹400).');
  assert.ok(review().disabled);
  // Equal is enough; a former tutor's own rate no longer holds a change back (as in the API).
  await type(byId('global-DEMO_CONVERSION'), '400');
  assert.equal(fieldError('global-DEMO_CONVERSION'), null);
  assert.ok(!review().disabled);
  await click(review());
  assert.equal(calls('POST', '/api/earnings/rates/').length, 0, 'the review sends nothing');
  await confirmRates('Confirm new rates');
  assert.deepEqual(calls('POST', '/api/earnings/rates/').map((c) => c.data), [{ rates: { DEMO_CONVERSION: '400' }, reason: 'Revision' }]);
});

test('Global rates: a refusal of the API at Confirm -- a field it names back on the form, under it and focused, until that changes; any other stays on the review, and Confirm tries again', async () => {
  const conversion = 'For Tutor C: the Demo Conversion rate (₹460) must be at least the Demo rate (₹500).';
  const answers = [
    refusal(400, { error: conversion, code: 'INVALID_RATE', field: 'rates.DEMO_CONVERSION' }),
    refusal(400, { error: 'Say why this is being done.', code: 'INVALID_INPUT', field: 'reason' }),
    refusal(409, { error: 'Pricing has not started yet. Set the initial rates first.', code: 'PRICING_NOT_STARTED' }),
    globalRates(),
  ];
  await openGlobalRates(globalRates(), () => answers.shift());
  const review = () => buttons('Review changes')[0];
  const confirm = () => buttons('Confirm new rates')[0];
  await type(byId('global-DEMO_CONVERSION'), '460');
  await type(byId('global-reason'), 'Revision');
  await click(review());
  await click(confirm());
  assert.equal(confirm(), undefined, 'back on the form');
  assert.equal(fieldError('global-DEMO_CONVERSION'), conversion);
  assert.equal(byId('global-DEMO_CONVERSION').getAttribute('aria-invalid'), 'true');
  assert.equal(document.activeElement, byId('global-DEMO_CONVERSION'), 'the field refused is focused, so in view');
  assert.equal(text().split(conversion).length - 1, 1, 'said once, under the field');
  assert.equal(byId('global-reason').value, 'Revision', 'the form as it was');
  await type(byId('global-DEMO_CONVERSION'), '500');
  assert.equal(fieldError('global-DEMO_CONVERSION'), null, 'a change clears it');
  await click(review());
  await click(confirm());
  assert.equal(fieldError('global-reason'), 'Say why this is being done.');
  assert.equal(document.activeElement, byId('global-reason'));
  await click(review());
  await click(confirm());
  // A refusal of no field: said on the review, which stays, and Confirm tries again.
  assert.ok(byId('global-review-title'), 'still on the review');
  assert.ok(text().includes('Pricing has not started yet. Set the initial rates first.'), text());
  assert.ok(!confirm().disabled);
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 0);
  await click(confirm());
  assert.equal(calls('POST', '/api/earnings/rates/').length, 4);
  assert.deepEqual(calls('POST', '/api/earnings/rates/').at(-1).data, { rates: { DEMO_CONVERSION: '500' }, reason: 'Revision' });
  assert.ok(!text().includes('Pricing has not started yet'), 'saved: the message goes with the review');
});
test("Tutor page: a tutor's own rates checked as the API checks them -- the maximum, blank, their pair as it resolves -- under each rate", async () => {
  // Their own Normal Sessions ₹450; the global Diagnostic ₹300, Demo ₹300 and Demo Conversion ₹350.
  await openTutorRates(conversionDetail(true), conversionDetail(true));
  const review = () => buttons('Review changes')[0];
  assert.equal(byId('tutor-rates-limit').textContent.trim(), RATE_LIMIT_HINT);
  assert.equal(byId('tutor-rate-SESSION').getAttribute('aria-describedby'), 'tutor-rates-limit');
  await type(byId('tutor-rates-reason'), 'Senior tutor');
  for (const [value, message] of [['10000.01', RATE_MAX_MESSAGE], ['100000000', RATE_MAX_MESSAGE], ['0', 'Enter a rate above ₹0.'],
    ['12.345', 'Rates go to the paisa at most (two decimals).'], ['-5', 'Enter a rate above ₹0.'],
    ['abc', 'Enter the rate in rupees, such as 450 or 450.50.']]) {
    await type(byId('tutor-rate-SESSION'), value);
    assert.equal(fieldError('tutor-rate-SESSION'), message, value);
    assert.ok(underField('tutor-rate-SESSION'), `${value}: under the rate`);
    assert.equal(byId('tutor-rate-SESSION').getAttribute('aria-invalid'), 'true', value);
    assert.ok(flaggedLine(), `${value}: said above the buttons`);
    assert.ok(review().disabled, `${value}: not sent`);
  }
  await type(byId('tutor-rate-SESSION'), '10000');
  assert.equal(fieldError('tutor-rate-SESSION'), null, 'the maximum itself is a rate');
  assert.ok(!flaggedLine(), 'corrected: no longer said');
  assert.ok(!review().disabled);
  await type(byId('tutor-rate-SESSION'), '450');
  // Their own Demo Conversion below the global Demo (₹300) they are on.
  await check([...document.querySelectorAll('input[name="rate-DEMO_CONVERSION"]')][1]);
  await type(byId('tutor-rate-DEMO_CONVERSION'), '250');
  assert.equal(fieldError('tutor-rate-DEMO_CONVERSION'), 'The Demo Conversion rate (₹250) must be at least the Demo rate (₹300).');
  assert.ok(review().disabled);
  await type(byId('tutor-rate-DEMO_CONVERSION'), '400');
  assert.ok(!review().disabled);
  // A Demo rate of their own: blank until entered, said once the field is left.
  await check([...document.querySelectorAll('input[name="rate-DEMO"]')][1]);
  assert.equal(fieldError('tutor-rate-DEMO'), null);
  assert.ok(review().disabled);
  await leave(byId('tutor-rate-DEMO'));
  assert.equal(fieldError('tutor-rate-DEMO'), 'Enter a rate in rupees.');
  // Their Demo above their Demo Conversion: under Demo Conversion, as the API puts it.
  await type(byId('tutor-rate-DEMO'), '500');
  assert.equal(fieldError('tutor-rate-DEMO'), null);
  assert.equal(fieldError('tutor-rate-DEMO_CONVERSION'), 'The Demo Conversion rate (₹400) must be at least the Demo rate (₹500).');
  assert.ok(review().disabled);
  await type(byId('tutor-rate-DEMO'), '400');
  assert.equal(fieldError('tutor-rate-DEMO_CONVERSION'), null);
  assert.ok(!review().disabled);
  await click(review());
  assert.equal(calls('POST', `${DETAIL_URL}rates/`).length, 0, 'the review sends nothing');
  await confirmRates('Confirm tutor rates');
  assert.deepEqual(calls('POST', `${DETAIL_URL}rates/`).map((c) => c.data), [{ rates: { DEMO: '400', DEMO_CONVERSION: '400' }, reason: 'Senior tutor' }]);
});

test('Tutor page: a tutor rates reason left empty is said under it once the field is left, until one is entered', async () => {
  await openTutorRates(detail(true), detail(true));
  const reason = () => byId('tutor-rates-reason');
  const review = () => buttons('Review changes')[0];
  await type(byId('tutor-rate-SESSION'), '500');
  assert.equal(fieldError('tutor-rates-reason'), null, 'not before the field is left');
  assert.ok(!flaggedLine());
  assert.ok(review().disabled);
  // Pressing Cancel or Close keeps the focus in the field: nothing is said that would move the button before the click.
  assert.ok(keepsFocus(dialogButton('Cancel')) && keepsFocus(dialogButton('Close')));
  assert.ok(!keepsFocus(byId('tutor-rate-SESSION')) && !keepsFocus(review()), 'any other press as before');
  await leave(reason());
  assert.equal(fieldError('tutor-rates-reason'), 'Enter a reason.');
  assert.ok(underField('tutor-rates-reason'));
  assert.equal(reason().getAttribute('aria-invalid'), 'true');
  assert.ok(flaggedLine(), 'said above the buttons');
  assert.ok(review().disabled);
  // A rate to correct as well: both highlighted, said once.
  await type(byId('tutor-rate-SESSION'), '0');
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 2);
  assert.equal(dialogText().split('Check the highlighted fields.').length - 1, 1);
  await type(byId('tutor-rate-SESSION'), '500');
  await type(reason(), 'Revision');
  assert.equal(fieldError('tutor-rates-reason'), null, 'cleared as soon as a reason is entered');
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 0);
  assert.ok(!flaggedLine());
  // The review and its confirmation as before: nothing sent until Confirm.
  await click(review());
  assert.ok(!flaggedLine(), 'not on the review');
  assert.equal(calls('POST', `${DETAIL_URL}rates/`).length, 0);
  await confirmRates('Confirm tutor rates');
  assert.deepEqual(calls('POST', `${DETAIL_URL}rates/`).map((c) => c.data), [{ rates: { SESSION: '500' }, reason: 'Revision' }]);
});

test("Tutor page: a tutor's own Demo against the global Demo Conversion they are on -- said in its section, Review changes off", async () => {
  await openTutorRates(conversionDetail(true), conversionDetail(true));
  await type(byId('tutor-rates-reason'), 'Senior tutor');
  await check([...document.querySelectorAll('input[name="rate-DEMO"]')][1]);
  await type(byId('tutor-rate-DEMO'), '400');
  assert.equal(fieldError('tutor-rate-DEMO_CONVERSION'), 'The Demo Conversion rate (₹350) must be at least the Demo rate (₹400).',
    'on the global Demo Conversion, with no field of its own: said in its section');
  assert.ok(byId('tutor-rate-DEMO_CONVERSION-error').closest('fieldset').textContent.includes('Demo Conversion'));
  assert.ok(buttons('Review changes')[0].disabled);
  await type(byId('tutor-rate-DEMO'), '350');
  assert.equal(fieldError('tutor-rate-DEMO_CONVERSION'), null);
  assert.ok(!buttons('Review changes')[0].disabled);
});

test('Tutor page: a refusal of the API at Confirm on a tutor rate or the reason goes back to the form, under that field, focused; a change clears it', async () => {
  const answers = [
    refusal(400, { error: 'Normal Session: That amount is too large.', code: 'INVALID_RATE', field: 'rates.SESSION' }),
    refusal(400, { error: 'Say why this is being done.', code: 'INVALID_INPUT', field: 'reason' }),
  ];
  await openTutorRates(detail(true), () => answers.shift());
  const review = () => buttons('Review changes')[0];
  const confirm = () => buttons('Confirm tutor rates')[0];
  await type(byId('tutor-rate-SESSION'), '500');
  await type(byId('tutor-rates-reason'), 'Revision');
  await click(review());
  await click(confirm());
  assert.equal(confirm(), undefined, 'back on the form');
  assert.equal(fieldError('tutor-rate-SESSION'), 'Normal Session: That amount is too large.');
  assert.equal(document.activeElement, byId('tutor-rate-SESSION'), 'the rate refused is focused');
  assert.equal(text().split('That amount is too large').length - 1, 1, 'said once, under the rate');
  assert.equal(byId('tutor-rates-reason').value, 'Revision', 'the form as it was');
  await type(byId('tutor-rate-SESSION'), '510');
  assert.equal(fieldError('tutor-rate-SESSION'), null, 'a change clears it');
  await click(review());
  await click(confirm());
  assert.equal(fieldError('tutor-rates-reason'), 'Say why this is being done.');
  assert.equal(document.activeElement, byId('tutor-rates-reason'));
  assert.ok(review(), 'the dialog stays open');
});
test('Initial pricing: every rate checked as the API checks it -- global and tutor rates, each pair -- and a refusal under its field', async () => {
  const ratesData = { ...STATUS, pricing: null, rates: [], history: [], tutors: [
    { id: TUTOR_ID, name: 'Tutor A', email: 'a@hub.test', active: true, own_rates: [] },
    { id: 'tutor-b', name: 'Tutor B', email: 'b@hub.test', active: true, own_rates: [] },
  ] };
  const answers = [
    refusal(400, { error: 'Normal Session: That amount is too large.', code: 'INVALID_RATE', field: 'tutors.0.rates.SESSION' }),
    refusal(400, { error: 'Demo: That amount is too large.', code: 'INVALID_RATE', field: 'global.DEMO' }),
  ];
  serve({ 'GET /api/earnings/overview/': { ...OVERVIEW, pricing: null }, 'GET /api/earnings/rates/': ratesData,
    'POST /api/earnings/rates/initial/': () => answers.shift() });
  await open('overview', { user: ADMIN });
  await click(buttons('Set initial rates')[0]);
  const start = () => buttons('Start pricing')[0];
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 0, 'nothing said before anything is entered');
  assert.equal(byId('initial-rates-limit').textContent.trim(), RATE_LIMIT_HINT);
  assert.equal(byId('initial-DEMO').getAttribute('aria-describedby'), 'initial-rates-limit');
  await leave(byId('initial-DIAGNOSTIC'));
  assert.equal(fieldError('initial-DIAGNOSTIC'), 'Enter a rate in rupees.', 'a global rate left blank');
  assert.ok(underField('initial-DIAGNOSTIC'));
  await type(byId('initial-DIAGNOSTIC'), '300');
  await type(byId('initial-DEMO'), '300');
  for (const value of ['10000.01', '100000000']) {
    await type(byId('initial-SESSION'), value);
    assert.equal(fieldError('initial-SESSION'), RATE_MAX_MESSAGE, value);
  }
  await type(byId('initial-SESSION'), '10000');
  assert.equal(fieldError('initial-SESSION'), null, 'the maximum itself is a rate');
  await type(byId('initial-SESSION'), '400');
  await type(byId('initial-DEMO_CONVERSION'), '250');
  assert.equal(fieldError('initial-DEMO_CONVERSION'), 'The Demo Conversion rate (₹250) must be at least the Demo rate (₹300).');
  await type(byId('initial-DEMO_CONVERSION'), '450');
  assert.equal(fieldError('initial-DEMO_CONVERSION'), null);
  // Two tutors: Tutor A with no rate entered (so not sent), Tutor B with rates of their own.
  await click(buttons('Add tutor rate')[0]);
  await click(buttons('Add tutor rate')[0]);
  await chooseTutor(0, 'Tutor A');
  await chooseTutor(1, 'Tutor B');
  await check([...document.querySelectorAll('input[type="checkbox"]')].at(-1));
  assert.ok(!start().disabled);
  await type(byId('initial-tutor-1-SESSION'), '10000.01');
  assert.equal(fieldError('initial-tutor-1-SESSION'), RATE_MAX_MESSAGE);
  assert.equal(byId('initial-tutor-1-SESSION').getAttribute('aria-describedby'), 'initial-tutor-1-SESSION-error initial-rates-limit');
  assert.ok(underField('initial-tutor-1-SESSION'));
  assert.ok(start().disabled);
  await type(byId('initial-tutor-1-SESSION'), '450');
  // Tutor B's own Demo above the global Demo Conversion (₹450): their pair, under their Demo Conversion.
  await type(byId('initial-tutor-1-DEMO'), '500');
  assert.equal(fieldError('initial-tutor-1-DEMO_CONVERSION'), 'The Demo Conversion rate (₹450) must be at least the Demo rate (₹500).');
  assert.equal(fieldError('initial-DEMO_CONVERSION'), null, 'the global pair is fine');
  assert.ok(start().disabled);
  await type(byId('initial-tutor-1-DEMO_CONVERSION'), '500');
  assert.equal(fieldError('initial-tutor-1-DEMO_CONVERSION'), null);
  assert.ok(!start().disabled);
  // The API counts only the tutors sent: its tutors.0 is Tutor B, on the second row.
  await click(start());
  assert.deepEqual(calls('POST', '/api/earnings/rates/initial/')[0].data.tutors,
    [{ tutor: 'tutor-b', rates: { SESSION: '450', DEMO: '500', DEMO_CONVERSION: '500' } }]);
  assert.equal(fieldError('initial-tutor-1-SESSION'), 'Normal Session: That amount is too large.');
  assert.equal(fieldError('initial-tutor-0-SESSION'), null);
  assert.equal(document.activeElement, byId('initial-tutor-1-SESSION'));
  await click(start());
  assert.equal(fieldError('initial-DEMO'), 'Demo: That amount is too large.');
  assert.equal(document.activeElement, byId('initial-DEMO'));
  assert.equal(fieldError('initial-tutor-1-SESSION'), null, 'the earlier refusal went with the new attempt');
});

test('Global rates: a rate in effect above ₹10,000 (set before the limit) stays as it is and holds nothing back; a change of it is held to ₹10,000', async () => {
  const above = { SESSION: '12000.00', DEMO: '11000.00', DEMO_CONVERSION: '12000.00' };
  const ratesData = globalRates();
  ratesData.rates = ratesData.rates.map((row) => ({ ...row, amount: above[row.class_type] ?? row.amount }));
  await openGlobalRates(ratesData);
  const review = () => buttons('Review changes')[0];
  assert.equal(byId('global-SESSION').value, '12000');
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 0, 'nothing said of the rates in effect');
  await type(byId('global-reason'), 'Revision');
  await type(byId('global-DIAGNOSTIC'), '350');
  assert.ok(!review().disabled, 'another rate changes beside them');
  // The same amount again is no change; any other amount above ₹10,000 is refused; lowering it is fine.
  for (const value of ['12000', '12000.00']) {
    await type(byId('global-SESSION'), value);
    assert.equal(fieldError('global-SESSION'), null, value);
  }
  await type(byId('global-SESSION'), '12500');
  assert.equal(fieldError('global-SESSION'), RATE_MAX_MESSAGE);
  assert.ok(review().disabled);
  await type(byId('global-SESSION'), '9000');
  assert.equal(fieldError('global-SESSION'), null);
  // A Demo above ₹10,000 still pairs: a Demo Conversion changed below it is refused.
  await type(byId('global-DEMO_CONVERSION'), '10000');
  assert.equal(fieldError('global-DEMO_CONVERSION'), 'The Demo Conversion rate (₹10,000) must be at least the Demo rate (₹11,000).');
  assert.ok(review().disabled);
  await type(byId('global-DEMO_CONVERSION'), '12000');
  assert.equal(fieldError('global-DEMO_CONVERSION'), null, 'back as it is');
  assert.ok(!review().disabled);
  await click(review());
  assert.equal(calls('POST', '/api/earnings/rates/').length, 0, 'the review sends nothing');
  await confirmRates('Confirm new rates');
  assert.deepEqual(calls('POST', '/api/earnings/rates/').map((c) => c.data), [{ rates: { DIAGNOSTIC: '350', SESSION: '9000' }, reason: 'Revision' }]);
});

test("Tutor page: a tutor's own rate above ₹10,000 stays as it is; a change of it, or a global rate above ₹10,000 taken as their own, is refused", async () => {
  // Their own Normal Sessions ₹12,000; the global Demo Conversion ₹12,000 they are on -- both set before the limit.
  const answer = detail(true, { rates: [
    { class_type: 'DIAGNOSTIC', unit: 'CLASS', amount: '300.00', source: 'GLOBAL', global_amount: '300.00', effective_from: STATUS.activated_at },
    { class_type: 'DEMO', unit: 'CLASS', amount: '300.00', source: 'GLOBAL', global_amount: '300.00', effective_from: STATUS.activated_at },
    { class_type: 'SESSION', unit: 'HOUR', amount: '12000.00', source: 'TUTOR', global_amount: '400.00', effective_from: STATUS.activated_at },
    { class_type: 'DEMO_CONVERSION', unit: 'CONVERSION', amount: '12000.00', source: 'GLOBAL', global_amount: '12000.00', effective_from: STATUS.activated_at },
  ] });
  await openTutorRates(answer, answer);
  const review = () => buttons('Review changes')[0];
  assert.equal(byId('tutor-rate-SESSION').value, '12000');
  assert.equal(fieldError('tutor-rate-SESSION'), null);
  assert.equal(document.querySelectorAll('[aria-invalid="true"]').length, 0, 'nothing said of the rates in effect');
  await type(byId('tutor-rates-reason'), 'Senior tutor');
  await check([...document.querySelectorAll('input[name="rate-DEMO"]')][1]);
  await type(byId('tutor-rate-DEMO'), '350');
  assert.ok(!review().disabled, 'another rate changes beside theirs');
  await type(byId('tutor-rate-SESSION'), '12001');
  assert.equal(fieldError('tutor-rate-SESSION'), RATE_MAX_MESSAGE);
  assert.ok(review().disabled);
  await type(byId('tutor-rate-SESSION'), '12000');
  assert.equal(fieldError('tutor-rate-SESSION'), null, 'the same amount again is no change');
  // The global ₹12,000 taken as a rate of their own is a new rate: held to ₹10,000.
  await check([...document.querySelectorAll('input[name="rate-DEMO_CONVERSION"]')][1]);
  await type(byId('tutor-rate-DEMO_CONVERSION'), '12000');
  assert.equal(fieldError('tutor-rate-DEMO_CONVERSION'), RATE_MAX_MESSAGE);
  assert.ok(review().disabled);
  await check([...document.querySelectorAll('input[name="rate-DEMO_CONVERSION"]')][0]);
  assert.equal(fieldError('tutor-rate-DEMO_CONVERSION'), null, 'back on the global rate');
  assert.ok(!review().disabled);
  await click(review());
  assert.equal(calls('POST', `${DETAIL_URL}rates/`).length, 0, 'the review sends nothing');
  await confirmRates('Confirm tutor rates');
  assert.deepEqual(calls('POST', `${DETAIL_URL}rates/`).map((c) => c.data), [{ rates: { DEMO: '350' }, reason: 'Senior tutor' }]);
});

test('Global rates: Review changes sends nothing -- only the rates that change, old → new with the difference, who each reaches, the reason -- and Back keeps everything', async () => {
  const url = '/api/earnings/rates/';
  await openGlobalRates(globalRates({
    // Demo Conversion not set yet: its review reads "Not set".
    rates: globalRates().rates.map((row) => (row.class_type === 'DEMO_CONVERSION' ? { ...row, amount: null, effective_from: null } : row)),
    tutors: [
      { id: TUTOR_ID, name: 'Tutor A', email: 'a@hub.test', active: true, own_rates: [{ class_type: 'DEMO', amount: '400.00' }] },
      { id: 'tutor-b', name: 'Tutor B', email: 'b@hub.test', active: true, own_rates: [{ class_type: 'SESSION', amount: '500.00' }] },
      { id: 'tutor-c', name: 'Tutor C', email: 'c@hub.test', active: true, own_rates: [] },
      { id: 'tutor-gone', name: 'Former Tutor', email: 'f@hub.test', active: false, own_rates: [{ class_type: 'SESSION', amount: '900.00' }] },
    ],
  }));
  await type(byId('global-SESSION'), '425');
  await type(byId('global-DEMO_CONVERSION'), '450');
  await type(byId('global-reason'), 'Annual revision');
  // Enter in a field opens the review, as Review changes does.
  await pressEnterIn(byId('global-SESSION'));
  assert.equal(calls('POST', url).length, 0, 'the review sends nothing');
  assert.equal(byId('global-review-title').textContent, 'Change 2 global rates?');
  assert.equal(byId('global-SESSION'), null, 'the form gives way to the review');
  const shown = byId('global-review-title').closest('section').textContent.replace(/\s+/g, ' ');
  assert.ok(shown.includes('These changes affect every tutor using the global rate'), shown);
  assert.ok(shown.includes('Tutors with their own rate for a class type keep it.'), shown);
  assert.ok(shown.includes('Annual revision'), 'the reason');
  // Only what changes -- not Diagnostic or Demo -- and who it reaches among the current tutors (not the former one).
  assert.deepEqual(reviewRows(), [
    ['Normal Sessions · per class hour', 'From ₹400 → to ₹425', '+₹25', '2 tutors use the global rate · 1 keeps their own rate'],
    ['Demo Conversion · per converted Demo', 'From Not set → to ₹450', '3 tutors use the global rate · 0 keep their own rate'],
  ]);
  assert.equal(document.activeElement, buttons('Back')[0], 'Back is focused');
  await click(buttons('Back')[0]);
  assert.equal(byId('global-SESSION').value, '425');
  assert.equal(byId('global-DEMO_CONVERSION').value, '450');
  assert.equal(byId('global-reason').value, 'Annual revision');
  assert.equal(document.activeElement, buttons('Review changes')[0], 'the focus back on Review changes');
  assert.equal(calls('POST', url).length, 0);
  // A rate lowered: its difference with a minus.
  await type(byId('global-SESSION'), '380');
  await reviewRates();
  assert.deepEqual(reviewRows()[0].slice(1, 3), ['From ₹400 → to ₹380', '−₹20']);
  assert.equal(calls('POST', url).length, 0);
  await confirmRates('Confirm new rates');
  assert.deepEqual(calls('POST', url).map((c) => c.data), [{ rates: { SESSION: '380', DEMO_CONVERSION: '450' }, reason: 'Annual revision' }]);
});

test('Global rates: the click that opens the review never saves; while saving, Back and closing wait; saved, the sheet shows the new rate', async () => {
  const url = '/api/earnings/rates/';
  const saved = globalRates({ history: [rateVersion('g-9', 'SESSION', 'HOUR', '425.00', '2026-12-10T05:00:00+00:00', { reason: 'Annual revision' })] });
  saved.rates = saved.rates.map((row) => (row.class_type === 'SESSION' ? { ...row, amount: '425.00' } : row));
  await openGlobalRates(globalRates(), saved);
  await type(byId('global-SESSION'), '425');
  await type(byId('global-reason'), 'Annual revision');
  const review = buttons('Review changes')[0];
  await click(review);
  const confirm = buttons('Confirm new rates')[0];
  assert.notEqual(confirm, review, 'Confirm is a button of its own, not Review changes relabelled');
  // The second click of a double-click sends nothing.
  await act(async () => confirm.dispatchEvent(new window.MouseEvent('click', { bubbles: true, detail: 2 })));
  await settle();
  assert.equal(calls('POST', url).length, 0);
  assert.ok(byId('global-review-title'), 'still on the review');
  const release = holdPosts();
  await click(confirm);
  assert.equal(calls('POST', url).length, 1);
  assert.equal(confirm.textContent.trim(), 'Saving…');
  assert.ok(confirm.disabled, 'Confirm once');
  assert.ok(buttons('Back')[0].disabled, 'no Back while saving');
  await click(confirm);
  await pressEscape();
  await click(buttons('Close').at(-1));
  assert.ok(byId('global-review-title'), 'the sheet stays open while saving');
  assert.equal(calls('POST', url).length, 1, 'sent once');
  await release();
  assert.equal(calls('POST', url).length, 1);
  assert.equal(byId('global-review-title'), null, 'saved: the review closes');
  assert.ok(text().includes('Now ₹425 / hour'), text());
  assert.equal(byId('global-reason').value, '', 'a fresh form');
});

test('Tutor page: Review changes sends nothing -- the tutor (name, Tutor ID, email), only the rates that change, Global or Tutor rate on each side with the difference, the reason -- and Back keeps everything', async () => {
  const url = `${DETAIL_URL}rates/`;
  await openTutorRates(withTutorId(), withTutorId());
  // Diagnostic: their own at the global amount; Demo: their own ₹350; Normal Sessions (their own ₹450): back to the global ₹400.
  await check([...document.querySelectorAll('input[name="rate-DIAGNOSTIC"]')][1]);
  await type(byId('tutor-rate-DIAGNOSTIC'), '300');
  await check([...document.querySelectorAll('input[name="rate-DEMO"]')][1]);
  await type(byId('tutor-rate-DEMO'), '350');
  await check(document.querySelector('input[name="rate-SESSION"]'));
  await type(byId('tutor-rates-reason'), 'Senior tutor');
  await pressEnterIn(byId('tutor-rate-DEMO'));
  assert.equal(calls('POST', url).length, 0, 'the review sends nothing');
  assert.ok(dialogText().includes('Change 3 rates for Tutor A?'), dialogText());
  assert.equal(byId('tutor-rate-DEMO'), null, 'the form gives way to the review');
  const dialog = document.querySelector('[role="dialog"]');
  const read = (selector) => [...dialog.querySelectorAll(selector)].map((el) => el.textContent.trim());
  assert.deepEqual(read('dt'), ['Tutor', 'Tutor ID', 'Email', 'Reason']);
  assert.deepEqual(read('dd'), ['Tutor A', 'EPT0007', 'a@hub.test', 'Senior tutor']);
  assert.deepEqual(reviewRows(), [
    ['Diagnostic · per class', 'From Global ₹300 → to Tutor rate ₹300', 'Same amount'],
    ['Demo · per class', 'From Global ₹300 → to Tutor rate ₹350', '+₹50'],
    ['Normal Sessions · per class hour', 'From Tutor rate ₹450 → to Global ₹400', '−₹50'],
  ]);
  assert.equal(document.activeElement, buttons('Back')[0], 'Back is focused');
  await click(buttons('Back')[0]);
  assert.ok([...document.querySelectorAll('input[name="rate-DIAGNOSTIC"]')][1].checked);
  assert.equal(byId('tutor-rate-DIAGNOSTIC').value, '300');
  assert.equal(byId('tutor-rate-DEMO').value, '350');
  assert.ok(document.querySelector('input[name="rate-SESSION"]').checked, 'still back to the global rate');
  assert.equal(byId('tutor-rates-reason').value, 'Senior tutor');
  assert.equal(document.activeElement, buttons('Review changes')[0], 'the focus back on Review changes');
  assert.equal(calls('POST', url).length, 0);
  await reviewRates();
  await confirmRates('Confirm tutor rates');
  assert.deepEqual(calls('POST', url).map((c) => c.data), [{ rates: { DIAGNOSTIC: '300', DEMO: '350', SESSION: null }, reason: 'Senior tutor' }]);
  assert.equal(document.querySelector('[role="dialog"]'), null, 'saved: the dialog closes');
  // The form, as before, closes with a tap outside.
  await click(buttons('Edit tutor rates')[0]);
  await tapOutside('dialog-overlay');
  assert.equal(document.querySelector('[role="dialog"]'), null, 'the form closes with a tap outside');
});

test('Tutor page: the click that opens the rate review never saves; while saving, Back and closing wait; any other refusal stays on the review, and Confirm tries again', async () => {
  const url = `${DETAIL_URL}rates/`;
  const answers = [refusal(409, { error: "These are the tutor's rates already in effect.", code: 'NO_CHANGE' }), withTutorId()];
  await openTutorRates(withTutorId(), () => answers.shift());
  await type(byId('tutor-rate-SESSION'), '500');
  await type(byId('tutor-rates-reason'), 'Revision');
  const review = buttons('Review changes')[0];
  await click(review);
  const confirm = buttons('Confirm tutor rates')[0];
  assert.notEqual(confirm, review, 'Confirm is a button of its own, not Review changes relabelled');
  assert.equal(document.activeElement, buttons('Back')[0]);
  await act(async () => confirm.dispatchEvent(new window.MouseEvent('click', { bubbles: true, detail: 2 })));
  await settle();
  assert.equal(calls('POST', url).length, 0, 'the second click of a double-click sends nothing');
  // The review is shorter than the form: a second click may land outside the dialog, and leaves the review open.
  await tapOutside('dialog-overlay');
  assert.ok(dialogText().includes('Change 1 rate for Tutor A?'), 'a click outside the review leaves it open');
  assert.deepEqual(reviewRows(), [['Normal Sessions · per class hour', 'From Tutor rate ₹450 → to Tutor rate ₹500', '+₹50']]);
  const release = holdPosts();
  await click(confirm);
  assert.equal(calls('POST', url).length, 1);
  assert.equal(confirm.textContent.trim(), 'Saving…');
  assert.ok(confirm.disabled, 'Confirm once');
  assert.ok(buttons('Back')[0].disabled, 'no Back while saving');
  await click(confirm);
  await pressEscape();
  await click(buttons('Close').at(-1));
  assert.ok(dialogText().includes('Change 1 rate for Tutor A?'), 'the dialog stays open while saving');
  assert.equal(calls('POST', url).length, 1, 'sent once');
  await release();
  // A refusal of no field: said on the review, which stays, with Confirm ready to try again.
  assert.ok(dialogText().includes("These are the tutor's rates already in effect."), dialogText());
  assert.ok(dialogText().includes('Change 1 rate for Tutor A?'));
  assert.ok(!buttons('Confirm tutor rates')[0].disabled);
  assert.ok(!buttons('Back')[0].disabled);
  await confirmRates('Confirm tutor rates');
  assert.deepEqual(calls('POST', url).map((c) => c.data), [1, 2].map(() => ({ rates: { SESSION: '500' }, reason: 'Revision' })));
  assert.equal(document.querySelector('[role="dialog"]'), null, 'saved: the dialog closes');
});

test('My Earnings: a tutor reads their conversions and how a conversion counts', async () => {
  serve({ 'GET /api/earnings/me/': conversionDetail(false),
    'GET /api/earnings/me/entries/': page([CONVERSION_ENTRY, CONVERTED_DEMO].map(asTutor)) });
  await open('mine');
  const shown = text();
  for (const words of ['Demo conversion:', 'the last one taught before enrolling', '₹350 / converted Demo', '+₹150', '1 converted',
    'Kabir', 'Meera', 'Waiting for its Demo']) {
    assert.ok(shown.includes(words), `${words} in ${shown}`);
  }
  assert.ok(!shown.includes('Rate source'), 'no administrator detail');
  assert.ok(!shown.includes('sale-'), 'no sale on the page');
});

// ------------------------------------------------ earnings by class type
// Normal Sessions paid at three amounts over time -- ₹150 and ₹300 as the
// global rate, then ₹300 and ₹400 as the tutor's own -- and Demos at one. The
// tutor reads the same lines merged by amount, with no source.
const line = (admin, rate, classes, units, amount, source) => ({ rate, classes, units, amount, ...(admin ? { rate_source: source } : {}) });
const multiBreakdown = (admin) => [
  { class_type: 'DIAGNOSTIC', unit: 'CLASS', classes: 0, units: '0.00', amount: '0.00', lines: [] },
  { class_type: 'DEMO', unit: 'CLASS', classes: 2, units: '2.00', amount: '600.00', lines: [line(admin, '300.00', 2, '2.00', '600.00', 'GLOBAL')] },
  { class_type: 'SESSION', unit: 'HOUR', classes: 5, units: '7.00', amount: '2250.00', lines: admin
    ? [line(true, '150.00', 1, '1.00', '150.00', 'GLOBAL'), line(true, '300.00', 1, '1.00', '300.00', 'TUTOR'),
      line(true, '300.00', 1, '2.00', '600.00', 'GLOBAL'), line(true, '400.00', 2, '3.00', '1200.00', 'TUTOR')]
    : [line(false, '150.00', 1, '1.00', '150.00'), line(false, '300.00', 2, '3.00', '900.00'), line(false, '400.00', 2, '3.00', '1200.00')] },
  { class_type: 'DEMO_CONVERSION', unit: 'CONVERSION', classes: 0, units: '0.00', amount: '0.00', lines: [] },
];
// Today's rates: the tutor's own ₹500 / hour for sessions -- an amount no counted class was paid at.
const multiRates = (admin) => [['DIAGNOSTIC', 'CLASS', '300.00', 'GLOBAL'], ['DEMO', 'CLASS', '300.00', 'GLOBAL'],
  ['SESSION', 'HOUR', '500.00', 'TUTOR'], ['DEMO_CONVERSION', 'CONVERSION', null, 'GLOBAL']]
  .map(([classType, unit, amount, source]) => ({ class_type: classType, unit, amount,
    ...(admin ? { source, global_amount: classType === 'SESSION' ? '300.00' : amount, effective_from: amount ? STATUS.activated_at : null } : {}) }));
const multiDetail = (admin, extra = {}) => detail(admin, {
  summary: { ...detail(admin).summary, earned: '2850.00', outstanding: '2350.00', earned_all_time: '2850.00', demo: 2, sessions: 5,
    session_hours: '7.00', classes: 7 },
  breakdown: multiBreakdown(admin), rates: multiRates(admin), ...extra,
});
const MINE = { 'GET /api/earnings/me/': multiDetail(false), 'GET /api/earnings/me/entries/': page(ENTRIES.map(asTutor)) };
// The main table: [class type, rate line, classes, earned] a row, and the total.
const typeRows = () => [...document.querySelectorAll('table[aria-label="Earnings by class type"] tbody tr')].map((row) => {
  const [what, classes, earned] = row.querySelectorAll('td');
  return [...[...what.children].map((el) => el.textContent), classes.textContent, earned.textContent];
});
const typeTotal = () => [...document.querySelectorAll('table[aria-label="Earnings by class type"] tfoot td')].map((td) => td.textContent);
const breakdownDialog = () => document.querySelector('[role="dialog"]');
// The breakdown dialog's table, a section at a time: each cell's own first text -- the rate, not the badge under it on a phone.
const cells = (part) => [...breakdownDialog().querySelectorAll(`table ${part} tr`)]
  .map((row) => [...row.querySelectorAll('th, td')].map((cell) => cell.firstChild?.textContent ?? ''));
const viewBreakdown = (label) => document.querySelector(`button[aria-label="View ${label} earnings breakdown"]`);
const SESSION_TOTAL = ['Total', '7 h', '5', '₹2,250'];

test('Earnings by class type: a row a class type, all its rates added up -- one rate, several, or nothing earned', async () => {
  serve({ [`GET ${DETAIL_URL}`]: multiDetail(true), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  const table = document.querySelector('table[aria-label="Earnings by class type"]');
  assert.deepEqual([...table.querySelectorAll('thead th')].map((th) => th.textContent), ['Class type', 'Classes', 'Earned']);
  // No row a rate: four lines for sessions are one row, and ₹300 paid as the global and the tutor's own rate is one rate.
  assert.deepEqual(typeRows(), [
    ['Diagnostic', '—', '0', '₹0'],
    ['Demo', '₹300 / class·View breakdown', '2', '₹600'],
    ['Normal Sessions', '3 rates applied·View breakdown', '5', '₹2,250'],
    ['Demo Conversion', '—', '0', '₹0'],
  ]);
  assert.deepEqual(typeTotal(), ['Total', '7', '₹2,850']);
  // Nothing earned, nothing to break down.
  assert.deepEqual(buttons('View breakdown').map((el) => el.getAttribute('aria-label')),
    ['View Demo earnings breakdown', 'View Normal Sessions earnings breakdown']);
  assert.ok(!text().includes('Rate applied'), 'no rate column in the main table');
});

test('Earnings breakdown: a row a rate it was paid at and whose rate it was, the API total, and it closes every way', async () => {
  serve({ [`GET ${DETAIL_URL}`]: multiDetail(true), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  const opener = viewBreakdown('Normal Sessions');
  assert.equal(opener.getAttribute('aria-haspopup'), 'dialog');
  await click(opener);
  const dialog = breakdownDialog();
  assert.ok(dialog, 'the breakdown opens');
  assert.equal(dialog.querySelector('[data-slot="dialog-title"]').textContent, 'Normal Sessions – Earnings breakdown');
  assert.equal(dialog.querySelector('[data-slot="dialog-description"]').textContent,
    'All time · Earnings grouped by the rate that was applied to completed classes.');
  assert.deepEqual(cells('thead'), [['Rate (per hour)', 'Rate type', 'Hours', 'Classes', 'Earned']]);
  assert.deepEqual(cells('tbody'), [
    ['₹400 / hour', 'Tutor rate', '3 h', '2', '₹1,200'],
    ['₹300 / hour', 'Global rate', '2 h', '1', '₹600'],
    ['₹300 / hour', 'Tutor rate', '1 h', '1', '₹300'],
    ['₹150 / hour', 'Global rate', '1 h', '1', '₹150'],
  ]);
  assert.deepEqual(cells('tfoot'), [['Total', '', ...SESSION_TOTAL.slice(1)]]);
  // On a phone the source goes under the rate.
  assert.deepEqual([...dialog.querySelectorAll('tbody td:first-child .sm\\:hidden')].map((el) => el.textContent),
    ['Tutor rate', 'Global rate', 'Tutor rate', 'Global rate']);
  assert.ok(!dialog.textContent.includes('₹500'), "today's rate is not part of what was earned");

  // The X, focus back on the link that opened it.
  await click(buttons('Close')[0]);
  assert.ok(breakdownDialog() === null, 'closed by its X');
  assert.ok(document.activeElement === viewBreakdown('Normal Sessions'), 'focus is back on View breakdown');
  // Escape.
  await click(viewBreakdown('Demo'));
  assert.equal(breakdownDialog().querySelector('[data-slot="dialog-title"]').textContent, 'Demo – Earnings breakdown');
  assert.deepEqual(cells('thead'), [['Rate (per class)', 'Rate type', 'Classes', 'Earned']]);
  assert.deepEqual(cells('tbody'), [['₹300 / class', 'Global rate', '2', '₹600']]);
  await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  await settle();
  assert.ok(breakdownDialog() === null, 'closed by Escape');
  assert.ok(document.activeElement === viewBreakdown('Demo'), 'focus is back on View breakdown');
  // A click outside it.
  await click(viewBreakdown('Normal Sessions'));
  const overlay = document.querySelector('[data-slot="dialog-overlay"]');
  for (const kind of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
    await act(async () => overlay.dispatchEvent(new window.MouseEvent(kind, { bubbles: true, cancelable: true, button: 0 })));
  }
  await settle();
  assert.ok(breakdownDialog() === null, 'closed by a click outside it');
  assert.equal(calls('GET', DETAIL_URL).length, 1, 'read once: the breakdown is what the page already has');
});

test('My Earnings: the same totals as the administrator reads, the rates merged by amount, and no source', async () => {
  serve({ [`GET ${DETAIL_URL}`]: multiDetail(true), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  const adminRows = typeRows();
  const adminTotal = typeTotal();
  await cleanup();
  cleanup = null;
  await settle();

  serve(MINE);
  await open('mine');
  assert.ok(text().includes('Your earnings by class type'), text());
  assert.deepEqual(typeRows(), adminRows, 'the same classes and earnings a class type');
  assert.deepEqual(typeTotal(), adminTotal, 'the same total');
  await click(viewBreakdown('Normal Sessions'));
  assert.deepEqual(cells('thead'), [['Rate (per hour)', 'Hours', 'Classes', 'Earned']]);
  assert.deepEqual(cells('tbody'), [
    ['₹400 / hour', '3 h', '2', '₹1,200'],
    ['₹300 / hour', '3 h', '2', '₹900'],
    ['₹150 / hour', '1 h', '1', '₹150'],
  ]);
  assert.deepEqual(cells('tfoot'), [SESSION_TOTAL]);
  for (const words of ['Rate type', 'Tutor rate', 'Global rate']) {
    assert.ok(!breakdownDialog().textContent.includes(words), `no ${words} for a tutor`);
  }
});

test("My Earnings: the current rates apart from the earnings -- today's rate never prices a class already counted", async () => {
  serve(MINE);
  await open('mine');
  const card = [...document.querySelectorAll('[data-slot="card"]')].find((el) => el.textContent.includes('Your current rates'));
  assert.ok(card, 'a current rates section');
  const rows = [...card.querySelectorAll('dl > div')];
  assert.deepEqual(rows.map((row) => [row.querySelector('dt').textContent, row.querySelector('dd').textContent]), [
    ['Diagnostic', '₹300 / class'], ['Demo', '₹300 / class'], ['Normal Sessions', '₹500 / hour'], ['Demo Conversion', 'Not set yet'],
  ]);
  // Every rate alike: no rate marked out, and no source for a tutor.
  assert.equal(new Set(rows.map((row) => row.querySelector('dd').className)).size, 1, 'one style for every rate');
  assert.ok(!card.textContent.includes('Tutor rate') && !card.textContent.includes('Global rate'));
  // ₹500 / hour is today's rate only: the earnings stay at the rates they were paid at.
  const table = document.querySelector('table[aria-label="Earnings by class type"]');
  assert.ok(!table.textContent.includes('₹500'), table.textContent);
  assert.equal(typeRows()[2][1], '3 rates applied·View breakdown');
  await click(viewBreakdown('Normal Sessions'));
  assert.ok(!breakdownDialog().textContent.includes('₹500'), 'nor in the breakdown');
});

test('My Earnings: a month with nothing earned -- every class type empty, nothing to break down; a month names its period', async () => {
  const empty = multiBreakdown(false).map((type) => ({ ...type, classes: 0, units: '0.00', amount: '0.00', lines: [] }));
  serve({ 'GET /api/earnings/me/': (call) => (call.params?.month === '2026-11'
    ? multiDetail(false, { period: { month: '2026-11' }, summary: { ...multiDetail(false).summary, earned: '0.00' }, breakdown: empty })
    : multiDetail(false, { period: { month: '2026-12' } })),
  'GET /api/earnings/me/entries/': page([]) });
  await open('mine', { path: '/my-earnings?month=2026-11' });
  assert.deepEqual(typeRows().map((row) => row.slice(1)), [['—', '0', '₹0'], ['—', '0', '₹0'], ['—', '0', '₹0'], ['—', '0', '₹0']]);
  assert.deepEqual(typeTotal(), ['Total', '0', '₹0']);
  assert.equal(buttons('View breakdown').length, 0, 'no breakdown to open');
  assert.ok(text().includes('Your current rates'), 'the current rates stay, whatever the month');

  await pickPeriod('December 2026');
  await click(viewBreakdown('Normal Sessions'));
  assert.ok(breakdownDialog().querySelector('[data-slot="dialog-description"]').textContent.startsWith('December 2026 · '),
    breakdownDialog().textContent);
});

test('Earnings breakdown: a Demo Conversion is per converted Demo, its incentive signed', async () => {
  serve({ [`GET ${DETAIL_URL}`]: conversionDetail(true), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  assert.deepEqual(typeRows()[3], ['Demo Conversion', '₹350 / converted Demo·View breakdown', '1', '+₹150']);
  await click(viewBreakdown('Demo Conversion'));
  assert.deepEqual(cells('thead'), [['Rate (per converted Demo)', 'Rate type', 'Conversions', 'Earned']]);
  assert.deepEqual(cells('tbody'), [['₹350 / converted Demo', 'Global rate', '1', '+₹150']]);
  assert.deepEqual(cells('tfoot'), [['Total', '', '1', '+₹150']]);
});

// ------------------------------------------------------- the period filter
// The months are the API's: these include one no other fixture has, so nothing can be a fixed list.
const MONTHS = ['2027-01', '2026-12', '2026-11'];
const MONTH_LABELS = ['All time', 'January 2027', 'December 2026', 'November 2026'];
const periodTrigger = () => document.querySelector('[aria-label="Period"], [aria-label^="Period: "]');
/** Pick `label` from the period dropdown, as the keyboard opens it. */
const pickPeriod = async (label) => {
  const trigger = document.querySelector('[role="combobox"][aria-label="Period"]');
  assert.ok(trigger, 'a period dropdown');
  trigger.focus();
  await act(async () => trigger.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
  await settle();
  const option = [...document.querySelectorAll('[role="option"]')].find((el) => el.textContent.trim() === label);
  await click(option);
};
const dropdownOptions = async () => {
  const trigger = document.querySelector('[role="combobox"][aria-label="Period"]');
  trigger.focus();
  await act(async () => trigger.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
  await settle();
  const options = [...document.querySelectorAll('[role="option"]')].map((el) => el.textContent.trim());
  await act(async () => document.activeElement.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
  await settle();
  return options;
};
// The two Hubs' pages with a period: the URL each reads, and what each says the period never filters.
const PERIOD_PAGES = [
  { hub: 'Admin', url: DETAIL_URL, open: () => open('detail', { user: ADMIN, tutorId: TUTOR_ID }),
    serve: (answer) => serve({ [`GET ${DETAIL_URL}`]: answer(true), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES) }),
    note: 'The period filters earnings, classes and payments. The outstanding balance is always all-time.', balance: 'Outstanding balance' },
  { hub: 'Tutor', url: '/api/earnings/me/', open: () => open('mine'),
    serve: (answer) => serve({ 'GET /api/earnings/me/': answer(false), 'GET /api/earnings/me/entries/': page(ENTRIES.map(asTutor)) }),
    note: null, balance: 'Pending amount' }, // My Earnings states no period note (the user removed it).
];
const withMonths = (admin) => detail(admin, { months: MONTHS });
/** Run `fn` with the window as wide as a phone's, so the pages render for a phone. */
const asPhone = async (fn) => {
  const wide = window.innerWidth;
  Object.defineProperty(window, 'innerWidth', { value: 375, configurable: true, writable: true });
  try { await fn(); } finally { Object.defineProperty(window, 'innerWidth', { value: wide, configurable: true, writable: true }); }
};

test('The period on a wide screen: one compact dropdown in both Hubs -- All time and the months the API offers -- and a pick filters as before', async () => {
  for (const at of PERIOD_PAGES) {
    at.serve(withMonths);
    await at.open();
    const trigger = periodTrigger();
    assert.equal(trigger.getAttribute('role'), 'combobox', `${at.hub}: a dropdown`);
    assert.equal(trigger.textContent.trim(), 'All time', `${at.hub}: shows the period in effect`);
    assert.ok(!document.querySelector('[role="group"][aria-label="Month"]'), `${at.hub}: no month pills`);
    assert.deepEqual(await dropdownOptions(), MONTH_LABELS, `${at.hub}: all time, then the API's months`);
    if (at.note) assert.ok(text().includes(at.note), `${at.hub}: says what the period filters`);
    const before = calls('GET', at.url).length;
    await pickPeriod('December 2026');
    // The same requests as before: the page again, for the month, and the ledger from its first page.
    assert.deepEqual(calls('GET', at.url).slice(before).map((c) => c.params), [{ month: '2026-12' }], at.hub);
    assert.deepEqual(calls('GET', `${at.url}entries/`).at(-1).params, { month: '2026-12', page: 1 }, at.hub);
    assert.equal(periodTrigger().textContent.trim(), 'December 2026', at.hub);
    assert.ok(text().includes(at.balance), `${at.hub}: the balance is still shown`);
    await pickPeriod('All time');
    assert.deepEqual(calls('GET', at.url).at(-1).params, {}, `${at.hub}: all time sends no month`);
    await cleanup(); cleanup = null; await settle();
  }
  // The Admin overview has the same dropdown.
  serve({ 'GET /api/earnings/overview/': { ...OVERVIEW, months: MONTHS } });
  await open('overview', { user: ADMIN });
  assert.deepEqual(await dropdownOptions(), MONTH_LABELS, 'overview');
  await pickPeriod('November 2026');
  assert.equal(calls('GET', '/api/earnings/overview/').at(-1).params.month, '2026-11');
});

test('The period on a phone: a full-width button opens the periods in a sheet, the one in effect checked; a pick applies it and closes', async () => {
  await asPhone(async () => {
    for (const at of PERIOD_PAGES) {
      at.serve(withMonths);
      await at.open();
      assert.ok(!document.querySelector('[role="combobox"][aria-label="Period"]'), `${at.hub}: no period dropdown on a phone`);
      const trigger = periodTrigger();
      assert.equal(trigger.getAttribute('aria-label'), 'Period: All time', at.hub);
      assert.ok(trigger.className.includes('w-full'), `${at.hub}: full width`);
      assert.equal(trigger.getAttribute('aria-haspopup'), 'dialog');
      await click(trigger);
      const sheet = document.querySelector('[role="dialog"]');
      assert.ok(sheet, `${at.hub}: the sheet opens`);
      assert.equal(sheet.querySelector('[data-slot="sheet-title"]').textContent, 'Select period');
      assert.equal(sheet.querySelector('[data-slot="sheet-description"]')?.textContent ?? null, at.note, `${at.hub}: what the period filters`);
      const options = [...sheet.querySelectorAll('ul[aria-label="Periods"] button')];
      assert.deepEqual(options.map((el) => el.textContent), MONTH_LABELS, `${at.hub}: stacked, the API's months`);
      assert.deepEqual(options.map((el) => el.getAttribute('aria-pressed')), ['true', 'false', 'false', 'false']);
      assert.deepEqual(options.map((el) => el.querySelectorAll('svg').length), [1, 0, 0, 0], `${at.hub}: a check on the period in effect`);
      assert.ok(document.activeElement === options[0], `${at.hub}: focus on the period in effect`);

      const before = calls('GET', at.url).length;
      await click(options[2]);
      assert.ok(document.querySelector('[role="dialog"]') === null, `${at.hub}: closed once picked`);
      assert.deepEqual(calls('GET', at.url).slice(before).map((c) => c.params), [{ month: '2026-12' }], `${at.hub}: applied at once`);
      assert.deepEqual(calls('GET', `${at.url}entries/`).at(-1).params, { month: '2026-12', page: 1 });
      assert.equal(periodTrigger().getAttribute('aria-label'), 'Period: December 2026', at.hub);
      assert.ok(document.activeElement === periodTrigger(), `${at.hub}: focus back on the button`);
      assert.ok(text().includes(at.balance), `${at.hub}: the balance is still shown`);

      // Closing changes nothing: the X, Escape, a tap outside, or the period already in effect.
      const sent = calls('GET', at.url).length;
      const reopen = async () => {
        await click(periodTrigger());
        assert.ok(document.querySelector('[role="dialog"]'), `${at.hub}: open again`);
      };
      await reopen();
      const now = [...document.querySelectorAll('ul[aria-label="Periods"] button')];
      assert.deepEqual(now.map((el) => el.getAttribute('aria-pressed')), ['false', 'false', 'true', 'false'], `${at.hub}: December checked`);
      assert.ok(document.activeElement === now[2]);
      await click(buttons('Close')[0]);
      assert.ok(document.querySelector('[role="dialog"]') === null, `${at.hub}: closed by its X`);
      await reopen();
      await act(async () => document.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true })));
      await settle();
      assert.ok(document.querySelector('[role="dialog"]') === null, `${at.hub}: closed by Escape`);
      await reopen();
      const overlay = document.querySelector('[data-slot="sheet-overlay"]');
      for (const kind of ['pointerdown', 'mousedown', 'pointerup', 'mouseup', 'click']) {
        await act(async () => overlay.dispatchEvent(new window.MouseEvent(kind, { bubbles: true, cancelable: true, button: 0 })));
      }
      await settle();
      assert.ok(document.querySelector('[role="dialog"]') === null, `${at.hub}: closed by a tap outside`);
      await reopen();
      await click([...document.querySelectorAll('ul[aria-label="Periods"] button')][2]);
      assert.ok(document.querySelector('[role="dialog"]') === null, `${at.hub}: the period in effect just closes`);
      assert.equal(calls('GET', at.url).length, sent, `${at.hub}: nothing read again`);
      assert.equal(periodTrigger().getAttribute('aria-label'), 'Period: December 2026');
      await cleanup(); cleanup = null; await settle();
    }
  });
});

test('The period names a month the list does not have, rather than nothing', async () => {
  serve({ 'GET /api/earnings/me/': detail(false, { months: ['2026-12'] }), 'GET /api/earnings/me/entries/': page([]) });
  await open('mine', { path: '/my-earnings?month=2026-10' });
  assert.equal(periodTrigger().textContent.trim(), 'October 2026');
  assert.deepEqual(await dropdownOptions(), ['All time', 'December 2026', 'October 2026']);
});

// ------------------------------------------------ paying tutors through Finance
const ASHA = { id: 'admin-1', name: 'Asha Admin', username: 'asha' };
const FARAH = { id: 'finance-1', name: 'Farah Finance', username: 'finance_01' };
const OMAR = { id: 'finance-2', name: 'Omar Finance', username: 'finance_02' };
const BANK = { tutor: { id: TUTOR_ID, name: 'Tutor A', tutor_code: 'TUT00001' }, bank_holder_name: 'Tutor A', bank_name: 'HDFC Bank',
  ifsc_code: 'HDFC0001234', account_number: '0012345678', updated_at: '2026-12-01T05:00:00+00:00', updated_by: ASHA, history: [
    { id: 'chg-1', changed_by: { ...ASHA, role: 'ADMIN' }, changed_at: '2026-12-01T05:00:00+00:00', payment_request_id: null,
      changes: { account_number: { old: '0099999999', new: '0012345678' } } }] };
const asking = (extra) => ({ id: 'req-1', status: 'PENDING_FINANCE', status_label: 'Pending Finance review', tutor: BANK.tutor, amount: '400.00',
  currency: 'INR', outstanding_at_request: '475.00', outstanding: '475.00', notes: 'November', requested_by: ASHA,
  requested_at: '2026-12-10T05:00:00+00:00', reviewed_by: null, reviewed_at: null, cancelled_by: null, cancelled_at: null, cancel_reason: null,
  difference_reason: null, payment: null,
  timeline: [{ kind: 'REQUESTED', at: '2026-12-10T05:00:00+00:00', by: { ...ASHA, role: 'ADMIN' }, details: { amount: '400.00', outstanding: '475.00', notes: 'November' } }],
  ...extra });
const reviewing = (by, extra) => asking({ status: 'UNDER_REVIEW', status_label: 'Under review', reviewed_by: by, reviewed_at: '2026-12-10T06:00:00+00:00', ...extra });
const REQUEST_URL = '/api/earnings/payment-requests/req-1/';
const BANK_URL = `${DETAIL_URL}bank-details/`;
const labelled = (label) => document.querySelector(`[aria-label="${label}"]`);
const shownDialog = () => document.querySelector('[role="dialog"]')?.textContent.replace(/\s+/g, ' ') ?? null;
// One tutor's page with `requests` made for them, the first the one opened.
const servePaying = (user, requests, routes = {}) => serve({
  [`GET ${DETAIL_URL}`]: detail(true, { payment_requests: requests }), [`GET ${DETAIL_URL}entries/`]: page(ENTRIES),
  [`GET ${BANK_URL}`]: BANK, ...(requests[0] ? { [`GET ${REQUEST_URL}`]: requests[0] } : {}), ...routes });

test('Finance: a role in Team, with a Hub of its own -- Dashboard and Tutor Earnings -- and no other page', () => {
  assert.deepEqual(TEAM_ROLES.find((role) => role.value === 'FINANCE'), { value: 'FINANCE', label: 'Finance' });
  const open = Object.keys(access.PAGE_PERMISSIONS).filter((path) => access.canOpenPage(FINANCE, path));
  assert.deepEqual(open, ['/dashboard', '/tutor-earnings']);
  assert.equal(access.homePage(FINANCE), '/dashboard');
  const workspace = navigation.workspaceFor(FINANCE);
  assert.equal(workspace.name, 'Finance Hub');
  assert.deepEqual(workspace.sections.flatMap((section) => section.items.map((item) => item.title)), ['Dashboard', 'Tutor Earnings']);
  assert.deepEqual(navigation.counterKeys(workspace), [], 'reads no count it may not');
  assert.ok(usesRefreshedDesign(FINANCE));
  // Nobody else gains the page: a mentor granted the permission by mistake, or a superuser in another role.
  assert.ok(!access.canOpenPage(user('MENTOR', PROCESS_PERMS), '/tutor-earnings'));
  assert.ok(access.canOpenPage(ADMIN, '/dashboard') && access.canOpenPage(ADMIN, '/tutor-earnings'));
});

test('Bank details as typed: every one optional, spaces and dashes no part of a number, its leading zeros kept', () => {
  const { bankProblems, bankValues } = payments;
  assert.deepEqual(bankProblems({}), {});
  assert.deepEqual(bankValues({ bank_holder_name: '  Anita   Rao ', ifsc_code: 'hdfc 0001234', account_number: '0012-3456 78' }),
    { bank_holder_name: 'Anita Rao', bank_name: '', ifsc_code: 'HDFC0001234', account_number: '0012345678' });
  assert.deepEqual(Object.keys(bankProblems({ ifsc_code: 'HDFC1001234', account_number: '12' })), ['ifsc_code', 'account_number']);
  assert.deepEqual(bankProblems({ ifsc_code: 'SBIN0ABC123', account_number: '123456789012345678' }), {});
});

test('Send to Finance: at most what is outstanding, reviewed, sent once with its key -- and said not to be a payment', async () => {
  let answer = refusal(409, { error: 'The request is more than the ₹450.00 outstanding.', code: 'EXCEEDS_OUTSTANDING', field: 'amount' });
  const url = `${DETAIL_URL}payment-requests/`;
  servePaying(ADMIN, [], { [`POST ${url}`]: () => answer });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Send to Finance')[0]);
  assert.ok(shownDialog().includes('A request is not a payment'), shownDialog());
  const amount = () => document.querySelector('#request-amount');
  for (const [typed, why] of [['', 'Enter the amount'], ['0', 'Enter the amount'], ['-5', 'Enter the amount'], ['475.01', 'at most the ₹475 outstanding']]) {
    await type(amount(), typed);
    await click(buttons('Review request')[0]);
    assert.ok(shownDialog().includes(why), `${typed}: ${shownDialog()}`);
  }
  await click(buttons('Request the full outstanding balance (₹475)')[0]);
  assert.equal(amount().value, '475');
  await type(document.querySelector('#request-notes'), 'November');
  await click(buttons('Review request')[0]);
  for (const words of ['Ask Finance to pay ₹475?', 'Tutor A', 'Left once it is paid₹0', 'November']) assert.ok(shownDialog().includes(words), `${words}: ${shownDialog()}`);
  assert.equal(calls('POST', url).length, 0, 'the review sends nothing');
  // The balance fell meanwhile: back on the form, under the amount.
  await click(buttons('Proceed to Finance')[0]);
  assert.ok(shownDialog().includes('more than the ₹450.00 outstanding') && amount(), shownDialog());
  answer = { success: true, created: true, request: asking({ amount: '450.00' }) };
  await type(amount(), '450');
  await click(buttons('Review request')[0]);
  await click(buttons('Proceed to Finance')[0]);
  const sent = calls('POST', url).map((call) => call.data);
  assert.deepEqual(sent.map(({ request_key: _key, ...rest }) => rest), [{ amount: '475', notes: 'November' }, { amount: '450', notes: 'November' }]);
  assert.ok(sent[0].request_key && sent[0].request_key === sent[1].request_key, 'one key for the dialog');
  assert.equal(shownDialog(), null, 'closed');
  assert.ok(text().includes('Finance was asked to pay ₹450 to Tutor A. Nothing is paid until they record it.'), text());
  assert.equal(calls('GET', DETAIL_URL).length, 2, 'the page is read again');
});

test('Tutor page with an open request: shown as asked and not paid; no second one, and no payment around it', async () => {
  servePaying(ADMIN, [asking()]);
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  const banner = labelled('Open payment request').textContent.replace(/\s+/g, ' ');
  for (const words of ['₹400 requested from Finance', 'Pending Finance review', 'Asha Admin (asha)', 'Not paid yet']) assert.ok(banner.includes(words), `${words}: ${banner}`);
  assert.ok(buttons('Send to Finance')[0].disabled && /already open/.test(buttons('Send to Finance')[0].title));
  assert.equal(buttons('Record payment').length, 2);
  assert.ok(buttons('Record payment').every((button) => button.disabled && /open with Finance/.test(button.title)));
  // Among the requests, never in the payment history.
  assert.ok(document.querySelector('table[aria-label="Payment requests"]').textContent.includes('Not paid yet'));
  assert.ok(!document.querySelector('table[aria-label="Payment history"]').textContent.includes('400'));
});

test('Payment history: Paid or Voided, who recorded each by name and username, and the request it was made for', async () => {
  servePaying(ADMIN, [], { [`GET ${DETAIL_URL}`]: detail(true, { payment_requests: [], payments: [
    payment('pay-1', { recorded_by: FARAH, payment_request: { id: 'req-1', amount: '600.00', difference_reason: 'Bank limit', requested_by: ASHA } }),
    payment('pay-0', { voided: true, voided_at: '2026-12-05T06:10:00+00:00', void_reason: 'Typed wrongly', voided_by: ASHA, recorded_by: OMAR, payment_request: null })] }) });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  const [first, second] = [...document.querySelectorAll('table[aria-label="Payment history"] tbody tr')].map((row) => row.textContent.replace(/\s+/g, ' '));
  for (const words of ['₹500', 'Paid', 'Farah Finance (finance_01)', 'UTR pay-1', '5 Dec 2026', 'For the ₹600 Asha Admin (asha) requested. Paid less: Bank limit']) assert.ok(first.includes(words), `${words}: ${first}`);
  for (const words of ['Voided', 'Omar Finance (finance_02)', 'Voided by Asha Admin (asha)', 'Typed wrongly']) assert.ok(second.includes(words), `${words}: ${second}`);
});

test("Tutor page for Finance: what to pay, what is still owed, where and what was paid -- how it was earned only once opened, nothing an administrator's, no student, no Meet link", async () => {
  // As the API answers Finance: no class says whose it was.
  const { student_name: _name, student_id: _id, title: _title, ...due } = detail(true).not_counted[0];
  const ledger = ENTRIES.map((row) => ({ ...row, details: { started_at: row.details.started_at, completed_at: row.details.completed_at } }));
  const asked = { id: 'req-2', amount: '600.00', difference_reason: 'Bank limit', requested_by: ASHA };
  const forRequest = payment('pay-2', { amount: '500.00', recorded_by: FARAH, payment_request: asked });
  const direct = payment('pay-1', { recorded_by: ASHA, payment_request: null });
  const requests = [asking(), asking({ id: 'req-2', status: 'PAID', amount: '600.00', payment: forRequest, difference_reason: 'Bank limit' }),
    asking({ id: 'req-3', status: 'CANCELLED', amount: '50.00', cancelled_by: ASHA, cancelled_at: '2026-12-09T05:00:00+00:00', cancel_reason: 'Wrong tutor' })];
  servePaying(FINANCE, requests, { [`GET ${DETAIL_URL}`]: detail(true, { payment_requests: requests, payments: [forRequest, direct], not_counted: [due] }), [`GET ${DETAIL_URL}entries/`]: page(ledger) });
  await open('detail', { user: FINANCE, tutorId: TUTOR_ID });
  const { summary } = detail(true);
  const banner = labelled('Open payment request').textContent.replace(/\s+/g, ' ');
  for (const words of ['₹400 to pay', 'New', 'Requested 10 Dec 2026', 'by Asha Admin (asha)', `${earnings.formatInr(Number(summary.outstanding) - 400)} is still owed after it`]) assert.ok(banner.includes(words), `${words}: ${banner}`);
  for (const words of [`Earned${earnings.formatInr(summary.earned_all_time)}`, `Paid${earnings.formatInr(summary.paid_all_time)}`, `Still owed${earnings.formatInr(summary.outstanding)}`,
    'Includes the ₹400 requested', 'Bank details', 'HDFC0001234', '0012345678']) assert.ok(text().includes(words), `${words}: ${text()}`);
  // One history: each payment once -- with its request, or recorded without one -- and the request cancelled; the open one is above it.
  const rows = [...document.querySelectorAll('table[aria-label="Payment history"] tbody tr')].map((row) => row.textContent.replace(/\s+/g, ' '));
  assert.equal(rows.length, 3, rows.join('\n'));
  const [paidFor, alone, cancelled] = [rows.find((row) => row.includes('UTR pay-2')), rows.find((row) => row.includes('UTR pay-1')), rows.find((row) => row.includes('Cancelled'))];
  for (const words of ['₹600', '₹500', 'Paid less: Bank limit', 'Farah Finance (finance_01)', 'View']) assert.ok(paidFor.includes(words), `${words}: ${paidFor}`);
  assert.ok(alone.startsWith('No request') && alone.includes('Asha Admin (asha)') && !alone.includes('View'), alone);
  for (const words of ['₹50', 'Not paid', 'Wrong tutor']) assert.ok(cancelled.includes(words), `${words}: ${cancelled}`);
  // Nothing of an administrator's, and no detail of the classes until it is asked for.
  for (const label of ['Send to Finance', 'Record payment', 'Edit tutor rates', 'Add adjustment', 'Edit rates']) assert.equal(buttons(label).length, 0, label);
  for (const words of ['Earned classes', 'Rates for', 'Rate history', 'need review', 'not counted yet', 'By month']) assert.ok(!text().includes(words), words);
  assert.equal(calls('GET', `${DETAIL_URL}entries/`).length, 0, 'the classes are read only once opened');
  await click(document.querySelector('[aria-controls="how-earned"]'));
  for (const words of ['Earnings by class type', 'Earned classes']) assert.ok(text().includes(words), words);
  assert.equal(calls('GET', `${DETAIL_URL}entries/`).length, 1);
  assert.equal(document.querySelectorAll('button[aria-label^="Actions for"]').length, 0, 'nothing to void or reverse');
  assert.ok(![...document.querySelectorAll('th')].some((th) => /Student/.test(th.textContent)), 'no student column');
  assert.ok(!/meet link|meet\.google/i.test(text()), 'no Meet link');
  assert.deepEqual([...new Set(globalThis.__earningsApi.calls.map((call) => call.url))].filter((url) => !url.startsWith('/api/earnings/')), [], 'reads nothing but the earnings');
  assert.equal(buttons('Review request').length, 1);
});

test('A request reviewed and paid by Finance: review, then the payment as made -- less than asked needs a reason, more is refused', async () => {
  const paid = asking({ status: 'PAID', payment: payment('pay-9', { amount: '300.00', recorded_by: FARAH }) });
  let answer = refusal(409, { error: 'This reference is already recorded.', code: 'DUPLICATE_REFERENCE', field: 'reference' });
  servePaying(FINANCE, [asking()], {
    [`POST ${REQUEST_URL}review/`]: () => { globalThis.__asked = reviewing(FARAH); return { success: true, request: globalThis.__asked }; },
    [`GET ${REQUEST_URL}`]: () => globalThis.__asked,
    [`POST ${REQUEST_URL}record/`]: () => answer });
  globalThis.__asked = asking();
  await open('detail', { user: FINANCE, tutorId: TUTOR_ID });
  await click(buttons('Review request')[0]);
  for (const words of ['Pay Tutor A', 'TUT00001', 'Requested amount₹400', 'Outstanding now₹475', 'Asha Admin (asha)', 'HDFC0001234', '0012345678',
    'Eduport Plus does not transfer money']) assert.ok(shownDialog().includes(words), `${words}: ${shownDialog()}`);
  assert.equal(buttons('Record payment').length, 0, 'nothing to record before the review');
  assert.equal(buttons('Cancel request…').length, 0, "cancelling is an administrator's");
  await click(buttons('Start review')[0]);
  assert.deepEqual(calls('POST', `${REQUEST_URL}review/`).map((call) => call.data), [{ take_over: false }]);
  await click(buttons('Record payment')[0]);
  const fill = async (values) => { for (const [id, value] of Object.entries(values)) await type(document.querySelector(`#payment-${id}`), value); };
  await fill({ amount: '450', reference: 'UTR 77' });
  await click(buttons('Review payment')[0]);
  assert.ok(shownDialog().includes('At most the ₹400 requested can be recorded'), shownDialog());
  await fill({ amount: '300' });
  assert.ok(shownDialog().includes('The ₹100 not paid stays outstanding'), shownDialog());
  await click(buttons('Review payment')[0]);
  assert.ok(shownDialog().includes('Say why less than the ₹400 requested was paid.'), shownDialog());
  await fill({ difference: 'Bank limit' });
  await click(buttons('Review payment')[0]);
  for (const words of ['Requested₹400', 'Actually paid₹300', 'Why lessBank limit', 'Balance after₹175']) assert.ok(shownDialog().includes(words), `${words}: ${shownDialog()}`);
  assert.equal(calls('POST', `${REQUEST_URL}record/`).length, 0, 'the review records nothing');
  await click(buttons('Record payment').at(-1));
  assert.ok(shownDialog().includes('This reference is already recorded.') && document.querySelector('#payment-reference'), shownDialog());
  answer = { success: true, created: true, request: paid, payment: paid.payment, outstanding: '175.00' };
  await fill({ reference: 'UTR 78' });
  await click(buttons('Review payment')[0]);
  await click(buttons('Record payment').at(-1));
  const [first, second] = calls('POST', `${REQUEST_URL}record/`).map((call) => call.data);
  assert.equal(first.request_id, second.request_id, 'one key for the dialog');
  const { request_id: _id, paid_on: paidOn, ...rest } = second;
  assert.deepEqual(rest, { amount: '300', method: 'ACCOUNT_TRANSFER', reference: 'UTR 78', notes: '', confirm_duplicate: false, difference_reason: 'Bank limit' });
  assert.equal(paidOn, earnings.indiaToday());
  // Who recorded it is the API's to say: nothing sent names an account.
  assert.ok(!JSON.stringify([first, second]).includes('finance'), 'no account is sent');
  assert.equal(calls('POST', `${DETAIL_URL}payments/`).length, 0, 'never as a payment of its own');
  assert.equal(shownDialog(), null);
  assert.ok(text().includes('Payment of ₹300 to Tutor A recorded. The request is Paid.'), text());
});

test('A request someone else is reviewing: only taken over knowingly, and nothing to record until then', async () => {
  servePaying(ADMIN, [reviewing(OMAR)], { [`POST ${REQUEST_URL}review/`]: { success: true, request: reviewing({ ...ASHA }) } });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Review request')[0]);
  assert.ok(shownDialog().includes('Omar Finance (finance_02) is reviewing this request.'), shownDialog());
  assert.ok(![...document.querySelectorAll('[role="dialog"] button')].some((button) => button.textContent === 'Record payment'));
  await click(buttons('Take over review')[0]);
  assert.equal(calls('POST', `${REQUEST_URL}review/`).length, 0, 'asked first');
  assert.ok(shownDialog().includes('could be paid twice'), shownDialog());
  await click(buttons('Yes, take it over')[0]);
  assert.deepEqual(calls('POST', `${REQUEST_URL}review/`).map((call) => call.data), [{ take_over: true }]);
  assert.ok([...document.querySelectorAll('[role="dialog"] button')].some((button) => button.textContent === 'Record payment'), 'theirs to record now');
});

test('A request moved on by someone else meanwhile: said so, and shown as it stands', async () => {
  let now = asking();
  servePaying(FINANCE, [asking()], { [`GET ${REQUEST_URL}`]: () => now,
    [`POST ${REQUEST_URL}review/`]: () => { now = reviewing(OMAR); return refusal(409, { error: 'Omar Finance is reviewing this request.', code: 'REVIEWED_BY_ANOTHER' }); } });
  await open('detail', { user: FINANCE, tutorId: TUTOR_ID });
  await click(buttons('Review request')[0]);
  await click(buttons('Start review')[0]);
  assert.ok(shownDialog().includes('Under review') && shownDialog().includes('Omar Finance is reviewing this request.'), shownDialog());
  assert.equal(buttons('Start review').length, 0);
});

test('An administrator cancels a request with its reason; one for more than is owed now says what can be paid', async () => {
  servePaying(ADMIN, [asking({ outstanding: '150.00' })], { [`POST ${REQUEST_URL}cancel/`]: { success: true, request: asking({ status: 'CANCELLED' }) } });
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(buttons('Review request')[0]);
  assert.ok(shownDialog().includes('Only ₹150 is outstanding now, less than was requested'), shownDialog());
  await click(buttons('Cancel request…')[0]);
  assert.ok(buttons('Cancel request')[0].disabled, 'a reason first');
  await type(document.querySelector('#cancel-request-reason'), 'Wrong tutor');
  await click(buttons('Cancel request')[0]);
  assert.deepEqual(calls('POST', `${REQUEST_URL}cancel/`).map((call) => call.data), [{ reason: 'Wrong tutor' }]);
  assert.ok(text().includes('The request of ₹400 for Tutor A was cancelled.'), text());
});

test('A paid request: what was asked beside what was paid, by whom, and everything done for it', async () => {
  const done = asking({ status: 'PAID', status_label: 'Paid', reviewed_by: FARAH, reviewed_at: '2026-12-10T06:00:00+00:00', difference_reason: 'Bank limit',
    payment: payment('pay-9', { amount: '300.00', recorded_by: FARAH, reference: 'UTR 78' }),
    timeline: [...asking().timeline, { kind: 'REVIEW_STARTED', at: '2026-12-10T06:00:00+00:00', by: { ...FARAH, role: 'FINANCE' }, details: {} },
      { kind: 'BANK_DETAILS_CHANGED', at: '2026-12-10T06:05:00+00:00', by: { ...FARAH, role: 'FINANCE' }, details: { changes: { ifsc_code: { old: '', new: 'HDFC0001234' } } } },
      { kind: 'BANK_DETAILS_CHANGED', at: '2026-12-10T06:10:00+00:00', by: { ...FARAH, role: 'FINANCE' },
        details: { changes: { ifsc_code: { old: 'HDFC0001234', new: 'ICIC0005678' }, bank_name: { old: '', new: 'ICICI Bank' } } } },
      { kind: 'PAID', at: '2026-12-10T07:00:00+00:00', by: { ...FARAH, role: 'FINANCE' },
        details: { amount: '300.00', paid_on: '2026-12-10', method: 'ACCOUNT_TRANSFER', reference: 'UTR 78', difference_reason: 'Bank limit' } },
      { kind: 'PAYMENT_VOIDED', at: '2026-12-11T07:00:00+00:00', by: { ...ASHA, role: 'ADMIN' }, details: { amount: '300.00', reason: 'Returned' } }] });
  servePaying(ADMIN, [done]);
  await open('detail', { user: ADMIN, tutorId: TUTOR_ID });
  await click(labelled('View the request of ₹400 for Tutor A'));
  const paid = labelled('Recorded payment').textContent.replace(/\s+/g, ' ');
  for (const words of ['Actually paid₹300', 'UTR 78', 'Farah Finance (finance_01)', 'Why less was paidBank limit']) assert.ok(paid.includes(words), `${words}: ${paid}`);
  // Its history is not on the dialog: the icon at its top opens it, and it returns here.
  assert.equal(labelled('Request history'), null);
  await click(labelled('View request history'));
  assert.ok(shownDialog().includes('Request history') && shownDialog().includes('Tutor A · ₹400 requested'), shownDialog());
  const steps = [...document.querySelectorAll('ol[aria-label="Request history"] > li')].map((row) => row.textContent.replace(/\s+/g, ' '));
  assert.equal(steps.length, 6);
  assert.ok(steps[0].includes('Sent to Finance') && steps[0].includes('Requested amount₹400Outstanding then₹475NotesNovember'), steps[0]);
  assert.ok(steps[0].includes('Asha Admin (asha) · Admin') && steps[1].includes('Farah Finance (finance_01) · Finance'), steps.join('\n'));
  assert.ok(steps[1].startsWith('Review started'), steps[1]);
  assert.ok(steps[2].includes('Bank details added') && steps[2].endsWith('IFSC codeHDFC0001234'), steps[2]);
  assert.ok(steps[3].includes('Bank details changed') && steps[3].includes('Not given →changed to ICICI Bank') && steps[3].includes('HDFC0001234 →changed to ICIC0005678'), steps[3]);
  assert.ok(steps[4].includes('Payment recorded') && steps[4].includes('Actually paid₹300Payment date10 Dec 2026MethodAccount TransferUTR / referenceUTR 78Why less was paidBank limit'), steps[4]);
  assert.ok(steps[5].includes('Payment voided') && steps[5].endsWith('Amount₹300ReasonReturned'), steps[5]);
  await click(buttons('Back to request')[0]);
  assert.ok(shownDialog().includes('Pay Tutor A') && labelled('Recorded payment'), shownDialog());
  assert.equal(calls('GET', REQUEST_URL).length, 1, 'the history is read with the request');
  for (const label of ['Start review', 'Cancel request…', 'Edit bank details']) assert.equal(buttons(label).length, 0, label);
});

test('Bank details: corrected from the ones read, a refused one under its field, and never over what someone else just saved', async () => {
  const theirs = { ...BANK, bank_name: 'Axis Bank', updated_at: '2026-12-10T09:00:00+00:00', updated_by: OMAR };
  let answer = refusal(409, { error: 'Omar Finance changed these bank details since you opened them. Check them again.', code: 'BANK_DETAILS_CHANGED' });
  let now = BANK;
  servePaying(FINANCE, [], { [`GET ${BANK_URL}`]: () => now, [`PUT ${BANK_URL}`]: () => answer });
  await open('detail', { user: FINANCE, tutorId: TUTOR_ID });
  assert.ok(text().includes('Last changed by Asha Admin (asha)'), text());
  await click(buttons('Change history (1)')[0]);
  assert.ok(labelled('Bank details changes').textContent.includes('0099999999') && labelled('Bank details changes').textContent.includes('0012345678'));
  await click(buttons('Edit')[0]);
  assert.ok(buttons('Save bank details')[0].disabled, 'nothing changed yet');
  await type(document.querySelector('#bank-details-ifsc_code'), 'HDFC123');
  await click(buttons('Save bank details')[0]);
  assert.ok(shownDialog().includes('An IFSC is 11 characters'), shownDialog());
  assert.equal(calls('PUT', BANK_URL).length, 0);
  await type(document.querySelector('#bank-details-ifsc_code'), 'icic 0005678');
  now = theirs;
  await click(buttons('Save bank details')[0]);
  assert.equal(document.querySelector('#bank-details-bank_name').value, 'Axis Bank', 'theirs are shown');
  assert.ok(shownDialog().includes('make your correction again'), shownDialog());
  answer = { success: true, changed: true, ...theirs, ifsc_code: 'ICIC0005678' };
  await type(document.querySelector('#bank-details-ifsc_code'), 'ICIC0005678');
  await click(buttons('Save bank details')[0]);
  const sent = calls('PUT', BANK_URL).map((call) => call.data);
  assert.deepEqual(sent[1], { bank_holder_name: 'Tutor A', bank_name: 'Axis Bank', ifsc_code: 'ICIC0005678', account_number: '0012345678', seen: theirs.updated_at });
  assert.equal(sent[0].seen, BANK.updated_at);
  assert.equal(shownDialog(), null);
  assert.ok(text().includes('Bank details of Tutor A saved.'), text());
});

test('Finance dashboard: what to pay and what of it is new, what was paid this month and is still owed; each request says how much, when and what is left after it, and is opened and reviewed from it', async () => {
  const mine = reviewing({ ...FARAH, id: FINANCE.id }, { id: 'req-2', amount: '250.00', outstanding: '250.00' });
  const theirs = reviewing(OMAR, { id: 'req-3', amount: '500.00', outstanding: '450.00' });
  serve({ 'GET /api/earnings/dashboard/': { currency: 'INR', totals: { earned: '111425.00', paid: '82900.00', outstanding: '28525.00', tutors_with_balance: 1, payments: 11 },
    this_month: { payments: 2, paid: '5000.00' },
    requests: { PENDING_FINANCE: { count: 2, amount: '900.00' }, UNDER_REVIEW: { count: 2, amount: '750.00' }, PAID: { count: 4, amount: '4000.00' }, CANCELLED: { count: 0, amount: '0.00' } },
    open_requests: [asking(), mine, theirs], recent_payments: [{ ...payment('pay-1', { recorded_by: FARAH }), tutor: BANK.tutor }] },
  [`GET ${REQUEST_URL}`]: asking(), [`GET ${BANK_URL}`]: BANK });
  await open('finance', { user: FINANCE });
  for (const words of ['To pay₹1,6504 requests · 2 new', 'Paid this month₹5,0002 payments', 'Still owed to tutors₹28,5251 tutor · ₹1,11,425 earned, ₹82,900 paid in all',
    'To pay · 4', 'View all 4', 'recorded by Farah Finance (finance_01)']) assert.ok(text().includes(words), `${words}: ${text()}`);
  const [fresh, own, other] = [...document.querySelectorAll('table[aria-label="Payment requests"] tbody tr')].map((row) => row.textContent.replace(/\s+/g, ' '));
  for (const words of ['Tutor A', '₹400', '10 Dec 2026', 'by Asha Admin (asha)', '₹75of ₹475 owed now', 'New', 'Review']) assert.ok(fresh.includes(words), `${words}: ${fresh}`);
  assert.ok(own.includes('Under review') && own.endsWith('Continue') && own.includes('₹0of ₹250 owed now'), own);
  assert.ok(other.includes('Omar Finance (finance_02)') && other.endsWith('View') && other.includes('₹0of ₹450'), other);
  const links = [...document.querySelectorAll('a')].map((link) => link.getAttribute('href'));
  assert.ok(links.every((href) => href.startsWith('/tutor-earnings')), links.join(' '));
  await click(labelled('Review the request of ₹400 for Tutor A'));
  for (const words of ['Pay Tutor A', 'New', 'Outstanding now₹475', 'Left after this₹75']) assert.ok(shownDialog().includes(words), `${words}: ${shownDialog()}`);
  assert.equal(buttons('Start review').length, 1);
  assert.deepEqual([...new Set(globalThis.__earningsApi.calls.map((call) => call.url))], ['/api/earnings/dashboard/', REQUEST_URL, BANK_URL]);
});

test('Tutor Earnings for Finance: a row a tutor, those a payment is asked for first; found by name or by what they are owed; every request on a tab of its own', async () => {
  const list = '/api/earnings/payment-requests/';
  // The tutor asked for is the one the API lists last.
  const tutors = OVERVIEW.tutors.map((row, i, all) => ({ ...row, open_request: i === all.length - 1 ? { id: 'req-1', status: 'PENDING_FINANCE', amount: '400.00', requested_at: '2026-12-10T05:00:00+00:00' } : null }));
  serve({ 'GET /api/earnings/overview/': { ...OVERVIEW, tutors }, [`GET ${REQUEST_URL}`]: asking(), [`GET ${BANK_URL}`]: BANK,
    [`GET ${list}`]: { ...NO_REQUESTS, count: 1, results: [asking()], totals: { ...NO_REQUESTS.totals, PENDING_FINANCE: { count: 1, amount: '400.00' } } } });
  await open('overview', { user: FINANCE });
  const headers = [...document.querySelectorAll('th')].map((th) => th.textContent);
  assert.deepEqual(headers, ['Tutor', 'Earned', 'Paid', 'Still owed', 'Requested now', 'Open']);
  const names = () => [...document.querySelectorAll('table[aria-label="Tutor earnings"] tbody tr')].map((row) => row.textContent.replace(/\s+/g, ' '));
  const last = tutors.at(-1);
  assert.equal(names().length, tutors.length);
  for (const words of [last.name, '₹400', 'New', '10 Dec 2026', 'Review']) assert.ok(names()[0].includes(words), `${words}: ${names()[0]}`);
  assert.ok(names()[1].includes('No request'), names()[1]);
  for (const words of ['Global rates', 'Needs review', 'Demo conversions', 'Not counted yet', 'Review in Sessions']) assert.ok(!text().includes(words), words);
  assert.equal(calls('GET', list).length, 0, 'the requests are read on their own tab');
  await click(labelled(`Review the request of ₹400 for ${last.name}`));
  assert.ok(shownDialog().includes('Requested amount₹400') && buttons('Start review').length === 1, shownDialog());
  await cleanup(); cleanup = null;
  await open('overview', { user: FINANCE, path: `/tutor-earnings?q=${encodeURIComponent(tutors[0].name)}` });
  assert.deepEqual(names().map((row) => row.includes(tutors[0].name)), [true]);
  await cleanup(); cleanup = null;
  await open('overview', { user: FINANCE, path: '/tutor-earnings?balance=requested' });
  assert.deepEqual(names().map((row) => row.includes(last.name)), [true]);
  await cleanup(); cleanup = null;
  // As the dashboard's "To pay" opens it.
  await open('overview', { user: FINANCE, path: '/tutor-earnings?requests=open' });
  assert.ok(text().includes('Payment requests · 1 waiting') && labelled('Review the request of ₹400 for Tutor A'), text());
  assert.deepEqual(calls('GET', list).map((call) => call.params), [{ status: 'open', page: 1, page_size: 10 }]);
});

test('The overview for an administrator lists the requests waiting for payment, and those of another status when asked', async () => {
  const list = '/api/earnings/payment-requests/';
  serve({ 'GET /api/earnings/overview/': OVERVIEW, [`GET ${list}`]: { ...NO_REQUESTS, count: 1, results: [asking()], totals: { ...NO_REQUESTS.totals, PENDING_FINANCE: { count: 1, amount: '400.00' } } } });
  await open('overview', { user: ADMIN });
  assert.ok(text().includes('Payment requests · 1 waiting') && text().includes('Pending Finance review') && text().includes('Review in Sessions'), text());
  assert.deepEqual(calls('GET', list).map((call) => call.params), [{ status: 'open', page: 1, page_size: 10 }]);
  await cleanup(); cleanup = null;
  serve({ 'GET /api/earnings/overview/': OVERVIEW, [`GET ${list}`]: NO_REQUESTS });
  await open('overview', { user: ADMIN, path: '/tutor-earnings?requests=under_review' });
  assert.equal(calls('GET', list)[0].params.status, 'under_review');
  await cleanup(); cleanup = null;
  serve({ 'GET /api/earnings/overview/': OVERVIEW, [`GET ${list}`]: NO_REQUESTS });
  await open('overview', { user: ADMIN, path: '/tutor-earnings?requests=all' });
  assert.equal(calls('GET', list)[0].params.status, undefined);
});

test('Team: a new tutor may be given bank details and a Meet link, none required; no other role is offered them', async () => {
  let created;
  let answer = refusal(400, { error: 'INVALID_BANK_DETAILS', message: 'An IFSC is refused.', fields: ['ifsc_code'] });
  serve({ 'POST /api/team/': () => answer });
  await open('create', { onCreated: (message) => { created = message; } });
  assert.equal(document.querySelector('#team-create-ifsc_code'), null, 'no role yet');
  const choose = async (label) => {
    const trigger = document.querySelector('#team-create-role');
    await act(async () => trigger.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })));
    await settle();
    const option = [...document.querySelectorAll('[role="option"]')].find((el) => el.textContent.trim() === label);
    await act(async () => { option.focus(); option.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true })); });
    await settle();
  };
  await choose('Finance');
  assert.equal(document.querySelector('#team-create-ifsc_code'), null, 'not for Finance');
  await choose('Tutor');
  const fields = { name: 'Nila Tutor', username: 'nila', email: 'nila@hub.test', password: 'Str0ng!Passw0rd', ifsc_code: 'HDFC12', account_number: '00123 45678', 'meet-link': 'https://zoom.us/1' };
  for (const [id, value] of Object.entries(fields)) {
    if (id === 'password') for (const input of document.querySelectorAll('input[type="password"]')) await type(input, value);
    else await type(document.querySelector(`#team-create-${id}`), value);
  }
  await click(buttons('Create account')[0]);
  assert.ok(text().includes('An IFSC is 11 characters') && text().includes('Enter a Google Meet link'), text());
  assert.equal(calls('POST', '/api/team/').length, 0);
  await type(document.querySelector('#team-create-ifsc_code'), 'HDFC0001234');
  await type(document.querySelector('#team-create-meet-link'), '');
  await click(buttons('Create account')[0]);
  assert.ok(document.querySelector('#team-create-ifsc_code').getAttribute('aria-invalid') === 'true' && text().includes('An IFSC is refused.'), 'the refusal under its field');
  answer = { id: 'tutor-n', full_name: 'Nila Tutor', username: 'nila', role: 'TUTOR', tutor_code: 'TUT00009' };
  await click(buttons('Create account')[0]);
  const { temporary_password: _password, ...sent } = calls('POST', '/api/team/').at(-1).data;
  assert.deepEqual(sent, { full_name: 'Nila Tutor', username: 'nila', email: 'nila@hub.test', role: 'TUTOR', ifsc_code: 'HDFC0001234', account_number: '0012345678' });
  assert.ok(created.includes('TUT00009'), created);
});

test("Team: a tutor's profile shows their Meet link and bank details to an administrator; no other member has bank details", async () => {
  const member = (role) => ({ id: TUTOR_ID, username: 'tutor.a', full_name: 'Tutor A', email: 'a@hub.test', role, is_active: true, permissions: [], tutor_code: 'TUT00001',
    ...(role === 'TUTOR' ? { tutor_meet_link: 'https://meet.google.com/abc-defg-hij' } : {}) });
  serve({ [`GET /api/team/${TUTOR_ID}/`]: member('TUTOR'), 'GET /api/team/permissions/': [], [`GET ${BANK_URL}`]: BANK });
  await open('member', { user: ADMIN, memberId: TUTOR_ID });
  assert.equal(document.querySelector('#team-member-meet-link').value, 'https://meet.google.com/abc-defg-hij');
  for (const words of ['Bank holder name', 'HDFC Bank', 'HDFC0001234', '0012345678']) assert.ok(text().includes(words), words);
  await cleanup(); cleanup = null;
  serve({ [`GET /api/team/${TUTOR_ID}/`]: member('MENTOR'), 'GET /api/team/permissions/': [] });
  await open('member', { user: ADMIN, memberId: TUTOR_ID });
  assert.ok(!text().includes('Bank holder name'));
  assert.equal(calls('GET', BANK_URL).length, 0);
});

test('The activity log words each step of paying through Finance', () => {
  const said = (action, context, extra) => activity.describeActivity({ action, context, entity_label: 'Tutor A', changes: {}, ...extra });
  assert.equal(said('earnings.request_payment', { amount: '400.00' }), 'Asked Finance to pay ₹400 to Tutor A');
  assert.equal(said('earnings.review_payment_request', { amount: '400.00' }), 'Started reviewing the ₹400 requested for Tutor A');
  assert.equal(said('earnings.review_payment_request', { amount: '400.00', taken_over_from: 'Omar' }), 'Took over the review of the ₹400 requested for Tutor A from Omar');
  assert.equal(said('earnings.cancel_payment_request', { amount: '400.00', reason: 'Wrong tutor' }), 'Cancelled the request to pay Tutor A ₹400 — Wrong tutor');
  assert.equal(said('earnings.update_bank_details', {}), "Changed Tutor A's bank details");
  assert.equal(said('staff.create', { role: 'TUTOR', meet_link_set: true }), 'Created the staff account as Tutor, with their Meet link');
});

// ---------------------------------------------------------------------- run
let failures = 0;
for (const { name, fn } of tests) {
  try { await fn(); console.log(`PASS ${name}`); }
  catch (err) { failures++; console.log(`FAIL ${name}: ${err.stack}`); }
  finally { if (cleanup) await cleanup(); cleanup = null; await settle(); }
}
console.error = quiet;
console.log(`${tests.length - failures}/${tests.length} Tutor Earnings tests passed.`);
window.close(); process.exit(failures ? 1 : 0);
