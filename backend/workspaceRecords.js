/**
 * Workspace-scoped business records: campaigns, generated content assets and scheduled posts.
 *
 * Every record belongs to exactly one workspace (taken from the signed-in session, never from the
 * request body). MongoDB when connected, per-workspace JSON file store otherwise — the same
 * fallback pattern as leadsCrm. Nothing here publishes or sends anything: scheduled posts are
 * stored as plain data only.
 */
const crypto = require('crypto');
const path = require('path');
const mongoose = require('mongoose');
const workspaceContext = require('./workspaceContext');
const { createWorkspaceStore } = require('./wsStore');

const RecordSchema = new mongoose.Schema(
  {
    workspaceId: { type: String, required: true },
    kind: { type: String, required: true },
    id: { type: String, required: true },
    data: { type: mongoose.Schema.Types.Mixed, default: {} },
  },
  { timestamps: true }
);
RecordSchema.index({ workspaceId: 1, kind: 1, id: 1 }, { unique: true });
RecordSchema.index({ workspaceId: 1, kind: 1, createdAt: -1 });

const RecordModel = mongoose.models.WorkspaceRecord || mongoose.model('WorkspaceRecord', RecordSchema);

const fileStore = createWorkspaceStore(path.join(__dirname, 'data', 'workspace-records.json'), { records: [] });

const mongoReady = () => mongoose.connection.readyState === 1;

class RecordInputError extends Error {}

const MAX_RECORDS_PER_KIND = 1000;
const MAX_JSON_BYTES = 1_500_000;

// ---------- validation helpers ----------
const str = (v, field, { max = 500, required = false } = {}) => {
  if (v === undefined || v === null || v === '') {
    if (required) throw new RecordInputError(`${field} is required`);
    return '';
  }
  if (typeof v !== 'string') throw new RecordInputError(`${field} must be text`);
  const t = v.trim();
  if (required && !t) throw new RecordInputError(`${field} is required`);
  if (t.length > max) throw new RecordInputError(`${field} must be at most ${max} characters`);
  return t;
};

const oneOf = (v, field, allowed, fallback) => {
  if (v === undefined || v === null || v === '') return fallback;
  if (!allowed.includes(v)) throw new RecordInputError(`${field} must be one of: ${allowed.join(', ')}`);
  return v;
};

const num = (v, field, { min = 0, max = 1e12, fallback = 0 } = {}) => {
  if (v === undefined || v === null || v === '') return fallback;
  const n = Number(v);
  if (!Number.isFinite(n) || n < min || n > max) throw new RecordInputError(`${field} must be a number between ${min} and ${max}`);
  return n;
};

const strList = (v, field, { maxItems = 30, maxLen = 100 } = {}) => {
  if (v === undefined || v === null) return [];
  if (!Array.isArray(v) || v.length > maxItems) throw new RecordInputError(`${field} must be a list of at most ${maxItems} items`);
  return v.map((x) => str(x, field, { max: maxLen })).filter(Boolean);
};

const jsonObject = (v, field) => {
  if (v === undefined || v === null) return undefined;
  if (typeof v !== 'object' || Array.isArray(v)) throw new RecordInputError(`${field} must be an object`);
  if (Buffer.byteLength(JSON.stringify(v)) > MAX_JSON_BYTES) throw new RecordInputError(`${field} is too large`);
  return JSON.parse(JSON.stringify(v));
};

/** Only http(s) links, site-relative paths and inline images are allowed as media URLs. */
const mediaUrl = (v, field, maxLen = MAX_JSON_BYTES) => {
  const t = str(v, field, { max: maxLen });
  if (t && !/^(https?:\/\/|\/|data:image\/)/i.test(t)) throw new RecordInputError(`${field} must be an http(s) link or an image`);
  return t;
};

// ---------- per-kind schemas ----------
const CAMPAIGN_STATUS = ['Draft', 'Planning', 'Active', 'Completed', 'Scheduled'];
// 'Dispatched' is deliberately not settable: nothing here publishes, so no client may claim a post went out.
const POST_STATUS = ['Queued', 'Scheduled', 'Approved', 'Draft Review'];

const KINDS = {
  campaign: {
    label: 'campaign',
    sanitize(b, existing = {}) {
      const m = { ...existing, ...b };
      const out = {
        name: str(m.name, 'name', { max: 200, required: true }),
        objective: str(m.objective, 'objective', { max: 2000 }),
        channel: str(m.channel, 'channel', { max: 500 }),
        status: oneOf(m.status, 'status', CAMPAIGN_STATUS, 'Draft'),
        impressions: str(m.impressions, 'impressions', { max: 50 }) || '0',
        leads: Math.round(num(m.leads, 'leads', { max: 1e9 })),
        conversion: str(m.conversion, 'conversion', { max: 50 }) || '0%',
        budget: str(m.budget, 'budget', { max: 100 }),
        startDate: str(m.startDate, 'startDate', { max: 50 }),
        endDate: str(m.endDate, 'endDate', { max: 50 }),
        progress: Math.round(num(m.progress, 'progress', { max: 100 })),
        owner: str(m.owner, 'owner', { max: 200 }),
      };
      const blueprint = jsonObject(m.blueprint, 'blueprint');
      if (blueprint) out.blueprint = blueprint;
      return out;
    },
  },
  asset: {
    label: 'content asset',
    sanitize(b, existing = {}) {
      const m = { ...existing, ...b };
      const out = {
        title: str(m.title, 'title', { max: 300, required: true }),
        type: str(m.type, 'type', { max: 100, required: true }),
        platform: str(m.platform, 'platform', { max: 200 }),
        preview: str(m.preview, 'preview', { max: 5000 }),
        tags: strList(m.tags, 'tags'),
      };
      const img = mediaUrl(m.imageUrl, 'imageUrl');
      if (img) out.imageUrl = img;
      return out;
    },
  },
  scheduledPost: {
    label: 'scheduled post',
    sanitize(b, existing = {}) {
      const m = { ...existing, ...b };
      const attachments = Array.isArray(m.mediaAttachments) ? m.mediaAttachments : [];
      if (attachments.length > 20) throw new RecordInputError('mediaAttachments must have at most 20 items');
      const out = {
        title: str(m.title, 'title', { max: 300 }),
        content: str(m.content, 'content', { max: 20000, required: true }),
        platforms: strList(m.platforms, 'platforms', { maxItems: 10, maxLen: 60 }),
        scheduledTime: str(m.scheduledTime, 'scheduledTime', { max: 200 }),
        status: oneOf(m.status, 'status', POST_STATUS, 'Queued'),
        tags: strList(m.tags, 'tags'),
        mediaCount: Math.round(num(m.mediaCount, 'mediaCount', { max: 1000 })),
        author: str(m.author, 'author', { max: 200 }),
        mediaAttachments: attachments.map((a) => ({
          id: str(a?.id, 'media id', { max: 100 }),
          name: str(a?.name, 'media name', { max: 300 }),
          type: oneOf(a?.type, 'media type', ['image', 'video', 'document'], 'document'),
          url: mediaUrl(a?.url, 'media url'),
          size: str(a?.size, 'media size', { max: 50 }),
        })),
      };
      if (!out.platforms.length) throw new RecordInputError('platforms is required');
      if (Buffer.byteLength(JSON.stringify(out)) > MAX_JSON_BYTES) throw new RecordInputError('Post is too large');
      return out;
    },
  },
};

// ---------- storage (always scoped to the current workspace) ----------
const toClient = ({ id, data, createdAt, updatedAt }) => ({
  ...data,
  id,
  createdAt: new Date(createdAt).toISOString(),
  updatedAt: new Date(updatedAt).toISOString(),
});

async function list(kind) {
  const ws = workspaceContext.current();
  if (mongoReady()) {
    const rows = await RecordModel.find({ workspaceId: ws, kind }).sort({ createdAt: -1 }).limit(MAX_RECORDS_PER_KIND).lean();
    return rows.map(toClient);
  }
  return fileStore
    .read(ws)
    .records.filter((r) => r.kind === kind)
    .sort((a, b) => new Date(b.createdAt) - new Date(a.createdAt))
    .map(toClient);
}

async function get(kind, id) {
  const ws = workspaceContext.current();
  if (mongoReady()) {
    const row = await RecordModel.findOne({ workspaceId: ws, kind, id }).lean();
    return row ? toClient(row) : null;
  }
  const row = fileStore.read(ws).records.find((r) => r.kind === kind && r.id === id);
  return row ? toClient(row) : null;
}

async function create(kind, body) {
  const ws = workspaceContext.current();
  const data = KINDS[kind].sanitize(body || {});
  const now = new Date();
  const record = { workspaceId: ws, kind, id: `${kind}-${crypto.randomUUID()}`, data };
  if (mongoReady()) {
    const count = await RecordModel.countDocuments({ workspaceId: ws, kind });
    if (count >= MAX_RECORDS_PER_KIND) throw new RecordInputError(`Limit of ${MAX_RECORDS_PER_KIND} ${KINDS[kind].label}s reached`);
    const row = await RecordModel.create(record);
    return toClient(row.toObject());
  }
  let created;
  fileStore.update((state) => {
    if (state.records.filter((r) => r.kind === kind).length >= MAX_RECORDS_PER_KIND) {
      throw new RecordInputError(`Limit of ${MAX_RECORDS_PER_KIND} ${KINDS[kind].label}s reached`);
    }
    created = { ...record, createdAt: now.toISOString(), updatedAt: now.toISOString() };
    state.records.push(created);
    return state;
  }, ws);
  return toClient(created);
}

async function update(kind, id, body) {
  const ws = workspaceContext.current();
  const existing = await get(kind, id);
  if (!existing) return null;
  const { id: _i, createdAt: _c, updatedAt: _u, ...existingData } = existing;
  const data = KINDS[kind].sanitize(body || {}, existingData);
  if (mongoReady()) {
    const row = await RecordModel.findOneAndUpdate({ workspaceId: ws, kind, id }, { $set: { data } }, { new: true }).lean();
    return row ? toClient(row) : null;
  }
  let updated = null;
  fileStore.update((state) => {
    const row = state.records.find((r) => r.kind === kind && r.id === id);
    if (row) {
      row.data = data;
      row.updatedAt = new Date().toISOString();
      updated = row;
    }
    return state;
  }, ws);
  return updated ? toClient(updated) : null;
}

/** Returns true only if a record in this workspace was actually removed. */
async function remove(kind, id) {
  const ws = workspaceContext.current();
  if (mongoReady()) {
    const res = await RecordModel.deleteOne({ workspaceId: ws, kind, id });
    return res.deletedCount > 0;
  }
  let removed = false;
  fileStore.update((state) => {
    const before = state.records.length;
    state.records = state.records.filter((r) => !(r.kind === kind && r.id === id));
    removed = state.records.length < before;
    return state;
  }, ws);
  return removed;
}

// ---------- HTTP ----------
function mountCrud(app, guard, route, kind) {
  const label = KINDS[kind].label;
  const fail = (res, err, action) => {
    if (err instanceof RecordInputError) return res.status(400).json({ success: false, error: err.message });
    console.error(`[Records] ${action} ${kind}:`, err.message);
    return res.status(500).json({ success: false, error: `Could not ${action} the ${label}` });
  };

  app.get(route, guard, async (_req, res) => {
    try {
      res.json({ success: true, data: await list(kind) });
    } catch (err) {
      fail(res, err, 'load');
    }
  });

  app.post(route, guard, async (req, res) => {
    try {
      res.status(201).json({ success: true, data: await create(kind, req.body) });
    } catch (err) {
      fail(res, err, 'save');
    }
  });

  app.put(`${route}/:id`, guard, async (req, res) => {
    try {
      const saved = await update(kind, req.params.id, req.body);
      if (!saved) return res.status(404).json({ success: false, error: `${label[0].toUpperCase()}${label.slice(1)} not found` });
      res.json({ success: true, data: saved });
    } catch (err) {
      fail(res, err, 'update');
    }
  });

  app.delete(`${route}/:id`, guard, async (req, res) => {
    try {
      if (!(await remove(kind, req.params.id))) {
        return res.status(404).json({ success: false, error: `${label[0].toUpperCase()}${label.slice(1)} not found` });
      }
      res.json({ success: true, data: { id: req.params.id } });
    } catch (err) {
      fail(res, err, 'delete');
    }
  });
}

function mountRoutes(app, { requireAuth } = {}) {
  if (typeof requireAuth !== 'function') throw new Error('workspaceRecords: requireAuth is required');
  mountCrud(app, requireAuth, '/api/campaigns', 'campaign');
  mountCrud(app, requireAuth, '/api/content/assets', 'asset');
  mountCrud(app, requireAuth, '/api/content/scheduled-posts', 'scheduledPost');
}

module.exports = { mountRoutes, list, get, create, update, remove, RecordInputError, KINDS };
