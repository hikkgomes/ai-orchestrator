import { fileURLToPath } from 'node:url';
import assert from 'node:assert/strict';
import { test } from 'node:test';
import { build } from 'esbuild';
import { readFile } from 'node:fs/promises';
import { JSDOM } from 'jsdom';
const html = await readFile(new URL('workspace.html', import.meta.url), 'utf8');
const result = await build({ entryPoints: [fileURLToPath(new URL('workspace.ts', import.meta.url))], bundle: true, format: 'iife', write: false, plugins: [{ name: 'host', setup(b) { b.onResolve({ filter: /^@modelcontextprotocol\/ext-apps$/ }, () => ({ path: 'host', namespace: 'test' })); b.onLoad({ filter: /.*/, namespace: 'test' }, () => ({ contents: `export class App {constructor(){window.testHost=this}async connect(){}getHostContext(){return window.testHostContext||{}}async callServerTool({name,arguments:args},options){window.testHostOptions=options;return {structuredContent:await window.testTool(name,args)}}async openLink(){return {}}}`, loader: 'js' })); } }] });
const settings = () => ({ routing: { mode: 'auto', implementer: null, reviewers: [] }, instructions: '', providers: {} });
const option = (id, label, values = ['low', 'high'], default_effort = 'high') => ({ id, label, efforts: values.map(value => ({ value, label: value || 'Use model variant' })), default_effort, availability: 'available' });
const options = () => ({
    coordinator: { provider: 'agy', display_name: 'Gemini', model: 'gemini-4-hydrogen-high', effort: 'high' },
    profiles: [
        { provider: 'agy', provider_name: 'Gemini', model: 'gemini-4-hydrogen-high', effort: 'high', model_options: [option('gemini-4-hydrogen-high', 'Gemini 4 Hydrogen High', ['', 'high'], ''), option('gemini-4-hydrogen-low', 'Gemini 4 Hydrogen Low', [''], '')] },
        { provider: 'claude', provider_name: 'Claude', model: 'opus', effort: 'high', model_options: [option('opus', 'Opus 5.5', ['', 'low', 'high', 'max'], ''), option('sonnet', 'Sonnet 5.5', ['', 'low', 'high'], '')] },
        { provider: 'codex', provider_name: 'Codex', model: 'gpt-6-luna', effort: 'high', model_options: [option('gpt-6-luna', 'GPT-6-Luna'), option('gpt-6.2-astra', 'GPT-6.2-Astra', ['low', 'medium', 'high', 'xhigh', 'max', 'ultra']), option('gpt-6.2-sol', 'GPT-6.2-Sol', ['low', 'medium', 'high', 'xhigh'])] },
    ].map(profile => ({ ...profile, display_name: profile.provider_name, catalogue_status: 'ready', catalogue_message: '', catalogue_source: 'Test client', catalogue_checked_at: '2026-12-05T13:00:00Z', can_implement: true, can_review: true })),
    required_reviewers: [],
});
const chat = (id, project_id, title) => ({ id, project_id, title, provider: 'agy', settings: settings(), settings_revision: 1, status: 'idle', messages: [], created_at: '2026-12-04T10:00:00Z', updated_at: '2026-12-04T10:00:00Z' });
const initial = () => ({ projects: [{ id: 'p1', name: 'Invest Tracker', path: '/Users/example/Git/invest', conversation_options: options() }, { id: 'p2', name: 'Trading Bot', path: '/Users/example/Git/trading', conversation_options: options() }], conversations: [], tasks: [], conversation_options: options(), event_cursor: 0, providers: { coordinator: 'agy' } });
const knowledge = () => ({ revision: 2, updated_at: '2026-12-04T10:00:00Z', preferences: { implementer: 'claude', reviewers: ['codex'] }, entries: [{ id: 'n1', provider: 'agy', kind: 'prompt_style', role: 'coordinator', text: 'Short explanations.', source: 'user', date: '2026-12-04', evidence: [] }], observations: { through_receipt_id: 0, by_provider: [] } });
async function until(fn) { for (let i = 0; i < 100; i++) {
    if (fn())
        return;
    await new Promise(r => setTimeout(r, 5));
} assert.fail('UI did not reach expected state'); }
async function fixture({ state = initial(), embedded = false, handler, hostContext, setup, url = 'http://127.0.0.1:8765/', authenticated = true } = {}) {
    const dom = new JSDOM(html, { url, runScripts: 'outside-only', pretendToBeVisual: true });
    const { window } = dom;
    const calls = [];
    const httpCalls = [];
    const startsAuthenticated = authenticated;
    window.structuredClone = structuredClone;
    window.HTMLDialogElement.prototype.showModal = function () { this.open = true; };
    window.HTMLDialogElement.prototype.close = function () { this.open = false; };
    const handle = async (name, args, endpoint = "embedded") => {
        calls.push({ name, args, endpoint });
        const custom = await handler?.(name, args, endpoint);
        if (custom !== undefined)
            return custom;
        if (name === 'harness_open_workspace')
            return structuredClone(state);
        if (name === 'harness_events')
            return { events: [], next_cursor: 0 };
        if (name === 'harness_conversation')
            return structuredClone(state.conversations.find(x => x.id === args.conversation_id));
        if (name === 'harness_task')
            return structuredClone(state.tasks.find(x => x.id === args.task_id));
        if (name === 'harness_create_chat') {
            const c = chat(`c${state.conversations.length + 1}`, args.project_id, args.title || 'New chat');
            c.settings = structuredClone(args.settings);
            state.conversations.push(c);
            return structuredClone(c);
        }
        if (name === 'harness_attach_conversation_project') { const c = state.conversations.find(x => x.id === args.conversation_id); c.project_id = args.project_id; return structuredClone(c); }
        if (name === 'harness_send_message') {
            const c = state.conversations.find(x => x.id === args.conversation_id);
            c.messages.push({ role: 'user', content: args.message, status: 'completed', created_at: '2026-12-04T10:01:00Z' });
            if (c.title === 'New chat')
                c.title = args.message.slice(0, 70);
            return { status: 'queued' };
        }
        if (name === 'harness_conversation_settings') {
            const c = state.conversations.find(x => x.id === args.conversation_id);
            return { revision: c.settings_revision, settings: structuredClone(c.settings), options: options() };
        }
        if (name === 'harness_update_conversation_settings') {
            const c = state.conversations.find(x => x.id === args.conversation_id);
            c.settings = structuredClone(args.settings);
            c.settings_revision++;
            return { revision: c.settings_revision, settings: c.settings, options: options() };
        }
        if (name === 'harness_refresh_models')
            return { options: options() };
        if (name === 'harness_update_conversation_title') {
            const c = state.conversations.find(x => x.id === args.conversation_id);
            c.title = args.title;
            return structuredClone(c);
        }
        if (name === 'harness_open_project')
            return { id: 'p3', name: 'Opened project', path: args.path, conversation_options: options() };
        if (name === 'harness_create_project')
            return { id: 'p4', name: args.name, path: `${args.parent_path}/${args.name}`, conversation_options: options() };
        if (name === 'harness_pick_folder')
            return { status: 'cancelled' };
        if (name === 'harness_routing_knowledge')
            return knowledge();
        if (name === 'harness_update_routing')
            return { ...knowledge(), ...args, revision: 3 };
        return {};
    };
    if (embedded) {
        Object.defineProperty(window, 'parent', { value: {} });
        window.testTool = handle;
        window.testHostContext = hostContext;
    }
    window.fetch = async (path, init = {}) => {
        httpCalls.push({ path, init });
        if (path === '/api/session') return { ok: authenticated, status: authenticated ? 200 : 401, json: async () => authenticated ? { remote_connections: false } : { error: 'Unlock this workspace to continue.' } };
        try {
            const value = await handle(path.split('/').at(-1), JSON.parse(init.body || '{}'), path);
            if (path === '/api/pair') authenticated = true;
            return { ok: true, json: async () => value };
        } catch (error) { return { ok: false, status: 409, json: async () => ({ error: error.message }) }; }
    };
    await setup?.(window);
    window.eval(result.outputFiles[0].text);
    await until(() => startsAuthenticated ? window.document.querySelector('#connection-status').textContent.startsWith('Connected to') : !window.document.querySelector('#unlock').hidden);
    return { window, document: window.document, state, calls, httpCalls, close() { dom.window.close(); } };
}
function type(f, id, text) { const input = f.document.getElementById(id); input.value = text; input.dispatchEvent(new f.window.Event('input', { bubbles: true })); }
function choose(f, id, value) { const select = f.document.getElementById(id); select.value = value; select.dispatchEvent(new f.window.Event('change', { bubbles: true })); }
function submit(f, id) { f.document.getElementById(id).dispatchEvent(new f.window.Event('submit', { bubbles: true, cancelable: true })); }
function attach(f, index = 0) { f.document.querySelector('#project-chip').click(); f.document.querySelectorAll('.recent-project')[index].click(); }
async function select(f, title) { [...f.document.querySelectorAll('.chat-item')].find(x => x.textContent.includes(title)).click(); await until(() => f.document.querySelector('#conversation-title').textContent === title || f.document.querySelector('#message-input').value === title); }

for (const lateResponse of [false, true]) test(`native owner session renewal preserves drafts and coalesces ${lateResponse ? 'late' : 'concurrent'} 401 responses`, async () => {
    let expired = false, renewals = 0, release, releaseLate;
    const requests = [];
    const f = await fixture({ setup: window => {
        const original = window.fetch;
        window.fetch = async (path, init = {}) => {
            if (expired) {
                requests.push(path);
                const denied = { ok: false, status: 401, json: async () => ({ error: 'Unlock this workspace to continue.' }) };
                if (lateResponse && path === '/api/devices') return new Promise(resolve => { releaseLate = () => resolve(denied); });
                return denied;
            }
            requests.push(path);
            return original(path, init);
        };
        window.relayDesktop = { refreshSession: () => { renewals++; return new Promise(resolve => { release = () => { expired = false; resolve({ authenticated: true }); }; }); }, notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {} };
    } });
    try {
        type(f, 'message-input', 'Keep my unsent work');
        requests.length = 0; expired = true;
        f.document.querySelector('#app-settings-button').click();
        await until(() => release && requests.includes('/api/devices'));
        assert.equal(renewals, 1);
        assert.equal(f.document.querySelector('#workspace').hidden, false);
        release();
        if (lateResponse) { await until(() => requests.filter(path => path === '/api/client').length === 2); releaseLate(); }
        await until(() => f.document.querySelector('#devices-list').textContent.includes('No paired devices'));
        assert.equal(renewals, 1);
        assert.equal(requests.filter(path => path === '/api/client').length, 2);
        assert.equal(requests.filter(path => path === '/api/devices').length, 2);
        assert.equal(f.document.querySelector('#workspace').hidden, false);
        assert.equal(f.document.querySelector('#unlock').hidden, true);
        assert.equal(f.document.querySelector('#app-settings-dialog').open, true);
        assert.equal(f.document.querySelector('#message-input').value, 'Keep my unsent work');
    } finally { f.close(); }
});

test('a failed native session retry locks once without dropping the pending message or repeating the mutation', async () => {
    let expired = false, renewals = 0;
    const attempts = [];
    const f = await fixture({ setup: window => {
        const original = window.fetch;
        window.fetch = async (path, init = {}) => {
            if (expired) {
                attempts.push({ path, body: init.body });
                return { ok: false, status: 401, json: async () => ({ error: 'Unlock this workspace to continue.' }) };
            }
            return original(path, init);
        };
        window.relayDesktop = { refreshSession: async () => { renewals++; return { authenticated: true }; }, notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {} };
    } });
    try {
        type(f, 'message-input', 'Save this exact request'); expired = true;
        submit(f, 'message-form');
        await until(() => !f.document.querySelector('#unlock').hidden);
        assert.equal(renewals, 1);
        const mutations = attempts.filter(item => item.path.endsWith('/harness_create_chat'));
        assert.equal(mutations.length, 2);
        assert.equal(mutations[0].body, mutations[1].body);
        assert.equal(f.calls.some(item => item.name === 'harness_create_chat'), false);
        assert.equal(f.document.querySelector('#message-input').value, 'Save this exact request');
        assert.equal(f.document.querySelector('#workspace').hidden, true);
    } finally { f.close(); }
});

test('ordinary web and paired-device sessions remain locked after revocation', async () => {
    for (const paired of [false, true]) {
        let expired = false, renewals = 0;
        const f = await fixture({ handler: name => name === 'client' && paired ? { mode: 'device' } : undefined, setup: window => {
            const original = window.fetch;
            window.fetch = async (path, init = {}) => expired ? { ok: false, status: 401, json: async () => ({ error: 'Unlock this workspace to continue.' }) } : original(path, init);
            if (paired) window.relayDesktop = { refreshSession: async () => { renewals++; return { authenticated: true }; }, notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {} };
        } });
        try {
            type(f, 'message-input', 'Retain the draft'); expired = true;
            submit(f, 'message-form');
            await until(() => !f.document.querySelector('#unlock').hidden);
            assert.equal(renewals, 0);
            assert.equal(f.document.querySelector('#message-input').value, 'Retain the draft');
        } finally { f.close(); }
    }
});

test('a rejected remote-node grant cannot trigger local owner renewal', async () => {
    let renewals = 0, remoteRequests = 0;
    const f = await fixture({ handler: name => name === 'nodes' ? { nodes: [{ id: 'local', name: 'MacBook', local: true }, { id: 'server', name: 'Server' }] } : undefined, setup: window => {
        const original = window.fetch;
        window.fetch = async (path, init = {}) => {
            if (path.startsWith('/api/nodes/server/')) { remoteRequests++; return { ok: false, status: 401, json: async () => ({ error: 'The remote grant was revoked.' }) }; }
            return original(path, init);
        };
        window.relayDesktop = { refreshSession: async () => { renewals++; return { authenticated: true }; }, notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {} };
    } });
    try {
        const before = remoteRequests;
        choose(f, 'node-select', 'server');
        await until(() => f.document.querySelector('#banner').textContent.includes('remote grant was revoked'));
        assert.equal(renewals, 0);
        assert.equal(remoteRequests, before + 1);
        assert.equal(f.document.querySelector('#workspace').hidden, false);
        assert.equal(f.document.querySelector('#unlock').hidden, true);
    } finally { f.close(); }
});

test('explicit Lock waits for an in-flight native renewal then deletes its session', async () => {
    let expired = false, renewals = 0, release;
    const order = [];
    const f = await fixture({ setup: window => {
        const original = window.fetch;
        window.fetch = async (path, init = {}) => {
            if (path === '/api/session' && init.method === 'DELETE') { order.push('delete'); expired = true; return { ok: true, json: async () => ({ authenticated: false }) }; }
            if (expired) return { ok: false, status: 401, json: async () => ({ error: 'Unlock this workspace to continue.' }) };
            return original(path, init);
        };
        window.relayDesktop = { refreshSession: () => { renewals++; return new Promise(resolve => { release = () => { order.push('renew'); expired = false; resolve({ authenticated: true }); }; }); }, notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {} };
    } });
    try {
        type(f, 'message-input', 'Keep this draft when locked'); expired = true;
        f.document.querySelector('#app-settings-button').click();
        await until(() => release);
        f.document.querySelector('#lock-workspace').click();
        assert.deepEqual(order, []);
        release();
        await until(() => order.includes('delete'));
        assert.deepEqual(order, ['renew', 'delete']);
        assert.equal(expired, true);
        assert.equal(renewals, 1);
        assert.equal(f.document.querySelector('#workspace').hidden, true);
        assert.equal(f.document.querySelector('#message-input').value, 'Keep this draft when locked');
    } finally { f.close(); }
});

test('explicit native Lock survives reinitialisation and clears only after a valid token unlock', async () => {
    const lockKey = 'relay-native-session-locked';
    let renewals = 0;
    const bridge = () => ({ refreshSession: async () => { renewals++; return { authenticated: true }; }, notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {} });
    let savedDrafts;
    const first = await fixture({ setup: window => { window.relayDesktop = bridge(); } });
    try {
        type(first, 'message-input', 'Restore this work after I unlock');
        first.document.querySelector('#lock-workspace').click();
        await until(() => !first.document.querySelector('#unlock').hidden);
        assert.equal(first.window.localStorage.getItem(lockKey), '1');
        savedDrafts = first.window.localStorage.getItem('relay-chat-drafts-v1');
    } finally { first.close(); }
    const restore = window => {
        window.relayDesktop = bridge();
        window.localStorage.setItem(lockKey, '1');
        window.localStorage.setItem('relay-chat-drafts-v1', savedDrafts);
    };
    const reloaded = await fixture({ authenticated: false, setup: restore });
    try {
        assert.equal(renewals, 0);
        assert.equal(reloaded.document.querySelector('#workspace').hidden, true);
        assert.equal(reloaded.httpCalls.some(item => item.path === '/api/session'), false);
        type(reloaded, 'access-token', 'invalid-token'); submit(reloaded, 'unlock-form');
        await until(() => reloaded.document.querySelector('#unlock-error').textContent.includes('Unlock this workspace'));
        assert.equal(reloaded.window.localStorage.getItem(lockKey), '1');
        assert.equal(renewals, 0);
    } finally { reloaded.close(); }
    const reconnected = await fixture({ url: 'http://127.0.0.1:8765/#token=valid-test-token', setup: restore });
    try {
        assert.equal(reconnected.window.localStorage.getItem(lockKey), null);
        assert.equal(reconnected.document.querySelector('#message-input').value, 'Restore this work after I unlock');
        assert.equal(reconnected.document.querySelector('#workspace').hidden, false);
        assert.equal(reconnected.httpCalls.filter(item => item.path === '/api/session' && item.init.method === 'POST').length, 1);
        assert.equal(renewals, 0);
    } finally { reconnected.close(); }
});

test('new chat is writable without a preset project or goal controls', async () => { const f = await fixture(); try {
    assert.equal(f.document.querySelector('#project-chip-label').textContent, 'Add project');
    assert.equal(f.document.querySelector('#message-input').disabled, false);
    assert.equal(f.document.querySelector('#project-select,#task-list,#new-task,#task-dialog'), null);
    type(f, 'message-input', 'Build an invoice editor');
    submit(f, 'message-form');
    await until(() => f.calls.some(x => x.name === 'harness_send_message'));
    assert.equal(f.calls.find(x => x.name === 'harness_create_chat').args.project_id, null);
    await until(() => f.document.querySelector('#message-input').value === '');
    assert.equal(f.document.querySelector('#project-popover').hidden, true);
}
finally {
    f.close();
} });
test('Enter sends atomic per-chat instructions and team; Shift Enter does not', async () => { const f = await fixture(); try {
    type(f, 'message-input', 'Add monthly totals');
    attach(f);
    f.document.querySelector('#chat-settings-button').click();
    await until(() => !f.document.querySelector('#save-chat-settings').disabled);
    f.document.querySelector('#chat-instructions').value = 'Keep the layout. Explain it simply.';
    const radio = f.document.querySelector('input[name="chat-routing-mode"][value="manual"]');
    radio.checked = true;
    radio.dispatchEvent(new f.window.Event('change'));
    const builder = f.document.querySelector('#chat-implementer');
    builder.value = 'claude';
    builder.dispatchEvent(new f.window.Event('change'));
    f.document.querySelector('input[name="chat-reviewer"][value="codex"]').checked = true;
    submit(f, 'chat-settings-form');
    await until(() => !f.document.querySelector('#chat-settings-dialog').open);
    const input = f.document.querySelector('#message-input');
    input.dispatchEvent(new f.window.KeyboardEvent('keydown', { key: 'Enter', shiftKey: true, bubbles: true, cancelable: true }));
    assert.equal(f.calls.some(x => x.name === 'harness_create_chat'), false);
    input.dispatchEvent(new f.window.KeyboardEvent('keydown', { key: 'Enter', bubbles: true, cancelable: true }));
    await until(() => f.calls.some(x => x.name === 'harness_send_message'));
    const c = f.calls.find(x => x.name === 'harness_create_chat');
    assert.equal(c.args.project_id, 'p1');
    assert.equal(c.args.settings.instructions, 'Keep the layout. Explain it simply.');
    assert.equal(c.args.settings.routing.implementer, 'claude');
    assert.deepEqual(c.args.settings.routing.reviewers, ['codex']);
    assert.ok(c.args.request_id);
    assert.equal(f.calls.some(x => x.name === 'harness_start_task' || x.name === 'harness_update_routing'), false);
}
finally {
    f.close();
} });
test('drafts survive switching chats; New chat starts blank without inheriting a project', async () => { const state = initial(); state.conversations = [chat('c1', 'p1', 'CSV exports'), chat('c2', 'p2', 'Order preview')]; const f = await fixture({ state }); try {
    type(f, 'message-input', 'My unsent design question');
    attach(f, 1);
    await select(f, 'CSV exports');
    type(f, 'message-input', 'A CSV follow-up');
    await select(f, 'Order preview');
    assert.equal(f.document.querySelector('#message-input').value, '');
    await select(f, 'CSV exports');
    assert.equal(f.document.querySelector('#message-input').value, 'A CSV follow-up');
    await select(f, 'My unsent design question');
    assert.equal(f.document.querySelector('#project-chip-label').textContent, 'Trading Bot');
    f.document.querySelector('#new-chat').click();
    await until(() => f.document.querySelector('#message-input').value === '');
    assert.equal(f.document.querySelector('#project-chip-label').textContent, 'Add project');
    assert.ok([...f.document.querySelectorAll('.chat-item')].some(x => x.textContent.includes('My unsent design question')));
}
finally {
    f.close();
} });
test('all-project search, durable rename and chat instructions stay scoped', async () => { const state = initial(); state.conversations = [chat('c1', 'p1', 'CSV exports'), chat('c2', 'p2', 'Order preview')]; const f = await fixture({ state }); try {
    type(f, 'chat-search', 'Trading Bot');
    assert.equal(f.document.querySelectorAll('.chat-item').length, 1);
    type(f, 'chat-search', '');
    await select(f, 'CSV exports');
    f.document.querySelector('#rename-chat').click();
    f.document.querySelector('#chat-title').value = 'Monthly exports';
    submit(f, 'rename-form');
    await until(() => f.document.querySelector('#conversation-title').textContent === 'Monthly exports');
    f.document.querySelector('#chat-settings-button').click();
    await until(() => !f.document.querySelector('#save-chat-settings').disabled);
    f.document.querySelector('#chat-instructions').value = 'Use short replies here';
    submit(f, 'chat-settings-form');
    await until(() => !f.document.querySelector('#chat-settings-dialog').open);
    assert.equal(state.conversations[0].settings.instructions, 'Use short replies here');
    assert.equal(state.conversations[1].settings.instructions, '');
    assert.equal(f.calls.some(x => x.name === 'harness_update_routing'), false);
    assert.equal(f.calls.find(x => x.name === 'harness_update_conversation_settings').args.expected_revision, 1);
}
finally {
    f.close();
} });
test('team lists providers separately from models and requires an explicit builder in manual mode', async () => { const f = await fixture(); try {
    f.document.querySelector('#chat-settings-button').click();
    await until(() => !f.document.querySelector('#save-chat-settings').disabled);
    assert.deepEqual([...f.document.querySelector('#chat-implementer').options].map(item => item.textContent), ['Choose a provider', 'Gemini', 'Claude', 'Codex']);
    assert.match(f.document.querySelector('#chat-model-codex').textContent, /GPT-6.2-Astra/);
    assert.match(f.document.querySelector('#chat-model-claude').textContent, /Sonnet 5.5/);
    assert.equal(f.document.querySelector('#chat-effort-codex').disabled, true);
    f.document.querySelector('input[name="chat-routing-mode"][value="manual"]').checked = true;
    submit(f, 'chat-settings-form');
    await until(() => f.document.querySelector('#chat-settings-error').textContent.includes('Choose a builder'));
    assert.equal(f.document.querySelector('#chat-settings-dialog').open, true);
}
finally {
    f.close();
} });
test('inline work belongs to its chat; evidence and apply controls target its ID', async () => { const state = initial(); state.conversations = [chat('c1', 'p1', 'CSV exports'), chat('c2', 'p2', 'Order preview')]; state.tasks = [{ id: 't2', conversation_id: 'c2', project_id: 'p2', goal: 'Add an order preview', status: 'ready', created_at: '2026-12-04T10:02:00Z', units: [{ title: 'Order preview', status: 'completed', implementer: 'claude', reviewers: ['codex'], commit: 'abc123', provider_profiles: { claude: { model: 'sonnet', label: 'Sonnet 5.5', effort: 'high' }, codex: { model: 'gpt-6.2-astra', label: 'GPT-6.2-Astra', effort: 'ultra' } } }], receipts: [{ kind: 'review', provider: 'codex', status: 'passed', details: { model: 'gpt-6.2-astra', requested_effort: 'ultra' } }], pending_acceptance: [{ name: 'Production check' }] }]; const f = await fixture({ state }); try {
    await select(f, 'CSV exports');
    assert.equal(f.document.querySelector('.work-card'), null);
    await select(f, 'Order preview');
    await until(() => f.document.querySelector('.work-card'));
    assert.match(f.document.querySelector('.work-card').textContent, /Claude · Sonnet 5.5 · high builds · Codex · GPT-6.2-Astra · ultra reviews/);
    assert.match(f.document.querySelector('.work-card').textContent, /Still to verify/);
    assert.equal(f.calls.some(x => x.name === 'harness_integrate_task'), false);
    [...f.document.querySelectorAll('.work-controls button')].find(x => x.textContent === 'Details').click();
    await until(() => f.document.querySelector('.receipt'));
    assert.ok([...f.document.querySelectorAll('.receipt summary')].some(item => /Codex · gpt-6.2-astra · ultra/.test(item.textContent)));
    assert.equal(f.document.querySelector('.worker-thread').open, false);
    assert.doesNotMatch(f.document.querySelector('.work-card').textContent, /Luna/);
    [...f.document.querySelectorAll('.work-controls button')].find(x => x.textContent === 'Apply changes').click();
    await until(() => f.calls.some(x => x.name === 'harness_integrate_task'));
    assert.equal(f.calls.find(x => x.name === 'harness_integrate_task').args.task_id, 't2');
}
finally {
    f.close();
} });
test('work cards use the active or last unit title and keep unplanned goals concise', async () => {
    const state = initial(); state.conversations = [chat('c1', 'p1', 'Work titles')];
    const goal = `Authorised isolated integration check.\n${'Detailed coordinator context. '.repeat(80)}`;
    const base = { conversation_id: 'c1', project_id: 'p1', goal, created_at: '2026-12-04T10:02:00Z' };
    state.tasks = [
        { ...base, id: 'completed', status: 'integrated', unit_index: 1, progress: { current_title: null }, units: [{ title: 'Create and verify evidence.json from attachments', status: 'completed' }] },
        { ...base, id: 'active', status: 'implementing', unit_index: 1, progress: { current_title: 'Add the preview' }, units: [{ title: 'Read the inputs', status: 'completed' }, { title: 'Add the preview', status: 'implementing' }, { title: 'Verify the export', status: 'pending' }] },
        { ...base, id: 'planning', status: 'planning', unit_index: 0, progress: { current_title: null }, units: [] },
        { ...base, id: 'long-goal', goal: 'A'.repeat(220), status: 'planning', unit_index: 0, units: [] },
    ];
    const f = await fixture({ state });
    try {
        await select(f, 'Work titles');
        await until(() => f.document.querySelectorAll('.work-card').length === 4);
        const title = id => f.document.querySelector(`[data-task-id="${id}"] .work-title`).textContent;
        assert.equal(title('completed'), 'Create and verify evidence.json from attachments');
        assert.equal(title('active'), 'Add the preview');
        assert.equal(f.document.querySelector('[data-task-id="active"] .work-current'), null);
        assert.equal(title('planning'), 'Authorised isolated integration check.');
        assert.ok(title('long-goal').length <= 160);
        assert.match(title('long-goal'), /…$/);
        assert.doesNotMatch(f.document.querySelector('#messages').textContent, /Detailed coordinator context/);
    } finally { f.close(); }
});
test('native folder cancellation keeps the draft; manual path and real host insets remain usable', async () => { const f = await fixture({ embedded: true, hostContext: { safeAreaInsets: { top: 48, bottom: 112 } } }); try {
    assert.equal(f.document.documentElement.style.getPropertyValue('--host-bottom'), '112px');
    f.window.testHost.onhostcontextchanged({ safeAreaInsets: { bottom: 32 } });
    assert.equal(f.document.documentElement.style.getPropertyValue('--host-bottom'), '32px');
    type(f, 'message-input', 'Keep this draft');
    f.document.querySelector('#project-chip').click();
    f.document.querySelector('#open-folder').click();
    await until(() => f.document.querySelector('#picker-status').textContent.includes('cancelled'));
    assert.equal(f.window.testHostOptions.timeout, 180000);
    assert.equal(f.document.querySelector('#banner').hidden, true);
    f.document.querySelector('#enter-project-path').click();
    f.document.querySelector('#project-path').value = '/Users/example/Git/another';
    submit(f, 'path-form');
    await until(() => !f.document.querySelector('#path-dialog').open);
    assert.equal(f.document.querySelector('#project-chip-label').textContent, 'Opened project');
    assert.equal(f.document.querySelector('#message-input').value, 'Keep this draft');
}
finally {
    f.close();
} });
test('new project retry keeps its request ID and location', async () => { let fail = true; const f = await fixture({ handler: name => { if (name === 'harness_create_project' && fail)
        throw new Error('Connection interrupted'); } }); try {
    f.document.querySelector('#project-chip').click();
    f.document.querySelector('#new-project').click();
    f.document.querySelector('#create-project-name').value = 'invoice-editor';
    f.document.querySelector('#create-project-parent').value = '/Users/example/Git';
    submit(f, 'create-project-form');
    await until(() => f.document.querySelector('#create-project-error').textContent.includes('interrupted'));
    fail = false;
    submit(f, 'create-project-form');
    await until(() => !f.document.querySelector('#create-project-dialog').open);
    const calls = f.calls.filter(x => x.name === 'harness_create_project');
    assert.equal(calls[0].args.request_id, calls[1].args.request_id);
    assert.equal(calls[1].args.parent_path, '/Users/example/Git');
    assert.equal(f.document.querySelector('#project-chip-label').textContent, 'invoice-editor');
}
finally {
    f.close();
} });
test('lost send response retains its text and reuses the same chat and request ID', async () => { let fail = true; const f = await fixture({ handler: name => { if (name === 'harness_send_message' && fail)
        throw new Error('Connection interrupted'); } }); try {
    type(f, 'message-input', 'Build the export');
    attach(f);
    submit(f, 'message-form');
    await until(() => f.document.querySelector('#banner').textContent.includes('interrupted'));
    assert.equal(f.document.querySelector('#message-input').value, 'Build the export');
    fail = false;
    submit(f, 'message-form');
    await until(() => f.calls.filter(x => x.name === 'harness_send_message').length === 2);
    const sent = f.calls.filter(x => x.name === 'harness_send_message');
    assert.equal(sent[0].args.request_id, sent[1].args.request_id);
    assert.equal(sent[0].args.conversation_id, sent[1].args.conversation_id);
    assert.equal(f.calls.filter(x => x.name === 'harness_create_chat').length, 1);
}
finally {
    f.close();
} });
test('background work remains reachable in Settings without a fabricated chat', async () => { const state = initial(); state.tasks = [{ id: 'orphan', project_id: 'p1', conversation_id: null, goal: 'Earlier CLI work', status: 'blocked', units: [], receipts: [] }]; const f = await fixture({ state }); try {
    assert.equal(f.document.querySelectorAll('.chat-item').length, 0);
    f.document.querySelector('#app-settings-button').click();
    await until(() => !f.document.querySelector('#other-work-button').hidden);
    f.document.querySelector('#other-work-button').click();
    assert.match(f.document.querySelector('#other-work-list').textContent, /Earlier CLI work/);
    [...f.document.querySelectorAll('#other-work-list button')].find(x => x.textContent === 'Resume').click();
    await until(() => f.calls.some(x => x.name === 'harness_resume_task'));
    assert.equal(f.calls.find(x => x.name === 'harness_resume_task').args.task_id, 'orphan');
    assert.equal(state.conversations.length, 0);
}
finally {
    f.close();
} });
test('settings contains connections and devices without global learned knowledge', async () => {
    const f = await fixture();
    try {
        f.document.querySelector('#app-settings-button').click();
        await until(() => f.document.querySelector('#app-settings-dialog').open);
        assert.equal(f.document.querySelector('#routing-dialog,#routing-button,#default-settings-form'), null);
        assert.ok(f.document.querySelector('#provider-connections'));
        assert.ok(f.document.querySelector('#device-settings'));
        assert.equal(f.calls.some(item => item.name === 'harness_routing_knowledge' || item.name === 'harness_update_routing'), false);
    } finally { f.close(); }
});
test('invalid saved model and route choices stay visible and can be replaced explicitly', async () => { const state = initial(); const original = chat('c1', 'p1', 'Old team'); original.settings = { routing: { mode: 'manual', implementer: 'claude', reviewers: ['codex'] }, instructions: 'Keep this instruction', providers: { agy: { model: 'removed-model' } } }; state.conversations = [original]; const limited = options(); limited.profiles.find(x => x.provider === 'claude').can_implement = false; const f = await fixture({ state, handler: name => name === 'harness_conversation_settings' ? { revision: 1, settings: structuredClone(original.settings), options: limited, validation_error: 'The saved builder is no longer allowed.' } : undefined }); try {
    await select(f, 'Old team');
    f.document.querySelector('#chat-settings-button').click();
    await until(() => !f.document.querySelector('#save-chat-settings').disabled);
    assert.match(f.document.querySelector('#chat-settings-error').textContent, /Saved settings need updating/);
    assert.equal(f.document.querySelector('#chat-implementer').value, '');
    assert.equal(f.document.querySelector('#chat-model-agy').value, 'removed-model');
    assert.match(f.document.querySelector('#chat-model-options').textContent, /saved model is unavailable/);
    f.document.querySelector('input[name="chat-routing-mode"][value="auto"]').checked = true;
    submit(f, 'chat-settings-form');
    assert.match(f.document.querySelector('#chat-settings-error').textContent, /choose an available model/);
    assert.equal(f.calls.some(item => item.name === 'harness_update_conversation_settings'), false);
    f.document.querySelector('#chat-reset-models').click();
    f.document.querySelector('input[name="chat-routing-mode"][value="auto"]').checked = true;
    submit(f, 'chat-settings-form');
    await until(() => f.calls.some(x => x.name === 'harness_update_conversation_settings'));
    const saved = f.calls.find(x => x.name === 'harness_update_conversation_settings').args.settings;
    assert.equal(saved.routing.mode, 'auto');
    assert.deepEqual(saved.providers, {});
    assert.equal(saved.instructions, 'Keep this instruction');
}
finally {
    f.close();
} });
test('a pending save for chat A cannot change draft B or close its newer settings dialog', async () => { const state = initial(); state.conversations = [chat('c1', 'p1', 'Chat A')]; let release; const f = await fixture({ state, handler: (name, args) => name === 'harness_update_conversation_settings' ? new Promise(resolve => { release = () => { state.conversations[0].settings = structuredClone(args.settings); resolve({ revision: 2, settings: args.settings, options: options() }); }; }) : undefined }); try {
    await select(f, 'Chat A');
    f.document.querySelector('#chat-settings-button').click();
    await until(() => !f.document.querySelector('#save-chat-settings').disabled);
    f.document.querySelector('#chat-instructions').value = 'Only for A';
    submit(f, 'chat-settings-form');
    await until(() => release);
    f.document.querySelector('[data-close="chat-settings-dialog"]').click();
    f.document.querySelector('#new-chat').click();
    type(f, 'message-input', 'Draft B');
    f.document.querySelector('#chat-settings-button').click();
    await until(() => !f.document.querySelector('#save-chat-settings').disabled);
    f.document.querySelector('#chat-instructions').value = 'Only for B';
    release();
    await until(() => state.conversations[0].settings.instructions === 'Only for A');
    await new Promise(r => setTimeout(r, 20));
    assert.equal(f.document.querySelector('#chat-settings-dialog').open, true);
    assert.equal(f.document.querySelector('#chat-instructions').value, 'Only for B');
    submit(f, 'chat-settings-form');
    await until(() => !f.document.querySelector('#chat-settings-dialog').open);
    const local = JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v1'));
    assert.equal(local.items[local.active].settings.instructions, 'Only for B');
    assert.equal(local.items.c1.settings.instructions, 'Only for A');
    assert.equal(f.calls.filter(x => x.name === 'harness_update_conversation_settings').length, 1);
}
finally {
    f.close();
} });
test('a draft with only saved model choices remains in the chat list', async () => { const f = await fixture(); try {
    f.document.querySelector('#chat-settings-button').click();
    await until(() => !f.document.querySelector('#save-chat-settings').disabled);
    f.document.querySelector('input[name="chat-routing-mode"][value="manual"]').checked = true;
    const builder = f.document.querySelector('#chat-implementer');
    builder.value = 'claude';
    builder.dispatchEvent(new f.window.Event('change'));
    f.document.querySelector('input[name="chat-reviewer"][value="codex"]').checked = true;
    submit(f, 'chat-settings-form');
    await until(() => !f.document.querySelector('#chat-settings-dialog').open);
    const saved = JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v1')).active;
    f.document.querySelector('#new-chat').click();
    assert.equal(f.document.querySelectorAll('.chat-item').length, 1);
    f.document.querySelector('.chat-item').click();
    await until(() => JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v1')).active === saved);
    assert.equal(f.document.querySelector('#routing-chip-label').textContent, 'Custom team');
}
finally {
    f.close();
} });
test('a snapshot started before chat creation cannot replace the newly created active chat', async () => { const state = initial(); let reads = 0, releaseSnapshot, releaseSend; const f = await fixture({ state, handler: (name, args) => { if (name === 'harness_open_workspace' && ++reads === 2) {
        const stale = structuredClone(state);
        return new Promise(resolve => { releaseSnapshot = () => resolve(stale); });
    } if (name === 'harness_send_message')
        return new Promise(resolve => { releaseSend = () => { const c = state.conversations.find(x => x.id === args.conversation_id); c.title = args.message; c.messages.push({ role: 'user', content: args.message, status: 'completed', created_at: '2026-12-04T10:01:00Z' }); resolve({ status: 'queued' }); }; }); } }); try {
    const event = new f.window.Event('pageshow');
    Object.defineProperty(event, 'persisted', { value: true });
    f.window.dispatchEvent(event);
    await until(() => releaseSnapshot);
    type(f, 'message-input', 'Keep this new chat active');
    attach(f);
    submit(f, 'message-form');
    await until(() => releaseSend);
    assert.equal(JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v1')).active, 'c1');
    releaseSnapshot();
    await new Promise(r => setTimeout(r, 20));
    assert.equal(JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v1')).active, 'c1');
    assert.equal(f.document.querySelector('#project-chip-label').textContent, 'Invest Tracker');
    releaseSend();
    await until(() => f.document.querySelector('#conversation-title').textContent === 'Keep this new chat active');
}
finally {
    f.close();
} });

test('exact model and reasoning choices persist per chat, including Google model variants', async () => {
    const state = initial();
    state.conversations = [chat('c1', 'p1', 'Model choices'), chat('c2', 'p2', 'Other chat')];
    const f = await fixture({ state });
    try {
        await select(f, 'Model choices');
        assert.equal(f.document.querySelector('#composer-provider').textContent, 'Gemini');
        assert.equal(f.document.querySelector('#composer-provider-detail').textContent, 'Gemini 4 Hydrogen High');
        assert.equal(f.document.querySelector('#conversation-subtitle').textContent, 'Invest Tracker · Gemini 4 Hydrogen High');
        f.document.querySelector('#chat-settings-button').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        choose(f, 'chat-model-codex', 'gpt-6.2-astra');
        choose(f, 'chat-effort-codex', 'ultra');
        choose(f, 'chat-model-claude', 'sonnet');
        choose(f, 'chat-effort-claude', 'low');
        choose(f, 'chat-model-agy', 'gemini-4-hydrogen-low');
        assert.equal(f.document.querySelector('#chat-effort-agy').value, '');
        assert.equal(f.document.querySelector('#chat-effort-agy').disabled, true);
        submit(f, 'chat-settings-form');
        await until(() => !f.document.querySelector('#chat-settings-dialog').open);
        assert.deepEqual(state.conversations[0].settings.providers, {
            codex: { model: 'gpt-6.2-astra', effort: 'ultra' },
            claude: { model: 'sonnet', effort: 'low' },
            agy: { model: 'gemini-4-hydrogen-low', effort: '' },
        });
        assert.equal(state.conversations[0].settings.routing.mode, 'auto');
        assert.equal(f.document.querySelector('#routing-chip-label').textContent, 'Custom models');
        assert.equal(f.document.querySelector('#composer-provider-detail').textContent, 'Gemini 4 Hydrogen Low');
        assert.equal(f.document.querySelector('#conversation-subtitle').textContent, 'Invest Tracker · Gemini 4 Hydrogen Low');
        assert.deepEqual(state.conversations[1].settings.providers, {});
        assert.equal(f.calls.some(item => item.name === 'harness_update_routing'), false);
        f.document.querySelector('#chat-settings-button').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        assert.equal(f.document.querySelector('#chat-model-codex').value, 'gpt-6.2-astra');
        assert.equal(f.document.querySelector('#chat-effort-codex').value, 'ultra');
        assert.equal(f.document.querySelector('#chat-model-agy').value, 'gemini-4-hydrogen-low');
        assert.equal(f.document.querySelector('#chat-effort-agy').value, '');
        assert.match(f.document.querySelector('#chat-effort-agy').textContent, /Use model variant/);
        choose(f, 'chat-model-codex', 'gpt-6.2-sol');
        assert.equal(f.document.querySelector('#chat-effort-codex').value, '');
        assert.equal([...f.document.querySelector('#chat-effort-codex').options].some(item => item.value === 'ultra'), false);
        submit(f, 'chat-settings-form');
        await until(() => !f.document.querySelector('#chat-settings-dialog').open);
        assert.deepEqual(state.conversations[0].settings.providers.codex, { model: 'gpt-6.2-sol' });
        await select(f, 'Other chat');
        assert.equal(f.document.querySelector('#composer-provider-detail').textContent, 'Gemini 4 Hydrogen High');
        assert.equal(f.document.querySelector('#conversation-subtitle').textContent, 'Trading Bot · Gemini 4 Hydrogen High');
    }
    finally { f.close(); }
});

test('unsupported saved reasoning remains visible and blocks save until corrected', async () => {
    const state = initial();
    const original = chat('c1', 'p1', 'Unsupported reasoning');
    original.settings.providers = { codex: { model: 'gpt-6.2-sol', effort: 'ultra' } };
    state.conversations = [original];
    const f = await fixture({ state });
    try {
        await select(f, 'Unsupported reasoning');
        f.document.querySelector('#chat-settings-button').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        assert.equal(f.document.querySelector('#chat-effort-codex').value, 'ultra');
        assert.match(f.document.querySelector('#chat-effort-codex').selectedOptions[0].textContent, /unavailable/);
        submit(f, 'chat-settings-form');
        assert.match(f.document.querySelector('#chat-settings-error').textContent, /supported reasoning level/);
        assert.equal(f.calls.some(item => item.name === 'harness_update_conversation_settings'), false);
        choose(f, 'chat-effort-codex', 'high');
        submit(f, 'chat-settings-form');
        await until(() => !f.document.querySelector('#chat-settings-dialog').open);
        assert.deepEqual(state.conversations[0].settings.providers.codex, { model: 'gpt-6.2-sol', effort: 'high' });
    }
    finally { f.close(); }
});

test('model refresh preserves unsaved instructions, team and model choices', async () => {
    let release;
    const refreshed = options();
    refreshed.profiles.find(item => item.provider === 'codex').model_options.push(option('codex-new', 'New client model'));
    const f = await fixture({ embedded: true, handler: name => name === 'harness_refresh_models' ? new Promise(resolve => { release = () => resolve({ options: refreshed }); }) : undefined });
    try {
        attach(f);
        f.document.querySelector('#chat-settings-button').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        f.document.querySelector('#chat-refresh-models').click();
        await until(() => release);
        assert.equal(f.window.testHostOptions.timeout, 90000);
        assert.equal(f.calls.find(item => item.name === 'harness_refresh_models').args.project_id, 'p1');
        type(f, 'chat-instructions', 'Keep my edits during discovery');
        choose(f, 'chat-model-codex', 'gpt-6.2-astra');
        choose(f, 'chat-effort-codex', 'ultra');
        const radio = f.document.querySelector('input[name="chat-routing-mode"][value="manual"]');
        radio.checked = true;
        radio.dispatchEvent(new f.window.Event('change'));
        choose(f, 'chat-implementer', 'claude');
        f.document.querySelector('input[name="chat-reviewer"][value="codex"]').checked = true;
        release();
        await until(() => !f.document.querySelector('#chat-refresh-models').disabled);
        assert.equal(f.document.querySelector('#chat-instructions').value, 'Keep my edits during discovery');
        assert.equal(f.document.querySelector('#chat-model-codex').value, 'gpt-6.2-astra');
        assert.equal(f.document.querySelector('#chat-effort-codex').value, 'ultra');
        assert.match(f.document.querySelector('#chat-model-codex').textContent, /New client model/);
        assert.equal(f.document.querySelector('#chat-implementer').value, 'claude');
        assert.equal(f.document.querySelector('input[name="chat-reviewer"][value="codex"]').checked, true);
        submit(f, 'chat-settings-form');
        await until(() => !f.document.querySelector('#chat-settings-dialog').open);
        const local = JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v1'));
        assert.equal(local.items[local.active].settings.instructions, 'Keep my edits during discovery');
        assert.equal(local.items[local.active].settings.providers.codex.effort, 'ultra');
    }
    finally { f.close(); }
});

test('a late model refresh cannot replace another chat settings dialog', async () => {
    let release;
    const refreshed = options();
    refreshed.profiles.find(item => item.provider === 'codex').model_options = [option('other-list', 'Other chat list')];
    const state = initial();
    state.conversations = [chat('c1', 'p1', 'Chat A')];
    const f = await fixture({ state, handler: name => name === 'harness_refresh_models' ? new Promise(resolve => { release = () => resolve({ options: refreshed }); }) : undefined });
    try {
        await select(f, 'Chat A');
        f.document.querySelector('#chat-settings-button').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        f.document.querySelector('#chat-refresh-models').click();
        await until(() => release);
        assert.deepEqual(f.calls.find(item => item.name === 'harness_refresh_models').args, { conversation_id: 'c1' });
        f.document.querySelector('[data-close="chat-settings-dialog"]').click();
        f.document.querySelector('#new-chat').click();
        f.document.querySelector('#chat-settings-button').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        type(f, 'chat-instructions', 'Only B');
        choose(f, 'chat-model-codex', 'gpt-6.2-astra');
        release();
        await new Promise(resolve => setTimeout(resolve, 20));
        assert.equal(f.document.querySelector('#chat-instructions').value, 'Only B');
        assert.equal(f.document.querySelector('#chat-model-codex').value, 'gpt-6.2-astra');
        assert.doesNotMatch(f.document.querySelector('#chat-model-codex').textContent, /Other chat list/);
        assert.equal(f.document.querySelector('#chat-model-status').textContent, '');
    }
    finally { f.close(); }
});

test('stale catalogues refresh on open; failure is actionable without replacing choices', async () => {
    const state = initial();
    state.conversation_options.profiles.forEach(profile => { profile.catalogue_status = 'stale'; });
    const f = await fixture({ state, handler: name => { if (name === 'harness_refresh_models') throw new Error('Codex is signed out. Sign in, then refresh models.'); } });
    try {
        f.document.querySelector('#chat-settings-button').click();
        await until(() => f.document.querySelector('#chat-model-status').textContent.includes('signed out'));
        assert.equal(f.document.querySelector('#chat-refresh-models').disabled, false);
        assert.equal(f.document.querySelector('#save-chat-settings').disabled, false);
        assert.equal(f.calls.filter(item => item.name === 'harness_refresh_models').length, 1);
        assert.equal(f.document.querySelector('#chat-model-codex').value, '');
        assert.match(f.document.querySelector('#chat-model-status').textContent, /current choices are kept/);
    }
    finally { f.close(); }
});

test('model headings distinguish availability and refresh replaces outdated validation warnings', async () => {
    const state = initial();
    state.conversations = [chat('c1', 'p1', 'Refresh model status')];
    const cached = options();
    const claude = cached.profiles.find(profile => profile.provider === 'claude');
    claude.catalogue_status = 'unavailable';
    claude.model_options = [{ ...claude.model_options[0], availability: 'configured' }];
    cached.profiles.find(profile => profile.provider === 'codex').catalogue_status = 'stale';
    const fresh = options();
    fresh.profiles.find(profile => profile.provider === 'claude').model_options = [option('opus', 'Opus 5.5'), { ...option('saved-only', 'Saved model'), availability: 'configured' }];
    let release, refreshes = 0;
    const f = await fixture({ state, handler: name => {
        if (name === 'harness_conversation_settings')
            return { revision: 1, settings: settings(), options: cached, validation_error: 'Earlier model check failed.' };
        if (name === 'harness_refresh_models') {
            if (++refreshes === 1)
                return new Promise(resolve => { release = () => resolve({ options: fresh, validation_error: 'Review your saved reasoning choice.' }); });
            return { options: fresh };
        }
    } });
    try {
        await select(f, 'Refresh model status');
        f.document.querySelector('#chat-settings-button').click();
        await until(() => release);
        const purpose = provider => f.document.querySelector(`.model-provider[data-provider="${provider}"] .model-provider-purpose`).textContent;
        assert.equal(purpose('claude'), 'Models unavailable');
        assert.equal(purpose('codex'), 'Refresh needed');
        assert.match(f.document.querySelector('#chat-settings-error').textContent, /Earlier model check failed/);
        release();
        await until(() => !f.document.querySelector('#chat-refresh-models').disabled);
        assert.equal(purpose('claude'), '1 model choice');
        assert.equal(purpose('codex'), '3 model choices');
        assert.match(f.document.querySelector('#chat-settings-error').textContent, /Review your saved reasoning choice/);
        assert.doesNotMatch(f.document.querySelector('#chat-settings-error').textContent, /Earlier model check/);
        f.document.querySelector('#chat-refresh-models').click();
        await until(() => !f.document.querySelector('#chat-refresh-models').disabled);
        assert.equal(f.document.querySelector('#chat-settings-error').textContent, '');
    }
    finally { f.close(); }
});

test('a projectless conversation can attach a project after its first message', async () => {
    const state = initial(); state.conversations = [chat('c1', null, 'Explore a tool')];
    const f = await fixture({ state });
    try {
        await select(f, 'Explore a tool');
        attach(f);
        await until(() => f.calls.some(item => item.name === 'harness_attach_conversation_project'));
        assert.equal(f.calls.find(item => item.name === 'harness_attach_conversation_project').args.project_id, 'p1');
        await until(() => f.document.querySelector('#project-chip-label').textContent === 'Invest Tracker');
        assert.equal(f.document.querySelector('#project-files-button').hidden, false);
    } finally { f.close(); }
});

test('one-message overrides survive a failed send and clear only after success', async () => {
    let fail = true;
    const f = await fixture({ handler: name => { if (name === 'harness_send_message' && fail) throw new Error('Try again'); } });
    try {
        type(f, 'message-input', 'Discuss this design');
        f.document.querySelector('#prompt-chip').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        choose(f, 'chat-planning', 'always'); choose(f, 'chat-planner', 'codex');
        choose(f, 'chat-review', 'required'); f.document.querySelector('#chat-independent-review').checked = true;
        choose(f, 'chat-model-claude', 'sonnet');
        submit(f, 'chat-settings-form');
        await until(() => !f.document.querySelector('#chat-settings-dialog').open);
        assert.equal(f.document.querySelector('#prompt-chip-label').textContent, 'Message override');
        submit(f, 'message-form');
        await until(() => f.document.querySelector('#banner').textContent.includes('Try again'));
        assert.equal(f.document.querySelector('#prompt-chip-label').textContent, 'Message override');
        fail = false; submit(f, 'message-form');
        await until(() => f.document.querySelector('#message-input').value === '');
        const sends = f.calls.filter(item => item.name === 'harness_send_message');
        assert.equal(sends[0].args.request_id, sends[1].args.request_id);
        assert.equal(sends[1].args.prompt_overrides.routing.planner, 'codex');
        assert.equal(sends[1].args.prompt_overrides.routing.independent_review, true);
        assert.equal(f.calls.find(item => item.name === 'harness_create_chat').args.settings.routing.planning, 'auto');
        assert.equal(f.calls.some(item => item.name === 'harness_update_conversation_settings'), false);
        assert.equal(f.document.querySelector('#prompt-chip-label').textContent, 'This message');
        type(f, 'message-input', 'Next question'); submit(f, 'message-form');
        await until(() => f.calls.filter(item => item.name === 'harness_send_message').length === 3);
        assert.equal('prompt_overrides' in f.calls.filter(item => item.name === 'harness_send_message')[2].args, false);
    } finally { f.close(); }
});

test('planning and review can be skipped without forcing a reviewer or a planner', async () => {
    const f = await fixture();
    try {
        f.document.querySelector('#chat-settings-button').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        const radio = f.document.querySelector('input[name="chat-routing-mode"][value="manual"]'); radio.checked = true; radio.dispatchEvent(new f.window.Event('change'));
        choose(f, 'chat-implementer', 'claude'); choose(f, 'chat-planning', 'never'); choose(f, 'chat-review', 'none');
        submit(f, 'chat-settings-form'); await until(() => !f.document.querySelector('#chat-settings-dialog').open);
        type(f, 'message-input', 'Fix the label'); submit(f, 'message-form');
        await until(() => f.calls.some(item => item.name === 'harness_create_chat'));
        const route = f.calls.find(item => item.name === 'harness_create_chat').args.settings.routing;
        assert.equal(route.planning, 'never'); assert.equal(route.planner, null); assert.equal(route.review, 'none'); assert.deepEqual(route.reviewers, []);
    } finally { f.close(); }
});

test('execution nodes have separate drafts and a pending send remains on its original node', async () => {
    const remote = initial(); remote.projects = []; remote.conversations = [];
    let release;
    const f = await fixture({ handler: (name, args, endpoint) => {
        if (name === 'nodes') return { nodes: [{ id: 'local', name: 'MacBook', local: true }, { id: 'server', name: 'Server', online: true }] };
        if (name === 'harness_open_workspace' && endpoint.includes('/nodes/server/')) return structuredClone(remote);
        if (name === 'harness_create_chat') return new Promise(resolve => { release = () => { const created = chat('c1', null, 'Local task'); f.state.conversations.push(created); resolve(structuredClone(created)); }; });
    } });
    try {
        type(f, 'message-input', 'Run on my Mac'); submit(f, 'message-form'); await until(() => release);
        choose(f, 'node-select', 'server'); await until(() => f.document.querySelector('#connection-status').textContent === 'Connected to Server');
        type(f, 'message-input', 'Server draft'); release();
        await until(() => f.calls.some(item => item.name === 'harness_send_message'));
        assert.equal(f.calls.find(item => item.name === 'harness_send_message').endpoint, '/api/tools/harness_send_message');
        assert.equal(f.document.querySelector('#message-input').value, 'Server draft');
        choose(f, 'node-select', 'local'); await until(() => f.document.querySelector('#connection-status').textContent === 'Connected to MacBook');
        type(f, 'message-input', 'Mac draft');
        choose(f, 'node-select', 'server'); await until(() => f.document.querySelector('#connection-status').textContent === 'Connected to Server');
        assert.equal(f.document.querySelector('#message-input').value, 'Server draft');
        const saved = JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v2:server'));
        assert.equal(saved.items[saved.active].message, 'Server draft');
        assert.ok(f.httpCalls.some(item => item.path === '/api/nodes/server/tools/harness_open_workspace'));
    } finally { f.close(); }
});

test('a pending native folder selection opens and attaches only on its original execution node', async () => {
    const remote = initial(); remote.projects = []; remote.conversations = [];
    let release;
    const f = await fixture({ setup: window => {
        window.relayDesktop = { pickFolder: () => new Promise(resolve => { release = () => resolve({ status: 'selected', path: '/Users/example/Git/local-only' }); }), notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {} };
    }, handler: (name, args, endpoint) => {
        if (name === 'nodes') return { nodes: [{ id: 'local', name: 'MacBook', local: true }, { id: 'server', name: 'Server' }] };
        if (name === 'harness_open_workspace' && endpoint.includes('/nodes/server/')) return structuredClone(remote);
        if (name === 'harness_open_project') {
            const project = { id: 'local-project', name: 'Local project', path: args.path, conversation_options: options() };
            f.state.projects.push(project);
            return project;
        }
    } });
    try {
        type(f, 'message-input', 'My Mac draft');
        f.document.querySelector('#project-chip').click(); f.document.querySelector('#open-folder').click();
        await until(() => release);
        choose(f, 'node-select', 'server');
        await until(() => f.document.querySelector('#connection-status').textContent === 'Connected to Server');
        type(f, 'message-input', 'My Server draft');
        release();
        await until(() => f.calls.some(item => item.name === 'harness_open_project'));
        await until(() => !f.document.querySelector('#open-folder').disabled);
        assert.equal(f.calls.find(item => item.name === 'harness_open_project').endpoint, '/api/tools/harness_open_project');
        assert.equal(f.document.querySelector('#message-input').value, 'My Server draft');
        assert.equal(f.document.querySelector('#project-chip-label').textContent, 'Add project');
        const remoteDrafts = JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v2:server'));
        assert.equal(Object.values(remoteDrafts.items).some(item => item.projectId === 'local-project'), false);
        choose(f, 'node-select', 'local');
        await until(() => f.document.querySelector('#connection-status').textContent === 'Connected to MacBook');
        assert.equal(f.document.querySelector('#message-input').value, 'My Mac draft');
        assert.equal(f.document.querySelector('#project-chip-label').textContent, 'Local project');
    } finally { f.close(); }
});

for (const operation of ['open', 'create']) test(`a pending project ${operation} keeps its conversation and leaves a newer node's dialog untouched`, async () => {
    const state = initial(); state.conversations = [chat('c1', null, 'Mac conversation')];
    const remote = initial(); remote.projects = []; remote.conversations = [chat('c1', null, 'Server conversation')];
    const tool = operation === 'open' ? 'harness_open_project' : 'harness_create_project';
    let release;
    const f = await fixture({ state, handler: (name, args, endpoint) => {
        if (name === 'nodes') return { nodes: [{ id: 'local', name: 'MacBook', local: true }, { id: 'server', name: 'Server' }] };
        if (name === tool) return new Promise(resolve => { release = () => {
            const project = { id: 'local-project', name: 'Local project', path: '/Users/example/Git/local-only', conversation_options: options() };
            state.projects.push(project); resolve(project);
        }; });
        if (endpoint.includes('/nodes/server/')) {
            if (name === 'harness_open_workspace') return structuredClone(remote);
            if (name === 'harness_conversation') return structuredClone(remote.conversations[0]);
            if (name === 'harness_attach_conversation_project') { remote.conversations[0].project_id = args.project_id; return structuredClone(remote.conversations[0]); }
        }
    } });
    const dialog = operation === 'open' ? 'path-dialog' : 'create-project-dialog';
    const form = operation === 'open' ? 'path-form' : 'create-project-form';
    const picker = operation === 'open' ? 'enter-project-path' : 'new-project';
    const input = operation === 'open' ? 'project-path' : 'create-project-name';
    try {
        await select(f, 'Mac conversation');
        f.document.querySelector('#project-chip').click(); f.document.getElementById(picker).click();
        f.document.getElementById(input).value = operation === 'open' ? '/Users/example/Git/local-only' : 'local-only';
        if (operation === 'create') f.document.querySelector('#create-project-parent').value = '/Users/example/Git';
        submit(f, form); await until(() => release);
        choose(f, 'node-select', 'server');
        await until(() => f.document.querySelector('#connection-status').textContent === 'Connected to Server');
        await select(f, 'Server conversation');
        type(f, 'message-input', 'Keep the Server draft');
        f.document.querySelector('#project-chip').click(); f.document.getElementById(picker).click();
        f.document.getElementById(input).value = 'Keep this new project input';
        release();
        await until(() => f.calls.some(item => item.name === 'harness_attach_conversation_project'));
        await until(() => !f.document.getElementById(form).querySelector('button[type="submit"]').disabled);
        assert.equal(f.calls.find(item => item.name === 'harness_attach_conversation_project').endpoint, '/api/tools/harness_attach_conversation_project');
        assert.equal(state.conversations[0].project_id, 'local-project');
        assert.equal(remote.conversations[0].project_id, null);
        assert.equal(f.document.querySelector('#message-input').value, 'Keep the Server draft');
        assert.equal(f.document.querySelector('#project-chip-label').textContent, 'Add project');
        assert.equal(f.document.getElementById(dialog).open, true);
        assert.equal(f.document.getElementById(input).value, 'Keep this new project input');
    } finally { f.close(); }
});

test('raw worker discussion stays collapsed and changed files render as text', async () => {
    const state = initial(); state.conversations = [chat('c1', 'p1', 'Worker discussion')];
    const raw = 'Do not paraphrase this.\n<script>window.injected = true</script>';
    state.tasks = [{ id: 't1', conversation_id: 'c1', project_id: 'p1', status: 'discussing', goal: 'Discuss the implementation', units: [], discussion: [{ id: 1, provider: 'codex', role: 'planner', direction: 'output', content: raw, model: 'gpt-6.2-astra' }] }];
    const f = await fixture({ state, handler: name => name === 'harness_task_diff' ? { files: [{ path: 'src/main.ts', status: 'M' }], diff: '@@ -1 +1 @@\n-old\n+new', truncated: false } : undefined });
    try {
        await select(f, 'Worker discussion');
        await until(() => f.document.querySelector('.work-controls'));
        [...f.document.querySelectorAll('.work-controls button')].find(item => item.textContent === 'Details').click();
        await until(() => f.document.querySelector('.worker-message-content'));
        assert.equal(f.document.querySelector('.worker-thread').open, false);
        assert.equal(f.document.querySelector('.worker-message-content').textContent, raw);
        assert.equal(f.window.injected, undefined);
        assert.equal(f.document.querySelector('.changed-file').textContent, 'M  src/main.ts');
        assert.match(f.document.querySelector('.diff-added').textContent, /new/);
    } finally { f.close(); }
});

test('attachments preview, remove and send canonical uploaded references', async () => {
    let uploads = 0;
    const f = await fixture({ handler: (name, args) => name === 'attachments' ? { id: `file${++uploads}`, name: args.name, content_type: args.content_type, size: 5, url: `/api/attachments/file${uploads}/content` } : undefined });
    const upload = () => { const input = f.document.querySelector('#attachment-input'); Object.defineProperty(input, 'files', { configurable: true, value: [new f.window.File(['hello'], 'notes.txt', { type: 'text/plain' })] }); input.dispatchEvent(new f.window.Event('change')); };
    try {
        upload(); await until(() => f.document.querySelector('.attachment-card'));
        assert.match(f.document.querySelector('.attachment-card').textContent, /notes.txt/);
        f.document.querySelector('.attachment-card button').click();
        assert.equal(f.document.querySelector('#attachment-previews').hidden, true);
        upload(); await until(() => f.document.querySelector('.attachment-card'));
        type(f, 'message-input', 'Read these notes'); submit(f, 'message-form');
        await until(() => f.calls.some(item => item.name === 'harness_send_message'));
        const sent = f.calls.find(item => item.name === 'harness_send_message').args.attachments;
        assert.equal(sent.length, 1); assert.equal(sent[0].id, 'file2'); assert.equal(sent[0].name, 'notes.txt');
        await until(() => f.document.querySelector('#attachment-previews').hidden);
    } finally { f.close(); }
});

test('attachment-only user messages show files without pending reply placeholders', async () => {
    const state = initial(); const conversation = chat('c1', 'p1', 'Attached files');
    state.conversations = [conversation];
    const attachment = { id: 'notes', name: 'notes.txt', content_type: 'text/plain', size: 5, url: '/api/attachments/notes/content' };
    conversation.messages = [
        ...['queued', 'processing', 'completed'].map(status => ({ role: 'user', content: '', status, attachments: [attachment] })),
        { role: 'assistant', content: '', status: 'queued' },
        { role: 'assistant', content: '', status: 'processing' },
    ];
    const f = await fixture({ state });
    try {
        await select(f, 'Attached files');
        await until(() => f.document.querySelectorAll('.message.user').length === 3);
        const messages = [...f.document.querySelectorAll('.message.user')];
        assert.equal(messages.length, 3);
        for (const message of messages) {
            assert.match(message.querySelector('.attachment-card').textContent, /notes.txt/);
            assert.equal(message.querySelector('.message-content'), null);
            assert.doesNotMatch(message.textContent, /Waiting…|Thinking…/);
        }
        assert.deepEqual([...f.document.querySelectorAll('.message.assistant .message-content')].map(body => body.textContent.trim()), ['Waiting…', 'Thinking…']);
    } finally { f.close(); }
});

test('file browser lists the selected project and escapes file contents', async () => {
    const state = initial(); state.conversations = [chat('c1', 'p1', 'Browse files')];
    const f = await fixture({ state, handler: name => name === 'harness_project_files' ? { path: '', entries: [{ name: 'main.ts', path: 'main.ts', kind: 'file', size: 20 }] } : name === 'harness_project_file' ? { path: 'main.ts', content: '<script>bad()</script>', truncated: false } : undefined });
    try {
        await select(f, 'Browse files'); f.document.querySelector('#project-files-button').click();
        await until(() => f.document.querySelector('.file-entry')); f.document.querySelector('.file-entry').click();
        await until(() => f.document.querySelector('.file-content'));
        assert.equal(f.document.querySelector('.file-content').textContent, '<script>bad()</script>');
        assert.equal(f.document.querySelector('.file-content script'), null);
        assert.equal(f.calls.find(item => item.name === 'harness_project_file').args.project_id, 'p1');
    } finally { f.close(); }
});

test('mobile pairing reads fragment codes and submits a device name without an owner token', async () => {
    const f = await fixture({ authenticated: false, url: 'https://relay.example/#pair=ABCD-EFGH-IJKL-MNOP' });
    try {
        assert.equal(f.document.querySelector('#pair-code').value, 'ABCD-EFGH-IJKL-MNOP');
        type(f, 'device-name', 'My phone'); submit(f, 'pair-form');
        await until(() => f.document.querySelector('#workspace').hidden === false);
        const request = f.httpCalls.find(item => item.path === '/api/pair');
        assert.deepEqual(JSON.parse(request.init.body), { code: 'ABCD-EFGH-IJKL-MNOP', name: 'My phone' });
        assert.equal(request.init.headers.Authorization, undefined);
        assert.equal(f.window.location.hash, '');
    } finally { f.close(); }
});

test('phone connection chooses the always-available candidate independently of the active chat and creates a host-specific QR link', async () => {
    const hosts = [{ id: 'local', name: 'MacBook', platform: 'darwin', public_url: 'https://mac.example', local: true },
        { id: 'server', name: 'Server', platform: 'linux', online: true, public_url: 'https://server.example' }];
    const f = await fixture({ handler: (name, args, endpoint) => {
        if (name === 'nodes') return { nodes: hosts };
        if (name === 'client') return { authenticated: true, mode: 'local' };
        if (name === 'pairing') {
            const peer = endpoint.includes('/nodes/server/');
            const code = peer ? 'ABCD-EFAB-CDEF-ABCD' : 'ABCD-0123-4567-89AB';
            return { code, url: `${peer ? 'https://server.example' : 'https://mac.example'}/#pair=${code}`, expires_at: Date.now() / 1000 + 600 };
        }
    } });
    try {
        assert.equal(f.document.querySelector('#node-select').value, 'local');
        assert.equal(f.document.querySelector('#connect-phone').hidden, false);
        f.document.querySelector('#connect-phone').click();
        await until(() => !f.document.querySelector('#pairing-result').hidden);
        assert.equal(f.document.querySelector('#pair-host').value, 'server');
        assert.ok(f.httpCalls.some(item => item.path === '/api/nodes/server/devices/pairing'));
        assert.equal(f.document.querySelector('#pairing-url').value, 'https://server.example/#pair=ABCD-EFAB-CDEF-ABCD');
        assert.equal(f.document.querySelector('#pairing-address').textContent, 'https://server.example');
        const serverQr = f.document.querySelector('#pairing-qr').src;
        assert.match(serverQr, /^data:image\/gif;base64,/);
        assert.equal(f.document.querySelector('#node-select').value, 'local');
        choose(f, 'pair-host', 'local');
        await until(() => !f.document.querySelector('#pairing-result').hidden);
        assert.ok(f.httpCalls.some(item => item.path === '/api/devices/pairing'));
        assert.equal(f.document.querySelector('#pairing-url').value, 'https://mac.example/#pair=ABCD-0123-4567-89AB');
        assert.notEqual(f.document.querySelector('#pairing-qr').src, serverQr);
        assert.equal(f.document.querySelector('#pairing-address').textContent, 'https://mac.example');
        assert.equal(f.document.querySelector('#node-select').value, 'local');
        f.document.querySelector('#pairing-dialog').dispatchEvent(new f.window.Event('close'));
        assert.equal(f.document.querySelector('#pairing-result').hidden, true);
        assert.equal(f.document.querySelector('#pairing-url').value, '');
    } finally { f.close(); }
});

test('pairing rejects a QR link from the wrong host and allows a new code', async () => {
    let bad = true;
    const f = await fixture({ handler: name => {
        if (name === 'nodes') return { nodes: [{ id: 'local', local: true, name: 'Mac', public_url: 'https://mac.example' }] };
        if (name === 'pairing') return { code: 'ABCD-0123-4567-89AB', url: `https://${bad ? 'server' : 'mac'}.example/#pair=ABCD-0123-4567-89AB`, expires_at: Date.now()/1000 + 600 };
    } });
    try {
        f.document.querySelector('#connect-phone').click();
        await until(() => f.document.querySelector('#pairing-error').textContent.includes('invalid pairing link'));
        assert.equal(f.document.querySelector('#pairing-result').hidden, true);
        assert.equal(f.document.querySelector('#pairing-qr').getAttribute('src'), null);
        bad = false;
        f.document.querySelector('#pair-refresh').click();
        await until(() => !f.document.querySelector('#pairing-result').hidden);
        assert.equal(f.document.querySelector('#pairing-url').value, 'https://mac.example/#pair=ABCD-0123-4567-89AB');
    } finally { f.close(); }
});

test('pairing rejects a response that has expired while it was being issued', async () => {
    const f = await fixture({ handler: name => {
        if (name === 'pairing') return { code: 'ABCD-0123-4567-89AB', url: 'https://relay.example/#pair=ABCD-0123-4567-89AB', expires_at: Date.now()/1000 - 1 };
    } });
    try {
        f.document.querySelector('#connect-phone').click();
        await until(() => f.document.querySelector('#pairing-error').textContent.includes('expired'));
        assert.equal(f.document.querySelector('#pairing-result').hidden, true);
    } finally { f.close(); }
});

test('a stale response cannot replace the QR for the newly selected host', async () => {
    let release;
    const f = await fixture({ handler: (name, args, endpoint) => {
        if (name === 'nodes') return { nodes: [{ id: 'local', local: true, name: 'Mac', public_url: 'https://mac.example' }, { id: 'server', name: 'Server', platform: 'linux', public_url: 'https://server.example' }] };
        if (name === 'pairing' && endpoint.includes('/nodes/server/')) return new Promise(resolve => { release = resolve; });
        if (name === 'pairing') return { code: 'ABCD-0123-4567-89AB', url: 'https://mac.example/#pair=ABCD-0123-4567-89AB', expires_at: Date.now()/1000 + 600 };
    } });
    try {
        f.document.querySelector('#connect-phone').click();
        await until(() => release);
        choose(f, 'pair-host', 'local');
        await until(() => !f.document.querySelector('#pairing-result').hidden);
        release({ code: 'ABCD-EFAB-CDEF-ABCD', url: 'https://server.example/#pair=ABCD-EFAB-CDEF-ABCD', expires_at: Date.now()/1000 + 600 });
        await new Promise(resolve => setTimeout(resolve, 20));
        assert.equal(f.document.querySelector('#pairing-address').textContent, 'https://mac.example');
    } finally { f.close(); }
});

test('pairing reports a browser that did not retain the device session', async () => {
    const f = await fixture({ authenticated: false, url: 'https://relay.example/#pair=ABCD-0123-4567-89AB', handler: name => {
        if (name === 'client') throw new Error('Unlock this workspace to continue.');
    } });
    try {
        submit(f, 'pair-form');
        await until(() => f.document.querySelector('#pair-error').textContent.includes('browser could not open the session'));
        assert.equal(f.document.querySelector('#workspace').hidden, true);
        assert.equal(f.document.querySelector('#local-unlock').hidden, true);
    } finally { f.close(); }
});

test('pairing targets the selected node from settings while push subscriptions target the entry origin', async () => {
    const subscription = { toJSON: () => ({ endpoint: 'https://push.example/device', keys: { auth: 'auth', p256dh: 'key' } }) };
    const registration = { pushManager: { getSubscription: async () => null, subscribe: async () => subscription } };
    const f = await fixture({ setup: window => {
        window.PushManager = class {};
        window.Notification = { requestPermission: async () => 'granted' };
        Object.defineProperty(window.navigator, 'serviceWorker', { value: { register: async () => registration, ready: Promise.resolve(registration) } });
    }, handler: name => {
        if (name === 'nodes') return { nodes: [{ id: 'local', name: 'MacBook', local: true }, { id: 'server', name: 'Server' }] };
        if (name === 'client') return { authenticated: true, mode: 'local', push_public_key: 'BAAA', public_url: 'https://relay.example' };
        if (name === 'pairing') return { code: 'ABCD-0123-4567-89AB', url: 'https://server.example/#pair=ABCD-0123-4567-89AB', expires_at: Date.now()/1000 + 600 };
    } });
    try {
        choose(f, 'node-select', 'server'); await until(() => f.document.querySelector('#connection-status').textContent === 'Connected to Server');
        f.document.querySelector('#app-settings-button').click();
        await until(() => f.document.querySelector('#settings-node-url').textContent === 'https://relay.example');
        f.document.querySelector('#pair-device').click(); await until(() => !f.document.querySelector('#pairing-result').hidden);
        assert.ok(f.httpCalls.some(item => item.path === '/api/nodes/server/devices/pairing'));
        assert.equal(f.document.querySelector('#pairing-url').value, 'https://server.example/#pair=ABCD-0123-4567-89AB');
        assert.equal(f.document.querySelector('#pairing-expiry').textContent.includes('1970'), false);
        f.document.querySelector('#pairing-dialog').close();
        f.document.querySelector('#app-settings-button').click();
        await until(() => !f.document.querySelector('#enable-notifications').disabled);
        f.document.querySelector('#enable-notifications').click();
        await until(() => f.httpCalls.some(item => item.path === '/api/push/subscription'));
        assert.equal(f.httpCalls.some(item => item.path.includes('/nodes/server/push')), false);
    } finally { f.close(); }
});

test('a paired browser cannot expose another host owner controls', async () => {
    const f = await fixture({ handler: (name, args, endpoint) => {
        if (name === 'nodes') return { nodes: [{ id: 'local', local: true, name: 'Server' }, { id: 'mac', name: 'MacBook' }] };
        if (name === 'client') return { authenticated: true, mode: endpoint.includes('/nodes/') ? 'local' : 'device' };
        if (name === 'devices') return { devices: [{ id: 'other', name: 'Other phone' }] };
    } });
    try {
        assert.equal(f.document.querySelector('#connect-phone').hidden, true);
        choose(f, 'node-select', 'mac'); await until(() => f.document.querySelector('#connection-status').textContent === 'Connected to MacBook');
        f.document.querySelector('#app-settings-button').click();
        await until(() => f.document.querySelector('#devices-list').textContent.includes('Other phone'));
        assert.equal(f.document.querySelector('#pair-device').disabled, true);
        assert.equal(f.document.querySelector('#devices-list button'), null);
    } finally { f.close(); }
});

test('live tool approvals show the exact action and approve only the current request', async () => {
    const state = initial(); state.conversations = [chat('c1', 'p1', 'Approve command')];
    state.tasks = [{ id: 't1', conversation_id: 'c1', project_id: 'p1', status: 'waiting_for_approval', goal: 'Run project checks', units: [], pending_action: { kind: 'tool_approval', id: 'a1', live: true, provider: 'claude', tool_name: 'Bash', input: { command: 'npm test' }, reason: 'Allow this check' } }];
    const f = await fixture({ state, handler: (name, args) => { if (name === 'harness_resolve_approval') { assert.equal(args.approval_id, 'a1'); state.tasks[0].pending_action = null; state.tasks[0].status = 'implementing'; return { resolved: true }; } } });
    try {
        await select(f, 'Approve command'); await until(() => f.document.querySelector('.approval-request'));
        assert.match(f.document.querySelector('.approval-request pre').textContent, /npm test/);
        assert.equal([...f.document.querySelectorAll('.work-controls button')].some(item => item.textContent === 'Resume'), false);
        [...f.document.querySelectorAll('.approval-request button')].find(item => item.textContent === 'Allow once').click();
        await until(() => f.calls.some(item => item.name === 'harness_resolve_approval'));
        const sent = f.calls.find(item => item.name === 'harness_resolve_approval');
        assert.deepEqual(sent.args, { approval_id: 'a1', decision: 'allow' });
        assert.equal(f.calls.some(item => item.name === 'harness_resume_task'), false);
    } finally { f.close(); }
});

for (const separateError of [false, true]) test(`permission blockers show one actionable summary and preserve ${separateError ? 'distinct' : 'duplicate'} evidence in Details`, async () => {
    const state = initial(); state.conversations = [chat('c1', 'p1', 'Blocked attachment')];
    const reason = 'Required tool access was denied: read_file: ' + JSON.stringify({ type: 'TOOL_ERROR', message: 'User denied read_file(/private/attachments/source.txt). ' + 'Native diagnostic context. '.repeat(60) }) + '\nHeadless hint: --dangerously-skip-permissions';
    const error = separateError ? 'The coordinator stopped after its file access was denied.' : reason;
    state.tasks = [{ id: 't1', conversation_id: 'c1', status: 'waiting_for_approval', goal: 'Read the attached files', units: [], error, pending_action: { kind: 'permission', provider: 'agy', role: 'coordinator', reason } }];
    const f = await fixture({ state });
    try {
        await select(f, 'Blocked attachment'); await until(() => f.document.querySelector('.work-controls'));
        const card = f.document.querySelector('.work-card');
        const summaries = card.querySelectorAll('.work-current, .work-problem');
        assert.equal(summaries.length, 1);
        assert.equal(summaries[0].textContent, 'Gemini needs permission to continue. Review Details, resolve the required access in the provider client, then resume.');
        assert.doesNotMatch(card.textContent, /TOOL_ERROR|Native diagnostic|private\/attachments|dangerously-skip-permissions/);
        assert.equal(card.querySelector('.approval-request'), null);
        assert.equal(f.calls.some(item => item.name === 'harness_resume_task' || item.name === 'harness_resolve_approval'), false);
        [...card.querySelectorAll('.work-controls button')].find(item => item.textContent === 'Details').click();
        await until(() => f.document.querySelector('.work-details .receipt pre'));
        const evidence = [...f.document.querySelectorAll('.work-details .receipt pre')].map(item => item.textContent);
        assert.deepEqual(evidence, separateError ? [error, reason] : [reason]);
        assert.equal(f.document.querySelector('.work-details .receipt').open, false);
    } finally { f.close(); }
});

test('stale approvals cannot authorise future actions', async () => {
    const state = initial(); state.conversations = [chat('c1', 'p1', 'Expired approval')];
    state.tasks = [{ id: 't1', conversation_id: 'c1', status: 'waiting_for_approval', goal: 'Continue the task', units: [], pending_action: { kind: 'tool_approval', id: 'old', live: false, provider: 'claude', tool_name: 'Bash', input: { command: 'old command' } } }];
    const f = await fixture({ state });
    try {
        await select(f, 'Expired approval'); await until(() => f.document.querySelector('.work-controls'));
        assert.equal(f.document.querySelector('.approval-request'), null);
        assert.ok([...f.document.querySelectorAll('.work-controls button')].some(item => item.textContent === 'Resume'));
    } finally { f.close(); }
});

test('one-message Auto explicitly clears a session model pin without changing the chat', async () => {
    const state = initial(), original = chat('c1', 'p1', 'Session model');
    original.settings.providers = { claude: { model: 'opus', effort: 'high' }, codex: { model: 'gpt-6.2-astra', effort: 'ultra' } };
    state.conversations = [original];
    const f = await fixture({ state });
    try {
        await select(f, 'Session model'); f.document.querySelector('#prompt-chip').click();
        await until(() => !f.document.querySelector('#save-chat-settings').disabled);
        choose(f, 'chat-model-claude', ''); submit(f, 'chat-settings-form');
        await until(() => !f.document.querySelector('#chat-settings-dialog').open);
        type(f, 'message-input', 'Use Auto for Claude this time'); submit(f, 'message-form');
        await until(() => f.calls.some(item => item.name === 'harness_send_message'));
        const overrides = f.calls.find(item => item.name === 'harness_send_message').args.prompt_overrides;
        assert.equal(overrides.providers.claude, null);
        assert.deepEqual(overrides.providers.codex, { model: 'gpt-6.2-astra', effort: 'ultra' });
        assert.deepEqual(state.conversations[0].settings.providers.claude, { model: 'opus', effort: 'high' });
    } finally { f.close(); }
});

test('failed server push registration never appears as enabled notifications', async () => {
    const subscription = { toJSON: () => ({ endpoint: 'https://push.example/device', keys: { auth: 'auth', p256dh: 'key' } }) };
    const registration = { pushManager: { getSubscription: async () => null, subscribe: async () => subscription } };
    const f = await fixture({ setup: window => {
        window.PushManager = class {}; window.Notification = { requestPermission: async () => 'granted' };
        Object.defineProperty(window.navigator, 'serviceWorker', { value: { register: async () => registration, ready: Promise.resolve(registration) } });
    }, handler: name => {
        if (name === 'client') return { authenticated: true, mode: 'local', push_public_key: 'BAAA' };
        if (name === 'subscription') throw new Error('Subscription was not saved');
    } });
    try {
        f.document.querySelector('#app-settings-button').click();
        await until(() => !f.document.querySelector('#enable-notifications').disabled);
        f.document.querySelector('#enable-notifications').click();
        await until(() => f.document.querySelector('#notification-status').textContent.includes('not saved'));
        f.document.querySelector('[data-close="app-settings-dialog"]').click();
        f.document.querySelector('#app-settings-button').click();
        assert.equal(f.document.querySelector('#enable-notifications').hidden, false);
        assert.equal(f.document.querySelector('#disable-notifications').hidden, true);
        assert.doesNotMatch(f.document.querySelector('#notification-status').textContent, /can reach this device/);
    } finally { f.close(); }
});

test('native notifications monitor other execution nodes while this chat stays selected', async () => {
    const alerts = [];
    let remoteReads = 0;
    const remote = initial(); remote.tasks = [{ id: 'remote-task', conversation_id: 'remote-chat', status: 'implementing', goal: 'Build on Server' }];
    const f = await fixture({ setup: window => {
        window.relayDesktop = { notify: message => alerts.push(message), setBadge() {}, requestNotifications: async () => ({ authorized: true }), openExternal() {} };
        const schedule = window.setTimeout.bind(window);
        window.setTimeout = (fn, delay, ...args) => schedule(fn, delay === 5000 ? 10 : delay, ...args);
    }, handler: (name, args, endpoint) => {
        if (name === 'nodes') return { nodes: [{ id: 'local', name: 'MacBook', local: true }, { id: 'server', name: 'Server' }] };
        if (name === 'harness_open_workspace' && endpoint.includes('/nodes/server/')) {
            const result = structuredClone(remote);
            if (++remoteReads > 1) result.tasks[0].status = 'ready';
            return result;
        }
    } });
    try {
        await until(() => alerts.some(item => item.nodeId === 'server'));
        assert.equal(f.document.querySelector('#node-select').value, 'local');
        const alert = alerts.find(item => item.nodeId === 'server');
        assert.equal(alert.conversationId, 'remote-chat');
        assert.equal(alert.title, 'Relay work completed');
        assert.ok(f.httpCalls.filter(item => item.path === '/api/nodes/server/tools/harness_open_workspace').length >= 2);
    } finally { f.close(); }
});

function voiceBridge(window, commands) {
    window.relayDesktop = {
        voice: async options => { commands.push(structuredClone(options)); return { ok: true }; },
        notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {}
    };
}
function voiceEvent(f, id, type, extra = {}) {
    f.window.dispatchEvent(new f.window.CustomEvent('relay-voice', { detail: { id, type, ...extra } }));
}
test('native dictation preserves the draft, waits for review, and rejects late events after changing chat', async () => {
    const state = initial(), commands = [];
    state.conversations = [chat('c1', 'p1', 'Voice draft'), chat('c2', 'p2', 'Other chat')];
    const f = await fixture({ state, setup: window => voiceBridge(window, commands) });
    try {
        await select(f, 'Voice draft');
        type(f, 'message-input', 'Please check the existing draft.');
        const input = f.document.querySelector('#message-input');
        input.setSelectionRange(input.value.length, input.value.length);
        const mic = f.document.querySelector('#voice-mic');
        assert.equal(mic.hidden, false);
        mic.click();
        const first = commands.find(item => item.command === 'startDictation');
        assert.ok(first);
        assert.equal(input.readOnly, true);
        assert.equal(f.document.querySelector('#send-message').disabled, true);
        voiceEvent(f, first.id, 'dictation-ready');
        voiceEvent(f, first.id, 'dictation-result', { text: 'Also inspect the' });
        voiceEvent(f, first.id, 'dictation-result', { text: 'Also inspect the tests.' });
        assert.equal(input.value, 'Please check the existing draft. Also inspect the tests.');
        submit(f, 'message-form');
        assert.equal(f.calls.some(item => item.name === 'harness_send_message'), false);
        mic.click();
        assert.ok(commands.some(item => item.command === 'stopDictation' && item.id === first.id));
        voiceEvent(f, first.id, 'dictation-ended');
        assert.equal(input.readOnly, false);
        assert.equal(f.document.querySelector('#send-message').disabled, false);
        input.setSelectionRange(input.value.length, input.value.length);
        mic.click();
        const second = commands.filter(item => item.command === 'startDictation').at(-1);
        voiceEvent(f, second.id, 'dictation-result', { text: 'Keep this.' });
        await select(f, 'Other chat');
        assert.ok(commands.some(item => item.command === 'cancelDictation' && item.id === second.id));
        voiceEvent(f, second.id, 'dictation-result', { text: 'Do not insert this.' });
        assert.equal(input.value, '');
        await select(f, 'Voice draft');
        assert.equal(input.value, 'Please check the existing draft. Also inspect the tests. Keep this.');
        assert.equal(input.readOnly, false);
    } finally { f.close(); }
});

test('native read-aloud uses visible reply prose, skips code and can be stopped', async () => {
    const state = initial(), commands = [];
    const c = chat('c1', 'p1', 'Reply with code');
    const content = '# Résumé\n\n**Check** the [result](https://example.com).\n\n' + '~~~python\nsecret_fixture = 123\n~~~\n\nThen proceed.';
    c.messages = [{ id: 1, role: 'assistant', content, status: 'completed', created_at: '2026-12-04T10:01:00Z' }];
    state.conversations = [c];
    const f = await fixture({ state, setup: window => voiceBridge(window, commands) });
    try {
        await select(f, 'Reply with code');
        await until(() => f.document.querySelector('.voice-read'));
        const button = f.document.querySelector('.voice-read');
        button.click();
        const spoken = commands.find(item => item.command === 'speak');
        assert.equal(spoken.text, 'Résumé Check the result. Code block omitted. Then proceed.');
        assert.equal(button.getAttribute('aria-pressed'), 'true');
        assert.equal(c.messages[0].content, content);
        button.click();
        assert.ok(commands.some(item => item.command === 'stopSpeech' && item.id === spoken.id));
        assert.equal(button.getAttribute('aria-pressed'), 'false');
        button.click();
        const next = commands.filter(item => item.command === 'speak').at(-1);
        voiceEvent(f, spoken.id, 'speech-ended');
        assert.equal(button.getAttribute('aria-pressed'), 'true');
        voiceEvent(f, next.id, 'speech-ended');
        assert.equal(button.getAttribute('aria-pressed'), 'false');
    } finally { f.close(); }
});

test('automatic read-aloud speaks only a new completed assistant reply, not historical messages or chat navigation', async () => {
    const state = initial(), commands = [];
    const c = chat('c1', 'p1', 'Active conversation'), other = chat('c2', 'p2', 'Other conversation');
    c.messages = [{ id: 1, role: 'assistant', content: 'Old reply.', status: 'completed', created_at: '2026-12-04T10:01:00Z' }];
    other.messages = [{ id: 5, role: 'assistant', content: 'Another old reply.', status: 'completed', created_at: '2026-12-04T10:01:00Z' }];
    state.conversations = [c, other];
    const f = await fixture({ state, setup: window => voiceBridge(window, commands), handler: (name, args) => {
        if (name === 'harness_send_message') {
            c.messages.push({ id: 2, role: 'user', content: args.message, status: 'completed', created_at: '2026-12-04T10:02:00Z' });
            c.messages.push({ id: 3, role: 'assistant', content: 'A new reply.', status: 'completed', created_at: '2026-12-04T10:03:00Z' });
            return { status: 'queued' };
        }
    } });
    try {
        await select(f, 'Active conversation');
        await until(() => f.document.querySelector('.voice-read'));
        f.document.querySelector('#voice-auto').click();
        const enabled = commands.find(item => item.command === 'speak');
        assert.equal(enabled.text, 'Spoken replies enabled.');
        voiceEvent(f, enabled.id, 'speech-ended');
        type(f, 'message-input', 'Please reply.');
        submit(f, 'message-form');
        await until(() => commands.some(item => item.command === 'speak' && item.text === 'A new reply.'));
        const spoken = commands.filter(item => item.command === 'speak').at(-1);
        voiceEvent(f, spoken.id, 'speech-ended');
        await select(f, 'Other conversation');
        await until(() => f.document.querySelector('.message-content')?.textContent.includes('Another old reply.'));
        await select(f, 'Active conversation');
        await until(() => f.document.querySelectorAll('.message-content').length === 3);
        assert.deepEqual(commands.filter(item => item.command === 'speak').map(item => item.text), ['Spoken replies enabled.', 'A new reply.']);
        f.document.querySelector('#voice-auto').click();
        assert.equal(JSON.parse(f.window.localStorage.getItem('relay-voice-settings')).autoRead, false);
    } finally { f.close(); }
});

test('browser voice recognition uses the selected language and keeps a reviewable transcription', async () => {
    let recognizer;
    const f = await fixture({ url: 'https://relay.example/', setup: window => {
        window.webkitSpeechRecognition = class {
            constructor() { recognizer = this; }
            start() { this.onstart?.(); }
            stop() { this.onend?.(); }
            abort() { this.aborted = true; }
        };
    } });
    try {
        choose(f, 'voice-language', 'pt-BR');
        f.document.querySelector('#voice-mic').click();
        assert.equal(recognizer.lang, 'pt-BR');
        assert.equal(recognizer.interimResults, true);
        recognizer.onresult({ results: [[{ transcript: 'Olá' }], [{ transcript: ' mundo.' }]] });
        assert.equal(f.document.querySelector('#message-input').value, 'Olá mundo.');
        f.document.querySelector('#voice-mic').click();
        assert.equal(f.document.querySelector('#message-input').readOnly, false);
        assert.equal(f.calls.some(item => item.name === 'harness_send_message'), false);
        f.document.querySelector('#voice-mic').click();
        recognizer.onerror({ error: 'not-allowed' });
        assert.equal(recognizer.aborted, true);
        assert.equal(f.document.querySelector('#message-input').readOnly, false);
        assert.match(f.document.querySelector('#voice-status').textContent, /denied/);
        assert.equal(f.document.querySelector('#message-input').value, 'Olá mundo.');
    } finally { f.close(); }
});

test('browser read-aloud chooses a local voice and plays long text in bounded chunks', async () => {
    const state = initial(), utterances = [];
    const c = chat('c1', 'p1', 'Long reply');
    c.messages = [{ id: 1, role: 'assistant', content: 'A complete sentence for reading aloud. '.repeat(30), status: 'completed', created_at: '2026-12-04T10:01:00Z' }];
    state.conversations = [c];
    const f = await fixture({ state, setup: window => {
        window.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
        window.speechSynthesis = {
            getVoices: () => [{ lang: 'en-GB', localService: false, default: true }, { lang: 'en-GB', localService: true, name: 'Local' }],
            speak: utterance => { utterances.push(utterance); },
            cancel() {}
        };
    } });
    try {
        choose(f, 'voice-language', 'en-GB');
        await select(f, 'Long reply');
        await until(() => f.document.querySelector('.voice-read'));
        f.document.querySelector('.voice-read').click();
        let count = 0;
        while (count < utterances.length && count < 30) {
            assert.ok(utterances[count].text.length <= 200);
            assert.equal(utterances[count].voice.name, 'Local');
            utterances[count++].onend();
        }
        assert.ok(count > 1);
        assert.equal(utterances.map(item => item.text).join(' '), c.messages[0].content.trim());
        assert.equal(f.document.querySelector('.voice-read').getAttribute('aria-pressed'), 'false');
    } finally { f.close(); }
});

test('unavailable browser speech and embedded hosts do not advertise unsupported controls', async () => {
    const f = await fixture();
    try {
        assert.equal(f.document.querySelector('#voice-auto').hidden, true);
        assert.equal(f.document.querySelector('#voice-mic').hidden, true);
    } finally { f.close(); }
    const embedded = await fixture({ embedded: true, setup: window => voiceBridge(window, []) });
    try {
        assert.equal(embedded.document.querySelector('#voice-auto').hidden, true);
        assert.equal(embedded.document.querySelector('#voice-mic').hidden, true);
    } finally { embedded.close(); }
});

test('native dictation retains every preceding sentence across repeated recogniser snapshot resets', async () => {
    const commands = [];
    const f = await fixture({ setup: window => voiceBridge(window, commands) });
    try {
        type(f, 'message-input', 'Original draft. ');
        const input = f.document.querySelector('#message-input');
        input.setSelectionRange(input.value.length, input.value.length);
        const mic = f.document.querySelector('#voice-mic');
        mic.click();
        const id = commands.find(item => item.command === 'startDictation').id;
        voiceEvent(f, id, 'dictation-result', { text: 'First requirement is to keep every word in this long explanation, including what was said before a pause.' });
        voiceEvent(f, id, 'dictation-result', { text: 'Next' });
        assert.match(input.value, /First requirement is to keep every word/);
        voiceEvent(f, id, 'dictation-result', { text: 'Next we must test the results before deploying.' });
        voiceEvent(f, id, 'dictation-result', { text: 'Finally' });
        voiceEvent(f, id, 'dictation-result', { text: 'Finally retain the earlier requirements.' });
        voiceEvent(f, id, 'dictation-result', { text: '' });
        const expected = 'Original draft. First requirement is to keep every word in this long explanation, including what was said before a pause. Next we must test the results before deploying. Finally retain the earlier requirements.';
        assert.equal(input.value, expected);
        mic.click();
        voiceEvent(f, id, 'dictation-ended');
        assert.equal(input.value, expected);
        assert.equal(input.selectionStart, expected.length);
        assert.equal(f.document.querySelector('#send-message').disabled, false);
        const persisted = JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v1'));
        assert.equal(persisted.items[persisted.active].message, expected);
        mic.click();
        const next = commands.filter(item => item.command === 'startDictation').at(-1).id;
        voiceEvent(f, next, 'dictation-result', { text: 'One more requirement.' });
        voiceEvent(f, next, 'dictation-ended');
        assert.equal(input.value, expected + ' One more requirement.');
        assert.equal(f.calls.some(item => item.name === 'harness_send_message'), false);
    } finally { f.close(); }
});

test('browser recogniser snapshots cannot erase an earlier utterance after a pause', async () => {
    let recognition;
    const f = await fixture({ url: 'https://relay.example/', setup: window => {
        window.webkitSpeechRecognition = class {
            constructor() { recognition = this; }
            start() { this.onstart?.(); }
            stop() { this.onend?.(); }
            abort() {}
        };
    } });
    try {
        f.document.querySelector('#voice-mic').click();
        recognition.onresult({ results: [[{ transcript: 'Keep this entire initial sentence.' }]] });
        recognition.onresult({ results: [[{ transcript: 'Then' }]] });
        recognition.onresult({ results: [[{ transcript: 'Then check the new implementation.' }]] });
        recognition.onresult({ results: [[{ transcript: 'Finish with a regression test.' }]] });
        recognition.onend();
        assert.equal(f.document.querySelector('#message-input').value, 'Keep this entire initial sentence. Then check the new implementation. Finish with a regression test.');
    } finally { f.close(); }
});

test('permission-blocked conversations show the actual denied actions and retry the saved message', async () => {
    const state = initial(), c = chat('c1', 'p1', 'Permission blocked');
    c.status = 'blocked';
    c.messages = [
        { id: 21, role: 'user', content: 'Inspect the project.', status: 'blocked', created_at: '2026-12-04T10:01:00Z' },
        { id: 22, role: 'system', content: 'Gemini: permission denied. Your original message is saved.', status: 'blocked', created_at: '2026-12-04T10:02:00Z',
          pending_action: { kind: 'permission', provider: 'agy', message_id: 21, denied_tools: ['run_command: git status; denied by policy', 'read_file: /fixture/.git/logs/HEAD <script>not executable</script>'], resolution: 'Review the exact permission in the native client.' } },
    ];
    state.conversations = [c];
    const f = await fixture({ state, handler: (name, args) => {
        if (name === 'harness_retry_message') {
            assert.deepEqual(args, { conversation_id: 'c1', message_id: 21 });
            c.status = 'processing'; c.messages[0].status = 'processing';
            return { status: 'queued' };
        }
    } });
    try {
        await select(f, 'Permission blocked');
        await until(() => f.document.querySelector('.conversation-blocker'));
        const block = f.document.querySelector('.conversation-blocker');
        assert.match(block.textContent, /git status; denied by policy/);
        assert.match(block.textContent, /read_file: \/fixture\/\.git\/logs\/HEAD/);
        assert.equal(block.querySelector('script'), null);
        const retry = block.querySelector('button');
        assert.equal(retry.textContent, 'Retry saved message');
        retry.click();
        await until(() => f.calls.some(item => item.name === 'harness_retry_message'));
        await until(() => !f.document.querySelector('.conversation-blocker button'));
        assert.equal(f.calls.some(item => item.name === 'harness_send_message'), false);
    } finally { f.close(); }
});


test('project groups organise chats, keep drafts and allow full-history search results to jump to earlier messages', async () => {
    const state = initial(), first = chat('c1', 'p1', 'Data ingestion'), second = chat('c2', 'p2', 'Risk analysis');
    const general = chat('c3', null, 'General question');
    first.messages = [
        { id: 11, role: 'user', content: 'Old discussion about [literal] search.', status: 'completed', created_at: '2026-12-04T10:01:00Z' },
        { id: 12, role: 'assistant', content: 'Earlier result: [literal].', status: 'completed', created_at: '2026-12-04T10:02:00Z' },
        { id: 13, role: 'assistant', content: 'Newest reply is unrelated.', status: 'completed', created_at: '2026-12-04T10:03:00Z' },
    ];
    first.latest_message = first.messages.at(-1);
    state.conversations = [first, second, general];
    const f = await fixture({ state, handler: (name, args) => {
        if (name === 'harness_search_conversations') return { results: args.query === '[literal]' ? [{ conversation_id: 'c1', message_id: 12, match_count: 2, snippet: 'Earlier result: [literal].' }] : [] };
    } });
    try {
        const headers = () => [...f.document.querySelectorAll('.chat-group-toggle')];
        assert.deepEqual(headers().map(x => x.querySelector('.chat-group-name').textContent), ['Invest Tracker', 'Trading Bot', 'General']);
        headers()[0].click();
        assert.equal(headers()[0].getAttribute('aria-expanded'), 'false');
        assert.equal(headers()[0].nextElementSibling.hidden, true);
        type(f, 'chat-search', '[literal]');
        await until(() => f.document.querySelector('.chat-match')?.textContent.includes('[literal]'));
        assert.equal(f.document.querySelectorAll('.chat-item').length, 1);
        assert.equal(f.document.querySelector('.chat-group-toggle').getAttribute('aria-expanded'), 'true');
        await select(f, 'Data ingestion');
        await until(() => f.document.querySelector('.search-current')?.dataset.messageId === '12');
        assert.equal(f.document.querySelectorAll('.message-content mark').length, 2);
        assert.match(f.document.querySelector('#chat-search-navigation').textContent, /2 of 2/);
        [...f.document.querySelectorAll('#chat-search-navigation button')].find(x => x.textContent === 'Previous').click();
        assert.equal(f.document.querySelector('.search-current').dataset.messageId, '11');
        type(f, 'chat-search', '');
        assert.equal(headers()[0].getAttribute('aria-expanded'), 'false');
        assert.equal(f.document.querySelectorAll('.message-content mark').length, 0);
    } finally { f.close(); }
});

test('message actions quote selected text into the saved draft and use the native clipboard without sending', async () => {
    const state = initial(), c = chat('c1', 'p1', 'Message actions');
    c.messages = [{ id: 11, role: 'assistant', content: 'Keep **this phrase** in the response.\n\nSecond paragraph.', status: 'completed', created_at: '2026-12-04T10:01:00Z' }];
    state.conversations = [c];
    const copied = [];
    const f = await fixture({ state, setup: window => {
        window.relayDesktop = { copyText: async text => { copied.push(text); return { ok: true }; }, notify() {}, setBadge() {}, requestNotifications() {}, openExternal() {} };
    } });
    try {
        await select(f, 'Message actions');
        await until(() => f.document.querySelector('.message-actions'));
        type(f, 'message-input', 'My existing draft');
        const body = f.document.querySelector('.message-content');
        const strong = body.querySelector('strong');
        const range = f.document.createRange();
        range.selectNodeContents(strong);
        f.document.getSelection().removeAllRanges();
        f.document.getSelection().addRange(range);
        const context = new f.window.MouseEvent('contextmenu', { bubbles: true, cancelable: true, clientX: 45, clientY: 45 });
        assert.equal(strong.dispatchEvent(context), false);
        assert.equal(context.defaultPrevented, true);
        const menu = f.document.querySelector('.message-context-menu');
        [...menu.querySelectorAll('button')].find(x => x.textContent === 'Copy selection').click();
        await until(() => copied.length === 1 && !f.document.querySelector('.message-context-menu'));
        assert.deepEqual(copied, ['this phrase']);
        f.document.getSelection().addRange(range);
        strong.dispatchEvent(new f.window.MouseEvent('contextmenu', { bubbles: true, cancelable: true }));
        [...f.document.querySelectorAll('.message-context-menu button')].find(x => x.textContent === 'Quote selection').click();
        const value = 'My existing draft\n\n> Gemini\n> this phrase\n\n';
        assert.equal(f.document.querySelector('#message-input').value, value);
        const persisted = JSON.parse(f.window.localStorage.getItem('relay-chat-drafts-v1'));
        assert.equal(persisted.items[persisted.active].message, value);
        assert.equal(f.calls.some(item => item.name === 'harness_send_message'), false);
        f.document.querySelector('[aria-label="Copy message"]').click();
        await until(() => copied.length === 2);
        assert.equal(copied[1], c.messages[0].content);
    } finally { f.close(); }
});

test('reply activity displays actual model and native progress without replacing a selected message', async () => {
    const state = initial(), c = chat('c1', 'p1', 'Live activity');
    c.status = 'processing';
    c.messages = [
        { id: 11, role: 'assistant', content: 'Earlier text to select.', status: 'completed', created_at: '2026-12-04T10:01:00Z' },
        { id: 12, role: 'user', content: 'Inspect the repository.', status: 'processing', created_at: '2026-12-04T10:02:00Z' },
    ];
    state.conversations = [c];
    state.active_activity = [{ id: 'call', conversation_id: 'c1', task_id: null, provider: 'agy', role: 'coordinator', model: 'gemini-test', effort: 'high', started_at: new Date().toISOString(), last_update_at: new Date().toISOString(), label: 'Reading project files', updates: 3, recent: [{label:'Native session connected',count:1},{label:'Reading project files',count:2}] }];
    let changed = false;
    const f = await fixture({ state, handler: name => {
        if (name === 'harness_events' && changed) return {events:[{id:1,type:'provider.progress'}],next_cursor:1};
    } });
    try {
        await select(f, 'Live activity');
        await until(() => f.document.querySelector('.reply-live-activity'));
        const activity = f.document.querySelector('.reply-live-activity');
        assert.match(activity.textContent, /gemini-test/);
        assert.match(activity.textContent, /Reading project files/);
        assert.match(activity.textContent, /3 client updates/);
        assert.match(activity.textContent, /Last update/);
        assert.equal(activity.querySelector('.activity-glyph').classList.contains('running'), true);
        const original = f.document.querySelector('[data-message-id="11"] .message-content');
        const range = f.document.createRange();
        range.selectNodeContents(original);
        f.document.getSelection().addRange(range);
        const selectedText = f.document.getSelection().toString();
        assert.equal(selectedText.trim(), "Earlier text to select.");
        state.active_activity[0].label = 'Running a command';
        state.active_activity[0].updates = 4;
        c.messages.push({id:13,role:'assistant',content:'A new update.',status:'processing',created_at:'2026-12-04T10:03:00Z'});
        changed = true;
        await new Promise(resolve => setTimeout(resolve, 1650));
        await until(() => f.document.querySelector('.reply-live-activity')?.textContent.includes('Running a command'));
        assert.equal(f.document.querySelector('[data-message-id="11"] .message-content'), original);
        assert.equal(f.document.getSelection().toString(), selectedText);
        f.document.getSelection().removeAllRanges();
        f.document.dispatchEvent(new f.window.Event('selectionchange'));
        await until(() => f.document.querySelector('[data-message-id="13"]'));
    } finally { f.close(); }
});

test('work card identifies distinct planner and reviewer models on one provider', async () => {
    const state = initial();
    state.conversations = [chat('c1', 'p1', 'Role-specific work')];
    state.tasks = [{ id: 't1', conversation_id: 'c1', project_id: 'p1', goal: 'Implement schema', status: 'ready', units: [{ title: 'Schema', status: 'completed', planner: 'codex', implementer: 'claude', reviewers: ['codex'], provider_profiles: { claude: { label: 'Sonnet', effort: 'high' }, codex: { label: 'Sol', effort: 'high' } }, role_profiles: { 'planner:codex': { label: 'Astra', effort: 'high' } } }] }];
    const f = await fixture({ state });
    try {
        await select(f, 'Role-specific work');
        await until(() => f.document.querySelector('.work-card'));
        assert.match(f.document.querySelector('.work-card').textContent, /Codex · Astra · high plans · Claude · Sonnet · high builds · Codex · Sol · high reviews/);
    } finally { f.close(); }
});

test('Android app leaves notifications to its native listener', async () => {
    let registrations = 0;
    const f = await fixture({setup: window => {
        Object.defineProperty(window.navigator, 'userAgent', {value: 'Android RelayAndroid/1.0'});
        Object.defineProperty(window.navigator, 'serviceWorker', {value: {register: async () => { registrations++; }}});
    }, handler: name => name === 'client' ? {authenticated: true, mode: 'device', push_public_key: 'BAAA'} : undefined});
    try {
        f.document.querySelector('#app-settings-button').click();
        await until(() => f.document.querySelector('#app-settings-dialog').open);
        assert.equal(registrations, 0);
        assert.equal(f.document.querySelector('#notification-settings').hidden, true);
    } finally { f.close(); }
});

test('active work dock stays visible above composer and opens the tabbed task inspector', async () => {
    const state = {
        projects: [{ id: 'p1', name: 'Trading Bot', path: '/repo/trading' }],
        conversations: [{ id: 'c1', project_id: 'p1', title: 'Live work chat', provider: 'agy', updated_at: '2026-12-24T20:00:00Z', messages: [{ id: 1, role: 'user', content: 'Build it', status: 'completed', created_at: '2026-12-24T20:00:00Z' }] }],
        tasks: [{ id: 't1', conversation_id: 'c1', project_id: 'p1', goal: 'Stabilise core crate', status: 'implementing', unit_index: 0, progress: { total_units: 4, completed_units: 0, current_unit_index: 0, current_title: 'Core crate fixes' }, units: [{ title: 'Core crate fixes', status: 'implementing', implementer: 'claude' }] }],
        active_activity: [{ id: 'a1', task_id: 't1', conversation_id: 'c1', provider: 'claude', role: 'implementer', model: 'sonnet', label: 'Running cargo test', updates: 5, started_at: '2026-12-24T20:01:00Z', last_update_at: '2026-12-24T20:02:00Z' }],
    };
    const f = await fixture({ state });
    try {
        await select(f, 'Live work chat');
        await until(() => !f.document.querySelector('#active-work-dock').hidden);
        const dock = f.document.querySelector('#active-work-dock');
        assert.match(dock.textContent, /Core crate fixes/);
        assert.match(dock.textContent, /Unit 1\/4/);
        assert.match(dock.textContent, /Running cargo test/);
        dock.querySelector('button.dock-btn').click();
        await until(() => !f.document.querySelector('#task-inspector').hidden);
        assert.match(f.document.querySelector('#inspector-title').textContent, /Core crate fixes/);
        assert.match(f.document.querySelector('.inspector-goal-text').textContent, /Stabilise core crate/);
    } finally { f.close(); }
});

test('blocked latest user message shows a Retry button that calls harness_retry_message', async () => {
    let retried = null;
    const state = {
        projects: [{ id: 'p1', name: 'Trading Bot', path: '/repo/trading' }],
        conversations: [{
            id: 'c1', project_id: 'p1', title: 'Retry chat', provider: 'agy', status: 'blocked', updated_at: '2026-12-27T14:43:00Z',
            messages: [
                { id: 10, role: 'user', content: 'I do not know why it stopped', status: 'blocked', created_at: '2026-12-27T14:43:00Z' },
                { id: 11, role: 'system', content: 'Gemini could not access its saved login.', status: 'blocked', created_at: '2026-12-27T14:44:00Z' },
            ],
        }],
    };
    const f = await fixture({
        state,
        handler: (name, args) => {
            if (name === 'harness_retry_message') { retried = args; return { ...args, status: 'queued' }; }
        },
    });
    try {
        await select(f, 'Retry chat');
        await until(() => f.document.querySelector('.message-retry-btn'));
        f.document.querySelector('.message-retry-btn').click();
        await until(() => retried);
        assert.deepEqual(retried, { conversation_id: 'c1', message_id: 10 });
    } finally { f.close(); }
});
