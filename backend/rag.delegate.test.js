/* Run: node rag.delegate.test.js — RAG delegation to the Python AI service (fetch is stubbed; no network). */
process.env.RAG_VERIFY = 'off';
process.env.AI_SERVICE_URL = 'http://ai.test:4200/';
process.env.AI_SERVICE_KEY = 'test-key';

const assert = require('assert');
const ck = require('./companyKnowledge');
const conflicts = require('./knowledge/conflicts');
const rag = require('./rag');

const WS_A = `ws-test-da-${Date.now()}`;
const WS_B = `ws-test-db-${Date.now()}`;
const CHUNKS = {
  [WS_A]: [
    { id: 'faq-1', title: 'Whitening price', text: 'Q: How much is whitening?\nA: 6,500 rupees.', tags: ['faq'] },
    { id: 'doc-1', title: 'Services', text: 'Root canal treatment starts at 4,500 rupees. Parking is behind the clinic.', tags: [] },
  ],
  [WS_B]: [{ id: 'b-1', title: 'Other business', text: 'We sell yoga mats and blocks.', tags: [] }],
};
ck.getCompanyChunks = (id) => CHUNKS[id] || [];
conflicts.openForChunks = (ids) => (ids.includes('faq-1') ? [{ id: 'cf-1', topic: 'Whitening price' }] : []);

let failures = 0;
async function test(name, fn) {
  try {
    await fn();
    console.log(`  ok   ${name}`);
  } catch (err) {
    failures += 1;
    console.error(`  FAIL ${name}\n       ${err.stack.split('\n').slice(0, 3).join('\n       ')}`);
  }
}

const realFetch = global.fetch;
let calls = [];
let responder = null;
global.fetch = async (url, init) => {
  const body = JSON.parse(init.body);
  calls.push({ url, headers: init.headers, body });
  const { status = 200, json } = responder(url, body);
  return { ok: status < 400, status, json: async () => json };
};
const use = (fn) => { calls = []; responder = fn; };

const SEARCH_RESULT = (ids) => ({ chunks: ids.map((id) => ({ id, title: id, text: 't', tags: [], score: 1 })), grounded: true, verified: false, confidence: 'high', mode: 'keyword', topSimilarity: null, topQuestionSimilarity: null, topCoverage: 1, conflict: false, conflicts: [] });

(async () => {
  console.log('rag delegation');
  rag.reload();

  await test('search delegates with the key, the workspace, and only that workspace\'s chunks', async () => {
    use(() => ({ json: SEARCH_RESULT(['doc-1']) }));
    const res = await rag.search('root canal', { ws: WS_A, topK: 3 });
    assert.strictEqual(calls.length, 1);
    assert.strictEqual(calls[0].url, 'http://ai.test:4200/v1/rag/search');
    assert.strictEqual(calls[0].headers['X-AI-Service-Key'], 'test-key');
    assert.strictEqual(calls[0].body.workspace_id, WS_A);
    assert.deepStrictEqual(calls[0].body.chunks.map((c) => c.id), ['faq-1', 'doc-1']);
    assert.strictEqual(calls[0].body.top_k, 3);
    assert.ok(!('verifier' in calls[0].body));
    assert.deepStrictEqual(res.chunks.map((c) => c.id), ['doc-1']);
    assert.strictEqual(res.conflict, false);
  });

  await test('workspaces never share chunks in requests', async () => {
    use(() => ({ json: SEARCH_RESULT(['b-1']) }));
    await rag.search('yoga', { ws: WS_B });
    assert.deepStrictEqual(calls[0].body.chunks.map((c) => c.id), ['b-1']);
    assert.strictEqual(calls[0].body.workspace_id, WS_B);
  });

  await test('open conflicts are attached from Node\'s own store', async () => {
    use(() => ({ json: SEARCH_RESULT(['faq-1']) }));
    const res = await rag.search('whitening', { ws: WS_A });
    assert.strictEqual(res.conflict, true);
    assert.deepStrictEqual(res.conflicts, [{ id: 'cf-1', topic: 'Whitening price' }]);
  });

  await test('stored vectors are sent only for embedded chunks', async () => {
    use(() => ({ json: SEARCH_RESULT(['doc-1']) }));
    await rag.search('root canal', { ws: WS_A });
    assert.ok(calls[0].body.chunks.every((c) => !('vector' in c)), 'no embeddings stored for these test workspaces');
  });

  await test('service unreachable or unconfigured (0 / 503) falls back to built-in retrieval', async () => {
    const warn = console.warn;
    console.warn = () => {};
    try {
      use(() => ({ status: 503, json: { detail: 'AI service key is not configured' } }));
      const res = await rag.search('root canal treatment', { ws: WS_A });
      assert.strictEqual(calls.length, 1);
      assert.ok(res.grounded && res.chunks.some((c) => /Root canal/.test(c.text)), 'local JS answer');
      global.fetch = async () => { throw new Error('connect ECONNREFUSED'); };
      const again = await rag.search('root canal treatment', { ws: WS_A });
      assert.ok(again.grounded);
    } finally {
      console.warn = warn;
      global.fetch = async (url, init) => {
        const body = JSON.parse(init.body);
        calls.push({ url, headers: init.headers, body });
        const { status = 200, json } = responder(url, body);
        return { ok: status < 400, status, json: async () => json };
      };
    }
  });

  await test('a real service error (502) is raised, not hidden', async () => {
    use(() => ({ status: 502, json: { detail: 'upstream exploded' } }));
    await assert.rejects(rag.search('root canal', { ws: WS_A }), /upstream exploded/);
  });

  await test('a caller-supplied verifier function keeps the search local', async () => {
    use(() => ({ json: SEARCH_RESULT([]) }));
    const res = await rag.search('root canal treatment', { ws: WS_A, verifier: async () => true });
    assert.strictEqual(calls.length, 0);
    assert.ok(res.grounded);
  });

  await test('verifyAnswerable delegates and fails closed on service errors', async () => {
    use(() => ({ json: { answerable: true } }));
    assert.strictEqual(await rag.verifyAnswerable('q', CHUNKS[WS_A]), true);
    assert.strictEqual(calls[0].url, 'http://ai.test:4200/v1/rag/verify');
    use(() => ({ status: 502, json: { detail: 'x' } }));
    assert.strictEqual(await rag.verifyAnswerable('q2', CHUNKS[WS_A]), false);
  });

  await test('analyzeQuery keeps its shape (idx + ranked) when delegated', async () => {
    use(() => ({ json: { ranked: [{ i: 1, score: 2 }], hybrid: false, topSimilarity: null, topQuestionSimilarity: null, topCoverage: 0.5 } }));
    const a = await rag.analyzeQuery('root canal', { ws: WS_A });
    assert.strictEqual(a.idx.chunks[a.ranked[0].i].id, 'doc-1');
    assert.strictEqual(a.topCoverage, 0.5);
  });

  await test('retrieveRemote / retrieveWithFallbackRemote / similarChunksRemote / formatContextRemote delegate', async () => {
    use((url) => {
      if (url.endsWith('/retrieve')) return { json: { chunks: [{ id: 'doc-1' }] } };
      if (url.endsWith('/retrieve-with-fallback')) return { json: { chunks: [{ id: 'faq-1' }] } };
      if (url.endsWith('/similar')) return { json: { hits: [{ chunk: { id: 'doc-1' }, score: 1, cosine: null }] } };
      return { json: { context: 'CTX' } };
    });
    assert.deepStrictEqual((await rag.retrieveRemote('x', { ws: WS_A })).map((c) => c.id), ['doc-1']);
    assert.deepStrictEqual((await rag.retrieveWithFallbackRemote('x', { ws: WS_A })).map((c) => c.id), ['faq-1']);
    const hits = await rag.similarChunksRemote(CHUNKS[WS_A][0], { ws: WS_A, excludeSourceDocId: 'd9' });
    assert.strictEqual(hits[0].chunk.id, 'doc-1');
    assert.strictEqual(calls.find((c) => c.url.endsWith('/similar')).body.exclude_source_doc_id, 'd9');
    assert.strictEqual(await rag.formatContextRemote(CHUNKS[WS_A]), 'CTX');
  });

  await test('similarChunksRemote with a bare exclude function stays local', async () => {
    use(() => ({ json: { hits: [] } }));
    const hits = await rag.similarChunksRemote(CHUNKS[WS_A][0], { ws: WS_A, exclude: () => false });
    assert.strictEqual(calls.length, 0);
    assert.ok(Array.isArray(hits));
  });

  global.fetch = realFetch;
  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})();
