/* Run: node corsPolicy.test.js — same-origin requests are never blocked; other sites still are. */
const assert = require('assert');
const http = require('http');
const express = require('express');
const { createCors } = require('./corsPolicy');

let failures = 0;
async function test(name, fn) {
  try { await fn(); console.log(`  ok   ${name}`); }
  catch (e) { failures += 1; console.error(`  FAIL ${name}\n       ${e.stack.split('\n').slice(0, 3).join('\n       ')}`); }
}

function start({ isProd = true, allowedOrigins }) {
  const app = express();
  app.use(createCors({ isProd, allowedOrigins }));
  app.get('/x', (_req, res) => res.json({ ok: true }));
  app.use((err, _req, res, _next) => res.status(500).json({ error: err.message }));
  return new Promise((resolve) => { const s = http.createServer(app).listen(0, '127.0.0.1', () => resolve(s)); });
}

function get(server, headers) {
  return new Promise((resolve, reject) => {
    http.get({ host: '127.0.0.1', port: server.address().port, path: '/x', headers }, (res) => {
      let body = ''; res.on('data', (d) => (body += d));
      res.on('end', () => resolve({ status: res.statusCode, headers: res.headers, body }));
    }).on('error', reject);
  });
}

(async () => {
  console.log('cors policy');
  const prod = await start({ isProd: true, allowedOrigins: ['https://wrong.example.com'] });
  const dev = await start({ isProd: false, allowedOrigins: [] });

  await test('production: app served from its own address works even if FRONTEND_URL is wrong', async () => {
    const r = await get(prod, { Host: 'my-app.onrender.com', Origin: 'http://my-app.onrender.com' });
    // plain http test server => protocol is http, so same-origin means http://host
    assert.strictEqual(r.status, 200);
    assert.strictEqual(r.headers['access-control-allow-origin'], 'http://my-app.onrender.com');
    assert.strictEqual(r.headers['access-control-allow-credentials'], 'true');
  });

  await test('production: another website is still blocked', async () => {
    assert.strictEqual((await get(prod, { Host: 'my-app.onrender.com', Origin: 'https://evil.example.org' })).status, 500);
  });

  await test('production: scheme or host mismatch is not treated as same-origin', async () => {
    assert.strictEqual((await get(prod, { Host: 'my-app.onrender.com', Origin: 'https://my-app.onrender.com' })).status, 500);
    assert.strictEqual((await get(prod, { Host: 'my-app.onrender.com', Origin: 'http://my-app.onrender.com.evil.org' })).status, 500);
  });

  await test('production: allow-listed origin and no-Origin (server-to-server) still work', async () => {
    assert.strictEqual((await get(prod, { Origin: 'https://wrong.example.com' })).status, 200);
    assert.strictEqual((await get(prod, {})).status, 200);
  });

  await test('development: localhost ports allowed, strangers blocked', async () => {
    assert.strictEqual((await get(dev, { Origin: 'http://localhost:3000' })).status, 200);
    assert.strictEqual((await get(dev, { Origin: 'https://evil.example.org' })).status, 500);
  });

  prod.close(); dev.close();
  console.log(failures ? `\n${failures} failed` : '\nall passed');
  process.exit(failures ? 1 : 0);
})();
