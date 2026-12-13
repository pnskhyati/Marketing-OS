/**
 * Client for the workspace-scoped record APIs (campaigns, content assets, scheduled posts).
 * Data lives on the server for the signed-in workspace — nothing is kept in browser storage.
 * Every call throws on failure so callers only report success after the server confirmed it.
 */
const API_BASE = import.meta.env.VITE_API_URL || '';

async function request<T>(method: string, url: string, body?: unknown): Promise<T> {
  let res: Response;
  try {
    res = await fetch(`${API_BASE}${url}`, {
      method,
      credentials: 'include',
      headers: body === undefined ? undefined : { 'Content-Type': 'application/json' },
      body: body === undefined ? undefined : JSON.stringify(body),
    });
  } catch {
    throw new Error('Could not reach the server. Check your connection and try again.');
  }
  const json = await res.json().catch(() => ({}));
  if (res.status === 401) throw new Error('Your session expired — sign in again.');
  if (!res.ok || !json.success) throw new Error(json.error || `Request failed (${res.status})`);
  return json.data as T;
}

export interface RecordsApi<T extends { id: string }> {
  list(): Promise<T[]>;
  create(item: Omit<T, 'id'> | T): Promise<T>;
  update(item: T): Promise<T>;
  remove(id: string): Promise<void>;
}

function crud<T extends { id: string }>(route: string): RecordsApi<T> {
  return {
    list: () => request<T[]>('GET', route),
    create: (item) => request<T>('POST', route, item),
    update: (item) => request<T>('PUT', `${route}/${encodeURIComponent(item.id)}`, item),
    remove: async (id) => {
      await request<unknown>('DELETE', `${route}/${encodeURIComponent(id)}`);
    },
  };
}

import type { Campaign, GeneratedAsset, ScheduledPost } from '../../types';

export const campaignsApi = crud<Campaign>('/api/campaigns');
export const contentAssetsApi = crud<GeneratedAsset>('/api/content/assets');
export const scheduledPostsApi = crud<ScheduledPost>('/api/content/scheduled-posts');
