/*
 * Run: node phase1.test.js
 *
 * Phase 1 checks over real HTTP with the real session middleware:
 *   - leads: single + bulk stage change, delete, validation, tenant isolation, honest failures
 *   - campaigns / content assets / scheduled posts: create, read, edit, delete, persistence, isolation
 *
 * Uses synthetic data in throw-away workspaces. Nothing is published or sent: no channel, AI or
 * publishing code is loaded. Storage is the file fallback unless TEST_MONGODB_URI is set, in which
 * case a throw-away database on that server is used and dropped afterwards.
 */
const assert = require('assert');
const fs = require('fs');
const http = require('http');
const path = require('path');
const express = require('express');
const cookieParser = require('cookie-parser');
const jwt = require('jsonwebtoken');
const mongoose = require('mongoose');

const appAuth = require('./appAuth');
const leadsCrm = require('./leadsCrm');
const records = require('./workspaceRecords');

const SECRET = 'phase1-test-secret';
const RUN = `${Date.now()}`;
const WS_A = `p1-a-${RUN}`;
const WS_B = `p1-b-${RUN}`;
const DATA = path.join(__dirname, 'data');
const TOUCHED = ['leads-crm.json', 'workspace-records.json'];
const backups = new Map();
for (const f of TOUCHED) {
  const p = path.join(DATA, f);
  backups.set(f, fs.existsSync(p) ? fs.readFileSync(p) : null);
}
const restoreFiles = () => {
  for (const [f, buf] of backups) {
    const p = path.join(DATA, f);
    if (buf === null) fs.rmSync(p, { force: true });
    else fs.writeFileSync(p, buf);
  }
};

const cookieFor = (workspaceId, role = 'member') =>
  `${appAuth.COOKIE_NAME}=${jwt.sign({ typ: 'app', sub: `user-${workspaceId}`, email: `${workspaceId}@example.test`, role, wid: workspaceId }, SECRET, { expiresIn: '1h' })}`;

let failures = 0;
async function test(name, fn) {
  try {
    await fn();
    console.log(`  ok   ${name}`);
  } catch (err) {
    failures += 1;
    console.error(`  FAIL ${name}\n       ${String(err.stack || err).split('\n').slice(0, 4).join('\n       ')}`);
  }
}

(async () => {
  const mongoUri = process.env.TEST_MONGODB_URI;
  let dbName;
  if (mongoUri) {
    dbName = `nexora_phase1_test_${RUN}`;
    await mongoose.connect(mongoUri, { dbName });
  }
  console.log(`phase 1 (${mongoUri ? 'MongoDB' : 'file store'})`);

  const app = express();
  app.use(cookieParser());
  app.use(express.json({ limit: '2mb' }));
  const requireApp = appAuth.requireAppAuth(SECRET);
  leadsCrm.mountRoutes(app, { requireAuth: requireApp });
  records.mountRoutes(app, { requireAuth: requireApp });
  const server = await new Promise((resolve) => {
    const s = http.createServer(app).listen(0, '127.0.0.1', () => resolve(s));
  });
  const base = `http://127.0.0.1:${server.address().port}`;

  async function call(method, url, { as, body } = {}) {
    const res = await fetch(base + url, {
      method,
      headers: { 'Content-Type': 'application/json', ...(as ? { Cookie: cookieFor(as) } : {}) },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
    const json = await res.json().catch(() => ({}));
    return { status: res.status, json };
  }
  const A = (m, u, b) => call(m, u, { as: WS_A, body: b });
  const B = (m, u, b) => call(m, u, { as: WS_B, body: b });
  const mkLead = (as, name) => call('POST', '/api/leads', { as, body: { channel: 'manual', author: name, customerComment: `synthetic ${name}`, initialMessage: `hello from ${name}` } });

  try {
    // ---------------------------------------------------------------- auth
    await test('every endpoint rejects anonymous callers', async () => {
      for (const [m, u] of [
        ['GET', '/api/leads'], ['PATCH', '/api/leads/x'], ['DELETE', '/api/leads/x'], ['POST', '/api/leads/bulk'],
        ['GET', '/api/campaigns'], ['POST', '/api/campaigns'], ['PUT', '/api/campaigns/x'], ['DELETE', '/api/campaigns/x'],
        ['GET', '/api/content/assets'], ['POST', '/api/content/assets'], ['DELETE', '/api/content/assets/x'],
        ['GET', '/api/content/scheduled-posts'], ['POST', '/api/content/scheduled-posts'], ['DELETE', '/api/content/scheduled-posts/x'],
      ]) {
        assert.strictEqual((await call(m, u)).status, 401, `${m} ${u}`);
      }
    });

    // --------------------------------------------------------------- leads
    let leadA1, leadA2, leadA3, leadB1;
    await test('leads can be created per workspace', async () => {
      leadA1 = (await mkLead(WS_A, 'Alice')).json.data;
      leadA2 = (await mkLead(WS_A, 'Anna')).json.data;
      leadA3 = (await mkLead(WS_A, 'Amy')).json.data;
      leadB1 = (await mkLead(WS_B, 'Bob')).json.data;
      assert.ok(leadA1.id && leadB1.id);
    });

    await test('single stage update persists and survives a re-read', async () => {
      const r = await A('PATCH', `/api/leads/${leadA1.id}`, { status: 'qualified' });
      assert.strictEqual(r.status, 200);
      assert.strictEqual(r.json.data.status, 'qualified');
      const again = await A('GET', `/api/leads/${leadA1.id}`);
      assert.strictEqual(again.json.data.lead.status, 'qualified');
    });

    await test('stage update rejects invalid values instead of storing them', async () => {
      for (const body of [{ status: 'bogus' }, { status: 'Qualified' }, { temperature: 'lava' }, { score: 500 }, {}, { workspaceId: WS_B }]) {
        const r = await A('PATCH', `/api/leads/${leadA1.id}`, body);
        assert.strictEqual(r.status, 400, JSON.stringify(body));
        assert.strictEqual(r.json.success, false);
      }
      assert.strictEqual((await A('GET', `/api/leads/${leadA1.id}`)).json.data.lead.status, 'qualified');
    });

    await test('updating a lead that does not exist is a 404, not a success', async () => {
      assert.strictEqual((await A('PATCH', '/api/leads/lead-nope', { status: 'new' })).status, 404);
    });

    await test("another workspace cannot read, change or delete a lead", async () => {
      assert.strictEqual((await B('GET', `/api/leads/${leadA2.id}`)).status, 404);
      assert.strictEqual((await B('PATCH', `/api/leads/${leadA2.id}`, { status: 'closed' })).status, 404);
      assert.strictEqual((await B('DELETE', `/api/leads/${leadA2.id}`)).status, 404);
      const still = (await A('GET', `/api/leads/${leadA2.id}`)).json.data.lead;
      assert.strictEqual(still.status, 'new');
    });

    await test('bulk stage update changes only this workspace and reports the rest as not found', async () => {
      const r = await A('POST', '/api/leads/bulk', { action: 'update', ids: [leadA2.id, leadA3.id, leadB1.id, 'lead-ghost'], patch: { status: 'contacted' } });
      assert.strictEqual(r.status, 200);
      assert.deepStrictEqual([...r.json.data.updated].sort(), [leadA2.id, leadA3.id].sort());
      assert.deepStrictEqual([...r.json.data.notFound].sort(), [leadB1.id, 'lead-ghost'].sort());
      assert.strictEqual((await A('GET', `/api/leads/${leadA3.id}`)).json.data.lead.status, 'contacted');
      assert.strictEqual((await B('GET', `/api/leads/${leadB1.id}`)).json.data.lead.status, 'new', "other workspace's lead untouched");
    });

    await test('bulk actions fail loudly when nothing matched or input is bad', async () => {
      assert.strictEqual((await A('POST', '/api/leads/bulk', { action: 'update', ids: [leadB1.id], patch: { status: 'closed' } })).status, 404);
      assert.strictEqual((await A('POST', '/api/leads/bulk', { action: 'delete', ids: [leadB1.id] })).status, 404);
      assert.strictEqual((await A('POST', '/api/leads/bulk', { action: 'update', ids: [], patch: { status: 'new' } })).status, 400);
      assert.strictEqual((await A('POST', '/api/leads/bulk', { action: 'update', ids: [leadA1.id], patch: { status: 'nope' } })).status, 400);
      assert.strictEqual((await A('POST', '/api/leads/bulk', { action: 'explode', ids: [leadA1.id] })).status, 400);
      assert.strictEqual((await A('POST', '/api/leads/bulk', { action: 'delete', ids: Array.from({ length: 201 }, (_, i) => `x${i}`) })).status, 400);
      assert.strictEqual((await B('GET', `/api/leads/${leadB1.id}`)).status, 200, 'cross-tenant attempts left the lead alone');
    });

    await test('single delete removes the lead and its messages, and it stays gone', async () => {
      assert.strictEqual((await A('GET', `/api/leads/${leadA1.id}/messages`)).json.data.length, 1);
      const r = await A('DELETE', `/api/leads/${leadA1.id}`);
      assert.strictEqual(r.status, 200);
      assert.strictEqual((await A('GET', `/api/leads/${leadA1.id}`)).status, 404);
      assert.strictEqual((await A('DELETE', `/api/leads/${leadA1.id}`)).status, 404, 'second delete is not a fake success');
      assert.ok(!(await A('GET', '/api/leads')).json.data.leads.some((l) => l.id === leadA1.id));
      assert.deepStrictEqual(await leadsCrm.getMessages(leadA1.id), []);
    });

    await test('bulk delete removes only own leads', async () => {
      const r = await A('POST', '/api/leads/bulk', { action: 'delete', ids: [leadA2.id, leadA3.id, leadB1.id] });
      assert.strictEqual(r.status, 200);
      assert.deepStrictEqual([...r.json.data.deleted].sort(), [leadA2.id, leadA3.id].sort());
      assert.deepStrictEqual(r.json.data.notFound, [leadB1.id]);
      assert.strictEqual((await A('GET', '/api/leads')).json.data.leads.length, 0);
      const bList = (await B('GET', '/api/leads')).json.data.leads;
      assert.ok(bList.some((l) => l.id === leadB1.id), "workspace B's lead survived");
    });

    // ----------------------------------------------------------- campaigns
    const campaign = (over = {}) => ({
      name: 'Synthetic launch', objective: 'Test objective', channel: 'LinkedIn', status: 'Draft', impressions: '0', leads: 0,
      conversion: '0%', budget: '$100', startDate: '2026-01-01', endDate: '2026-02-01', progress: 0, owner: 'Tester',
      blueprint: { campaignName: 'Synthetic launch', note: 'blueprint payload' }, ...over,
    });

    let campA;
    await test('campaign create returns a server-assigned id and persists', async () => {
      const r = await A('POST', '/api/campaigns', campaign({ id: 'client-chosen', workspaceId: WS_B }));
      assert.strictEqual(r.status, 201);
      campA = r.json.data;
      assert.notStrictEqual(campA.id, 'client-chosen');
      assert.ok(campA.id.startsWith('campaign-'));
      const list = (await A('GET', '/api/campaigns')).json.data;
      assert.strictEqual(list.length, 1);
      assert.strictEqual(list[0].blueprint.note, 'blueprint payload');
      assert.strictEqual((await B('GET', '/api/campaigns')).json.data.length, 0, 'client-supplied workspaceId ignored');
    });

    await test('campaign edit persists (status, progress, name)', async () => {
      const r = await A('PUT', `/api/campaigns/${campA.id}`, { ...campA, status: 'Active', progress: 25, name: 'Renamed launch' });
      assert.strictEqual(r.status, 200);
      const got = (await A('GET', '/api/campaigns')).json.data[0];
      assert.deepStrictEqual([got.status, got.progress, got.name], ['Active', 25, 'Renamed launch']);
      assert.strictEqual(got.id, campA.id);
    });

    await test('campaign validation rejects bad input without changing stored data', async () => {
      for (const body of [{ name: '' }, { status: 'Exploded' }, { progress: 101 }, { blueprint: 'nope' }]) {
        assert.strictEqual((await A('PUT', `/api/campaigns/${campA.id}`, body)).status, 400, JSON.stringify(body));
      }
      assert.strictEqual((await A('POST', '/api/campaigns', { objective: 'no name' })).status, 400);
      assert.strictEqual((await A('GET', '/api/campaigns')).json.data[0].name, 'Renamed launch');
    });

    await test('campaigns are isolated between workspaces', async () => {
      assert.strictEqual((await B('GET', '/api/campaigns')).json.data.length, 0);
      assert.strictEqual((await B('PUT', `/api/campaigns/${campA.id}`, campaign({ name: 'hacked' }))).status, 404);
      assert.strictEqual((await B('DELETE', `/api/campaigns/${campA.id}`)).status, 404);
      const campB = (await B('POST', '/api/campaigns', campaign({ name: 'B only' }))).json.data;
      assert.deepStrictEqual((await A('GET', '/api/campaigns')).json.data.map((c) => c.name), ['Renamed launch']);
      assert.deepStrictEqual((await B('GET', '/api/campaigns')).json.data.map((c) => c.name), ['B only']);
      await B('DELETE', `/api/campaigns/${campB.id}`);
    });

    await test('campaign delete is real and not repeatable', async () => {
      assert.strictEqual((await A('DELETE', `/api/campaigns/${campA.id}`)).status, 200);
      assert.strictEqual((await A('GET', '/api/campaigns')).json.data.length, 0);
      assert.strictEqual((await A('DELETE', `/api/campaigns/${campA.id}`)).status, 404);
    });

    await test('campaigns survive a "refresh" (new request, same session) and a new login', async () => {
      const made = (await A('POST', '/api/campaigns', campaign({ name: 'Persist me' }))).json.data;
      // a brand-new session token for the same workspace = logout + login
      const res = await fetch(`${base}/api/campaigns`, { headers: { Cookie: cookieFor(WS_A) } });
      const names = (await res.json()).data.map((c) => c.name);
      assert.ok(names.includes('Persist me'));
      await A('DELETE', `/api/campaigns/${made.id}`);
    });

    // ------------------------------------------------------------- content
    let assetA, postA;
    await test('content asset create / list / edit / delete', async () => {
      const r = await A('POST', '/api/content/assets', { title: 'Synthetic post', type: 'Social Post', platform: 'LinkedIn', preview: 'preview...', tags: ['a', 'b'], createdAt: 'Just now' });
      assert.strictEqual(r.status, 201);
      assetA = r.json.data;
      assert.notStrictEqual(assetA.createdAt, 'Just now', 'server owns timestamps');
      assert.ok(!Number.isNaN(Date.parse(assetA.createdAt)));
      assert.strictEqual((await A('GET', '/api/content/assets')).json.data.length, 1);
      assert.strictEqual((await A('PUT', `/api/content/assets/${assetA.id}`, { title: 'Edited title' })).json.data.title, 'Edited title');
      assert.strictEqual((await A('GET', '/api/content/assets')).json.data[0].title, 'Edited title');
      assert.strictEqual((await A('GET', '/api/content/assets')).json.data[0].type, 'Social Post', 'partial edit keeps other fields');
    });

    await test('content asset validation (type required, image url scheme)', async () => {
      assert.strictEqual((await A('POST', '/api/content/assets', { title: 'x' })).status, 400);
      assert.strictEqual((await A('POST', '/api/content/assets', { title: 'x', type: 'Social Post', imageUrl: 'javascript:alert(1)' })).status, 400);
      assert.strictEqual((await A('POST', '/api/content/assets', { title: 'img', type: 'Social Post', imageUrl: 'data:image/png;base64,AAAA' })).status, 201);
    });

    await test('scheduled post create / edit / delete; never published', async () => {
      const r = await A('POST', '/api/content/scheduled-posts', { title: 'Synthetic schedule', content: 'Body text', platforms: ['LinkedIn'], scheduledTime: 'Tomorrow 9am', status: 'Queued', mediaAttachments: [{ id: 'm1', name: 'pic.png', type: 'image', url: 'https://example.test/pic.png' }] });
      assert.strictEqual(r.status, 201);
      postA = r.json.data;
      assert.strictEqual(postA.mediaAttachments.length, 1);
      assert.strictEqual((await A('PUT', `/api/content/scheduled-posts/${postA.id}`, { status: 'Approved' })).json.data.status, 'Approved');
      assert.strictEqual((await A('POST', '/api/content/scheduled-posts', { content: 'x', platforms: [] })).status, 400);
      assert.strictEqual((await A('POST', '/api/content/scheduled-posts', { content: '', platforms: ['X'] })).status, 400);
      assert.strictEqual((await A('POST', '/api/content/scheduled-posts', { content: 'x', platforms: ['X'], status: 'Sent!' })).status, 400);
    });

    await test('content is isolated between workspaces', async () => {
      assert.strictEqual((await B('GET', '/api/content/assets')).json.data.length, 0);
      assert.strictEqual((await B('GET', '/api/content/scheduled-posts')).json.data.length, 0);
      assert.strictEqual((await B('PUT', `/api/content/assets/${assetA.id}`, { title: 'hacked' })).status, 404);
      assert.strictEqual((await B('DELETE', `/api/content/assets/${assetA.id}`)).status, 404);
      assert.strictEqual((await B('PUT', `/api/content/scheduled-posts/${postA.id}`, { status: 'Dispatched' })).status, 404);
      assert.strictEqual((await B('DELETE', `/api/content/scheduled-posts/${postA.id}`)).status, 404);
      // an id of one kind is not reachable through another kind's route
      assert.strictEqual((await A('DELETE', `/api/campaigns/${assetA.id}`)).status, 404);
      assert.strictEqual((await A('GET', '/api/content/assets')).json.data.find((a) => a.id === assetA.id).title, 'Edited title');
    });

    await test('content delete is real and not repeatable', async () => {
      assert.strictEqual((await A('DELETE', `/api/content/assets/${assetA.id}`)).status, 200);
      assert.strictEqual((await A('DELETE', `/api/content/assets/${assetA.id}`)).status, 404);
      assert.strictEqual((await A('DELETE', `/api/content/scheduled-posts/${postA.id}`)).status, 200);
      assert.strictEqual((await A('GET', '/api/content/scheduled-posts')).json.data.length, 0);
    });

    await test('content persists across a new session for the same workspace only', async () => {
      const post = (await A('POST', '/api/content/scheduled-posts', { content: 'persist', platforms: ['X (Twitter)'] })).json.data;
      const again = await fetch(`${base}/api/content/scheduled-posts`, { headers: { Cookie: cookieFor(WS_A) } });
      assert.ok((await again.json()).data.some((p) => p.id === post.id));
      const other = await fetch(`${base}/api/content/scheduled-posts`, { headers: { Cookie: cookieFor(WS_B) } });
      assert.ok(!(await other.json()).data.some((p) => p.id === post.id));
    });
  } finally {
    server.close();
    if (mongoUri) {
      await mongoose.connection.dropDatabase().catch(() => {});
      await mongoose.disconnect();
    } else {
      restoreFiles();
    }
  }

  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})().catch((err) => {
  restoreFiles();
  console.error(err);
  process.exit(1);
});
