import assert from 'node:assert/strict';
import { createRequire } from 'node:module';
const require = createRequire(import.meta.url);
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
      for (const dep of ['react', 'react-dom', 'react-router-dom']) build.onResolve({ filter: new RegExp('^' + dep + '(/.*)?$') }, (args) => ({ path: require.resolve(args.path, { paths: [path.join(here, '../..')] }) }));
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
const { mount, act } = harness;
const tests = [];
let cleanup;
const test = (name, fn) => tests.push({ name, fn });
const settle = async () => { for (let i = 0; i < 6; i++) await act(async () => new Promise(resolve => setTimeout(resolve, 0))); };
const click = async el => { assert.ok(el); await act(async () => el.click()); await settle(); };
const text = () => document.body.textContent;
const button = label => [...document.querySelectorAll('button')].find(el => el.textContent === label);
const type = async (input, value) => { assert.ok(input); await act(async () => {
  Object.getOwnPropertyDescriptor(window.HTMLInputElement.prototype, 'value').set.call(input, value);
  input.dispatchEvent(new window.Event('input', { bubbles: true }));
}); };
const submit = async () => { await act(async () => document.querySelector('form').dispatchEvent(new window.Event('submit', { bubbles: true, cancelable: true }))); await settle(); };
const open = async (kind, props, url) => { cleanup = await mount(kind, props, url); await settle(); };
const serve = fn => { globalThis.__salesApi = { calls: [], handler: async entry => ({ data: await fn(entry) }) }; };
const fail = data => Promise.reject({ response: { data } });
const pending = { user: { role: 'STUDENT', must_change_password: true }, must_change_password: true };
const admin = { role: 'ADMIN', permissions: ['accounts.view_invitations', 'accounts.change_invitation'] };
// An account still carrying the retired accounts.create_invitation (as before migration accounts.0028): it opens nothing more.
const formerInviter = { ...admin, permissions: [...admin.permissions, 'accounts.create_invitation'] };
const invitation = { id: 'invite', student_id: 'student', student_name: 'Enrolled Student', student_code: 'EDP12345', username: 'edp12345', role: 'STUDENT', status: 'PENDING', credentials_available: true, created_at: '2026-11-10T00:00:00Z' };

test('Learn uses username/password inputs without Google', async () => {
  serve(() => ({})); await open('login');
  assert.ok(document.querySelector('input[autocomplete="username"]'));
  assert.equal(document.querySelector('input[name="password"]').type, 'password');
  assert.ok(!text().includes('Google')); assert.equal(document.querySelectorAll('script[src*="google"]').length, 0);
});
test('Learn submits credentials to the student endpoint and shows failures', async () => {
  serve(() => fail({ message: 'Invalid username or password.' })); await open('login');
  await type(document.querySelector('[name="username"]'), 'edp12345'); await type(document.querySelector('[name="password"]'), 'temporary-test-secret'); await submit();
  assert.deepEqual(globalThis.__salesApi.calls[0].data, { username: 'edp12345', password: 'temporary-test-secret' });
  assert.equal(globalThis.__salesApi.calls[0].url, '/api/auth/learn/login/');
  assert.ok(text().includes('Invalid username or password.'));
});
test('Password confirmation is required before sending', async () => {
  serve(() => pending); await open('change');
  const inputs = document.querySelectorAll('input'); await type(inputs[0], 'temporary'); await type(inputs[1], 'New-Personal-Password'); await type(inputs[2], 'different'); await submit();
  assert.ok(text().includes('do not match')); assert.equal(globalThis.__salesApi.calls.filter(e => e.method === 'POST').length, 0);
});
test('Backend password policy errors retain the change screen', async () => {
  serve(e => e.method === 'GET' ? pending : fail({ details: ['Choose a stronger password.'] })); await open('change');
  const inputs = document.querySelectorAll('input'); await type(inputs[0], 'temporary'); await type(inputs[1], 'weak'); await type(inputs[2], 'weak'); await submit();
  assert.ok(text().includes('Choose a stronger password.'));
  assert.equal(globalThis.__salesApi.calls.at(-1).url, '/api/auth/change-password/');
  assert.deepEqual(globalThis.__salesApi.calls.at(-1).data, { current_password: 'temporary', new_password: 'weak' });
});
test('Pending accounts are redirected before learning data is fetched', async () => {
  serve(() => pending); await open('guard');
  assert.ok(text().includes('Password change required')); assert.ok(!text().includes('Learning content'));
  assert.ok(!globalThis.__salesApi.calls.some(e => e.url === '/api/student/dashboard/'));
});
test('Invitation displays name EDP username lifecycle and date without fetching secrets', async () => {
  serve(() => ({})); await open('invitations', { data: [invitation], user: admin });
  for (const expected of ['Enrolled Student', 'EDP12345', 'edp12345', 'Pending', '2026']) assert.ok(text().includes(expected));
  assert.equal(globalThis.__salesApi.calls.length, 0);
});
// ------------------------------------------------------------------ row actions
const regenerable = { ...invitation, credentials_regenerable: true, last_password_reset_at: null };
const failWith = (status, data) => Promise.reject({ response: { status, data } });
const menuTrigger = () => document.querySelector('button[aria-haspopup="menu"]');
const menuItems = () => [...document.querySelectorAll('[role="menuitem"]')];
const menuItem = label => menuItems().find(el => el.textContent.trim() === label);
const enabledItems = () => menuItems().filter(el => el.getAttribute('aria-disabled') !== 'true').map(el => el.textContent.trim());
const MENU = ['Reveal Password', 'Reset Password', 'Copy Login Details', 'Share Login Link', 'Resend Invitation'];
const openMenu = async () => {
  const trigger = menuTrigger(); assert.ok(trigger, 'a row menu');
  trigger.focus();
  await act(async () => trigger.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })));
  await settle();
};
const choose = async label => { await openMenu(); await click(menuItem(label)); };
const dialogText = () => [...document.querySelectorAll('[role="dialog"]')].map(el => el.textContent).join(' ');
const dialogButton = label => [...(document.querySelector('[role="dialog"]')?.querySelectorAll('button') ?? [])].find(el => el.textContent === label);
const posts = () => globalThis.__salesApi.calls.filter(e => e.method === 'POST').map(e => e.url);
const noSecretInputs = () => assert.ok(![...document.querySelectorAll('input:not([type="checkbox"])')].some(el => el.value));
async function withClipboard(run, refuse = false) {
  const written = [];
  Object.defineProperty(navigator, 'clipboard', { configurable: true, value: { writeText: async (value) => {
    if (refuse) throw new Error('blocked');
    written.push(value);
  } } });
  try { await run(written); } finally { delete navigator.clipboard; }
}

test('The list has the approved columns; a row offers Send WhatsApp and the five-item menu, reading nothing until one is chosen', async () => {
  serve(() => ({})); await open('invitations', { data: [regenerable], user: admin });
  const headers = [...document.querySelectorAll('th')].map(th => th.textContent.trim());
  assert.deepEqual(headers, ['', 'Student', 'EDP ID', 'Username', 'Invitation Status', 'Student Status', 'Invited At', 'Actions']);
  assert.ok(document.querySelector('th input[type="checkbox"]'), 'a select-all checkbox');
  assert.ok(button('Send WhatsApp'));
  for (const gone of ['Templates', 'Triggers', 'Settings', 'Trigger Sending', 'Last Credential Update']) assert.ok(!text().includes(gone), gone);
  await openMenu();
  assert.deepEqual(menuItems().map(el => el.textContent.trim()), MENU);
  assert.deepEqual(enabledItems(), MENU, 'a pending row with readable credentials offers every action');
  assert.ok(!text().includes('Send Reset Link'));
  assert.equal(globalThis.__salesApi.calls.length, 0, 'nothing is read until an action is chosen');
});
test('Authorized explicit reveal does not save credentials in browser storage', async () => {
  serve(() => ({ username: 'edp12345', temporary_password: 'test-temporary-secret', student_code: 'EDP12345' })); await open('invitations', { data: [invitation], user: admin });
  await choose('Reveal Password');
  assert.equal(globalThis.__salesApi.calls[0].url, '/api/invitations/invite/credentials/');
  assert.equal(globalThis.__salesApi.calls[0].data, null, 'logged as a reveal');
  assert.ok([...document.querySelectorAll('input')].some(el => el.value === 'test-temporary-secret'));
  assert.equal(localStorage.length, 0); assert.equal(sessionStorage.length, 0);
  const dialog = document.querySelector('[role="dialog"]'); await click([...dialog.querySelectorAll('button')].find(el => el.textContent.includes('Close')));
  assert.ok(![...document.querySelectorAll('input')].some(el => el.value === 'test-temporary-secret'));
});
test('Activated accounts with no temporary password cannot reveal or copy one', async () => {
  serve(() => ({})); await open('invitations', { data: [{ ...invitation, status: 'ACCEPTED', credentials_available: false }], user: admin });
  assert.ok(text().includes('Activated')); assert.ok(!button('Reveal Password'));
  assert.ok(!button('Send WhatsApp'), 'nothing to send on their own password');
  await openMenu();
  assert.deepEqual(enabledItems(), ['Share Login Link', 'Resend Invitation']);
  await click(menuItem('Reveal Password'));
  assert.equal(globalThis.__salesApi.calls.length, 0, 'a disabled item does nothing');
});
test('Read-only staff have no actions: no Send WhatsApp, no menu', async () => {
  serve(() => ({})); await open('invitations', { data: [invitation], user: { role: 'ADMIN', permissions: ['accounts.view_invitations'] } });
  assert.ok(!button('Send WhatsApp')); assert.ok(!menuTrigger()); assert.ok(!button('Issue Learn credentials'));
});
test('A legacy row offers no manual credential issue: Learn accounts come from enrollment', async () => {
  serve(() => ({})); await open('invitations', { data: [{ ...invitation, legacy: true, credentials_available: false, username: null }], user: formerInviter });
  assert.ok(text().includes('Not issued')); assert.ok(!button('Issue Learn credentials'));
  assert.ok(!button('Send WhatsApp')); assert.ok(!menuTrigger());
  assert.equal(globalThis.__salesApi.calls.length, 0);
});
// ---------------------------------------- Reset Password (pending: regenerate) / Copy Login Details
test('Reset Password on a pending account regenerates: it asks first; Cancel sends nothing', async () => {
  serve(() => ({})); await open('invitations', { data: [regenerable], user: admin });
  await choose('Reset Password');
  for (const expected of ['Regenerate Temporary Password', 'A new temporary password will be generated for Enrolled Student (EDP12345).',
    'The old temporary password will no longer work.', 'Share the new credentials securely with the student/parent.',
    'The student must set a new password on first login.']) assert.ok(dialogText().includes(expected), expected);
  await click(button('Cancel'));
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 0);
  assert.equal(globalThis.__salesApi.calls.length, 0);
});
test('Generate New Password sends the listed last reset, then shows the new password and reads the list again', async () => {
  let changed = 0;
  serve(e => e.url.endsWith('/regenerate/') ? { status: 'regenerated', last_password_reset_at: '2026-11-17T08:00:00Z' }
    : { username: 'edp12345', temporary_password: 'regenerated-secret', student_code: 'EDP12345' });
  await open('invitations', { data: [regenerable], user: admin, onChanged: () => { changed++; } });
  await choose('Reset Password'); await click(button('Generate New Password'));
  assert.deepEqual(posts(), ['/api/invitations/invite/credentials/regenerate/', '/api/invitations/invite/credentials/']);
  assert.deepEqual(globalThis.__salesApi.calls[0].data, { last_password_reset_at: null });
  assert.ok(dialogText().includes('New temporary password')); assert.ok(dialogText().includes('The old temporary password no longer works.'));
  assert.ok([...document.querySelectorAll('input')].some(el => el.value === 'regenerated-secret'));
  assert.equal(changed, 1);
  assert.equal(localStorage.length, 0); assert.equal(sessionStorage.length, 0);
});
test('A regeneration refused as stale says so, reveals nothing and reads the list again', async () => {
  let changed = 0;
  serve(e => e.url.endsWith('/regenerate/')
    ? failWith(409, { error: 'CREDENTIALS_CHANGED', message: 'The temporary password was replaced moments ago. Reveal the current one instead of generating another.' })
    : {});
  await open('invitations', { data: [{ ...regenerable, last_password_reset_at: '2026-11-12T09:30:00Z' }], user: admin, onChanged: () => { changed++; } });
  await choose('Reset Password'); await click(button('Generate New Password'));
  assert.deepEqual(globalThis.__salesApi.calls[0].data, { last_password_reset_at: '2026-11-12T09:30:00Z' });
  assert.deepEqual(posts(), ['/api/invitations/invite/credentials/regenerate/']);
  assert.ok(dialogText().includes('replaced moments ago'));
  noSecretInputs();
  assert.equal(changed, 1);
});
test('Copy Login Details reveals through the audited endpoint and copies; a refused clipboard shows them to copy by hand', async () => {
  const secret = { username: 'edp12345', temporary_password: 'copied-secret', student_code: 'EDP12345' };
  await withClipboard(async (written) => {
    serve(() => secret); await open('invitations', { data: [regenerable], user: admin });
    await choose('Copy Login Details');
    assert.deepEqual(posts(), ['/api/invitations/invite/credentials/']);
    assert.deepEqual(globalThis.__salesApi.calls[0].data, { purpose: 'copy' }, 'logged as a copy');
    assert.equal(written.length, 1);
    assert.match(written[0], /Username: edp12345\nTemporary password: copied-secret\n/);
    assert.ok(text().includes('Login details copied.'));
    assert.equal(document.querySelectorAll('[role="dialog"]').length, 0);
  });
  await cleanup(); cleanup = null;
  await withClipboard(async (written) => {
    serve(() => secret); await open('invitations', { data: [regenerable], user: admin });
    await choose('Copy Login Details');
    assert.equal(written.length, 0);
    assert.ok(dialogText().includes('Clipboard unavailable. Copy the credentials manually.'));
    assert.ok([...document.querySelectorAll('input')].some(el => el.value === 'copied-secret'));
  }, true);
});
test('Share Login Link copies the configured Learn URL only: no password, no request', async () => {
  await withClipboard(async (written) => {
    serve(() => ({})); await open('invitations', { data: [{ ...invitation, status: 'ACCEPTED', credentials_available: false }], user: admin });
    await choose('Share Login Link');
    assert.deepEqual(written, ['http://learn.test']);
    assert.ok(text().includes('Login link copied.'));
    assert.equal(globalThis.__salesApi.calls.length, 0);
  });
  await cleanup(); cleanup = null;
  await withClipboard(async () => {
    serve(() => ({})); await open('invitations', { data: [invitation], user: admin });
    await choose('Share Login Link');
    assert.ok(text().includes('Clipboard unavailable. The login link is http://learn.test'));
  }, true);
});
test('An activated row the API offers no reset for has nothing to reveal, reset or copy', async () => {
  serve(() => ({}));
  await open('invitations', { data: [{ ...regenerable, status: 'ACCEPTED', credentials_available: false, credentials_regenerable: false,
    last_password_reset_at: '2026-10-10T05:50:00Z' }], user: admin });
  assert.ok(text().includes('Activated'));
  await openMenu();
  assert.deepEqual(enabledItems(), ['Share Login Link', 'Resend Invitation']);
  assert.ok(!text().includes('Send Reset Link'));
});
test('A pending account whose stored credentials are unreadable can still be regenerated, but not revealed or copied', async () => {
  serve(() => ({})); await open('invitations', { data: [{ ...regenerable, credentials_available: false }], user: admin });
  assert.ok(!button('Send WhatsApp'), 'no readable temporary password to send');
  await openMenu();
  assert.deepEqual(enabledItems(), ['Reset Password', 'Share Login Link', 'Resend Invitation']);
  await click(menuItem('Reset Password'));
  assert.ok(dialogText().includes('Regenerate Temporary Password'));
});
test('Without permission to reveal there is no menu and nothing to regenerate', async () => {
  serve(() => ({})); await open('invitations', { data: [regenerable], user: { role: 'ADMIN', permissions: ['accounts.view_invitations'] } });
  assert.ok(!menuTrigger()); assert.ok(!button('Send WhatsApp'));
  assert.equal(globalThis.__salesApi.calls.length, 0);
});
// ---------------------------------------------------------------- Reset Password (activated)
const activated = { ...invitation, status: 'ACCEPTED', credentials_available: false, credentials_regenerable: false,
  password_resettable: true, last_password_reset_at: null };

test('An activated row resets from the menu, with no email reset link', async () => {
  serve(() => ({})); await open('invitations', { data: [activated], user: admin });
  assert.ok(text().includes('Activated'));
  assert.ok(!button('Send WhatsApp'), 'not until a reset issues a temporary password');
  await openMenu();
  assert.deepEqual(enabledItems(), ['Reset Password', 'Share Login Link', 'Resend Invitation']);
  for (const unsupported of ['Send Reset Link', 'Must change password']) assert.ok(!text().includes(unsupported), unsupported);
  assert.equal(globalThis.__salesApi.calls.length, 0);
});
test('Reset Password asks first and explains the consequences; Cancel sends nothing', async () => {
  serve(() => ({})); await open('invitations', { data: [activated], user: admin });
  await choose('Reset Password');
  for (const expected of ['A temporary password will replace the Learn password of Enrolled Student (EDP12345).',
    "The student's current password stops working immediately and is never shown.", 'They are signed out of Learn on every device.',
    'The account stays Activated; they must set a new password at their next login.',
    'Share the new temporary password securely with the student/parent.']) assert.ok(dialogText().includes(expected), expected);
  await click(button('Cancel'));
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 0);
  assert.equal(globalThis.__salesApi.calls.length, 0);
});
test('Confirming a reset sends the listed last update, then shows the new temporary password and reads the list again', async () => {
  let changed = 0;
  serve(e => e.url.endsWith('/reset/') ? { status: 'reset', last_password_reset_at: '2026-11-17T08:00:00Z' }
    : { username: 'edp12345', temporary_password: 'reset-secret', student_code: 'EDP12345' });
  await open('invitations', { data: [{ ...activated, last_password_reset_at: '2026-11-01T08:00:00Z' }], user: admin, onChanged: () => { changed++; } });
  await choose('Reset Password');
  await click(dialogButton('Reset Password'));
  assert.deepEqual(posts(), ['/api/invitations/invite/credentials/reset/', '/api/invitations/invite/credentials/']);
  assert.deepEqual(globalThis.__salesApi.calls[0].data, { last_password_reset_at: '2026-11-01T08:00:00Z' });
  assert.ok(dialogText().includes('New temporary password'));
  assert.ok(dialogText().includes('the student has been signed out'));
  assert.ok([...document.querySelectorAll('input')].some(el => el.value === 'reset-secret'));
  assert.equal(changed, 1);
  assert.equal(localStorage.length, 0); assert.equal(sessionStorage.length, 0);
});
test('A stale reset says so, reveals nothing and reads the list again', async () => {
  let changed = 0;
  serve(e => e.url.endsWith('/reset/')
    ? failWith(409, { error: 'CREDENTIALS_CHANGED', message: 'This password was reset moments ago. Reveal the temporary password instead of resetting it again.' })
    : {});
  await open('invitations', { data: [activated], user: admin, onChanged: () => { changed++; } });
  await choose('Reset Password');
  await click(dialogButton('Reset Password'));
  assert.deepEqual(posts(), ['/api/invitations/invite/credentials/reset/']);
  assert.ok(dialogText().includes('reset moments ago'));
  noSecretInputs();
  assert.equal(changed, 1);
});
test('While a reset password waits for the student, the row says so and its menu reveals, copies or resets it', async () => {
  serve(() => ({ username: 'edp12345', temporary_password: 'waiting-secret', student_code: 'EDP12345' }));
  await open('invitations', { data: [{ ...activated, credentials_available: true, last_password_reset_at: '2026-11-17T08:00:00Z' }], user: admin });
  assert.ok(text().includes('Activated')); assert.ok(text().includes('Must change password'));
  assert.ok(button('Send WhatsApp'), 'the reset password can be sent');
  await openMenu();
  assert.deepEqual(enabledItems(), MENU);
  await click(menuItem('Reveal Password'));
  assert.deepEqual(posts(), ['/api/invitations/invite/credentials/']);
  assert.ok(dialogText().includes('Temporary Learn credentials'));
  assert.ok([...document.querySelectorAll('input')].some(el => el.value === 'waiting-secret'));
});
test('Without permission to reveal there is no Reset Password', async () => {
  serve(() => ({})); await open('invitations', { data: [activated], user: { role: 'ADMIN', permissions: ['accounts.view_invitations'] } });
  assert.ok(!menuTrigger()); assert.ok(!text().includes('Reset Password'));
  assert.equal(globalThis.__salesApi.calls.length, 0);
});
// ---------------------------------------------------------------- Send WhatsApp
const MASK = '••••••••';
const previewOf = (extra = {}) => ({
  event: 'INVITATION_CREATED', event_label: 'Invitation created',
  template: { key: 'STUDENT_INVITATION', name: 'Learn invitation', version: 3 },
  recipient: '+971501234567',
  preview: `Hi Enrolled Student,\n\nLearn URL: http://learn.test\nUsername: edp12345\nTemporary Password: ${MASK}`,
  problem: null, duplicate: null,
  whatsapp: { status: 'NOT_SENT', sent_count: 0, queued_count: 0, last_sent_at: null, failure_reason: null },
  ...extra,
});
const sentResult = { outcome: 'SENT', message: 'Sent on WhatsApp.', message_id: 'm1', status: 'SENT',
  whatsapp: { status: 'SENT', sent_count: 1, queued_count: 0, last_sent_at: '2026-12-10T10:00:00Z', failure_reason: null } };
const whatsappServer = (preview, post = () => sentResult) => serve(e => (e.method === 'GET' ? preview : post(e)));

test('Send WhatsApp shows only while the account has fresh temporary credentials', async () => {
  serve(() => ({}));
  const rows = [
    ['pending, first password', { ...invitation }, true],
    ['pending, password regenerated', { ...invitation, last_password_reset_at: '2026-11-17T08:00:00Z' }, true],
    ['pending, no readable temporary password', { ...invitation, credentials_available: false }, false],
    ['activated on their own password', { ...invitation, status: 'ACCEPTED', credentials_available: false }, false],
    ['activated, reset password not yet replaced', { ...invitation, status: 'ACCEPTED', credentials_available: true, last_password_reset_at: '2026-11-17T08:00:00Z' }, true],
    ['expired', { ...invitation, status: 'EXPIRED' }, false],
  ];
  await open('invitations', { data: rows.map(([, data], i) => ({ ...data, id: `inv-${i}`, student_name: `Student ${i}` })), user: admin });
  const shown = Object.fromEntries(bodyRows().map((tr, i) => [rows[i][0],
    [...tr.querySelectorAll('button')].some(el => el.textContent === 'Send WhatsApp')]));
  assert.deepEqual(shown, Object.fromEntries(rows.map(([label, , expected]) => [label, expected])));
  assert.equal(bodyRows().filter(tr => tr.querySelector('button[aria-haspopup="menu"]')).length, rows.length, 'every row keeps its menu');
  assert.equal(globalThis.__salesApi.calls.length, 0);
});
test('A Reset Password brings Send WhatsApp back; the student setting their own password takes it away again', async () => {
  let listed = { ...activated, last_password_reset_at: '2026-11-01T08:00:00Z' };
  serve(e => {
    if (e.method === 'GET' && e.url === '/api/invitations/') return [listed];
    if (e.url.endsWith('/reset/')) {
      listed = { ...listed, credentials_available: true, last_password_reset_at: '2026-11-17T08:00:00Z' };
      return { status: 'reset', last_password_reset_at: '2026-11-17T08:00:00Z' };
    }
    return { username: 'edp12345', temporary_password: 'reset-secret', student_code: 'EDP12345' };
  });
  await open('invitations-page', { user: admin });
  assert.ok(text().includes('Enrolled Student')); assert.ok(!button('Send WhatsApp'));
  await choose('Reset Password');
  await click(dialogButton('Reset Password'));
  assert.ok(dialogText().includes('New temporary password'));
  await click(dialogButton('Close'));
  assert.ok(button('Send WhatsApp'), 'the list read again offers the new login details');
  await cleanup(); cleanup = null;
  listed = { ...listed, credentials_available: false };
  await open('invitations-page', { user: admin });
  assert.ok(text().includes('Enrolled Student')); assert.ok(!button('Send WhatsApp'), 'the temporary password was used');
});
test('Send WhatsApp shows the student, the number and the message (password masked), then sends on confirmation and reads the list again', async () => {
  let changed = 0;
  whatsappServer(previewOf());
  await open('invitations', { data: [invitation], user: admin, onChanged: () => { changed++; } });
  await click(button('Send WhatsApp'));
  assert.deepEqual(globalThis.__salesApi.calls.map(e => `${e.method} ${e.url}`), ['GET /api/invitations/invite/whatsapp/'], 'only the preview is read');
  for (const expected of ['Send WhatsApp', 'Enrolled Student · EDP12345', 'To', '+971501234567', 'Message Preview', 'Hi Enrolled Student,',
    'Username: edp12345', `Temporary Password: ${MASK}`]) assert.ok(dialogText().includes(expected), expected);
  // Nothing else: no template name or version, no explanations.
  for (const gone of ['Learn invitation', '(v3)', 'Template', 'filled in when the message is sent', 'Send the Learn login details'])
    assert.ok(!dialogText().includes(gone), gone);
  assert.equal(dialogText().split(MASK).length - 1, 1, 'the masked password appears in the preview only');
  assert.deepEqual([...document.querySelectorAll('[role="dialog"] button')].map(el => el.textContent.trim()).filter(Boolean),
    ['Cancel', 'Send WhatsApp', 'Close'], 'Cancel, Send WhatsApp and the dialog\'s own close button');
  assert.equal(changed, 0);
  await click(dialogButton('Send WhatsApp'));
  assert.deepEqual(posts(), ['/api/invitations/invite/whatsapp/']);
  assert.deepEqual(globalThis.__salesApi.calls.at(-1).data, { resend: false, template_version: 3 }, 'sends against the previewed template version');
  assert.ok(dialogText().includes('Sent on WhatsApp.'));
  assert.ok(dialogButton('Close')); assert.ok(!dialogButton('Send WhatsApp'), 'nothing to send twice from one preview');
  assert.equal(changed, 1);
  assert.equal(localStorage.length, 0); assert.equal(sessionStorage.length, 0);
  await click(dialogButton('Close'));
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 0);
});
test('The sending-switched-off notice shows only while WhatsApp sending is off', async () => {
  const off = { code: 'SENDING_DISABLED', message: 'WhatsApp sending is switched off (COMMUNICATIONS_SENDING_ENABLED).' };
  whatsappServer(previewOf({ problem: off })); await open('invitations', { data: [invitation], user: admin });
  await click(button('Send WhatsApp'));
  assert.ok(dialogText().includes('WhatsApp sending is switched off'));
  assert.ok(dialogText().includes('Hi Enrolled Student,'), 'the message is still previewed');
  assert.ok(dialogButton('Send WhatsApp').disabled);
  await cleanup(); cleanup = null;
  whatsappServer(previewOf()); await open('invitations', { data: [invitation], user: admin });
  await click(button('Send WhatsApp'));
  assert.ok(!dialogText().includes('switched off'));
  assert.equal(document.querySelectorAll('[role="dialog"] [role="alert"]').length, 0, 'no notice at all while sending is on');
  assert.ok(!dialogButton('Send WhatsApp').disabled);
});
test('Cancel closes the WhatsApp preview without sending', async () => {
  whatsappServer(previewOf()); await open('invitations', { data: [invitation], user: admin });
  await click(button('Send WhatsApp')); await click(dialogButton('Cancel'));
  assert.equal(document.querySelectorAll('[role="dialog"]').length, 0);
  assert.deepEqual(posts(), []);
});
test('Login details already sent warn first, and go again only as an explicit resend', async () => {
  const duplicate = { code: 'ALREADY_SENT', message: 'These login details were already sent on WhatsApp (Dec 9). Sending again sends the same details a second time.' };
  whatsappServer(previewOf({ duplicate })); await open('invitations', { data: [invitation], user: admin });
  await choose('Resend Invitation');
  assert.ok(dialogText().includes('Resend Invitation'));
  assert.ok(dialogText().includes('already sent on WhatsApp'));
  assert.ok(!dialogButton('Send WhatsApp'));
  await click(dialogButton('Send Again'));
  assert.deepEqual(globalThis.__salesApi.calls.at(-1).data, { resend: true, template_version: 3 });
});
test('A message already queued, or one that cannot go, cannot be sent from the preview', async () => {
  whatsappServer(previewOf({ duplicate: { code: 'ALREADY_QUEUED', message: 'A WhatsApp message with these login details is already queued or being sent.' } }));
  await open('invitations', { data: [invitation], user: admin });
  await click(button('Send WhatsApp'));
  assert.ok(dialogText().includes('already queued'));
  assert.ok(dialogButton('Send Again').disabled);
  await cleanup(); cleanup = null;
  whatsappServer(previewOf({ recipient: null, problem: { code: 'NO_MOBILE_NUMBER', message: 'The student has no valid mobile number on record.' } }));
  await open('invitations', { data: [invitation], user: admin });
  await click(button('Send WhatsApp'));
  assert.ok(dialogText().includes('No mobile number')); assert.ok(dialogText().includes('no valid mobile number'));
  assert.ok(dialogButton('Send WhatsApp').disabled);
  await click(dialogButton('Send WhatsApp'));
  assert.deepEqual(posts(), []);
});
test('A refused send says why and reads the list again; a failed preview says so', async () => {
  let changed = 0;
  whatsappServer(previewOf(), () => failWith(409, { error: 'TEMPLATE_CHANGED', message: 'The template was changed after the preview was shown. Look at the new preview before sending.' }));
  await open('invitations', { data: [invitation], user: admin, onChanged: () => { changed++; } });
  await click(button('Send WhatsApp')); await click(dialogButton('Send WhatsApp'));
  assert.ok(dialogText().includes('The template was changed after the preview was shown.'));
  assert.equal(changed, 1);
  await cleanup(); cleanup = null;
  serve(() => failWith(404, { error: 'CREDENTIALS_UNAVAILABLE', message: 'This invitation has no Learn account.' }));
  await open('invitations', { data: [invitation], user: admin });
  await click(button('Send WhatsApp'));
  assert.ok(dialogText().includes('This invitation has no Learn account.'));
  assert.ok(dialogButton('Send WhatsApp').disabled);
});
// ---------------------------------------------------------------- no WhatsApp status, filters, paging
const row = (n, extra = {}) => ({ ...invitation, id: `inv-${n}`, student_name: `Student ${String(n).padStart(2, '0')}`,
  student_code: `EDP${String(n).padStart(5, '0')}`, username: `edp${String(n).padStart(5, '0')}`, ...extra });
const summaryOf = (status, extra = {}) => ({ status, sent_count: 0, queued_count: 0, last_sent_at: null, failure_reason: null, ...extra });
const bodyRows = () => [...document.querySelectorAll('tbody tr')];
const shownNames = () => bodyRows().map(tr => tr.querySelectorAll('td')[1].textContent);

// Any delivery label or failure reason on show (each was a badge of its own).
const showsDelivery = root => [...root.querySelectorAll('*')].some(el => ['Sent', 'Not Sent', 'Failed', 'Queued'].includes(el.textContent.trim()))
  || /WhatsApp Status|Template not approved/.test(root.textContent) || Boolean(root.querySelector('[title="Template not approved"]'));
const deliveredRows = () => [
  row(1, { whatsapp: summaryOf('SENT', { sent_count: 1 }) }), row(2, { whatsapp: summaryOf('NOT_SENT') }),
  row(3, { whatsapp: summaryOf('FAILED', { failure_reason: 'Template not approved' }) }), row(4, { whatsapp: summaryOf('QUEUED', { queued_count: 1 }) }),
];
test('No row shows a WhatsApp status, whatever the API reports; Send WhatsApp stays', async () => {
  serve(() => ({}));
  await open('invitations', { data: deliveredRows(), user: admin });
  assert.equal(bodyRows().length, 4);
  for (const tr of bodyRows()) {
    // Select, Student, EDP ID, Username, Invitation Status, Student Status, Invited At, Actions.
    assert.equal(tr.querySelectorAll('td').length, 8);
    assert.ok(!showsDelivery(tr), tr.textContent);
    assert.ok([...tr.querySelectorAll('button')].some(el => el.textContent === 'Send WhatsApp'));
  }
});
test('A phone card shows no WhatsApp status either', async () => {
  const wide = window.innerWidth;
  Object.defineProperty(window, 'innerWidth', { value: 375, configurable: true, writable: true });
  try {
    serve(() => ({}));
    await open('invitations', { data: deliveredRows(), user: admin });
    const cards = [...document.querySelectorAll('article')];
    assert.equal(cards.length, 4); assert.ok(!document.querySelector('table'));
    for (const card of cards) {
      assert.ok(card.textContent.includes('Pending'));
      assert.ok(!showsDelivery(card), card.textContent);
    }
  } finally {
    Object.defineProperty(window, 'innerWidth', { value: wide, configurable: true, writable: true });
  }
});
test('Search and the invitation status filter, applied together from the URL; an old WhatsApp filter link is ignored', async () => {
  const data = [row(1), row(2, { status: 'ACCEPTED' }), row(3), row(4, { status: 'ACCEPTED' })]
    .map((invitation, i) => ({ ...invitation, whatsapp: summaryOf(['SENT', 'SENT', 'FAILED', 'NOT_SENT'][i]) }));
  serve(() => ({})); await open('invitations', { data, user: admin });
  assert.ok(document.querySelector('input[aria-label="Search invitations"]'));
  assert.deepEqual([...document.querySelectorAll('[role="combobox"]')].map(el => el.getAttribute('aria-label')),
    ['Filter by invitation status', 'Rows per page']);
  assert.ok(!text().includes('WhatsApp status'));
  await cleanup(); cleanup = null;
  await open('invitations', { data, user: admin }, '/invitations?status=ACCEPTED');
  assert.deepEqual(shownNames(), ['Student 02', 'Student 04']);
  await cleanup(); cleanup = null;
  await open('invitations', { data, user: admin }, '/invitations?q=edp00004&status=ACCEPTED');
  assert.deepEqual(shownNames(), ['Student 04']);
  await cleanup(); cleanup = null;
  await open('invitations', { data, user: admin }, '/invitations?whatsapp=FAILED');
  assert.equal(bodyRows().length, 4, 'a bookmarked WhatsApp filter no longer narrows the list');
  assert.ok(!button('Clear all filters'));
  await cleanup(); cleanup = null;
  await open('invitations', { data, user: admin }, '/invitations?q=EDP00003&status=ACCEPTED');
  assert.ok(text().includes('No invitations match these filters'));
  await click(button('Clear all filters'));
  assert.equal(bodyRows().length, 4);
});
test('The list is paged ten at a time, with previous and next', async () => {
  serve(() => ({}));
  await open('invitations', { data: Array.from({ length: 13 }, (_, i) => row(i + 1)), user: admin });
  const status = () => document.querySelector('nav[aria-label="Pagination"] [role="status"]').textContent;
  assert.equal(bodyRows().length, 10); assert.equal(status(), '1 – 10 of 13');
  const previous = () => document.querySelector('button[aria-label="Previous page"]');
  const next = () => document.querySelector('button[aria-label="Next page"]');
  assert.ok(previous().disabled);
  await click(next());
  assert.equal(status(), '11 – 13 of 13'); assert.deepEqual(shownNames(), ['Student 11', 'Student 12', 'Student 13']);
  assert.ok(next().disabled);
  await click(previous());
  assert.equal(status(), '1 – 10 of 13');
});
test('A row checkbox selects it; the header one selects the page', async () => {
  serve(() => ({})); await open('invitations', { data: [row(1), row(2), row(3)], user: admin });
  const all = () => document.querySelector('th input[type="checkbox"]');
  const boxes = () => bodyRows().map(tr => tr.querySelector('input[type="checkbox"]'));
  await click(boxes()[0]);
  assert.deepEqual(boxes().map(b => b.checked), [true, false, false]);
  assert.ok(all().indeterminate); assert.ok(!all().checked);
  await click(all());
  assert.deepEqual(boxes().map(b => b.checked), [true, true, true]); assert.ok(all().checked);
  await click(all());
  assert.deepEqual(boxes().map(b => b.checked), [false, false, false]);
  assert.equal(globalThis.__salesApi.calls.length, 0, 'selecting sends nothing');
});
// ---------------------------------------------------------------- student profile link, ⋯ menu
const profileViewer = { ...admin, permissions: [...admin.permissions, 'accounts.view_all_students'] };
const profileRows = () => [row(1, { student_id: 'a1b2c3d4-0000-4000-8000-000000000001' }),
  row(2, { student_id: null, student_name: 'Unlinked Student', legacy: true, username: null, credentials_available: false })];
const links = root => [...root.querySelectorAll('a')].map(a => [a.textContent, a.getAttribute('href')]);
test('A linked student’s name opens their existing profile, by the student’s id', async () => {
  serve(() => ({}));
  await open('invitations-routed', { data: profileRows(), user: profileViewer }, '/invitations');
  assert.deepEqual(links(document.querySelector('tbody')), [['Student 01', '/students/a1b2c3d4-0000-4000-8000-000000000001']]);
  assert.equal(bodyRows()[0].querySelectorAll('td')[1].className.includes('font-medium'), true, 'the Student cell keeps its style');
  await click(document.querySelector('tbody a'));
  assert.ok(text().includes('Student profile a1b2c3d4-0000-4000-8000-000000000001'));
  assert.equal(globalThis.__salesApi.calls.length, 0, 'navigation only: nothing is sent');
});
test('No profile link without a linked student, or for someone who cannot open student profiles', async () => {
  serve(() => ({}));
  await open('invitations-routed', { data: profileRows(), user: profileViewer }, '/invitations');
  assert.ok(bodyRows()[1].textContent.includes('Unlinked Student'));
  assert.equal(bodyRows()[1].querySelectorAll('a').length, 0, 'never a link to a guessed profile');
  await cleanup(); cleanup = null;
  await open('invitations-routed', { data: profileRows(), user: admin }, '/invitations');
  assert.ok(text().includes('Student 01'));
  assert.equal(document.querySelectorAll('tbody a').length, 0, 'no link to a page the guard would refuse');
});
test('A phone card’s name links to the profile the same way', async () => {
  const wide = window.innerWidth;
  Object.defineProperty(window, 'innerWidth', { value: 375, configurable: true, writable: true });
  try {
    serve(() => ({}));
    await open('invitations-routed', { data: profileRows(), user: profileViewer }, '/invitations');
    const cards = [...document.querySelectorAll('article')];
    assert.deepEqual(links(cards[0].querySelector('h2')), [['Student 01', '/students/a1b2c3d4-0000-4000-8000-000000000001']]);
    assert.equal(cards[1].querySelectorAll('h2 a').length, 0);
  } finally {
    Object.defineProperty(window, 'innerWidth', { value: wide, configurable: true, writable: true });
  }
});
test('The ⋯ menu opens from its own row’s button, over the table, without locking the page, actions unchanged', async () => {
  serve(() => ({}));
  await open('invitations', { data: [row(1), row(2), row(3)], user: admin });
  const triggers = () => bodyRows().map(tr => tr.querySelector('button[aria-haspopup="menu"]'));
  const second = triggers()[1];
  second.focus();
  await act(async () => second.dispatchEvent(new window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true })));
  await settle();
  assert.deepEqual(triggers().map(el => el.getAttribute('aria-expanded')), ['false', 'true', 'false'], 'only the clicked row’s button is open');
  assert.equal(second.getAttribute('data-state'), 'open', 'the open button is marked');
  const menu = document.querySelector('[role="menu"]');
  assert.equal(menu.getAttribute('aria-labelledby'), second.id, 'the menu belongs to that button');
  assert.ok(!document.querySelector('table').contains(menu), 'rendered outside the table, so nothing clips it');
  assert.ok(!document.body.hasAttribute('data-scroll-locked') && document.body.style.pointerEvents !== 'none', 'the page still scrolls');
  assert.deepEqual(menuItems().map(el => el.textContent.trim()), MENU);
  assert.deepEqual(enabledItems(), ['Reveal Password', 'Copy Login Details', 'Share Login Link', 'Resend Invitation'], 'eligibility unchanged: nothing to reset on this row');
});
test('The Activity Log names credential and WhatsApp events and never shows a password', async () => {
  const { actionLabel, describeActivity } = harness;
  assert.equal(actionLabel('invitation.password_reset'), 'Learn password reset');
  assert.equal(actionLabel('invitation.credentials_copied'), 'Login details copied');
  assert.equal(describeActivity({ action: 'invitation.password_reset', context: { unlocked: false } }), 'Reset the Learn password to a temporary one');
  assert.equal(describeActivity({ action: 'invitation.password_reset', context: { unlocked: true } }),
    'Reset the Learn password to a temporary one and cleared a sign-in lockout');
  assert.equal(actionLabel('invitation.credentials_regenerated'), 'Temporary password regenerated');
  assert.equal(actionLabel('invitation.credentials_revealed'), 'Temporary password revealed');
  assert.equal(actionLabel('invitation.credentials_created'), 'Learn credentials issued');
  assert.equal(describeActivity({ action: 'invitation.credentials_regenerated', context: { unlocked: false } }), 'Regenerated the temporary Learn password');
  assert.equal(describeActivity({ action: 'invitation.credentials_regenerated', context: { unlocked: true } }),
    'Regenerated the temporary Learn password and cleared a sign-in lockout');
  assert.equal(actionLabel('invitation.whatsapp_sent'), 'WhatsApp message sent');
  assert.equal(actionLabel('invitation.whatsapp_queued'), 'WhatsApp message queued');
  assert.equal(actionLabel('invitation.whatsapp_failed'), 'WhatsApp message failed');
  assert.equal(actionLabel('invitation.whatsapp_retry'), 'WhatsApp message retrying');
  assert.equal(actionLabel('invitation.whatsapp_cancelled'), 'WhatsApp message cancelled');
  assert.equal(describeActivity({ action: 'invitation.whatsapp_sent', context: { event: 'MANUAL', resend: false } }), 'Sent the Learn login details on WhatsApp');
  assert.equal(describeActivity({ action: 'invitation.whatsapp_sent', context: { event: 'MANUAL', resend: true } }), 'Sent the Learn login details on WhatsApp again');
  assert.equal(describeActivity({ action: 'invitation.whatsapp_queued', context: { event: 'PASSWORD_RESET' } }),
    'Queued the Learn login details on WhatsApp (automatic: password reset)');
  assert.equal(describeActivity({ action: 'invitation.whatsapp_failed', context: { event: 'INVITATION_CREATED', error_code: 'TEMPLATE_NOT_APPROVED' } }),
    'The Learn login details could not be sent on WhatsApp — TEMPLATE_NOT_APPROVED (automatic: invitation created)');
  assert.equal(describeActivity({ action: 'invitation.whatsapp_cancelled', context: { reason: 'SUPERSEDED' } }),
    'Cancelled the queued WhatsApp message — newer login details were issued');
});
// ---------------------------------------------------------------- the page
test('The page header keeps only Invite Student, which only says invitations come from enrollment', async () => {
  serve((entry) => (entry.method === 'GET' && entry.url === '/api/invitations/' ? [invitation] : {}));
  await open('invitations-page', { user: formerInviter });
  assert.ok(text().includes('Enrolled Student'), 'the list still loads');
  assert.ok(text().includes('Manage student invitations, credentials and WhatsApp messages.'));
  for (const gone of ['Templates', 'Triggers', 'Settings', 'Trigger Sending', 'New Invitation']) assert.ok(!text().includes(gone), gone);
  await click(button('Invite Student'));
  assert.ok(text().includes('Student invitations are now created automatically during enrollment.'));
  for (const gone of ['Student ID', 'Verify', 'Create Invitation']) assert.ok(!text().includes(gone), gone);
  assert.equal(document.querySelectorAll('[role="dialog"] input').length, 0, 'no form');
  assert.deepEqual(globalThis.__salesApi.calls.map((e) => `${e.method} ${e.url}`), ['GET /api/invitations/'], 'nothing is looked up or created');
});
test('The stat cards count the listed invitations and their WhatsApp messages', async () => {
  serve(() => [
    row(1, { whatsapp: summaryOf('SENT', { sent_count: 2 }) }),
    row(2, { status: 'ACCEPTED', whatsapp: summaryOf('NOT_SENT', { sent_count: 1 }) }),
    row(3, { whatsapp: summaryOf('QUEUED', { queued_count: 1 }) }),
    row(4, { legacy: true, username: null, credentials_available: false, whatsapp: summaryOf('NOT_SENT') }),
    row(5, { status: 'EXPIRED' }),
  ]);
  await open('invitations-page', { user: admin });
  const cards = [...document.querySelectorAll('ul[aria-label="Invitation counts"] li')].map(li => li.textContent);
  assert.deepEqual(cards, ['5Total Invitations', '1Activated', '2Pending', '1WhatsApp Queue', '3Messages Sent']);
});
test('The Students page has no New Student action', async () => {
  serve(() => ({}));
  await open('students', { students: [], user: { role: 'ADMIN', permissions: ['accounts.view_all_students', 'accounts.view_full_student_record', 'accounts.change_student_details', 'accounts.create_invitation'] }, onChanged: () => {} });
  assert.ok(!text().includes('New Student')); assert.ok(![...document.querySelectorAll('a[href]')].some((a) => a.getAttribute('href').includes('/invitations')));
});
let failures = 0;
for (const { name, fn } of tests) {
  try { await fn(); console.log(`PASS ${name}`); }
  catch (err) { failures++; console.log(`FAIL ${name}: ${err.stack}`); }
  finally { if (cleanup) await cleanup(); cleanup = null; await settle(); }
}
console.error = quiet;
console.log(`${tests.length - failures}/${tests.length} Learn and invitation frontend tests passed.`);
window.close(); process.exit(failures ? 1 : 0);
