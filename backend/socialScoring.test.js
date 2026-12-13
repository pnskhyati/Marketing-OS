/* Run: node socialScoring.test.js — channel comment scoring: JS rules, delegation, honest failure. */
const assert = require('assert');

process.env.AI_SERVICE_URL = 'http://ai.test';
process.env.AI_SERVICE_KEY = 'k';
const realFetch = global.fetch;
let calls = [];
let reply = () => ({ status: 200, body: {} });
global.fetch = async (url, init) => {
  calls.push({ url, body: JSON.parse(init.body), key: init.headers['X-AI-Service-Key'] });
  const r = reply();
  return { ok: r.status < 300, status: r.status, json: async () => r.body };
};

const { scoreSocialComment, scoreSocialCommentJS } = require('./socialScoring');
let failures = 0;
async function test(name, fn) {
  try { await fn(); console.log(`  ok   ${name}`); }
  catch (e) { failures += 1; console.error(`  FAIL ${name}\n       ${e.stack.split('\n').slice(0, 3).join('\n       ')}`); }
}

(async () => {
  console.log('social scoring');
  await test('with the service enabled the decision comes from Python', async () => {
    calls = [];
    const verdict = { intent: 'GENERAL_QUERY', score: 61, scoreBand: 'hot', temperature: 'hot', captureLead: false };
    reply = () => ({ status: 200, body: verdict });
    const out = await scoreSocialComment('price?', { leadScore: 70, leadTemperature: 'hot' }, { temperatureFallback: false });
    assert.deepStrictEqual(out, verdict);
    assert.strictEqual(calls[0].url, 'http://ai.test/v1/leads/social-comment');
    assert.strictEqual(calls[0].key, 'k');
    assert.deepStrictEqual(calls[0].body, { text: 'price?', temperatureFallback: false, leadScore: 70, leadTemperature: 'hot' });
  });

  await test('an absent model score is left out of the request (not sent as null)', async () => {
    calls = [];
    reply = () => ({ status: 200, body: {} });
    await scoreSocialComment('hi', {}, {});
    assert.ok(!('leadScore' in calls[0].body) && !('leadTemperature' in calls[0].body));
  });

  await test('service failure is raised, never replaced by a made-up score', async () => {
    reply = () => ({ status: 502, body: { detail: 'model down' } });
    await assert.rejects(scoreSocialComment('hi', { leadScore: 90 }), (e) => e.status === 502 && /model down/.test(e.message));
    reply = () => ({ status: 503, body: { detail: 'not configured' } });
    await assert.rejects(scoreSocialComment('hi', {}), (e) => e.status === 503);
  });

  await test('JS rules: X falls back to 55, Facebook/Instagram by temperature', () => {
    const fbHot = scoreSocialCommentJS('hello there', { leadTemperature: 'HOT' }, { temperatureFallback: true });
    const xHot = scoreSocialCommentJS('hello there', { leadTemperature: 'hot' }, { temperatureFallback: false });
    assert.ok(fbHot.score > xHot.score);
    assert.strictEqual(scoreSocialCommentJS('nice one', {}, {}).intent, 'SOCIAL_ENGAGEMENT');
  });

  global.fetch = realFetch;
  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})();
