/**
 * CORS policy.
 *
 * A browser sends an Origin header for module scripts/styles even when the page and the API share one
 * address (as on Render, where the server also serves the built app). Those same-origin requests must
 * never be blocked, regardless of FRONTEND_URL. Everything else must be on the allow list.
 */
const cors = require('cors');

const LOCAL_DEV = /^https?:\/\/(localhost|127\.0\.0\.1):\d+$/;

/** True when `origin` is exactly the address this request was sent to (scheme://host). */
function isSameOrigin(req, origin) {
  if (!origin) return false;
  return origin === `${req.protocol}://${req.get('host')}`;
}

function createCors({ isProd, allowedOrigins }) {
  return cors((req, callback) => {
    const origin = req.header('Origin');
    const allowed =
      !origin ||
      allowedOrigins.includes(origin) ||
      isSameOrigin(req, origin) ||
      (!isProd && LOCAL_DEV.test(origin));
    if (!allowed) return callback(new Error('Not allowed by CORS'));
    callback(null, { origin: true, credentials: true });
  });
}

module.exports = { createCors, isSameOrigin };
