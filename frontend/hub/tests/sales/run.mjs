// Sales Management tests: the real Syllabus & Plans and Global Pricing pages
// (src/pages/SalesSyllabiPage.jsx, SalesSyllabusPage.jsx,
// SalesSyllabusEditorPage.jsx, SalesPricingPage.jsx) in jsdom, their API
// answered per test by api-stub.js -- an administrator listing and filtering
// syllabuses, writing one as a draft with its chapters and plan types,
// previewing its PDF, publishing it only on confirmation, editing a
// published one through a new draft, and changing the global pricing -- and
// the package prices the editor works out, which must equal the API's
// (backend sales.pricing) to the last fil.
//
//   npm run test:sales
//
// Which callers the Hub routes to each page across the whole Hub is the access
// tests' job (tests/access, paths /sales-syllabus and /sales-pricing).
import assert from 'node:assert/strict';
import { tmpdir } from 'node:os';
import path from 'node:path';
import { fileURLToPath, pathToFileURL } from 'node:url';
import * as esbuild from 'esbuild';
import { JSDOM, VirtualConsole } from 'jsdom';

const here = path.dirname(fileURLToPath(import.meta.url));
const hub = path.resolve(here, '../..');
const src = path.join(hub, 'src');

// ------------------------------------------------------------------ bundle
const bundle = path.join(tmpdir(), `hub-sales-${process.pid}.mjs`);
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
      build.onResolve({ filter: /lib\/api$/ }, (args) => (args.importer.startsWith(src) ? { path: path.join(here, 'api-stub.js') } : undefined));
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
const { mount, act, canOpenPage } = harness;

// ------------------------------------------------------------------ helpers
const clean = (value) => (value || '').replace(/\s+/g, ' ').trim();
const bodyText = () => clean(document.body.textContent);

async function settle(rounds = 8) {
  for (let i = 0; i < rounds; i += 1) {
    await act(async () => {
      await new Promise((resolve) => setTimeout(resolve, 0));
    });
  }
}

async function fire(element, event) {
  await act(async () => {
    element.dispatchEvent(event);
  });
  await settle();
}

const click = (element) => fire(element, new window.MouseEvent('click', { bubbles: true, cancelable: true, button: 0 }));
const keyDown = (element, key) => fire(element, new window.KeyboardEvent('keydown', { key, bubbles: true, cancelable: true }));

async function typeInto(input, value) {
  const setter = Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set;
  await act(async () => {
    setter.call(input, value);
    input.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
}

function button(label, root = document.body) {
  return [...root.querySelectorAll('button')].find(
    (element) => clean(element.textContent) === label || element.getAttribute('aria-label') === label
  );
}

const topDialog = () => [...document.querySelectorAll('[role="dialog"]')].at(-1);

/** Pick `option` from the Radix Select labelled `label`, as the keyboard would open it. */
async function choose(label, option) {
  const trigger = document.querySelector(`[aria-label="${label}"]`) ?? document.getElementById(label);
  assert.ok(trigger, `no select labelled ${label}`);
  trigger.focus();
  await keyDown(trigger, 'Enter');
  const item = [...document.querySelectorAll('[role="option"]')].find((element) => clean(element.textContent) === option);
  assert.ok(item, `no option ${option} in ${label}`);
  await click(item);
}

const rows = () => [...document.querySelectorAll('tbody tr')];
const headers = () => [...document.querySelectorAll('th')].map((th) => clean(th.textContent));
const link = (text) => [...document.querySelectorAll('a')].find((a) => clean(a.textContent) === text);

const mounted = [];
async function open(at, user, options) {
  const page = await mount(at, user, options);
  mounted.push(page);
  return page;
}

// ------------------------------------------------------------------ the API
const ok = (data) => Promise.resolve({ status: 200, data });
const fail = (status, data) => Promise.reject(Object.assign(new Error(`HTTP ${status}`), { response: { status, data } }));

/** Answers keyed "METHOD url"; a value is the body, a function is called with the request. */
function serve(table) {
  globalThis.__salesApi.handler = (entry) => {
    const answer = table[`${entry.method} ${entry.url}`];
    if (answer === undefined) return fail(404, { error: 'NOT_FOUND', message: `No answer for ${entry.method} ${entry.url}` });
    return typeof answer === 'function' ? answer(entry) : ok(answer);
  };
}

const calls = (method, url) => globalThis.__salesApi.calls.filter((entry) => entry.method === method && entry.url === url);

// Downloads and previews are object URLs: recorded, nothing navigates.
const saved = [];
let objectUrls = 0;
URL.createObjectURL = () => `blob:test/${objectUrls++}`;
URL.revokeObjectURL = () => {};
window.HTMLAnchorElement.prototype.click = function click() {
  saved.push({ href: this.href, name: this.download });
};

const input = (id) => document.getElementById(id);
// The editor's "What the PDF will print" panel, { field: line }, and its kept-wording notice,
// { field: [as it prints now, as it would be generated] }.
const wordingShown = () => Object.fromEntries([...document.querySelectorAll('[data-wording]')]
  .map((line) => [line.dataset.wording, clean(line.textContent)]));
const keptShown = () => Object.fromEntries([...document.querySelectorAll('[data-kept]')]
  .map((line) => [line.dataset.kept, [...line.querySelectorAll('span')].map((part) => clean(part.textContent))]));
const menuItem = (label) => [...document.querySelectorAll('[role="menuitem"]')].find((item) => clean(item.textContent) === label);
async function openMenu(trigger) {
  trigger.focus();
  await keyDown(trigger, 'Enter');
}

// ------------------------------------------------------------------ fixtures
const ADMIN = { id: 'admin', role: 'ADMIN', permissions: ['accounts.manage_sales_pricing', 'accounts.manage_sales_syllabi'] };
const ADMIN_WITHOUT = { id: 'admin-2', role: 'ADMIN', permissions: ['accounts.view_all_leads'] };
const MENTOR = { id: 'mentor', role: 'MENTOR', permissions: ['accounts.view_staff_dashboard'] };
const ROOT_MENTOR = { id: 'root', role: 'MENTOR', is_superuser: true, permissions: ['accounts.manage_sales_pricing', 'accounts.manage_sales_syllabi'] };

const SYLLABI = '/api/sales/syllabi/';
const PRICING_URL = '/api/sales/pricing/';
const ID = '11111111-1111-4111-8111-111111111111';
const COPY_ID = '22222222-2222-4222-8222-222222222222';
const at = (path = '') => `${SYLLABI}${ID}/${path}`;
const ASHA = { id: 'admin', name: 'Asha Admin' };

const PRICING = {
  id: 'p-1', version: 1, currency: 'AED', standard_fee: '45', offer_fee: '35', single_payment_percent: '5',
  single_payment_plan_types: ['REGULAR'], note: 'Current offer', effective_from: '2026-11-09T04:00:00+00:00', created_by: ASHA,
};
const PRICING_ANSWER = { current: PRICING, versions: [{ ...PRICING, effective_until: null }] };

const GRADE_6 = [['Patterns In Mathematics', '4', '2'], ['Lines And Angles', '5', '2'], ['Number Play', '4', '2'],
  ['Data Handling And Presentation', '3', '2'], ['Prime Time', '3', '2'], ['Perimeter And Area', '3', '2'], ['Fractions', '5', '2'],
  ['Playing With Constructions', '4', '2'], ['Symmetry', '2', '1'], ['The Other Side Of Zero', '5', '2']];
const chaptersOf = (rows, prefix) => rows.map(([name, regular, revision], index) => ({
  id: `${prefix}-${index}`, position: index + 1, name, regular_classes: regular, revision_classes: revision, bridge_classes: null,
}));
const PACKAGES = [
  { plan_type: 'REGULAR', title: 'Regular Course Package', classes: '38', fee_per_class: '35', total: '1330', single_payment: { price: '1264', saving: '66' } },
  { plan_type: 'REVISION', title: 'Revision Course (Exam Oriented) Package', classes: '19', fee_per_class: '35', total: '665', single_payment: null },
];

function revision(number, extra = {}) {
  const draft = extra.is_draft ?? false;
  return {
    id: `rev-${number}`, number, is_draft: draft, title: 'Grade 6 CBSE', subtitle: 'Detailed Chapter-Wise 1:1 Learning Plan',
    package_title: 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details', grade: 6, board: 'CBSE', syllabus_version: 'New Syllabus',
    structure: 'CHAPTER_WISE', plan_types: ['REGULAR', 'REVISION', 'REGULAR_REVISION'],
    inclusions: ['Personalized 1:1 live sessions', 'Structured CBSE aligned learning', 'Dedicated mentor support'],
    chapters: chaptersOf(GRADE_6, `r${number}`), totals: { regular: '38', revision: '19', bridge: '0' }, packages: PACKAGES,
    subtitle_display: 'Detailed Chapter-Wise 1:1 Learning Plan', package_title_display: 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details',
    created_at: '2026-11-08T04:00:00+00:00', created_by: ASHA, updated_at: `2026-11-09T05:00:0${number}.123456+05:30`, updated_by: ASHA,
    published_at: draft ? null : '2026-11-08T06:00:00+00:00', published_by: draft ? null : ASHA,
    ...extra,
  };
}

function detailOf({ published = null, draft = null, status } = {}) {
  const history = [draft, published].filter(Boolean).map((rev) => ({
    number: rev.number, state: rev.is_draft ? 'DRAFT' : 'PUBLISHED', title: rev.title, created_at: rev.created_at,
    created_by: ASHA, published_at: rev.published_at, published_by: rev.published_by,
  }));
  return {
    id: ID, status: status ?? (published ? 'PUBLISHED' : 'DRAFT'), structure_locked: Boolean(published), reference: null,
    created_at: '2026-11-08T04:00:00+00:00', created_by: ASHA, updated_at: '2026-11-09T05:00:00+00:00', updated_by: ASHA,
    deactivated_at: null, deactivated_by: null, published, draft, history, similar: [], pricing: PRICING,
  };
}

const ROW = {
  id: ID, status: 'PUBLISHED', revision: 1, published_revision: 1, draft_revision: 2, title: 'Grade 6 CBSE', grade: 6, board: 'CBSE',
  syllabus_version: 'New Syllabus', structure: 'CHAPTER_WISE', plan_types: ['REGULAR', 'REVISION', 'REGULAR_REVISION'], chapter_count: 10,
  totals: { regular: '38', revision: '19', bridge: null }, updated_at: '2026-11-09T05:00:00+00:00', updated_by: ASHA,
};
const BRIDGE_ROW = {
  ...ROW, id: COPY_ID, status: 'DRAFT', published_revision: null, draft_revision: 1, title: 'Grade 7 CBSE', grade: 7,
  syllabus_version: '', structure: 'BRIDGE_COURSE', plan_types: ['BRIDGE_COURSE'], chapter_count: 30,
  totals: { regular: null, revision: null, bridge: '30' },
};
const list = (results, count = results.length) => ({ results, count, page: 1, page_size: 25 });

// ------------------------------------------------------------------ the tests
const tests = [];
const test = (name, fn) => tests.push({ name, fn });

test('Prices: the editor prices packages exactly as the API does, rounding only the single payment, to the nearest unit', () => {
  const grade6 = chaptersOf(GRADE_6, 'c');
  assert.deepEqual(harness.packagePrices(['REGULAR_REVISION'], grade6, PRICING), PACKAGES);
  assert.deepEqual(harness.packagePrices(['CHAPTER_PLAN'], grade6, PRICING), []);
  assert.deepEqual(harness.packagePrices(['REVISION'], grade6, PRICING).map((p) => p.title), ['Revision Course (Exam Oriented) Package']);
  // Half classes at a fee with cents: every fil kept, and only the single payment rounded (backend tests_pricing).
  const halves = [{ regular_classes: '1', revision_classes: '19.5', bridge_classes: null }];
  const [revisionCard] = harness.packagePrices(['REVISION'], halves, { ...PRICING, offer_fee: '35.25', single_payment_plan_types: ['REVISION'] });
  assert.equal(revisionCard.total, '687.375');
  assert.deepEqual(revisionCard.single_payment, { price: '653', saving: '34.375' });
  // Grade 9: 2,765 less 5% is 2,626.75 -> 2,627, saving 138; a half rounds up (Grade 6: 1,263.50 -> 1,264, in PACKAGES).
  const grade9 = [{ regular_classes: '79', revision_classes: '41', bridge_classes: null }];
  assert.deepEqual(harness.packagePrices(['REGULAR'], grade9, PRICING)[0].single_payment, { price: '2627', saving: '138' });
  // Nothing rounded on the way: 492.10 less 5% is 467.495 -> 467 (not 467.50 -> 468); 3,995.499375 -> 3,995.
  const fils = [{ regular_classes: '14', revision_classes: '1', bridge_classes: null }];
  assert.deepEqual(harness.packagePrices(['REGULAR'], fils, { ...PRICING, offer_fee: '35.15' })[0].single_payment, { price: '467', saving: '25.1' });
  const quarter = [{ regular_classes: '59.5', revision_classes: '1', bridge_classes: null }, { regular_classes: '59.5', revision_classes: '1', bridge_classes: null }];
  const [quarterCard] = harness.packagePrices(['REGULAR'], quarter, { ...PRICING, offer_fee: '35.25', single_payment_percent: '4.75' });
  assert.deepEqual([quarterCard.classes, quarterCard.total, quarterCard.single_payment], ['119', '4194.75', { price: '3995', saving: '199.75' }]);
  assert.equal(harness.formatAmount('24379.875', 'INR'), 'INR 24,379.875');
  // Whole cents, as the PDF prints them (backend sales.pdf.money).
  assert.deepEqual(['122.5', '1067.5', '35', '0.5'].map((value) => harness.formatAmount(value, 'AED')),
    ['AED 122.50', 'AED 1,067.50', 'AED 35', 'AED 0.50']);
  assert.deepEqual(['1', '1.5', '99.5', '1.25', '100', 'x', ''].map((text) => harness.toHalves(text)), [2n, 3n, 199n, null, null, null, null]);
});

test("Form: a payload carries only its structure's counts; the API's per-row errors land on their fields", () => {
  const form = {
    title: ' Grade 7 CBSE ', subtitle: '', package_title: '', grade: '7', board: 'CBSE', syllabus_version: '', structure: 'BRIDGE_COURSE',
    plan_types: ['REGULAR'], inclusions: ['A', ' '], chapters: [{ key: 'k', id: null, name: 'Ratios', regular_classes: '2', revision_classes: '1', bridge_classes: '1' }],
  };
  // The PDF's three lines are generated from the structure, grade, board and version, and saved as they print (D6).
  assert.deepEqual(harness.payloadOf(form), {
    title: 'Grade 7 CBSE', subtitle: 'Detailed Bridge Course Curriculum', package_title: 'Grade 7 CBSE – 1:1 Tuition Packages & Fee Details',
    grade: 7, board: 'CBSE', syllabus_version: '', structure: 'BRIDGE_COURSE',
    plan_types: ['BRIDGE_COURSE'], inclusions: ['A'], chapters: [{ name: 'Ratios', bridge_classes: '1' }],
  });
  // Nothing to type, so nothing to flag: only an Others syllabus's title is typed (D1).
  assert.deepEqual(harness.formErrors({ ...form, title: '', chapters: [{ ...form.chapters[0], name: '', bridge_classes: '1.25' }] }), {
    'chapters.0.name': 'Enter the chapter name.',
    'chapters.0.bridge_classes': 'Use whole or half classes, such as 2 or 1.5.',
  });
  assert.deepEqual(harness.formErrors({ ...form, board: 'Others', title: ' ' }).title, 'Enter the title the PDF shows.');
  assert.deepEqual(harness.apiFieldErrors({ grade: ['Too high.'], chapters: { 2: { revision_classes: ['Use whole or half classes, such as 2 or 1.5.'] } } }), {
    grade: 'Too high.', 'chapters.2.revision_classes': 'Use whole or half classes, such as 2 or 1.5.',
  });
  assert.deepEqual(harness.apiFieldErrors({ chapters: { non_field_errors: ['This list may not be empty.'] } }), { chapters: 'This list may not be empty.' });
});

test('Syllabus & Plans: every syllabus with its grade, board, version, structure, plans, classes and status; filters go to the API', async () => {
  serve({ [`GET ${SYLLABI}`]: list([ROW, BRIDGE_ROW]) });
  await open('/sales-syllabus?status=PUBLISHED&structure=CHAPTER_WISE&board=CBSE&grade=6&q=grade', ADMIN);
  assert.deepEqual(calls('GET', SYLLABI)[0].params,
    { page: 1, page_size: 25, q: 'grade', status: 'PUBLISHED', structure: 'CHAPTER_WISE', board: 'CBSE', grade: '6' });
  assert.deepEqual(headers(), ['Syllabus', 'Grade', 'Board', 'Version', 'Structure', 'Plan types', 'Classes', 'Status', 'Last updated', 'Actions']);
  const cells = (row) => [...row.querySelectorAll('td')].map((td) => clean(td.textContent));
  assert.deepEqual(cells(rows()[0]).slice(0, 8), ['Grade 6 CBSE10 chapters', 'Grade 6', 'CBSE', 'New Syllabus', 'Chapter-wise',
    'RegularRevisionRegular + Revision', '38 Regular · 19 Revision', 'PublishedDraft r2']);
  assert.deepEqual(cells(rows()[1]).slice(0, 8), ['Grade 7 CBSE30 days', 'Grade 7', 'CBSE', '—', 'Bridge Course', 'Bridge Course',
    '30 classes', 'Draft']);
  assert.ok(link('New syllabus'), 'a new syllabus is a click away');
  assert.ok(link('Global pricing'));
});

test('Syllabus & Plans: deactivating asks first; duplicating opens the copy as a new draft', async () => {
  serve({
    [`GET ${SYLLABI}`]: list([ROW]),
    [`POST ${at('deactivate/')}`]: detailOf({ published: revision(1), status: 'INACTIVE' }),
    [`POST ${at('duplicate/')}`]: { ...detailOf({ draft: revision(1, { is_draft: true }) }), id: COPY_ID },
    [`GET ${SYLLABI}${COPY_ID}/`]: { ...detailOf({ draft: revision(1, { is_draft: true, title: 'Grade 6 CBSE (Copy)' }) }), id: COPY_ID },
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
  });
  const page = await open('/sales-syllabus', ADMIN);
  await openMenu(button('Actions for Grade 6 CBSE'));
  assert.deepEqual([...document.querySelectorAll('[role="menuitem"]')].map((item) => clean(item.textContent)),
    ['View', 'Edit draft', 'Preview PDF', 'Download PDF', 'Publish…', 'Duplicate', 'Deactivate']);
  // While a PDF is being drawn, the page says so and the menus offer no second one.
  globalThis.__salesApi.handler = ((serveFn) => (entry) =>
    entry.url === at('pdf/') ? new Promise(() => {}) : serveFn(entry))(globalThis.__salesApi.handler);
  await click(menuItem('Preview PDF'));
  assert.match(bodyText(), /Drawing the PDF…/);
  await openMenu(button('Actions for Grade 6 CBSE'));
  assert.equal(menuItem('Download PDF').getAttribute('data-disabled'), '');
  await click(menuItem('Deactivate'));
  assert.equal(calls('POST', at('deactivate/')).length, 0, 'nothing is sent before the confirmation');
  assert.match(clean(topDialog().textContent), /Deactivate this syllabus\?.*Nothing is deleted/);
  await click(button('Deactivate', topDialog()));
  assert.equal(calls('POST', at('deactivate/')).length, 1);
  assert.match(bodyText(), /Grade 6 CBSE is inactive: it is hidden from the sales to come\./);

  await openMenu(button('Actions for Grade 6 CBSE'));
  await click(menuItem('Duplicate'));
  assert.equal(page.location().pathname, `/sales-syllabus/${COPY_ID}/edit`);
  // The copy keeps its "(Copy)" title as saved, with the standard one offered beside it (D8).
  assert.equal(input('syllabus-title'), null, 'no title to type');
  assert.equal(wordingShown().title, 'Grade 6 CBSE (Copy)');
  assert.deepEqual(keptShown(), { title: ['Grade 6 CBSE (Copy)', 'Grade 6 CBSE'] });
  assert.match(bodyText(), /Copied Grade 6 CBSE as a new draft/);
  await settle();
  assert.equal(page.location().state, null, 'the notice is shown once: Back or a reload never shows it again');
});

test('New syllabus: nothing is sent until the form is complete; chapters are added, moved and totalled as they are typed', async () => {
  const created = detailOf({ draft: revision(1, { is_draft: true }) });
  serve({
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`POST ${SYLLABI}`]: created,
    [`GET ${at()}`]: created,
  });
  const page = await open('/sales-syllabus/new', ADMIN);
  // Structure, grade, board and version, in that order: the PDF's lines are generated, never typed.
  const basics = [...document.querySelectorAll('#syllabus-structure-CHAPTER_WISE, #syllabus-grade, #syllabus-board, #syllabus-version')];
  assert.deepEqual(basics.map((element) => element.id), ['syllabus-structure-CHAPTER_WISE', 'syllabus-grade', 'syllabus-board', 'syllabus-version']);
  for (const id of ['syllabus-title', 'syllabus-subtitle', 'syllabus-package-title']) assert.equal(input(id), null, `no ${id} to type`);
  assert.deepEqual(wordingShown(), {
    title: 'Shown once a grade is chosen', subtitle: 'Detailed Chapter-Wise 1:1 Learning Plan', package_title: 'Shown once a grade is chosen',
  });
  await click(button('Save draft'));
  assert.equal(calls('POST', SYLLABI).length, 0);
  assert.match(bodyText(), /Choose the grade\..*Enter the chapter name\. Enter the number of classes\./);
  assert.doesNotMatch(bodyText(), /Enter the title the PDF shows/);

  await choose('syllabus-grade', 'Grade 6');
  assert.deepEqual(wordingShown(), {
    title: 'Grade 6 CBSE', subtitle: 'Detailed Chapter-Wise 1:1 Learning Plan', package_title: 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details',
  });
  await typeInto(input('chapter-0-name'), 'Fractions');
  await typeInto(input('chapter-0-regular_classes'), '5');
  await typeInto(input('chapter-0-revision_classes'), '2');
  await click(button('Add chapter'));
  assert.equal(document.activeElement, input('chapter-1-name'), 'a new row is ready for its name');
  await typeInto(input('chapter-1-name'), 'Symmetry');
  await typeInto(input('chapter-1-regular_classes'), '4');
  await typeInto(input('chapter-1-revision_classes'), '1.5');
  await click(button('Move chapter 2 up'));
  assert.equal(input('chapter-0-name').value, 'Symmetry');
  assert.match(bodyText(), /Total Regular classes: 9·Total Revision classes: 3\.5/);
  assert.doesNotMatch(bodyText(), /Enter the title the PDF shows|Enter the chapter name/, 'a corrected field is no longer flagged');
  // Priced as typed: 9 x AED 35 = 315, less 5% paid at once = 299.25 -> 299.
  assert.match(bodyText(), /Regular Course Package9 Classes.*AED 315.*Single payment: AED 299 \(saves AED 16\)/);
  assert.match(bodyText(), /Revision Course \(Exam Oriented\) Package3\.5 Classes.*AED 122\.50(?!\d)/);

  await click(button('Save draft'));
  const [sent] = calls('POST', SYLLABI);
  assert.deepEqual(sent.data.chapters, [
    { name: 'Symmetry', regular_classes: '4', revision_classes: '1.5' },
    { name: 'Fractions', regular_classes: '5', revision_classes: '2' },
  ]);
  assert.deepEqual([sent.data.title, sent.data.grade, sent.data.board, sent.data.plan_types],
    ['Grade 6 CBSE', 6, 'CBSE', ['REGULAR', 'REVISION', 'REGULAR_REVISION']]);
  // All three lines saved as generated, through the same create call (D6).
  assert.deepEqual([sent.data.subtitle, sent.data.package_title, sent.data.syllabus_version],
    ['Detailed Chapter-Wise 1:1 Learning Plan', 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details', '']);
  assert.equal(page.location().pathname, `/sales-syllabus/${ID}/edit`);
  assert.match(bodyText(), /Saved as a draft\. Preview it, then publish it when it is ready\./);
});

test("New syllabus: the API's refusal of one chapter's count is shown on that chapter", async () => {
  serve({
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`POST ${SYLLABI}`]: () => fail(400, { error: 'VALIDATION_ERROR', message: 'Check the syllabus details.',
      fields: { chapters: { 0: { revision_classes: ['Ensure that there are no more than 1 decimal places.'] } } } }),
  });
  await open('/sales-syllabus/new', ADMIN);
  await choose('syllabus-grade', 'Grade 6');
  await typeInto(input('chapter-0-name'), 'Fractions');
  await typeInto(input('chapter-0-regular_classes'), '5');
  await typeInto(input('chapter-0-revision_classes'), '2');
  await click(button('Save draft'));
  assert.equal(input('chapter-0-revision_classes').getAttribute('aria-invalid'), 'true');
  assert.match(bodyText(), /Ensure that there are no more than 1 decimal places\./);
});

test('New syllabus: a Bridge Course counts days of classes, is sold as itself, and previews its PDF unsaved', async () => {
  serve({
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    'POST /api/sales/syllabi/pdf-preview/': { size: 10 },
  });
  await open('/sales-syllabus/new', ADMIN);
  await click(input('syllabus-structure-BRIDGE_COURSE'));
  assert.ok(input('chapter-0-bridge_classes'), 'one count a day');
  assert.equal(input('chapter-0-regular_classes'), null);
  assert.match(bodyText(), /A Bridge Course is sold as the whole course, or by the day: BDEs choose any of its days when quoting/);
  assert.doesNotMatch(bodyText(), /sold as one plan/);
  await choose('syllabus-grade', 'Grade 7');
  // A Bridge Course takes its own line under the title; its title and packages heading as a chapter-wise one's (D2, D7).
  assert.deepEqual(wordingShown(), {
    title: 'Grade 7 CBSE', subtitle: 'Detailed Bridge Course Curriculum', package_title: 'Grade 7 CBSE – 1:1 Tuition Packages & Fee Details',
  });
  await typeInto(input('chapter-0-name'), 'Ratios');
  await typeInto(input('chapter-0-bridge_classes'), '1');
  assert.match(bodyText(), /Total classes: 1.*Bridge Course Package1 Class.*AED 35/);

  // A stale CSRF token refuses the first try (its body a blob, as a PDF request's is): it is sent once more.
  let previews = 0;
  globalThis.__salesApi.handler = ((serveFn) => (entry) => {
    if (entry.url === '/api/sales/syllabi/pdf-preview/' && previews++ === 0) {
      return fail(403, new Blob([JSON.stringify({ detail: 'CSRF Failed: CSRF token from the X-CSRFToken HTTP header incorrect.' })]));
    }
    return serveFn(entry);
  })(globalThis.__salesApi.handler);
  await click(button('Preview PDF'));
  assert.equal(calls('POST', '/api/sales/syllabi/pdf-preview/').length, 2);
  assert.deepEqual(globalThis.__salesApi.calls.filter((entry) => entry.method !== 'GET').map((entry) => entry.method),
    ['POST', 'CSRF', 'POST'], 'a fresh token is fetched between the two tries');
  assert.deepEqual(calls('CSRF', '')[0].params, { refresh: true });
  const preview = calls('POST', '/api/sales/syllabi/pdf-preview/')[1];
  assert.deepEqual(preview.params, { disposition: 'inline' });
  assert.deepEqual([preview.data.structure, preview.data.plan_types, preview.data.chapters],
    ['BRIDGE_COURSE', ['BRIDGE_COURSE'], [{ name: 'Ratios', bridge_classes: '1' }]]);
  assert.deepEqual([preview.data.title, preview.data.subtitle, preview.data.package_title],
    ['Grade 7 CBSE', 'Detailed Bridge Course Curriculum', 'Grade 7 CBSE – 1:1 Tuition Packages & Fee Details'],
    'the preview draws the generated lines');
  assert.match(clean(topDialog().textContent), /PDF preview/);
  assert.ok(topDialog().querySelector('iframe[src^="blob:test/"]'), 'the PDF shows in the dialog');
});

test("A draft of a published syllabus: saved without touching the published revision, then published only on confirmation", async () => {
  let current = detailOf({ published: revision(1), draft: revision(2, { is_draft: true, title: 'Grade 6 CBSE (2027)' }) });
  serve({
    [`GET ${at()}`]: () => ok(current),
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`PUT ${at('draft/')}`]: (entry) => {
      current = detailOf({ published: revision(1), draft: revision(2, { is_draft: true, title: entry.data.title, updated_at: '2026-11-09T06:00:00.654321+05:30' }) });
      return ok(current);
    },
    [`POST ${at('publish/')}`]: () => ok(detailOf({ published: revision(2, { title: 'Grade 6 CBSE 2027' }) })),
  });
  const page = await open(`/sales-syllabus/${ID}/edit`, ADMIN);
  // Saved with a title of its own: kept exactly as it is, the standard one offered beside it (D4).
  assert.equal(wordingShown().title, 'Grade 6 CBSE (2027)');
  assert.deepEqual(keptShown(), { title: ['Grade 6 CBSE (2027)', 'Grade 6 CBSE'] });
  assert.doesNotMatch(bodyText(), /unsaved changes/, 'loading it changes nothing');
  assert.equal(button('Save draft').disabled, true, 'nothing to save on load');
  assert.equal(input('syllabus-structure-BRIDGE_COURSE').disabled, true, 'the structure is fixed once published');
  // Changing the version never replaces the kept wording: the standard alternative follows it.
  await choose('syllabus-version', 'Old Syllabus');
  assert.equal(wordingShown().title, 'Grade 6 CBSE (2027)');
  assert.deepEqual(keptShown(), { title: ['Grade 6 CBSE (2027)', 'Grade 6 CBSE (Old Syllabus)'] });
  await choose('syllabus-version', 'New Syllabus');
  assert.equal(button('Save draft').disabled, true, 'back as saved');
  await click(button('Use standard wording'));
  assert.deepEqual(keptShown(), {}, 'the notice goes once the standard wording is chosen');
  assert.equal(wordingShown().title, 'Grade 6 CBSE');
  await click(button('Save draft'));
  const [put] = calls('PUT', at('draft/'));
  assert.equal(put.data.updated_at, '2026-11-09T05:00:02.123456+05:30', 'the save names the draft it edited');
  assert.deepEqual([put.data.title, put.data.subtitle, put.data.package_title],
    ['Grade 6 CBSE', 'Detailed Chapter-Wise 1:1 Learning Plan', 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details']);
  assert.match(bodyText(), /Draft revision 2 saved\. The published revision 1 is unchanged\./);

  await click(button('Publish…'));
  assert.equal(calls('POST', at('publish/')).length, 0);
  assert.match(clean(topDialog().textContent), /Publish revision 2\?.*becomes what BDEs sell from\. Revision 1 stays in the history, unchanged\./);
  // The admin checks the three lines the PDF will print before anything is published.
  assert.match(clean(topDialog().textContent), new RegExp('What the PDF will print\\s*TitleGrade 6 CBSE\\s*'
    + 'Line under the titleDetailed Chapter-Wise 1:1 Learning Plan\\s*Packages page headingGrade 6 CBSE – 1:1 Tuition Packages & Fee Details'));
  await click(button('Publish', topDialog()));
  assert.deepEqual(calls('POST', at('publish/'))[0].data, { revision: 2, updated_at: '2026-11-09T06:00:00.654321+05:30' });
  assert.equal(page.location().pathname, `/sales-syllabus/${ID}`);
});

test("Publishing from the editor publishes the draft it shows: one saved again elsewhere is refused, not published", async () => {
  let current = detailOf({ published: revision(1), draft: revision(2, { is_draft: true }) });
  serve({
    [`GET ${at()}`]: () => ok(current),
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`POST ${at('publish/')}`]: () => ok(detailOf({ published: revision(2) })),
  });
  await open(`/sales-syllabus/${ID}/edit`, ADMIN);
  // Someone else saves the draft while this editor shows it.
  current = detailOf({ published: revision(1), draft: revision(2, { is_draft: true, updated_at: '2026-11-09T07:00:00.000001+05:30' }) });
  await click(button('Publish…'));
  assert.match(clean(topDialog().textContent), /This draft was saved again since you opened it/);
  assert.equal(button('Publish', topDialog()).disabled, true);
  assert.equal(calls('POST', at('publish/')).length, 0);
  // The page hears of it: closing the dialog leaves the way to the newer draft in reach.
  await click(button('Cancel', topDialog()));
  assert.ok(button('Reload the latest version'), 'the editor offers to reload the newer draft');
});

test('The editor: a failed pricing load says so and retries; starting a draft someone else started opens theirs', async () => {
  let pricingAnswers = 0;
  serve({
    [`GET ${at()}`]: () => ok(detailOf({ draft: revision(1, { is_draft: true }) })),
    [`GET ${PRICING_URL}`]: () => (pricingAnswers++ === 0 ? fail(500, {}) : ok(PRICING_ANSWER)),
  });
  await open(`/sales-syllabus/${ID}/edit`, ADMIN);
  assert.match(bodyText(), /Could not load the pricing\./);
  assert.doesNotMatch(bodyText(), /No pricing is set up yet/);
  await click(button('Try again'));
  assert.match(bodyText(), /Priced at pricing version 1/);
  assert.equal(calls('PUT', at('draft/')).length, 0, 'retrying the pricing saves nothing');
  await mounted.pop().unmount();

  // Nor does it create anything on a new syllabus's form.
  pricingAnswers = 0;
  serve({ [`GET ${PRICING_URL}`]: () => (pricingAnswers++ === 0 ? fail(500, {}) : ok(PRICING_ANSWER)) });
  await open('/sales-syllabus/new', ADMIN);
  await click(button('Try again'));
  assert.equal(calls('POST', SYLLABI).length, 0);
  assert.doesNotMatch(bodyText(), /Check the highlighted fields/);
  await mounted.pop().unmount();

  serve({
    [`GET ${at()}`]: () => ok(detailOf({ published: revision(1) })),
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`POST ${at('draft/')}`]: () => fail(409, { error: 'DRAFT_EXISTS', message: 'This syllabus already has a draft. Open it to keep editing.' }),
  });
  await open(`/sales-syllabus/${ID}/edit`, ADMIN);
  await click(button('Start a draft'));
  // Meanwhile another administrator started it: the editor opens theirs.
  serve({
    [`GET ${at()}`]: () => ok(detailOf({ published: revision(1), draft: revision(2, { is_draft: true, title: 'Theirs' }) })),
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`POST ${at('draft/')}`]: () => fail(409, { error: 'DRAFT_EXISTS', message: 'This syllabus already has a draft. Open it to keep editing.' }),
  });
  await click(button('Start a draft', topDialog()));
  assert.equal(wordingShown().title, 'Theirs');
});

// ------------------------------------------------------------------ the PDF's generated wording

// The ten reference PDFs (eduport-plus/syllabus), as each prints its three lines.
const REFERENCE_WORDING = [
  ['6th (New Syllabus)', 'CHAPTER_WISE', 6, 'New Syllabus', 'Grade 6 CBSE'],
  ['6th (Old Syllabus)', 'CHAPTER_WISE', 6, 'Old Syllabus', 'Grade 6 CBSE (Old Syllabus)'],
  ['7th (New Syllabus)', 'CHAPTER_WISE', 7, 'New Syllabus', 'Grade 7 CBSE'],
  ['7th (Old Syllabus)', 'CHAPTER_WISE', 7, 'Old Syllabus', 'Grade 7 CBSE (Old Syllabus)'],
  ['8th (New Syllabus)', 'CHAPTER_WISE', 8, 'New Syllabus', 'Grade 8 CBSE'],
  ['8th (Old Syllabus)', 'CHAPTER_WISE', 8, 'Old Syllabus', 'Grade 8 CBSE (Old Syllabus)'],
  ['9th Plan & Price', 'CHAPTER_WISE', 9, '', 'Grade 9 CBSE'],
  ['10th Plan & Price', 'CHAPTER_WISE', 10, '', 'Grade 10 CBSE'],
  ['7th Grade Bridge Course', 'BRIDGE_COURSE', 7, '', 'Grade 7 CBSE'],
  ['9th Grade Bridge Course', 'BRIDGE_COURSE', 9, '', 'Grade 9 CBSE'],
].map(([pdf, structure, grade, version, title]) => ({
  pdf, form: { structure, grade: String(grade), board: 'CBSE', syllabus_version: version, title: '' },
  printed: {
    title,
    subtitle: structure === 'BRIDGE_COURSE' ? 'Detailed Bridge Course Curriculum' : 'Detailed Chapter-Wise 1:1 Learning Plan',
    package_title: `Grade ${grade} CBSE – 1:1 Tuition Packages & Fee Details`,
  },
}));

test('Wording: the ten reference PDFs’ title, line under it and packages heading are generated exactly', () => {
  for (const { pdf, form, printed } of REFERENCE_WORDING) {
    assert.deepEqual(harness.generatedWording(form), printed, pdf);
    assert.ok(!/Syllabus/.test(printed.package_title), `${pdf}: the packages heading never names the version`);
  }
  // An en dash with a space each side, and "Fee Details" (D7).
  assert.ok(REFERENCE_WORDING.every(({ printed }) => printed.package_title.includes(' – 1:1 Tuition Packages & Fee Details')));
  const title = (grade, board, version) => harness.generatedTitle({ grade, board, syllabus_version: version });
  // Old adds its version, however it was typed; New and none add nothing; any other version is named as it is.
  assert.deepEqual(['Old Syllabus', ' old syllabus ', 'OLD SYLLABUS'].map((version) => title('6', 'CBSE', version)),
    ['Grade 6 CBSE (Old Syllabus)', 'Grade 6 CBSE (Old Syllabus)', 'Grade 6 CBSE (Old Syllabus)']);
  assert.deepEqual(['New Syllabus', 'new syllabus', '', null].map((version) => title('6', 'CBSE', version)),
    ['Grade 6 CBSE', 'Grade 6 CBSE', 'Grade 6 CBSE', 'Grade 6 CBSE']);
  assert.equal(title('6', 'CBSE', 'Syllabus 2027'), 'Grade 6 CBSE (Syllabus 2027)');
  // The other curricula follow the same pattern; Others names none, so its title starts from "Grade 6" (D1).
  assert.deepEqual(['ICSE', 'IGCSE', 'IB'].map((board) => title('12', board, 'Old Syllabus')),
    ['Grade 12 ICSE (Old Syllabus)', 'Grade 12 IGCSE (Old Syllabus)', 'Grade 12 IB (Old Syllabus)']);
  assert.deepEqual([title('6', 'Others', ''), title('6', 'Others', 'Old Syllabus'), title('', 'CBSE', '')],
    ['Grade 6', 'Grade 6 (Old Syllabus)', '']);
  const others = harness.generatedWording({ structure: 'CHAPTER_WISE', grade: '6', board: 'Others', syllabus_version: 'Old Syllabus', title: ' Grade 6 Cambridge ' });
  assert.deepEqual(others, {
    title: 'Grade 6 Cambridge', subtitle: 'Detailed Chapter-Wise 1:1 Learning Plan', package_title: 'Grade 6 Others – 1:1 Tuition Packages & Fee Details',
  });
  assert.deepEqual(harness.generatedWording({ structure: 'BRIDGE_COURSE', grade: '', board: 'CBSE', syllabus_version: '', title: '' }),
    { title: '', subtitle: 'Detailed Bridge Course Curriculum', package_title: '' });
});

test('Wording: what each reference syllabus prints today (sales.reference_syllabi, sales.wording) is exactly what is generated', () => {
  // The loader's payloads: an empty line under the title, the Old ones' packages heading stored explicitly.
  const stored = {
    '6th (Old Syllabus)': 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details',
    '7th (Old Syllabus)': 'Grade 7 CBSE – 1:1 Tuition Packages & Fee Details',
    '8th (Old Syllabus)': 'Grade 8 CBSE – 1:1 Tuition Packages & Fee Details',
  };
  for (const { pdf, form, printed } of REFERENCE_WORDING) {
    const loaded = { ...form, title: printed.title, subtitle: '', package_title: stored[pdf] ?? '' };
    assert.deepEqual(harness.printedWording(loaded), printed, `${pdf} prints the same through the backend's defaults`);
    assert.equal(harness.formFrom({ ...loaded, grade: Number(form.grade), plan_types: [], inclusions: [], chapters: [] }).wording, 'generated', pdf);
  }
  // The backend's default packages heading follows the title, so an Old one left empty would name its version: never generated.
  assert.equal(harness.printedWording({ title: 'Grade 6 CBSE (Old Syllabus)', subtitle: '', package_title: '', structure: 'CHAPTER_WISE' }).package_title,
    'Grade 6 CBSE (Old Syllabus) – 1:1 Tuition Packages & Fee Details');
});

test('Wording: a draft keeps its own wording exactly until "Use standard wording"; versions of its own stay', () => {
  const saved = (extra) => harness.formFrom(revision(2, { is_draft: true, ...extra }));
  // Stored explicitly as generated (the live revisions): nothing kept, and it saves what it shows.
  const standard = saved({});
  assert.equal(standard.wording, 'generated');
  assert.deepEqual(harness.differingWording(standard), []);
  assert.ok(harness.sameContent(standard, saved({})));
  // A "(Copy)" title is kept as saved -- also when the grade changes -- with the standard one beside it (D8).
  const copy = saved({ title: 'Grade 6 CBSE (Copy)' });
  assert.equal(copy.wording, 'kept');
  assert.deepEqual(harness.differingWording(copy), ['title']);
  assert.equal(harness.payloadOf(copy).title, 'Grade 6 CBSE (Copy)');
  const regraded = harness.withBasics(copy, { grade: '7' });
  assert.deepEqual([harness.payloadOf(regraded).title, harness.generatedWording(regraded).title], ['Grade 6 CBSE (Copy)', 'Grade 7 CBSE']);
  assert.deepEqual(harness.payloadOf(harness.withStandardWording(regraded)).title, 'Grade 7 CBSE');
  // An Old draft with an empty packages heading prints the title's: kept, and saved back exactly as it was stored.
  const old = saved({
    title: 'Grade 6 CBSE (Old Syllabus)', syllabus_version: 'Old Syllabus', subtitle: '', package_title: '',
    subtitle_display: 'Detailed Chapter-Wise 1:1 Learning Plan', package_title_display: 'Grade 6 CBSE (Old Syllabus) – 1:1 Tuition Packages & Fee Details',
  });
  assert.deepEqual(harness.differingWording(old), ['package_title']);
  const { title, subtitle, package_title: packageTitle } = harness.payloadOf(old);
  assert.deepEqual([title, subtitle, packageTitle], ['Grade 6 CBSE (Old Syllabus)', '', '']);
  assert.deepEqual(harness.formWording(old).package_title, 'Grade 6 CBSE (Old Syllabus) – 1:1 Tuition Packages & Fee Details');
  assert.deepEqual(harness.generatedWording(old).package_title, 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details');
  // A version of its own (D3) is listed as saved, and its title is the standard one for it.
  const own = saved({ syllabus_version: 'Syllabus 2027', title: 'Grade 6 CBSE (Syllabus 2027)' });
  assert.equal(own.wording, 'generated');
  assert.deepEqual(harness.versionOptions('Syllabus 2027').map((option) => option.label),
    ['None', 'New Syllabus', 'Old Syllabus', 'Syllabus 2027 (as saved)']);
  assert.deepEqual(harness.versionOptions('Old Syllabus').map((option) => option.value), ['', 'New Syllabus', 'Old Syllabus']);
  assert.deepEqual(harness.versionOptions().map((option) => option.label), ['None', 'New Syllabus', 'Old Syllabus']);
  // Others: the title starts from "Grade 6" and follows the grade and version until something is typed (D1).
  const others = harness.withBasics({ ...harness.emptyForm(), grade: '6' }, { board: 'Others' });
  assert.equal(others.title, 'Grade 6');
  assert.equal(harness.withBasics(others, { syllabus_version: 'Old Syllabus' }).title, 'Grade 6 (Old Syllabus)');
  const typed = harness.withBasics({ ...others, title: 'Grade 6 Cambridge' }, { grade: '7' });
  assert.equal(typed.title, 'Grade 6 Cambridge');
  assert.equal(harness.payloadOf(typed).title, 'Grade 6 Cambridge');
});

test('New syllabus: the PDF preview follows the structure, grade, board and version; Others takes a typed title', async () => {
  serve({ [`GET ${PRICING_URL}`]: PRICING_ANSWER, [`POST ${SYLLABI}`]: detailOf({ draft: revision(1, { is_draft: true }) }), [`GET ${at()}`]: detailOf({ draft: revision(1, { is_draft: true }) }) });
  await open('/sales-syllabus/new', ADMIN);
  await choose('syllabus-grade', 'Grade 8');
  await choose('syllabus-version', 'Old Syllabus');
  assert.deepEqual(wordingShown(), {
    title: 'Grade 8 CBSE (Old Syllabus)', subtitle: 'Detailed Chapter-Wise 1:1 Learning Plan',
    package_title: 'Grade 8 CBSE – 1:1 Tuition Packages & Fee Details',
  });
  await choose('syllabus-board', 'ICSE');
  assert.equal(wordingShown().title, 'Grade 8 ICSE (Old Syllabus)');
  assert.equal(input('inclusion-1').value, 'Structured ICSE aligned learning', 'the inclusions still follow the board');
  await click(input('syllabus-structure-BRIDGE_COURSE'));
  assert.deepEqual(wordingShown(), {
    title: 'Grade 8 ICSE (Old Syllabus)', subtitle: 'Detailed Bridge Course Curriculum',
    package_title: 'Grade 8 ICSE – 1:1 Tuition Packages & Fee Details',
  });
  await choose('syllabus-version', 'None');
  assert.equal(wordingShown().title, 'Grade 8 ICSE');
  assert.deepEqual(keptShown(), {}, 'a new syllabus has nothing kept');
  // Others: the one title still typed, prefilled from the grade (D1).
  assert.equal(input('syllabus-title'), null);
  await choose('syllabus-board', 'Others');
  assert.equal(input('syllabus-title').value, 'Grade 8');
  await choose('syllabus-grade', 'Grade 9');
  assert.equal(input('syllabus-title').value, 'Grade 9', 'it follows the grade until something is typed');
  await typeInto(input('syllabus-title'), '');
  assert.equal(wordingShown().title, '—', 'an emptied title shows as missing, not as waiting for a grade');
  await typeInto(input('syllabus-title'), 'Grade 9 Cambridge');
  assert.equal(wordingShown().title, 'Grade 9 Cambridge');
  await typeInto(input('chapter-0-name'), 'Ratios');
  await typeInto(input('chapter-0-bridge_classes'), '1');
  await click(button('Save draft'));
  const [sent] = calls('POST', SYLLABI);
  assert.deepEqual([sent.data.title, sent.data.subtitle, sent.data.package_title, sent.data.board, sent.data.syllabus_version],
    ['Grade 9 Cambridge', 'Detailed Bridge Course Curriculum', 'Grade 9 Others – 1:1 Tuition Packages & Fee Details', 'Others', '']);
});

test('A draft with wording of its own: unchanged on load and on save; a version of its own stays; similar syllabuses share a name', async () => {
  const kept = revision(1, {
    is_draft: true, title: 'Grade 6 CBSE (Copy)', syllabus_version: 'Syllabus 2027', subtitle: 'Detailed Chapter wise 1:1 Learning Plan',
    package_title: '', subtitle_display: 'Detailed Chapter wise 1:1 Learning Plan',
    package_title_display: 'Grade 6 CBSE (Copy) – 1:1 Tuition Packages & Fee Details',
  });
  serve({
    [`GET ${at()}`]: { ...detailOf({ draft: kept }), similar: [{ id: COPY_ID, title: 'Grade 6 CBSE (Syllabus 2027)', status: 'PUBLISHED' }] },
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`PUT ${at('draft/')}`]: detailOf({ draft: kept }),
  });
  await open(`/sales-syllabus/${ID}/edit`, ADMIN);
  assert.deepEqual(wordingShown(), {
    title: 'Grade 6 CBSE (Copy)', subtitle: 'Detailed Chapter wise 1:1 Learning Plan',
    package_title: 'Grade 6 CBSE (Copy) – 1:1 Tuition Packages & Fee Details',
  });
  assert.deepEqual(keptShown(), {
    title: ['Grade 6 CBSE (Copy)', 'Grade 6 CBSE (Syllabus 2027)'],
    subtitle: ['Detailed Chapter wise 1:1 Learning Plan', 'Detailed Chapter-Wise 1:1 Learning Plan'],
    package_title: ['Grade 6 CBSE (Copy) – 1:1 Tuition Packages & Fee Details', 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details'],
  });
  assert.match(bodyText(), /This draft keeps wording from before/);
  assert.equal(document.getElementById('syllabus-version').textContent.trim(), 'Syllabus 2027 (as saved)');
  assert.match(bodyText(), /BDEs, quotes and PDFs will show these syllabuses under the same name\. You can still go ahead\./);
  // Saving another change sends the wording and the version exactly as they were stored.
  await typeInto(input('chapter-0-name'), 'Patterns In Mathematics!');
  await click(button('Save draft'));
  const [put] = calls('PUT', at('draft/'));
  assert.deepEqual([put.data.title, put.data.subtitle, put.data.package_title, put.data.syllabus_version],
    ['Grade 6 CBSE (Copy)', 'Detailed Chapter wise 1:1 Learning Plan', '', 'Syllabus 2027']);
});

test('The syllabus pages take the raw layout, like every page built on the design tokens', async () => {
  serve({ [`GET ${at()}`]: detailOf({ published: revision(1) }), [`GET ${PRICING_URL}`]: PRICING_ANSWER, [`GET ${SYLLABI}`]: list([ROW]) });
  for (const path of ['/sales-syllabus', '/sales-syllabus/new', `/sales-syllabus/${ID}`, `/sales-syllabus/${ID}/edit`]) {
    await open(path, ADMIN, { layout: true });
    assert.equal(document.querySelector('.legacy-ui'), null, path);
    await mounted.pop().unmount();
  }
});

test("Activity: a syllabus's entries name the revision; a pricing version's names its figures", () => {
  const entry = (action, extra) => harness.describeActivity({ action, changes: {}, context: {}, ...extra });
  assert.equal(entry('syllabus.publish', { context: { revision: 2 } }), 'Published revision 2');
  assert.equal(entry('syllabus.create', { context: { revision: 1, reference: '9th Plan & Price.pdf' } }),
    'Loaded a syllabus as a draft from 9th Plan & Price.pdf');
  assert.equal(entry('pricing.create_version', {
    changes: { offer_fee: { old: null, new: '35' }, standard_fee: { old: null, new: '45' } }, context: { version: 1, previous_version: null },
  }), 'Pricing v1: offer fee 35 a class');
  // A quote's entries: what is payable at once (whole cents), and why one was cancelled.
  assert.equal(entry('quote.create', { context: { revision: 1, payable_amount: '122.5', currency: 'AED' } }),
    'Issued a quote of revision 1: AED 122.50 payable at once');
  assert.equal(entry('quote.cancel', { context: { reason: 'Parent chose Regular' } }), 'Cancelled the quote: Parent chose Regular');
  assert.deepEqual([harness.actionLabels['quote.create'], harness.actionLabels['quote.cancel']], ['Quote issued', 'Quote cancelled']);
});

test('A draft changed meanwhile is not overwritten: the editor says so and offers the latest version', async () => {
  serve({
    [`GET ${at()}`]: detailOf({ draft: revision(1, { is_draft: true }) }),
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`PUT ${at('draft/')}`]: () => fail(409, { error: 'DRAFT_CHANGED', message: 'This draft was changed or published meanwhile. Reload it to see the latest version.' }),
  });
  await open(`/sales-syllabus/${ID}/edit`, ADMIN);
  await typeInto(input('chapter-0-name'), 'Mine');
  await click(button('Save draft'));
  assert.match(bodyText(), /This draft was changed or published meanwhile\..*Reload the latest version/);
  await click(button('Reload the latest version'));
  assert.match(clean(topDialog().textContent), /Reload the latest version\?/);
});

test('A syllabus: its published revision and waiting draft, packages, history; editing a published one starts a draft first', async () => {
  serve({
    [`GET ${at()}`]: detailOf({ published: revision(1), draft: revision(2, { is_draft: true, title: 'Grade 6 CBSE (2027)' }) }),
  });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  assert.match(bodyText(), /Published · revision 1.*Draft · revision 2/);
  assert.match(bodyText(), /Published revision 1/);
  assert.match(bodyText(), /Regular Course Package38 Classes.*AED 1,330.*Single payment: AED 1,264 \(saves AED 66\)/);
  assert.match(bodyText(), /Revision 2Draft.*Revision 1Published/);
  assert.ok(link('Edit draft'));
  await mounted.pop().unmount();

  serve({
    [`GET ${at()}`]: detailOf({ published: revision(1) }),
    [`POST ${at('draft/')}`]: detailOf({ published: revision(1), draft: revision(2, { is_draft: true }) }),
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
  });
  const page = await open(`/sales-syllabus/${ID}`, ADMIN);
  await click(button('Edit'));
  assert.equal(calls('POST', at('draft/')).length, 0);
  assert.match(clean(topDialog().textContent), /The published revision stays as it is — BDEs keep selling it — until you publish the draft\./);
  await click(button('Start a draft', topDialog()));
  assert.equal(calls('POST', at('draft/')).length, 1);
  assert.equal(page.location().pathname, `/sales-syllabus/${ID}/edit`);
});

test('A syllabus: publishing is refused for the whole opening once the draft is seen to have changed, even after the page reloads it', async () => {
  // The page shows r2 as saved at T1; by the time the dialog reads it, someone saved it at T2.
  let reads = 0;
  const t2 = revision(2, { is_draft: true, updated_at: '2026-11-09T07:00:00.000001+05:30', title: 'Theirs' });
  serve({
    [`GET ${at()}`]: () => ok(reads++ === 0 ? detailOf({ published: revision(1), draft: revision(2, { is_draft: true }) })
      : detailOf({ published: revision(1), draft: t2 })),
    [`POST ${at('publish/')}`]: () => ok(detailOf({ published: revision(2) })),
  });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  await click(button('Publish…'));
  assert.equal(reads, 3, 'the dialog read the syllabus, then the page reloaded it behind the dialog');
  assert.match(bodyText(), /Draft · revision 2/);
  assert.match(clean(topDialog().textContent), /This draft was saved again since you opened it/);
  assert.equal(button('Publish', topDialog()).disabled, true, 'still refused although the page now shows the newer draft');
  assert.equal(calls('POST', at('publish/')).length, 0);
  // Reopened, the dialog reads the draft the page now shows: it may be published.
  await click(button('Cancel', topDialog()));
  await click(button('Publish…'));
  assert.equal(button('Publish', topDialog()).disabled, false);
  await mounted.pop().unmount();

  // Published or discarded meanwhile: the dialog says there is nothing to publish and the page reloads.
  reads = 0;
  serve({
    [`GET ${at()}`]: () => ok(reads++ === 0 ? detailOf({ published: revision(1), draft: revision(2, { is_draft: true }) })
      : detailOf({ published: revision(2) })),
  });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  await click(button('Publish…'));
  assert.match(clean(topDialog().textContent), /This syllabus has no draft to publish\./);
  assert.equal(reads, 3, 'the page is read again');
});

test('A syllabus: the publish dialog checks and publishes the draft the page showed when it opened, whatever reloads behind it', async () => {
  const t2 = revision(2, { is_draft: true, updated_at: '2026-11-09T07:00:00.000001+05:30', title: 'Theirs' });
  const waiting = [];
  let reads = 0;
  serve({
    [`GET ${at()}`]: () => {
      reads += 1;
      if (reads === 1) return ok(detailOf({ published: revision(1), draft: revision(2, { is_draft: true }) })); // the page: T1
      if (reads === 2) return ok(detailOf({ published: revision(1), draft: t2 })); // the dialog's read: T2, so stale
      return new Promise((resolve) => waiting.push(resolve)); // the page's reload and the next read wait
    },
    [`POST ${at('publish/')}`]: () => ok(detailOf({ published: revision(2) })),
  });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  await click(button('Publish…'));
  await click(button('Cancel', topDialog()));
  // Reopened while the page's reload is still on its way: the page still shows T1.
  await click(button('Publish…'));
  assert.equal(waiting.length, 2);
  // The reload answers first (the page now shows T2), then the dialog's read: it is checked against T1, as opened.
  await act(async () => waiting[0]({ status: 200, data: detailOf({ published: revision(1), draft: t2 }) }));
  await settle();
  await act(async () => waiting[1]({ status: 200, data: detailOf({ published: revision(1), draft: t2 }) }));
  await settle();
  assert.match(clean(topDialog().textContent), /This draft was saved again since you opened it/);
  assert.equal(button('Publish', topDialog()).disabled, true);
  assert.equal(calls('POST', at('publish/')).length, 0);
});

test('A syllabus: a discard names the draft the page showed when the dialog opened, not one reloaded behind it', async () => {
  const waiting = [];
  let reads = 0;
  serve({
    [`GET ${at()}`]: () => {
      reads += 1;
      if (reads === 1) return ok(detailOf({ published: revision(1), draft: revision(2, { is_draft: true }) }));
      return new Promise((resolve) => waiting.push(resolve));
    },
    [`DELETE ${at('draft/')}`]: () => fail(409, { error: 'DRAFT_CHANGED', message: 'This draft was changed or published meanwhile. Reload it to see the latest version.' }),
  });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  await openMenu(button('More actions'));
  await click(menuItem('Discard draft'));
  await click(button('Discard draft', topDialog()));
  // Refused: the page reloads. Reopened before the reload answers...
  await openMenu(button('More actions'));
  await click(menuItem('Discard draft'));
  // ...the reload lands behind the dialog with the newer draft, and the Admin confirms.
  await act(async () => waiting[0]({ status: 200, data: detailOf({ published: revision(1),
    draft: revision(2, { is_draft: true, updated_at: '2026-11-09T07:00:00.000001+05:30' }) }) }));
  await settle();
  await click(button('Discard draft', topDialog()));
  assert.deepEqual(calls('DELETE', at('draft/')).map((entry) => entry.data.updated_at),
    ['2026-11-09T05:00:02.123456+05:30', '2026-11-09T05:00:02.123456+05:30'], 'both name the draft the page showed');
});

test('Syllabus & Plans: a PDF refusal and an action refusal are both shown, neither hiding the other', async () => {
  serve({
    [`GET ${SYLLABI}`]: list([ROW]),
    [`GET ${at('pdf/')}`]: () => fail(409, { error: 'NO_PRICING', message: 'Set up the global pricing first: the PDF prices every package.' }),
    [`POST ${at('deactivate/')}`]: () => fail(409, { error: 'ALREADY_INACTIVE', message: 'This syllabus is already inactive.' }),
  });
  await open('/sales-syllabus', ADMIN);
  await openMenu(button('Actions for Grade 6 CBSE'));
  await click(menuItem('Preview PDF'));
  await openMenu(button('Actions for Grade 6 CBSE'));
  await click(menuItem('Deactivate'));
  await click(button('Deactivate', topDialog()));
  assert.match(bodyText(), /Set up the global pricing first/);
  assert.match(bodyText(), /Grade 6 CBSE: This syllabus is already inactive\. The list now shows it as it is\./);
});

test('A syllabus: a refused deactivation closes, says why and shows the syllabus as it is now', async () => {
  serve({
    [`GET ${at()}`]: detailOf({ published: revision(1) }),
    [`POST ${at('deactivate/')}`]: () => fail(409, { error: 'ALREADY_INACTIVE', message: 'This syllabus is already inactive.' }),
  });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  await openMenu(button('More actions'));
  await click(menuItem('Deactivate'));
  await click(button('Deactivate', topDialog()));
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 0);
  assert.match(bodyText(), /This syllabus is already inactive\. The page now shows it as it is\./);
  assert.equal(calls('GET', at()).length, 2);
});

test('Syllabus & Plans: one copy at a time, and a copy that answers after the Admin left does not bring them back', async () => {
  let answer;
  serve({
    [`GET ${SYLLABI}`]: list([ROW]),
    [`GET ${PRICING_URL}`]: PRICING_ANSWER,
    [`POST ${at('duplicate/')}`]: () => new Promise((resolve) => { answer = resolve; }),
  });
  const page = await open('/sales-syllabus', ADMIN);
  await openMenu(button('Actions for Grade 6 CBSE'));
  await click(menuItem('Duplicate'));
  await openMenu(button('Actions for Grade 6 CBSE'));
  assert.equal(menuItem('Duplicate').getAttribute('data-disabled'), '', 'no second copy while one is being made');
  await keyDown(document.activeElement, 'Escape');
  await page.go('/sales-pricing');
  await act(async () => answer({ status: 201, data: { ...detailOf({ draft: revision(1, { is_draft: true }) }), id: COPY_ID } }));
  await settle();
  assert.equal(page.location().pathname, '/sales-pricing', 'the Admin stays where they went');
  assert.equal(calls('POST', at('duplicate/')).length, 1);
});

test('A syllabus: a draft discarded after someone saved it again is refused, and the page shows it as it is now', async () => {
  serve({
    [`GET ${at()}`]: detailOf({ published: revision(1), draft: revision(2, { is_draft: true }) }),
    [`DELETE ${at('draft/')}`]: () => fail(409, { error: 'DRAFT_CHANGED', message: 'This draft was changed or published meanwhile. Reload it to see the latest version.' }),
  });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  await openMenu(button('More actions'));
  await click(menuItem('Discard draft'));
  await click(button('Discard draft', topDialog()));
  assert.deepEqual(calls('DELETE', at('draft/'))[0].data, { revision: 2, updated_at: '2026-11-09T05:00:02.123456+05:30' });
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 0, 'the dialog closes');
  assert.match(bodyText(), /This draft was changed or published meanwhile\. The page now shows it as it is: check it before discarding\./);
  assert.equal(calls('GET', at()).length, 2, 'the syllabus is read again');
});

test('A syllabus: its PDF downloads under the name the API gives; a refusal says why', async () => {
  serve({
    [`GET ${at()}`]: detailOf({ published: revision(1) }),
    [`GET ${at('revisions/1/pdf/')}`]: () => ok(Object.assign({ size: 10 }, {})),
  });
  globalThis.__salesApi.handler = ((serveFn) => (entry) => {
    if (entry.url === at('revisions/1/pdf/') && !entry.params) {
      return Promise.resolve({ status: 200, data: { size: 10 }, headers: { 'content-disposition': 'attachment; filename="Grade-6-CBSE-New-Syllabus-Plan-and-Price-r1.pdf"' } });
    }
    if (entry.url === at('revisions/1/pdf/')) return fail(409, { error: 'NO_PRICING', message: 'Set up the global pricing first: the PDF prices every package.' });
    return serveFn(entry);
  })(globalThis.__salesApi.handler);
  await open(`/sales-syllabus/${ID}`, ADMIN);
  await click(button('Download PDF'));
  assert.equal(saved.at(-1).name, 'Grade-6-CBSE-New-Syllabus-Plan-and-Price-r1.pdf');
  await click(button('Preview PDF'));
  assert.match(bodyText(), /Set up the global pricing first: the PDF prices every package\./);
});

test('Global Pricing: set up from nothing, checked before it is sent; each change is the next version', async () => {
  serve({
    [`GET ${PRICING_URL}`]: { current: null, versions: [] },
    [`POST ${PRICING_URL}`]: { current: PRICING, versions: [{ ...PRICING, effective_until: null }] },
  });
  await open('/sales-pricing', ADMIN);
  assert.match(bodyText(), /No pricing yet/);
  await click(button('Set up the pricing'));
  await typeInto(input('pricing-currency'), 'aed');
  await typeInto(input('pricing-standard-fee'), '45');
  await typeInto(input('pricing-offer-fee'), '50');
  await typeInto(input('pricing-single-payment-percent'), '5');
  await click(button('Save version 1', topDialog()));
  assert.equal(calls('POST', PRICING_URL).length, 0);
  assert.match(clean(topDialog().textContent), /The offer fee cannot be more than the standard fee\./);
  await typeInto(input('pricing-offer-fee'), '35');
  await click(button('Save version 1', topDialog()));
  assert.deepEqual(calls('POST', PRICING_URL)[0].data, {
    currency: 'AED', standard_fee: '45', offer_fee: '35', single_payment_percent: '5', single_payment_plan_types: ['REGULAR'], note: '',
  });
  assert.match(bodyText(), /Pricing version 1 is in effect\..*In effect: version 1/);
  assert.match(bodyText(), /AED 35 per class — every package is priced at it.*5% off Regular/);
  assert.ok(button('Change pricing'));
});

test('Global Pricing: the single-payment privilege is switched on or off; packages ticked at 0% read as off', async () => {
  // A version saved at 0% with packages ticked gives no privilege: the page says it is off.
  const OFF = { ...PRICING, single_payment_percent: '0.00', single_payment_plan_types: ['REGULAR', 'REVISION', 'BRIDGE_COURSE'] };
  const ON = { ...PRICING, id: 'p-2', version: 2 };
  serve({
    [`GET ${PRICING_URL}`]: { current: OFF, versions: [{ ...OFF, effective_until: null }] },
    [`POST ${PRICING_URL}`]: { current: ON, versions: [{ ...ON, effective_until: null }, { ...OFF, effective_until: ON.effective_from }] },
  });
  await open('/sales-pricing', ADMIN);
  assert.match(bodyText(), /Single payment\s*Off — the PDFs show no Single-Payment Privilege box/);
  await click(button('Change pricing'));
  assert.equal(input('pricing-single-payment').checked, false);
  assert.equal(input('pricing-single-payment-percent'), null);
  assert.match(clean(topDialog().textContent), /Off: no package offers a single-payment price, and the PDFs show no Single-Payment Privilege box\./);
  // Switched on, it needs its discount; Regular, as in the reference PDFs, is chosen.
  await click(input('pricing-single-payment'));
  assert.equal(input('pricing-single-payment-percent').value, '');
  await click(button('Save version 2', topDialog()));
  assert.equal(calls('POST', PRICING_URL).length, 0);
  assert.match(clean(topDialog().textContent), /Enter the discount, from 0\.01 to 99\.99%, or switch the privilege off\./);
  await typeInto(input('pricing-single-payment-percent'), '5');
  await click(button('Save version 2', topDialog()));
  assert.deepEqual(calls('POST', PRICING_URL)[0].data, {
    currency: 'AED', standard_fee: '45', offer_fee: '35', single_payment_percent: '5', single_payment_plan_types: ['REGULAR'], note: '',
  });
  assert.match(bodyText(), /Single payment\s*5% off Regular, rounded to the nearest whole AED — the PDFs show the Single-Payment Privilege box/);

  // Switched off, it sends no discount and no packages.
  await click(button('Change pricing'));
  assert.equal(input('pricing-single-payment-percent').value, '5');
  await click(input('pricing-single-payment'));
  await click(button('Save version 3', topDialog()));
  assert.deepEqual(calls('POST', PRICING_URL)[1].data, {
    currency: 'AED', standard_fee: '45', offer_fee: '35', single_payment_percent: '0', single_payment_plan_types: [], note: '',
  });
});

test('Global Pricing has no sidebar item: it opens from Syllabus & Plans, which stays current there, and Back returns to it', async () => {
  serve({ [`GET ${SYLLABI}`]: list([ROW]), [`GET ${PRICING_URL}`]: PRICING_ANSWER });
  const current = () => [...document.querySelectorAll('[data-sidebar="menu"] a[data-active="true"]')].map((a) => a.getAttribute('href'));
  const page = await open('/sales-syllabus', ADMIN, { layout: true });
  assert.equal(document.querySelector('[data-sidebar="menu"] a[href="/sales-pricing"]'), null);
  assert.deepEqual(current(), ['/sales-syllabus']);
  await click(link('Global pricing'));
  assert.equal(page.location().pathname, '/sales-pricing');
  assert.match(bodyText(), /In effect: version 1/);
  assert.ok(button('Change pricing'));
  assert.deepEqual(current(), ['/sales-syllabus'], 'Syllabus & Plans stays current on Global Pricing');
  await click(link('Back to Syllabus & Plans'));
  assert.equal(page.location().pathname, '/sales-syllabus');
  assert.deepEqual(current(), ['/sales-syllabus']);
});

test('With no single-payment price on any package, the syllabus page and the editor say the PDF has no privilege box', async () => {
  const NO_BOX = /The pricing in effect gives these packages no single-payment privilege, so the PDF shows no Single-Payment Privilege box\./;
  serve({ [`GET ${at()}`]: detailOf({ published: revision(1) }) });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  assert.doesNotMatch(bodyText(), NO_BOX);
  await mounted.pop().unmount();

  const OFF = { ...PRICING, single_payment_percent: '0.00' };
  const unboxed = PACKAGES.map((item) => ({ ...item, single_payment: null }));
  serve({
    [`GET ${at()}`]: { ...detailOf({ published: revision(1, { packages: unboxed }) }), pricing: OFF },
  });
  await open(`/sales-syllabus/${ID}`, ADMIN);
  assert.match(bodyText(), NO_BOX);
  await mounted.pop().unmount();

  // The editor prices its packages itself, at the same pricing.
  serve({
    [`GET ${at()}`]: { ...detailOf({ draft: revision(1, { is_draft: true, packages: unboxed }) }), pricing: OFF },
    [`GET ${PRICING_URL}`]: { current: OFF, versions: [{ ...OFF, effective_until: null }] },
  });
  await open(`/sales-syllabus/${ID}/edit`, ADMIN);
  assert.match(bodyText(), /Regular Course Package38 Classes.*AED 1,330/);
  assert.match(bodyText(), NO_BOX);
});

// ------------------------------------------------------------------ Plans & Pricing (BDEs: the catalogue on sale)
const BDE = { id: 'bde', role: 'BDE', permissions: ['accounts.view_own_enquiries', 'accounts.view_sales_catalogue'] };
const BDE_WITHOUT = { id: 'bde-2', role: 'BDE', permissions: ['accounts.view_own_enquiries'] };
const CATALOGUE = '/api/sales/catalogue/';
const BRIDGE_ID = '33333333-3333-4333-8333-333333333333';
const PLAN_ID = '44444444-4444-4444-8444-444444444444';
const onSale = (id, path = '') => `${CATALOGUE}${id}/${path}`;
// Version 3 of the pricing as the catalogue gives it: rates and privilege only (no note, author or history).
const ON_SALE_PRICING = {
  version: 3, currency: 'AED', standard_fee: '45', offer_fee: '35', single_payment_percent: '5',
  single_payment_plan_types: ['REGULAR', 'BRIDGE_COURSE'],
};
// Ten days: whole, half and no classes (day 6) -- 10 classes in all, as the backend's tests_selection DAYS.
const DAYS = [['Addition Subtraction Word problem', '1'], ['Multiplication Word problem', '1.5'], ['Division ,BODMAS,Word problem', '0.5'],
  ['Fraction, Types of fractions', '2'], ['Ratios', '1'], ['Revision of the week', '0'], ['Percentage', '1'], ['Factorization', '1'],
  ['LCM and HCF', '1'], ['Unit conversion', '1']];
const daysOf = (prefix) => DAYS.map(([name, classes], index) => ({
  id: `${prefix}-${index + 1}`, position: index + 1, name, regular_classes: null, revision_classes: null, bridge_classes: classes,
}));
function bridgeOnSale({ revision = 1, prefix = 'day', ...extra } = {}) {
  return {
    id: BRIDGE_ID, revision, title: 'Grade 7 CBSE', subtitle: 'Detailed Bridge Course Curriculum',
    package_title: 'Grade 7 CBSE – 1:1 Tuition Packages & Fee Details', grade: 7, board: 'CBSE', syllabus_version: '',
    structure: 'BRIDGE_COURSE', plan_types: ['BRIDGE_COURSE'],
    inclusions: ['Personalized 1:1 live sessions', 'Structured CBSE aligned learning', 'Dedicated mentor support'],
    chapters: daysOf(prefix), totals: { regular: '0', revision: '0', bridge: '10' },
    // The whole course, as the API prices it: 350 less 5% is 332.50, rounded half up to 333.
    packages: [{ plan_type: 'BRIDGE_COURSE', title: 'Bridge Course Package', classes: '10', fee_per_class: '35', total: '350',
      single_payment: { price: '333', saving: '17' } }],
    pricing: ON_SALE_PRICING,
    ...extra,
  };
}
const CHAPTER_WISE_ON_SALE = {
  ...revision(1), id: PLAN_ID, revision: 1, subtitle: 'Detailed Chapter-Wise 1:1 Learning Plan',
  package_title: 'Grade 6 CBSE – 1:1 Tuition Packages & Fee Details', pricing: ON_SALE_PRICING,
};
for (const field of ['number', 'is_draft', 'subtitle_display', 'package_title_display', 'created_at', 'created_by', 'updated_at',
  'updated_by', 'published_at', 'published_by']) delete CHAPTER_WISE_ON_SALE[field];
const CATALOGUE_ROWS = [
  { id: PLAN_ID, revision: 1, title: 'Grade 6 CBSE', grade: 6, board: 'CBSE', syllabus_version: 'New Syllabus', structure: 'CHAPTER_WISE',
    plan_types: ['REGULAR', 'REVISION', 'REGULAR_REVISION'], chapter_count: 10, totals: { regular: '38', revision: '19', bridge: null } },
  { id: BRIDGE_ID, revision: 1, title: 'Grade 7 CBSE', grade: 7, board: 'CBSE', syllabus_version: '', structure: 'BRIDGE_COURSE',
    plan_types: ['BRIDGE_COURSE'], chapter_count: 10, totals: { regular: null, revision: null, bridge: '10' } },
];
const dayBox = (n) => document.querySelector(`input[type="checkbox"][aria-label^="Day ${n}:"]`);
const pdfPost = () => calls('POST', onSale(BRIDGE_ID, 'selection/pdf/'));

test('Prices: a Bridge Course bought by the day is priced exactly as the API prices it, half up only at the end', () => {
  const days = daysOf('day');
  // Backend tests_selection: days 2 and 3 are 2 classes, AED 70. The pricing names Bridge Course, but only the whole course has the privilege.
  let picked = harness.bridgeSelection(days, ['day-3', 'day-2'], ON_SALE_PRICING);
  assert.deepEqual([picked.days.map((day) => day.position), picked.fullCourse, picked.classes], [[2, 3], false, '2']);
  assert.deepEqual(picked.package, { plan_type: 'BRIDGE_COURSE', title: harness.selectedDaysTitle, classes: '2', fee_per_class: '35',
    total: '70', single_payment: null });
  // Days 2 and 4, chosen in any order, keep the course's: 3.5 classes, AED 122.50.
  picked = harness.bridgeSelection(days, ['day-4', 'day-2'], ON_SALE_PRICING);
  assert.deepEqual([picked.days.map((day) => day.position), picked.classes, picked.package.total, picked.package.single_payment],
    [[2, 4], '3.5', '122.5', null]);
  // All but one is still not the whole course.
  assert.equal(harness.bridgeSelection(days, days.slice(1).map((day) => day.id), ON_SALE_PRICING).package.single_payment, null);
  // Every day is the whole course: its own package, exactly as the API prices it.
  picked = harness.bridgeSelection(days, days.map((day) => day.id).reverse(), ON_SALE_PRICING);
  assert.equal(picked.fullCourse, true);
  assert.deepEqual(picked.package, bridgeOnSale().packages[0]);
  // A half class at a fee with fils: 1.5 x 35.25 = 52.875; the whole course, 352.50 less 5% is 334.875 -> 335, saving 17.50.
  picked = harness.bridgeSelection(days, ['day-2'], { ...ON_SALE_PRICING, offer_fee: '35.25' });
  assert.deepEqual([picked.package.total, picked.package.single_payment], ['52.875', null]);
  picked = harness.bridgeSelection(days, days.map((day) => day.id), { ...ON_SALE_PRICING, offer_fee: '35.25' });
  assert.deepEqual([picked.package.total, picked.package.single_payment], ['352.5', { price: '335', saving: '17.5' }]);
  // No privilege for a Bridge Course in the pricing, none chosen, no pricing.
  assert.equal(harness.bridgeSelection(days, days.map((day) => day.id), { ...ON_SALE_PRICING, single_payment_plan_types: ['REGULAR'] }).package.single_payment, null);
  assert.deepEqual([harness.bridgeSelection(days, [], ON_SALE_PRICING).classes, harness.bridgeSelection(days, [], ON_SALE_PRICING).package.total], ['0', '0']);
  assert.equal(harness.bridgeSelection(days, ['day-2'], null).package, null);
});

test('Plans & Pricing: the plans on sale, filtered in the API; none yet, a failure and a refusal each say so', async () => {
  serve({ [`GET ${CATALOGUE}`]: list(CATALOGUE_ROWS) });
  const page = await open('/plans', BDE);
  assert.deepEqual(headers(), ['Plan', 'Grade', 'Board', 'Version', 'Structure', 'Sold as', 'Classes', 'Syllabus PDF', 'Open']);
  assert.match(bodyText(), /Grade 6 CBSE.*38 Regular · 19 Revision.*Grade 7 CBSE.*10 classes over 10 days/);
  // Nothing an administrator manages: no status, author, draft, new syllabus or actions menu.
  assert.doesNotMatch(bodyText(), /Draft|Published|Last updated|New syllabus|Global pricing/);
  assert.equal(button('Actions for Grade 6 CBSE'), undefined);
  await choose('Filter by grade', 'Grade 7');
  assert.equal(calls('GET', CATALOGUE).at(-1).params.grade, '7');
  await click(link('Grade 7 CBSE'));
  assert.equal(page.location().pathname, `/plans/${BRIDGE_ID}`);
  await mounted.pop().unmount();

  serve({ [`GET ${CATALOGUE}`]: list([]) });
  await open('/plans', BDE);
  assert.match(bodyText(), /No plans on sale yet/);
  await mounted.pop().unmount();

  let answers = 0;
  serve({ [`GET ${CATALOGUE}`]: () => (answers++ ? ok(list(CATALOGUE_ROWS)) : fail(500, { message: 'Server error.' })) });
  await open('/plans', BDE);
  assert.match(bodyText(), /Server error\./);
  await click(button('Try again'));
  assert.match(bodyText(), /Grade 7 CBSE/);
  await mounted.pop().unmount();

  serve({ [`GET ${CATALOGUE}`]: () => fail(403, { detail: 'You do not have permission to perform this action.' }) });
  await open('/plans', BDE);
  assert.match(bodyText(), /You don't have access to plans and pricing\./);
});

test('A Bridge Course: days ticked one by one, Select all, Clear -- priced as they are ticked, drawn in the course order', async () => {
  serve({
    [`GET ${onSale(BRIDGE_ID)}`]: bridgeOnSale(),
    [`POST ${onSale(BRIDGE_ID, 'selection/pdf/')}`]: () => ok(new Blob(['%PDF'])),
  });
  await open(`/plans/${BRIDGE_ID}`, BDE);
  assert.deepEqual(headers(), ['Chosen', 'Day', 'Chapter name', 'Classes']);
  assert.match(bodyText(), /Single payment\s*5% off Full Bridge Course when paid in one instalment/);
  assert.deepEqual(rows().map((row) => clean(row.textContent)).slice(0, 2), ['1Addition Subtraction Word problem1', '2Multiplication Word problem1.5']);
  // The summary comes first in the page (above the days on a phone, beside them on a wide screen).
  assert.match(bodyText(), /Your selection\s*Choose at least one day, or Select all for the full course\..*0 of 10 days chosen/);
  assert.equal(button('Preview PDF').disabled, true);
  assert.equal(button('Download PDF').disabled, true);

  // Day 4, then day 2: in the course's order, 3.5 classes, AED 122.50, with no single-payment price.
  await click(dayBox(4));
  await click(dayBox(2));
  assert.match(bodyText(), /2 of 10 days chosen/);
  assert.match(bodyText(), /Your selection\s*Package\s*Bridge Course – Selected Days Package\s*Days\s*Days 2 and 4 of 10\s*Classes\s*3\.5 Classes/);
  assert.match(bodyText(), /Fee per class\s*AED 35\s*Total fee\s*AED 122\.50/);
  assert.doesNotMatch(bodyText(), /saves AED/);
  await click(button('Preview PDF'));
  assert.deepEqual(pdfPost()[0].data, { revision: 1, chapter_ids: ['day-2', 'day-4'] });
  assert.deepEqual(pdfPost()[0].params, { disposition: 'inline' });

  // Select all is the whole course: its own package and price, every day sent.
  await click(button('Select all'));
  assert.match(bodyText(), /10 of 10 days chosen/);
  assert.match(bodyText(), /Full course\s*Package\s*Bridge Course Package\s*Days\s*All 10 days\s*Classes\s*10 Classes/);
  assert.match(bodyText(), /Total fee\s*AED 350\s*Single payment\s*AED 333 \(saves AED 17\)/);
  assert.equal(button('Select all').disabled, true);
  await click(button('Download PDF'));
  assert.deepEqual(pdfPost()[1].data, { revision: 1, chapter_ids: daysOf('day').map((day) => day.id) });
  assert.equal(pdfPost()[1].params, null);

  // Clear: nothing chosen, nothing to draw.
  await click(button('Clear'));
  assert.match(bodyText(), /0 of 10 days chosen/);
  assert.equal(button('Download PDF').disabled, true);
  assert.equal(button('Clear').disabled, true);

  // A day without classes, alone, sells nothing.
  await click(dayBox(6));
  assert.match(bodyText(), /The days chosen have no classes: choose a day that has some\./);
  assert.equal(button('Preview PDF').disabled, true);
  assert.equal(pdfPost().length, 2);
});

test('A Bridge Course republished meanwhile: its PDF is refused, the page says so and reloads the new revision', async () => {
  let current = bridgeOnSale();
  serve({
    [`GET ${onSale(BRIDGE_ID)}`]: () => ok(current),
    [`POST ${onSale(BRIDGE_ID, 'selection/pdf/')}`]: () => fail(409, {
      error: 'REVISION_CHANGED', message: 'This syllabus was updated to revision 2: reload it and choose the days again.', revision: 2,
    }),
  });
  await open(`/plans/${BRIDGE_ID}`, BDE);
  await click(dayBox(1));
  await click(dayBox(3));
  current = bridgeOnSale({ revision: 2, prefix: 'r2' });
  await click(button('Preview PDF'));
  assert.match(bodyText(), /This plan was updated to revision 2 since you opened it\. Reload it and choose the days again\./);
  // The old days are not ticked, priced or drawn against the new revision: reload first.
  assert.equal(dayBox(1).disabled, true);
  assert.equal(button('Select all').disabled, true);
  assert.equal(button('Preview PDF').disabled, true);
  assert.equal(button('Download PDF').disabled, true);
  await click(button('Reload'));
  assert.equal(calls('GET', onSale(BRIDGE_ID)).length, 2);
  assert.doesNotMatch(bodyText(), /This plan was updated/);
  assert.match(bodyText(), /0 of 10 days chosen/);
  await click(dayBox(1));
  assert.equal(dayBox(1).checked, true);
  await mounted.pop().unmount();

  // Withdrawn meanwhile: not on sale. (A pricing giving only Regular the privilege gives this plan none.)
  serve({
    [`GET ${onSale(BRIDGE_ID)}`]: bridgeOnSale({ pricing: { ...ON_SALE_PRICING, single_payment_plan_types: ['REGULAR'] } }),
    [`POST ${onSale(BRIDGE_ID, 'selection/pdf/')}`]: () => fail(404, { error: 'NOT_FOUND', message: 'No such syllabus on sale.' }),
  });
  await open(`/plans/${BRIDGE_ID}`, BDE);
  assert.match(bodyText(), /Single payment\s*None for this plan/);
  await click(dayBox(2));
  assert.match(bodyText(), /Total fee\s*AED 52\.50/);
  assert.doesNotMatch(bodyText(), /saves/);
  await click(button('Download PDF'));
  assert.match(bodyText(), /This plan is no longer on sale\./);
});

test('A chapter-wise plan: its chapters, priced packages and PDF -- nothing an administrator manages', async () => {
  serve({
    [`GET ${onSale(PLAN_ID)}`]: CHAPTER_WISE_ON_SALE,
    [`GET ${onSale(PLAN_ID, 'pdf/')}`]: () => ok(new Blob(['%PDF'])),
  });
  await open(`/plans/${PLAN_ID}`, BDE);
  assert.match(bodyText(), /Grade 6 · CBSE · New Syllabus · Chapter-wise/);
  // The privilege as it reaches this plan: Regular (the pricing's Bridge Course is not a package of this plan).
  assert.match(bodyText(), /Fee per class\s*AED 35 \(standard AED 45\)\s*Single payment\s*5% off Regular when paid in one instalment/);
  assert.match(bodyText(), /Regular Course Package38 Classes.*AED 1,330.*Single payment: AED 1,264 \(saves AED 66\)/);
  for (const label of ['Edit', 'Edit draft', 'Publish…', 'More actions', 'Discard draft', 'Deactivate', 'Duplicate revision 1']) {
    assert.equal(button(label), undefined, label);
  }
  assert.doesNotMatch(bodyText(), /History|Global pricing|Loaded from|Last saved/);
  await click(button('Preview syllabus PDF'));
  assert.deepEqual(calls('GET', onSale(PLAN_ID, 'pdf/'))[0].params, { disposition: 'inline', revision: 1 });
  await mounted.pop().unmount();

  serve({ [`GET ${onSale(PLAN_ID)}`]: { ...CHAPTER_WISE_ON_SALE, pricing: null, packages: null } });
  await open(`/plans/${PLAN_ID}`, BDE);
  assert.match(bodyText(), /Pricing is not set up yet, so the packages cannot be priced\./);
  assert.equal(button('Download syllabus PDF').disabled, true);
});

test('A plan that is not on sale, refused or failing says so', async () => {
  serve({ [`GET ${onSale(BRIDGE_ID)}`]: () => fail(404, { error: 'NOT_FOUND', message: 'No such syllabus on sale.' }) });
  await open(`/plans/${BRIDGE_ID}`, BDE);
  assert.match(bodyText(), /This plan is not on sale/);
  assert.ok(link('Plans & Pricing'));
  await mounted.pop().unmount();

  serve({ [`GET ${onSale(BRIDGE_ID)}`]: () => fail(403, { detail: 'You do not have permission to perform this action.' }) });
  await open(`/plans/${BRIDGE_ID}`, BDE);
  assert.match(bodyText(), /You don't have access to plans and pricing\./);
  await mounted.pop().unmount();

  let answers = 0;
  serve({ [`GET ${onSale(BRIDGE_ID)}`]: () => (answers++ ? ok(bridgeOnSale()) : fail(500, { message: 'Server error.' })) });
  await open(`/plans/${BRIDGE_ID}`, BDE);
  assert.match(bodyText(), /Server error\./);
  await click(button('Try again'));
  assert.match(bodyText(), /0 of 10 days chosen/);
});

test('Access: Plans & Pricing opens for a BDE holding the catalogue, and for no one else', () => {
  assert.equal(canOpenPage(BDE, '/plans'), true);
  assert.equal(canOpenPage(BDE_WITHOUT, '/plans'), false);
  // An administrator holds the catalogue too, but quotes from Syllabus & Plans: /plans is the BDE workspace's.
  assert.equal(canOpenPage({ ...ADMIN, permissions: [...ADMIN.permissions, 'accounts.view_sales_catalogue'] }, '/plans'), false);
  assert.equal(canOpenPage(MENTOR, '/plans'), false);
  assert.equal(canOpenPage({ ...ROOT_MENTOR, permissions: [...ROOT_MENTOR.permissions, 'accounts.view_sales_catalogue'] }, '/plans'), false);
  // A BDE reaches nothing of the administrators' Sales Management.
  for (const path of ['/sales-syllabus', '/sales-pricing']) assert.equal(canOpenPage(BDE, path), false, path);
});

test('Access: Syllabus & Plans and Global Pricing open on their permissions, whatever the role holding them', () => {
  for (const path of ['/sales-syllabus', '/sales-pricing']) {
    assert.equal(canOpenPage(ADMIN, path), true, path);
    assert.equal(canOpenPage(ROOT_MENTOR, path), true, `${path}: a superuser holds them (D1)`);
    assert.equal(canOpenPage(ADMIN_WITHOUT, path), false, path);
    assert.equal(canOpenPage(MENTOR, path), false, path);
  }
});

// ------------------------------------------------------------------ quotes
const QUOTER = { id: 'bde', role: 'BDE', permissions: ['accounts.view_own_enquiries', 'accounts.view_sales_catalogue', 'accounts.create_sales_quotes'] };
const QUOTE_ADMIN = {
  id: 'admin', role: 'ADMIN',
  permissions: ['accounts.view_all_leads', 'accounts.view_sales_catalogue', 'accounts.create_sales_quotes', 'accounts.manage_sales_quotes'],
};
const QUOTES = '/api/sales/quotes/';
const ENQUIRIES = '/api/bde/enquiries/';
const LEAD_BDES = '/api/leads/bdes/';
const QUOTE_ID = '55555555-5555-4555-8555-555555555555';
const quoteAt = (path = '') => `${QUOTES}${QUOTE_ID}/${path}`;
const BALA = { id: 'bde', name: 'Bala BDE' };
const RIYA = { id: 'lead-1', parent_name: 'Riya Nair', student_name: 'Arjun' };
const ENQUIRY_ROWS = [
  { ...RIYA, grade: 6, phone: '+971 501234567', status: 'NEW' },
  { id: 'lead-2', parent_name: 'Omar Khan', student_name: 'Zara', grade: 7, phone: '+971 509876543', status: 'NEW' },
];
// A chapter-wise plan sold every way, Chapter Plan too.
const EVERY_WAY_ON_SALE = { ...CHAPTER_WISE_ON_SALE, plan_types: ['REGULAR', 'REVISION', 'CHAPTER_PLAN', 'REGULAR_REVISION'] };
const chapterBox = (n) => document.querySelector(`input[type="checkbox"][aria-label^="Chapter ${n}:"]`);
const radio = (text) => [...document.querySelectorAll('input[type="radio"]')].find((element) => clean(element.closest('label')?.textContent).startsWith(text));
const quotePosts = () => calls('POST', QUOTES);

// Grade 6, Regular + Revision, as the API answers it (backend sales.quotes.quote_data).
function quoteOf(extra = {}) {
  return {
    id: QUOTE_ID, reference: 'Q-000007', status: 'ISSUED', created_at: '2026-11-09T06:30:00+00:00', created_by: BALA, lead: RIYA, collection_mode: 'FULL', collection_intention_confirmed: true,
    syllabus: { id: PLAN_ID, title: 'Grade 6 CBSE', grade: 6, board: 'CBSE', structure: 'CHAPTER_WISE', syllabus_version: 'New Syllabus' },
    revision: 1, plan_type: 'REGULAR_REVISION', full_course: true, currency: 'AED', classes: '57', total_fee: '1995', payable_amount: '1929',
    pricing_version: 3, standard_fee: '45', offer_fee: '35', single_payment_percent: '5', single_payment_saving: '66', lines: PACKAGES,
    chapters: chaptersOf(GRADE_6, 'r1').map((chapter) => ({
      id: chapter.id, position: chapter.position, name: chapter.name, classes: String(Number(chapter.regular_classes) + Number(chapter.revision_classes)),
    })),
    cancelled_at: null, cancelled_by: null, cancel_reason: '',
    ...extra,
  };
}
const rowOf = (quote) => {
  const row = { ...quote, syllabus: { ...quote.syllabus } };
  for (const field of ['pricing_version', 'standard_fee', 'offer_fee', 'single_payment_percent', 'single_payment_saving', 'lines', 'chapters',
    'cancelled_at', 'cancelled_by', 'cancel_reason']) delete row[field];
  delete row.syllabus.syllabus_version;
  return row;
};
const BRIDGE_QUOTE = quoteOf({
  id: '66666666-6666-4666-8666-666666666666', reference: 'Q-000008', lead: null, status: 'CANCELLED',
  syllabus: { id: BRIDGE_ID, title: 'Grade 7 CBSE', grade: 7, board: 'CBSE', structure: 'BRIDGE_COURSE', syllabus_version: '' },
  plan_type: 'BRIDGE_COURSE', full_course: false, classes: '3.5', total_fee: '122.5', payable_amount: '116',
  created_by: { id: 'bde-3', name: 'Chitra BDE' },
});

async function typeText(element, value) {
  const prototype = element.tagName === 'TEXTAREA' ? window.HTMLTextAreaElement.prototype : window.HTMLInputElement.prototype;
  await act(async () => {
    Object.getOwnPropertyDescriptor(prototype, 'value').set.call(element, value);
    element.dispatchEvent(new window.Event('input', { bubbles: true }));
  });
  await settle();
}

async function search(label, text, root = document.body) {
  const field = root.querySelector(`input[aria-label="${label}"]`);
  assert.ok(field, `no search ${label}`);
  await typeText(field, text);
  await fire(field.closest('form'), new window.Event('submit', { bubbles: true, cancelable: true }));
}

test('Prices: a quote is worked out as the API works it out -- two packages for Regular + Revision, chosen chapters, days or the whole course', () => {
  const grade6 = chaptersOf(GRADE_6, 'c');
  // Regular + Revision: two packages, each rounded on its own -- the Regular one's privilege only (the pricing names Regular).
  let preview = harness.quotePreview('REGULAR_REVISION', grade6, [], ON_SALE_PRICING, 'REGULAR', 'FULL');
  assert.deepEqual(preview.lines, PACKAGES);
  assert.deepEqual([preview.classes, preview.total_fee, preview.single_payment_saving, preview.payable_amount, preview.fullCourse],
    ['57', '1995', '66', '1929', true]);
  preview = harness.quotePreview('REVISION', grade6, [], ON_SALE_PRICING, 'REGULAR', 'FULL');
  assert.deepEqual([preview.lines.length, preview.classes, preview.total_fee, preview.single_payment_saving, preview.payable_amount],
    [1, '19', '665', '0', '665']);
  // A Chapter Plan: the chapters chosen, in the course's order, their Regular classes; no privilege names it.
  const plan = harness.chapterPlanSelection(grade6, ['c-6', 'c-1'], ON_SALE_PRICING);
  assert.deepEqual(plan.days.map((chapter) => chapter.position), [2, 7]);
  assert.deepEqual(plan.package, { plan_type: 'CHAPTER_PLAN', title: harness.chapterPlanTitle, classes: '10', fee_per_class: '35', total: '350',
    single_payment: null });
  // Even a pricing giving every package it may name the privilege (backend PRIVILEGE_PLAN_TYPES, a CHECK in the database).
  preview = harness.quotePreview('CHAPTER_PLAN', grade6, ['c-6', 'c-1'], { ...ON_SALE_PRICING, single_payment_plan_types: ['REGULAR', 'REVISION', 'BRIDGE_COURSE'] }, 'REGULAR', 'FULL');
  assert.deepEqual([preview.total_fee, preview.single_payment_saving, preview.payable_amount, preview.fullCourse], ['350', '0', '350', false]);
  // A Bridge Course: by the day, or -- no day, or every day -- the whole course.
  const days = daysOf('day');
  preview = harness.quotePreview('BRIDGE_COURSE', days, ['day-4', 'day-2'], ON_SALE_PRICING, 'REGULAR', 'FULL');
  assert.deepEqual([preview.lines[0].title, preview.classes, preview.total_fee, preview.single_payment_saving, preview.payable_amount, preview.fullCourse],
    [harness.selectedDaysTitle, '3.5', '122.5', '0', '122.5', false]);
  for (const ids of [[], days.map((day) => day.id)]) {
    preview = harness.quotePreview('BRIDGE_COURSE', days, ids, ON_SALE_PRICING, 'REGULAR', 'FULL');
    assert.deepEqual([preview.lines, preview.payable_amount, preview.fullCourse], [bridgeOnSale().packages, '333', true]);
  }
  // A whole course past 99.5 classes is summed whole: 105 + 50 classes, 3,675 less 5% is 3,491.25 -> 3,491.
  const long = [{ regular_classes: '60', revision_classes: '50', bridge_classes: null }, { regular_classes: '45', revision_classes: '0', bridge_classes: null }];
  preview = harness.quotePreview('REGULAR_REVISION', long, [], ON_SALE_PRICING, 'REGULAR', 'FULL');
  assert.deepEqual([preview.classes, preview.total_fee, preview.single_payment_saving, preview.payable_amount], ['155', '5425', '184', '5241']);
  // Fils kept to the end: 1.5 x 35.25 = 52.875, part of the course, nothing off it.
  preview = harness.quotePreview('BRIDGE_COURSE', days, ['day-2'], { ...ON_SALE_PRICING, offer_fee: '35.25' }, 'REGULAR', 'FULL');
  assert.deepEqual([preview.total_fee, preview.single_payment_saving, preview.payable_amount], ['52.875', '0', '52.875']);
  assert.equal(harness.quotePreview('REGULAR', grade6, [], null, 'REGULAR', 'FULL'), null);
  for (const [fee, expected] of [['35.25', '53'], ['34.93', '52'], ['35', '53']]) {
    const rounded = harness.quotePreview('BRIDGE_COURSE', days, ['day-2'], { ...ON_SALE_PRICING, offer_fee: fee, single_payment_percent: '0' }, 'REGULAR', 'FULL');
    assert.equal(rounded.collection_amount, expected, 'whole AED rounds half up from the final package amount');
  }
  assert.deepEqual([quoteOf(), BRIDGE_QUOTE, { plan_type: 'BRIDGE_COURSE', full_course: true }, { plan_type: 'CHAPTER_PLAN' }].map(harness.quotePlanLabel),
    ['Regular + Revision', 'Bridge Course · Selected Chapters', 'Full Bridge Course', 'Chapter Plan · Regular classes']);
  assert.deepEqual([harness.enquiryLabel(RIYA), harness.enquiryLabel({ parent_name: 'Omar Khan', student_name: '' }), harness.enquiryLabel(null)],
    ['Riya Nair (parent of Arjun)', 'Omar Khan', '']);
});

const ENQUIRY = { ...RIYA, grade: 'Class 6', phone: '+971 501234567', phone_dial_code: '+971', phone_number: '501234567', status: 'NEW', bookings: [] };
const PLAN_STATE = `/api/sales/enquiries/${RIYA.id}/plan/`;
const enquiryPath = `/enquiries/${RIYA.id}?tab=plan-choosing`;
const emptyPlan = { lead: RIYA, latest_quote: null, current: null, locked: false, history: [] };
function studentApi(extra = {}) {
  serve({
    [`GET ${ENQUIRIES}${RIYA.id}/`]: ENQUIRY,
    [`GET ${PLAN_STATE}`]: emptyPlan,
    [`GET ${CATALOGUE}`]: list(CATALOGUE_ROWS),
    [`GET ${onSale(PLAN_ID)}`]: EVERY_WAY_ON_SALE,
    [`GET ${onSale(BRIDGE_ID)}`]: bridgeOnSale(),
    ...extra,
  });
}
const chooseCompletePayment = async () => { const option = radio('Single / Complete Payment'); if (option && !option.checked) await click(option); };
const selectSyllabus = async (title = 'Grade 6 CBSE') => click(button(`Select ${title}`));
const PAYMENT_BDE = { ...QUOTER, permissions: [...QUOTER.permissions, 'accounts.manage_initial_sales'] };
const SALE_URL = `/api/sales/enquiries/${RIYA.id}/sale/`;
const paymentPath = `/enquiries/${RIYA.id}?tab=sales`;
const saleQuote = (extra = {}) => quoteOf({ plan_type: 'CHAPTER_PLAN', class_mode: 'REVISION', classes: '10', total_fee: '500',
  payable_amount: '500', collection_amount: '500', single_payment_saving: '0', collection_mode: 'PARTIAL', ...extra });
const saleState = (extra = {}) => ({ enquiry_id: RIYA.id, quote: saleQuote(), sale: null, purchase: null,
  totals: { purchased_classes: '10', paid_classes: '0', unpaid_classes: '10', used_classes: '0', available_quota: '0',
    package_amount: '500', paid_amount: '0', remaining_amount: '500' }, payments: [], can_collect: true, stripe_configured: false,
  parent_email: 'parent@example.com', ...extra });
const startedSale = (extra = {}) => ({ id: 'initial-sale', kind: 'NEW', token_paid: '0', parent_email: 'parent@example.com', student: null,
  reservation_reference: null, expected_start_date: null, original_quote_id: QUOTE_ID, original_bde: BALA, ...extra });
const initialPayment = (extra = {}) => ({ id: 'initial-payment', purpose: 'TUITION', method: 'TRANSFER', method_label: 'Account Transfer',
  collection_mode: 'PARTIAL', amount: '300', currency: 'AED', classes: '6', status: 'SUCCEEDED', payment_date: '2026-11-09',
  recorded_by: BALA, transaction_reference: 'BANK-001', proof_name: 'receipt.png', proof_url: '/api/sales/payments/initial-payment/proof/', ...extra });
/** The Start Sale body: the given fields, plus the default new-family account choice from the enquiry. */
function assertSaleStart(data, expected) {
  const { family, billing_contact: contact, relationship, confirm_distinct_child: confirmed, ...rest } = data;
  assert.deepEqual(rest, expected);
  assert.deepEqual(family, { mode: 'NEW_FAMILY' });
  assert.equal(relationship, 'PARENT');
  assert.equal(confirmed, false);
  assert.equal(contact.full_name, RIYA.parent_name);
  assert.equal(contact.email, 'parent@example.com');
}
async function waitForAmount() {
  await act(async () => { await new Promise((resolve) => setTimeout(resolve, 230)); });
  await settle();
}

test('Without initial-sales permission the Sales tab cannot request or mutate financial data', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState() });
  await open(paymentPath, QUOTER);
  assert.match(bodyText(), /do not have access to initial sales and payments/);
  assert.equal(calls('GET', SALE_URL).length, 0);
  assert.equal(button('Start New Sale'), undefined);
  assert.equal(button('Generate Stripe payment link'), undefined);
});

test('A refused foreign enquiry never loads its sale or offers collection controls', async () => {
  studentApi({ [`GET ${ENQUIRIES}${RIYA.id}/`]: () => fail(404, { error: 'NOT_FOUND', message: 'No such enquiry.' }) });
  await open(paymentPath, PAYMENT_BDE);
  assert.equal(calls('GET', SALE_URL).length, 0);
  assert.equal(button('Start New Sale'), undefined);
  assert.equal(button('Generate Stripe payment link'), undefined);
});

test('Sales & Payment loads the immutable quote automatically and starts a New Sale only, pointing Token Sale to Plan Choosing', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState() });
  const page = await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /Selected quote.*Chapter Plan · Revision classes.*Purchased classes10.*AED 500/);
  assert.ok(button('Start New Sale'));
  assert.equal(radio('Token Sale'), undefined, 'a Token Sale is chosen with its plan in Plan Choosing');
  assert.equal(input('token-start-date'), null);
  assert.match(bodyText(), /To reserve with an AED 100 token instead, choose Token Sale with the tuition plan in Plan Choosing\./);
  assert.equal(calls('GET', CATALOGUE).length, 0);
  assert.equal(button('Generate Stripe payment link'), undefined);
  await click(link('Plan Choosing'));
  assert.equal(new URLSearchParams(page.location().search).get('tab'), 'plan-choosing');
});

test('Initial direct tuition form calculates on the server, uploads a receipt and becomes read-only after enrollment', async () => {
  let state = saleState();
  studentApi({
    [`GET ${SALE_URL}`]: () => ok(state),
    [`POST ${SALE_URL}`]: () => ok(state = saleState({ sale: startedSale() })),
    [`GET ${SALE_URL}amount/`]: ({ params }) => { assert.equal(params.classes, '10'); return ok({ amount: '500', classes: '10', currency: 'AED' }); },
    [`POST ${SALE_URL}payments/`]: ({ data }) => {
      assert.equal(data.get('purpose'), 'TUITION'); assert.equal(data.get('collection_mode'), 'PARTIAL');
      assert.equal(data.get('method'), 'TRANSFER'); assert.equal(data.get('amount'), '500');
      assert.equal(data.get('payment_date'), '2026-01-01'); assert.equal(data.get('received_confirmed'), 'true');
      assert.equal(data.get('proof').name, 'receipt.png'); assert.ok(data.get('request_id'));
      state = saleState({ sale: startedSale({ student: { id: 'enrolled-student', student_code: 'EDP00018' } }),
        totals: { purchased_classes: '10', paid_classes: '10', unpaid_classes: '0', used_classes: '0', available_quota: '10', package_amount: '500', paid_amount: '500', remaining_amount: '0' },
        payments: [initialPayment({ amount: '500', classes: '10' })], can_collect: false });
      return ok({ payment: state.payments[0], state });
    },
  });
  await open(paymentPath, PAYMENT_BDE);
  await click(button('Start New Sale'));
  await waitForAmount();
  assert.match(bodyText(), /Amount payable: AED 500/);
  assert.equal(button('Generate Stripe payment link').disabled, true);
  await choose('payment-method', 'Account Transfer');
  assert.equal(button('Confirm received payment').disabled, true);
  await typeInto(input('payment-date'), '2026-01-01');
  const receipt = new File(['test PNG bytes'], 'receipt.png', { type: 'image/png' });
  Object.defineProperty(input('payment-proof'), 'files', { configurable: true, value: [receipt] });
  await fire(input('payment-proof'), new window.Event('change', { bubbles: true }));
  const confirm = [...document.querySelectorAll('input[type="checkbox"]')].find((box) => box.closest('label')?.textContent.includes('actually been received'));
  await click(confirm);
  assert.equal(button('Confirm received payment').disabled, false);
  await fire(button('Confirm received payment').closest('form'), new window.Event('submit', { bubbles: true, cancelable: true }));
  assert.match(bodyText(), /EDP00018.*Enrollment complete/);
  assert.equal(button('Confirm received payment'), undefined);
  assert.equal(button('Generate Stripe payment link'), undefined);
  assert.match(bodyText(), /Payment history.*AED 500/);
});

test('Token Sale is chosen with its plan: AED 100 first, a payment deadline, no Single / Partial / AutoPay and no parent details', async () => {
  let state = saleState({ quote: null, totals: NO_PLAN_TOTALS });
  studentApi({
    [`GET ${SALE_URL}`]: () => ok(state),
    [`POST ${TOKEN_URL}`]: () => {
      state = saleState({ quote: tokenQuote(), sale: tokenSale({ expected_start_date: FUTURE_START, balance_due_date: FUTURE_DEADLINE,
        deadline_status: 'UPCOMING', original_quote_id: 'token-quote' }), totals: { ...CREDITED, paid_amount: '0', net_collected: '0', remaining_amount: '350', outstanding_amount: '350' } });
      return ok({ quote: tokenQuote(), state });
    },
    [`GET ${SALE_URL}amount/`]: ({ params }) => { assert.deepEqual(params, { purpose: 'TOKEN', collection_mode: 'FULL', classes: '0' }); return ok({ amount: '100', classes: '0', currency: 'AED' }); },
  });
  const page = await open(enquiryPath, PAYMENT_BDE);
  await selectSyllabus('Grade 7 CBSE');
  await click(radio('Full Bridge Course'));
  assert.deepEqual(saleTypes().map((choice) => choice.value), ['NEW', 'TOKEN']);
  assert.equal(intentions().length, 0, 'the sale type comes first');
  assert.equal(button('Create quote…'), undefined);
  await click(radio('Token Sale'));
  assert.equal(intentions().length, 0, 'a Token Sale has no Single / Partial / AutoPay choice');
  assert.match(bodyText(), /Token Sale – Payment details.*First payment – fixedAED 100.*Tuition packageAED 350.*no single-payment discount.*Remaining balanceAED 250/);
  assert.equal(input('token-balance-due-date').required, true);
  assert.equal(input('token-start-date').required, true);
  assert.equal(button('Create token reservation…').disabled, true);
  await typeInto(input('token-balance-due-date'), FUTURE_DEADLINE);
  assert.equal(button('Create token reservation…').disabled, true, 'the expected class start date is still required');
  await typeInto(input('token-start-date'), FUTURE_START);
  await click(button('Create token reservation…'));
  assert.match(clean(topDialog().textContent), new RegExp(`Tuition package \\(Token Sale\\)AED 350.*Token, paid firstAED 100.*Remaining balance, one paymentAED 250.*Payment deadline${FUTURE_DEADLINE}.*Expected class start${FUTURE_START}`));
  assert.equal(topDialog().querySelectorAll('input:not([type="hidden"])').length, 0, 'nothing about the parent is asked');
  await click(button('Create token reservation', topDialog()));
  assert.deepEqual(tokenPosts().map((entry) => entry.data), [{ syllabus: BRIDGE_ID, revision: 1, plan_type: 'BRIDGE_COURSE', chapter_ids: [],
    replaces: null, pricing_version: 3, expected_start_date: FUTURE_START, balance_due_date: FUTURE_DEADLINE }]);
  assert.equal(quotePosts().length, 0, 'never a New Sale quote');
  assert.match(bodyText(), /Token reservation TOK000009 is created with quote Q-000011\. Collect the AED 100 token in Sales & Payment\./);
  assert.match(bodyText(), new RegExp(`Token reservation.*ReservationTOK000009.*Payment deadline${FUTURE_DEADLINE}.*Current selected plan`));

  await page.go(paymentPath); await waitForAmount();
  assert.match(bodyText(), /Selected quote.*Token Sale/);
  assert.match(cardText('Token reservation – TOK000009'), new RegExp(`Token paymentAwaiting token payment.*Payment deadline${FUTURE_DEADLINE}.*Selected tuition packageFull Bridge Course – Grade 7 CBSEAED 350.*Token already paidNot yet.*Remaining amountAED 350`));
  assert.match(bodyText(), /Collect token · AED 100.*Amount payable: AED 100 · No classes allocated/);
  assert.equal(input('paid-classes'), null);
  assert.doesNotMatch(bodyText(), /Enrollment complete/);
});

test('An issued complete-payment quote is read-only; changing intention requires a reviewed explicit replacement', async () => {
  let state = saleState({ sale: startedSale(), quote: saleQuote({ collection_mode: 'FULL', single_payment_saving: '25', payable_amount: '475', collection_amount: '475' }) });
  const replacement = `/api/sales/enquiries/${RIYA.id}/installment-quote/`;
  studentApi({ [`GET ${SALE_URL}`]: () => ok(state), [`GET ${SALE_URL}amount/`]: { amount: '475', classes: '10', currency: 'AED' },
    [`GET ${replacement}`]: ({ params }) => {
      assert.deepEqual(params, { quote_id: QUOTE_ID, collection_mode: 'PARTIAL' });
      return ok({ quote_id: QUOTE_ID, collection_mode: 'PARTIAL', collection_subtotal: '500', collection_discount: '0', collection_amount: '500', pricing_version: 3 });
    },
    [`POST ${replacement}`]: ({ data }) => {
      assert.deepEqual(data, { quote_id: QUOTE_ID, collection_mode: 'PARTIAL' });
      state = saleState({ sale: startedSale(), quote: saleQuote({ id: 'replacement-quote', supersedes: QUOTE_ID }) });
      return ok(state.quote);
    },
  });
  await open(paymentPath, PAYMENT_BDE);
  await waitForAmount();
  assert.equal(document.getElementById('collection-mode'), null);
  assert.equal(input('paid-classes').readOnly, true);
  await click(button('Change collection intention'));
  assert.equal(button('Issue replacement quote', topDialog()).disabled, true);
  assert.match(clean(topDialog().textContent), /original quote and its history remain preserved/);
  await choose('replacement-collection-mode', 'Partial Payment');
  assert.match(clean(topDialog().textContent), /Replacement package: AED 500/);
  assert.equal(calls('POST', replacement).length, 0);
  await click(button('Issue replacement quote', topDialog()));
  assert.equal(calls('POST', replacement).length, 1);
  assert.equal(input('paid-classes').readOnly, false);
});

test('Generating a Stripe link remains pending and exposes sharing without marking a student enrolled', async () => {
  const pending = initialPayment({ method: 'STRIPE', method_label: 'Stripe', status: 'PENDING', amount: '500', classes: '10',
    proof_url: null, payment_url: 'https://checkout.stripe.com/c/pay/test-session' });
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale(), stripe_configured: true }),
    [`GET ${SALE_URL}amount/`]: { amount: '500', classes: '10', currency: 'AED' },
    [`POST ${SALE_URL}payments/`]: ({ data }) => { assert.equal(data.get('method'), 'STRIPE'); return ok({ payment: pending,
      state: saleState({ sale: startedSale(), payments: [pending], stripe_configured: true }) }); },
  });
  await open(paymentPath, PAYMENT_BDE);
  await waitForAmount();
  await click(button('Generate Stripe payment link'));
  assert.equal(calls('POST', `${SALE_URL}payments/`).length, 0, 'nothing is generated before the review');
  assert.match(clean(topDialog().textContent), /cannot be changed on Stripe; Stripe asks for the parent’s email only when Eduport Plus has none.*AED 500 · 10 classes/);
  await click(button('Generate link', topDialog()));
  assert.equal(calls('POST', `${SALE_URL}payments/`).length, 1);
  assert.match(bodyText(), /Awaiting payment/);
  assert.ok(button('Copy payment link'));
  assert.ok(document.querySelector('a[href*="checkout.stripe.com"]') || [...document.querySelectorAll('a')].some((a) => a.href.includes('wa.me') && decodeURIComponent(a.href).includes('checkout.stripe.com')));
  assert.doesNotMatch(bodyText(), /Enrollment complete/);
  assert.equal(input('payment-proof'), null);
});
const classModeRadio = (mode) => document.querySelector(`input[name="chapter-class-mode"][value="${mode}"]`);

test('BDE Autopay reviews all dated class allocations on the server before creating the combined paid Checkout', async () => {
  let reviewed;
  const reviewedRows = [{ position: 0, classes: '2', amount: '100', due_at: null },
    { position: 1, classes: '8', amount: '400', due_at: '2027-01-10T06:00:00Z' }];
  const pending = initialPayment({ method: 'STRIPE', method_label: 'Stripe', status: 'PENDING', amount: '100', classes: '2',
    proof_url: null, payment_url: 'https://checkout.stripe.com/c/pay/autopay-test' });
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale(), quote: saleQuote({ collection_mode: 'AUTOPAY' }), billing_timezone: 'Asia/Dubai', stripe_configured: true, autopay_configured: true }),
    [`GET ${SALE_URL}amount/`]: { amount: '500', classes: '10', currency: 'AED' },
    [`POST ${SALE_URL}autopay/preview/`]: ({ data }) => { reviewed = data; return ok({ quote_id: QUOTE_ID, classes: '10', package_amount: '500', billing_timezone: 'Asia/Dubai', installments: reviewedRows, review_token: 'server-review', checkout_available: true }); },
    [`POST ${SALE_URL}autopay/`]: ({ data }) => {
      assert.equal(data.review_token, 'server-review'); assert.ok(data.request_id);
      assert.deepEqual(data.installments, reviewed.installments);
      assert.equal('amount' in data, false, 'the client never supplies a trusted schedule price');
      return ok(saleState({ sale: startedSale(), quote: saleQuote({ collection_mode: 'AUTOPAY' }), payments: [pending], stripe_configured: true }));
    },
  });
  await open(paymentPath, PAYMENT_BDE);
  assert.equal(document.getElementById('collection-mode'), null);
  assert.match(bodyText(), /Asia\/Dubai/);
  assert.equal(input('payment-proof'), null);
  assert.equal(button('Confirm schedule & generate Stripe Checkout'), undefined);
  await typeInto(input('autopay-initial-classes'), '2');
  await typeInto(input('autopay-classes-0'), '8');
  await typeInto(input('autopay-due-0'), '2027-01-10T10:00');
  await fire(button('Review complete schedule').closest('form'), new window.Event('submit', { bubbles: true, cancelable: true }));
  assert.match(bodyText(), /Review · 10 classes · AED 500.*Initial payment · 2 classesAED 100.*Installment 1 · 8 classesAED 400/);
  assert.equal(calls('POST', `${SALE_URL}autopay/`).length, 0);
  await click(button('Confirm schedule & generate Stripe Checkout'));
  assert.match(bodyText(), /Awaiting payment/);
  assert.doesNotMatch(bodyText(), /Enrollment complete/);
});

test('Editing an Autopay schedule invalidates its review and failed validation cannot create Checkout', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale(), quote: saleQuote({ collection_mode: 'AUTOPAY' }), billing_timezone: 'Asia/Dubai' }),
    [`GET ${SALE_URL}amount/`]: { amount: '500', classes: '10', currency: 'AED' },
    [`POST ${SALE_URL}autopay/preview/`]: () => fail(400, { error: 'INVALID_SCHEDULE', message: 'Cover exactly the package classes.' }),
  });
  await open(paymentPath, PAYMENT_BDE); assert.equal(document.getElementById('collection-mode'), null);
  await typeInto(input('autopay-initial-classes'), '2'); await typeInto(input('autopay-classes-0'), '9'); await typeInto(input('autopay-due-0'), '2027-01-10T10:00');
  await fire(button('Review complete schedule').closest('form'), new window.Event('submit', { bubbles: true, cancelable: true }));
  assert.match(bodyText(), /Cover exactly the package classes/);
  assert.equal(button('Confirm schedule & generate Stripe Checkout'), undefined);
  await click(button('Add installment'));
  assert.ok(input('autopay-classes-1'));
  await click(button('Remove installment 2'));
  assert.equal(input('autopay-classes-1'), null);
});

test('Autopay history is visible after enrollment while BDE collection controls remain absent', async () => {
  const agreement = { id: 'agreement', status: 'ACTIVE', setup_status: 'READY', setup_message: '', billing_timezone: 'Asia/Dubai',
    creator: { name: 'Bala', role: 'BDE' }, source: 'BDE_INITIAL', package_amount: '500', remaining_amount: '400', next_collection_at: '2027-01-10T06:00:00Z',
    card_brand: 'visa', card_last4: '4242', stripe_customer_id: 'cus_test', stripe_payment_method_id: 'pm_test', installments: [
      { id: 'initial', position: 0, classes: '2', amount: '100', status: 'PAID', due_at: null, attempts: [] },
      { id: 'next', position: 1, classes: '8', amount: '400', status: 'FAILED', due_at: '2027-01-10T06:00:00Z',
        attempts: [{ id: 'attempt', number: 1, status: 'FAILED', created_at: '2027-01-10T06:00:00Z', error_code: 'card_declined', stripe_payment_intent_id: 'pi_test' }] },
    ] };
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale({ student: { id: 'student', student_code: 'EDP00018' } }), autopay: agreement }) });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /AutopayACTIVE.*Bala · BDE.*AED 400.*4242/);
  assert.match(bodyText(), /unpaid installment blocks later collections/);
  assert.equal(input('collection-mode'), null);
  assert.equal(button('Generate Stripe payment link'), undefined);
  assert.equal(button('Generate initial Checkout again'), undefined);
});

test('Stripe Billing history shows independent outstanding invoices and provider recovery without BDE controls', async () => {
  const agreement = { id: 'native-agreement', collection_engine: 'STRIPE_BILLING', billing_status: 'PROVISIONED',
    billing_message: '', status: 'ACTIVE', setup_status: 'READY', billing_timezone: 'Asia/Dubai',
    stripe_subscription_id: 'sub_native', stripe_subscription_status: 'past_due', stripe_schedule_id: 'sub_sched_native',
    stripe_schedule_status: 'active', next_retry_at: '2027-01-28T06:00:00Z',
    creator: { name: 'Bala', role: 'BDE' }, source: 'BDE_INITIAL', package_amount: '500', remaining_amount: '250',
    next_collection_at: '2027-02-10T06:00:00Z', card_brand: 'visa', card_last4: '4242', stripe_customer_id: 'cus_test',
    installments: [
      { id: 'initial', position: 0, classes: '2', amount: '100', status: 'PAID', due_at: null, attempts: [] },
      { id: 'december', position: 1, classes: '3', amount: '150', status: 'FAILED', due_at: '2026-12-10T06:00:00Z',
        stripe_invoice_id: 'in_december', stripe_invoice_number: 'EDP-DEC', stripe_invoice_status: 'open',
        next_payment_attempt: '2027-01-28T06:00:00Z', attempts: [] },
      { id: 'january', position: 2, classes: '3', amount: '150', status: 'PAID', due_at: '2027-01-10T06:00:00Z',
        stripe_invoice_id: 'in_january', stripe_invoice_number: 'EDP-JAN', stripe_invoice_status: 'paid', attempts: [] },
      { id: 'february', position: 3, classes: '2', amount: '100', status: 'SCHEDULED', due_at: '2027-02-10T06:00:00Z', attempts: [] },
    ] };
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale({ student: { id: 'student', student_code: 'EDP00018' } }), autopay: agreement }) });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /Stripe Billing/);
  assert.match(bodyText(), /past_due/);
  assert.match(bodyText(), /EDP-DEC · open/);
  assert.match(bodyText(), /EDP-JAN · paid/);
  assert.match(bodyText(), /sub_native · sub_sched_native/);
  assert.doesNotMatch(bodyText(), /unpaid installment blocks later collections/);
  assert.equal(button('Generate Stripe payment link'), undefined);
  assert.equal(input('collection-mode'), null);
  assert.equal(calls('POST', `${SALE_URL}payments/`).length, 0);
});

test('Parent authentication confirms the existing PaymentIntent through Stripe and never grants quota in the browser', async () => {
  let confirmation;
  window.Stripe = (key) => {
    assert.equal(key, 'pk_test_fixture');
    return { confirmCardPayment: async (...args) => { confirmation = args; return { paymentIntent: { status: 'succeeded' } }; } };
  };
  serve({ 'GET /api/sales/autopay/actions/private-fixture/': {
    status: 'REQUIRES_CUSTOMER_ACTION', needs_action: true, amount: '150', package_amount: '500', currency: 'AED',
    billing_timezone: 'Asia/Dubai', consent_text: 'Agreed card collections', terms_url: 'https://eduport.test/terms',
    schedule: [{ position: 1, amount: '150', classes: '3', due_at: '2027-01-10T06:00:00Z' }],
    publishable_key: 'pk_test_fixture', client_secret: 'pi_fixture_secret', payment_method_id: 'pm_fixture',
  } });
  try {
    await open('/autopay/confirm/private-fixture', PAYMENT_BDE);
    await click(button('Authenticate AED 150'));
    assert.deepEqual(confirmation, ['pi_fixture_secret', { payment_method: 'pm_fixture' }]);
    assert.match(bodyText(), /Authentication submitted.*once Stripe verifies the payment/);
    assert.equal(globalThis.__salesApi.calls.filter((entry) => entry.method === 'POST').length, 0);
    assert.doesNotMatch(bodyText(), /Enrollment complete|quota credited/);
  } finally { delete window.Stripe; }
});

test('Chapter Plan mode switches preserve chapter ids, update the count column and recalculate the quote', async () => {
  studentApi();
  await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await chooseCompletePayment();
  assert.equal(classModeRadio('REGULAR'), null);
  await click(radio('Chapter Plan'));
  await chooseCompletePayment();
  assert.equal(classModeRadio('REGULAR').checked, true);
  assert.equal(classModeRadio('REVISION').checked, false);
  await click(chapterBox(1));
  await chooseCompletePayment();
  await click(chapterBox(2));
  await chooseCompletePayment();
  assert.ok(headers().includes('Regular classes'));
  assert.match(bodyText(), /Chapter Plan PackageAED 315.*9 Classes × AED 35/);
  await click(classModeRadio('REVISION'));
  assert.equal(chapterBox(1).checked, true);
  assert.equal(chapterBox(2).checked, true);
  assert.ok(headers().includes('Revision classes'));
  assert.equal(headers().includes('Regular classes'), false);
  assert.equal(clean(rows()[0].querySelector('td:last-child').textContent), '2');
  assert.match(bodyText(), /Chapter Plan PackageAED 140.*4 Classes × AED 35/);
  await click(classModeRadio('REGULAR'));
  assert.equal(chapterBox(1).checked, true);
  assert.equal(chapterBox(2).checked, true);
  assert.match(bodyText(), /Chapter Plan PackageAED 315.*9 Classes × AED 35/);
  await click(button('Change syllabus'));
  await selectSyllabus();
  await chooseCompletePayment();
  assert.equal(chapterBox(1).checked, true);
  assert.equal(classModeRadio('REGULAR').checked, true);
});

test('Chapter Plan Select all and Clear work in both modes; the toggle is absent from every other plan', async () => {
  studentApi();
  await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await chooseCompletePayment();
  await click(radio('Chapter Plan'));
  await chooseCompletePayment();
  for (const [mode, classes] of [['REGULAR', '38'], ['REVISION', '19']]) {
    await click(classModeRadio(mode));
    await click(button('Select all'));
    assert.equal([...document.querySelectorAll('input[type="checkbox"]')].every((box) => box.checked), true);
    assert.match(bodyText(), new RegExp(`10 of 10 chapters chosen.*${classes} Classes × AED 35`));
    await click(button('Clear'));
    assert.equal([...document.querySelectorAll('input[type="checkbox"]')].some((box) => box.checked), false);
    assert.equal(classModeRadio(mode).checked, true);
    assert.equal(button('Create quote…').disabled, true);
  }
  for (const plan of ['Regular Only', 'Revision Only', 'Regular + Revision']) {
    await click(radio(plan));
    assert.equal(classModeRadio('REGULAR'), null);
    assert.equal(classModeRadio('REVISION'), null);
  }
  await click(button('Change syllabus'));
  await selectSyllabus('Grade 7 CBSE');
  await chooseCompletePayment();
  for (const plan of ['Full Bridge Course', 'Selected Chapters']) {
    await click(radio(plan));
    assert.equal(classModeRadio('REGULAR'), null);
    assert.equal(classModeRadio('REVISION'), null);
  }
});

test('Missing, invalid and zero Revision counts block quoting without falling back to Regular or dropping chapters', async () => {
  for (const invalid of [null, '-1', '0.25', '100', '0']) {
    const chapters = EVERY_WAY_ON_SALE.chapters.map((chapter) => ({ ...chapter, revision_classes: invalid }));
    studentApi({ [`GET ${onSale(PLAN_ID)}`]: { ...EVERY_WAY_ON_SALE, chapters } });
    await open(enquiryPath, QUOTER);
    await selectSyllabus();
  await chooseCompletePayment();
    await click(radio('Chapter Plan'));
  await chooseCompletePayment();
    await click(chapterBox(1));
  await chooseCompletePayment();
    await click(classModeRadio('REVISION'));
    assert.equal(chapterBox(1).checked, true);
    assert.equal(button('Create quote…').disabled, true);
    assert.equal(headers().includes('Regular classes'), false);
    assert.match(bodyText(), invalid === '0' ? /no Revision classes/ : /Revision is unavailable/);
    if (invalid !== '0') assert.match(clean(rows()[0].textContent), /Revision unavailable/);
    await click(classModeRadio('REGULAR'));
    assert.equal(chapterBox(1).checked, true);
    assert.equal(button('Create quote…').disabled, false);
    await mounted.pop().unmount();
  }
});

test('Chapter Plan Revision request pins mode, chapters, revision and Admin pricing; confirmation and saved detail show Revision', async () => {
  const issued = quoteOf({ plan_type: 'CHAPTER_PLAN', class_mode: 'REVISION', full_course: false, is_current: true,
    classes: '4', total_fee: '141', payable_amount: '141', single_payment_saving: '0',
    lines: [{ plan_type: 'CHAPTER_PLAN', title: 'Chapter Plan Package', classes: '4', fee_per_class: '35.25', total: '141', single_payment: null }],
    chapters: EVERY_WAY_ON_SALE.chapters.slice(0, 2).map((chapter) => ({ id: chapter.id, position: chapter.position, name: chapter.name, classes: '2', revision_classes: '2' })) });
  studentApi({ [`GET ${onSale(PLAN_ID)}`]: { ...EVERY_WAY_ON_SALE, pricing: { ...ON_SALE_PRICING, offer_fee: '35.25' } },
    [`POST ${QUOTES}`]: issued, [`GET ${quoteAt()}`]: issued });
  const page = await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await chooseCompletePayment();
  await click(radio('Chapter Plan'));
  await chooseCompletePayment();
  await click(chapterBox(1));
  await chooseCompletePayment();
  await click(chapterBox(2));
  await chooseCompletePayment();
  await click(classModeRadio('REVISION'));
  assert.match(bodyText(), /Chapter Plan PackageAED 141.*4 Classes/);
  await click(button('Create quote…'));
  assert.match(clean(topDialog().textContent), /Chapter Plan · Revision classes/);
  await click(button('Issue quote', topDialog()));
  assert.deepEqual(quotePosts()[0].data, { syllabus: PLAN_ID, revision: 1, plan_type: 'CHAPTER_PLAN', class_mode: 'REVISION', collection_mode: 'FULL',
    chapter_ids: EVERY_WAY_ON_SALE.chapters.slice(0, 2).map((chapter) => chapter.id), lead: RIYA.id, replaces: null, pricing_version: ON_SALE_PRICING.version });
  assert.match(bodyText(), /Current selected plan.*Chapter Plan · Revision classes/);
  assert.ok(headers().includes('Revision classes'));
  assert.equal(headers().includes('Regular classes'), false);
  await click(button('Edit / change plan'));
  assert.equal(classModeRadio('REVISION').checked, true);
  assert.equal(chapterBox(1).checked, true);
  assert.equal(chapterBox(2).checked, true);
  await page.go(`/quotes/${QUOTE_ID}`);
  await settle();
  assert.match(bodyText(), /Quote Q-000007.*Chapter Plan · Revision classes/);
  assert.match(bodyText(), /4 Classes × AED 35.25/);
});

test('Syllabus cards use catalogue totals and enabled plans, with a distinct Bridge Course structure', async () => {
  const grade9 = { ...CATALOGUE_ROWS[0], title: 'Grade 9 CBSE', grade: 9, plan_types: ['REGULAR', 'REVISION', 'CHAPTER_PLAN', 'REGULAR_REVISION'],
    totals: { regular: '79', revision: '41', bridge: null } };
  const bridge = { ...CATALOGUE_ROWS[1], totals: { regular: null, revision: null, bridge: '30' } };
  studentApi({ [`GET ${CATALOGUE}`]: list([bridge, grade9]) });
  await open(enquiryPath, QUOTER);
  const cards = [...document.querySelectorAll('ul[aria-label="Plans on sale"] article')];
  assert.equal(cards.length, 2);
  assert.equal(document.querySelector('table'), null, 'the enquiry catalogue uses cards at desktop widths too');
  assert.match(clean(cards[0].textContent), /Grade 7 CBSEBridge Course.*30 classes/);
  assert.doesNotMatch(clean(cards[0].textContent), /Regular|Revision|Plan options|Full Bridge Course|Selected Chapters/);
  assert.match(clean(cards[1].textContent), /Grade 9 CBSEChapter-wise.*120 classes.*79 Regular · 41 Revision/);
  const badges = cards[1].querySelector('[aria-label="Plan options for Grade 9 CBSE"]');
  assert.deepEqual([...badges.querySelectorAll('[data-slot="badge"]')].map((badge) => clean(badge.textContent)),
    ['Regular', 'Revision', 'Chapter Plan', 'Regular + Revision']);
  assert.equal(calls('GET', CATALOGUE).length, 1);
  assert.equal(calls('GET', onSale(PLAN_ID)).length, 0, 'cards need no detail requests');
  await selectSyllabus('Grade 7 CBSE');
  await chooseCompletePayment();
  assert.deepEqual([...document.querySelectorAll('input[name="quote-plan-type"]')].map((el) => el.value), ['full', 'selected']);
  await mounted.pop().unmount();

  studentApi({ [`GET ${CATALOGUE}`]: list([{ ...grade9, plan_types: ['REVISION'], totals: { regular: '1.5', revision: '2', bridge: null } }]),
    [`GET ${onSale(PLAN_ID)}`]: { ...EVERY_WAY_ON_SALE, title: grade9.title, grade: 9, revision: 4, plan_types: ['REVISION'] } });
  await open(enquiryPath, QUOTER);
  const card = document.querySelector('ul[aria-label="Plans on sale"] article');
  assert.match(clean(card.textContent), /3.5 classes.*1.5 Regular · 2 Revision/);
  assert.deepEqual([...card.querySelectorAll('[aria-label^="Plan options"] [data-slot="badge"]')].map((badge) => clean(badge.textContent)), ['Revision']);
  await selectSyllabus(grade9.title);
  await chooseCompletePayment();
  assert.deepEqual([...document.querySelectorAll('input[name="quote-plan-type"]')].map((el) => el.value), ['REVISION']);
  assert.match(bodyText(), /Revision 4/);
});

test('Syllabus card search, structure, board, grade and pagination retain the enquiry tab', async () => {
  studentApi({ [`GET ${CATALOGUE}`]: { count: 26, results: CATALOGUE_ROWS } });
  const page = await open(enquiryPath, QUOTER);
  await click(button('Next'));
  assert.equal(calls('GET', CATALOGUE).at(-1).params.page, 2);
  const search = document.querySelector('input[aria-label="Search plans"]');
  await typeInto(search, 'Grade 7');
  await fire(search.closest('form'), new window.Event('submit', { bubbles: true, cancelable: true }));
  assert.deepEqual(calls('GET', CATALOGUE).at(-1).params, { page: 1, page_size: 25, q: 'Grade 7' });
  await choose('Filter by structure', 'Bridge Course');
  await choose('Filter by board', 'CBSE');
  await choose('Filter by grade', 'Grade 7');
  assert.deepEqual(calls('GET', CATALOGUE).at(-1).params,
    { page: 1, page_size: 25, q: 'Grade 7', structure: 'BRIDGE_COURSE', board: 'CBSE', grade: '7' });
  assert.equal(new URLSearchParams(page.location().search).get('tab'), 'plan-choosing');
  await click(button('Clear all filters'));
  assert.deepEqual(calls('GET', CATALOGUE).at(-1).params, { page: 1, page_size: 25 });
  assert.equal(search.value, '');
  assert.equal(new URLSearchParams(page.location().search).get('tab'), 'plan-choosing');
});

test('Compact syllabus card actions preview and download each pinned PDF, sharing only the existing WhatsApp message', async () => {
  studentApi(Object.fromEntries([PLAN_ID, BRIDGE_ID].map((id) => [`GET ${onSale(id, 'pdf/')}`, () => Promise.resolve({
    data: new Blob(['%PDF-']), headers: { 'content-disposition': `attachment; filename="${id}.pdf"` },
  })])));
  await open(enquiryPath, QUOTER);
  const cards = [...document.querySelectorAll('ul[aria-label="Plans on sale"] article')];
  for (const [index, id] of [PLAN_ID, BRIDGE_ID].entries()) {
    const card = cards[index];
    const whatsapp = card.querySelector('a[aria-label$="through WhatsApp"]');
    assert.equal(clean(whatsapp.textContent), 'Share');
    const url = new URL(whatsapp.href);
    assert.equal(url.hostname, 'wa.me');
    assert.equal(url.pathname, '/971501234567');
    assert.match(url.searchParams.get('text'), /Hello Riya Nair.*I will attach the syllabus PDF/);
    assert.doesNotMatch(url.searchParams.get('text'), /https?:|localhost|blob:|\/api\//);
    await click(button('Preview', card));
    assert.ok(document.querySelector('iframe[src^="blob:"]'));
    assert.deepEqual(calls('GET', onSale(id, 'pdf/')).at(-1).params, { disposition: 'inline', revision: 1 });
    await fire(topDialog(), new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
    await click(button('Download', card));
    assert.equal(saved.at(-1).name, `${id}.pdf`);
    assert.deepEqual(calls('GET', onSale(id, 'pdf/')).at(-1).params, { revision: 1 });
  }
});

test('Student quote: select syllabus first, then its enabled plan; fixed student and pricing are confirmed before saving', async () => {
  studentApi({ [`POST ${QUOTES}`]: quoteOf({ is_current: true }) });
  const page = await open(enquiryPath, QUOTER);
  assert.equal(radio('Regular Only'), undefined);
  assert.equal(button('Create quote…'), undefined);
  await selectSyllabus();
  await chooseCompletePayment();
  assert.equal(radio('Regular Only').checked, false);
  assert.equal(button('Create quote…').disabled, true);
  await click(radio('Regular + Revision'));
  await chooseCompletePayment();
  assert.match(bodyText(), /Revision Course .*PackageAED 665/);
  assert.match(bodyText(), /57 Classes.*AED 1,995.*AED 66.*AED 1,929/);
  await click(button('Create quote…'));
  const dialog = topDialog();
  assert.match(clean(dialog.textContent), /For Riya Nair \(parent of Arjun\)/);
  assert.equal(radio('No enquiry'), undefined);
  assert.equal(quotePosts().length, 0);
  await click(button('Issue quote', dialog));
  assert.deepEqual(quotePosts()[0].data, { syllabus: PLAN_ID, revision: 1, plan_type: 'REGULAR_REVISION', collection_mode: 'FULL', chapter_ids: [], lead: RIYA.id, replaces: null, pricing_version: ON_SALE_PRICING.version });
  assert.equal(page.location().pathname, `/enquiries/${RIYA.id}`);
  assert.match(bodyText(), /Current selected plan.*Q-000007.*57 Classes/);
  assert.match(bodyText(), /Quote history.*Q-000007/);
  assert.ok(button('Edit / change plan'));
  assert.ok(button('Download quote PDF'));
});

test('Student Chapter Plan: scoped chapters, calculation and validation; selections survive retry and back navigation', async () => {
  let posts = 0;
  studentApi({ [`POST ${QUOTES}`]: () => posts++ ? ok(quoteOf({ plan_type: 'CHAPTER_PLAN', full_course: false, is_current: true })) : fail(400, { error: 'VALIDATION_ERROR', message: 'Choose one of your own enquiries.', fields: { lead: ['Choose one of your own enquiries.'] } }) });
  await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await chooseCompletePayment();
  await click(radio('Chapter Plan'));
  await chooseCompletePayment();
  assert.equal(button('Create quote…').disabled, true);
  await click(chapterBox(7));
  await chooseCompletePayment();
  await click(chapterBox(2));
  await chooseCompletePayment();
  assert.match(bodyText(), /2 of 10 chapters chosen.*Chapter Plan PackageAED 350.*10 Classes × AED 35/);
  await click(button('Change syllabus'));
  await selectSyllabus();
  await chooseCompletePayment();
  assert.equal(chapterBox(7).checked, true);
  assert.equal(chapterBox(2).checked, true);
  await click(button('Create quote…'));
  await click(button('Issue quote', topDialog()));
  assert.deepEqual(quotePosts()[0].data.chapter_ids, ['r1-1', 'r1-6']);
  assert.equal(quotePosts()[0].data.lead, RIYA.id);
  assert.match(clean(topDialog().textContent), /Choose one of your own enquiries/);
  await click(button('Issue quote', topDialog()));
  assert.match(bodyText(), /Current selected plan/);
});

test('Student Bridge Course: Full Bridge Course or Selected Chapters; stale revision blocks quoting until reload', async () => {
  let current = bridgeOnSale();
  let posts = 0;
  studentApi({
    [`GET ${onSale(BRIDGE_ID)}`]: () => ok(current),
    [`POST ${QUOTES}`]: () => posts++ ? ok(quoteOf({ syllabus: { ...BRIDGE_QUOTE.syllabus }, plan_type: 'BRIDGE_COURSE', is_current: true })) : fail(409, { error: 'REVISION_CHANGED', message: 'The syllabus was updated. Reload and select the plan again.', revision: 2 }),
  });
  await open(enquiryPath, QUOTER);
  await selectSyllabus('Grade 7 CBSE');
  await chooseCompletePayment();
  assert.deepEqual([...document.querySelectorAll('input[name="quote-plan-type"]')].map((el) => el.value), ['full', 'selected']);
  await click(radio('Full Bridge Course'));
  await chooseCompletePayment();
  assert.match(bodyText(), /Bridge Course PackageAED 350.*10 Classes.*AED 333/);
  await click(radio('Selected Chapters'));
  await chooseCompletePayment();
  assert.doesNotMatch(bodyText(), /Choose at least one chapter for the Chapter Plan/);
  assert.equal(button('Create quote…').disabled, true);
  await click(chapterBox(4));
  await chooseCompletePayment();
  await click(chapterBox(2));
  await chooseCompletePayment();
  // Part of the course paid at once: its own total, no single-payment discount.
  assert.match(bodyText(), /3.5 Classes.*AED 123/);
  assert.doesNotMatch(bodyText(), /AED 116|Single-payment saving/);
  await click(button('Create quote…'));
  current = bridgeOnSale({ revision: 2, prefix: 'r2' });
  await click(button('Issue quote', topDialog()));
  assert.equal(topDialog(), undefined);
  assert.equal(button('Create quote…').disabled, true);
  assert.deepEqual(quotePosts()[0].data.chapter_ids, ['day-2', 'day-4']);
  await click(button('Try again'));
  await click(radio('Selected Chapters'));
  await chooseCompletePayment();
  assert.equal(chapterBox(2).checked, false);
  await click(button('Select all'));
  await chooseCompletePayment();
  assert.match(bodyText(), /All chapters selected · Full course/);
  await click(button('Create quote…'));
  assert.match(clean(topDialog().textContent), /full course/);
  await click(button('Issue quote', topDialog()));
  assert.equal(quotePosts()[1].data.revision, 2);
  assert.deepEqual(quotePosts()[1].data.chapter_ids, daysOf('r2').map((day) => day.id));
});

test('Common catalogue cannot create a quote; student selection requires permissions and pricing', async () => {
  studentApi();
  await open(`/plans/${PLAN_ID}`, QUOTER);
  assert.equal(button('Create quote…'), undefined);
  assert.ok(link('My Enquiries'));
  await mounted.pop().unmount();
  await open(enquiryPath, BDE);
  assert.equal(button('Plan Choosing'), undefined);
  assert.equal(calls('GET', PLAN_STATE).length, 0);
  await mounted.pop().unmount();
  studentApi({ [`GET ${onSale(PLAN_ID)}`]: { ...EVERY_WAY_ON_SALE, pricing: null, packages: null } });
  await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await chooseCompletePayment();
  await click(radio('Regular Only'));
  await chooseCompletePayment();
  assert.equal(button('Create quote…').disabled, true);
  assert.match(bodyText(), /Pricing is not set up yet/);
});

test('Saved student quote: replacement preserves history and sends the expected current quote', async () => {
  const old = quoteOf({ is_current: true, selection_status: 'CURRENT' });
  const updated = quoteOf({ id: 'replacement-id', reference: 'Q-000009', is_current: true, supersedes: old.id, plan_type: 'REVISION' });
  studentApi({ [`GET ${PLAN_STATE}`]: { ...emptyPlan, latest_quote: old.id, current: old, history: [rowOf(old)] }, [`POST ${QUOTES}`]: updated });
  await open(enquiryPath, QUOTER);
  assert.match(bodyText(), /Current selected plan/);
  await click(button('Edit / change plan'));
  assert.equal(radio('Regular + Revision').checked, true);
  await click(radio('Revision Only'));
  await chooseCompletePayment();
  await click(button('Create quote…'));
  assert.match(clean(topDialog().textContent), /previous quote remains in history/);
  await click(button('Issue quote', topDialog()));
  assert.equal(quotePosts()[0].data.replaces, old.id);
  assert.equal(quotePosts()[0].data.plan_type, 'REVISION');
  assert.match(bodyText(), /Q-000009.*Quote history.*Q-000009.*Current.*Q-000007.*Previous/);
});

test('Tab order and Sales & Payment are preserved; locked plans can be viewed and downloaded but cannot change', async () => {
  const old = quoteOf({ is_current: true });
  studentApi({ [`GET ${PLAN_STATE}`]: { ...emptyPlan, locked: true, current: old, latest_quote: old.id, history: [rowOf(old)] },
    [`GET ${quoteAt('pdf/')}`]: () => Promise.resolve({ data: new Blob(['%PDF-']), headers: {} }) });
  const user = { ...QUOTER, permissions: [...QUOTER.permissions, 'accounts.view_own_lead_communications'] };
  await open(enquiryPath, user);
  const tabs = [...document.querySelectorAll('[role="tab"]')].map((el) => clean(el.textContent));
  assert.equal(tabs.indexOf('Plan Choosing'), tabs.indexOf('Follow-ups') + 1);
  assert.equal(tabs.indexOf('Sales & Payment'), tabs.indexOf('Plan Choosing') + 1);
  assert.equal(button('Edit / change plan').disabled, true);
  assert.match(bodyText(), /locked against plan changes/);
  await click(button('Download quote PDF'));
  assert.equal(saved.at(-1).name, 'Q-000007.pdf');
  await fire(button('Sales & Payment'), new window.MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0 }));
  assert.match(bodyText(), /do not have access to initial sales and payments/);
});

test('Catalogue sharing never sends an authenticated or localhost link; preview and download still work', async () => {
  studentApi({ [`GET ${onSale(PLAN_ID, 'pdf/')}`]: () => Promise.resolve({ data: new Blob(['%PDF-']), headers: { 'content-disposition': 'attachment; filename="syllabus.pdf"' } }) });
  await open('/plans', BDE);
  const whatsapp = document.querySelector('a[aria-label="Share Grade 6 CBSE through WhatsApp"]');
  const message = new URL(whatsapp.href).searchParams.get('text');
  assert.match(message, /Grade 6 CBSE.*Eduport Plus/);
  assert.doesNotMatch(message, /https?:|localhost|blob:|\/api\//);
  assert.equal(whatsapp.getAttribute('target'), '_blank');
  assert.match(whatsapp.getAttribute('rel'), /noopener/);
  await click(button('Preview syllabus PDF'));
  assert.ok(document.querySelector('iframe[src^="blob:"]'));
  await fire(topDialog(), new window.KeyboardEvent('keydown', { key: 'Escape', bubbles: true }));
  await click(button('Download syllabus PDF'));
  assert.equal(saved.at(-1).name, 'syllabus.pdf');
});

test('Changing syllabus resets selections and shows only its enabled plans', async () => {
  studentApi({ [`GET ${onSale(PLAN_ID)}`]: { ...EVERY_WAY_ON_SALE, plan_types: ['REVISION'] } });
  await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await chooseCompletePayment();
  assert.equal(radio('Regular Only'), undefined);
  assert.ok(radio('Revision Only'));
  await click(button('Change syllabus'));
  await selectSyllabus('Grade 7 CBSE');
  await chooseCompletePayment();
  assert.equal(radio('Revision Only'), undefined);
  await click(radio('Selected Chapters'));
  await chooseCompletePayment();
  assert.ok(chapterBox(2).getAttribute('aria-label').includes(DAYS[1][0]));
  assert.equal(chapterBox(2).checked, false);
});

test("My Quotes: a BDE's own quotes, searched and filtered in the API -- no BDE column or filter; empty, failing and refused each say so", async () => {
  serve({ [`GET ${QUOTES}`]: list([rowOf(quoteOf()), rowOf(BRIDGE_QUOTE)]) });
  const page = await open('/quotes', QUOTER);
  assert.match(bodyText(), /My Quotes\s*The quotes you have issued/);
  assert.deepEqual(calls('GET', QUOTES)[0].params, { page: 1, page_size: 25 });
  assert.deepEqual(headers(), ['Quote', 'Date', 'Plan', 'Enquiry', 'Payable at once', 'Status', 'Open']);
  const cells = (row) => [...row.querySelectorAll('td')].map((td) => clean(td.textContent));
  assert.deepEqual(cells(rows()[0]).slice(0, 6), ['Q-000007', 'Nov 9, 2026', 'Grade 6 CBSERegular + Revision', 'Riya Nair (parent of Arjun)', 'AED 1,929', 'Issued']);
  assert.deepEqual(cells(rows()[1]).slice(0, 6), ['Q-000008', 'Nov 9, 2026', 'Grade 7 CBSEBridge Course · Selected Chapters', '—', 'AED 116', 'Cancelled']);
  assert.equal(document.querySelector('[aria-label="Filter by BDE"]'), null);
  assert.equal(calls('GET', LEAD_BDES).length, 0);
  assert.ok(link('New quote'));
  await choose('Filter by status', 'Cancelled');
  assert.equal(calls('GET', QUOTES).at(-1).params.status, 'CANCELLED');
  await search('Search quotes', 'Q-7');
  assert.deepEqual(calls('GET', QUOTES).at(-1).params, { page: 1, page_size: 25, q: 'Q-7', status: 'CANCELLED' });
  // A BDE cannot widen the list from the URL: created_by is a manager's filter only.
  await page.go('/quotes?created_by=bde-3');
  assert.equal(calls('GET', QUOTES).at(-1).params.created_by, undefined);
  await click(link('Q-000007'));
  assert.equal(page.location().pathname, `/quotes/${QUOTE_ID}`);
  await mounted.pop().unmount();

  serve({ [`GET ${QUOTES}`]: list([]) });
  await open('/quotes', QUOTER);
  assert.match(bodyText(), /No quotes yet\s*Open a student’s enquiry/);
  assert.ok(link('My Enquiries'));
  await mounted.pop().unmount();
  await open('/quotes?status=ISSUED', QUOTER);
  assert.match(bodyText(), /No quotes match these filters/);
  await mounted.pop().unmount();

  let answers = 0;
  serve({ [`GET ${QUOTES}`]: () => (answers++ ? ok(list([rowOf(quoteOf())])) : fail(500, { message: 'Server error.' })) });
  await open('/quotes', QUOTER);
  assert.match(bodyText(), /Server error\./);
  await click(button('Try again'));
  assert.match(bodyText(), /Q-000007/);
  await mounted.pop().unmount();

  serve({ [`GET ${QUOTES}`]: () => fail(403, { detail: 'You do not have permission to perform this action.' }) });
  await open('/quotes', QUOTER);
  assert.match(bodyText(), /You don't have access to quotes\./);
});

test("Quotes (Admin): every BDE's quotes with who issued each, narrowed to one BDE; no BDE list, no filter", async () => {
  serve({
    [`GET ${QUOTES}`]: list([rowOf(quoteOf()), rowOf(BRIDGE_QUOTE)]),
    [`GET ${LEAD_BDES}`]: { results: [{ id: 'bde', full_name: 'Bala BDE', assignable: true }, { id: 'bde-3', full_name: 'Chitra BDE', assignable: false }] },
  });
  await open('/quotes', QUOTE_ADMIN);
  assert.match(bodyText(), /Quotes\s*Every quote the BDEs have issued/);
  assert.doesNotMatch(bodyText(), /My Quotes/);
  assert.equal(link('New quote'), undefined, "an administrator's Hub has no Plans & Pricing to quote from");
  assert.deepEqual(headers(), ['Quote', 'Date', 'Plan', 'Enquiry', 'BDE', 'Payable at once', 'Status', 'Open']);
  assert.match(clean(rows()[1].textContent), /Chitra BDE/);
  await choose('Filter by BDE', 'Chitra BDE (inactive)');
  assert.equal(calls('GET', QUOTES).at(-1).params.created_by, 'bde-3');
  await click(button('Clear all filters'));
  assert.equal(calls('GET', QUOTES).at(-1).params.created_by, undefined);
  await mounted.pop().unmount();

  serve({ [`GET ${QUOTES}`]: list([]), [`GET ${LEAD_BDES}`]: () => fail(403, { detail: 'No.' }) });
  await open('/quotes', QUOTE_ADMIN);
  assert.match(bodyText(), /No quotes yet\s*Quotes appear here as BDEs issue them from an enquiry’s Plan Choosing tab\./);
  assert.equal(document.querySelector('[aria-label="Filter by BDE"]'), null);
});

test('A quote: as issued -- packages, figures, chapters covered -- its PDF previewed and downloaded; a BDE cannot cancel it', async () => {
  serve({
    [`GET ${quoteAt()}`]: quoteOf(),
    [`GET ${quoteAt('pdf/')}`]: () => Promise.resolve({
      status: 200, data: new Blob(['%PDF']), headers: { 'content-disposition': 'attachment; filename="Q-000007-Grade-6-CBSE-New-Syllabus-Plan-and-Price.pdf"' },
    }),
  });
  await open(`/quotes/${QUOTE_ID}`, QUOTER);
  assert.match(bodyText(), /Quote Q-000007\s*Grade 6 CBSE · Regular \+ Revision/);
  assert.match(bodyText(), /QuoteIssued\s*Reference\s*Q-000007\s*Issued\s*Nov 9, 2026.*Issued by\s*Bala BDE\s*For enquiry\s*Riya Nair \(parent of Arjun\)/);
  assert.match(bodyText(), /Plan\s*Grade 6 CBSE\s*Grade 6 · CBSE · New Syllabus · Chapter-wise\s*Quoted as\s*Regular \+ Revision\s*Revision 1 · pricing version 3/);
  assert.match(bodyText(), /Fee per class\s*AED 35 \(standard AED 45\)/);
  assert.match(bodyText(), /Packages\s*Regular Course PackageAED 1,330.*Total fee\s*AED 1,995\s*Single-payment saving\s*AED 66\s*Payable at once\s*AED 1,929/);
  assert.match(bodyText(), /Chapters covered \(10\)/);
  assert.equal(link('Riya Nair (parent of Arjun)').getAttribute('href'), '/enquiries/lead-1');
  assert.equal(button('Cancel quote…'), undefined);
  await click(button('Preview PDF'));
  assert.deepEqual(calls('GET', quoteAt('pdf/'))[0].params, { disposition: 'inline' });
  await click(button('Download PDF'));
  assert.equal(calls('GET', quoteAt('pdf/'))[1].params, null);
  assert.equal(saved.at(-1).name, 'Q-000007-Grade-6-CBSE-New-Syllabus-Plan-and-Price.pdf');
  await mounted.pop().unmount();

  serve({ [`GET ${quoteAt()}`]: () => fail(404, { error: 'NOT_FOUND', message: 'No such quote.' }) });
  await open(`/quotes/${QUOTE_ID}`, QUOTER);
  assert.match(bodyText(), /Quote not found/);
  assert.ok(link('My Quotes'));
  await mounted.pop().unmount();

  serve({ [`GET ${quoteAt()}`]: () => fail(403, { detail: 'You do not have permission to perform this action.' }) });
  await open(`/quotes/${QUOTE_ID}`, QUOTER);
  assert.match(bodyText(), /You don't have access to quotes\./);
});

test('Cancelling a quote: administrators only, a reason required; cancelled, it stays so and its PDF still downloads', async () => {
  const cancelled = quoteOf({
    status: 'CANCELLED', cancelled_at: '2026-11-10T06:30:00+00:00', cancelled_by: { id: 'admin', name: 'Asha Admin' },
    cancel_reason: 'Parent chose another plan.',
  });
  serve({
    [`GET ${quoteAt()}`]: quoteOf(),
    [`POST ${quoteAt('cancel/')}`]: cancelled,
    [`GET ${quoteAt('pdf/')}`]: () => ok(new Blob(['%PDF'])),
  });
  await open(`/quotes/${QUOTE_ID}`, QUOTE_ADMIN);
  // Every lead is the administrator's to open.
  assert.equal(link('Riya Nair (parent of Arjun)').getAttribute('href'), '/leads/lead-1');
  await click(button('Cancel quote…'));
  const dialog = topDialog();
  assert.match(clean(dialog.textContent), /Cancel quote Q-000007.*marked CANCELLED on every page.*Why is it cancelled\?/);
  assert.equal(button('Cancel quote', dialog).disabled, true, 'a reason is required');
  const reason = dialog.querySelector('textarea');
  assert.equal(reason.maxLength, 255);
  await typeText(reason, '   ');
  assert.equal(button('Cancel quote', dialog).disabled, true, 'spaces are no reason');
  await typeText(reason, '  Parent chose another plan. ');
  assert.equal(calls('POST', quoteAt('cancel/')).length, 0);
  await click(button('Cancel quote', dialog));
  assert.deepEqual(calls('POST', quoteAt('cancel/'))[0].data, { reason: 'Parent chose another plan.' });
  assert.equal(topDialog(), undefined);
  assert.match(bodyText(), /Quote Q-000007 is cancelled\./);
  assert.match(bodyText(), /Cancelled on Nov 10, 2026.* by Asha Admin\. It is no longer valid\.\s*Reason: Parent chose another plan\./);
  assert.match(bodyText(), /QuoteCancelled/);
  // Its figures as issued, and no way back.
  assert.match(bodyText(), /Payable at once\s*AED 1,929/);
  assert.equal(button('Cancel quote…'), undefined);
  await click(button('Download PDF'));
  assert.equal(calls('GET', quoteAt('pdf/')).length, 1);
  assert.equal(saved.at(-1).name, 'Q-000007.pdf');
  await mounted.pop().unmount();

  // Cancelled meanwhile by someone else: the dialog says so and the page shows the quote as it is now.
  let reads = 0;
  serve({
    [`GET ${quoteAt()}`]: () => ok(reads++ ? cancelled : quoteOf()),
    [`POST ${quoteAt('cancel/')}`]: () => fail(409, { error: 'ALREADY_CANCELLED', message: 'This quote is already cancelled.' }),
  });
  await open(`/quotes/${QUOTE_ID}`, QUOTE_ADMIN);
  await click(button('Cancel quote…'));
  await typeText(topDialog().querySelector('textarea'), 'Duplicate.');
  await click(button('Cancel quote', topDialog()));
  assert.equal(reads, 2);
  assert.match(bodyText(), /Cancelled on Nov 10, 2026/);
  assert.equal(button('Cancel quote…'), undefined);
});

test('Access: Quotes open for whoever issues or manages quotes, whatever the role; the sidebar names them My Quotes and Quotes', () => {
  assert.equal(canOpenPage(QUOTER, '/quotes'), true);
  assert.equal(canOpenPage(BDE, '/quotes'), false);
  assert.equal(canOpenPage(QUOTE_ADMIN, '/quotes'), true);
  assert.equal(canOpenPage({ ...ADMIN, permissions: [...ADMIN.permissions, 'accounts.manage_sales_quotes'] }, '/quotes'), true);
  assert.equal(canOpenPage(ADMIN, '/quotes'), false);
  assert.equal(canOpenPage(MENTOR, '/quotes'), false);
  assert.equal(canOpenPage({ ...ROOT_MENTOR, permissions: [...ROOT_MENTOR.permissions, 'accounts.manage_sales_quotes'] }, '/quotes'), true);
  const titles = (user) => harness.workspaceFor(user).sections.flatMap((section) => section.items.map((item) => item.title));
  const bde = titles(QUOTER);
  assert.deepEqual(bde.slice(bde.indexOf('Plans & Pricing'), bde.indexOf('Plans & Pricing') + 2), ['Plans & Pricing', 'My Quotes']);
  assert.equal(titles(BDE).includes('My Quotes'), false);
  // Global Pricing has no item of its own: it opens from Syllabus & Plans.
  const admin = titles({ ...QUOTE_ADMIN, permissions: [...QUOTE_ADMIN.permissions, 'accounts.manage_sales_pricing', 'accounts.manage_sales_syllabi'] });
  assert.deepEqual(admin.slice(admin.indexOf('Syllabus & Plans'), admin.indexOf('Syllabus & Plans') + 2), ['Syllabus & Plans', 'Quotes']);
  assert.equal(admin.includes('Global Pricing'), false);
  assert.equal(titles(ADMIN).includes('Quotes'), false);
});

test('Reviewed pricing changed: reload is required and the new price must be reviewed before issuing', async () => {
  let current = EVERY_WAY_ON_SALE;
  studentApi({
    [`GET ${onSale(PLAN_ID)}`]: () => ok(current),
    [`POST ${QUOTES}`]: () => fail(409, { error: 'PRICING_CHANGED', message: 'Pricing changed meanwhile. Reload the syllabus and review the new amount.' }),
  });
  await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await chooseCompletePayment();
  await click(radio('Regular Only'));
  await chooseCompletePayment();
  await click(button('Create quote…'));
  current = { ...EVERY_WAY_ON_SALE, pricing: { ...ON_SALE_PRICING, version: 4, offer_fee: '40' } };
  await click(button('Issue quote', topDialog()));
  assert.match(bodyText(), /Pricing changed meanwhile/);
  assert.equal(button('Create quote…').disabled, true);
  await click(button('Try again'));
  await click(radio('Regular Only'));
  await chooseCompletePayment();
  assert.match(bodyText(), /38 Classes × AED 40/);
});

test('Concurrent plan replacement or payment lock refreshes the saved plan before any further edit', async () => {
  for (const code of ['PLAN_CHANGED', 'PLAN_LOCKED']) {
    let current = emptyPlan;
    studentApi({
      [`GET ${PLAN_STATE}`]: () => ok(current),
      [`POST ${QUOTES}`]: () => fail(409, { error: code, message: 'Reload the enquiry.' }),
    });
    await open(enquiryPath, QUOTER);
    await selectSyllabus();
  await chooseCompletePayment();
    await click(radio('Regular Only'));
  await chooseCompletePayment();
    await click(button('Create quote…'));
    const quote = quoteOf({ is_current: true });
    current = { ...emptyPlan, current: quote, latest_quote: quote.id, history: [rowOf(quote)], locked: code === 'PLAN_LOCKED' };
    await click(button('Issue quote', topDialog()));
    assert.match(bodyText(), /Current selected plan/);
    assert.equal(Boolean(button('Edit / change plan').disabled), code === 'PLAN_LOCKED');
    assert.equal(button('Create quote…'), undefined);
    await mounted.pop().unmount();
  }
});

test('Supported device shares the PDF file and message, retaining it for a fresh tap if browser activation expires', async () => {
  let shared;
  let attempts = 0;
  navigator.canShare = () => true;
  navigator.share = async (payload) => {
    if (!attempts++) throw Object.assign(new Error('Fresh tap needed'), { name: 'NotAllowedError' });
    shared = payload;
  };
  try {
    studentApi({ [`GET ${onSale(PLAN_ID, 'pdf/')}`]: () => Promise.resolve({ data: new Blob(['%PDF-']), headers: { 'content-disposition': 'attachment; filename="course.pdf"' } }) });
    await open('/plans', BDE);
    await click(button('Share PDF for Grade 6 CBSE'));
    assert.match(bodyText(), /The PDF is ready. Tap Share PDF again/);
    await click(button('Share PDF for Grade 6 CBSE'));
    assert.equal(shared.files[0].name, 'course.pdf');
    assert.equal(shared.files[0].type, 'application/pdf');
    assert.match(shared.text, /Grade 6 CBSE.*Eduport Plus/);
    assert.equal(shared.url, undefined);
    assert.equal(calls('GET', onSale(PLAN_ID, 'pdf/')).length, 1);
  } finally {
    delete navigator.share;
    delete navigator.canShare;
  }
});

test('Small screens use syllabus and chapter cards throughout the student selection', async () => {
  const width = window.innerWidth;
  window.innerWidth = 390;
  try {
    studentApi();
    await open(enquiryPath, QUOTER);
    assert.ok(document.querySelector('ul[aria-label="Plans on sale"]'));
    await selectSyllabus('Grade 7 CBSE');
  await chooseCompletePayment();
    await click(radio('Selected Chapters'));
  await chooseCompletePayment();
    assert.ok(document.querySelector('ul[aria-label="Chapters of the Bridge Course"]'));
    await click(chapterBox(2));
  await chooseCompletePayment();
    assert.match(bodyText(), /1.5 Classes.*AED 53/);
    assert.equal(button('Create quote…').disabled, false);
  } finally {
    window.innerWidth = width;
  }
});

test('A stale syllabus PDF blocks a student quote until the revision is reloaded', async () => {
  studentApi({ [`GET ${onSale(PLAN_ID, 'pdf/')}`]: () => fail(409, { error: 'REVISION_CHANGED', message: 'This syllabus was republished.', revision: 2 }) });
  await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await chooseCompletePayment();
  await click(radio('Regular Only'));
  await chooseCompletePayment();
  await click(button('Preview syllabus PDF'));
  assert.deepEqual(calls('GET', onSale(PLAN_ID, 'pdf/'))[0].params, { disposition: 'inline', revision: 1 });
  assert.equal(button('Create quote…').disabled, true);
  assert.ok(button('Try again'));
});

test('Collection intention is mandatory; complete, partial and Autopay quotes price and hand off their fixed intention', async () => {
  for (const [mode, label, payable] of [['FULL', 'Single / Complete Payment', '2627'], ['PARTIAL', 'Partial Payment', '2765'], ['AUTOPAY', 'Autopay', '2765']]) {
    let issued;
    const source = bridgeOnSale();
    const detail = { ...source, pricing: { ...source.pricing, offer_fee: '276.5' } };
    studentApi({
      [`GET ${onSale(BRIDGE_ID)}`]: detail,
      [`POST ${QUOTES}`]: ({ data }) => {
        assert.equal(data.collection_mode, mode);
        assert.equal('payable_amount' in data, false);
        assert.equal('collection_amount' in data, false);
        issued = quoteOf({ collection_mode: mode, collection_intention_confirmed: true, plan_type: 'BRIDGE_COURSE',
          syllabus: BRIDGE_QUOTE.syllabus, classes: '10', total_fee: '2765', payable_amount: payable, collection_amount: payable,
          single_payment_saving: mode === 'FULL' ? '138' : '0' });
        return ok(issued);
      },
      // No sale before the quote (a New Sale starts on an issued quote); started once it is issued.
      [`GET ${SALE_URL}`]: () => ok(issued ? saleState({ quote: issued, sale: startedSale(), autopay_configured: false }) : saleState({ quote: null, totals: NO_PLAN_TOTALS })),
      [`GET ${SALE_URL}amount/`]: ({ params }) => {
        assert.equal(params.collection_mode, mode);
        return ok({ amount: payable, classes: '10', currency: 'AED' });
      },
    });
    const page = await open(enquiryPath, PAYMENT_BDE);
    await selectSyllabus('Grade 7 CBSE');
    await click(radio('Full Bridge Course'));
    assert.equal(intentions().length, 0, 'the sale type comes first');
    assert.equal(button('Create quote…'), undefined);
    await click(radio('New Sale'));
    const choices = [...document.querySelectorAll('input[name="quote-collection-intention"]')];
    assert.equal(choices.length, 3);
    assert.equal(choices.some((choice) => choice.checked), false, 'no collection intention is inferred from the course plan');
    assert.equal(button('Create quote…').disabled, true);
    assert.match(bodyText(), /Package before collection choiceAED 2,765/);
    await click(document.querySelector(`input[name="quote-collection-intention"][value="${mode}"]`));
    assert.equal(button('Create quote…').disabled, false);
    assert.ok(bodyText().includes(label));
    await click(button('Create quote…'));
    assert.match(clean(topDialog().textContent), new RegExp(`AED ${mode === 'FULL' ? '2,627' : '2,765'}`));
    await click(button('Issue quote', topDialog()));
    await page.go(paymentPath); await settle();
    assert.match(bodyText(), /Collection intention from quote/);
    assert.ok(bodyText().includes(label));
    assert.equal(document.getElementById('collection-mode'), null);
    assert.equal(calls('POST', `/api/sales/enquiries/${RIYA.id}/installment-quote/`).length, 0);
    if (mode === 'AUTOPAY') assert.ok(input('autopay-initial-classes'));
    else { await waitForAmount(); assert.equal(input('paid-classes').readOnly, mode === 'FULL'); }
    await mounted.pop().unmount();
  }
});

test('Switching quote intention preserves chosen chapters and Revision class mode', async () => {
  studentApi();
  await open(enquiryPath, QUOTER);
  await selectSyllabus();
  await click(radio('Chapter Plan'));
  await click(chapterBox(1));
  await click(classModeRadio('REVISION'));
  for (const mode of ['FULL', 'PARTIAL', 'AUTOPAY']) {
    await click(document.querySelector(`input[name="quote-collection-intention"][value="${mode}"]`));
    assert.equal(chapterBox(1).checked, true);
    assert.equal(classModeRadio('REVISION').checked, true);
    assert.ok(headers().includes('Revision classes'));
    assert.match(bodyText(), /2 Classes × AED 35/);
  }
});

test('Historical quotes without any purchase or collection block New Sale and never imply complete payment', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState({ quote: saleQuote({ collection_intention_confirmed: false, collection_mode: 'FULL' }), can_collect: false }) });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /Not recorded \(historical quote\)/);
  assert.match(bodyText(), /historical quote has no recorded collection intention/);
  assert.equal(button('Start New Sale').disabled, true);
  await fire(button('Start New Sale').closest('form'), new window.Event('submit', { bubbles: true, cancelable: true }));
  assert.equal(calls('POST', SALE_URL).length, 0);
  assert.equal(radio('Token Sale'), undefined, 'a Token Sale is chosen with its plan in Plan Choosing');
  assert.equal(calls('GET', `${SALE_URL}amount/`).length, 0);
  await click(button('Create replacement quote'));
  assert.match(clean(topDialog().textContent), /Current: Not recorded \(historical quote\)/);
  assert.equal(button('Issue replacement quote', topDialog()).disabled, true);
  await click(document.getElementById('replacement-collection-mode'));
  assert.equal(document.querySelectorAll('[role="option"]').length, 3);
});

test('Each explicit historical replacement intention enables New Sale while the original remains history', async () => {
  for (const [mode, label] of [['FULL', 'Single / Complete Payment'], ['PARTIAL', 'Partial Payment'], ['AUTOPAY', 'Autopay']]) {
    const old = saleQuote({ collection_intention_confirmed: false });
    let state = saleState({ quote: old, can_collect: false });
    const replacement = `/api/sales/enquiries/${RIYA.id}/installment-quote/`;
    studentApi({ [`GET ${SALE_URL}`]: () => ok(state),
      [`GET ${replacement}`]: ({ params }) => { assert.equal(params.collection_mode, mode); return ok({ quote_id: old.id, collection_mode: mode, collection_subtotal: '500', collection_discount: '0', collection_amount: '500', pricing_version: 3 }); },
      [`POST ${replacement}`]: ({ data }) => { assert.equal(data.collection_mode, mode); state = saleState({ quote: saleQuote({ id: 'new-' + mode, collection_mode: mode, collection_intention_confirmed: true, supersedes: old.id }) }); return ok(state.quote); },
      [`POST ${SALE_URL}`]: ({ data }) => { assertSaleStart(data, { kind: 'NEW' }); state = { ...state, sale: startedSale() }; return ok(state); },
      [`GET ${SALE_URL}amount/`]: { amount: '500', classes: '10', currency: 'AED' },
    });
    await open(paymentPath, PAYMENT_BDE);
    await click(button('Create replacement quote'));
    await choose('replacement-collection-mode', label);
    await click(button('Issue replacement quote', topDialog()));
    assert.equal(old.collection_intention_confirmed, false);
    assert.equal(button('Start New Sale').disabled, false);
    const priorSales = calls('POST', SALE_URL).length;
    await click(button('Start New Sale'));
    assert.equal(calls('POST', SALE_URL).length, priorSales + 1);
    assert.ok(bodyText().includes(label));
    if (mode === 'AUTOPAY') assert.ok(input('autopay-initial-classes'));
    else await waitForAmount();
    await mounted.pop().unmount();
  }
});

test('An existing empty historical sale cannot collect or request a payment amount before replacement', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale(), quote: saleQuote({ collection_intention_confirmed: false }), can_collect: false }) });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /Replacement quote required.*historical quote has no recorded collection intention/);
  assert.equal(input('paid-classes'), null);
  assert.equal(button('Generate Stripe payment link'), undefined);
  assert.equal(calls('GET', `${SALE_URL}amount/`).length, 0);
  assert.ok(button('Create replacement quote'));
});

test('Historical purchases retain frozen collection controls without a forced replacement', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale(), quote: saleQuote({ collection_intention_confirmed: false }), purchase: { id: 'historical-purchase', collection_mode: 'PARTIAL' } }),
    [`GET ${SALE_URL}amount/`]: { amount: '300', classes: '6', currency: 'AED' } });
  await open(paymentPath, PAYMENT_BDE); await waitForAmount();
  assert.match(bodyText(), /Frozen collection terms/);
  assert.equal(button('Create replacement quote'), undefined);
  assert.equal(button('Change collection intention'), undefined);
  assert.ok(input('paid-classes'));
});

test('Historical paid token reservation keeps payment history and collects its whole balance without forced replacement', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState({ quote: saleQuote({ collection_intention_confirmed: false }),
      sale: startedSale({ kind: 'TOKEN', token_paid: '100', expected_start_date: '2027-01-10', reservation_reference: 'TOK-HISTORY' }),
      payments: [initialPayment({ purpose: 'TOKEN', amount: '100', classes: '0' })] }),
    [`GET ${SALE_URL}amount/`]: { amount: '400', classes: '10', currency: 'AED' } });
  await open(paymentPath, PAYMENT_BDE); await waitForAmount();
  assert.match(cardText('Token reservation – TOK-HISTORY'), /Token paymentAED 100 received.*Payment deadlinenot set \(expected class start 2027-01-10\)/);
  assert.equal(button('Create replacement quote'), undefined);
  assert.match(bodyText(), /Collect remaining balance.*covering all 10 classes.*Amount payable: AED 400/);
  assert.equal(input('paid-classes'), null, 'the balance is never split');
  assert.deepEqual(calls('GET', `${SALE_URL}amount/`).at(-1).params, { purpose: 'TUITION', collection_mode: 'PARTIAL', classes: '10' });
  assert.match(bodyText(), /Payment history/);
});

test('An existing Token Sale on an AUTOPAY quote stays blocked until its Token Sale replacement', async () => {
  let state = saleState({ quote: saleQuote({ collection_mode: 'AUTOPAY' }), sale: tokenSale({ original_quote_id: QUOTE_ID }), can_collect: false });
  const replacement = `/api/sales/enquiries/${RIYA.id}/installment-quote/`;
  studentApi({ [`GET ${SALE_URL}`]: () => ok(state),
    [`GET ${replacement}`]: ({ params }) => {
      assert.deepEqual(params, { quote_id: QUOTE_ID, collection_mode: 'TOKEN' });
      return ok({ quote_id: QUOTE_ID, collection_mode: 'TOKEN', collection_subtotal: '500', collection_discount: '0', collection_amount: '500', pricing_version: 3 });
    },
    [`POST ${replacement}`]: ({ data }) => {
      assert.deepEqual(data, { quote_id: QUOTE_ID, collection_mode: 'TOKEN' });
      state = saleState({ quote: saleQuote({ id: 'token-replacement', collection_mode: 'TOKEN', supersedes: QUOTE_ID }), sale: tokenSale({ original_quote_id: QUOTE_ID }) });
      return ok(state.quote);
    },
    [`GET ${SALE_URL}amount/`]: ({ params }) => { assert.deepEqual(params, { purpose: 'TOKEN', collection_mode: 'FULL', classes: '0' }); return ok({ amount: '100', classes: '0', currency: 'AED' }); },
  });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /A Token Sale cannot be collected against an Autopay quote/);
  assert.equal(button('Generate Stripe payment link'), undefined);
  await click(button('Create replacement quote'));
  await click(document.getElementById('replacement-collection-mode'));
  assert.deepEqual([...document.querySelectorAll('[role="option"]')].map((option) => clean(option.textContent)), ['Token Sale']);
  await click([...document.querySelectorAll('[role="option"]')][0]);
  assert.match(clean(topDialog().textContent), /Replacement package: AED 500/);
  await click(button('Issue replacement quote', topDialog()));
  await waitForAmount();
  assert.match(bodyText(), /Collect token · AED 100/);
  assert.equal(input('autopay-initial-classes'), null);
});

test('Existing invalid Token/AUTOPAY drafts cannot display collection or Autopay schedule controls', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale({ kind: 'TOKEN' }), quote: saleQuote({ collection_mode: 'AUTOPAY' }), can_collect: false }) });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /A Token Sale cannot be collected against an Autopay quote/);
  assert.equal(input('autopay-initial-classes'), null);
  assert.equal(button('Generate Stripe payment link'), undefined);
  assert.equal(calls('GET', `${SALE_URL}amount/`).length, 0);
});

// ------------------------------------------------------------------ Token Sale with and without a tuition plan
// A Token Sale before any tuition quote, as the API answers it (backend sales.payments sale_data): no quote, no package amount.
const NO_PLAN_TOTALS = { purchased_classes: '0', paid_classes: '0', unpaid_classes: '0', used_classes: '0', available_quota: '0',
  class_quota: null, classes_not_credited: '0', package_amount: null, paid_amount: '0', remaining_amount: null, refunded_amount: '0',
  net_collected: '0', outstanding_amount: null, fully_paid: false };
const unquotedToken = (extra = {}) => saleState({ quote: null, totals: NO_PLAN_TOTALS, ...extra });
const tokenSale = (extra = {}) => startedSale({ kind: 'TOKEN', reservation_reference: 'TOK000009', expected_start_date: '2027-01-10',
  token_status: 'AWAITING_PAYMENT', original_quote_id: null, ...extra });
const paidToken = (extra = {}) => tokenSale({ token_paid: '100', token_status: 'UPCOMING', ...extra });
const tokenPayment = (extra = {}) => initialPayment({ id: 'token-payment', purpose: 'TOKEN', collection_mode: 'FULL', amount: '100', classes: '0', ...extra });
const intentions = () => [...document.querySelectorAll('input[name="quote-collection-intention"]')];
const TUITION_ROWS = ['Purchased classes', 'Unpaid classes', 'Available quota', 'Amount received', 'Outstanding balance'];
/** The text of the card titled `title` (a WorkspaceCard). */
const cardText = (title) => clean([...document.querySelectorAll('[data-slot="card"]')].find((card) => clean(card.querySelector('h2')?.textContent) === title)?.textContent);
// A start date the form accepts whenever the suite runs (its minimum is today, in IST).
const FUTURE_START = new Date(Date.now() + 60 * 86400000).toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
// A payment deadline the form accepts whenever the suite runs, before that start.
const FUTURE_DEADLINE = new Date(Date.now() + 45 * 86400000).toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
// A Token Sale chosen with its plan (backend sales.token_sales), and the sale types Plan Choosing offers.
const TOKEN_URL = `/api/sales/enquiries/${RIYA.id}/token-sale/`;
const tokenPosts = () => calls('POST', TOKEN_URL);
const saleTypes = () => [...document.querySelectorAll('input[name="quote-sale-type"]')];
// The full Bridge Course quoted as a Token Sale: 350, never the single-payment 333.
const tokenQuote = (extra = {}) => quoteOf({ id: 'token-quote', reference: 'Q-000011', collection_mode: 'TOKEN', plan_type: 'BRIDGE_COURSE',
  full_course: true, syllabus: BRIDGE_QUOTE.syllabus, classes: '10', total_fee: '350', payable_amount: '350', collection_amount: '350',
  single_payment_saving: '0', ...extra });
// Its totals once the AED 100 token is received (backend sales.payments sale_data): the token credited once, 250 to pay.
const CREDITED = { purchased_classes: '10', paid_classes: '0', unpaid_classes: '10', used_classes: '0', available_quota: '0', class_quota: null,
  classes_not_credited: '0', package_amount: '350', paid_amount: '100', remaining_amount: '250', refunded_amount: '0', net_collected: '100',
  outstanding_amount: '250', fully_paid: false };

test('A token reservation’s follow-up reads as it stands: unpaid, paid with its balance and deadline, a legacy start date, and admin review', () => {
  const task = (reservation) => harness.followUpTask({ type: 'TOKEN_TUITION', reservation });
  const base = { reference: 'TOK000009', expected_start_date: '2027-01-10', balance_due_date: '2027-01-05', token_status: 'AWAITING_PAYMENT',
    token_paid: false, payment_status: null, remaining_amount: '350', admin_review: false };
  // Before the token, the API's remaining amount is the whole package: the balance is what follows the AED 100.
  assert.equal(task(base), 'TOK000009 · Token not paid yet: collect AED 100 first, then the AED 250 balance by 2027-01-05.');
  assert.equal(task({ ...base, token_paid: true, payment_status: 'SUCCEEDED', remaining_amount: '250' }), 'TOK000009 · Token paid. AED 250 balance due by 2027-01-05.');
  assert.equal(task({ ...base, token_paid: true, balance_due_date: null, remaining_amount: null }), 'TOK000009 · Token paid. Choose the tuition plan in Plan Choosing.');
  assert.equal(task({ ...base, remaining_amount: null }), 'TOK000009 · Token not paid yet: collect AED 100 first, then choose the tuition plan in Plan Choosing.');
  assert.equal(task({ ...base, balance_due_date: null }), 'TOK000009 · Token not paid yet: collect AED 100 first, then the AED 250 balance before the expected start 2027-01-10.');
  assert.equal(task({ ...base, admin_review: true, admin_review_reason: 'REASSIGNED' }),
    'Admin review needed: this enquiry was reassigned. TOK000009 · Token not paid yet: collect AED 100 first, then the AED 250 balance by 2027-01-05.');
  assert.equal(task({ ...base, token_paid: true, remaining_amount: '250', admin_review: true, admin_review_reason: 'PLAN_OWNER' }),
    'Admin review needed: its tuition plan was issued by someone else. TOK000009 · Token paid. AED 250 balance due by 2027-01-05.');
  assert.equal(harness.followUpTask({ type: 'TOKEN_TUITION' }), 'Collect the remaining tuition balance by the payment deadline.');
});

test('An existing reservation without a plan shows it without tuition totals and collects exactly AED 100', async () => {
  studentApi({ [`GET ${SALE_URL}`]: unquotedToken({ sale: tokenSale() }),
    [`GET ${SALE_URL}amount/`]: ({ params }) => { assert.deepEqual(params, { purpose: 'TOKEN', collection_mode: 'FULL', classes: '0' }); return ok({ amount: '100', classes: '0', currency: 'AED' }); } });
  await open(paymentPath, PAYMENT_BDE);
  await waitForAmount();
  assert.match(bodyText(), /No tuition plan yet\. Choose it in Plan Choosing: it is quoted as a Token Sale, and the AED 100 token is credited against it\./);
  assert.match(cardText('Token reservation – TOK000009'), /Token paymentAwaiting token payment.*Payment deadlinenot set \(expected class start 2027-01-10\).*Expected class start2027-01-10/);
  for (const row of ['Selected tuition package', 'Remaining amount', ...TUITION_ROWS]) assert.equal(bodyText().includes(row), false, `no tuition figure "${row}" before a plan`);
  assert.match(bodyText(), /Collect token · AED 100.*Amount payable: AED 100 · No classes allocated/);
  assert.equal(button('Change collection intention'), undefined, 'no quote, so no intention to replace');
  assert.equal(input('paid-classes'), null);
  assert.equal(input('autopay-initial-classes'), null);
  assert.equal(link('Choose tuition plan'), undefined);
  assert.equal(button('Start New Sale'), undefined);
  assert.doesNotMatch(bodyText(), /Enrollment complete/);
});

test('Unquoted token with a pending Stripe link waits for payment and offers no tuition', async () => {
  // A pending Stripe payment has its link once Stripe answered (backend sales.checkout bind); before that it has none.
  for (const [url, status] of [['https://checkout.stripe.com/c/pay/token', 'Stripe link sent'], [null, 'Stripe link pending']]) {
    globalThis.__salesApi.calls = [];
    studentApi({ [`GET ${SALE_URL}`]: unquotedToken({ sale: tokenSale(), payments: [tokenPayment({ status: 'PENDING', method: 'STRIPE', method_label: 'Stripe',
      payment_url: url, transaction_reference: '', proof_name: null, proof_url: null })] }) });
    await open(paymentPath, PAYMENT_BDE);
    await waitForAmount();
    assert.match(cardText('Token reservation – TOK000009'), new RegExp(`Token paymentAwaiting token payment · ${status}`));
    assert.match(bodyText(), /Awaiting payment.*AED 100Token reservation/);
    assert.match(bodyText(), url ? /Awaiting paymentPayment link is ready for the parent\.Pending/ : /Awaiting paymentThe Stripe payment link is being prepared\.Pending/);
    assert.ok(button('Copy payment link'));
    for (const row of TUITION_ROWS) assert.equal(bodyText().includes(row), false, `no tuition total "${row}" before a plan`);
    assert.equal(link('Choose tuition plan'), undefined);
    assert.equal(document.getElementById('initial-payment-form'), null, 'the pending link is the only collection');
    assert.equal(calls('GET', `${SALE_URL}amount/`).length, 0);
    await mounted.pop().unmount();
  }
});

test('A paid unquoted token asks for the tuition plan; Plan Choosing fixes the Token Sale and keeps its dates; the balance is then one payment, the token credited', async () => {
  let issued = null;
  studentApi({
    [`GET ${SALE_URL}`]: () => ok(issued ? saleState({ quote: issued, sale: paidToken(), payments: [tokenPayment()], totals: CREDITED })
      : unquotedToken({ sale: paidToken(), payments: [tokenPayment()], totals: { ...NO_PLAN_TOTALS, paid_amount: '100', net_collected: '100' } })),
    [`POST ${TOKEN_URL}`]: () => {
      issued = tokenQuote();
      return ok({ quote: issued, state: saleState({ quote: issued, sale: paidToken(), payments: [tokenPayment()], totals: CREDITED }) });
    },
    [`GET ${SALE_URL}amount/`]: ({ params }) => {
      assert.deepEqual(params, { purpose: 'TUITION', collection_mode: 'FULL', classes: '10' });
      return ok({ amount: '250', classes: '10', currency: 'AED', package_amount: '350', remaining_amount: '0', remaining_classes: '0' });
    },
  });
  const page = await open(paymentPath, PAYMENT_BDE);
  assert.match(cardText('Token reservation – TOK000009'), /Token paymentAED 100 received/);
  assert.match(bodyText(), /Choose the tuition plan.*The AED 100 token is received\. Choose the tuition plan next: it is quoted as a Token Sale, the AED 100 is credited against its package, and the remaining balance is collected here in one payment\..*does not enroll the student or add class quota/);
  for (const row of TUITION_ROWS) assert.equal(bodyText().includes(row), false, `no tuition total "${row}" before a plan`);
  assert.equal(document.getElementById('initial-payment-form'), null, 'nothing to collect before a plan');
  assert.doesNotMatch(bodyText(), /Collect initial tuition|Collect token|Collect remaining balance/);
  assert.match(bodyText(), /Payment history.*AED 100/);

  await click(link('Choose tuition plan'));
  assert.equal(new URLSearchParams(page.location().search).get('tab'), 'plan-choosing');
  assert.match(bodyText(), /Token reservation.*ReservationTOK000009.*Expected start2027-01-10.*Payment deadlinenot set \(expected class start 2027-01-10\).*Token \(AED 100\)Token received.*quoted as a Token Sale/);
  await selectSyllabus('Grade 7 CBSE');
  await click(radio('Full Bridge Course'));
  assert.equal(radio('Token Sale').checked, true);
  assert.equal(radio('New Sale').disabled, true);
  assert.equal(intentions().length, 0, 'a Token Sale is never quoted with an intention, AutoPay included');
  assert.equal(input('token-balance-due-date'), null, 'the reservation keeps its dates');
  await click(button('Choose this plan for the reservation…'));
  await click(button('Issue Token Sale quote', topDialog()));
  assert.deepEqual(tokenPosts().map((entry) => entry.data), [{ syllabus: BRIDGE_ID, revision: 1, plan_type: 'BRIDGE_COURSE', chapter_ids: [],
    replaces: null, pricing_version: 3 }]);
  assert.equal(quotePosts().length, 0);
  assert.match(bodyText(), /Quote Q-000011 is now the token reservation’s tuition plan\./);

  await page.go(paymentPath); await waitForAmount();
  assert.match(bodyText(), /Selected quote.*Token Sale/);
  assert.match(cardText('Token reservation – TOK000009'), /Selected tuition packageFull Bridge Course – Grade 7 CBSEAED 350.*Token already paid− AED 100.*Remaining amountAED 250/);
  assert.match(bodyText(), /Collect remaining balance.*covering all 10 classes.*Amount payable: AED 250/);
  assert.equal(input('paid-classes'), null);
  assert.equal(button('Change collection intention'), undefined);
  assert.equal(link('Choose tuition plan'), undefined);
  assert.doesNotMatch(bodyText(), /Enrollment complete/);
});

test('An existing Token Sale with an eligible quote shows its package, collects the token, then the whole balance less the token', async () => {
  const quoted = (extra = {}) => saleState({ sale: tokenSale({ original_quote_id: QUOTE_ID }), ...extra });
  let state = quoted();
  studentApi({
    [`GET ${SALE_URL}`]: () => ok(state),
    [`GET ${SALE_URL}amount/`]: ({ params }) => ok(params.purpose === 'TOKEN' ? { amount: '100', classes: '0', currency: 'AED' }
      : { amount: '400', classes: params.classes, currency: 'AED', package_amount: '500', remaining_amount: '0', remaining_classes: '0' }),
  });
  await open(paymentPath, PAYMENT_BDE);
  await waitForAmount();
  assert.match(bodyText(), /Selected quote.*Partial Payment/);
  assert.match(cardText('Token reservation – TOK000009'), /Token paymentAwaiting token payment.*Selected tuition packageChapter Plan · Revision classes – Grade 6 CBSEAED 500.*Token already paidNot yet.*Remaining amountAED 500/);
  assert.match(bodyText(), /Collect token · AED 100.*Amount payable: AED 100/);
  assert.doesNotMatch(bodyText(), /No tuition plan yet/);

  state = quoted({ sale: paidToken({ original_quote_id: QUOTE_ID }), payments: [tokenPayment()],
    totals: { ...saleState().totals, paid_amount: '100', remaining_amount: '400', outstanding_amount: '400' } });
  await click(button('Refresh')); await waitForAmount();
  assert.match(cardText('Token reservation – TOK000009'), /Token paymentAED 100 received.*Token already paid− AED 100.*Remaining amountAED 400/);
  assert.match(bodyText(), /Collect remaining balance.*covering all 10 classes.*Amount payable: AED 400/);
  assert.equal(button('Change collection intention'), undefined);
  assert.equal(input('paid-classes'), null);
  assert.equal(link('Choose tuition plan'), undefined);
  assert.deepEqual(calls('GET', `${SALE_URL}amount/`).at(-1).params, { purpose: 'TUITION', collection_mode: 'PARTIAL', classes: '10' });
});

test('Plan Choosing for an existing Token Sale fixes the sale type and re-issues its plan as a Token Sale quote, dates unchanged', async () => {
  for (const mode of ['AUTOPAY', 'FULL', 'TOKEN']) {
    const old = quoteOf({ collection_mode: mode, is_current: true });
    globalThis.__salesApi.calls = [];
    studentApi({ [`GET ${PLAN_STATE}`]: { ...emptyPlan, latest_quote: old.id, current: old, history: [rowOf(old)] },
      [`GET ${SALE_URL}`]: saleState({ quote: old, sale: tokenSale({ original_quote_id: old.id, balance_due_date: '2027-01-05' }) }),
      [`POST ${TOKEN_URL}`]: () => {
        const quote = quoteOf({ id: 'replacement-id', reference: 'Q-000009', collection_mode: 'TOKEN', supersedes: old.id });
        return ok({ quote, state: saleState({ quote, sale: tokenSale({ original_quote_id: old.id, balance_due_date: '2027-01-05' }) }) });
      } });
    await open(enquiryPath, PAYMENT_BDE);
    assert.match(bodyText(), /Token reservation.*TOK000009.*Payment deadline2027-01-05.*Current selected plan/);
    await click(button('Edit / change plan'));
    assert.equal(radio('Regular + Revision').checked, true);
    assert.equal(radio('Token Sale').checked, true);
    assert.equal(radio('New Sale').disabled, true);
    assert.match(bodyText(), /This enquiry’s token reservation exists: the sale type is fixed\./);
    assert.equal(intentions().length, 0, `a ${mode} quote restores no intention`);
    assert.equal(input('token-balance-due-date'), null, 'the reservation keeps its dates');
    assert.match(bodyText(), /Reservation TOK000009 · Expected class start 2027-01-10 · Payment deadline 2027-01-05/);
    await click(button('Choose this plan for the reservation…'));
    await click(button('Issue Token Sale quote', topDialog()));
    const posted = tokenPosts().at(-1).data;
    assert.deepEqual([posted.plan_type, posted.replaces, 'expected_start_date' in posted, 'balance_due_date' in posted, 'family' in posted],
      ['REGULAR_REVISION', old.id, false, false, false]);
    assert.equal(quotePosts().length, 0);
    await mounted.pop().unmount();
  }
});

test('Plan Choosing reopens a saved New Sale quote as a New Sale with its intention, for a BDE who also starts sales', async () => {
  const saved = quoteOf({ collection_mode: 'FULL', is_current: true });
  studentApi({ [`GET ${PLAN_STATE}`]: { ...emptyPlan, latest_quote: saved.id, current: saved, history: [rowOf(saved)] },
    [`GET ${SALE_URL}`]: saleState({ quote: saved }) });
  await open(enquiryPath, PAYMENT_BDE);
  await click(button('Edit / change plan'));
  assert.equal(radio('Regular + Revision').checked, true);
  assert.equal(radio('New Sale').checked, true);
  assert.equal(radio('Token Sale').disabled, false, 'no sale yet: Token Sale can still be chosen');
  assert.equal(intentions().find((choice) => choice.checked)?.value, 'FULL');
  assert.equal(button('Create quote…').disabled, false);
  await click(radio('Token Sale'));
  assert.equal(intentions().length, 0);
  assert.match(bodyText(), /Token Sale – Payment details/);
});

// Families sharing this parent's phone (backend student_accounts.family_candidates), as the sale read or a refusal lists them.
const SIBLING_FAMILY = [{ guardian_id: 'guardian-9', full_name: 'Riya Nair', matched_on: ['phone'],
  children: [{ account_id: 'account-9', reference: 'SA-000099', student_name: 'Meera', student_code: 'EDP00099' }] }];
async function reserveFullBridge() {
  await open(enquiryPath, PAYMENT_BDE);
  await selectSyllabus('Grade 7 CBSE');
  await click(radio('Full Bridge Course'));
  await click(radio('Token Sale'));
  await typeInto(input('token-balance-due-date'), FUTURE_DEADLINE);
  await typeInto(input('token-start-date'), FUTURE_START);
  await click(button('Create token reservation…'));
}

test('Token Sale asks about the family only when the parent’s contact already belongs to one, and sends the choice', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState({ quote: null, totals: NO_PLAN_TOTALS, family_candidates: SIBLING_FAMILY }),
    [`POST ${TOKEN_URL}`]: () => ok({ quote: tokenQuote(), state: saleState({ quote: tokenQuote(), sale: tokenSale({ balance_due_date: FUTURE_DEADLINE }) }) }) });
  await reserveFullBridge();
  assert.match(clean(topDialog().textContent), /This parent’s phone already belongs to a family:.*Sibling in Riya Nair’s family.*Meera \(SA-000099 · EDP00099\).*A different family/);
  assert.equal(topDialog().querySelectorAll('input[type="text"], input[type="email"], select').length, 0, 'the family only: no parent details');
  assert.equal(button('Create token reservation', topDialog()).disabled, true, 'a different child is confirmed first');
  await click(topDialog().querySelector('input[name="family-choice"]'));
  await click(checkbox('I confirmed this is a different child'));
  assert.equal(button('Create token reservation', topDialog()).disabled, false);
  await click(button('Create token reservation', topDialog()));
  const posted = tokenPosts().at(-1).data;
  assert.deepEqual([posted.family, posted.confirm_distinct_child], [{ mode: 'EXISTING_FAMILY', guardian_id: 'guardian-9' }, true]);
});

test('A family found only when reserving is confirmed in the dialog itself, and the reservation retried', async () => {
  studentApi({ [`GET ${SALE_URL}`]: saleState({ quote: null, totals: NO_PLAN_TOTALS }),
    [`POST ${TOKEN_URL}`]: ({ data }) => (data.confirm_distinct_child
      ? ok({ quote: tokenQuote(), state: saleState({ quote: tokenQuote(), sale: tokenSale({ balance_due_date: FUTURE_DEADLINE }) }) })
      : fail(409, { error: 'FAMILY_CONFIRMATION_REQUIRED', message: 'This parent phone or email already belongs to a family. Confirm this is a different child and choose the family before starting the sale.', candidates: SIBLING_FAMILY })) });
  await reserveFullBridge();
  assert.equal(topDialog().querySelector('input[name="family-choice"]'), null, 'no family known when the sale was read');
  await click(button('Create token reservation', topDialog()));
  assert.equal(tokenPosts().length, 1);
  assert.equal('family' in tokenPosts()[0].data, false);
  assert.match(clean(topDialog().textContent), /already belongs to a family.*Sibling in Riya Nair’s family/);
  assert.equal(button('Create token reservation', topDialog()).disabled, true);
  await click(checkbox('I confirmed this is a different child'));
  await click(button('Create token reservation', topDialog()));
  assert.deepEqual([tokenPosts().length, tokenPosts()[1].data.family, tokenPosts()[1].data.confirm_distinct_child], [2, { mode: 'NEW_FAMILY' }, true]);
  assert.match(bodyText(), /Token reservation TOK000009 is created/);
});

test('Plan Choosing offers New Sale or Token Sale with initial-sales access; New Sale keeps every intention, AutoPay included', async () => {
  const offered = async () => {
    await selectSyllabus('Grade 7 CBSE');
    await click(radio('Full Bridge Course'));
    return intentions().map((choice) => choice.value);
  };
  // Quote access alone never reads the sale and quotes as before: no sale type to choose.
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: tokenSale() }) });
  await open(enquiryPath, QUOTER);
  assert.deepEqual(await offered(), ['FULL', 'PARTIAL', 'AUTOPAY']);
  assert.equal(saleTypes().length, 0);
  assert.equal(calls('GET', SALE_URL).length, 0);
  assert.equal(bodyText().includes('could not be read'), false);
  await mounted.pop().unmount();
  // A sale that cannot be read: New Sale as before; no Token Sale is offered.
  globalThis.__salesApi.calls = [];
  studentApi({ [`GET ${SALE_URL}`]: () => fail(500, { error: 'SERVER_ERROR', message: 'Boom.' }) });
  await open(enquiryPath, PAYMENT_BDE);
  assert.deepEqual(await offered(), ['FULL', 'PARTIAL', 'AUTOPAY']);
  assert.equal(saleTypes().length, 0);
  assert.match(bodyText(), /This enquiry’s sale could not be read, so Token Sale is not offered here\. If it has a token reservation, an administrator chooses its plan; otherwise a New Sale quote can still be chosen\./);
  assert.equal(bodyText().includes('Boom.'), false);
  await mounted.pop().unmount();
  // No sale yet: the sale type first, then New Sale's every intention.
  globalThis.__salesApi.calls = [];
  studentApi({ [`GET ${SALE_URL}`]: saleState() });
  await open(enquiryPath, PAYMENT_BDE);
  assert.deepEqual(await offered(), [], 'no intention before the sale type');
  assert.equal(button('Create quote…'), undefined);
  assert.deepEqual(saleTypes().map((choice) => [choice.value, choice.disabled]), [['NEW', false], ['TOKEN', false]]);
  await click(radio('New Sale'));
  assert.deepEqual(intentions().map((choice) => choice.value), ['FULL', 'PARTIAL', 'AUTOPAY']);
  assert.equal(calls('GET', SALE_URL).length, 1);
  await mounted.pop().unmount();
  // A New Sale started: its type is fixed and every intention offered at once.
  globalThis.__salesApi.calls = [];
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale() }) });
  await open(enquiryPath, PAYMENT_BDE);
  assert.deepEqual(await offered(), ['FULL', 'PARTIAL', 'AUTOPAY']);
  assert.equal(radio('New Sale').checked, true);
  assert.equal(radio('Token Sale').disabled, true);
  assert.match(bodyText(), /This enquiry’s New Sale has started: the sale type is fixed\./);
  assert.equal(bodyText().includes('Token reservation'), false);
  await mounted.pop().unmount();
});

test('Token status reads as the reservation stands: due, overdue (balance still collectable), a failed or expired link, and enrolled', async () => {
  const paidNoPlan = (status) => unquotedToken({ sale: paidToken({ token_status: status, deadline_status: status }), payments: [tokenPayment()] });
  const unpaidAfter = (status) => unquotedToken({ sale: tokenSale(), payments: [tokenPayment({ status, method: 'STRIPE', method_label: 'Stripe',
    transaction_reference: '', proof_name: null, proof_url: null, failure_message: status === 'FAILED' ? 'Your card was declined.' : null })] });
  const overduePlanned = saleState({ quote: tokenQuote(), sale: paidToken({ token_status: 'OVERDUE', deadline_status: 'OVERDUE', balance_due_date: '2026-01-05' }),
    payments: [tokenPayment()], totals: CREDITED });
  const enrolled = saleState({ sale: paidToken({ token_status: 'ENROLLED', original_quote_id: QUOTE_ID, student: { id: 'enrolled-student', student_code: 'EDP00031' } }),
    purchase: { id: 'token-purchase', collection_mode: 'PARTIAL' }, payments: [tokenPayment(), initialPayment()], can_collect: false });
  for (const [state, expected, next] of [
    [paidNoPlan('DUE'), /Token reservation – TOK000009 ?Payment due soon.*Token paymentAED 100 received/, /Choose the tuition plan/],
    [paidNoPlan('OVERDUE'), /Token reservation – TOK000009 ?Payment overdue.*Token paymentAED 100 received.*The payment deadline has passed\. The reservation stays open and its follow-up stays pending/, /Choose the tuition plan/],
    [overduePlanned, /Payment overdue.*Payment deadline2026-01-05.*Remaining amountAED 250.*it can still be collected below/, /Collect remaining balance.*Amount payable: AED 250/],
    [unpaidAfter('FAILED'), /Token paymentAwaiting token payment/, /Collect token · AED 100.*Last attempt declined: Your card was declined\./],
    [unpaidAfter('EXPIRED'), /Token paymentAwaiting token payment/, /Collect token · AED 100/],
    [enrolled, /TOK000009 · Expected start: 2027-01-10 · Enrolled · Token paid: AED 100/, /EDP00031 · Enrollment complete/],
  ]) {
    studentApi({ [`GET ${SALE_URL}`]: state, [`GET ${SALE_URL}amount/`]: ({ params }) => ok(params.purpose === 'TOKEN'
      ? { amount: '100', classes: '0', currency: 'AED' } : { amount: '250', classes: '10', currency: 'AED', package_amount: '350', remaining_amount: '0', remaining_classes: '0' }) });
    await open(paymentPath, PAYMENT_BDE);
    await waitForAmount();
    assert.match(bodyText(), expected);
    assert.match(bodyText(), next);
    await mounted.pop().unmount();
  }
  // Past the deadline the balance is still collected as before: a reviewed Stripe link, or a recorded receipt.
  const overdue = { ...overduePlanned, stripe_configured: true };
  // The stub only answers: what was sent is checked below, where a mismatch fails the test.
  studentApi({ [`GET ${SALE_URL}`]: overdue, [`GET ${SALE_URL}amount/`]: { amount: '250', classes: '10', currency: 'AED' },
    [`POST ${SALE_URL}payments/`]: ({ data }) => ok({ payment: initialPayment({ method: data.get('method'), amount: '250', classes: '10' }), state: overdue }) });
  const sent = () => calls('POST', `${SALE_URL}payments/`).map(({ data }) => ['purpose', 'collection_mode', 'classes', 'method'].map((key) => data.get(key)));
  await open(paymentPath, PAYMENT_BDE);
  await waitForAmount();
  assert.equal(button('Generate Stripe payment link').disabled, false);
  await click(button('Generate Stripe payment link'));
  assert.match(clean(topDialog().textContent), /AED 250 · 10 classes/);
  await click(button('Generate link', topDialog()));
  assert.deepEqual(sent(), [['TUITION', 'FULL', '10', 'STRIPE']]);
  assert.equal(document.querySelector('[role="alert"]'), null);
  await mounted.pop().unmount();
  await open(paymentPath, PAYMENT_BDE);
  await waitForAmount();
  await choose('payment-method', 'Account Transfer');
  const receipt = new File(['test PNG bytes'], 'receipt.png', { type: 'image/png' });
  Object.defineProperty(input('payment-proof'), 'files', { configurable: true, value: [receipt] });
  await fire(input('payment-proof'), new window.Event('change', { bubbles: true }));
  await click(checkbox('actually been received'));
  assert.equal(button('Confirm received payment').disabled, false);
  await fire(button('Confirm received payment').closest('form'), new window.Event('submit', { bubbles: true, cancelable: true }));
  assert.deepEqual(sent(), [['TUITION', 'FULL', '10', 'STRIPE'], ['TUITION', 'FULL', '10', 'TRANSFER']]);
  assert.equal(calls('POST', `${SALE_URL}payments/`).at(-1).data.get('amount'), '250');
  assert.equal(document.querySelector('[role="alert"]'), null);
});

test('A paid token whose latest quote was cancelled asks for a new tuition plan, which replaces it as a Token Sale quote', async () => {
  const cancelled = saleQuote({ status: 'CANCELLED', is_current: false });
  studentApi({
    [`GET ${SALE_URL}`]: saleState({ quote: cancelled, sale: paidToken({ original_quote_id: cancelled.id }), payments: [tokenPayment()],
      totals: { ...NO_PLAN_TOTALS, paid_amount: '100', net_collected: '100' } }),
    [`GET ${PLAN_STATE}`]: { ...emptyPlan, latest_quote: cancelled.id, history: [rowOf(cancelled)] },
    [`POST ${TOKEN_URL}`]: () => {
      const quote = tokenQuote({ id: 'replacement-id', reference: 'Q-000010', supersedes: cancelled.id });
      return ok({ quote, state: saleState({ quote, sale: paidToken({ original_quote_id: cancelled.id }), payments: [tokenPayment()], totals: CREDITED }) });
    },
  });
  const page = await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /Selected quote.*Cancelled/);
  assert.match(bodyText(), /Choose the tuition plan.*credited against its package/);
  // The cancelled quote's own summary still names its classes; the reservation totals none of it.
  assert.match(cardText('Token reservation – TOK000009'), /Token paymentAED 100 received/);
  for (const row of ['Selected tuition package', 'Remaining amount', ...TUITION_ROWS]) assert.equal(cardText('Token reservation – TOK000009').includes(row), false, `no tuition figure "${row}" without an issued plan`);
  assert.equal(document.getElementById('initial-payment-form'), null);
  await click(link('Choose tuition plan'));
  assert.equal(new URLSearchParams(page.location().search).get('tab'), 'plan-choosing');
  assert.match(bodyText(), /Token reservation.*TOK000009/);
  await selectSyllabus('Grade 7 CBSE');
  await click(radio('Full Bridge Course'));
  assert.equal(radio('Token Sale').checked, true);
  assert.equal(intentions().length, 0);
  await click(button('Choose this plan for the reservation…'));
  await click(button('Issue Token Sale quote', topDialog()));
  assert.equal(tokenPosts().at(-1).data.replaces, cancelled.id);
  assert.equal(quotePosts().length, 0);
});

test('Plan Choosing shows no reservation once the token sale is enrolled; without quote access the paid-token card offers no Plan Choosing link', async () => {
  const old = quoteOf({ is_current: true });
  studentApi({ [`GET ${PLAN_STATE}`]: { ...emptyPlan, locked: true, latest_quote: old.id, current: old, history: [rowOf(old)] },
    [`GET ${SALE_URL}`]: saleState({ quote: old, sale: paidToken({ token_status: 'ENROLLED', original_quote_id: old.id, student: { id: 'enrolled-student', student_code: 'EDP00031' } }),
      purchase: { id: 'token-purchase', collection_mode: 'FULL' }, can_collect: false }) });
  await open(enquiryPath, PAYMENT_BDE);
  assert.match(bodyText(), /Current selected plan/);
  assert.equal(calls('GET', SALE_URL).length, 1);
  assert.equal(bodyText().includes('Token reservation'), false);
  await mounted.pop().unmount();

  const salesOnly = { ...PAYMENT_BDE, permissions: PAYMENT_BDE.permissions.filter((permission) => permission !== 'accounts.create_sales_quotes') };
  studentApi({ [`GET ${SALE_URL}`]: unquotedToken({ sale: paidToken(), payments: [tokenPayment()] }) });
  await open(paymentPath, salesOnly);
  assert.match(bodyText(), /Choose the tuition plan.*does not enroll the student or add class quota/);
  assert.equal(link('Choose tuition plan'), undefined);
});

// An administrator's lead (/leads/:leadId), as the leads tests' fixtures have it (backend leads detail).
const LEAD_ADMIN = { id: 'admin', role: 'ADMIN', permissions: ['accounts.view_all_leads', 'accounts.view_sales_catalogue', 'accounts.create_sales_quotes',
  'accounts.manage_sales_quotes', 'accounts.manage_initial_sales'] };
const leadOf = (id, student, parent) => ({ id, parent_name: parent, phone: '+971 501234567', student_name: student, grade: 'Class 7', source: 'WEBSITE',
  source_label: 'Website', status: 'NEW', status_label: 'New', next_booking: null, added_at: null, owner: { id: 'bde', full_name: 'Bala BDE' },
  created_at: '2026-11-06T04:00:00+00:00', phone_dial_code: '+971', phone_number: '501234567', parent_email: '', school_name: 'Kendriya Vidyalaya',
  syllabus: 'CBSE', country: 'UAE', timezone: 'Asia/Dubai', bookings: [], added_by: null, source_details: {} });

test('Admin lead page: a paid unquoted token links to Plan Choosing, which shows the reservation as a fixed Token Sale', async () => {
  studentApi({ [`GET /api/leads/${RIYA.id}/`]: leadOf(RIYA.id, 'Arjun', 'Riya Nair'),
    [`GET ${SALE_URL}`]: unquotedToken({ sale: paidToken(), payments: [tokenPayment()], totals: { ...NO_PLAN_TOTALS, paid_amount: '100', net_collected: '100' } }) });
  const page = await open(`/leads/${RIYA.id}?tab=sales`, LEAD_ADMIN);
  assert.match(bodyText(), /Arjun · Parent: Riya Nair.*Token reservation – TOK000009.*Token paymentAED 100 received.*Choose the tuition plan/);
  await click(link('Choose tuition plan'));
  assert.equal(page.location().pathname, `/leads/${RIYA.id}`);
  assert.equal(new URLSearchParams(page.location().search).get('tab'), 'plan-choosing');
  assert.match(bodyText(), /Token reservation.*ReservationTOK000009/);
  await selectSyllabus('Grade 7 CBSE');
  await click(radio('Full Bridge Course'));
  assert.equal(radio('Token Sale').checked, true);
  assert.equal(intentions().length, 0, 'no intention, AutoPay included');
});

test('Admin lead page: moving to another lead never keeps the previous lead\'s token reservation or hides its AutoPay', async () => {
  const other = 'lead-2';
  // The other lead's sale read refused (here AED_REQUIRED), read with no sale, or still in flight.
  for (const otherSale of [() => fail(400, { error: 'AED_REQUIRED', message: 'This workflow accepts AED quotes only.' }), saleState({ enquiry_id: other }),
    () => new Promise(() => {})]) {
    globalThis.__salesApi.calls = [];
    studentApi({ [`GET /api/leads/${RIYA.id}/`]: leadOf(RIYA.id, 'Arjun', 'Riya Nair'), [`GET /api/leads/${other}/`]: leadOf(other, 'Zara', 'Omar Khan'),
      [`GET ${SALE_URL}`]: unquotedToken({ sale: tokenSale() }),
      [`GET /api/sales/enquiries/${other}/plan/`]: { ...emptyPlan, lead: { id: other, parent_name: 'Omar Khan', student_name: 'Zara' } },
      [`GET /api/sales/enquiries/${other}/sale/`]: otherSale });
    const page = await open(`/leads/${RIYA.id}?tab=plan-choosing`, LEAD_ADMIN);
    assert.match(bodyText(), /Arjun · Parent: Riya Nair.*Token reservation.*TOK000009/);
    await page.go(`/leads/${other}?tab=plan-choosing`);
    await settle(20);
    assert.match(bodyText(), /Zara · Parent: Omar Khan/);
    assert.equal(calls('GET', `/api/sales/enquiries/${other}/sale/`).length, 1);
    assert.equal(bodyText().includes('TOK000009'), false, 'the previous lead\'s reservation is gone');
    await selectSyllabus('Grade 7 CBSE');
    await click(radio('Full Bridge Course'));
    // Never the previous lead's fixed Token Sale: its own choice, New Sale's every intention included.
    assert.notEqual(radio('Token Sale')?.checked, true);
    assert.notEqual(radio('New Sale')?.disabled, true);
    if (radio('New Sale')) await click(radio('New Sale'));
    assert.deepEqual(intentions().map((choice) => choice.value), ['FULL', 'PARTIAL', 'AUTOPAY']);
    await mounted.pop().unmount();
  }
});

// ------------------------------------------------------------------ student accounts
const saleAccount = (extra = {}) => ({ id: 'account-1', reference: 'SA-000101', student_name: 'Arjun', identity_locked: false, student: null,
  billing_contact: { guardian_id: 'guardian-1', full_name: 'Riya Nair', email: 'parent@example.com', phone: '+971501234567', relationship: 'PARENT' },
  guardians: [], stripe_customers: [], corrections: null, can_correct_identity: false, ...extra });
const checkbox = (text) => [...document.querySelectorAll('input[type="checkbox"]')].find((box) => box.closest('label')?.textContent.includes(text));

test('Start Sale suggests families sharing the parent contact and records only an explicit choice', async () => {
  let posted, contact;
  const candidates = [{ guardian_id: 'guardian-9', full_name: 'Riya Nair', matched_on: ['phone', 'email'],
    children: [{ account_id: 'account-9', reference: 'SA-000099', student_name: 'Meera', student_code: 'EDP00099' }] }];
  const started = saleState({ sale: startedSale(), account: saleAccount() });
  studentApi({ [`GET ${SALE_URL}`]: saleState({ family_candidates: candidates }),
    [`POST ${SALE_URL}`]: ({ data }) => { posted = data; return ok(started); },
    [`PUT ${SALE_URL}billing-contact/`]: ({ data }) => { contact = data; return ok(started); } });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /phone and email already belongs to a family.*Meera \(SA-000099 · EDP00099\)/);
  assert.equal(button('Start New Sale').disabled, true, 'a person must confirm this is a different child');
  await click(radio('Sibling in Riya Nair'));
  await click(checkbox('different child'));
  assert.equal(button('Start New Sale').disabled, false);
  await click(button('Start New Sale'));
  assert.deepEqual(posted.family, { mode: 'EXISTING_FAMILY', guardian_id: 'guardian-9' });
  assert.equal(posted.confirm_distinct_child, true);
  assert.equal(posted.billing_contact, undefined, 'an existing family keeps its own billing contact');
  assert.match(bodyText(), /Student accountSA-000101.*Riya Nair/);
  await click(button('Edit billing contact'));
  await typeInto(input('edit-billing-email'), 'riya@example.com');
  await click(button('Save contact', topDialog()));
  assert.deepEqual(contact, { full_name: 'Riya Nair', email: 'riya@example.com', phone: '+971501234567' });
});

test('After enrollment the enquiry keeps the sale and its history but collects nothing; the student’s Finance tab does', async () => {
  const enrolled = { id: 'enrolled-student', student_code: 'EDP00018' };
  // A balance link the student's mentor opened from the Finance tab is listed, never actionable here.
  const mentorLink = initialPayment({ id: 'balance', method: 'STRIPE', method_label: 'Stripe', status: 'PENDING', amount: '200', classes: '4',
    proof_url: null, payment_url: 'https://checkout.stripe.com/c/pay/balance', recorded_by: { id: 'mentor-1', name: 'Meera Mentor' } });
  const state = saleState({ sale: startedSale({ student: enrolled }), stripe_configured: true, can_collect: false,
    account: saleAccount({ student: enrolled, identity_locked: true }), payments: [initialPayment({ classes: '6' }), mentorLink],
    totals: { purchased_classes: '10', paid_classes: '6', unpaid_classes: '4', used_classes: '1', available_quota: '5', package_amount: '500',
      paid_amount: '300', remaining_amount: '200', outstanding_amount: '200', refunded_amount: '0', net_collected: '300', fully_paid: false } });
  studentApi({ [`GET ${SALE_URL}`]: state });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /Outstanding balanceAED 200.*Enrollment complete\. Payment records remain available here; further payments are collected by the student’s mentor or an administrator from the student’s Finance tab/);
  assert.match(bodyText(), /Payment history/);
  for (const label of ['Generate Stripe payment link', 'Confirm received payment', 'Copy payment link', 'Expire link']) {
    assert.equal(Boolean(button(label)), false, `${label} is not offered after enrollment`);
  }
  assert.equal(/Collect (remaining balance|initial tuition)|Awaiting payment/.test(bodyText()), false);
  assert.equal(calls('GET', `${SALE_URL}amount/`).length, 0);
});

// An administrator on the enquiry: can_cancel_autopay is the API's (payments.sale_data), Finance is theirs too.
const LEADS_ADMIN = { ...PAYMENT_BDE, id: 'leads-admin', role: 'ADMIN', permissions: [...PAYMENT_BDE.permissions, 'accounts.create_additional_purchases'] };

test('Only an administrator sees identity correction, which needs a reason; AutoPay is cancelled or converted on the student’s Finance tab, not here', async () => {
  const enrolled = { id: 'enrolled-student', student_code: 'EDP00018' };
  const agreement = { id: 'agreement', status: 'ACTIVE', setup_status: 'READY', setup_message: '', billing_timezone: 'Asia/Dubai',
    collection_engine: 'STRIPE_BILLING', billing_status: 'PROVISIONED', billing_message: '', stripe_subscription_id: 'sub_test',
    stripe_subscription_status: 'active', stripe_schedule_id: 'sub_sched_test', stripe_schedule_status: 'active', next_retry_at: null,
    creator: { name: 'Bala', role: 'BDE' }, source: 'BDE_INITIAL', package_amount: '500', remaining_amount: '400',
    next_collection_at: '2027-01-10T06:00:00Z', card_brand: 'visa', card_last4: '4242', stripe_customer_id: 'cus_test', stripe_payment_method_id: 'pm_test',
    installments: [{ id: 'initial', position: 0, classes: '2', amount: '100', status: 'PAID', due_at: null, attempts: [] },
      { id: 'next', position: 1, classes: '8', amount: '400', status: 'SCHEDULED', due_at: '2027-01-10T06:00:00Z', attempts: [] }] };
  const base = { sale: startedSale({ student: enrolled }), autopay: agreement, can_collect: false };
  studentApi({ [`GET ${SALE_URL}`]: saleState({ ...base, account: saleAccount({ student: enrolled, identity_locked: true }) }) });
  await open(paymentPath, PAYMENT_BDE);
  assert.equal(Boolean(button('Cancel AutoPay')), false);
  assert.equal(Boolean(link('Manage in Finance')), false);
  assert.equal(Boolean(button('Correct identity')), false);
  assert.equal(Boolean(button('Generate Stripe payment link')), false, 'Autopay owns the remaining installments');
  await mounted.pop().unmount();

  let corrected;
  const admin = saleState({ ...base, can_cancel_autopay: true,
    account: saleAccount({ student: enrolled, identity_locked: true, can_correct_identity: true, corrections: [] }) });
  studentApi({ [`GET ${SALE_URL}`]: () => ok(admin),
    [`POST /api/sales/accounts/account-1/identity-correction/`]: ({ data }) => { corrected = data; return ok(admin.account); } });
  await open(paymentPath, LEADS_ADMIN);
  await click(button('Correct identity'));
  assert.equal(button('Correct identity', topDialog()).disabled, true, 'a reason is required');
  await typeInto(input('corrected-name'), 'Arjun Nair');
  await typeText(input('correction-reason'), 'Spelling confirmed with the parent.');
  await click(button('Correct identity', topDialog()));
  assert.deepEqual(corrected, { student_name: 'Arjun Nair', reason: 'Spelling confirmed with the parent.' });
  // Where the enquiry offered Cancel Autopay, it now says where AutoPay is managed and links there.
  assert.equal(Boolean(button('Cancel AutoPay')), false);
  assert.equal(Boolean(button('Cancel Autopay')), false);
  assert.equal(Boolean(button('Convert to Ordinary Payment')), false);
  assert.match(bodyText(), /Cancel AutoPay and Convert to Ordinary Payment are on the student’s Finance tab\. Manage in Finance/);
  assert.equal(link('Manage in Finance').getAttribute('href'), '/students/enrolled-student?tab=finance');
  assert.equal(globalThis.__salesApi.calls.some((entry) => entry.url.startsWith('/api/sales/autopay/')), false, 'nothing about AutoPay is read or sent here');
  await mounted.pop().unmount();

  // Once AutoPay can no longer be cancelled (can_cancel_autopay false), nothing is offered here either.
  studentApi({ [`GET ${SALE_URL}`]: () => ok({ ...admin, can_cancel_autopay: false }) });
  await open(paymentPath, LEADS_ADMIN);
  assert.equal(Boolean(link('Manage in Finance')), false);
});

// ------------------------------------------------------------------ cancel AutoPay / convert to ordinary payment (backend sales.billing cancel_preview / cancel_agreement)
const AGREEMENT_ID = 'eeeeeeee-5555-4555-8555-555555555555';
const CANCEL_URL = `/api/sales/autopay/${AGREEMENT_ID}/cancel/`;
const CONVERT_URL = `/api/sales/autopay/${AGREEMENT_ID}/convert/`;
const UUID = /^[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}$/;
const CANCEL_REASON = 'Parent asked to stop AutoPay after this term.';
const CONVERT_REASON = 'Parent will pay the remaining EMIs by bank transfer.';
const NOT_CONFIRMED = 'Stripe has not confirmed the cancellation yet. It stays in progress and is retried automatically; you can also try again.';
const NOT_CONVERTED = 'Stripe has not confirmed the conversion yet. It stays in progress and is retried automatically; you can also try again.';
const unpaidRow = (position, extra = {}) => ({ id: `emi-${position}`, position, amount: '150', classes: '3',
  due_at: `2027-0${position}-10T06:00:00+00:00`, status: 'SCHEDULED', stripe_invoice_status: null, ...extra });
const openInvoice = (position, extra = {}) => ({ id: `in_${position}`, number: `EDP-${position}`, status: 'open', amount: '150', position,
  hosted_invoice_url: `https://invoice.stripe.com/i/${position}`, processing: false, ...extra });
// EMI 1 and 2 failed with their invoices open, EMI 3 has a draft: as the preview reads them from Django and Stripe.
const cancelPreview = (extra = {}) => ({ agreement_id: AGREEMENT_ID, kind: 'CANCEL', status: 'ACTIVE', collection_engine: 'STRIPE_BILLING',
  billing_timezone: 'Asia/Dubai', unpaid_installments: [unpaidRow(1, { status: 'FAILED', stripe_invoice_status: 'open' }),
    unpaidRow(2, { status: 'FAILED', stripe_invoice_status: 'open' }), unpaidRow(3, { amount: '100', classes: '2' })],
  unpaid_count: 3, outstanding_amount: '400', can_cancel: true, refusal: null, in_progress: null,
  stripe: { schedules: [{ id: 'sub_sched_test', status: 'active' }], subscriptions: [{ id: 'sub_test', status: 'active' }],
    open_invoices: [openInvoice(1), openInvoice(2)],
    draft_invoices: [{ id: 'in_3', number: null, status: 'draft', amount: '100', position: 3, hosted_invoice_url: 'https://invoice.stripe.com/i/3' }] },
  ...extra });
// The same facts, read for a conversion (billing.convert_preview).
const convertPreview = (extra = {}) => {
  const facts = cancelPreview();
  delete facts.can_cancel;
  return { ...facts, kind: 'CONVERT', can_convert: true, ...extra };
};
// A recorded change (autopay.change_data): every open invoice voided, the draft paused; no invoice page in it, since the Finance tab shows it.
const changeOf = (extra = {}) => ({ request_id: 'b0a1c2d3-0000-4000-8000-000000000001', kind: 'CANCEL', status: 'APPLIED', source: 'PARENT_REQUEST',
  reason: CANCEL_REASON, requested_by: 'Asha Admin', requested_at: '2026-11-13T06:00:00+00:00', completed_at: '2026-11-13T06:00:04+00:00',
  message: null, void_invoice_ids: ['in_1', 'in_2'], voided_invoices: [{ id: 'in_1', number: 'EDP-1', status: 'void', amount: '150', position: 1 },
    { id: 'in_2', number: 'EDP-2', status: 'void', amount: '150', position: 2 }], left_open_invoices: [],
  paused_draft_invoices: [{ id: 'in_3', number: null, status: 'draft', amount: '100', position: 3 }], already_paid_invoices: [], ...extra });
const conversionOf = (extra = {}) => changeOf({ request_id: 'c0a1c2d3-0000-4000-8000-000000000003', kind: 'CONVERT', source: 'ADMIN', reason: CONVERT_REASON, ...extra });
const installmentOf = (position, extra = {}) => ({ id: `emi-${position}`, position, classes: '3', amount: '150', status: 'SCHEDULED',
  due_at: `2027-0${position}-10T06:00:00+00:00`, paid_at: null, attempts: [], stripe_invoice_id: null, stripe_invoice_number: null,
  stripe_invoice_status: '', stripe_invoice_url: null, next_payment_attempt: null, awaiting_manual_payment: false, paid_at_stripe: false, ...extra });
// The enquiry's agreement (autopay.agreement_data), before and after a cancellation that voided every open invoice.
const enquiryAgreement = (extra = {}) => ({ id: 'agreement', status: 'ACTIVE', setup_status: 'READY', setup_message: '', billing_timezone: 'Asia/Dubai',
  collection_engine: 'STRIPE_BILLING', billing_status: 'PROVISIONED', billing_message: '', stripe_subscription_id: 'sub_test',
  stripe_subscription_status: 'active', stripe_schedule_id: 'sub_sched_test', stripe_schedule_status: 'active', next_retry_at: null,
  creator: { name: 'Bala', role: 'BDE' }, source: 'BDE_INITIAL', package_amount: '500', remaining_amount: '400',
  next_collection_at: '2027-03-10T06:00:00+00:00', card_brand: 'visa', card_last4: '4242', stripe_customer_id: 'cus_test',
  stripe_payment_method_id: 'pm_test', attention_status: 'FAILED', manual_payment: false, unpaid_installments: 3, unpaid_amount: '400',
  cancellation: null, conversion: null, cancelled_at: null, cancelled_by: null, cancellation_source: null, cancellation_reason: null,
  installments: [installmentOf(0, { classes: '2', amount: '100', status: 'PAID', due_at: null, paid_at: '2026-11-01T06:00:00+00:00' }),
    installmentOf(1, { status: 'FAILED', stripe_invoice_id: 'in_1', stripe_invoice_number: 'EDP-1', stripe_invoice_status: 'open', stripe_invoice_url: 'https://invoice.stripe.com/i/1' }),
    installmentOf(2, { status: 'FAILED', stripe_invoice_id: 'in_2', stripe_invoice_number: 'EDP-2', stripe_invoice_status: 'open', stripe_invoice_url: 'https://invoice.stripe.com/i/2' }),
    installmentOf(3, { classes: '2', amount: '100' })], ...extra });
const cancelledAgreement = (extra = {}) => enquiryAgreement({ status: 'CANCELLED', attention_status: null, next_collection_at: null,
  cancelled_at: '2026-11-13T06:00:04+00:00', cancelled_by: 'Asha Admin', cancellation_source: 'PARENT_REQUEST', cancellation_reason: CANCEL_REASON,
  cancellation: changeOf(), stripe_schedule_status: 'canceled', stripe_subscription_status: 'canceled',
  installments: enquiryAgreement().installments.map((row) => ([1, 2].includes(row.position) ? { ...row, status: 'VOID', stripe_invoice_status: 'void' } : row)),
  ...extra });
const adminSale = (autopay, extra = {}) => saleState({ sale: startedSale({ student: { id: 'enrolled-student', student_code: 'EDP00018' } }), can_collect: false,
  account: saleAccount({ student: { id: 'enrolled-student', student_code: 'EDP00018' }, identity_locked: true, can_correct_identity: true, corrections: [] }),
  autopay, can_cancel_autopay: !autopay.cancelled_at && autopay.cancellation?.status !== 'SUBMITTING', ...extra });
const dialogText = () => clean(topDialog()?.textContent);
/** Each installment on the enquiry's AutoPay card, with the pages it links to. */
const invoicePages = () => [...document.querySelectorAll('ol[aria-label="Autopay installments"] > li')]
  .map((li) => [...li.querySelectorAll('a')].map((a) => a.getAttribute('href')));
const installmentBadges = () => [...document.querySelectorAll('ol[aria-label="Autopay installments"] > li')]
  .map((li) => clean(li.querySelector('[data-slot="badge"]').textContent));

test('Sales & Payment: a cancelled AutoPay’s unpaid installments are not collected; a voided invoice stays listed without its payment page, open, uncollectible and paid invoices keep theirs', async () => {
  const page = (position) => `https://invoice.stripe.com/i/${position}`;
  const invoice = (position, status, extra = {}) => installmentOf(position, { stripe_invoice_id: `in_${position}`,
    stripe_invoice_number: `EDP-${position}`, stripe_invoice_status: status, stripe_invoice_url: page(position), ...extra });
  // Stopped in Stripe itself: its invoices were not voided by an administrator, so some can still be paid there.
  studentApi({ [`GET ${SALE_URL}`]: adminSale(cancelledAgreement({ cancellation_source: 'STRIPE', cancellation: null, installments: [
    installmentOf(0, { classes: '2', amount: '100', status: 'PAID', due_at: null, paid_at: '2026-11-01T06:00:00+00:00' }),
    invoice(1, 'void', { status: 'VOID' }), invoice(2, 'open', { status: 'FAILED' }),
    invoice(3, 'uncollectible', { status: 'UNCOLLECTIBLE' }), invoice(4, 'paid', { status: 'PAID', paid_at: '2027-04-10T06:00:00+00:00' })] })) });
  await open(paymentPath, PAYMENT_BDE);
  assert.deepEqual(invoicePages(), [[], [], [page(2)], [page(3)], [page(4)]]);
  assert.deepEqual(installmentBadges(), ['PAID', 'Not collected', 'Open invoice', 'Uncollectible invoice', 'PAID']);
  const voided = document.querySelectorAll('ol[aria-label="Autopay installments"] > li')[1];
  assert.match(clean(voided.textContent), /^Installment 1 · 3 classes · AED 150Not collected.*Invoice EDP-1 · void$/, 'its number and status stay in the history');
  assert.match(bodyText(), /Next scheduled collectionNone, AutoPay cancelled/);
  await mounted.pop().unmount();

  // Converted to ordinary payment: the enquiry shows the conversion, and each unpaid installment as paid by hand.
  studentApi({ [`GET ${SALE_URL}`]: adminSale(cancelledAgreement({ status: 'CONVERTED', cancellation: null, cancellation_source: 'ADMIN',
    cancellation_reason: CONVERT_REASON, conversion: conversionOf(), manual_payment: true,
    installments: cancelledAgreement().installments.map((row) => (row.position ? { ...row, awaiting_manual_payment: true } : row)) })) });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /Converted to ordinary paymentUnpaid EMIs collected with Add PaymentConverted onNov 13, 2026, 10:00 AM GMT\+4Converted byAsha Admin/);
  assert.equal(Boolean(document.querySelector('section[aria-label="AutoPay cancellation"]')), false, 'converted directly: no separate cancellation');
  assert.deepEqual(installmentBadges(), ['PAID', 'Manual payment', 'Manual payment', 'Manual payment']);
  assert.match(bodyText(), /Next scheduled collectionNone, converted to ordinary payment/);
});

test('A balance payment records money only: the quota and the classes not added to it are shown, and the email is optional', async () => {
  const enrolled = { id: 'enrolled-student', student_code: 'EDP00018' };
  const balance = initialPayment({ id: 'balance', method: 'STRIPE', method_label: 'Stripe', amount: '200', classes: '4', proof_url: null, classes_credited: false });
  studentApi({ [`GET ${SALE_URL}`]: saleState({ sale: startedSale({ student: enrolled }), can_collect: false,
    account: saleAccount({ student: enrolled, identity_locked: true, billing_contact: { ...saleAccount().billing_contact, email: '' } }),
    payments: [initialPayment({ classes_credited: true }), balance],
    totals: { purchased_classes: '10', paid_classes: '10', unpaid_classes: '0', used_classes: '1', available_quota: '5', class_quota: '6',
      classes_not_credited: '4', package_amount: '500', paid_amount: '500', remaining_amount: '0', outstanding_amount: '0', refunded_amount: '0',
      net_collected: '500', fully_paid: true } }) });
  await open(paymentPath, PAYMENT_BDE);
  assert.match(bodyText(), /Class quota6.*Paid, not added to quota4/);
  assert.match(bodyText(), /No email yet: asked on Stripe/);
  const history = rows().map((row) => clean(row.textContent)).filter((text) => /Account Transfer|Stripe/.test(text));
  assert.equal(history.length, 2);
  assert.equal(history[0].includes('Not added to quota'), false, 'the enrolling payment was credited');
  assert.equal(history[1].includes('Not added to quota'), true);
  await mounted.pop().unmount();

  studentApi({ [`GET ${SALE_URL}`]: saleState() });
  await open(paymentPath, PAYMENT_BDE);
  assert.ok(document.querySelector('label[for="billing-email"]')?.textContent.includes('Parent email (optional)'));
  assert.equal(input('billing-email').required, false);
});

// ------------------------------------------------------------------ student finance (after enrollment)
const PURCHASE_STUDENT = 'student-1';
const PURCHASES = `/api/sales/students/${PURCHASE_STUDENT}/purchases/`;
const FINANCE = `/api/sales/students/${PURCHASE_STUDENT}/finance/`;
const STUDENT_PAYMENTS = `/api/sales/students/${PURCHASE_STUDENT}/payments/`;
const PURCHASE = '/api/sales/purchases/additional-sale/';
const INITIAL_PURCHASE = '/api/sales/purchases/initial-sale/';
const BUYING_MENTOR = { id: 'mentor-1', role: 'MENTOR', permissions: ['accounts.view_mentored_students', 'accounts.create_additional_purchases'] };
const financePath = `/students/${PURCHASE_STUDENT}?tab=finance`;
const studentProfile = (extra = {}) => ({ student: { id: PURCHASE_STUDENT, full_name: 'Arjun', student_code: 'EDP00018', status: 'active',
  quota_source: 'PAYMENTS', ...extra }, stats: { sessions: { total: 0 }, homework: { total: 0 }, exams: null },
highlights: { next_session: null, last_session: null, next_exam: null } });
const financeRow = (extra = {}) => ({ id: 'initial-sale', kind: 'NEW', created_at: '2026-11-09T06:30:00+00:00', enrolled_at: '2026-11-09T06:30:00+00:00',
  quote_id: QUOTE_ID, quote_reference: 'Q-000007', syllabus: 'Grade 6 CBSE', plan_type: 'CHAPTER_PLAN', class_mode: 'REVISION', full_course: false,
  collection_mode: 'PARTIAL', classes: '10', paid_classes: '10', outstanding_classes: '0', package_amount: '500', paid_amount: '500',
  outstanding_amount: '0', fully_paid: true, payment_status: 'PAID', link_pending: false, autopay_status: null, can_collect: false, ...extra });
const financeOverview = (extra = {}) => ({ student: { id: PURCHASE_STUDENT, student_code: 'EDP00018', full_name: 'Arjun' },
  account: saleAccount({ student: { id: PURCHASE_STUDENT, student_code: 'EDP00018' }, identity_locked: true }),
  summary: { purchased_classes: '10', paid_classes: '10', pending_classes: '0', total_amount: '500', paid_amount: '500', pending_amount: '0',
    collectible_amount: '0', autopay_amount: '0', class_quota: '10', classes_not_credited: '0', refunded_amount: '0' },
  purchases: [financeRow()], autopay: [], blockers: [], can_add: true, can_collect: false, stripe_configured: true, ...extra });
const paymentsPage = (results, extra = {}) => ({ results, count: results.length, page: 1, page_size: 10, ...extra });
const historyRow = (extra = {}) => initialPayment({ sale_id: 'initial-sale', purchase_kind: 'NEW', purchase_reference: 'Q-000007', payment_type: 'INITIAL',
  created_at: '2026-11-09T06:30:00+00:00', verified_at: '2026-11-09T06:30:00+00:00', collection_source: 'INITIAL',
  proof_url: '/api/sales/purchases/initial-sale/payments/initial-payment/proof/', ...extra });
const purchasesOverview = (extra = {}) => ({ student: { id: PURCHASE_STUDENT, student_code: 'EDP00018', full_name: 'Arjun' },
  account: { id: 'account-1', reference: 'SA-000101' }, sales: [financeRow()], blockers: [], can_add: true, catalogue: CATALOGUE_ROWS,
  syllabus: null, ...extra });
const purchaseState = (extra = {}) => ({
  sale: { id: 'additional-sale', kind: 'ADDITIONAL', created_at: '2026-11-13T06:30:00+00:00', enrolled_at: null, created_by: { id: 'mentor-1', name: 'Meera Mentor' } },
  student: { id: PURCHASE_STUDENT, student_code: 'EDP00018', full_name: 'Arjun' },
  account: saleAccount({ student: { id: PURCHASE_STUDENT, student_code: 'EDP00018' }, identity_locked: true,
    billing_contact: { ...saleAccount().billing_contact, email: '' } }),
  quote: quoteOf({ id: 'bridge-quote', reference: 'Q-000020', lead: null, plan_type: 'BRIDGE_COURSE', full_course: true, classes: '10',
    total_fee: '350', payable_amount: '333', collection_amount: '333', single_payment_saving: '17',
    syllabus: { id: BRIDGE_ID, title: 'Grade 7 CBSE', grade: 7, board: 'CBSE', structure: 'BRIDGE_COURSE', syllabus_version: '' } }),
  purchase: { id: 'additional-purchase', collection_mode: 'FULL' },
  totals: { purchased_classes: '10', paid_classes: '0', unpaid_classes: '10', package_amount: '333', paid_amount: '0', outstanding_amount: '333',
    fully_paid: false, classes_not_credited: '0' },
  payment_status: 'UNPAID', autopay: null, payments: [], can_collect: true, stripe_configured: true, ...extra });
const tabNames = () => [...document.querySelectorAll('[role="tab"]')].map((tab) => clean(tab.textContent));
async function pickOption(id, value) {
  const element = input(id);
  await act(async () => {
    Object.getOwnPropertyDescriptor(window.HTMLSelectElement.prototype, 'value').set.call(element, value);
    element.dispatchEvent(new window.Event('change', { bubbles: true }));
  });
  await settle();
}

test('A mentor adds a purchase from the Finance tab as a new sale, then collects it through its own Stripe link', async () => {
  const figures = { plan_type: 'BRIDGE_COURSE', classes: '10', collection_mode: 'FULL', collection_subtotal: '350', collection_amount: '333',
    collection_discount: '17', currency: 'AED', pricing_version: 3, lines: [] };
  const link = historyRow({ id: 'link-1', sale_id: 'additional-sale', method: 'STRIPE', method_label: 'Stripe', status: 'PENDING', amount: '333', classes: '10',
    collection_mode: 'FULL', proof_url: null, payment_url: 'https://checkout.stripe.com/c/pay/link-1', recorded_by: { id: 'mentor-1', name: 'Meera Mentor' } });
  let reviewed, created, linked, expired = false;
  serve({
    [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(),
    [`GET ${FINANCE}`]: financeOverview(),
    [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([historyRow()]),
    [`GET ${PURCHASES}`]: ({ params }) => ok(purchasesOverview(params?.syllabus === BRIDGE_ID ? { syllabus: bridgeOnSale() } : {})),
    [`POST ${PURCHASES}`]: ({ data }) => {
      if (data.preview) { reviewed = data; return ok({ preview: figures }); }
      created = data;
      return ok(purchaseState());
    },
    [`GET ${PURCHASE}`]: purchaseState(),
    [`GET ${PURCHASE}amount/`]: ({ params }) => { assert.equal(params.classes, '10'); return ok({ amount: '333', classes: '10', currency: 'AED',
      package_amount: '333', remaining_amount: '0', remaining_classes: '0' }); },
    [`POST ${PURCHASE}payments/`]: ({ data }) => { linked = data; return ok({ payment: link, state: purchaseState({ payments: [link], payment_status: 'LINK_PENDING' }) }); },
    [`POST ${PURCHASE}payments/link-1/expire/`]: () => { expired = true; return ok(purchaseState({ payments: [{ ...link, status: 'EXPIRED' }] })); },
  });
  await open(financePath, BUYING_MENTOR);
  assert.deepEqual(tabNames().slice(0, 2), ['Overview', 'Finance']);
  assert.equal(tabNames().includes('Purchases'), false);
  assert.match(bodyText(), /Purchases overview.*Initial enrollment.*Q-000007.*Grade 6 CBSE · Chapter Plan · Revision classes.*Completed/);
  await click(button('New purchase'));
  await pickOption('purchase-syllabus', BRIDGE_ID);
  await click(radio('Full Bridge Course'));
  assert.equal(Boolean(radio('Autopay')), false, 'Autopay for an additional purchase awaits a decision');
  await click(radio('Single / Complete Payment'));
  await click(button('Review purchase…'));
  assert.deepEqual(reviewed, { syllabus: BRIDGE_ID, revision: 1, plan_type: 'BRIDGE_COURSE', collection_mode: 'FULL', chapter_ids: [], preview: true });
  assert.match(clean(topDialog().textContent), /A new sale on SA-000101.*Arjun · EDP00018.*Grade 7 CBSE · Bridge Course · 10 classes.*Single \/ Complete Payment.*AED 350.*AED 17.*AED 333/);
  await click(button('Add purchase', topDialog()));
  const { request_id: requestId, ...rest } = created;
  assert.match(requestId, /^[0-9a-f-]{36}$/);
  assert.deepEqual(rest, { syllabus: BRIDGE_ID, revision: 1, plan_type: 'BRIDGE_COURSE', collection_mode: 'FULL', chapter_ids: [], pricing_version: 3 });
  assert.match(bodyText(), /Additional purchaseUnpaid.*Outstanding balanceAED 333.*Added by Meera Mentor/);
  await waitForAmount();
  assert.equal(input('purchase-classes').readOnly, true, 'Complete Payment collects the whole balance');
  await click(button('Generate Stripe payment link'));
  assert.match(clean(topDialog().textContent), /Arjun · SA-000101.*AED 333 · 10 classes.*Riya Nair · no email: the parent enters it on Stripe.*AED 0/);
  await click(button('Generate link', topDialog()));
  assert.deepEqual(Object.keys(linked).sort(), ['classes', 'request_id']);
  assert.equal(linked.classes, '10');
  assert.match(bodyText(), /Awaiting payment/);
  await click(button('Expire link'));
  assert.equal(expired, true);
  assert.equal(calls('POST', `/api/sales/payments/link-1/expire/`).length, 0, 'never the enquiry’s route');
  await click(button('Back to Finance'));
  assert.match(bodyText(), /Purchases overview/);
});

test('Finance: only with the permission, for a student enrolled through payments; an earlier balance blocks a new purchase', async () => {
  serve({ [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile() });
  await open(financePath, { ...BUYING_MENTOR, permissions: ['accounts.view_mentored_students'] });
  assert.equal(tabNames().includes('Finance'), false);
  await mounted.pop().unmount();
  serve({ [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile({ quota_source: 'SHEET' }) });
  await open(financePath, BUYING_MENTOR);
  assert.equal(tabNames().includes('Finance'), false, 'a sheet-managed student has no account');
  await mounted.pop().unmount();
  assert.equal(calls('GET', FINANCE).length, 0);

  const blocker = { code: 'EARLIER_BALANCE_OUTSTANDING', sale_id: 'initial-sale',
    message: 'An earlier sale still has AED 200 outstanding. Whether a new purchase may start meanwhile is not decided yet.' };
  serve({ [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(), [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([]),
    [`GET ${FINANCE}`]: financeOverview({ can_add: false, blockers: [blocker], can_collect: true,
      purchases: [financeRow({ paid_amount: '300', outstanding_amount: '200', outstanding_classes: '4', fully_paid: false, payment_status: 'PARTIALLY_PAID', can_collect: true })] }) });
  await open(financePath, BUYING_MENTOR);
  assert.match(bodyText(), /AED 200 outstanding\. Whether a new purchase may start meanwhile is not decided yet/);
  assert.equal(button('New purchase').disabled, true);
  assert.equal(button('Collect pending balance').disabled, false);
});

test('Finance: summary, purchases, outstanding balance and a filtered, paged payment history, all as the API sends them', async () => {
  const pages = [];
  const transfer = historyRow({ id: 'transfer', sale_id: 'additional-sale', purchase_kind: 'ADDITIONAL', purchase_reference: 'Q-000020',
    payment_type: 'ADDITIONAL', amount: '400', classes: '8', created_at: '2026-11-13T09:15:00+00:00', payment_date: '2026-11-12',
    recorded_by: { id: 'mentor-1', name: 'Meera Mentor' }, transaction_reference: 'UTR-77', proof_name: 'transfer.png',
    proof_url: '/api/sales/purchases/additional-sale/payments/transfer/proof/' });
  const stripe = historyRow({ method: 'STRIPE', method_label: 'Stripe', transaction_reference: '', stripe_payment_intent: 'pi_123', proof_url: null, proof_name: '' });
  serve({
    [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(),
    [`GET ${FINANCE}`]: financeOverview({
      summary: { purchased_classes: '30', paid_classes: '18', pending_classes: '12', total_amount: '1500', paid_amount: '900', pending_amount: '600',
        collectible_amount: '600', autopay_amount: '0', class_quota: '10', classes_not_credited: '8', refunded_amount: '0' },
      purchases: [financeRow(), financeRow({ id: 'additional-sale', kind: 'ADDITIONAL', created_at: '2026-11-13T06:30:00+00:00', enrolled_at: null,
        quote_reference: 'Q-000020', syllabus: 'Grade 7 CBSE', plan_type: 'BRIDGE_COURSE', full_course: true, classes: '20', paid_classes: '8',
        outstanding_classes: '12', package_amount: '1000', paid_amount: '400', outstanding_amount: '600', fully_paid: false,
        payment_status: 'PARTIALLY_PAID', can_collect: true })],
      can_collect: true }),
    [`GET ${STUDENT_PAYMENTS}`]: ({ params }) => { pages.push(params); return ok(paymentsPage([transfer, stripe], { count: 12, page: params.page })); },
  });
  await open(financePath, BUYING_MENTOR);
  assert.match(bodyText(), /Total classes purchased30.*Paid classes18Class quota 10 · 8 paid after enrollment, recorded money only.*Pending classes12.*Total amountAED 1,500.*Paid amountAED 900.*Pending amountAED 600/);
  assert.match(bodyText(), /Additional purchase20 classes · Nov 13, 2026.*Q-000020.*Grade 7 CBSE · Full Bridge Course.*AED 1,000.*AED 400.*AED 600.*Partially paid/);
  assert.match(bodyText(), /Outstanding balanceAED 600Q-000020 · Additional purchaseAED 600/);
  assert.match(bodyText(), /No AutoPay agreements/);
  assert.match(bodyText(), /Nov 12, 2026Recorded by Meera MentorAdditional purchaseQ-000020AED 4008 classesAccount TransferUTR-77Received/);
  assert.match(bodyText(), /pi_123/);
  assert.ok(button('Download receipt transfer.png'), 'a received payment’s receipt downloads');
  assert.deepEqual(pages.at(-1), { page: 1, page_size: 10 });
  await choose('Status', 'Received');
  assert.deepEqual(pages.at(-1), { page: 1, page_size: 10, status: 'SUCCEEDED' });
  await choose('Method', 'Account Transfer');
  assert.deepEqual(pages.at(-1), { page: 1, page_size: 10, status: 'SUCCEEDED', method: 'TRANSFER' });
  await choose('Purchase', 'Q-000020 · Additional purchase');
  assert.deepEqual(pages.at(-1), { page: 1, page_size: 10, status: 'SUCCEEDED', method: 'TRANSFER', sale: 'additional-sale' });
  await click(button('Next'));
  assert.equal(pages.at(-1).page, 2);
  await click(button('Clear'));
  assert.deepEqual(pages.at(-1), { page: 1, page_size: 10 });
});

test('Finance: a direct payment is recorded on the chosen purchase with its receipt, reference and confirmation', async () => {
  let posted;
  const unpaid = financeRow({ paid_classes: '6', outstanding_classes: '4', paid_amount: '300', outstanding_amount: '200', fully_paid: false,
    payment_status: 'PARTIALLY_PAID', can_collect: true });
  const initialState = (extra = {}) => purchaseState({ sale: { id: 'initial-sale', kind: 'NEW', created_at: '2026-11-09T06:30:00+00:00',
    enrolled_at: '2026-11-09T06:30:00+00:00', created_by: BALA }, purchase: { id: 'initial-purchase', collection_mode: 'PARTIAL' },
  quote: saleQuote({ id: QUOTE_ID, reference: 'Q-000007' }), payment_status: 'PARTIALLY_PAID', payments: [historyRow({ classes: '6' })],
  totals: { purchased_classes: '10', paid_classes: '6', unpaid_classes: '4', package_amount: '500', paid_amount: '300', outstanding_amount: '200',
    fully_paid: false, classes_not_credited: '0' }, ...extra });
  serve({
    [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(),
    [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([historyRow({ classes: '6' })]),
    [`GET ${FINANCE}`]: financeOverview({ can_collect: true, purchases: [unpaid, financeRow({ id: 'additional-sale', kind: 'ADDITIONAL', quote_reference: 'Q-000020',
      paid_amount: '0', outstanding_amount: '333', outstanding_classes: '10', paid_classes: '0', fully_paid: false, payment_status: 'UNPAID', can_collect: true })] }),
    [`GET ${INITIAL_PURCHASE}`]: initialState(),
    [`GET ${INITIAL_PURCHASE}amount/`]: ({ params }) => { assert.equal(params.classes, '4'); return ok({ amount: '200', classes: '4', currency: 'AED',
      package_amount: '500', remaining_amount: '0', remaining_classes: '0' }); },
    [`POST ${INITIAL_PURCHASE}payments/`]: ({ data }) => {
      posted = data;
      const received = historyRow({ id: 'balance', amount: '200', classes: '4', payment_type: 'BALANCE', classes_credited: false,
        transaction_reference: 'UTR-9', recorded_by: { id: 'mentor-1', name: 'Meera Mentor' } });
      return ok({ payment: received, state: initialState({ payment_status: 'PAID', can_collect: false, payments: [historyRow({ classes: '6' }), received],
        totals: { purchased_classes: '10', paid_classes: '10', unpaid_classes: '0', package_amount: '500', paid_amount: '500', outstanding_amount: '0',
          fully_paid: true, classes_not_credited: '4' } }) });
    },
  });
  await open(financePath, BUYING_MENTOR);
  // Two purchases owe money: the mentor chooses which one the payment is for.
  await click(button('Add direct payment'));
  assert.match(clean(topDialog().textContent), /Choose the purchase this payment is for.*Q-000007 · Initial enrollment.*AED 200 outstanding.*Q-000020 · Additional purchase.*AED 333 outstanding/);
  assert.equal(button('Continue', topDialog()).disabled, true);
  await click([...topDialog().querySelectorAll('input[type="radio"]')][0]);
  await click(button('Continue', topDialog()));
  await waitForAmount();
  assert.match(bodyText(), /Initial enrollmentPartially paid.*Enrolled on Nov 9, 2026 for Arjun · EDP00018 · SA-000101.*Collect remaining balance/);
  assert.match(bodyText(), /Amount payable: AED 200 · AED 0 remaining after it/);
  assert.equal(input('received-amount').value, '200');
  assert.equal(button('Confirm received payment').disabled, true, 'a receipt and the confirmation first');
  await typeInto(input('payment-date'), '2026-11-10');
  await typeInto(input('transaction-reference'), 'UTR-9');
  const receipt = new File(['test PNG bytes'], 'receipt.png', { type: 'image/png' });
  Object.defineProperty(input('payment-proof'), 'files', { configurable: true, value: [receipt] });
  await fire(input('payment-proof'), new window.Event('change', { bubbles: true }));
  assert.equal(button('Confirm received payment').disabled, true);
  await click(checkbox('actually been received'));
  await fire(button('Confirm received payment').closest('form'), new window.Event('submit', { bubbles: true, cancelable: true }));
  assert.equal(topDialog(), undefined, 'a received payment is recorded without a Stripe review');
  assert.deepEqual(Object.fromEntries([...posted.entries()].filter(([key]) => !['request_id', 'proof'].includes(key))), {
    method: 'TRANSFER', classes: '4', amount: '200', payment_date: '2026-11-10', received_confirmed: 'true', transaction_reference: 'UTR-9' });
  assert.equal(posted.get('proof').name, 'receipt.png');
  assert.match(posted.get('request_id'), /^[0-9a-f-]{36}$/);
  assert.match(bodyText(), /Initial enrollmentCompleted.*Payments collected after enrollment record money only: 4 paid classes of this purchase are not added/);
  assert.equal(button('Confirm received payment'), undefined);
  assert.match(bodyText(), /Payment history.*AED 200/);
});

const FINANCE_ADMIN = { id: 'admin', role: 'ADMIN', permissions: ['accounts.view_all_students', 'accounts.manage_initial_sales', 'accounts.create_additional_purchases'] };
const scheduled = (position, extra = {}) => ({ id: `row-${position}`, position, classes: '2', amount: '100', due_at: null, paid_at: null, status: 'SCHEDULED',
  method_label: null, reference: null, failure_code: null, failure_message: null, invoice_url: null, ...extra });
const firstPaid = (extra = {}) => scheduled(0, { status: 'PAID', paid_at: '2026-11-01T06:00:00+00:00', method_label: 'Stripe', reference: 'pi_first', ...extra });
const emi = (position, due, extra = {}) => scheduled(position, { due_at: due, method_label: extra.status ? 'Stripe · Autopay' : null, ...extra });
const agreementOf = (id, extra = {}) => ({ id, sale_id: 'initial-sale', purchase_kind: 'NEW', reference: 'Q-000007', status: 'ACTIVE', attention_status: null,
  billing_timezone: 'Asia/Dubai', next_collection_at: '2026-12-10T05:00:00+00:00', package_amount: '500', paid_amount: '250', remaining_amount: '250',
  installments_total: 4, installments_paid: 2, card_brand: 'visa', card_last4: '4242', cancelled_at: null, ...extra });
const autopayAgreements = () => [
  agreementOf('aaaaaaaa-1111-4111-8111-111111111111', { attention_status: 'FAILED', schedule: [firstPaid(),
    emi(1, '2026-11-10T05:00:00+00:00', { classes: '3', amount: '150', status: 'PAID', paid_at: '2026-11-10T05:02:00+00:00', reference: 'EDP-1',
      invoice_url: 'https://invoice.stripe.com/i/paid-1' }),
    emi(2, '2026-12-10T05:00:00+00:00', { classes: '3', amount: '150', status: 'FAILED', reference: 'EDP-2', failure_code: 'insufficient_funds' }),
    emi(3, '2027-01-10T05:00:00+00:00')] }),
  agreementOf('bbbbbbbb-2222-4222-8222-222222222222', { sale_id: 'additional-sale', purchase_kind: 'ADDITIONAL', reference: 'Q-000020', status: 'COMPLETED',
    next_collection_at: null, package_amount: '300', paid_amount: '300', remaining_amount: '0', installments_total: 2, installments_paid: 2,
    schedule: [firstPaid({ reference: 'pi_second' }), emi(1, '2026-11-12T05:00:00+00:00', { amount: '200', status: 'PAID', paid_at: '2026-11-12T05:01:00+00:00',
      reference: 'EDP-7', invoice_url: 'https://invoice.stripe.com/i/paid-2' })] }),
  agreementOf('cccccccc-3333-4333-8333-333333333333', { reference: 'Q-000031', status: 'CANCELLED', cancelled_at: '2026-11-05T06:00:00+00:00',
    attention_status: 'REQUIRES_CUSTOMER_ACTION', paid_amount: '100', remaining_amount: '400', installments_paid: 1, schedule: [firstPaid(),
      emi(1, '2026-11-04T05:00:00+00:00', { status: 'REQUIRES_CUSTOMER_ACTION', reference: 'EDP-3', failure_code: 'authentication_required' }),
      emi(2, '2026-12-04T05:00:00+00:00', { status: 'VOID', reference: 'EDP-4' }), emi(3, '2027-01-04T05:00:00+00:00', { status: 'CANCELLED', method_label: null })] }),
  agreementOf('dddddddd-4444-4444-8444-444444444444', { reference: 'Q-000040', paid_amount: '100', remaining_amount: '400', installments_paid: 1,
    schedule: [firstPaid(), emi(1, '2026-12-10T05:00:00+00:00'), emi(2, '2027-01-10T05:00:00+00:00'), emi(3, '2027-02-10T05:00:00+00:00')] }),
];
const agreementToggles = () => [...document.querySelectorAll('ul[aria-label="AutoPay agreements"] button[aria-expanded]')];
const agreementPanels = () => [...document.querySelectorAll('[role="region"][aria-labelledby]')];
const panelRows = (panel) => [...panel.querySelectorAll('tbody tr')].map((row) => clean(row.textContent));

test('Finance: each AutoPay agreement opens on its own, with its figures, EMI schedule, failure reasons and paid invoices', async () => {
  serve({ [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(), [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([]),
    [`GET ${FINANCE}`]: financeOverview() });
  await open(financePath, BUYING_MENTOR);
  assert.match(bodyText(), /AutoPay agreements0 agreementsNo AutoPay agreements/);
  await mounted.pop().unmount();

  serve({ [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(), [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([]),
    [`GET ${FINANCE}`]: financeOverview({ autopay: autopayAgreements() }) });
  await open(financePath, BUYING_MENTOR);
  // Collapsed: which agreement, for which purchase, and its state -- nothing more.
  assert.match(bodyText(), /AutoPay agreements4 agreements.*Agreement aaaaaaaaInitial enrollmentQ-000007Failed.*Agreement bbbbbbbbAdditional purchaseQ-000020Completed.*Agreement ccccccccInitial enrollmentQ-000031Cancelled.*Agreement ddddddddInitial enrollmentQ-000040Active/);
  assert.deepEqual(agreementToggles().map((toggle) => toggle.getAttribute('aria-expanded')), ['false', 'false', 'false', 'false']);
  assert.equal(agreementPanels().length, 0);
  assert.equal(bodyText().includes('EMI schedule'), false);

  await click(agreementToggles()[0]);
  const [failing] = agreementPanels();
  assert.equal(agreementToggles()[0].getAttribute('aria-controls'), failing.id);
  assert.match(clean(failing.textContent), /Total agreement amountAED 500Installment amountAED 100 – AED 150First payment AED 100Total installments4First payment \+ 3 EMIsPaid installments2Remaining installments2Next collectionDec 10, 2026, 9:00 AM GMT\+4Remaining amountAED 250CardVisa ···· 4242/);
  assert.match(clean(failing.textContent), /Payment progressAED 250 of AED 500 paid · 50%/);
  assert.equal(failing.querySelector('[role="progressbar"]').getAttribute('aria-valuenow'), '50');
  assert.deepEqual(panelRows(failing), [
    '1First payment2 classesAED 100At checkoutPaid Nov 1, 2026PaidStripepi_first—',
    '2EMI 13 classesAED 150Nov 10, 2026Paid Nov 10, 2026PaidStripe · AutopayEDP-1',
    '3EMI 23 classesAED 150Dec 10, 2026FailedInsufficient fundsStripe · AutopayEDP-2—',
    '4EMI 32 classesAED 100Jan 10, 2027Pending——',
  ]);
  const invoices = [...failing.querySelectorAll('a')];
  assert.deepEqual(invoices.map((a) => [a.getAttribute('href'), a.target, a.rel, a.getAttribute('aria-label')]),
    [['https://invoice.stripe.com/i/paid-1', '_blank', 'noopener noreferrer', 'Open invoice EDP-1 in a new tab']], 'only a paid installment has a receipt');
  assert.deepEqual(agreementToggles().map((toggle) => toggle.getAttribute('aria-expanded')), ['true', 'false', 'false', 'false']);

  // Opening another leaves the first as it was; closing the first leaves the other open.
  await click(agreementToggles()[2]);
  assert.equal(agreementPanels().length, 2);
  const cancelled = agreementPanels()[1];
  // Cancelled before cancellations were recorded: its date stays, no next collection; nothing was recorded on who or why.
  // Its unpaid EMIs are not collected; one cancelled with it keeps its own status.
  assert.match(clean(cancelled.textContent), /^AutoPay cancelledNo further automatic collectionsCancelled onNov 5, 2026, 10:00 AM GMT\+4Cancelled by—Source—Reason—Not collected: EMI 1 \(AED 100\), EMI 2 \(AED 100\)Total agreement amount/);
  assert.match(clean(cancelled.textContent), /Remaining installments22 not collectedNext collectionNone, AutoPay cancelled/);
  assert.deepEqual(panelRows(cancelled).slice(1), [
    '2EMI 12 classesAED 100Nov 4, 2026Not collectedAuthentication requiredStripe · AutopayEDP-3—',
    '3EMI 22 classesAED 100Dec 4, 2026Not collectedInvoice voided in StripeStripe · AutopayEDP-4—',
    '4EMI 32 classesAED 100Jan 4, 2027Cancelled——',
  ]);
  assert.match(clean(agreementPanels()[0].textContent), /Insufficient funds/);
  assert.equal(clean(agreementPanels()[0].textContent).includes('Invoice voided'), false);
  await click(agreementToggles()[0]);
  assert.deepEqual(agreementPanels().map((panel) => panel.id), [cancelled.id]);
  assert.deepEqual(agreementToggles().map((toggle) => toggle.getAttribute('aria-expanded')), ['false', 'false', 'true', 'false']);
  await mounted.pop().unmount();

  // An administrator reads the same agreements; a completed one is fully paid with its invoice.
  await open(financePath, FINANCE_ADMIN);
  await click(agreementToggles()[1]);
  const [completed] = agreementPanels();
  assert.match(clean(completed.textContent), /Next collectionNone, fully paid.*AED 300 of AED 300 paid · 100%/);
  assert.equal(completed.querySelector('a').getAttribute('href'), 'https://invoice.stripe.com/i/paid-2');
  assert.equal(calls('GET', FINANCE).length, 3, 'the schedule comes with the finance overview; opening fetches nothing');
});

// Collecting, EMI 1 and 2 failed with their invoices open, EMI 3's invoice a draft: an administrator may cancel it or convert it
// (backend student_finance autopay_brief cancel_allowed, convert_allowed).
const activeBrief = (extra = {}) => agreementOf(AGREEMENT_ID, { reference: 'Q-000050', status: 'ACTIVE', attention_status: 'FAILED',
  next_collection_at: '2027-03-10T06:00:00+00:00', paid_amount: '100', remaining_amount: '400', installments_paid: 1, cancelled_at: null,
  cancelled_by: null, cancellation_source: null, cancellation_reason: null, cancellation: null, conversion: null,
  cancel_allowed: true, convert_allowed: true, manual_payment: false, unpaid_installments: 3, unpaid_amount: '400',
  schedule: [firstPaid({ stripe_invoice_status: null, awaiting_manual_payment: false }),
    emi(1, '2027-01-10T06:00:00+00:00', { classes: '3', amount: '150', status: 'FAILED', reference: 'EDP-1', failure_code: 'insufficient_funds',
      stripe_invoice_status: 'open' }),
    emi(2, '2027-02-10T06:00:00+00:00', { classes: '3', amount: '150', status: 'FAILED', reference: 'EDP-2', failure_code: 'insufficient_funds',
      stripe_invoice_status: 'open' }),
    emi(3, '2027-03-10T06:00:00+00:00', { stripe_invoice_status: 'draft' })], ...extra });
// Cancelled by an administrator at the parent's request: every open invoice voided (EMI 1 and 2), EMI 3's draft paused
// (sales.billing cancel_agreement). Nothing collects the unpaid EMIs; an administrator may still convert it.
const cancelledBrief = (extra = {}) => activeBrief({ status: 'CANCELLED', attention_status: null, next_collection_at: null,
  cancelled_at: '2026-11-13T06:00:04+00:00', cancelled_by: 'Asha Admin', cancellation_source: 'PARENT_REQUEST', cancellation_reason: CANCEL_REASON,
  cancellation: changeOf(), cancel_allowed: false, convert_allowed: true,
  schedule: activeBrief().schedule.map((row) => ([1, 2].includes(row.position) ? { ...row, status: 'VOID', stripe_invoice_status: 'void',
    failure_code: row.position === 1 ? 'insufficient_funds' : null } : row)), ...extra });
// Converted to ordinary payment instead (sales.billing convert_agreement): the same invoices voided and paused, each unpaid EMI paid by
// hand, and EMI 1, the earliest, the one Add Payment may collect now (schedule_row can_add_payment).
const convertedBrief = (extra = {}) => cancelledBrief({ status: 'CONVERTED', cancellation_source: 'ADMIN', cancellation_reason: CONVERT_REASON,
  cancellation: null, conversion: conversionOf(), cancel_allowed: false, convert_allowed: false, manual_payment: true,
  schedule: cancelledBrief().schedule.map((row) => (row.position ? { ...row, awaiting_manual_payment: true, can_add_payment: row.position === 1 } : row)),
  ...extra });
// The Finance tab with one agreement, its purchase owed AED 400 (sales.student_finance finance).
const briefFinance = (brief, extra = {}) => financeOverview({ autopay: [brief], can_manage_autopay: false, purchases: [financeRow({ paid_classes: '2',
  outstanding_classes: '8', paid_amount: '100', outstanding_amount: '400', fully_paid: false,
  payment_status: brief.cancelled_at ? 'PARTIALLY_PAID' : 'AUTOPAY', autopay_status: brief.status })],
summary: { ...financeOverview().summary, paid_classes: '2', pending_classes: '8', paid_amount: '100', pending_amount: '400' }, ...extra });
const managed = (brief) => briefFinance(brief, { can_manage_autopay: true });
/** The Finance tab answered with `overview` (or what a function returns when it is read), and any other answers. */
const serveFinance = (overview, extra = {}) => serve({ [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(),
  [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([]), [`GET ${FINANCE}`]: () => ok(typeof overview === 'function' ? overview() : overview), ...extra });
/** Open the Finance tab and its first agreement; its panel. */
async function openAgreement(user) {
  await open(financePath, user);
  await click(agreementToggles()[0]);
  return agreementPanels()[0];
}
const offered = (panel) => ['Cancel AutoPay', 'Convert to Ordinary Payment'].filter((name) => button(name, panel));
const unpaidEmis = () => [...topDialog().querySelectorAll('ul[aria-label="Unpaid EMIs"] li')].map((li) => clean(li.textContent));
const openInvoices = () => [...topDialog().querySelectorAll('ul[aria-label="Open invoices"] li')].map((li) => clean(li.textContent));
const confirmation = () => clean(checkbox('I confirm that').closest('label').textContent);
const PREVIEW_EMIS = ['EMI 1 · due Jan 10, 2027 · 3 classesStripe invoice openAED 150Failed', 'EMI 2 · due Feb 10, 2027 · 3 classesStripe invoice openAED 150Failed',
  'EMI 3 · due Mar 10, 2027 · 2 classesAED 100Pending'];

test('Finance: a cancelled AutoPay shows who cancelled it, when and why, and that nothing collects its unpaid EMIs -- to a mentor as to an administrator', async () => {
  const seen = [];
  for (const user of [BUYING_MENTOR, FINANCE_ADMIN]) {
    serveFinance(briefFinance(cancelledBrief(), { can_manage_autopay: user === FINANCE_ADMIN }),
      { [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([historyRow({ classes: '2', amount: '100' })]) });
    await open(financePath, user);
    assert.match(bodyText(), /Agreement eeeeeeeeInitial enrollmentQ-000050Cancelled/);
    assert.equal(bodyText().includes('Manual payment'), false, 'a cancelled AutoPay is not collected by hand');
    await click(agreementToggles()[0]);
    const [panel] = agreementPanels();
    const section = clean(panel.querySelector('section[aria-label="AutoPay cancellation"]').textContent);
    assert.equal(section, 'AutoPay cancelledNo further automatic collectionsCancelled onNov 13, 2026, 10:00 AM GMT+4Cancelled byAsha AdminSourceParent’s request'
      + `Unpaid EMIs3 · AED 400Reason${CANCEL_REASON}Not collected: EMI 1 (AED 150), EMI 2 (AED 150), EMI 3 (AED 100)`
      + 'At Stripe: EDP-1 (EMI 1), EDP-2 (EMI 2) voided · in_3 (EMI 3) draft paused');
    assert.match(clean(panel.textContent), /Remaining installments33 not collectedNext collectionNone, AutoPay cancelledRemaining amountAED 400/);
    assert.deepEqual(panelRows(panel), [
      '1First payment2 classesAED 100At checkoutPaid Nov 1, 2026PaidStripepi_first—',
      '2EMI 13 classesAED 150Jan 10, 2027Not collectedInsufficient fundsStripe · AutopayEDP-1—',
      '3EMI 23 classesAED 150Feb 10, 2027Not collectedInvoice voided in StripeStripe · AutopayEDP-2—',
      '4EMI 32 classesAED 100Mar 10, 2027Not collected——',
    ]);
    assert.equal(panel.querySelectorAll('a').length, 0, 'an unpaid invoice’s payment page stays on the enquiry, for administrators');
    // Nothing collects it here; an administrator may still convert it, a mentor reads it without that.
    assert.deepEqual([...panel.querySelectorAll('button')].map((element) => clean(element.textContent)), user === FINANCE_ADMIN ? ['Convert to Ordinary Payment'] : []);
    assert.match(bodyText(), /Outstanding balanceAED 400Q-000007 · Initial enrollmentAED 400(?! · on AutoPay)/);
    seen.push(`${section}|${panelRows(panel).join('|')}`);
    await mounted.pop().unmount();
  }
  assert.equal(seen[0], seen[1], 'the mentor reads what an administrator reads');

  // Still waiting for Stripe to confirm: nothing is cancelled yet, and the request is shown as such.
  const waiting = agreementOf('ffffffff-6666-4666-8666-666666666666', { reference: 'Q-000060', paid_amount: '100', remaining_amount: '400',
    installments_paid: 1, manual_payment: false, unpaid_installments: 3, unpaid_amount: '400',
    cancellation: changeOf({ status: 'SUBMITTING', completed_at: null, message: 'Stripe did not respond; the cancellation will be retried.',
      voided_invoices: [], left_open_invoices: [], paused_draft_invoices: [] }),
    schedule: [firstPaid(), emi(1, '2026-12-10T05:00:00+00:00'), emi(2, '2027-01-10T05:00:00+00:00'), emi(3, '2027-02-10T05:00:00+00:00')] });
  serveFinance(financeOverview({ autopay: [waiting] }));
  const panel = await openAgreement(BUYING_MENTOR);
  assert.match(clean(panel.querySelector('[role="status"]').textContent), new RegExp('^Cancellation waiting for Stripe to confirmRequested by Asha Admin on '
    + `Nov 13, 2026, 10:00 AM GMT\\+4 · Parent’s requestReason: ${CANCEL_REASON.replace('.', '\\.')}AutoPay stays as it is until Stripe confirms`));
  assert.match(clean(panel.textContent), /Remaining installments3Next collectionDec 10, 2026, 9:00 AM GMT\+4/);
  assert.equal(Boolean(panel.querySelector('section[aria-label="AutoPay cancellation"]')), false);
  assert.deepEqual(panelRows(panel).map((row) => /Manual payment|Not collected/.test(row)), [false, false, false, false]);
});

test('Finance: a purchase’s AutoPay, once stopped, says nothing more is collected automatically; once converted, which EMIs are paid by hand', async () => {
  const purchase = (brief) => purchaseState({ sale: { id: 'initial-sale', kind: 'NEW', created_at: '2026-11-09T06:30:00+00:00',
    enrolled_at: '2026-11-09T06:30:00+00:00', created_by: BALA }, quote: saleQuote({ id: QUOTE_ID, reference: 'Q-000050' }),
  payment_status: 'PARTIALLY_PAID', can_collect: false, autopay: brief,
  totals: { purchased_classes: '10', paid_classes: '2', unpaid_classes: '8', package_amount: '500', paid_amount: '100', outstanding_amount: '400',
    fully_paid: false, classes_not_credited: '0' } });
  for (const [brief, expected] of [
    [cancelledBrief(), /Q-000050 · 1 of 4 payments madeCancelled 13 Nov 2026, 10:00 · AED 400 remaining · visa ···· 4242No further automatic collections · 3 unpaid EMIs \(AED 400\)cancelled/],
    [convertedBrief(), new RegExp('Q-000050 · 1 of 4 payments madeConverted 13 Nov 2026, 10:00 · AED 400 remaining · visa ···· 4242No further automatic collections · '
      + '3 unpaid EMIs \\(AED 400\\) · manual payment: EMI 1 \\(AED 150\\), EMI 2 \\(AED 150\\), EMI 3 \\(AED 100\\)converted')],
  ]) {
    serveFinance(briefFinance(brief), { [`GET ${INITIAL_PURCHASE}`]: purchase(brief) });
    await open(financePath, BUYING_MENTOR);
    const [details] = [...document.querySelectorAll('button')].filter((element) => clean(element.textContent) === 'View details');
    await click(details);
    assert.match(bodyText(), expected);
    await mounted.pop().unmount();
  }
});

/** The note under Quick actions, which says why nothing can be collected. */
const quickNote = () => clean([...document.querySelectorAll('[data-slot="card"]')]
  .find((card) => clean(card.querySelector('h2')?.textContent) === 'Quick actions')?.querySelector('p')?.textContent);
const NOTHING_TO_COLLECT = 'Nothing can be collected now: every purchase is paid, on AutoPay or awaiting its payment link.';

test('Finance: Quick actions say what a stopped AutoPay left unpaid and how it is collected now; otherwise their note is as before', async () => {
  const owing = (extra) => financeRow({ paid_classes: '2', outstanding_classes: '8', paid_amount: '100', outstanding_amount: '400', fully_paid: false, ...extra });
  const uncollected = 'It isn’t collected unless an administrator converts the AutoPay to ordinary payment; see AutoPay agreements.';
  for (const [overview, note] of [
    // Cancelled with AED 400 unpaid: owed, and nothing collects it until the AutoPay is converted.
    [briefFinance(cancelledBrief()), `Still unpaid after AutoPay was cancelled: Q-000007 (AED 400). ${uncollected}`],
    [financeOverview({ purchases: [owing({ payment_status: 'PARTIALLY_PAID', autopay_status: 'CANCELLED' }),
      owing({ id: 'extra-sale', kind: 'ADDITIONAL', quote_reference: 'Q-000008', outstanding_amount: '250', payment_status: 'UNPAID', autopay_status: 'CANCELLED' })] }),
    `Still unpaid after AutoPay was cancelled: Q-000007 (AED 400), Q-000008 (AED 250). ${uncollected}`],
    // Converted: its EMIs are collected with Add Payment, in AutoPay agreements.
    [briefFinance(convertedBrief()), 'Converted to ordinary payment, still unpaid: Q-000007 (AED 400). Collect its EMIs one at a time with Add Payment, in AutoPay agreements.'],
    // Still on AutoPay -- as while a change waits for Stripe --, awaiting its payment link, or stopped but since paid in full: as before.
    [financeOverview({ purchases: [owing({ payment_status: 'AUTOPAY', autopay_status: 'ACTIVE' })] }), NOTHING_TO_COLLECT],
    [financeOverview({ purchases: [owing({ payment_status: 'LINK_PENDING', link_pending: true })] }), NOTHING_TO_COLLECT],
    [financeOverview({ autopay: [cancelledBrief({ unpaid_installments: 0, unpaid_amount: '0' })], purchases: [financeRow({ autopay_status: 'CANCELLED' })] }), NOTHING_TO_COLLECT],
    [financeOverview({ autopay: [convertedBrief({ manual_payment: false, unpaid_installments: 0, unpaid_amount: '0' })],
      purchases: [financeRow({ autopay_status: 'CONVERTED' })] }), NOTHING_TO_COLLECT],
  ]) {
    serveFinance(overview);
    await open(financePath, BUYING_MENTOR);
    assert.equal(quickNote(), note);
    assert.deepEqual(['Collect pending balance', 'Add direct payment'].map((name) => button(name).disabled), [true, true], 'collecting a purchase is unchanged');
    await mounted.pop().unmount();
  }
});

test('Finance: Cancel AutoPay and Convert to Ordinary Payment are an administrator’s, offered only while the agreement allows each; a mentor reads it without them', async () => {
  for (const [brief, expected] of [
    [activeBrief(), ['Cancel AutoPay', 'Convert to Ordinary Payment']],
    [cancelledBrief(), ['Convert to Ordinary Payment']],
    // A change waiting for Stripe, the first payment not verified yet, or every EMI paid (autopay_brief): neither.
    [activeBrief({ cancel_allowed: false, convert_allowed: false }), []],
    [convertedBrief(), []],
  ]) {
    for (const [user, manage] of [[FINANCE_ADMIN, true], [BUYING_MENTOR, false]]) {
      serveFinance(briefFinance(brief, { can_manage_autopay: manage }));
      await open(financePath, user);
      assert.deepEqual(offered(document.body), [], 'nothing until the agreement is opened');
      await click(agreementToggles()[0]);
      assert.deepEqual(offered(agreementPanels()[0]), manage ? expected : [], `${user.role} · ${brief.status}`);
      await mounted.pop().unmount();
    }
  }
  // Who manages AutoPay is the API's to say (can_manage_autopay): without it, an agreement that allows both offers neither.
  serveFinance(briefFinance(activeBrief(), { can_manage_autopay: false }));
  await openAgreement(FINANCE_ADMIN);
  assert.deepEqual(offered(agreementPanels()[0]), []);
  assert.equal(globalThis.__salesApi.calls.some((entry) => entry.url.startsWith('/api/sales/autopay/')), false, 'nothing is read before an action is chosen');
});

test('Finance · Cancel AutoPay: the dialog shows what cancelling would do, voids every open invoice after one confirmation, and sends them all in one request', async () => {
  let posted = null;
  let current = managed(activeBrief());
  serveFinance(() => current, { [`GET ${CANCEL_URL}`]: cancelPreview(),
    [`POST ${CANCEL_URL}`]: ({ data }) => { posted = data; current = managed(cancelledBrief()); return ok(adminSale(cancelledAgreement())); } });
  const panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Cancel AutoPay', panel));
  assert.equal(calls('GET', CANCEL_URL).length, 1, 'opening reads what cancelling would do');
  assert.equal(calls('POST', CANCEL_URL).length, 0, 'reading changes nothing');
  assert.match(dialogText(), /^Cancel AutoPayStops every future AutoPay collection for this purchase\. Paid EMIs, payments and classes stay exactly as they are\./);
  // The unpaid EMIs, each with its due date (billing timezone), classes, amount and status, their total, and what cancelling means for them.
  assert.deepEqual(unpaidEmis(), PREVIEW_EMIS);
  assert.match(dialogText(), /Total outstanding · 3 EMIsAED 400Once cancelled, none of these is collected: not automatically, and not with Add Payment\. Converting AutoPay to ordinary payment later collects them\./);
  assert.match(dialogText(), /Stripe collection to stopSubscription schedule sub_sched_testactiveSubscription sub_testactiveStripe is asked to cancel each one\. AutoPay is recorded as cancelled only once Stripe confirms it\./);
  // Every open invoice is voided: each one listed, none to choose or leave out.
  assert.match(dialogText(), /Open invoices to void \(2\)The parent can still pay these on Stripe\. Every open invoice is voided, so none stays payable; a voided invoice can never be paid again\./);
  assert.deepEqual(openInvoices(), ['Invoice EDP-1 · EMI 1 · AED 150 · openView invoice', 'Invoice EDP-2 · EMI 2 · AED 150 · openView invoice']);
  assert.equal(topDialog().querySelectorAll('ul[aria-label="Open invoices"] input').length, 0);
  const page = topDialog().querySelector('a[href="https://invoice.stripe.com/i/1"]');
  assert.deepEqual([page.target, page.rel, page.getAttribute('aria-label')], ['_blank', 'noopener noreferrer', 'Open invoice EDP-1 in a new tab']);
  assert.match(dialogText(), /Draft invoicesPaused when AutoPay is cancelled, so Stripe never finalizes or charges them\.Invoice in_3 · EMI 3 · AED 100/);
  // Who asked for it: a visible heading names the choice, and the administrator's own decision starts selected.
  const sourceGroup = topDialog().querySelector('[role="radiogroup"]');
  assert.equal(clean(topDialog().querySelector(`[id="${sourceGroup.getAttribute('aria-labelledby')}"]`)?.textContent ?? ''), 'Requested by');
  assert.deepEqual([...sourceGroup.querySelectorAll('input[type="radio"]')].map((element) => [clean(element.parentElement.textContent), element.checked]),
    [['Administrator decision', true], ['Parent’s request', false]]);
  assert.equal(button('Keep AutoPay', topDialog()).disabled, false);

  const confirm = () => button('Cancel AutoPay', topDialog());
  assert.equal(confirm().disabled, true, 'a reason is required');
  await click(radio('Parent’s request'));
  await typeText(input('cancel-reason'), '  too   short ');
  assert.equal(confirm().disabled, true, 'at least 10 characters once spaces are collapsed');
  await typeText(input('cancel-reason'), CANCEL_REASON);
  assert.equal(confirm().disabled, true, 'voiding every open invoice is confirmed first');
  assert.equal(confirmation(), 'I confirm that all 2 open invoices (EDP-1, EDP-2) are voided permanently. The parent can no longer pay them on Stripe.');
  await click(checkbox('I confirm that'));
  assert.equal(confirm().disabled, false);
  const reads = calls('GET', FINANCE).length;
  await click(confirm());

  assert.equal(calls('POST', CANCEL_URL).length, 1);
  const { request_id: requestId, ...rest } = posted;
  assert.match(requestId, UUID);
  assert.deepEqual(rest, { reason: CANCEL_REASON, source: 'PARENT_REQUEST', void_invoice_ids: ['in_1', 'in_2'] }, 'every open invoice, as reviewed');
  assert.equal(Boolean(topDialog()), false, 'the dialog closes once Stripe confirmed');
  assert.equal(calls('GET', FINANCE).length, reads + 1, 'the Finance tab is read again');
  // Cancelled: who, when and why, nothing collected; converting it is still possible, cancelling again is not.
  const [after] = agreementPanels();
  assert.match(clean(after.querySelector('section[aria-label="AutoPay cancellation"]').textContent),
    /^AutoPay cancelled.*Cancelled byAsha Admin.*Not collected: EMI 1 \(AED 150\), EMI 2 \(AED 150\), EMI 3 \(AED 100\)/);
  assert.deepEqual(offered(after), ['Convert to Ordinary Payment']);
  assert.match(clean(after.textContent), /Next collectionNone, AutoPay cancelled/);
});

test('Finance · Cancel AutoPay: while Stripe has not confirmed, Try again sends exactly the same request until it is done', async () => {
  const posts = [];
  const answers = [() => fail(503, { error: 'STRIPE_UNAVAILABLE', message: NOT_CONFIRMED }),
    () => Promise.reject(new Error('Network Error')), () => ok(adminSale(cancelledAgreement()))];
  let current = managed(activeBrief());
  serveFinance(() => current, { [`GET ${CANCEL_URL}`]: cancelPreview(),
    [`POST ${CANCEL_URL}`]: ({ data }) => { posts.push(data); if (posts.length === 3) current = managed(cancelledBrief()); return answers[posts.length - 1](); } });
  const panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Cancel AutoPay', panel));
  await typeText(input('cancel-reason'), CANCEL_REASON);
  await click(checkbox('I confirm that'));
  await click(button('Cancel AutoPay', topDialog()));
  const waiting = () => clean(topDialog().querySelector('[role="status"]')?.textContent);
  assert.match(waiting(), new RegExp(`^Not confirmed yet${NOT_CONFIRMED.replace(/[.;]/g, '.')}AutoPay is shown as cancelled only once Stripe confirms\\. `
    + 'Try again sends exactly the same request, so nothing is cancelled or voided twice\\.'));
  // The request stays exactly as sent: nothing in it can change before it is sent again.
  assert.equal(input('cancel-reason').disabled, true);
  assert.equal(checkbox('I confirm that').disabled, true);
  assert.equal(radio('Parent’s request').disabled, true);
  assert.equal(button('Close', topDialog()).disabled, false);
  await click(button('Try again', topDialog()));
  assert.match(waiting(), /Not confirmed yetCould not reach the server\. Check your connection and try again\./);
  await click(button('Try again', topDialog()));
  assert.equal(posts.length, 3);
  assert.match(posts[0].request_id, UUID);
  assert.deepEqual(posts[0].void_invoice_ids, ['in_1', 'in_2']);
  assert.deepEqual(posts[1], posts[0], 'the same request');
  assert.deepEqual(posts[2], posts[0], 'the same request');
  assert.equal(Boolean(topDialog()), false);
  assert.match(clean(agreementPanels()[0].textContent), /AutoPay cancelledNo further automatic collections/);
});

test('Finance · Cancel AutoPay: closed while Stripe has not confirmed, the tab shows the cancellation waiting and offers no other change', async () => {
  let current = managed(activeBrief());
  serveFinance(() => current, { [`GET ${CANCEL_URL}`]: cancelPreview(),
    [`POST ${CANCEL_URL}`]: ({ data }) => {
      current = managed(activeBrief({ cancel_allowed: false, convert_allowed: false, cancellation: changeOf({ status: 'SUBMITTING',
        request_id: data.request_id, source: data.source, reason: data.reason, completed_at: null,
        message: 'Stripe did not respond; the cancellation will be retried.', void_invoice_ids: data.void_invoice_ids,
        voided_invoices: [], paused_draft_invoices: [] }) }));
      return fail(503, { error: 'STRIPE_UNAVAILABLE', message: NOT_CONFIRMED });
    } });
  const panel = await openAgreement(FINANCE_ADMIN);
  const reads = calls('GET', FINANCE).length;
  await click(button('Cancel AutoPay', panel));
  await typeText(input('cancel-reason'), CANCEL_REASON);
  await click(checkbox('I confirm that'));
  await click(button('Cancel AutoPay', topDialog()));
  await click(button('Close', topDialog()));
  assert.equal(Boolean(topDialog()), false);
  assert.equal(calls('GET', FINANCE).length, reads + 1, 'closing reads the Finance tab again');
  const [after] = agreementPanels();
  assert.match(clean(after.querySelector('[role="status"]').textContent), new RegExp('^Cancellation waiting for Stripe to confirmRequested by Asha Admin on '
    + 'Nov 13, 2026, 10:00 AM GMT\\+4 · Administrator decisionReason: Parent asked to stop AutoPay after this term\\.AutoPay stays as it is until '
    + 'Stripe confirms the cancellation; it is retried automatically\\. Last attempt: Stripe did not respond'));
  assert.match(clean(after.textContent), /Next collectionMar 10, 2027, 10:00 AM GMT\+4/, 'not cancelled until Stripe confirms');
  assert.deepEqual(offered(after), [], 'nothing else while it waits');
});

test('Finance · Cancel AutoPay: a refusal, changed invoices and a change already waiting are each explained; nothing is sent blindly', async () => {
  // Stripe is still processing an invoice payment: nothing to confirm or send, and closing reads the tab again.
  serveFinance(managed(activeBrief()), { [`GET ${CANCEL_URL}`]: cancelPreview({ can_cancel: false,
    refusal: { error: 'PAYMENT_PROCESSING', message: 'Stripe is still processing a payment of an open invoice. Wait for its result, then try again.' },
    stripe: { ...cancelPreview().stripe, open_invoices: [openInvoice(1, { processing: true }), openInvoice(2)] } }) });
  let panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Cancel AutoPay', panel));
  assert.equal(clean(topDialog().querySelector('[role="alert"]').textContent),
    'AutoPay cannot be cancelled nowStripe is still processing a payment of an open invoice. Wait for its result, then try again.');
  assert.match(dialogText(), /Open invoicesThe parent can still pay these on Stripe\.Invoice EDP-1/);
  assert.deepEqual(openInvoices(), ['Invoice EDP-1 · EMI 1 · AED 150 · openPayment processingView invoice', 'Invoice EDP-2 · EMI 2 · AED 150 · openView invoice']);
  assert.equal(topDialog().querySelectorAll('input, textarea').length, 0, 'nothing to confirm or explain');
  assert.equal(button('Cancel AutoPay', topDialog()).disabled, true);
  const reads = calls('GET', FINANCE).length;
  await click(button('Close', topDialog()));
  assert.equal(calls('GET', FINANCE).length, reads + 1);
  await mounted.pop().unmount();

  // The open invoices changed since they were read: read again, and the invoices open now are confirmed and sent, every one.
  let previews = 0, posted = [];
  const changed = [openInvoice(2), openInvoice(3, { amount: '100' })];
  const postAnswers = [() => fail(409, { error: 'OPEN_INVOICES_CHANGED', message: 'The open invoices changed since you reviewed them. Review them again: every open invoice is voided.',
    open_invoices: changed }), () => ok(adminSale(cancelledAgreement()))];
  serveFinance(managed(activeBrief()), {
    [`GET ${CANCEL_URL}`]: () => { previews += 1; return ok(previews === 1 ? cancelPreview() : cancelPreview({ stripe: { ...cancelPreview().stripe, open_invoices: changed, draft_invoices: [] } })); },
    [`POST ${CANCEL_URL}`]: ({ data }) => { posted.push(data); return postAnswers[posted.length - 1](); } });
  panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Cancel AutoPay', panel));
  await typeText(input('cancel-reason'), CANCEL_REASON);
  await click(checkbox('I confirm that'));
  await click(button('Cancel AutoPay', topDialog()));
  assert.deepEqual(posted[0].void_invoice_ids, ['in_1', 'in_2']);
  assert.equal(previews, 2, 'the invoices are read again');
  assert.equal(clean(topDialog().querySelector('p[role="alert"]').textContent), 'The open invoices changed since you reviewed them. Review them again: every open invoice is voided.');
  assert.deepEqual(openInvoices(), ['Invoice EDP-2 · EMI 2 · AED 150 · openView invoice', 'Invoice EDP-3 · EMI 3 · AED 100 · openView invoice']);
  assert.equal(checkbox('I confirm that').checked, false, 'voiding is confirmed again, for the invoices open now');
  assert.equal(confirmation(), 'I confirm that all 2 open invoices (EDP-2, EDP-3) are voided permanently. The parent can no longer pay them on Stripe.');
  assert.equal(button('Cancel AutoPay', topDialog()).disabled, true);
  assert.equal(input('cancel-reason').value, CANCEL_REASON, 'the reason is kept');
  await click(checkbox('I confirm that'));
  await click(button('Cancel AutoPay', topDialog()));
  assert.deepEqual(posted[1], { ...posted[0], void_invoice_ids: ['in_2', 'in_3'] }, 'the same request ID: nothing was recorded for it');
  assert.equal(Boolean(topDialog()), false);
  await mounted.pop().unmount();

  // One invoice open: named on its own. None open: nothing to confirm, and nothing is voided.
  posted = [];
  serveFinance(managed(activeBrief()), { [`GET ${CANCEL_URL}`]: cancelPreview({ stripe: { ...cancelPreview().stripe, open_invoices: [openInvoice(1)] } }) });
  panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Cancel AutoPay', panel));
  assert.match(dialogText(), /Open invoices to void \(1\)/);
  assert.equal(confirmation(), 'I confirm that invoice EDP-1 is voided permanently. The parent can no longer pay it on Stripe.');
  await mounted.pop().unmount();
  serveFinance(managed(activeBrief()), { [`GET ${CANCEL_URL}`]: cancelPreview({ stripe: { ...cancelPreview().stripe, open_invoices: [] } }),
    [`POST ${CANCEL_URL}`]: ({ data }) => { posted.push(data); return ok(adminSale(cancelledAgreement())); } });
  panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Cancel AutoPay', panel));
  assert.equal(Boolean(checkbox('I confirm that')), false);
  assert.equal(topDialog().querySelector('ul[aria-label="Open invoices"]'), null);
  await typeText(input('cancel-reason'), CANCEL_REASON);
  await click(button('Cancel AutoPay', topDialog()));
  assert.deepEqual(posted[0].void_invoice_ids, []);
  await mounted.pop().unmount();

  // Another cancellation is already waiting for Stripe: shown as recorded, and finished by sending that same request again.
  const waiting = changeOf({ status: 'SUBMITTING', request_id: 'c0ffee00-0000-4000-8000-000000000002', source: 'ADMIN', requested_by: 'Ravi Admin',
    reason: 'Family moved to term-wise payments.', completed_at: null, message: 'Stripe did not respond; the cancellation will be retried.',
    void_invoice_ids: ['in_2'], voided_invoices: [], paused_draft_invoices: [] });
  previews = 0; posted = [];
  const answers = [() => fail(409, { error: 'CANCEL_IN_PROGRESS', message: 'A cancellation of this AutoPay is already being confirmed with Stripe. It finishes automatically.',
    request_id: waiting.request_id }), () => ok(adminSale(cancelledAgreement()))];
  serveFinance(managed(activeBrief()), {
    [`GET ${CANCEL_URL}`]: () => { previews += 1; return ok(previews === 1 ? cancelPreview() : cancelPreview({ can_cancel: false, stripe: null, in_progress: waiting,
      refusal: { error: 'CANCEL_IN_PROGRESS', message: 'A cancellation of this AutoPay is already being confirmed with Stripe. It finishes automatically.' } })); },
    [`POST ${CANCEL_URL}`]: ({ data }) => { posted.push(data); return answers[posted.length - 1](); } });
  panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Cancel AutoPay', panel));
  await typeText(input('cancel-reason'), CANCEL_REASON);
  await click(checkbox('I confirm that'));
  await click(button('Cancel AutoPay', topDialog()));
  assert.match(dialogText(), /A cancellation is waiting for Stripe to confirm itRequested by Ravi Admin on Nov 13, 2026, 10:00 AM GMT\+4 · Administrator decision/);
  assert.match(dialogText(), /Reason: Family moved to term-wise payments\.Invoices to void: in_2Last attempt: Stripe did not respond/);
  assert.equal(Boolean(input('cancel-reason')), false, 'its own reason and invoices are kept');
  await click(button('Retry confirmation', topDialog()));
  assert.deepEqual(posted[1], { request_id: waiting.request_id, reason: waiting.reason, source: 'ADMIN', void_invoice_ids: ['in_2'] });
  assert.equal(Boolean(topDialog()), false);
});

test('Finance · Cancel AutoPay: a preview Stripe could not answer is explained, and reading it again continues', async () => {
  let previews = 0;
  serveFinance(managed(activeBrief()), {
    [`GET ${CANCEL_URL}`]: () => { previews += 1; return previews === 1
      ? fail(503, { error: 'STRIPE_UNAVAILABLE', message: 'Stripe could not be reached to check this AutoPay. Nothing changed; try again.' }) : ok(cancelPreview()); } });
  const panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Cancel AutoPay', panel));
  assert.match(clean(topDialog().querySelector('[role="alert"]').textContent), /Stripe could not be reached to check this AutoPay\. Nothing changed; try again\./);
  assert.equal(button('Cancel AutoPay', topDialog()).disabled, true);
  assert.equal(Boolean(input('cancel-reason')), false);
  await click(button('Try again', topDialog()));
  assert.equal(previews, 2);
  assert.match(dialogText(), /Unpaid EMIs.*Total outstanding · 3 EMIsAED 400/);
  assert.equal(Boolean(input('cancel-reason')), true);
  assert.equal(calls('POST', CANCEL_URL).length, 0);
});

test('Finance · Convert to Ordinary Payment: the dialog shows what converting would do, voids every open invoice after one confirmation; the EMIs are then collected with Add Payment', async () => {
  let posted = null;
  let current = managed(activeBrief());
  serveFinance(() => current, { [`GET ${CONVERT_URL}`]: convertPreview(),
    [`POST ${CONVERT_URL}`]: ({ data }) => { posted = data; current = managed(convertedBrief()); return ok(adminSale(cancelledAgreement({ status: 'CONVERTED' }))); } });
  const panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Convert to Ordinary Payment', panel));
  assert.equal(calls('GET', CONVERT_URL).length, 1, 'opening reads what converting would do');
  assert.equal(calls('GET', CANCEL_URL).length + calls('POST', CONVERT_URL).length, 0, 'reading changes nothing');
  assert.match(dialogText(), /^Convert to Ordinary PaymentStops AutoPay for good: its unpaid EMIs are then collected as ordinary payments with Add Payment\. Paid EMIs, payments and classes stay exactly as they are\./);
  assert.deepEqual(unpaidEmis(), PREVIEW_EMIS);
  assert.match(dialogText(), /Total outstanding · 3 EMIsAED 400Once converted, nothing is collected automatically\. Each of these is collected with Add Payment on the Finance tab: earliest first, one at a time, for its full amount\./);
  assert.match(dialogText(), /Stripe is asked to cancel each one\. AutoPay is recorded as converted only once Stripe confirms it\./);
  assert.match(dialogText(), /Open invoices to void \(2\)The parent can still pay these on Stripe\. Every open invoice is voided/);
  assert.deepEqual(openInvoices(), ['Invoice EDP-1 · EMI 1 · AED 150 · openView invoice', 'Invoice EDP-2 · EMI 2 · AED 150 · openView invoice']);
  assert.equal(topDialog().querySelectorAll('ul[aria-label="Open invoices"] input').length, 0);
  assert.match(dialogText(), /Draft invoicesPaused when AutoPay is converted, so Stripe never finalizes or charges them\./);
  const confirm = () => button('Convert to Ordinary Payment', topDialog());
  assert.equal(confirm().disabled, true, 'a reason is required');
  await typeText(input('cancel-reason'), CONVERT_REASON);
  assert.equal(confirm().disabled, true, 'voiding every open invoice is confirmed first');
  assert.equal(confirmation(), 'I confirm that all 2 open invoices (EDP-1, EDP-2) are voided permanently. The parent can no longer pay them on Stripe; '
    + 'their EMIs are collected with Add Payment instead.');
  await click(checkbox('I confirm that'));
  const reads = calls('GET', FINANCE).length;
  await click(confirm());
  const { request_id: requestId, ...rest } = posted;
  assert.match(requestId, UUID);
  assert.deepEqual(rest, { reason: CONVERT_REASON, source: 'ADMIN', void_invoice_ids: ['in_1', 'in_2'] });
  assert.equal(calls('POST', CANCEL_URL).length, 0, 'a conversion, never a cancellation');
  assert.equal(Boolean(topDialog()), false);
  assert.equal(calls('GET', FINANCE).length, reads + 1);
  // Converted: who, when and why; how each EMI is collected now; Add Payment only for the EMI to collect next, named.
  assert.match(bodyText(), /Agreement eeeeeeeeInitial enrollmentQ-000050Manual paymentConverted/);
  const [after] = agreementPanels();
  assert.equal(clean(after.querySelector('section[aria-label="AutoPay conversion"]').textContent),
    'Converted to ordinary paymentUnpaid EMIs collected with Add PaymentConverted onNov 13, 2026, 10:00 AM GMT+4Converted byAsha Admin'
    + `SourceAdministrator decisionUnpaid EMIs3 · AED 400Reason${CONVERT_REASON}Needs manual payment: EMI 1 (AED 150), EMI 2 (AED 150), EMI 3 (AED 100)`
    + 'At Stripe: EDP-1 (EMI 1), EDP-2 (EMI 2) voided · in_3 (EMI 3) draft paused');
  assert.equal(Boolean(after.querySelector('section[aria-label="AutoPay cancellation"]')), false, 'converted directly: no separate cancellation');
  assert.match(clean(after.textContent), /Remaining installments33 by manual paymentNext collectionNone, converted to ordinary payment/);
  assert.deepEqual(panelRows(after), [
    '1First payment2 classesAED 100At checkoutPaid Nov 1, 2026PaidStripepi_first—',
    '2EMI 13 classesAED 150Jan 10, 2027Manual paymentInsufficient fundsStripe · AutopayEDP-1—',
    '3EMI 23 classesAED 150Feb 10, 2027Manual paymentInvoice voided in StripeStripe · AutopayEDP-2—',
    '4EMI 32 classesAED 100Mar 10, 2027Manual payment——',
  ]);
  assert.deepEqual([...after.querySelectorAll('button')].map((element) => clean(element.textContent)), ['Add Payment for EMI 1'],
    'no more Cancel or Convert');

  // Cancelled first, converted later: the cancellation stays shown as history beneath the conversion.
  current = managed(convertedBrief({ cancellation: changeOf({ requested_at: '2026-11-10T06:00:00+00:00', completed_at: '2026-11-10T06:00:03+00:00' }),
    cancelled_at: '2026-11-10T06:00:03+00:00', cancellation_source: 'PARENT_REQUEST', cancellation_reason: CANCEL_REASON }));
  await click(button('Refresh'));
  const sections = [...agreementPanels()[0].querySelectorAll('section[aria-label]')].map((section) => section.getAttribute('aria-label'));
  assert.deepEqual(sections, ['AutoPay conversion', 'AutoPay cancellation']);
  assert.match(clean(agreementPanels()[0].querySelector('section[aria-label="AutoPay cancellation"]').textContent),
    /^AutoPay cancelled.*Cancelled onNov 10, 2026.*At Stripe: EDP-1 \(EMI 1\), EDP-2 \(EMI 2\) voided/);
  assert.equal(clean(agreementPanels()[0].querySelector('section[aria-label="AutoPay cancellation"]').textContent).includes('Needs manual payment'), false,
    'the conversion says how each EMI is paid now');
});

test('Finance · Convert to Ordinary Payment: Try again sends the same request; a change already waiting is finished on its own request, cancellation or conversion', async () => {
  let posts = [];
  const answers = [() => fail(503, { error: 'STRIPE_UNAVAILABLE', message: NOT_CONVERTED }), () => ok(adminSale(cancelledAgreement({ status: 'CONVERTED' })))];
  let current = managed(activeBrief());
  serveFinance(() => current, { [`GET ${CONVERT_URL}`]: convertPreview(),
    [`POST ${CONVERT_URL}`]: ({ data }) => { posts.push(data); if (posts.length === 2) current = managed(convertedBrief()); return answers[posts.length - 1](); } });
  let panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Convert to Ordinary Payment', panel));
  await click(radio('Parent’s request'));
  await typeText(input('cancel-reason'), CONVERT_REASON);
  await click(checkbox('I confirm that'));
  await click(button('Convert to Ordinary Payment', topDialog()));
  assert.match(clean(topDialog().querySelector('[role="status"]').textContent), new RegExp(`^Not confirmed yet${NOT_CONVERTED.replace(/[.;]/g, '.')}AutoPay is shown as `
    + 'converted only once Stripe confirms\\. Try again sends exactly the same request, so nothing is converted or voided twice\\.'));
  assert.equal(input('cancel-reason').disabled, true);
  assert.equal(checkbox('I confirm that').disabled, true);
  await click(button('Try again', topDialog()));
  assert.equal(posts.length, 2);
  assert.equal(posts[0].source, 'PARENT_REQUEST');
  assert.deepEqual(posts[1], posts[0], 'the same request');
  assert.equal(Boolean(topDialog()), false);
  assert.match(clean(agreementPanels()[0].textContent), /Converted to ordinary payment/);
  await mounted.pop().unmount();

  // Refused because a change began meanwhile: read again, the preview shows it, and Retry confirmation finishes that change on its own
  // request -- a conversion as a conversion, a cancellation as a cancellation.
  for (const [waiting, code, url, title] of [
    [conversionOf({ status: 'SUBMITTING', request_id: 'c0ffee00-0000-4000-8000-000000000004', requested_by: 'Ravi Admin', completed_at: null,
      reason: 'Family asked to pay the rest by transfer.', message: 'Stripe did not respond; the conversion will be retried.',
      voided_invoices: [], paused_draft_invoices: [] }), 'CONVERT_IN_PROGRESS', CONVERT_URL, 'A conversion is waiting for Stripe to confirm it'],
    [changeOf({ status: 'SUBMITTING', request_id: 'c0ffee00-0000-4000-8000-000000000005', source: 'ADMIN', requested_by: 'Ravi Admin', completed_at: null,
      reason: 'Family moved to term-wise payments.', void_invoice_ids: ['in_2'], voided_invoices: [], paused_draft_invoices: [] }),
    'CANCEL_IN_PROGRESS', CANCEL_URL, 'A cancellation is waiting for Stripe to confirm it'],
  ]) {
    let previews = 0;
    posts = [];
    const message = 'Already being confirmed with Stripe. It finishes automatically.';
    serveFinance(managed(activeBrief()), {
      [`GET ${CONVERT_URL}`]: () => { previews += 1; return ok(previews === 1 ? convertPreview()
        : convertPreview({ can_convert: false, stripe: null, in_progress: waiting, refusal: { error: code, message } })); },
      [`POST ${CONVERT_URL}`]: ({ data }) => { posts.push([CONVERT_URL, data]); return posts.length === 1
        ? fail(409, { error: code, message, request_id: waiting.request_id }) : ok(adminSale(cancelledAgreement())); },
      [`POST ${CANCEL_URL}`]: ({ data }) => { posts.push([CANCEL_URL, data]); return ok(adminSale(cancelledAgreement())); } });
    panel = await openAgreement(FINANCE_ADMIN);
    await click(button('Convert to Ordinary Payment', panel));
    await typeText(input('cancel-reason'), CONVERT_REASON);
    await click(checkbox('I confirm that'));
    await click(button('Convert to Ordinary Payment', topDialog()));
    assert.match(dialogText(), new RegExp(`${title}Requested by Ravi Admin on Nov 13, 2026, 10:00 AM GMT\\+4 · Administrator decision`));
    assert.equal(Boolean(input('cancel-reason')), false, 'its own reason and invoices are kept');
    await click(button('Retry confirmation', topDialog()));
    assert.deepEqual(posts[1], [url, { request_id: waiting.request_id, reason: waiting.reason, source: 'ADMIN', void_invoice_ids: waiting.void_invoice_ids }]);
    assert.equal(Boolean(topDialog()), false);
    await mounted.pop().unmount();
  }
});

// The purchase once Add Payment opened a link for EMI 1 (backend student_finance state): the link pending, the EMI showing it.
const linkedBrief = () => convertedBrief({ schedule: convertedBrief().schedule.map((row) => (row.position === 1
  ? { ...row, can_add_payment: false, link_pending: true, ordinary_payment: { id: 'emi-link', status: 'PENDING', method: 'STRIPE' } } : row)) });
const emiLink = (extra = {}) => historyRow({ id: 'emi-link', method: 'STRIPE', method_label: 'Stripe', status: 'PENDING', amount: '150', classes: '3',
  payment_type: 'BALANCE', payment_url: 'https://checkout.stripe.com/c/pay/emi-1', transaction_reference: '', proof_name: '', proof_url: null,
  stripe_payment_intent: null, emi: { id: 'row-1', position: 1 }, ...extra });
const emiPurchase = (brief, payments, extra = {}) => purchaseState({ sale: { id: 'initial-sale', kind: 'NEW', created_at: '2026-11-09T06:30:00+00:00',
  enrolled_at: '2026-11-09T06:30:00+00:00', created_by: BALA }, quote: saleQuote({ id: QUOTE_ID, reference: 'Q-000050' }),
purchase: { id: 'initial-purchase', collection_mode: 'PARTIAL' }, payment_status: 'PARTIALLY_PAID', can_collect: false, autopay: brief, payments,
totals: { purchased_classes: '10', paid_classes: '2', unpaid_classes: '8', package_amount: '500', paid_amount: '100', outstanding_amount: '400',
  fully_paid: false, classes_not_credited: '0' }, ...extra });

test('Finance · Add Payment: the EMI to collect next gets a one-time Stripe link for exactly its amount, shared and expired from its purchase -- by the student’s mentor too', async () => {
  let posted = null;
  let overview = briefFinance(convertedBrief());
  let purchase = emiPurchase(linkedBrief(), [emiLink()], { payment_status: 'LINK_PENDING' });
  serveFinance(() => overview, {
    [`POST ${INITIAL_PURCHASE}payments/`]: ({ data }) => { posted = data; overview = briefFinance(linkedBrief()); return ok({ payment: emiLink(), state: purchase }); },
    [`GET ${INITIAL_PURCHASE}`]: () => ok(purchase),
    [`POST ${INITIAL_PURCHASE}payments/emi-link/expire/`]: () => {
      purchase = emiPurchase(convertedBrief(), [emiLink({ status: 'EXPIRED', payment_url: null })]);
      overview = briefFinance(convertedBrief());
      return ok(purchase);
    } });
  const panel = await openAgreement(BUYING_MENTOR);
  assert.deepEqual(offered(panel), [], 'cancelling or converting is never the mentor’s');
  assert.deepEqual([...panel.querySelectorAll('button')].map((element) => clean(element.textContent)), ['Add Payment for EMI 1'], 'only the EMI to collect next');
  await click(button('Add Payment for EMI 1', panel));
  assert.match(dialogText(), /^Add Payment · EMI 1Collects this EMI in full as an ordinary payment\. EMIs are collected in order, one at a time\.EMIEMI 1 · Q-000050AmountAED 150Classes3Due dateJan 10, 2027Payment methodStripe/);
  assert.match(dialogText(), /A one-time Stripe payment link for exactly AED 150 is generated for the parent\. The EMI is paid once Stripe confirms the payment; until then the link can be shared, or expired, from the purchase\./);
  assert.equal(Boolean(input('received-amount')), false, 'no receipt for a Stripe link');
  await click(button('Generate Stripe link', topDialog()));
  assert.equal(calls('POST', `${INITIAL_PURCHASE}payments/`).length, 1);
  const { request_id: requestId, ...rest } = posted;
  assert.match(requestId, UUID);
  assert.deepEqual(rest, { method: 'STRIPE', installment_id: 'row-1' }, 'the EMI, never an amount or classes: the API takes the EMI’s own');
  assert.equal(Boolean(topDialog()), false);
  // Its purchase opens on the link, to copy or send to the parent, or to expire.
  assert.match(bodyText(), /Back to Finance/);
  assert.match(bodyText(), /Awaiting paymentPayment link is ready for the parent\.PendingAED 1503 classesCopy payment linkWhatsAppExpire link/);
  await click(button('Back to Finance'));
  await click(agreementToggles()[0]);
  // Back on Finance: EMI 1 waits for the parent's payment; its link is reached from there.
  assert.equal(panelRows(agreementPanels()[0])[1], '2EMI 13 classesAED 150Jan 10, 2027Link sentAwaiting the parent’s payment · Insufficient fundsStripe · AutopayEDP-1—');
  assert.deepEqual([...agreementPanels()[0].querySelectorAll('button')].map((element) => clean(element.textContent)), ['View link for EMI 1']);
  await click(button('View link for EMI 1'));
  await click(button('Expire link'));
  assert.equal(calls('POST', `${INITIAL_PURCHASE}payments/emi-link/expire/`).length, 1);
  assert.equal(bodyText().includes('Copy payment link'), false, 'expired: no link to share');
  await click(button('Back to Finance'));
  await click(agreementToggles()[0]);
  assert.deepEqual([...agreementPanels()[0].querySelectorAll('button')].map((element) => clean(element.textContent)), ['Add Payment for EMI 1'], 'EMI 1 can be collected again');
});

test('Finance · Add Payment: money already received pays the EMI at once, for exactly its amount, with its receipt; the API’s refusals are shown', async () => {
  const posted = [];
  let overview = managed(convertedBrief());
  const paid = convertedBrief({ paid_amount: '250', remaining_amount: '250', installments_paid: 2, unpaid_installments: 2, unpaid_amount: '250',
    schedule: convertedBrief().schedule.map((row) => (row.position === 1 ? { ...row, status: 'PAID', paid_at: '2026-11-20T06:00:00+00:00', method_label: 'Account Transfer',
      reference: 'UTR-77', awaiting_manual_payment: false, can_add_payment: false, ordinary_payment: { id: 'emi-paid', status: 'SUCCEEDED', method: 'TRANSFER' } }
      : row.position === 2 ? { ...row, can_add_payment: true } : row)) });
  const answers = [() => fail(409, { error: 'PAID_AT_STRIPE', message: 'Stripe reported this EMI paid on its invoice. It is credited once Stripe confirms the payment; no other payment is needed.' }),
    () => { overview = managed(paid); return ok({ payment: historyRow({ id: 'emi-paid' }), state: emiPurchase(paid, []) }); }];
  serveFinance(() => overview, { [`POST ${INITIAL_PURCHASE}payments/`]: ({ data }) => { posted.push(data); return answers[posted.length - 1](); } });
  const panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Add Payment for EMI 1', panel));
  await choose('emi-method', 'Account Transfer');
  // Exactly the EMI's amount: shown, never typed.
  assert.equal(input('received-amount').value, '150');
  assert.equal(input('received-amount').readOnly, true);
  assert.equal(button('Confirm received payment', topDialog()).disabled, true, 'a receipt and the confirmation first');
  await typeInto(input('payment-date'), '2026-11-20');
  await typeInto(input('transaction-reference'), 'UTR-77');
  const receipt = new File(['test PNG bytes'], 'receipt.png', { type: 'image/png' });
  Object.defineProperty(input('payment-proof'), 'files', { configurable: true, value: [receipt] });
  await fire(input('payment-proof'), new window.Event('change', { bubbles: true }));
  assert.equal(button('Confirm received payment', topDialog()).disabled, true);
  await click(checkbox('actually been received'));
  await click(button('Confirm received payment', topDialog()));
  // Refused: said in the dialog, which stays open with everything entered.
  assert.equal(clean(topDialog().querySelector('[role="alert"]').textContent),
    'Stripe reported this EMI paid on its invoice. It is credited once Stripe confirms the payment; no other payment is needed.');
  await click(button('Confirm received payment', topDialog()));
  assert.equal(posted.length, 2);
  assert.deepEqual(Object.fromEntries([...posted[0].entries()].filter(([key]) => !['request_id', 'proof'].includes(key))), {
    method: 'TRANSFER', installment_id: 'row-1', amount: '150', payment_date: '2026-11-20', received_confirmed: 'true', transaction_reference: 'UTR-77' });
  assert.equal(posted[0].has('classes'), false, 'the EMI’s own classes, never chosen');
  assert.equal(posted[0].get('proof').name, 'receipt.png');
  assert.match(posted[0].get('request_id'), UUID);
  assert.equal(posted[1].get('request_id'), posted[0].get('request_id'), 'nothing was recorded for the refused one: the same request');
  assert.equal(Boolean(topDialog()), false);
  // Paid at once: the Finance tab is read again, EMI 1 paid by transfer, and EMI 2 is the one to collect next.
  const [after] = agreementPanels();
  assert.equal(panelRows(after)[1], '2EMI 13 classesAED 150Jan 10, 2027Paid Nov 20, 2026PaidAccount TransferUTR-77—');
  assert.deepEqual([...after.querySelectorAll('button')].map((element) => clean(element.textContent)), ['Add Payment for EMI 2']);

  // Closed after a refusal, the tab is read again: what the API refused may have changed.
  answers.push(() => fail(409, { error: 'PAYMENT_PENDING', message: 'A payment link is still pending. Let it complete or expire it first.' }));
  const reads = calls('GET', FINANCE).length;
  await click(button('Add Payment for EMI 2', after));
  await click(button('Generate Stripe link', topDialog()));
  assert.equal(clean(topDialog().querySelector('[role="alert"]').textContent), 'A payment link is still pending. Let it complete or expire it first.');
  await click(button('Cancel', topDialog()));
  assert.equal(calls('GET', FINANCE).length, reads + 1);
});

test('Finance: an EMI Stripe reported paid is shown as paid at Stripe and never collected again; a payment taken twice says it must be refunded, with its Stripe IDs', async () => {
  // Paid on its invoice while the conversion voided the others: credited once Stripe confirms; EMI 2 is the one to collect.
  const held = convertedBrief({ conversion: conversionOf({ void_invoice_ids: ['in_2'], voided_invoices: [{ id: 'in_2', number: 'EDP-2', status: 'void', amount: '150', position: 2 }],
    already_paid_invoices: [{ id: 'in_1', number: 'EDP-1', status: 'paid', amount: '150', position: 1 }] }),
  schedule: convertedBrief().schedule.map((row) => (row.position === 1 ? { ...row, status: 'FAILED', stripe_invoice_status: 'paid', paid_at_stripe: true,
    awaiting_manual_payment: false, can_add_payment: false } : row.position === 2 ? { ...row, can_add_payment: true } : row)) });
  const twice = emiLink({ id: 'twice', status: 'FAILED', payment_url: null, stripe_payment_intent: 'pi_twice', stripe_charge_id: 'ch_twice',
    failure_code: 'EMI_ALREADY_PAID', failure_message: 'This EMI was already paid. This payment was not credited; refund it in Stripe.',
    verified_at: null, created_at: '2026-11-21T06:00:00+00:00', payment_date: '2026-11-21' });
  for (const user of [FINANCE_ADMIN, BUYING_MENTOR]) {
    serveFinance(briefFinance(held, { can_manage_autopay: user === FINANCE_ADMIN }), { [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([twice]),
      [`GET ${INITIAL_PURCHASE}`]: emiPurchase(held, [twice]) });
    const panel = await openAgreement(user);
    assert.equal(panelRows(panel)[1], '2EMI 13 classesAED 150Jan 10, 2027Paid at StripeCredited once Stripe confirms · Insufficient fundsStripe · AutopayEDP-1—');
    assert.match(clean(panel.querySelector('section[aria-label="AutoPay conversion"]').textContent),
      /Paid at Stripe, credited once Stripe confirms: EMI 1 \(AED 150\)Needs manual payment: EMI 2 \(AED 150\), EMI 3 \(AED 100\)At Stripe: EDP-2 \(EMI 2\) voided · in_3 \(EMI 3\) draft paused · EDP-1 \(EMI 1\) already paid/);
    assert.match(clean(panel.textContent), /Remaining installments32 by manual payment · 1 paid at Stripe/);
    assert.deepEqual([...panel.querySelectorAll('button')].map((element) => clean(element.textContent)), ['Add Payment for EMI 2'], 'never the EMI paid at Stripe');
    // The payment history: the payment taken for an EMI already paid, not credited, to refund in Stripe -- found by its IDs.
    const history = [...document.querySelectorAll('[data-slot="card"]')].find((card) => clean(card.querySelector('h2')?.textContent) === 'Payment history');
    assert.equal(clean(history.querySelector('tbody tr').textContent), 'Nov 21, 2026, 11:30 AMRecorded by Bala BDEBalance paymentQ-000007 · EMI 1AED 1503 classes'
      + 'Stripepi_twiceThis EMI was already paid. This payment was not credited; refund it in Stripe.pi_twice · ch_twiceRefund required—');
    // ... and on the purchase itself.
    await click([...document.querySelectorAll('button')].find((element) => clean(element.textContent) === 'View details'));
    const purchaseHistory = [...document.querySelectorAll('[data-slot="card"]')].find((card) => clean(card.querySelector('h2')?.textContent) === 'Payment history');
    assert.match(clean(purchaseHistory.querySelector('tbody tr').textContent), /Refund requiredpi_twiceBala BDEThis EMI was already paid\. This payment was not credited; refund it in Stripe\.pi_twice · ch_twice/);
    assert.equal(clean(purchaseHistory.textContent).includes('declined'), false, 'not a declined card');
    await mounted.pop().unmount();
  }
});

// An EMI paid twice (backend sales.review issue_data): filed against its agreement, open until an administrator resolves it.
const ISSUE_ID = '99999999-9999-4999-8999-999999999999';
const RESOLVE_URL = `/api/sales/stripe-review/${ISSUE_ID}/resolve/`;
const RESOLVE_NOTE = 'Checked with the parent and the finance team; handled outside Eduport Plus.';
const INVOICE_TWICE = 'EMI 1 was paid with Add Payment, then also on its Stripe invoice. The invoice payment was not credited.';
const LINK_TWICE = 'EMI 1 was already paid by AutoPay when its Add Payment link was paid. The link payment was not credited.';
const issueOf = (extra = {}) => ({ id: ISSUE_ID, kind: 'EMI_PAID_TWICE', kind_label: 'EMI paid twice: the second payment was not credited',
  summary: INVOICE_TWICE, object_type: 'invoice', object_id: 'in_twice', amount: '150', currency: 'AED', status: 'OPEN',
  created_at: '2026-11-21T06:00:00+00:00', resolution_note: null, resolved_by: null, resolved_at: null, ...extra });
const resolvedOf = (extra = {}) => issueOf({ status: 'DISMISSED', resolution_note: RESOLVE_NOTE, resolved_by: 'Asha Admin',
  resolved_at: '2026-11-22T08:30:00+00:00', ...extra });
const linkIssue = (extra = {}) => issueOf({ summary: LINK_TWICE, object_type: 'checkout.session', object_id: 'cs_twice', ...extra });
// The payment Add Payment's link took for EMI 1, already paid (backend stripe_gateway EMI_ALREADY_PAID), with its issue.
const linkTwice = (issue) => emiLink({ id: 'twice', status: 'FAILED', payment_url: null, stripe_payment_intent: 'pi_twice', stripe_charge_id: 'ch_twice',
  failure_code: 'EMI_ALREADY_PAID', failure_message: 'This EMI was already paid. This payment was not credited; refund it in Stripe.',
  verified_at: null, created_at: '2026-11-21T06:00:00+00:00', payment_date: '2026-11-21', ...(issue ? { issue } : {}) });
const INVOICE_FACTS = 'AED 150 · Invoice in_twice · Reported Nov 21, 2026, 10:00 AM GMT+4';
const ADMIN_HINT = 'Mark it resolved once you have investigated it. Resolving records your note only: it moves no money and changes no EMI, class or balance.';
const headerBadges = (toggle) => [...toggle.querySelectorAll('[data-slot="badge"]')].map((badge) => clean(badge.textContent));
const issueSection = (panel, heading) => [...panel.querySelectorAll('section')].find((section) => clean(section.querySelector('h4')?.textContent) === heading);
const issueItems = (panel, heading) => [...(issueSection(panel, heading)?.querySelectorAll('li') ?? [])].map((item) => clean(item.textContent));
const paymentHistory = () => [...document.querySelectorAll('[data-slot="card"]')].find((card) => clean(card.querySelector('h2')?.textContent) === 'Payment history');

test('Finance: an EMI paid twice is its own issue badge beside the agreement’s status, which stays Converted; a mentor reads the same issue without Mark as resolved', async () => {
  const brief = convertedBrief({ issues: [issueOf()], review_reason: null });
  for (const user of [FINANCE_ADMIN, BUYING_MENTOR]) {
    const admin = user === FINANCE_ADMIN;
    serveFinance(briefFinance(brief, { can_manage_autopay: admin }), { [`GET ${INITIAL_PURCHASE}`]: emiPurchase(brief, []) });
    await open(financePath, user);
    assert.deepEqual(headerBadges(agreementToggles()[0]), ['Initial enrollment', 'Manual payment', 'Open issue: Paid twice', 'Converted']);
    await click(agreementToggles()[0]);
    const [panel] = agreementPanels();
    assert.deepEqual(issueItems(panel, 'Open payment issues'),
      [`Paid twice${INVOICE_TWICE}${INVOICE_FACTS}${admin ? `${ADMIN_HINT}Mark as resolved` : 'Only an administrator can mark it resolved.'}`]);
    assert.equal(Boolean(button('Mark as resolved', panel)), admin, 'only an administrator resolves it');
    assert.equal(issueSection(panel, 'Resolved issues'), undefined);
    assert.equal(panel.querySelector('[role="note"]'), null, 'not flagged for review, so no reason is shown');
    // What the EMI shows is unchanged: Add Payment still collects EMI 1, the payment issue changes nothing there.
    assert.deepEqual([...panel.querySelectorAll('button')].map((element) => clean(element.textContent)).filter((name) => name.startsWith('Add Payment')),
      ['Add Payment for EMI 1']);
    // The purchase's AutoPay at a glance: the issue beside its status too.
    await click([...document.querySelectorAll('button')].find((element) => clean(element.textContent) === 'View details'));
    const glance = [...document.querySelectorAll('[data-slot="badge"]')].map((badge) => clean(badge.textContent));
    assert.ok(glance.includes('Open issue: Paid twice') && glance.includes('converted'), glance.join(', '));
    await mounted.pop().unmount();
  }
});

test('Finance: an agreement flagged for review says why under its status; open issues come first, each counted on one badge, and resolved ones stay below the schedule', async () => {
  const reason = 'An installment invoice is void or uncollectible. Its unpaid allocation remains visible for Admin review.';
  serveFinance(briefFinance(activeBrief({ attention_status: 'REQUIRES_REVIEW', review_reason: reason, issues: [] })));
  await open(financePath, BUYING_MENTOR);
  assert.deepEqual(headerBadges(agreementToggles()[0]), ['Initial enrollment', 'Needs review']);
  await click(agreementToggles()[0]);
  assert.equal(clean(agreementPanels()[0].querySelector('[role="note"]').textContent), `Why it needs review${reason}`);
  assert.equal(issueSection(agreementPanels()[0], 'Open payment issues'), undefined);
  await mounted.pop().unmount();

  const second = issueOf({ id: 'second-issue', summary: LINK_TWICE.replace('EMI 1', 'EMI 2'), object_type: 'checkout.session', object_id: 'cs_second',
    created_at: '2026-11-23T06:00:00+00:00' });
  serveFinance(briefFinance(convertedBrief({ issues: [second, issueOf(), resolvedOf({ id: 'earlier-issue', object_id: 'in_earlier' })] })));
  await open(financePath, BUYING_MENTOR);
  assert.deepEqual(headerBadges(agreementToggles()[0]), ['Initial enrollment', 'Manual payment', 'Open issue: Paid twice (2)', 'Converted']);
  await click(agreementToggles()[0]);
  const [panel] = agreementPanels();
  assert.deepEqual(issueItems(panel, 'Open payment issues').map((item) => item.match(/EMI \d/)[0]), ['EMI 2', 'EMI 1'], 'as the API orders them');
  assert.deepEqual(issueItems(panel, 'Resolved issues'), [`Paid twice · Resolved${INVOICE_TWICE}AED 150 · Invoice in_earlier · Reported Nov 21, 2026, 10:00 AM GMT+4`
    + `Resolved by Asha Admin on Nov 22, 2026, 12:30 PM GMT+4Note: ${RESOLVE_NOTE}`]);
  const headings = [...panel.querySelectorAll('h4')].map((heading) => clean(heading.textContent));
  assert.ok(headings.indexOf('Open payment issues') < headings.indexOf('EMI schedule') && headings.indexOf('EMI schedule') < headings.indexOf('Resolved issues'),
    headings.join(', '));
});

test('Finance · Mark as resolved: a note is required and sent with nothing else; the issue then moves to Resolved issues with who, when and why, and its payment reads Resolved', async () => {
  let current = linkIssue();
  let posted = null;
  serveFinance(() => managed(convertedBrief({ issues: [current] })), {
    [`GET ${STUDENT_PAYMENTS}`]: () => ok(paymentsPage([linkTwice(current)])),
    [`POST ${RESOLVE_URL}`]: ({ data }) => {
      posted = data;
      current = resolvedOf({ summary: LINK_TWICE, object_type: 'checkout.session', object_id: 'cs_twice' });
      return ok({ ...current, source: 'WEBHOOK' });
    },
  });
  const panel = await openAgreement(FINANCE_ADMIN);
  assert.match(clean(paymentHistory().querySelector('tbody tr').textContent), /refund it in Stripe\.pi_twice · ch_twiceRefund required—$/);
  await click(button('Mark as resolved', panel));
  const dialog = topDialog();
  assert.equal(clean(dialog.querySelector('h2').textContent), 'Resolve issue: Paid twice');
  assert.ok(clean(dialog.textContent).includes(`${LINK_TWICE}AED 150 · Checkout session cs_twice`
    + 'Resolving only records your decision. Nothing is refunded or credited, and no EMI, class or balance changes.'), clean(dialog.textContent));
  const confirm = () => button('Mark as resolved', topDialog());
  assert.equal(confirm().disabled, true, 'a note is required');
  await typeText(dialog.querySelector('textarea'), '  ab    c  ');
  assert.equal(confirm().disabled, true, 'at least 5 characters once spaces are collapsed');
  await typeText(dialog.querySelector('textarea'), `  ${RESOLVE_NOTE.replace('; ', ';   ')}  `);
  assert.equal(confirm().disabled, false);
  const reads = calls('GET', FINANCE).length;
  await click(confirm());

  assert.deepEqual(posted, { action: 'DISMISS', note: RESOLVE_NOTE }, 'the note as the API keeps it');
  assert.equal(Boolean(topDialog()), false, 'the dialog closes once resolved');
  assert.equal(calls('GET', FINANCE).length, reads + 1, 'the Finance tab is read again');
  assert.deepEqual(globalThis.__salesApi.calls.filter((entry) => entry.method !== 'GET').map((entry) => `${entry.method} ${entry.url}`), [`POST ${RESOLVE_URL}`],
    'nothing is refunded, paid or changed: the resolution is the only request');
  // Resolved: the agreement's status as it was, no issue badge; the issue kept with who resolved it, when and why.
  assert.deepEqual(headerBadges(agreementToggles()[0]), ['Initial enrollment', 'Manual payment', 'Converted']);
  const [after] = agreementPanels();
  assert.equal(issueSection(after, 'Open payment issues'), undefined);
  assert.deepEqual(issueItems(after, 'Resolved issues'), [`Paid twice · Resolved${LINK_TWICE}AED 150 · Checkout session cs_twice · Reported Nov 21, 2026, 10:00 AM GMT+4`
    + `Resolved by Asha Admin on Nov 22, 2026, 12:30 PM GMT+4Note: ${RESOLVE_NOTE}`]);
  assert.equal(button('Mark as resolved', after), undefined);
  // Its payment: Resolved, with who resolved it, when and why; still never credited.
  assert.equal(clean(paymentHistory().querySelector('tbody tr').textContent), 'Nov 21, 2026, 11:30 AMRecorded by Bala BDEBalance paymentQ-000007 · EMI 1AED 1503 classes'
    + `Stripepi_twiceThis EMI was already paid. This payment was not credited; refund it in Stripe.pi_twice · ch_twiceResolved by Asha Admin on Nov 22, 2026, 2:00 PM: ${RESOLVE_NOTE}Resolved—`);
});

test('Finance · Mark as resolved: a refusal stays in the dialog with the note kept; an issue resolved meanwhile is said to be, and shown resolved once the dialog closes', async () => {
  let current = issueOf();
  const answers = [() => fail(403, { detail: 'You do not have permission to perform this action.' }),
    () => { current = resolvedOf(); return fail(409, { error: 'ALREADY_RESOLVED', message: 'This item was already resolved.' }); }];
  serveFinance(() => managed(convertedBrief({ issues: [current] })), { [`POST ${RESOLVE_URL}`]: () => answers.shift()() });
  const panel = await openAgreement(FINANCE_ADMIN);
  await click(button('Mark as resolved', panel));
  await typeText(topDialog().querySelector('textarea'), RESOLVE_NOTE);
  await click(button('Mark as resolved', topDialog()));
  assert.equal(clean(topDialog().querySelector('[role="alert"]').textContent), 'You do not have permission to perform this action.');
  assert.equal(topDialog().querySelector('textarea').value, RESOLVE_NOTE, 'the note is kept');
  assert.equal(button('Mark as resolved', topDialog()).disabled, false, 'it may be sent again');
  const reads = calls('GET', FINANCE).length;
  await click(button('Mark as resolved', topDialog()));
  assert.equal(clean(topDialog().querySelector('[role="alert"]').textContent),
    'This issue is already resolved, so this note was not saved. Close this dialog to see its resolution.');
  assert.equal(button('Mark as resolved', topDialog()).disabled, true, 'nothing more to send');
  assert.equal(calls('GET', FINANCE).length, reads, 'read again once the dialog closes');
  await click([...topDialog().querySelectorAll('button')].find((element) => clean(element.textContent) === 'Close'));
  assert.equal(Boolean(topDialog()), false);
  assert.equal(calls('GET', FINANCE).length, reads + 1);
  assert.deepEqual(headerBadges(agreementToggles()[0]), ['Initial enrollment', 'Manual payment', 'Converted']);
  assert.equal(issueItems(agreementPanels()[0], 'Resolved issues').length, 1);
  assert.equal(calls('POST', RESOLVE_URL).length, 2);
});

test('Finance: a payment taken twice reads Refund required until its issue is resolved, then Resolved -- for a mentor too, and one refused before issues were filed stays to be handled', async () => {
  for (const [issue, status, note] of [[linkIssue(), 'Refund required', ''], [null, 'Refund required', ''],
    [resolvedOf({ object_type: 'checkout.session', object_id: 'cs_twice' }), 'Resolved', `Resolved by Asha Admin on Nov 22, 2026, 2:00 PM: ${RESOLVE_NOTE}`]]) {
    serveFinance(briefFinance(convertedBrief({ issues: issue ? [issue] : [] })), { [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([linkTwice(issue)]),
      [`GET ${INITIAL_PURCHASE}`]: emiPurchase(convertedBrief(), [linkTwice(issue)]) });
    await open(financePath, BUYING_MENTOR);
    const row = clean(paymentHistory().querySelector('tbody tr').textContent);
    assert.ok(row.endsWith(`pi_twice · ch_twice${note}${status}—`), row);
    const badge = paymentHistory().querySelector('tbody tr [data-slot="badge"]');
    assert.equal(badge.className.includes('text-destructive'), status === 'Refund required');
    // ... and on the purchase itself.
    await click([...document.querySelectorAll('button')].find((element) => clean(element.textContent) === 'View details'));
    const purchaseRow = clean(paymentHistory().querySelector('tbody tr').textContent);
    assert.ok(purchaseRow.startsWith(`2026-11-21StripeAED 1503${status}pi_twice`) && purchaseRow.endsWith(`pi_twice · ch_twice${note}—`), purchaseRow);
    await mounted.pop().unmount();
  }
});

// ------------------------------------------------------------------ sales dashboard
const SALES_DASHBOARD = '/api/sales/dashboard/';
const SALES_ADMIN = {
  id: 'admin', role: 'ADMIN',
  permissions: ['accounts.view_staff_dashboard', 'accounts.manage_initial_sales', 'accounts.manage_sales_quotes',
    'accounts.manage_sales_syllabi', 'accounts.manage_sales_pricing'],
};
const ARJUN = { id: 'stu-1', full_name: 'Arjun Menon', student_code: 'EDP00047' };
const MAYA = { id: 'stu-2', full_name: 'Maya Nair', student_code: 'EDP00048' };
const buckets = (values) => values.map(([from, salesValue, collected]) => ({
  from, to: from, sales_count: salesValue === '0' ? 0 : 1, sales_value: salesValue, payments: collected === '0' ? 0 : 1, collected,
}));
// As backend sales.dashboard answers it.
function salesDashboard(extra = {}) {
  return {
    timezone: 'Asia/Kolkata', currency: 'AED', range: { from: '2026-11-01', to: '2026-11-30' },
    summary: { sales_count: 5, sales_value: '10362', enrollments: 4, additional_purchases: 1, payments: 6, collected: '5777', refunded: '0',
      outstanding: '4585', outstanding_purchases: 2, leads: 79, enrolled_leads: 4, unassigned_leads: 52 },
    trend: { unit: 'day', buckets: buckets([['2026-11-11', '2627', '2627'], ['2026-11-12', '6685', '2450'], ['2026-11-13', '1050', '700']]) },
    mix: { kinds: [{ kind: 'INITIAL', count: 4, value: '9312' }, { kind: 'ADDITIONAL', count: 1, value: '1050' }],
      plans: [{ plan: 'FULL', count: 1, value: '2627' }, { plan: 'PARTIAL', count: 1, value: '1435' }, { plan: 'AUTOPAY', count: 3, value: '6300' }] },
    collections: {
      types: [{ type: 'INITIAL', count: 2, amount: '2977' }, { type: 'TOKEN', count: 0, amount: '0' }, { type: 'AUTOPAY_INITIAL', count: 3, amount: '2450' },
        { type: 'BALANCE', count: 0, amount: '0' }, { type: 'AUTOPAY_INSTALLMENT', count: 1, amount: '350' }, { type: 'ADDITIONAL', count: 0, amount: '0' }],
      methods: [{ method: 'STRIPE', label: 'Stripe', count: 5, amount: '5427' }, { method: 'TRANSFER', label: 'Account Transfer', count: 1, amount: '350' },
        { method: 'AJAS_UAE', label: 'AJAS – CEO UAE Account', count: 0, amount: '0' }],
    },
    funnel: [{ stage: 'LEADS', label: 'Leads', count: 79 }, { stage: 'QUOTED', label: 'Quoted', count: 6 },
      { stage: 'SALE_STARTED', label: 'Sale started', count: 5 }, { stage: 'ENROLLED', label: 'Enrolled', count: 4 }],
    bdes: [{ id: 'bde-1', full_name: 'Bala BDE', leads: 25, enrolled_leads: 4, enrollments: 4, sales_value: '9312', collected: '5427' },
      { id: 'bde-2', full_name: 'Chitra BDE', leads: 2, enrolled_leads: 0, enrollments: 0, sales_value: '0', collected: '0' }],
    outstanding: {
      total: '4585', count: 2,
      by_status: [{ status: 'PARTIALLY_PAID', count: 1, amount: '1085' }, { status: 'UNPAID', count: 0, amount: '0' },
        { status: 'LINK_PENDING', count: 0, amount: '0' }, { status: 'AUTOPAY', count: 1, amount: '3500' }],
      rows: [
        { sale_id: 'sale-1', kind: 'NEW', student: ARJUN, reference: 'Q-000004', syllabus: 'Grade 9 CBSE', plan: 'AUTOPAY', sold_on: '2026-11-12',
          package_amount: '4200', paid_amount: '700', outstanding_amount: '3500', payment_status: 'AUTOPAY' },
        { sale_id: 'sale-2', kind: 'ADDITIONAL', student: MAYA, reference: 'Q-000005', syllabus: 'Grade 9 CBSE', plan: 'PARTIAL', sold_on: '2026-11-12',
          package_amount: '1435', paid_amount: '350', outstanding_amount: '1085', payment_status: 'PARTIALLY_PAID' },
      ],
    },
    autopay: {
      counts: { ACTIVE: 3, SETTING_UP: 0, COMPLETED: 1, CANCELLED: 0 }, collected: { count: 1, amount: '350' },
      due: { days: 30, count: 3, amount: '1225' },
      attention: [{ id: 'agreement-1', sale_id: 'sale-1', student: ARJUN, reference: 'Q-000004', status: 'ACTIVE',
        attention_status: 'REQUIRES_REVIEW', next_collection_at: '2026-12-12T07:11:00+00:00', remaining_amount: '3500' }],
    },
    pending: { links: { count: 1, amount: '350', before_enrollment: 1 }, stripe_review: 0, disputes: 0 },
    recent_payments: [{ id: 'pay-1', sale_id: 'sale-1', student: ARJUN, student_name: ARJUN.full_name, payment_type: 'AUTOPAY_INSTALLMENT',
      method: 'STRIPE', method_label: 'Stripe · Autopay', amount: '350', payment_date: '2026-11-14', verified_at: '2026-11-14T09:47:40+00:00' }],
    ...extra,
  };
}
const indianDay = (offset = 0) => new Date(Date.now() + offset * 86400000).toLocaleDateString('en-CA', { timeZone: 'Asia/Kolkata' });
const pressed = (label) => [...document.querySelectorAll('button[aria-pressed]')].find((element) => clean(element.textContent) === label);
// jsdom lays nothing out, so the trend chart warns that it has no size: quiet while a dashboard is open.
const chartTest = (name, fn) => test(name, async () => {
  const warn = console.warn;
  console.warn = () => {};
  try {
    await fn();
  } finally {
    while (mounted.length) await mounted.pop().unmount();
    console.warn = warn;
  }
});

test('Sales & Finance: Sales Dashboard, Syllabus & Plans, Quotes and Tutor Earnings (on its own permission); Sales Module and Sales Punching keep their pages but leave the sidebar', () => {
  // Tutor Earnings is live (accounts.0030): it opens on accounts.view_tutor_earnings, no longer Coming Soon.
  const admin = { ...SALES_ADMIN, permissions: [...SALES_ADMIN.permissions, 'accounts.view_tutor_earnings'] };
  const section = harness.workspaceFor(admin).sections.find((part) => part.label === 'Sales & Finance');
  assert.deepEqual(section.items.map((item) => [item.title, item.url, item.badge ?? null]), [
    ['Sales Dashboard', '/sales-dashboard', null],
    ['Syllabus & Plans', '/sales-syllabus', null],
    ['Quotes', '/quotes', null],
    ['Tutor Earnings', '/tutor-earnings', null],
  ]);
  for (const path of ['/sales-module', '/sales-punching']) assert.equal(canOpenPage(SALES_ADMIN, path), true, `${path} keeps its page`);
  assert.equal(canOpenPage(admin, '/tutor-earnings'), true);
  assert.equal(canOpenPage(SALES_ADMIN, '/tutor-earnings'), false, 'not on the staff dashboard permission any more');
});

test('Access: the Sales Dashboard opens for an administrator holding both financial-oversight permissions, and for no one else', () => {
  const without = (permission) => ({ ...SALES_ADMIN, permissions: SALES_ADMIN.permissions.filter((held) => held !== permission) });
  assert.equal(canOpenPage(SALES_ADMIN, '/sales-dashboard'), true);
  assert.equal(canOpenPage(without('accounts.manage_initial_sales'), '/sales-dashboard'), false);
  assert.equal(canOpenPage(without('accounts.manage_sales_quotes'), '/sales-dashboard'), false);
  // A BDE holds manage_initial_sales for their own enquiries; a mentor neither.
  assert.equal(canOpenPage({ ...SALES_ADMIN, role: 'BDE' }, '/sales-dashboard'), false);
  assert.equal(canOpenPage(MENTOR, '/sales-dashboard'), false);
  const titles = harness.workspaceFor(without('accounts.manage_sales_quotes')).sections.flatMap((part) => part.items.map((item) => item.title));
  assert.equal(titles.includes('Sales Dashboard'), false);
});

chartTest('Sales Dashboard: this month by default; every figure as the API sends it, each balance opening its student’s Finance tab', async () => {
  serve({ [`GET ${SALES_DASHBOARD}`]: salesDashboard() });
  await open('/sales-dashboard', SALES_ADMIN);
  const [first] = calls('GET', SALES_DASHBOARD);
  const today = indianDay();
  assert.equal(first.params.from, `${today.slice(0, 8)}01`);
  assert.equal(first.params.to.slice(0, 7), today.slice(0, 7));
  assert.equal(pressed('This Month').getAttribute('aria-pressed'), 'true');
  const text = bodyText();
  for (const expected of [/Sales ValueAED 10,362/, /CollectedAED 5,777/, /New Enrollments4/, /Outstanding BalanceAED 4,585/,
    /Lead Conversion5%4 of 79 leads enrolled/, /New enrollments4 salesAED 9,31290%/, /AutoPay3 salesAED 6,30061%/,
    /Enrolled.*Paid and enrolled45%/, /AutoPay installment1 paymentAED 350/, /52 leads from these dates have no BDE yet/,
    /Payment links awaiting the parentAED 350 · 1 before enrollment1/]) {
    assert.match(text, expected);
  }
  // Zero rows of a breakdown are left out; zero stages of the funnel are not.
  assert.equal(text.includes('Balance payment'), false);
  const bdeRow = rows().find((row) => clean(row.textContent).startsWith('Bala BDE'));
  assert.equal(clean(bdeRow.textContent), 'Bala BDE2516% · 4/254AED 9,312AED 5,427');
  const balance = rows().find((row) => clean(row.textContent).startsWith('Arjun Menon'));
  assert.match(clean(balance.textContent), /Q-000004 · Initial enrollment · AutoPay.*AED 700 of AED 4,200AED 3,500On AutoPay/);
  assert.equal(balance.querySelector('a').getAttribute('href'), '/students/stu-1?tab=finance');
  assert.equal(link('Assign them').getAttribute('href'), '/leads?owner=unassigned');
  assert.match(text, /Needs attention.*Arjun Menon.*Q-000004 · AED 3,500 remaining.*Needs review/);
});

chartTest('Sales Dashboard: another span asks for its own dates; empty dates, a refusal and a failure each say so', async () => {
  serve({ [`GET ${SALES_DASHBOARD}`]: salesDashboard() });
  const page = await open('/sales-dashboard', SALES_ADMIN);
  await click(pressed('7 Days'));
  const latest = calls('GET', SALES_DASHBOARD).at(-1);
  assert.deepEqual(latest.params, { from: indianDay(-6), to: indianDay() });
  assert.equal(page.location().search, '?range=7d');
  await mounted.pop().unmount();

  const none = salesDashboard({
    summary: { ...salesDashboard().summary, sales_count: 0, sales_value: '0', payments: 0, collected: '0', leads: 0, enrolled_leads: 0, unassigned_leads: 0 },
    funnel: [{ stage: 'LEADS', label: 'Leads', count: 0 }],
    trend: { unit: 'day', buckets: buckets([['2026-11-11', '0', '0']]) },
  });
  serve({ [`GET ${SALES_DASHBOARD}`]: none });
  await open('/sales-dashboard', SALES_ADMIN);
  for (const expected of ['Nothing sold on these dates', 'No leads came in on these dates', 'Nothing received on these dates', 'Nothing sold or received on these dates']) {
    assert.ok(bodyText().includes(expected), expected);
  }
  assert.match(bodyText(), /Lead Conversion0%0 of 0 leads enrolled/);
  await mounted.pop().unmount();

  serve({ [`GET ${SALES_DASHBOARD}`]: () => fail(403, { detail: 'You do not have permission to perform this action.' }) });
  await open('/sales-dashboard', SALES_ADMIN);
  assert.match(bodyText(), /You don't have access to the sales dashboard\./);
  await mounted.pop().unmount();

  serve({ [`GET ${SALES_DASHBOARD}`]: () => fail(500, {}) });
  await open('/sales-dashboard', SALES_ADMIN);
  assert.match(bodyText(), /Could not load the sales dashboard\./);
});

chartTest('Sales Dashboard dates: Today | 7 Days | This Month | All Time | Custom; All Time asks for no first date and names the one counted from', async () => {
  const allTime = salesDashboard({ range: { from: '2025-01-03', to: indianDay(), all_time: true },
    trend: { unit: 'month', buckets: buckets([['2025-01-03', '500', '500']]) } });
  serve({ [`GET ${SALES_DASHBOARD}`]: (entry) => ok(entry.params.range === 'all' ? allTime : salesDashboard()) });
  const page = await open('/sales-dashboard?range=30d', SALES_ADMIN);
  const labels = [...document.querySelectorAll('button[aria-pressed]')].map((element) => clean(element.textContent));
  assert.deepEqual(labels, ['Today', '7 Days', 'This Month', 'All Time', 'Custom']);
  assert.equal(pressed('This Month').getAttribute('aria-pressed'), 'true', 'an old 30 Days link opens on the default');
  assert.deepEqual(calls('GET', SALES_DASHBOARD)[0].params, { from: `${indianDay().slice(0, 8)}01`, to: indianDay() }, 'this month up to today');

  await click(pressed('All Time'));
  assert.deepEqual(calls('GET', SALES_DASHBOARD).at(-1).params, { range: 'all' });
  assert.equal(page.location().search, '?range=all');
  assert.match(bodyText(), /All time: 3 Jan 2025 – .* · Indian dates \(IST\)/);
  assert.match(bodyText(), /month by month \(IST\)/);
  // Its counts open their lists on the dates the API counted.
  assert.equal(link('View all').getAttribute('href'), `/leads?from=2025-01-03&to=${indianDay()}`);
  await click(pressed('All Time'));
  assert.equal(calls('GET', SALES_DASHBOARD).length, 2, 'the span already shown is not read again');
});

chartTest('Sales Dashboard dates: figures read for other dates are not shown once the new dates fail to load', async () => {
  let failing = false;
  serve({ [`GET ${SALES_DASHBOARD}`]: () => (failing ? fail(500, {}) : ok(salesDashboard())) });
  await open('/sales-dashboard', SALES_ADMIN);
  assert.match(bodyText(), /Sales ValueAED 10,362/);
  failing = true;
  await click(pressed('All Time'));
  assert.match(bodyText(), /Could not load the sales dashboard\./);
  assert.ok(!bodyText().includes('AED 10,362'), "this month's figures are not offered as All Time's");
  // A failed refresh of the same dates keeps them, with the error above.
  failing = false;
  await click(pressed('This Month'));
  failing = true;
  await click(document.querySelector('button[aria-label="Refresh"]'));
  assert.match(bodyText(), /Could not load the sales dashboard\..*Sales ValueAED 10,362/);
});

// ------------------------------------------------------------------ additional hours (deferred payment)
const HOURS = `/api/sales/students/${PURCHASE_STUDENT}/additional-hours/`;
const ELIGIBILITY = `${HOURS}eligibility/`;
const ALLOCATION_ID = 'alloc-1';
const ALLOCATION = `/api/sales/additional-hours/${ALLOCATION_ID}/`;
const HOURS_PERMISSIONS = ['accounts.collect_additional_hours_payments', 'accounts.manage_additional_hours'];
const HOURS_ADMIN = { id: 'admin-h', role: 'ADMIN', permissions: ['accounts.view_all_students', 'accounts.create_additional_purchases', ...HOURS_PERMISSIONS] };
const HOURS_MENTOR = { ...BUYING_MENTOR, permissions: [...BUYING_MENTOR.permissions, 'accounts.collect_additional_hours_payments'] };
const hoursSummary = (extra = {}) => ({ hours_added: '3', payment_pending_hours: '3', amount: '150', received: '50', outstanding: '100',
  waived: '0', overdue_count: 0, overdue_amount: '0', ...extra });
const hoursPayment = (extra = {}) => ({ id: 'pay-1', amount: '50', currency: 'AED', method: 'TRANSFER', method_label: 'Account Transfer',
  payment_date: '2026-11-20', transaction_reference: 'UTR-11', notes: '', recorded_by: { id: 'mentor-1', name: 'Meera Mentor' },
  recorded_at: '2026-11-20T06:30:00+00:00', proof_name: 'receipt.png', proof_url: `${ALLOCATION}payments/pay-1/proof/`, voided: false, void: null, ...extra });
const allocation = (extra = {}) => ({ id: ALLOCATION_ID, reference: 'AH-000001',
  student: { id: PURCHASE_STUDENT, student_code: 'EDP00018', full_name: 'Arjun' },
  plan: { purchase_id: 'purchase-1', sale_id: 'initial-sale', kind: 'NEW', quote_reference: 'Q-000007', syllabus: 'Grade 6 CBSE',
    plan_type: 'REGULAR', plan_type_label: 'Regular' },
  chapter: { id: 'chapter-3', position: 3, name: 'Number Play' }, hours: '3', hours_status: 'ACTIVE', amount: '150', currency: 'AED',
  due_date: '2026-12-10', reason: 'Extra practice before the finals.', quota_before: '10', quota_after: '13',
  created_by: { id: 'admin-h', name: 'Asha Admin' }, created_at: '2026-11-20T05:00:00+00:00', status: 'PARTIALLY_PAID', paid_amount: '50',
  outstanding_amount: '100', waived_amount: '0', overdue: false, days_overdue: 0, last_payment_date: '2026-11-20', waived: null, withdrawn: null,
  can_record_payment: true, can_manage: true, can_void_payments: true, payments: [hoursPayment()], ...extra });
const hoursOverview = (extra = {}) => ({ student: { id: PURCHASE_STUDENT, student_code: 'EDP00018', full_name: 'Arjun', quota_source: 'PAYMENTS' },
  summary: hoursSummary(), allocations: [allocation()], can_create: true, ...extra });
const eligiblePlan = (extra = {}) => ({ id: 'purchase-1', sale_id: 'initial-sale', kind: 'NEW', kind_label: 'Initial enrollment',
  quote_reference: 'Q-000007', syllabus: 'Grade 6 CBSE', revision: 1, grade: 6, board: 'CBSE', plan_type: 'REGULAR', plan_type_label: 'Regular',
  class_mode: null, collection_mode: 'FULL', autopay_status: null, purchased_at: '2026-11-09T06:30:00+00:00', classes: '10', paid_classes: '10',
  credited_classes: '10', uncredited_classes: '0', unpaid_classes: '0', package_amount: '500', outstanding_amount: '0', payment_link_pending: false,
  rate_per_class: '50', additional_hours: '0', chapters: [{ id: 'chapter-1', position: 1, name: 'Patterns', classes: '4' },
    { id: 'chapter-3', position: 3, name: 'Number Play', classes: '4' }], uncredited_payments: [], ...extra });
const eligibility = (extra = {}) => ({ student: { id: PURCHASE_STUDENT, student_code: 'EDP00018', full_name: 'Arjun' }, eligible: true, problems: [],
  quota: { quota: '10', credited_plan_classes: '10', additional_hours: '0', expected_quota: '10', reconciles: true },
  plans: [eligiblePlan(), eligiblePlan({ id: 'purchase-2', kind: 'ADDITIONAL', kind_label: 'Additional purchase', quote_reference: 'Q-000020',
    syllabus: 'Grade 7 CBSE', plan_type: 'BRIDGE_COURSE', plan_type_label: 'Bridge Course', chapters: [] })], today: '2026-11-26', ...extra });
const hoursPage = (results, extra = {}) => ({ results, count: results.length, page: 1, page_size: 25,
  summary: hoursSummary(), ...extra });
const submitForm =(id) => fire(document.getElementById(id), new window.Event('submit', { bubbles: true, cancelable: true }));
const financeServe = (extra = {}) => ({
  [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(), [`GET ${FINANCE}`]: financeOverview(),
  [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([historyRow()]), [`GET ${HOURS}`]: hoursOverview(), ...extra,
});

test('A prefilled student’s imported history: listed read-only beside the purchases and in the payment history, never as a purchase', async () => {
  const imported = { sale_id: 'imported-sale', payments: 2, tuition_payments: 1, classes: '79', amount: '2627', token_amount: '100',
    first_payment_date: '2026-05-05', last_payment_date: '2026-05-24' };
  const importedRow = historyRow({ id: 'imported-balance', sale_id: 'imported-sale', purchase_kind: 'HISTORICAL',
    purchase_reference: 'Imported history · Token Balance Payment', payment_type: 'INITIAL', method: 'IMPORTED', method_label: 'Imported record · PG',
    collection_source: 'IMPORTED', transaction_reference: '', proof_url: null, proof_name: '', amount: '2527', classes: '79', payment_date: '2026-05-24',
    recorded_by: { id: 'admin', name: 'admin' }, imported: { source: 'Recurring sales sheet', source_file: 'recurring.csv', sheet_row: 20,
      sales_type: 'Token Balance Payment', original_payment_type: 'PG', evidence_url: 'https://example.slack.com/files/U1/F1/receipt.pdf', flags: [] } });
  const sales = [];
  serve({
    [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(),
    [`GET ${FINANCE}`]: financeOverview({ purchases: [], imported_history: imported,
      summary: { ...financeOverview().summary, purchased_classes: '79', paid_classes: '79', total_amount: '2627', paid_amount: '2627' } }),
    [`GET ${STUDENT_PAYMENTS}`]: ({ params }) => { sales.push(params?.sale ?? ''); return ok(paymentsPage([importedRow])); },
  });
  await open(financePath, BUYING_MENTOR);
  assert.match(bodyText(), /Purchases overview.*Imported historyBefore Eduport Plus · .*Source sheets2 payments imported from the source sheets; not a purchase79AED 2,627AED 2,627—Imported · read-onlyListed in Payment history/);
  assert.equal(Boolean(button('View details')), false, 'the imported history opens no purchase and offers nothing to collect');
  assert.match(bodyText(), /Imported from the recurring sales sheet by admin.*Initial purchaseImported history · Token Balance Payment.*Imported record · PG/);
  const screenshot = document.querySelector('a[aria-label="Open the payment screenshot (imported)"]');
  assert.equal(screenshot?.getAttribute('href'), 'https://example.slack.com/files/U1/F1/receipt.pdf');
  assert.equal(screenshot?.getAttribute('target'), '_blank');
  // The payment history can be narrowed to the imported payments, like any purchase's.
  await choose('Purchase', 'Imported history · before Eduport Plus');
  await settle();
  assert.equal(sales.at(-1), 'imported-sale');
});

test('Amounts: an imported payment keeps its fils; every whole amount prints exactly as before', () => {
  const whole = ['1890', '0', '100', '2627', '1234567', '1890.00', 1890, 0, '-50', '', null, undefined, 'x'];
  assert.deepEqual(whole.map((amount) => harness.exactAed(amount)), whole.map((amount) => harness.wholeAed(amount)));
  assert.deepEqual(['1890', 1890, '2627', '1234567', null].map((amount) => harness.wholeAed(amount)),
    ['AED 1,890', 'AED 1,890', 'AED 2,627', 'AED 1,234,567', '—']);
  assert.deepEqual(['892.5', '892.50', 892.5, '1872.5', '2520.5', '0.01', '193985.5', '9999999999999.99'].map((amount) => harness.exactAed(amount)),
    ['AED 892.50', 'AED 892.50', 'AED 892.50', 'AED 1,872.50', 'AED 2,520.50', 'AED 0.01', 'AED 193,985.50', 'AED 9,999,999,999,999.99']);
  // wholeAed itself is unchanged: a quote's figure to the fils still prints whole, as it always has.
  assert.deepEqual(['687.375', '892.5'].map((amount) => harness.wholeAed(amount)), ['AED 687', 'AED 893']);
});

test('A prefilled student’s imported payment to the fils: the Finance tab shows it and every total exactly, never rounded', async () => {
  const imported = { sale_id: 'imported-sale', payments: 3, tuition_payments: 3, classes: '53.5', amount: '1872.5', token_amount: '0',
    first_payment_date: '2026-05-05', last_payment_date: '2026-11-20' };
  const row = (id, amount, classes, payment_date, sheet_row) => historyRow({ id, sale_id: 'imported-sale', purchase_kind: 'HISTORICAL',
    purchase_reference: 'Imported history · EMI Payment', payment_type: 'INITIAL', method: 'IMPORTED', method_label: 'Imported record · PG',
    collection_source: 'IMPORTED', transaction_reference: '', proof_url: null, proof_name: '', amount, classes, payment_date,
    recorded_by: { id: 'admin', name: 'admin' }, imported: { source: 'Recurring sales sheet', source_file: 'recurring.csv', sheet_row,
      sales_type: 'EMI Payment', original_payment_type: 'PG', evidence_url: 'https://example.slack.com/files/U1/F1/receipt.pdf', flags: [] } });
  serve({
    [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: studentProfile(),
    [`GET ${FINANCE}`]: financeOverview({ purchases: [], imported_history: imported,
      summary: { ...financeOverview().summary, purchased_classes: '53.5', paid_classes: '53.5', total_amount: '1872.5', paid_amount: '1872.5' } }),
    [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([row('p3', '560', '16', '2026-11-20', 178), row('p2', '892.5', '25.5', '2026-10-08', 90),
      row('p1', '420', '12', '2026-05-05', 130)]),
  });
  await open(financePath, BUYING_MENTOR);
  assert.match(bodyText(), /Total amountAED 1,872\.50.*Paid amountAED 1,872\.50.*Pending amountAED 0/);
  assert.match(bodyText(), /3 payments imported from the source sheets; not a purchase53\.5AED 1,872\.50AED 1,872\.50—Imported · read-only/);
  // Each payment as its sheet states it: the whole ones exactly as before, the fils kept.
  assert.match(bodyText(), /AED 560.*16 classes.*AED 892\.50.*25\.5 classes.*AED 420.*12 classes/);
  assert.doesNotMatch(bodyText(), /AED 1,873|AED 893|AED 560\.00|AED 420\.00/);
});

test('Additional hours: on the Finance tab, apart from every tuition figure; an administrator adds hours after the API’s eligibility check', async () => {
  let created;
  serve(financeServe({
    [`GET ${ELIGIBILITY}`]: eligibility(),
    [`POST ${HOURS}`]: ({ data }) => { created = data; return ok(allocation({ id: 'alloc-2', reference: 'AH-000002', status: 'PENDING', paid_amount: '0',
      outstanding_amount: '150', payments: [] })); },
  }));
  await open(financePath, HOURS_ADMIN);
  // Its own card, own figures: the tuition summary still reads the purchases only.
  assert.match(bodyText(), /Total classes purchased10.*Purchases overview.*Additional hours.*None of these figures is part of the purchases, payment history or AutoPay above/);
  assert.match(bodyText(), /Hours added3 hrsPayment pending3 hrsAmountAED 150ReceivedAED 50OutstandingAED 100OverdueNone/);
  assert.match(bodyText(), /AH-000001.*Q-000007 · Grade 6 CBSE3\. Number Play3 hrsAED 150AED 50AED 100.*Partially paid/);
  await click(button('Add additional hours'));
  assert.equal(calls('GET', ELIGIBILITY).length, 1);
  const dialog = topDialog();
  assert.match(clean(dialog.textContent), /Initial enrollment · Q-000007.*Additional purchase · Q-000020/);
  assert.equal(button('Review', dialog).disabled, true, 'a plan, hours, amount, due date and reason first');
  await click(radio('Initial enrollment · Q-000007'));
  await pickOption('hours-chapter', 'chapter-3');
  await typeText(input('hours-hours'), '3');
  await typeText(input('hours-amount'), '150');
  assert.match(clean(dialog.textContent), /A guide only: at this plan’s AED 50 a class, AED 150/);
  await typeText(input('hours-due'), '2026-12-10');
  await typeText(input('hours-reason'), 'Extra practice before the finals.');
  await submitForm('add-hours-form');
  assert.match(clean(topDialog().textContent), /Add these hours now\?.*Arjun · EDP00018.*Q-000007 · Grade 6 CBSE · Regular.*3\. Number Play.*3 hrs · quota 10 hrs → 13 hrs now.*AED 150 due by/);
  await click(button('Add hours', topDialog()));
  const { request_id: requestId, ...rest } = created;
  assert.match(requestId, /^[0-9a-f-]{36}$/);
  assert.deepEqual(rest, { purchase: 'purchase-1', chapter: 'chapter-3', hours: '3', amount: '150', due_date: '2026-12-10',
    reason: 'Extra practice before the finals.', confirm_duplicate: false });
  assert.match(bodyText(), /3 hrs added to the quota \(AH-000002\); AED 150 due by/);
  assert.equal(calls('GET', HOURS).length, 2, 'the card reloads its own figures');
  assert.equal(calls('GET', FINANCE).length, 1, 'the tuition figures are not touched');
});

test('Additional hours: a prefilled student with no purchase has hours added against the imported history -- no chapter or rate, and more than 50 hours', async () => {
  let created;
  const historyPlan = eligiblePlan({ id: 'imported-sale', sale_id: 'imported-sale', kind: 'HISTORICAL', kind_label: 'Imported history',
    quote_reference: null, syllabus: null, revision: null, grade: null, board: null, plan_type: null, plan_type_label: null, collection_mode: null,
    classes: '40', paid_classes: '40', credited_classes: '40', package_amount: '1400', rate_per_class: null, imported_payments: 6, max_hours: '200',
    chapters: [] });
  const owed = allocation({ reference: 'AH-000009', chapter: null, hours: '54', amount: '1890', status: 'PENDING', paid_amount: '0',
    outstanding_amount: '1890', quota_before: '40', quota_after: '94', last_payment_date: null, payments: [], reason: 'Hours attended beyond those paid.',
    plan: { purchase_id: null, sale_id: 'imported-sale', kind: 'HISTORICAL', kind_label: 'Imported history', quote_reference: null, syllabus: null,
      plan_type: null, plan_type_label: null } });
  serve(financeServe({
    [`GET ${HOURS}`]: hoursOverview({ allocations: [owed],
      summary: hoursSummary({ hours_added: '54', payment_pending_hours: '54', amount: '1890', received: '0', outstanding: '1890' }) }),
    [`GET ${ELIGIBILITY}`]: eligibility({ quota: { quota: '40', credited_plan_classes: '40', additional_hours: '0', expected_quota: '40', reconciles: true },
      plans: [historyPlan] }),
    [`POST ${HOURS}`]: ({ data }) => { created = data; return ok(owed); },
    [`GET ${ALLOCATION}`]: owed,
  }));
  await open(financePath, HOURS_ADMIN);
  assert.match(bodyText(), /AH-000009.*Imported historyNot chapter-specific54 hrsAED 1,890AED 0AED 1,890.*Pending/);
  assert.doesNotMatch(bodyText(), /null|undefined/);
  await click(button('Add additional hours'));
  const dialog = topDialog();
  assert.equal(radio('Imported history').checked, true, 'the one choice is made for you');
  assert.match(clean(dialog.textContent), /Imported historyFrom the earlier records: 40 classes paid · 6 payments imported.*No plan or chapter applies/);
  assert.equal(input('hours-chapter'), null, 'no chapter against the imported history');
  await typeText(input('hours-hours'), '54');
  await typeText(input('hours-amount'), '1890');
  assert.doesNotMatch(clean(dialog.textContent), /A guide only/, 'no rate to guide the amount');
  assert.match(clean(dialog.textContent), /Up to 200 hrs at a time against the imported history/);
  await typeText(input('hours-due'), '2026-12-10');
  await typeText(input('hours-reason'), 'Hours attended beyond those paid.');
  await submitForm('add-hours-form');
  const review = clean(topDialog().textContent);
  assert.match(review, /Add these hours now\?.*PlanImported historyHours54 hrs · quota 40 hrs → 94 hrs nowAmountAED 1,890 due by/);
  assert.doesNotMatch(review, /Chapter/);
  assert.match(review, /Already paid\? Once the hours are added, open them and record the payment/);
  await click(button('Add hours', topDialog()));
  const { request_id: requestId, ...rest } = created;
  assert.match(requestId, /^[0-9a-f-]{36}$/);
  assert.deepEqual(rest, { imported_history: 'imported-sale', hours: '54', amount: '1890', due_date: '2026-12-10',
    reason: 'Hours attended beyond those paid.', confirm_duplicate: false });
  assert.match(bodyText(), /54 hrs added to the quota \(AH-000009\); AED 1,890 due by/);
  // Its details: what it was added against, and the payment still to record.
  await click(button('View AH-000009'));
  assert.match(bodyText(), /Additional hours AH-000009.*PlanImported history.*Quota 40 hrs → 94 hrs when added/);
  assert.ok(button('Record payment'));
  await mounted.pop().unmount();

  // The pending list names it the same way.
  serve({ [`GET /api/sales/additional-hours/`]: hoursPage([owed]) });
  await open('/additional-hours', HOURS_ADMIN);
  assert.match(bodyText(), /AH-000009.*Imported history/);
  assert.doesNotMatch(bodyText(), /null|undefined/);
});

test('Additional hours: whatever keeps hours from being added is shown as the API states it; a likely duplicate is confirmed once', async () => {
  const problems = [
    { code: 'PAID_CLASSES_NOT_CREDITED', message: '4 paid classes (4 hrs) were never added to this student’s quota. Resolve this payment/quota mismatch before adding hours.',
      payments: [{ payment_id: 'p-9', payment_date: '2026-11-15', amount: '200', classes: '4', payment_type: 'BALANCE', quote_reference: 'Q-000007' }] },
    { code: 'PLAN_CLASSES_UNPAID', message: 'A plan still has unpaid classes.', plans: [{ quote_reference: 'Q-000020', syllabus: 'Grade 7 CBSE',
      kind: 'ADDITIONAL', unpaid_classes: '10', outstanding_amount: '333', autopay_status: null, collection_mode: 'FULL' }] },
  ];
  serve(financeServe({ [`GET ${ELIGIBILITY}`]: eligibility({ eligible: false, problems }) }));
  await open(financePath, HOURS_ADMIN);
  await click(button('Add additional hours'));
  const text = clean(topDialog().textContent);
  assert.match(text, /Paid classes not added to the quota4 paid classes \(4 hrs\) were never added.*Nov 15, 2026 · AED 200 · 4 classes · Balance payment · Q-000007/);
  assert.match(text, /A plan still has unpaid classes.*Q-000020 · Grade 7 CBSE · 10 classes unpaid · AED 333 outstanding/);
  assert.equal(button('Review', topDialog()), undefined, 'no form while the API refuses');
  assert.ok(button('Close', topDialog()));
  await mounted.pop().unmount();

  const bodies = [];
  serve(financeServe({
    [`GET ${ELIGIBILITY}`]: eligibility({ plans: [eligiblePlan()] }),
    [`POST ${HOURS}`]: ({ data }) => {
      bodies.push(data);
      return data.confirm_duplicate ? ok(allocation({ id: 'alloc-3', reference: 'AH-000003' }))
        : fail(409, { error: 'POSSIBLE_DUPLICATE', message: '3 hrs were already added against this plan on 20 Nov 2026 by Asha Admin (AH-000001).' });
    },
  }));
  await open(financePath, HOURS_ADMIN);
  await click(button('Add additional hours'));
  assert.equal(radio('Initial enrollment · Q-000007').checked, true, 'one plan is chosen for you');
  await typeText(input('hours-hours'), '3');
  await typeText(input('hours-amount'), '150');
  await typeText(input('hours-due'), '2026-12-10');
  await typeText(input('hours-reason'), 'More practice.');
  await submitForm('add-hours-form');
  await click(button('Add hours', topDialog()));
  assert.match(clean(topDialog().textContent), /Possible duplicate3 hrs were already added against this plan/);
  assert.equal(button('Add hours', topDialog()).disabled, true);
  await click(checkbox('These are further hours'));
  await click(button('Add hours', topDialog()));
  assert.equal(bodies.length, 2);
  assert.equal(bodies[1].request_id, bodies[0].request_id, 'the same request, confirmed');
  assert.deepEqual([bodies[0].confirm_duplicate, bodies[1].confirm_duplicate, bodies[1].chapter], [false, true, null]);
  assert.match(bodyText(), /added to the quota \(AH-000003\)/);
});

test('Additional hours: a mentor reads their student’s hours and records a payment with its receipt -- never adds, changes or voids', async () => {
  let posted;
  const mentorView = { can_manage: false, can_void_payments: false };
  serve(financeServe({
    [`GET ${HOURS}`]: hoursOverview({ can_create: false, allocations: [allocation(mentorView)] }),
    [`GET ${ALLOCATION}`]: allocation(mentorView),
    [`POST ${ALLOCATION}payments/`]: ({ data }) => { posted = data; return ok({ payment: hoursPayment({ id: 'pay-2', amount: '60' }),
      allocation: allocation({ ...mentorView, paid_amount: '110', outstanding_amount: '40', payments: [hoursPayment(), hoursPayment({ id: 'pay-2', amount: '60' })] }) }); },
  }));
  await open(financePath, HOURS_MENTOR);
  assert.equal(button('Add additional hours'), undefined);
  await click(button('View AH-000001'));
  assert.match(bodyText(), /Additional hours AH-000001.*Partially paid.*Hours in the quota/);
  assert.match(bodyText(), /Chapter3\. Number PlayFor reference: the hours belong to the overall quota\./);
  assert.match(bodyText(), /Quota 10 hrs → 13 hrs when added/);
  for (const label of ['Change due date or amount', 'Waive what is due', 'Withdraw hours', 'Void payment of AED 50']) {
    assert.equal(button(label), undefined, `${label} is the administrators'`);
  }
  await click(button('Record payment'));
  const form = topDialog();
  assert.equal(button('Record payment', form).disabled, true, 'an amount, a receipt and the confirmation first');
  await click(button('Pay the full AED 100 still due', form));
  assert.equal(input('hours-payment-amount').value, '100');
  await typeText(input('hours-payment-amount'), '60');
  await pickOption('hours-payment-method', 'AJAS_UAE');
  // Stripe is a method of its own here (a link the parent pays), never a receipt recorded by hand.
  assert.deepEqual([...input('hours-payment-method').options].map((option) => option.value), ['STRIPE', 'TRANSFER', 'AJAS_UAE', 'AJAS_INDIA']);
  await typeText(input('hours-payment-reference'), 'UTR-22');
  const receipt = new File(['test PNG bytes'], 'receipt.png', { type: 'image/png' });
  Object.defineProperty(input('hours-payment-proof'), 'files', { configurable: true, value: [receipt] });
  await fire(input('hours-payment-proof'), new window.Event('change', { bubbles: true }));
  assert.equal(button('Record payment', form).disabled, true);
  await click(checkbox('actually been received'));
  await submitForm('hours-payment-form');
  assert.deepEqual(Object.fromEntries([...posted.entries()].filter(([key]) => !['request_id', 'proof', 'payment_date'].includes(key))), {
    amount: '60', method: 'AJAS_UAE', transaction_reference: 'UTR-22', notes: '', received_confirmed: 'true', confirm_duplicate: 'false' });
  assert.equal(posted.get('proof').name, 'receipt.png');
  assert.match(bodyText(), /Payment recorded\. AED 40 still due\./);
  assert.match(bodyText(), /AED 60/);
});

test('Additional hours: an administrator changes the due date, voids a payment with its kind and reason, and the API’s refusals are shown', async () => {
  let changed, voided;
  serve(financeServe({
    [`GET ${ALLOCATION}`]: allocation(),
    [`PATCH ${ALLOCATION}`]: ({ data }) => { changed = data; return ok(allocation({ due_date: '2026-12-20' })); },
    [`POST ${ALLOCATION}payments/pay-1/void/`]: ({ data }) => { voided = data; return ok(allocation({ status: 'PENDING', paid_amount: '0',
      outstanding_amount: '150', payments: [hoursPayment({ voided: true, void: { at: '2026-11-21T05:00:00+00:00', by: { id: 'admin-h', name: 'Asha Admin' },
        kind: 'REFUNDED', kind_label: 'Refunded to the payer', reason: 'Money returned.' } })] })); },
    [`POST ${ALLOCATION}withdraw/`]: () => fail(409, { error: 'HOURS_IN_USE', message: 'Only 2 hrs of the student’s quota are unbooked, so these 3 hrs cannot be withdrawn. Waive the payment instead.' }),
  }));
  // Opened straight from the pending list's link.
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  assert.match(bodyText(), /Additional hours AH-000001/);
  assert.equal(calls('GET', ALLOCATION).length, 1);

  await click(button('Change due date or amount'));
  assert.equal(input('change-hours-due').value, '2026-12-10');
  assert.equal(input('change-hours-amount').value, '150');
  await typeText(input('change-hours-due'), '2026-12-20');
  await typeText(input('change-hours-reason'), 'The parent asked for ten more days.');
  await submitForm('change-hours-form');
  assert.deepEqual(changed, { due_date: '2026-12-20', change_reason: 'The parent asked for ten more days.' }, 'only what changed');
  assert.match(bodyText(), /Change saved\./);

  await click(button('Void payment of AED 50'));
  assert.match(clean(topDialog().textContent), /AED 50 recorded on Nov 20, 2026 stops counting and AED 50 is due again/);
  await pickOption('void-hours-kind', 'REFUNDED');
  assert.equal(button('Void payment', topDialog()).disabled, true, 'a reason first');
  await typeText(input('void-hours-reason'), 'Money returned.');
  await click(button('Void payment', topDialog()));
  assert.deepEqual(voided, { kind: 'REFUNDED', reason: 'Money returned.' });
  assert.match(bodyText(), /Payment voided\. AED 150 still due\..*Voided.*Refunded to the payer · Money returned\./);
  assert.equal(button('Void payment of AED 50'), undefined, 'a voided payment is never voided again');

  await click(button('Withdraw hours'));
  await typeText(input('close-hours-reason'), 'Given by mistake.');
  await click(button('Withdraw hours', topDialog()));
  assert.match(clean(topDialog().textContent), /Only 2 hrs of the student’s quota are unbooked, so these 3 hrs cannot be withdrawn/);
});

test('Additional hours: the pending list opens on what is still owed, filters by status and due dates, and opens each on its student’s Finance tab', async () => {
  const overdue = allocation({ overdue: true, days_overdue: 3, due_date: '2026-11-23', status: 'PENDING', paid_amount: '0', outstanding_amount: '150' });
  serve({ [`GET /api/sales/additional-hours/`]: ({ params }) => ok(hoursPage(params.overdue ? [overdue] : [allocation()],
    params.overdue ? { summary: hoursSummary({ overdue_count: 1, overdue_amount: '150' }) } : {})) });
  const page = await open('/additional-hours', HOURS_MENTOR);
  assert.deepEqual(calls('GET', '/api/sales/additional-hours/')[0].params, { page: 1, page_size: 25, status: 'OPEN' });
  assert.match(bodyText(), /Additional Hours.*Still dueAED 100OverdueNoneHours with payment pending3 hrsReceivedAED 50/);
  // The totals are the API's for every matching allocation, not this page's rows alone, and say so.
  assert.ok(document.querySelector('dl[aria-label="Totals for all additional hours matching these filters, across every page"]'));
  assert.match(bodyText(), /ArjunEDP00018AH-000001Q-000007 · Grade 6 CBSE3\. Number Play3 hrsAED 150AED 50AED 100/);
  assert.equal(link('Arjun').getAttribute('href'), `/students/${PURCHASE_STUDENT}?tab=finance&hours=${ALLOCATION_ID}`);
  await choose('Filter by status', 'Overdue');
  assert.deepEqual(calls('GET', '/api/sales/additional-hours/').at(-1).params, { page: 1, page_size: 25, overdue: 'true' });
  assert.match(page.location().search, /view=OVERDUE/);
  assert.match(bodyText(), /Overdue1 · AED 150.*overdue 3 days/);
  await typeText(input('hours-due-from'), '2026-11-01');
  assert.deepEqual(calls('GET', '/api/sales/additional-hours/').at(-1).params, { page: 1, page_size: 25, overdue: 'true', due_from: '2026-11-01' });
  await click(button('Clear all filters'));
  assert.deepEqual(calls('GET', '/api/sales/additional-hours/').at(-1).params, { page: 1, page_size: 25, status: 'OPEN' });
  await mounted.pop().unmount();

  serve({ [`GET /api/sales/additional-hours/`]: hoursPage([], { summary: hoursSummary({ outstanding: '0', received: '0', payment_pending_hours: '0' }) }) });
  await open('/additional-hours', HOURS_MENTOR);
  assert.match(bodyText(), /Nothing is owed for additional hours/);
  await mounted.pop().unmount();
  serve({ [`GET /api/sales/additional-hours/`]: () => fail(403, { detail: 'You do not have permission to perform this action.' }) });
  await open('/additional-hours', HOURS_MENTOR);
  assert.match(bodyText(), /You don't have access to additional hours\./);
  await mounted.pop().unmount();
  serve({ [`GET /api/sales/additional-hours/`]: () => fail(500, {}) });
  await open('/additional-hours', HOURS_MENTOR);
  assert.match(bodyText(), /Could not load the additional hours\./);
});

test('Additional hours: the pending list is the Admin Hub’s (Sales & Finance) and a mentor’s, on either permission; no one else’s', () => {
  const adminSection = harness.workspaceFor(HOURS_ADMIN).sections.find((part) => part.label === 'Sales & Finance');
  assert.ok(adminSection.items.some((item) => item.url === '/additional-hours' && item.title === 'Additional Hours'));
  const mentorItems = harness.workspaceFor(HOURS_MENTOR).sections.flatMap((part) => part.items);
  assert.ok(mentorItems.some((item) => item.url === '/additional-hours'));
  assert.equal(canOpenPage(HOURS_ADMIN, '/additional-hours'), true);
  assert.equal(canOpenPage(HOURS_MENTOR, '/additional-hours'), true);
  assert.equal(canOpenPage(BUYING_MENTOR, '/additional-hours'), false, 'not on the purchases permission');
  assert.equal(canOpenPage({ id: 't', role: 'TUTOR', permissions: ['accounts.view_tutored_students'] }, '/additional-hours'), false);
  assert.equal(canOpenPage({ id: 'b', role: 'BDE', permissions: ['accounts.manage_initial_sales'] }, '/additional-hours'), false);
  assert.ok(!harness.workspaceFor(BUYING_MENTOR).sections.flatMap((part) => part.items).some((item) => item.url === '/additional-hours'));
  assert.equal(harness.describeActivity({ action: 'additional_hours.create', context: { hours: '3', amount: '150', due_date: '2026-12-10' } }),
    'Added 3 hrs to the quota, AED 150 due by 2026-12-10');
  assert.equal(harness.actionLabels['additional_hours.payment_void'], 'Additional hours payment voided');
});

// Radix tabs open on mousedown.
const showTab = (name) => fire([...document.querySelectorAll('[role="tab"]')].find((tab) => clean(tab.textContent).startsWith(name)),
  new window.MouseEvent('mousedown', { bubbles: true, cancelable: true, button: 0 }));

test('Profile: the Overview shows the class quota a payment in Finance moved -- read again quietly, only when it may have changed, never twice for one change', async () => {
  const PROFILE = `/api/students/${PURCHASE_STUDENT}/profile/`;
  const profileReads = () => calls('GET', PROFILE).length;
  const spinner = () => document.querySelector('svg.size-8.animate-spin');
  let quota = 14, gate = null, failing = false;
  const profile = () => {
    const answer = studentProfile();
    answer.stats = { ...answer.stats, quota: { purchased: quota, used_hours: 4, remaining_hours: quota - 4, historical_attended_hours: 4 } };
    return answer;
  };
  serve({
    // A read is answered with the quota at the moment it arrives; `gate` holds the answer back, `failing` refuses it.
    [`GET ${PROFILE}`]: () => {
      if (failing) return fail(500, { message: 'The profile could not be read.' });
      const answer = profile();
      return gate ? gate.then(() => ({ status: 200, data: answer })) : ok(answer);
    },
    [`GET ${FINANCE}`]: () => ok(financeOverview({ summary: { ...financeOverview().summary, class_quota: String(quota) } })),
    [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([]),
  });

  await open(`/students/${PURCHASE_STUDENT}`, BUYING_MENTOR);
  assert.equal(profileReads(), 1, 'opening the profile reads it once');
  assert.match(bodyText(), /Paid quota14 hrs.*Remaining10 hrs/);

  // Leaving for Finance reads nothing. A payment completes elsewhere, which Finance has not read: coming back to the
  // Overview reads the profile, and the Overview keeps showing what it had, with no spinner, until the answer comes.
  await showTab('Finance');
  assert.equal(profileReads(), 1);
  assert.equal(calls('GET', FINANCE).length, 1);
  quota = 19;
  let release;
  gate = new Promise((resolve) => { release = resolve; });
  await showTab('Overview');
  assert.equal(profileReads(), 2, 'one read on coming back');
  assert.equal(spinner(), null, 'no page spinner for a quiet read');
  assert.ok(document.querySelector('[role="tablist"]'), 'the page stays up while it reads');
  assert.match(bodyText(), /Paid quota14 hrs.*Remaining10 hrs/);
  await act(async () => { release(); });
  await settle();
  gate = null;
  assert.match(bodyText(), /Paid quota19 hrs.*Remaining15 hrs/);
  assert.equal(profileReads(), 2);

  // In Finance, a read that finds the quota moved tells the page at once; one that finds it unchanged tells it nothing.
  await showTab('Finance');
  assert.equal(profileReads(), 2);
  quota = 24;
  await click(button('Refresh'));
  assert.equal(profileReads(), 3, 'a payment seen in Finance refreshes the profile while Finance is still open');
  await click(button('Refresh'));
  assert.equal(calls('GET', FINANCE).length, 4);
  assert.equal(profileReads(), 3, 'the quota did not move again: no read');
  await showTab('Overview');
  assert.match(bodyText(), /Paid quota24 hrs.*Remaining20 hrs/);
  await showTab('Overview');
  await settle();
  assert.equal(profileReads(), 4, 'the one read on coming back, and none for staying on the Overview');

  // A quiet read that fails leaves the page as it was, not an error page.
  await showTab('Finance');
  failing = true;
  await showTab('Overview');
  assert.equal(profileReads(), 5);
  assert.doesNotMatch(bodyText(), /Failed to load this student|could not be read/);
  assert.match(bodyText(), /Paid quota24 hrs.*Remaining20 hrs/);
});

test('Profile: opening a student on the Finance tab reads the profile once; going back to the Overview from another tab reads nothing more', async () => {
  const PROFILE = `/api/students/${PURCHASE_STUDENT}/profile/`;
  serve({ [`GET ${PROFILE}`]: studentProfile(), [`GET ${STUDENT_PAYMENTS}`]: paymentsPage([]), [`GET ${FINANCE}`]: financeOverview() });
  await open(financePath, BUYING_MENTOR);
  assert.equal(calls('GET', PROFILE).length, 1);
  assert.match(bodyText(), /Purchases overview/);
  // Notes belongs to no one's money: the Overview does not read the profile again for it.
  await showTab('Notes');
  await showTab('Overview');
  assert.equal(calls('GET', PROFILE).length, 1);
});

test('Additional hours: the profile says the class quota includes them, and how much is still to be paid for; no card for an account the API does not answer', async () => {
  const profile = studentProfile({ additional_hours: { active_hours: '3', payment_pending_hours: '3' },
    learning_plan: { syllabus: 'Grade 6 CBSE', revision: 1, plan_type: 'REGULAR', class_mode: null, purchased_classes: '10', paid_classes: '13', chapters: [] } });
  profile.stats = { ...profile.stats, quota: { purchased: 13, used_hours: 2, remaining_hours: 11 } };
  serve({ [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: profile });
  await open(`/students/${PURCHASE_STUDENT}`, HOURS_ADMIN);
  assert.match(bodyText(), /Class quota13 hrs.*Includes 3 additional hrs, 3 hrs with payment pending\./);
  assert.match(bodyText(), /of 13 hrs, incl\. 3 additional/);
  assert.match(bodyText(), /Class quota \(hrs\)13 · incl\. 3 additional hrs, 3 payment pending/);
  assert.doesNotMatch(bodyText(), /Paid quota/);
  await mounted.pop().unmount();

  // Without additional hours, the profile reads as it always has.
  const plain = studentProfile({ learning_plan: { ...profile.student.learning_plan, paid_classes: '10' } });
  plain.stats = { ...plain.stats, quota: { purchased: 10, used_hours: 2, remaining_hours: 8 } };
  serve({ [`GET /api/students/${PURCHASE_STUDENT}/profile/`]: plain });
  await open(`/students/${PURCHASE_STUDENT}`, HOURS_ADMIN);
  assert.match(bodyText(), /of 10 hrs paid/);
  assert.match(bodyText(), /Paid quota10 hrs/);
  assert.match(bodyText(), /Paid class quota10/);
  await mounted.pop().unmount();

  serve(financeServe({ [`GET ${HOURS}`]: () => fail(403, { detail: 'You do not have permission to perform this action.' }) }));
  await open(financePath, BUYING_MENTOR);
  assert.match(bodyText(), /Purchases overview/);
  assert.doesNotMatch(bodyText(), /Additional hours/);
});

test('Additional hours: a due date the API finds past is shown under the due-date field, in both dialogs; other refusals stay general', async () => {
  const PAST = 'Choose today or a later due date.';
  const occurrences = (root, text) => clean(root.textContent).split(text).length - 1;
  let creates = 0;
  serve(financeServe({
    [`GET ${ELIGIBILITY}`]: eligibility({ plans: [eligiblePlan()] }),
    [`POST ${HOURS}`]: () => (++creates === 1 ? fail(400, { error: 'DUE_DATE_PAST', message: PAST })
      : fail(409, { error: 'PLAN_NOT_STUDENTS', message: 'Choose one of this student’s own plans.' })),
    [`GET ${ALLOCATION}`]: allocation(),
    [`PATCH ${ALLOCATION}`]: () => fail(400, { error: 'DUE_DATE_PAST', message: PAST }),
  }));
  await open(financePath, HOURS_ADMIN);
  await click(button('Add additional hours'));
  await typeText(input('hours-hours'), '3');
  await typeText(input('hours-amount'), '150');
  await typeText(input('hours-due'), '2026-11-01');
  await typeText(input('hours-reason'), 'More practice.');
  await submitForm('add-hours-form');
  await click(button('Add hours', topDialog()));
  // Back on the form, the message under the due date -- once, and not as the dialog's own error.
  assert.ok(input('hours-due'), 'the form is shown again');
  assert.match(clean(input('hours-due').parentElement.textContent), /Choose today or a later due date\./);
  assert.equal(occurrences(topDialog(), PAST), 1);
  assert.equal([...topDialog().querySelectorAll('[role="alert"]')].some((node) => node.textContent.includes(PAST)), false);
  // Any other refusal is still the dialog's own error.
  await submitForm('add-hours-form');
  await click(button('Add hours', topDialog()));
  assert.ok([...topDialog().querySelectorAll('[role="alert"]')].some((node) => node.textContent.includes('Choose one of this student’s own plans.')));
  assert.equal(occurrences(topDialog(), PAST), 0, 'the earlier field error is cleared');
  await mounted.pop().unmount();

  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  await click(button('Change due date or amount'));
  await typeText(input('change-hours-due'), '2026-11-01');
  await typeText(input('change-hours-reason'), 'Parent asked.');
  await submitForm('change-hours-form');
  assert.match(clean(input('change-hours-due').parentElement.textContent), /Choose today or a later due date\./);
  assert.equal(occurrences(topDialog(), PAST), 1, 'under the field only, not repeated as the dialog’s error');
});

// ------------------------------------------------------------------ additional hours · Stripe links
const LINK_URL = 'https://checkout.stripe.com/c/pay/hours1';
const stripeCheckout = (extra = {}) => ({ id: 'link-1', amount: '100', currency: 'AED', status: 'OPEN', status_label: 'Open', checkout_url: LINK_URL,
  message: null, created_by: { id: 'admin-h', name: 'Asha Admin' }, created_at: '2026-11-26T05:00:00+00:00', closed_at: null, ...extra });
const linkable = (extra = {}) => allocation({ can_generate_link: true, stripe_configured: true, open_checkout: null, checkouts: [], ...extra });
const withLink = (checkout = stripeCheckout(), extra = {}) => allocation({ can_record_payment: false, can_generate_link: false, stripe_configured: true,
  open_checkout: checkout, checkouts: [checkout], ...extra });
const linkSection = (root = document) => root.querySelector('[aria-label="Stripe payment link"]');
const linkHistory = (root = document) => root.querySelector('[aria-label="Stripe link history"]');
// The page itself, without the dialog's portal: no Stripe link card or history of its own.
const assertNoStripeOnPage = () => {
  assert.equal(topDialog(), undefined, 'the dialog is closed');
  assert.equal(linkSection(), null, 'no open-link card on the page');
  assert.equal(linkHistory(), null, 'no Stripe link history on the page');
  assert.equal(button('Generate Stripe payment link'), undefined, 'no separate Stripe action on the page');
};
const methodOptions = () => [...input('hours-payment-method').options].map((option) => [option.value, option.disabled]);
const DIRECT_FIELDS = ['hours-payment-amount', 'hours-payment-date', 'hours-payment-proof', 'hours-payment-reference', 'hours-payment-notes'];

test('Additional hours · Stripe: one Record payment action; Stripe there generates a link, shows its controls and history, and expiring it frees the hours again', async () => {
  let linked, expired = false;
  const copiedTexts = [];
  Object.defineProperty(window.navigator, 'clipboard', { configurable: true, value: { writeText: async (text) => { copiedTexts.push(text); } } });
  serve(financeServe({
    [`GET ${ALLOCATION}`]: linkable(),
    [`POST ${ALLOCATION}stripe-links/`]: ({ data }) => { linked = data; return ok({ checkout: stripeCheckout(), allocation: withLink() }); },
    [`POST ${ALLOCATION}stripe-links/link-1/expire/`]: () => { expired = true;
      return ok(linkable({ checkouts: [stripeCheckout({ status: 'EXPIRED', status_label: 'Expired', checkout_url: null, message: 'Expired by Asha Admin.' })] })); },
  }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  assertNoStripeOnPage();
  await click(button('Record payment'));
  assert.deepEqual(methodOptions(), [['STRIPE', false], ['TRANSFER', false], ['AJAS_UAE', false], ['AJAS_INDIA', false]]);
  assert.equal(input('hours-payment-method').value, 'TRANSFER', 'a direct method first, as before');
  await pickOption('hours-payment-method', 'STRIPE');
  // Stripe: no receipt, date, reference, notes or received confirmation -- what is due and the amount to collect.
  for (const id of DIRECT_FIELDS) assert.equal(input(id), null, `${id} is hidden for Stripe`);
  assert.equal(checkbox('actually been received'), undefined);
  assert.match(clean(topDialog().textContent), /Send the parent a Stripe payment link\..*OutstandingAED 100.*recorded only when Stripe confirms it, and the student’s quota does not change/);
  assert.equal(input('stripe-link-amount').value, '100', 'all that is still due by default');
  assert.equal(button('Record payment', topDialog()), undefined);
  await click(button('Generate Stripe payment link', topDialog()));
  assert.match(linked.request_id, /^[0-9a-f-]{36}$/);
  assert.equal(linked.amount, '100');
  assert.equal(calls('POST', `${ALLOCATION}payments/`).length, 0, 'generating a link records no payment');
  assert.match(bodyText(), /Stripe payment link for AED 100 ready to share\./);
  // The link's controls, in the dialog only.
  const inDialog = linkSection(topDialog());
  assert.match(clean(inDialog.textContent), /Stripe payment link · AED 100Open.*Created by Asha Admin/);
  assert.equal(inDialog.querySelector('input[aria-label="Payment link"]').value, LINK_URL);
  assert.equal(document.querySelectorAll('[aria-label="Stripe payment link"]').length, 1, 'not repeated on the page');
  await click(button('Copy link', inDialog));
  assert.deepEqual(copiedTexts, [LINK_URL]);
  assert.ok(button('Copied', inDialog));
  assert.equal([...inDialog.querySelectorAll('a')].find((a) => clean(a.textContent) === 'Open').getAttribute('href'), LINK_URL);
  assert.match([...inDialog.querySelectorAll('a')].find((a) => clean(a.textContent) === 'WhatsApp').href, /wa\.me\/\?text=.*AH-000001.*checkout\.stripe\.com/);
  await click(button('Expire link', inDialog));
  await click(button('Expire link', topDialog()));
  assert.equal(expired, true);
  assert.match(bodyText(), /Payment link expired\./);
  assert.ok(button('Generate Stripe payment link', topDialog()), 'a new link may be generated');
  assert.match(clean(linkHistory(topDialog()).textContent), /Earlier Stripe links.*Expired.*AED 100 · Asha Admin.*Expired by Asha Admin\./);
  await click(button('Close', topDialog()));
  assertNoStripeOnPage();
  assert.doesNotMatch(bodyText(), /Earlier Stripe links|Expired by Asha Admin/);
  // The history is back in the dialog, under Stripe -- never beside a direct method.
  await click(button('Record payment'));
  assert.equal(linkHistory(topDialog()), null, 'a direct method shows only its own form');
  await pickOption('hours-payment-method', 'STRIPE');
  assert.match(clean(linkHistory(topDialog()).textContent), /Expired.*Expired by Asha Admin\./);
});

test('Additional hours · Stripe: switching between Stripe and a direct method starts the other side clean; between direct methods what was typed stays', async () => {
  serve(financeServe({
    [`GET ${ALLOCATION}`]: linkable(),
    [`POST ${ALLOCATION}payments/`]: () => fail(400, { error: 'VALIDATION_ERROR', message: 'Check the payment.', fields: { amount: ['Ensure this value is greater than or equal to 1.'] } }),
    [`POST ${ALLOCATION}stripe-links/`]: () => fail(409, { error: 'EXCEEDS_OUTSTANDING', message: 'The link can be for at most the AED 100 still due.', outstanding: '100' }),
  }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  await click(button('Record payment'));
  await typeText(input('hours-payment-amount'), '30');
  await typeText(input('hours-payment-reference'), 'UTR-30');
  await pickOption('hours-payment-method', 'AJAS_UAE');
  assert.deepEqual([input('hours-payment-amount').value, input('hours-payment-reference').value], ['30', 'UTR-30'], 'kept between direct methods');
  const receipt = new File(['test PNG bytes'], 'receipt.png', { type: 'image/png' });
  Object.defineProperty(input('hours-payment-proof'), 'files', { configurable: true, value: [receipt] });
  await fire(input('hours-payment-proof'), new window.Event('change', { bubbles: true }));
  await click(checkbox('actually been received'));
  await submitForm('hours-payment-form');
  assert.match(clean(topDialog().textContent), /Ensure this value is greater than or equal to 1\..*Check the payment\./);
  // To Stripe: the direct form, its errors and its warning go.
  await pickOption('hours-payment-method', 'STRIPE');
  assert.doesNotMatch(clean(topDialog().textContent), /Check the payment\.|greater than or equal/);
  await typeText(input('stripe-link-amount'), '500');
  await click(button('Generate Stripe payment link', topDialog()));
  assert.match(clean(input('stripe-link-amount').parentElement.textContent), /at most the AED 100 still due/);
  // Back to a direct method: a clean form, and none of Stripe's error.
  await pickOption('hours-payment-method', 'TRANSFER');
  assert.deepEqual([input('hours-payment-amount').value, input('hours-payment-reference').value, checkbox('actually been received').checked],
    ['', '', false]);
  assert.doesNotMatch(clean(topDialog().textContent), /at most the AED 100 still due|Check the payment\./);
  assert.equal(button('Record payment', topDialog()).disabled, true, 'the receipt and the confirmation again first');
  // And to Stripe again: the amount starts at what is still due.
  await pickOption('hours-payment-method', 'STRIPE');
  assert.equal(input('stripe-link-amount').value, '100');
});

test('Additional hours · Stripe: with a link open the dialog opens on it; a mentor shares it, and a direct payment waits; review and verified payments shown', async () => {
  const mentorView = { can_manage: false, can_void_payments: false };
  const stripePaid = hoursPayment({ id: 'pay-s', amount: '60', method: 'STRIPE', method_label: 'Stripe', source: 'STRIPE', transaction_reference: 'pi_123',
    proof_url: null, proof_name: '', stripe_payment_intent_id: 'pi_123', stripe_checkout_id: 'cs_1' });
  const review = stripeCheckout({ id: 'link-0', status: 'REQUIRES_REVIEW', status_label: 'Needs review', checkout_url: null, amount: '150',
    message: 'Paid at Stripe (pi_999) after what was still due was waived: not recorded. Refund or resolve it in Stripe.' });
  const live = stripeCheckout({ amount: '40', created_by: { id: 'mentor-1', name: 'Meera Mentor' } });
  serve(financeServe({ [`GET ${ALLOCATION}`]: withLink(live, { ...mentorView, payments: [hoursPayment(), stripePaid], checkouts: [live, review] }) }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_MENTOR);
  assert.match(bodyText(), /Paid on Stripe · link by Meera Mentor.*AED 60Stripepi_123Verified by StripeNot needed/);
  assert.match(bodyText(), /Stripe link open/, 'the status badge stays');
  assertNoStripeOnPage();
  assert.doesNotMatch(bodyText(), /Needs review|pi_999/);
  assert.match(clean(paymentsSection().textContent), /Not counted here: AED 150 taken on Stripe needs review and was never recorded as a payment\./);
  for (const label of ['Change due date or amount', 'Waive what is due', 'Withdraw hours', 'Generate Stripe payment link']) assert.equal(button(label), undefined);
  // The one payment action stays, to reach the open link.
  await click(button('Record payment'));
  assert.equal(input('hours-payment-method').value, 'STRIPE', 'opens on the open link');
  const inDialog = linkSection(topDialog());
  assert.match(clean(inDialog.textContent), /Stripe payment link · AED 40Open.*Created by Meera Mentor/);
  assert.ok(button('Copy link', inDialog));
  assert.ok(button('Expire link', inDialog));
  assert.equal(button('Generate Stripe payment link', topDialog()), undefined, 'one open link at a time');
  assert.match(clean(linkHistory(topDialog()).textContent), /Needs review.*AED 150 · Asha Admin.*Paid at Stripe \(pi_999\) after what was still due was waived: not recorded/);
  assert.doesNotMatch(clean(linkHistory(topDialog()).textContent), /AED 40/, 'the open link is shown above, not in the history');
  await pickOption('hours-payment-method', 'TRANSFER');
  assert.match(clean(topDialog().textContent), /A Stripe payment link is open for these hours\. Choose Stripe above to share or expire it/);
  assert.equal(linkHistory(topDialog()), null);
  assert.equal(linkSection(topDialog()), null);
  assert.equal(button('Record payment', topDialog()).disabled, true);
});

test('Additional hours · Stripe: closed hours keep the dialog only for a Stripe payment that needs review; nothing new can be paid there', async () => {
  const review = stripeCheckout({ id: 'link-0', status: 'REQUIRES_REVIEW', status_label: 'Needs review', checkout_url: null, amount: '100',
    message: 'Paid at Stripe (pi_777) after only AED 0 was still due: not recorded. Refund or resolve it in Stripe.' });
  const paid = { status: 'PAID', paid_amount: '150', outstanding_amount: '0', can_record_payment: false, can_generate_link: false, stripe_configured: true, open_checkout: null };
  // Paid, nothing to review: no payment action at all.
  serve(financeServe({ [`GET ${ALLOCATION}`]: allocation({ ...paid, checkouts: [stripeCheckout({ status: 'PAID', status_label: 'Paid' })] }) }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  assert.equal(button('Record payment'), undefined);
  assertNoStripeOnPage();
  // Paid, with a Stripe payment that could not be applied: the dialog opens on Stripe to show it.
  await mounted.pop().unmount();
  serve(financeServe({ [`GET ${ALLOCATION}`]: allocation({ ...paid, checkouts: [review] }) }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  assertNoStripeOnPage();
  await click(button('Record payment'));
  assert.equal(input('hours-payment-method').value, 'STRIPE');
  assert.match(clean(topDialog().textContent), /These hours are paid: no new link can be generated\./);
  assert.equal(button('Generate Stripe payment link', topDialog()), undefined);
  assert.equal(input('stripe-link-amount'), null);
  assert.match(clean(linkHistory(topDialog()).textContent), /Needs review.*AED 100.*Paid at Stripe \(pi_777\)/);
  await pickOption('hours-payment-method', 'TRANSFER');
  assert.match(clean(topDialog().textContent), /These hours are paid: no further payment can be recorded\./);
  assert.equal(button('Record payment', topDialog()).disabled, true);
  assert.equal(calls('POST', `${ALLOCATION}payments/`).length + calls('POST', `${ALLOCATION}stripe-links/`).length, 0);
});

test('Additional hours · Stripe: a link Stripe has not confirmed is tried again from the dialog with the same request; refusals are shown', async () => {
  const unknown = stripeCheckout({ id: 'link-9', status: 'UNKNOWN', status_label: 'Awaiting Stripe confirmation', checkout_url: null, amount: '100' });
  let detail = linkable();
  const bodies = [];
  serve(financeServe({
    [`GET ${ALLOCATION}`]: () => ok(detail),
    [`POST ${ALLOCATION}stripe-links/`]: ({ data }) => {
      bodies.push(data);
      if (bodies.length === 1) {
        detail = withLink(unknown);
        return fail(503, { error: 'STRIPE_UNAVAILABLE', message: 'Stripe has not confirmed the link yet. Try again: the same link is recovered, never a second one.' });
      }
      return ok({ checkout: stripeCheckout({ id: 'link-9' }), allocation: withLink(stripeCheckout({ id: 'link-9' })) });
    },
  }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  await click(button('Record payment'));
  await pickOption('hours-payment-method', 'STRIPE');
  await click(button('Generate Stripe payment link', topDialog()));
  // The hours as they now stand: the unconfirmed link, to try again -- in the dialog too.
  const inDialog = linkSection(topDialog());
  assert.match(clean(inDialog.textContent), /Awaiting Stripe.*Stripe has not confirmed this link yet/);
  await click(button('Try again', inDialog));
  assert.deepEqual(bodies.at(-1), { request_id: 'link-9', amount: '100' }, 'the same link, never a second one');
  assert.match(bodyText(), /Stripe confirmed the payment link\./);
  assert.equal(linkSection(topDialog()).querySelector('input').value, LINK_URL);
  assert.equal(calls('POST', `${ALLOCATION}payments/`).length, 0);
});

// ------------------------------------------------------------------ additional hours · one payment history
const paymentsSection = () => document.querySelector('section[aria-label="Payments"]');
const paymentRows = () => [...paymentsSection().querySelectorAll('tbody tr')].map((row) => clean(row.textContent));
const paymentTotals = () => clean(document.querySelector('[aria-label="Payment totals"]')?.textContent ?? '');
const stripePayment = (extra = {}) => hoursPayment({ id: 'pay-s', amount: '80', method: 'STRIPE', method_label: 'Stripe', source: 'STRIPE',
  payment_date: '2026-11-21', recorded_at: '2026-11-21T09:00:00+00:00', transaction_reference: 'pi_abc', proof_url: null, proof_name: '',
  recorded_by: { id: 'admin-h', name: 'Asha Admin' }, stripe_payment_intent_id: 'pi_abc', stripe_checkout_id: 'cs_abc', ...extra });
const voidOf = (reason) => ({ at: '2026-11-24T05:00:00+00:00', by: { id: 'admin-h', name: 'Asha Admin' }, kind: 'ERROR', kind_label: 'Recorded in error', reason });

test('Additional hours · payments: one history for every method, in date order, with partial and voided payments and the API’s totals; Stripe links are never payments', async () => {
  // As the API lists them (by when they were recorded): two were recorded days after the money arrived.
  const payments = [
    hoursPayment({ id: 'pay-t', amount: '50', payment_date: '2026-11-18', recorded_at: '2026-11-18T06:00:00+00:00', transaction_reference: 'UTR-11' }),
    stripePayment(),
    hoursPayment({ id: 'pay-u', amount: '30', method: 'AJAS_UAE', method_label: 'AJAS – CEO UAE Account', payment_date: '2026-11-19',
      recorded_at: '2026-11-22T06:00:00+00:00', transaction_reference: 'UAE-9', proof_name: 'uae.png', proof_url: `${ALLOCATION}payments/pay-u/proof/`,
      voided: true, void: voidOf('Entered twice.') }),
    hoursPayment({ id: 'pay-i', amount: '40', method: 'AJAS_INDIA', method_label: 'AJAS – CEO Indian Account', payment_date: '2026-11-20',
      recorded_at: '2026-11-23T06:00:00+00:00', transaction_reference: '', proof_name: 'india.pdf', proof_url: `${ALLOCATION}payments/pay-i/proof/` }),
  ];
  const checkouts = [
    stripeCheckout({ id: 'link-r', status: 'REQUIRES_REVIEW', status_label: 'Needs review', checkout_url: null, amount: '60',
      message: 'Paid at Stripe (pi_rev) after the link was no longer open: not recorded. Refund or resolve it in Stripe.' }),
    stripeCheckout({ id: 'link-p', status: 'PAID', status_label: 'Paid', checkout_url: null, amount: '80' }),
    stripeCheckout({ id: 'link-f', status: 'FAILED', status_label: 'Failed', checkout_url: null, amount: '70' }),
    stripeCheckout({ id: 'link-e', status: 'EXPIRED', status_label: 'Expired', checkout_url: null, amount: '90' }),
  ];
  serve(financeServe({ [`GET ${ALLOCATION}`]: linkable({ amount: '300', paid_amount: '170', outstanding_amount: '130', payments, checkouts }) }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  assertNoStripeOnPage();
  assert.deepEqual(paymentRows().map((text) => text.replace(/ · [A-Z][a-z]{2} \d+, 2026, \d+:\d+ [AP]M/, '')), [
    'Nov 18, 2026Recorded by Meera MentorAED 50Account TransferUTR-11ReceivedConfirmed with receiptVoid',
    'Nov 19, 2026Recorded by Meera MentorAED 30AJAS – CEO UAE AccountUAE-9VoidedRecorded in error · Entered twice.',
    'Nov 20, 2026Recorded by Meera MentorAED 40AJAS – CEO Indian AccountNo referenceReceivedConfirmed with receiptVoid',
    'Nov 21, 2026Paid on Stripe · link by Asha AdminAED 80Stripepi_abcVerified by StripeNot neededVoid',
  ], 'every method together, oldest payment first; links are not rows');
  assert.ok(button('Download receipt receipt.png') && button('Download receipt uae.png') && button('Download receipt india.pdf'));
  assert.equal(paymentsSection().querySelectorAll('[aria-label^="Download receipt"]').length, 3, 'no receipt asked of Stripe');
  assert.ok([...paymentsSection().querySelectorAll('.line-through')].some((node) => clean(node.textContent) === 'AED 30'), 'voided, struck through');
  assert.equal(paymentsSection().querySelectorAll('[aria-label^="Void payment of"]').length, 3, 'a voided payment is never voided again');
  assert.equal(paymentTotals(), 'Total received AED 170Still due AED 1301 voided payment not counted');
  assert.match(clean(paymentsSection().textContent), /Not counted here: AED 60 taken on Stripe needs review and was never recorded as a payment\./);
  assert.doesNotMatch(clean(paymentsSection().textContent), /AED 70|AED 90|Expired|Failed/, 'failed and expired links are not payments');
  // The links themselves, the paid one included, are in the dialog, under Stripe.
  await click(button('Record payment'));
  await pickOption('hours-payment-method', 'STRIPE');
  assert.match(clean(linkHistory(topDialog()).textContent), /Needs review.*AED 60.*Paid.*AED 80.*Failed.*AED 70.*Expired.*AED 90/);
});

test('Additional hours · payments: a Stripe link adds nothing to the history; the payment appears once the API has recorded it from Stripe', async () => {
  let detail = linkable();
  serve(financeServe({
    [`GET ${ALLOCATION}`]: () => ok(detail),
    [`POST ${ALLOCATION}stripe-links/`]: () => { detail = withLink(); return ok({ checkout: stripeCheckout(), allocation: detail }); },
  }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  await click(button('Record payment'));
  await pickOption('hours-payment-method', 'STRIPE');
  await click(button('Generate Stripe payment link', topDialog()));
  await click(button('Close', topDialog()));
  assert.equal(paymentRows().length, 1, 'only the transfer: a link is not a payment');
  assert.equal(paymentTotals(), 'Total received AED 50Still due AED 100');
  // Stripe's verified webhook recorded it: the API now lists it with the others.
  detail = allocation({ status: 'PAID', paid_amount: '150', outstanding_amount: '0', can_record_payment: false, can_generate_link: false,
    stripe_configured: true, open_checkout: null, payments: [hoursPayment(), stripePayment({ amount: '100', payment_date: '2026-11-26' })],
    checkouts: [stripeCheckout({ status: 'PAID', status_label: 'Paid', checkout_url: null })] });
  await mounted.pop().unmount();
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  assert.equal(paymentRows().length, 2);
  assert.match(paymentRows()[1], /Nov 26, 2026Paid on Stripe · link by Asha Admin.*AED 100Stripepi_abcVerified by StripeNot needed/);
  assert.equal(paymentTotals(), 'Total received AED 150Still due AED 0');
  assert.equal(button('Record payment'), undefined, 'paid in full');
  assert.equal(calls('POST', `${ALLOCATION}payments/`).length, 0);
});

test('Additional hours · payments: closed hours keep their whole history, readable without any payment action', async () => {
  const mentorView = { can_manage: false, can_void_payments: false };
  // Waived after two payments: a mentor still reads both, with their receipt.
  serve(financeServe({ [`GET ${ALLOCATION}`]: allocation({ ...mentorView, status: 'WAIVED', paid_amount: '90', outstanding_amount: '0', waived_amount: '60',
    can_record_payment: false, waived: { at: '2026-11-25T05:00:00+00:00', by: { id: 'admin-h', name: 'Asha Admin' }, reason: 'Goodwill.' },
    payments: [hoursPayment(), stripePayment({ amount: '40' })], checkouts: [stripeCheckout({ status: 'PAID', status_label: 'Paid', checkout_url: null, amount: '40' })] }) }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_MENTOR);
  assert.match(bodyText(), /Additional hours AH-000001.*Waived/);
  assert.equal(button('Record payment'), undefined);
  assert.equal(paymentRows().length, 2);
  assert.match(paymentRows()[0], /AED 50Account TransferUTR-11ReceivedConfirmed with receipt/);
  assert.match(paymentRows()[1], /AED 40Stripepi_abcVerified by Stripe/);
  assert.ok(button('Download receipt receipt.png'), 'a receipt still downloads');
  assert.equal(paymentsSection().querySelectorAll('[aria-label^="Void payment of"]').length, 0);
  assert.equal(paymentTotals(), 'Total received AED 90Waived AED 60');
  // Withdrawn once its only payment was voided: the voided payment stays, struck through.
  await mounted.pop().unmount();
  serve(financeServe({ [`GET ${ALLOCATION}`]: allocation({ status: 'CANCELLED', hours_status: 'WITHDRAWN', paid_amount: '0', outstanding_amount: '0',
    can_record_payment: false, can_manage: false, withdrawn: { at: '2026-11-25T05:00:00+00:00', by: { id: 'admin-h', name: 'Asha Admin' }, reason: 'Given by mistake.' },
    payments: [hoursPayment({ voided: true, void: voidOf('Money returned.') })] }) }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  assert.match(bodyText(), /Withdrawn.*Hours withdrawn/);
  assert.equal(button('Record payment'), undefined);
  assert.match(paymentRows()[0], /AED 50Account TransferUTR-11VoidedRecorded in error · Money returned\./);
  assert.equal(paymentsSection().querySelectorAll('[aria-label^="Void payment of"]').length, 0);
  assert.equal(paymentTotals(), 'Total received AED 0Still due AED 01 voided payment not counted');
});

// ------------------------------------------------------------------ Refresh & Try again (Refresh audit A1, A2, B3, C3)
// Every Refresh and Try again here reads what it shows once more: disabled and
// turning while that read is under way (a second click sends nothing), enabled
// again once it is answered or has failed, and a failed read keeps what was
// shown with the error above it.

/** An answer held until `release(data)` or `refuse(status)`; every call made meanwhile waits on it. */
function held() {
  const waiting = [];
  const answer = () => new Promise((resolve, reject) => waiting.push({ resolve, reject }));
  answer.release = async (data) => { for (const call of waiting.splice(0)) call.resolve({ status: 200, data }); await settle(); };
  answer.refuse = async (status = 500, data = { message: 'Server error.' }) => {
    for (const call of waiting.splice(0)) call.reject(Object.assign(new Error(`HTTP ${status}`), { response: { status, data } }));
    await settle();
  };
  answer.waiting = () => waiting.length;
  return answer;
}
/** Answers the first call with `first`, and every later one with `later` (a function of the call). */
const thenHeld = (first, later) => { let n = 0; return (entry) => (n++ === 0 ? ok(first) : later(entry)); };
const spinning = (element) => Boolean(element?.querySelector('svg.animate-spin'));
const busy = (element) => Boolean(element?.disabled) && spinning(element);

test('Refresh audit A1: Add purchase — Try again after a failed syllabus read reads it once more and shows its plans', async () => {
  let reads = 0;
  const again = held();
  serve(financeServe({
    [`GET ${PURCHASES}`]: ({ params }) => {
      if (params?.syllabus !== BRIDGE_ID) return ok(purchasesOverview());
      reads += 1;
      return reads === 1 ? fail(500, { message: 'The syllabus could not be read.' }) : again();
    },
  }));
  await open(financePath, BUYING_MENTOR);
  await click(button('New purchase'));
  await pickOption('purchase-syllabus', BRIDGE_ID);
  assert.equal(reads, 1);
  assert.match(bodyText(), /The syllabus could not be read\./);
  await click(button('Try again'));
  assert.equal(reads, 2, 'Try again reads the syllabus again (it read nothing before the fix)');
  assert.doesNotMatch(bodyText(), /The syllabus could not be read\./, 'the error goes while it reads');
  assert.ok(document.querySelector('[aria-busy="true"]'), 'its skeleton shows meanwhile');
  await again.release(purchasesOverview({ syllabus: bridgeOnSale() }));
  assert.ok(radio('Full Bridge Course'), "the syllabus's plans show");
  assert.equal(reads, 2);
});

test('Refresh audit A1: a second failure shows the error again, and Try again still reads', async () => {
  let reads = 0;
  serve(financeServe({
    [`GET ${PURCHASES}`]: ({ params }) => {
      if (params?.syllabus !== BRIDGE_ID) return ok(purchasesOverview());
      reads += 1;
      return reads < 3 ? fail(503, { message: 'Try later.' }) : ok(purchasesOverview({ syllabus: bridgeOnSale() }));
    },
  }));
  await open(financePath, BUYING_MENTOR);
  await click(button('New purchase'));
  await pickOption('purchase-syllabus', BRIDGE_ID);
  await click(button('Try again'));
  assert.equal(reads, 2);
  assert.match(bodyText(), /Try later\./);
  await click(button('Try again'));
  assert.equal(reads, 3);
  assert.ok(radio('Full Bridge Course'));
});

test('Refresh audit A2: Finance Refresh reads the overview, payment history and additional hours once each, turning until all three answer', async () => {
  const hours = held();
  serve(financeServe({ [`GET ${HOURS}`]: thenHeld(hoursOverview(), () => hours()) }));
  await open(financePath, HOURS_ADMIN);
  const counts = () => [calls('GET', FINANCE).length, calls('GET', STUDENT_PAYMENTS).length, calls('GET', HOURS).length];
  assert.deepEqual(counts(), [1, 1, 1]);
  assert.equal(busy(button('Refresh')), false);
  await click(button('Refresh'));
  assert.deepEqual(counts(), [2, 2, 2], 'the additional hours are read again with the rest');
  assert.ok(busy(button('Refresh')), 'disabled and turning while the hours are still on their way');
  await click(button('Refresh'));
  assert.deepEqual(counts(), [2, 2, 2], 'a second click sends nothing');
  await hours.release(hoursOverview({ summary: hoursSummary({ received: '150', outstanding: '0' }) }));
  assert.equal(busy(button('Refresh')), false, 'enabled again once every part has answered');
  assert.equal(button('Refresh').disabled, false);
  assert.match(bodyText(), /ReceivedAED 150OutstandingAED 0/, 'the card shows the fresh figures');
});

test('Refresh audit A2: a failed refresh keeps the additional hours shown with the error above them; its Try again turns while it reads', async () => {
  const again = held();
  let reads = 0;
  serve(financeServe({ [`GET ${HOURS}`]: () => { reads += 1; return reads === 1 ? ok(hoursOverview()) : reads === 2 ? fail(500, { message: 'Hours are unavailable.' }) : again(); } }));
  await open(financePath, HOURS_ADMIN);
  await click(button('Refresh'));
  assert.equal(reads, 2);
  assert.equal(button('Refresh').disabled, false, 'the refresh ends on the failure too');
  assert.match(bodyText(), /Hours are unavailable\..*Hours added3 hrs/, 'the figures loaded before stay, the error above them');
  await click(button('Try again'));
  assert.equal(reads, 3);
  assert.ok(busy(button('Try again')), 'Try again is disabled and turning while it reads');
  await click(button('Try again'));
  assert.equal(reads, 3, 'a second click sends nothing');
  await again.release(hoursOverview({ summary: hoursSummary({ hours_added: '5' }) }));
  assert.equal(Boolean(button('Try again')), false, 'the error goes with the answer');
  assert.match(bodyText(), /Hours added5 hrs/);
});

test('Refresh audit A2: with an allocation open in the card, Refresh reads it again too and waits for it', async () => {
  const detail = held();
  serve(financeServe({ [`GET ${ALLOCATION}`]: thenHeld(allocation(), () => detail()) }));
  await open(`${financePath}&hours=${ALLOCATION_ID}`, HOURS_ADMIN);
  assert.equal(calls('GET', ALLOCATION).length, 1);
  await click(button('Refresh'));
  assert.deepEqual([calls('GET', HOURS).length, calls('GET', ALLOCATION).length], [2, 2]);
  assert.ok(busy(button('Refresh')));
  await detail.release(allocation({ paid_amount: '150', outstanding_amount: '0', status: 'PAID' }));
  assert.equal(busy(button('Refresh')), false);
});

test('Refresh audit A2: a failure of every part still ends the refresh; the overview keeps its figures with the error', async () => {
  serve(financeServe({
    [`GET ${FINANCE}`]: thenHeld(financeOverview(), () => fail(500, { message: 'Finance is unavailable.' })),
    [`GET ${STUDENT_PAYMENTS}`]: thenHeld(paymentsPage([historyRow()]), () => fail(500, { message: 'Payments are unavailable.' })),
    [`GET ${HOURS}`]: thenHeld(hoursOverview(), () => fail(500, { message: 'Hours are unavailable.' })),
  }));
  await open(financePath, HOURS_ADMIN);
  await click(button('Refresh'));
  assert.equal(button('Refresh').disabled, false);
  assert.match(bodyText(), /Finance is unavailable\./);
  assert.match(bodyText(), /Payments are unavailable\./);
  assert.match(bodyText(), /Hours are unavailable\./);
  assert.match(bodyText(), /Total classes purchased10/, 'the overview loaded before stays');
});

test('Refresh audit B3: a purchase’s Refresh is disabled and turning while it reads; a failure keeps the purchase with the error above it', async () => {
  const read = held();
  serve(financeServe({
    [`GET ${FINANCE}`]: financeOverview({ purchases: [financeRow({ id: 'additional-sale', kind: 'ADDITIONAL', quote_reference: 'Q-000020' })] }),
    [`GET ${PURCHASE}`]: thenHeld(purchaseState({ can_collect: false }), () => read()),
  }));
  await open(financePath, BUYING_MENTOR);
  await click(button('View details'));
  assert.equal(calls('GET', PURCHASE).length, 1);
  assert.match(bodyText(), /Outstanding balanceAED 333/);
  await click(button('Refresh'));
  assert.equal(calls('GET', PURCHASE).length, 2);
  assert.ok(busy(button('Refresh')));
  await click(button('Refresh'));
  assert.equal(calls('GET', PURCHASE).length, 2, 'a second click sends nothing');
  await read.refuse(500, { message: 'The purchase could not be read.' });
  assert.equal(busy(button('Refresh')), false, 'enabled again after the failure');
  assert.match(bodyText(), /The purchase could not be read\..*Outstanding balanceAED 333/, 'the purchase stays, the error above it');
  await click(button('Try again'));
  assert.equal(calls('GET', PURCHASE).length, 3);
  assert.ok(busy(button('Try again')));
  await read.release(purchaseState({ can_collect: false, totals: { ...purchaseState().totals, outstanding_amount: '0', paid_amount: '333' } }));
  assert.equal(Boolean(button('Try again')), false);
  assert.match(bodyText(), /Outstanding balanceAED 0/);
});

test('Refresh audit B3: Sales & Payment’s Refresh is disabled and turning while it reads; a failure keeps the sale with the error', async () => {
  const read = held();
  studentApi({ [`GET ${SALE_URL}`]: thenHeld(saleState(), () => read()) });
  await open(paymentPath, PAYMENT_BDE);
  assert.equal(calls('GET', SALE_URL).length, 1);
  const enquiryReads = calls('GET', `${ENQUIRIES}${RIYA.id}/`).length;
  await click(button('Refresh'));
  assert.equal(calls('GET', SALE_URL).length, 2);
  assert.equal(calls('GET', `${ENQUIRIES}${RIYA.id}/`).length, enquiryReads + 1, 'the enquiry header is read with it, as before');
  assert.ok(busy(button('Refresh')));
  await click(button('Refresh'));
  assert.equal(calls('GET', SALE_URL).length, 2, 'a second click sends nothing');
  await read.refuse(500, { message: 'The sale could not be read.' });
  assert.equal(busy(button('Refresh')), false);
  assert.match(bodyText(), /The sale could not be read\..*Purchased classes10/, 'the sale stays, the error above it');
  await click(button('Try again'));
  assert.ok(busy(button('Try again')));
  await read.release(saleState());
  assert.equal(Boolean(button('Try again')), false);
});

test('Refresh audit C3: Try again turns and is disabled while it reads on the plans on sale, a quote, the pricing, a syllabus and a plan', async () => {
  const pages = [
    { path: financePath, user: BUYING_MENTOR, url: PURCHASES, setup: () => click(button('New purchase')), ready: /Choose a syllabus/ },
    { path: `/quotes/${QUOTE_ID}`, user: QUOTER, url: `${QUOTES}${QUOTE_ID}/`, ready: /Q-0000/ },
    { path: '/sales-pricing', user: ADMIN, url: '/api/sales/pricing/', ready: /Pricing/ },
    { path: `/sales-syllabus/${BRIDGE_ID}`, user: ADMIN, url: `${SYLLABI}${BRIDGE_ID}/`, ready: null },
    { path: `/plans/${BRIDGE_ID}`, user: QUOTER, url: onSale(BRIDGE_ID), ready: null },
  ];
  for (const { path, user, url, setup } of pages) {
    const again = held();
    let reads = 0;
    serve(financeServe({ [`GET ${url}`]: () => { reads += 1; return reads === 1 ? fail(500, { message: 'Unavailable for now.' }) : again(); } }));
    await open(path, user);
    if (setup) await setup();
    assert.match(bodyText(), /Unavailable for now\./, `${path}: the error`);
    await click(button('Try again'));
    assert.equal(reads, 2, `${path}: Try again reads once`);
    assert.ok(busy(button('Try again')), `${path}: disabled and turning while it reads`);
    await click(button('Try again'));
    assert.equal(reads, 2, `${path}: a second click sends nothing`);
    await again.refuse(500, { message: 'Still unavailable.' });
    assert.equal(busy(button('Try again')), false, `${path}: enabled again after a failure`);
    assert.match(bodyText(), /Still unavailable\./);
    await mounted.pop().unmount();
  }
});

test('Refresh audit C3: a plan whose Reload fails keeps the plan shown and says why', async () => {
  let reads = 0;
  serve({
    [`GET ${onSale(BRIDGE_ID)}`]: () => { reads += 1; return reads === 1 ? ok(bridgeOnSale()) : fail(503, { message: 'The plan could not be read.' }); },
    [`POST ${onSale(BRIDGE_ID, 'selection/pdf/')}`]: () => fail(409, { error: 'REVISION_CHANGED', message: 'Updated.', revision: 2 }),
  });
  await open(`/plans/${BRIDGE_ID}`, QUOTER);
  await click(dayBox(1));
  await click(button('Preview PDF'));
  assert.match(bodyText(), /This plan was updated to revision 2/);
  await click(button('Reload'));
  assert.equal(reads, 2);
  assert.match(bodyText(), /The plan could not be read\./, 'the failure is said (before, nothing was)');
  assert.match(bodyText(), /of 10 days chosen/, 'the plan stays');
  assert.ok(button('Try again'));
});

chartTest('Refresh audit B1: the Sales Dashboard Refresh is disabled and turning while it reads; a failure keeps the figures with the error', async () => {
  const later = held();
  let holding = false;
  serve({ [`GET ${SALES_DASHBOARD}`]: () => (holding ? later() : ok(salesDashboard())) });
  await open('/sales-dashboard', SALES_ADMIN);
  const refresh = () => button('Refresh');
  assert.equal(busy(refresh()), false);
  assert.equal(refresh().getAttribute('aria-label'), 'Refresh', 'still the icon button it was, named for screen readers');
  holding = true;
  await click(refresh());
  assert.equal(calls('GET', SALES_DASHBOARD).length, 2);
  assert.ok(busy(refresh()), 'disabled and turning (the icon stood still before)');
  await click(refresh());
  assert.equal(calls('GET', SALES_DASHBOARD).length, 2, 'a second click sends nothing');
  await later.refuse(500, { message: 'The dashboard could not be read.' });
  assert.equal(busy(refresh()), false);
  assert.match(bodyText(), /The dashboard could not be read\./);
  assert.match(bodyText(), /Bala BDE/, 'the figures shown before stay');
});

// ------------------------------------------------------------------ run
let failed = 0;
for (const { name, fn } of tests) {
  globalThis.__salesApi = { calls: [], handler: () => fail(404, { message: 'No handler' }) };
  try {
    await fn();
    console.log(`  ✓ ${name}`);
  } catch (error) {
    failed += 1;
    console.log(`  ✗ ${name}\n    ${String(error.stack || error).split('\n').slice(0, 6).join('\n    ')}`);
  } finally {
    while (mounted.length) await mounted.pop().unmount();
    await settle(2);
  }
}
console.error = quiet;
console.log(`${tests.length - failed}/${tests.length} sales tests passed.`);
window.close();
process.exit(failed ? 1 : 0);
