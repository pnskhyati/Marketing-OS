/* Run: node vertexAi.delegate.test.js — proves vertexAi.js delegates to the Python service when configured, and is unchanged when not. */
const assert = require('assert');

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

const EXPECTED_EXPORTS = [
  'chatWithCopilot', 'describeImagesJson', 'formatVertexError', 'generateCampaignPlan', 'generateContentIdeas', 'generateImage',
  'generateInsights', 'generateJson', 'generateLinkedInImage', 'generateLinkedInPosts', 'generateProductShowcase', 'generatePromoVideo',
  'generateSocialReply', 'generateText', 'generateTopicSocialPack', 'getClient', 'getStatus', 'ocrDocument', 'runGeoCitationSample',
];

function stubFetch(handler) {
  const calls = [];
  global.fetch = async (url, init) => {
    const body = JSON.parse(init.body);
    calls.push({ url, headers: init.headers, body });
    const { status = 200, json = {} } = handler(url, body);
    return { ok: status >= 200 && status < 300, status, json: async () => json };
  };
  return calls;
}

(async () => {
  console.log('vertexAi delegation');

  // ---- fallback: AI_SERVICE_URL unset -> original JS path, network never touched
  delete process.env.AI_SERVICE_URL;
  delete process.env.VERTEX_PROJECT_ID;
  delete process.env.GOOGLE_CLOUD_PROJECT;
  delete process.env.GEMINI_API_KEY;
  delete process.env.VERTEX_API_KEY;
  let touched = 0;
  global.fetch = async () => {
    touched += 1;
    throw new Error('network must not be used');
  };
  let v = require('./vertexAi');

  await test('exports are unchanged', () => {
    assert.deepStrictEqual(Object.keys(v).sort(), EXPECTED_EXPORTS);
  });

  await test('without AI_SERVICE_URL the built-in JS code runs (unconfigured Vertex error, no HTTP call)', async () => {
    await assert.rejects(v.generateJson('p', {}), /Vertex AI is not configured/);
    await assert.rejects(v.generateCampaignPlan('b'), /Vertex AI is not configured/);
    assert.strictEqual(touched, 0);
  });

  // ---- delegation: fresh module instance with the service configured
  process.env.AI_SERVICE_URL = 'http://ai.test:4200/';
  process.env.AI_SERVICE_KEY = 'k-123';
  for (const m of ['./vertexAi', './aiService']) delete require.cache[require.resolve(m)];
  v = require('./vertexAi');

  await test('generateJson delegates with auth header, schema, thinking level and workspace', async () => {
    const calls = stubFetch(() => ({ json: { result: { ok: 1 } } }));
    const ctx = require('./workspaceContext');
    const out = await ctx.run('ws-x', () => v.generateJson('prompt', { type: 'OBJECT' }, 'sys', { thinkingLevel: 'LOW' }));
    assert.deepStrictEqual(out, { ok: 1 });
    const c = calls[0];
    assert.strictEqual(c.url, 'http://ai.test:4200/v1/vertex/json');
    assert.strictEqual(c.headers['X-AI-Service-Key'], 'k-123');
    assert.deepStrictEqual(c.body, { prompt: 'prompt', response_schema: { type: 'OBJECT' }, system_instruction: 'sys', thinking_level: 'LOW', workspace_id: 'ws-x' });
  });

  await test('generateText keeps the { response, text } shape callers read grounding from', async () => {
    stubFetch(() => ({ json: { text: 'hi', grounding: { webSearchQueries: ['q'] } } }));
    const r = await v.generateText('p', { systemInstruction: 's', tools: [{ googleSearch: {} }] });
    assert.strictEqual(r.text, 'hi');
    assert.deepStrictEqual(r.response.candidates[0].groundingMetadata, { webSearchQueries: ['q'] });
    stubFetch(() => ({ json: { text: 'plain', grounding: null } }));
    assert.strictEqual((await v.generateText('p')).response.candidates[0].groundingMetadata, undefined);
  });

  await test('generateImage returns the data URL string and maps style refs', async () => {
    const calls = stubFetch(() => ({ json: { image_url: 'data:image/png;base64,AA' } }));
    const url = await v.generateImage('scene', { text: 'warm', refs: [{ mimeType: 'image/png', data: 'REF' }] }, { aspectRatio: '4:5' });
    assert.strictEqual(url, 'data:image/png;base64,AA');
    assert.deepStrictEqual(calls[0].body.style, { text: 'warm', refs: [{ mime_type: 'image/png', data: 'REF' }] });
    assert.strictEqual(calls[0].body.aspect_ratio, '4:5');
  });

  await test('ocrDocument sends base64 and returns text; describeImagesJson maps images', async () => {
    let calls = stubFetch(() => ({ json: { text: 'scanned' } }));
    assert.strictEqual(await v.ocrDocument({ buffer: Buffer.from('abc'), mimeType: 'application/pdf' }), 'scanned');
    assert.strictEqual(calls[0].body.data_b64, Buffer.from('abc').toString('base64'));
    calls = stubFetch(() => ({ json: { result: { palette: 'x' } } }));
    assert.deepStrictEqual(await v.describeImagesJson({ images: [{ mimeType: 'image/png', data: 'D' }], prompt: 'p', schema: { type: 'OBJECT' } }), { palette: 'x' });
    assert.deepStrictEqual(calls[0].body.images, [{ mime_type: 'image/png', data: 'D' }]);
  });

  await test('generators send the Node-resolved voice and return the bare result', async () => {
    const calls = stubFetch(() => ({ json: { result: { campaignTitle: 't' } } }));
    assert.deepStrictEqual(await v.generateCampaignPlan('launch'), { campaignTitle: 't' });
    assert.strictEqual(calls[0].url, 'http://ai.test:4200/v1/vertex/campaign-plan');
    assert.strictEqual(calls[0].body.brief, 'launch');
    assert.strictEqual(typeof calls[0].body.voice, 'string');

    const c2 = stubFetch(() => ({ json: { result: { topicSummary: 's', nicheAudience: 'a', posts: [] } } }));
    await v.generateTopicSocialPack({ topic: 'T', product: 'P', audience: 'A', platforms: ['X'], postCount: '2', formatHint: 'h' });
    assert.deepStrictEqual(
      { ...c2[0].body, voice: undefined },
      { topic: 'T', product: 'P', audience: 'A', platforms: ['X'], post_count: 2, format_hint: 'h', voice: undefined, workspace_id: 'default' }
    );

    const c3 = stubFetch(() => ({ json: { result: { textReply: 'r', sources: [] } } }));
    assert.deepStrictEqual(await v.chatWithCopilot([{ role: 'user', text: 'hi' }], 'q'), { textReply: 'r', sources: [] });
    assert.deepStrictEqual(c3[0].body.history, [{ role: 'user', text: 'hi' }]);
    assert.strictEqual(c3[0].body.message, 'q');
  });

  await test('linkedin posts/image, insights, geo, showcase, social reply, content ideas route to their endpoints', async () => {
    const cases = [
      [() => v.generateLinkedInPosts({ sourceType: 'ai-guided', data: { brief: 'b' }, preferences: { tone: 'Pro' }, postCount: 2 }), 'linkedin-posts', { result: [1] }, [1]],
      [() => v.generateLinkedInImage('map'), 'linkedin-image', { image_url: 'u' }, 'u'],
      [() => v.generateInsights([{ headline: 'h' }]), 'insights', { result: { summary: 's' } }, { summary: 's' }],
      [() => v.runGeoCitationSample('q'), 'geo-citation-sample', { result: { text: 't' } }, { text: 't' }],
      [() => v.generateProductShowcase('Gin'), 'product-showcase', { result: { description: 'd' } }, { description: 'd' }],
      [() => v.generateSocialReply({ platform: 'IG', customerComment: 'c' }), 'social-reply', { result: { leadTemperature: 'hot' } }, { leadTemperature: 'hot' }],
      [() => v.generateContentIdeas({ product: 'p', goal: 'g', audience: 'a', platform: 'LinkedIn' }), 'content-ideas', { result: { captions: [] } }, { captions: [] }],
    ];
    for (const [call, route, json, expected] of cases) {
      const calls = stubFetch(() => ({ json }));
      assert.deepStrictEqual(await call(), expected, route);
      assert.strictEqual(calls[0].url, `http://ai.test:4200/v1/vertex/${route}`);
    }
  });

  await test('failures are real errors: 503/502 carry status, 429 sets rateLimited, unreachable is status 0', async () => {
    stubFetch(() => ({ status: 503, json: { detail: 'Vertex AI is not configured.' } }));
    await assert.rejects(v.generateJson('p'), (e) => e.status === 503 && /not configured/.test(e.message));
    stubFetch(() => ({ status: 429, json: { detail: 'rate-limited' } }));
    await assert.rejects(v.generateImage('p'), (e) => e.rateLimited === true && e.status === 429);
    stubFetch(() => ({ status: 502, json: { detail: 'upstream boom' } }));
    await assert.rejects(v.generateInsights([]), (e) => e.status === 502 && e.rateLimited === false);
    global.fetch = async () => {
      throw new Error('ECONNREFUSED');
    };
    await assert.rejects(v.generateJson('p'), (e) => e.status === 0 && /unreachable/.test(e.message));
  });

  await test('synchronous helpers stay local (no HTTP)', () => {
    global.fetch = async () => {
      throw new Error('no network');
    };
    assert.strictEqual(typeof v.getStatus().configured, 'boolean');
    assert.strictEqual(v.formatVertexError(new Error('plain')), 'plain');
  });

  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})();
