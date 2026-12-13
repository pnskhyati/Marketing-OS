/*
 * Run: node leadAI.delegate.test.js
 *
 * Checks how leadAgent / leadGrowthAgent / leadLifecycle use the Python AI service:
 *   - service DISABLED: built-in JS logic runs, and equals the original implementation (parity fixture)
 *   - service ENABLED : decisions come from the service (stub fetch), requests are authenticated,
 *                       and service failures propagate instead of being replaced by made-up values
 * No network, no model, no channel code. Stubs knowledge lookup and audit so nothing is written.
 */
const assert = require('assert');
const fs = require('fs');
const path = require('path');

const FIXTURE = path.join(__dirname, '..', 'ai-service', 'tests', 'fixtures', 'leads_parity.json');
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

const MODS = ['./aiService', './leadAgent', './leadGrowthAgent', './leadLifecycle'];
function fresh({ enabled }) {
  for (const m of MODS) delete require.cache[require.resolve(m)];
  if (enabled) {
    process.env.AI_SERVICE_URL = 'http://ai.test:4200/';
    process.env.AI_SERVICE_KEY = 'unit-key';
  } else {
    delete process.env.AI_SERVICE_URL;
    delete process.env.AI_SERVICE_KEY;
  }
  return {
    aiService: require('./aiService'),
    leadAgent: require('./leadAgent'),
    growth: require('./leadGrowthAgent'),
    lifecycle: require('./leadLifecycle'),
  };
}

// Keep chat() hermetic: no knowledge lookup, no audit file.
const stubModule = (id, exports) => {
  const resolved = require.resolve(id);
  require.cache[resolved] = { id: resolved, filename: resolved, loaded: true, exports };
};
// Brand name used in follow-up drafts: pinned to what the parity fixture was generated with.
stubModule('./companyKnowledge', { getProfile: () => ({ companyName: JSON.parse(fs.readFileSync(FIXTURE, 'utf8')).lifecycle[0].args.brand }) });
stubModule('./agentAudit', { appendAudit() {}, recentAudits: () => [] });
stubModule('./knowledge/answerContext', {
  prepareKnowledge: async () => ({
    retrieval: { grounded: true, conflict: false, confidence: 0.9, mode: 'stub' }, chunks: [], context: '', notes: [], retrievedCount: 2,
  }),
  noteAgentDeferral() {},
  NOT_COVERED_NOTE: '',
});

/** Replace global fetch; `handler(path, body, headers)` returns {status, json}. Records calls. */
function stubFetch(handler) {
  const calls = [];
  global.fetch = async (url, opts) => {
    const u = new URL(url);
    const body = JSON.parse(opts.body);
    calls.push({ path: u.pathname, body, headers: opts.headers });
    const r = await handler(u.pathname, body, opts.headers);
    if (r instanceof Error) throw r;
    return { ok: r.status < 400, status: r.status, json: async () => r.json };
  };
  return calls;
}
const realFetch = global.fetch;

const vertexOk = (proposal) => ({ generateJson: async () => ({ reply: 'Hi', intent: 'PRICE_QUERY', intentConfidence: 0.9, leadScore: 60, captureLead: true, needsHandoff: false, ...proposal }) });

(async () => {
  console.log('lead AI delegation');
  const fixture = JSON.parse(fs.readFileSync(FIXTURE, 'utf8'));

  // ---------------------------------------------------------- disabled = original behaviour
  await test('disabled: JS lifecycle planner equals the original implementation on every fixture case', () => {
    const { lifecycle } = fresh({ enabled: false });
    const norm = (v) => JSON.parse(JSON.stringify(v));
    let checked = 0;
    for (const c of fixture.lifecycle) {
      const a = c.args;
      const got = lifecycle.planLeadUpdateJS(norm(a.lead), { reason: a.reason ?? undefined, now: a.nowMs });
      const want = c.out;
      if (got.skip || want.skip) {
        assert.strictEqual(got.skip, want.skip, JSON.stringify(a.lead));
      } else {
        assert.deepStrictEqual(norm(got.patch), want.patch, JSON.stringify(a.lead));
        assert.deepStrictEqual(norm(got.newFollowUps), want.newFollowUps, JSON.stringify(a.lead));
      }
      checked += 1;
    }
    assert.ok(checked > 50);
  });

  await test('disabled: growth decision equals the original block on every fixture case', () => {
    const { growth } = fresh({ enabled: false });
    for (const c of fixture.scoring.growth) {
      assert.deepStrictEqual(JSON.parse(JSON.stringify(growth.growthDecideJS(c.message, c.decided))), c.out, JSON.stringify(c.decided) + c.message);
    }
  });

  await test('disabled: onLeadUpdated mints ids, keeps existing follow-ups, caps at 20 and never calls the service', async () => {
    const { lifecycle } = fresh({ enabled: false });
    const calls = stubFetch(() => { throw new Error('must not be called'); });
    let patch;
    const crm = { updateLead: async (id, p) => { patch = p; return { id, ...p }; } };
    const existing = Array.from({ length: 20 }, (_, i) => ({ id: `old-${i}`, type: 'follow_up', status: 'done', title: 't', dueAt: '2020-01-01T00:00:00.000Z' }));
    await lifecycle.onLeadUpdated(crm, { id: 'L', status: 'new', score: 90, temperature: 'hot', author: 'Jane Doe', channel: 'web', followUps: existing });
    assert.strictEqual(patch.followUps.length, 20);
    assert.match(patch.followUps[0].id, /^fu-/);
    assert.strictEqual(patch.followUps[0].type, 'follow_up');
    assert.strictEqual(patch.followUps[1].id, 'old-0');
    assert.strictEqual(patch.lifecycleStage, 'qualified');
    assert.strictEqual(calls.length, 0);
    assert.strictEqual(await lifecycle.onLeadUpdated(crm, { id: 'C', status: 'closed' }).then((l) => l.status), 'closed');
  });

  // ------------------------------------------------------------- enabled = delegates
  await test('enabled: leadAgent.chat takes guardrail, score and decision from the service, authenticated', async () => {
    const { leadAgent } = fresh({ enabled: true });
    const sentinel = { reply: 'FROM-PY', intent: 'PRICE_QUERY', intentConfidence: 0.7, needsHandoff: false, handoffReason: '', captureLead: true, leadTemperature: 'hot', leadScore: 77, scoreBand: 'hot', scoreFactors: [], scoreExplanation: 'x', scoringVersion: 'v-py', intentSummary: 's', nextBestAction: 'nba', conversationState: 'AI_ACTIVE', policyDecision: 'ALLOW', policyChecks: [], promptVersion: 'p', agentVersion: 'a', emailSubject: '', emailBody: '', usedDocIds: [], proposedAction: 'create_lead' };
    const calls = stubFetch((p) => {
      if (p === '/v1/leads/guardrail/input') return { status: 200, json: { ok: true, sanitized: 'SANITIZED', flags: [], optOut: false, injectionSuspected: false } };
      if (p === '/v1/leads/score') return { status: 200, json: { signals: ['asked_pricing'], scoring: { score: 15, band: 'cold', temperature: 'cold', factors: [] } } };
      if (p === '/v1/leads/decide') return { status: 200, json: sentinel };
      return { status: 404, json: { detail: 'nope' } };
    });
    const out = await leadAgent.chat(vertexOk(), { message: 'price?', history: [], workspaceId: 'ws-1' });
    assert.deepStrictEqual(calls.map((c) => c.path).sort(), ['/v1/leads/decide', '/v1/leads/guardrail/input', '/v1/leads/score']);
    for (const c of calls) {
      assert.strictEqual(c.headers['X-AI-Service-Key'], 'unit-key');
      assert.strictEqual(c.body.workspace_id, 'ws-1');
    }
    const decideCall = calls.find((c) => c.path === '/v1/leads/decide');
    assert.strictEqual(decideCall.body.message, 'SANITIZED', 'the sanitized text is what gets scored');
    assert.strictEqual(decideCall.body.retrievedCount, 2);
    assert.strictEqual(out.reply, 'FROM-PY');
    assert.strictEqual(out.leadScore, 77);
    assert.strictEqual(out.scoringVersion, 'v-py');
    assert.deepStrictEqual(out.scoringSignals, ['asked_pricing']);
  });

  await test('enabled: a failing service surfaces as AiServiceError (no invented score)', async () => {
    const { leadAgent, aiService } = fresh({ enabled: true });
    stubFetch(() => ({ status: 503, json: { detail: 'AI service key is not configured' } }));
    await assert.rejects(leadAgent.chat(vertexOk(), { message: 'hello' }), (e) => e instanceof aiService.AiServiceError && e.status === 503 && /not configured/.test(e.message));
    stubFetch(() => new Error('connect ECONNREFUSED'));
    await assert.rejects(leadAgent.chat(vertexOk(), { message: 'hello' }), (e) => e.status === 0 && /unreachable/.test(e.message));
  });

  await test('enabled: growth agent uses service guardrail + decision', async () => {
    const { growth } = fresh({ enabled: true });
    const calls = stubFetch((p) => {
      if (p === '/v1/leads/guardrail/input') return { status: 200, json: { ok: true, sanitized: 'clean text', flags: [], optOut: false, injectionSuspected: false } };
      if (p === '/v1/leads/growth/decide') return { status: 200, json: { signals: ['asked_pricing'], ruleScore: 15, leadScore: 66, leadTemperature: 'hot', scoreBand: 'hot', captureLead: true, needsHandoff: true, conversationState: 'HUMAN_REQUIRED' } };
      return { status: 404, json: {} };
    });
    const vertex = { generateJson: async () => ({ reply: 'ok', intent: 'LEAD_INTEREST', intentConfidence: 0.8, leadScore: 10, captureLead: false, needsHandoff: false }) };
    const out = await growth.chat(vertex, { message: 'dirty text', workspaceId: 'ws-2' });
    assert.deepStrictEqual(calls.map((c) => c.path), ['/v1/leads/guardrail/input', '/v1/leads/growth/decide']);
    assert.strictEqual(calls[1].body.message, 'clean text');
    assert.strictEqual(calls[1].body.workspace_id, 'ws-2');
    assert.strictEqual(out.leadScore, 66);
    assert.strictEqual(out.needsHandoff, true);
    assert.strictEqual(out.conversationState, 'HUMAN_REQUIRED');
  });

  await test('enabled: lifecycle plan comes from the service; ids/timestamps are minted in Node', async () => {
    const { lifecycle } = fresh({ enabled: true });
    const calls = stubFetch(() => ({ status: 200, json: { skip: false, patch: { lifecycleStage: 'engaged', nextFollowUpAt: '2030-01-01T00:00:00.000Z' }, newFollowUps: [{ type: 'follow_up', status: 'pending', title: 'T', draft: 'D', dueAt: '2030-01-01T00:00:00.000Z', channel: 'web', owner: 'ai', reason: 'r' }] } }));
    let patch;
    const crm = { updateLead: async (id, p) => { patch = p; return { id, ...p }; } };
    await lifecycle.onLeadUpdated(crm, { id: 'L', status: 'new', score: 10, followUps: [{ id: 'keep', status: 'done' }], lastMessageAt: '2026-01-01T00:00:00.000Z', secret: 'not-sent' });
    assert.strictEqual(calls[0].path, '/v1/leads/lifecycle/plan');
    assert.strictEqual(calls[0].body.lead.secret, undefined, 'only lifecycle fields are sent');
    assert.strictEqual(calls[0].body.lastMessageAtMs, Date.parse('2026-01-01T00:00:00.000Z'));
    assert.match(patch.followUps[0].id, /^fu-/);
    assert.ok(patch.followUps[0].createdAt);
    assert.strictEqual(patch.followUps[1].id, 'keep');
    assert.strictEqual(patch.lifecycleStage, 'engaged');
  });

  await test('enabled: lifecycle skip leaves the lead untouched; service error propagates', async () => {
    const { lifecycle, aiService } = fresh({ enabled: true });
    stubFetch(() => ({ status: 200, json: { skip: true } }));
    const crm = { updateLead: async () => { throw new Error('should not write'); } };
    const lead = { id: 'L', status: 'new' };
    assert.strictEqual(await lifecycle.onLeadUpdated(crm, lead), lead);
    stubFetch(() => ({ status: 502, json: { detail: 'upstream' } }));
    await assert.rejects(lifecycle.onLeadUpdated(crm, lead), aiService.AiServiceError);
  });

  await test('enabled: follow-up queue and summary come from one service call with the local time zone', async () => {
    const { lifecycle } = fresh({ enabled: true });
    const calls = stubFetch(() => ({ status: 200, json: { queue: [{ id: 'f1' }], summary: { pendingFollowUps: 1 } } }));
    const crm = { listLeads: async () => [{ id: 'L', followUps: [] }] };
    assert.deepStrictEqual(await lifecycle.getFollowUpQueue(crm), [{ id: 'f1' }]);
    assert.strictEqual(calls[0].path, '/v1/leads/lifecycle/queue');
    assert.strictEqual(calls[0].body.tz, Intl.DateTimeFormat().resolvedOptions().timeZone);
    assert.ok(Number.isInteger(calls[0].body.nowMs));
  });

  await test('disabled: aiService.post refuses to run and says why', async () => {
    const { aiService } = fresh({ enabled: false });
    assert.strictEqual(aiService.enabled(), false);
    await assert.rejects(aiService.post('/v1/leads/score', {}), (e) => e.status === 503);
  });

  global.fetch = realFetch;
  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})().catch((err) => {
  console.error(err);
  process.exit(1);
});
