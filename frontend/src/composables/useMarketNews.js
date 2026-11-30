import { reactive, ref } from 'vue';
import { fetchWithPolicy } from '../utils/requestPolicy';

export async function marketRequest(path, options = {}) {
  const base = (import.meta.env.VITE_API_BASE || '').replace(/\/$/, '');
  const response = await fetchWithPolicy(`${base}/api/intelligence/${path}`, options, { timeoutMs: 15000 });
  if (response.status === 503) throw new Error('市場新聞與事件讀取繁忙，請稍後再試');
  if (!response.ok) throw new Error(`資料讀取失敗（HTTP ${response.status}）`);
  return response.json();
}

export function createMarketNews(request = marketRequest) {
  const kinds = ['news', 'announcement', 'release', 'event'];
  const panels = reactive(Object.fromEntries(kinds.map(k => [k, { items: [], total: 0, assessment_counts: {}, next_cursor: null, loading: false, error: '', loaded: false }])));
  const health = ref(null);
  const refreshError = ref('');
  let generation = 0;
  let currentKey = '';
  let lastFilters = {};
  const activeLoads = new Map();
  let controller = null;
  function params(kind, filters, cursor = 0) {
    const p = new URLSearchParams({ kind, limit: '18', upcoming_only: String(kind === 'event'), ...filters, cursor: String(cursor) });
    for (const [key, value] of [...p]) if (value === '' || value === 'undefined') p.delete(key);
    return p;
  }
  function load(filters = {}, kind = 'news', { cached = false } = {}) {
    const key = JSON.stringify(filters);
    if (key !== currentKey || !controller) {
      generation++;
      controller?.abort();
      controller = new AbortController();
      activeLoads.clear();
      currentKey = key;
      lastFilters = { ...filters };
      for (const panel of Object.values(panels)) {
        Object.assign(panel, { items: [], total: 0, assessment_counts: {}, next_cursor: null, loaded: false, error: '', loading: false });
      }
    }
    if (activeLoads.has(kind)) return activeLoads.get(kind);
    const panel = panels[kind];
    if (panel.loading || (cached && panel.loaded && !panel.error)) return Promise.resolve();
    const promise = loadPanel(kind, panel, generation, controller.signal);
    activeLoads.set(kind, promise);
    promise.finally(() => { if (activeLoads.get(kind) === promise) activeLoads.delete(kind); });
    return promise;
  }
  async function loadPanel(kind, panel, ticket, signal) {
    panel.loading = true;
    panel.error = '';
    try {
      const data = await request(`overview?${params(kind, lastFilters)}`, { signal });
      if (ticket !== generation) return;
      Object.assign(panel, { items: data.items || [], total: data.total || 0, assessment_counts: data.assessment_counts || {},
        next_cursor: data.next_cursor, loaded: true });
      health.value = data;
    } catch (error) {
      if (ticket === generation) panel.error = error.message || '暫時無法讀取';
    } finally {
      if (ticket === generation) panel.loading = false;
    }
  }
  async function more(kind) {
    const panel = panels[kind];
    if (panel.loading || panel.next_cursor == null) return;
    const ticket = generation; panel.loading = true;
    try {
      const data = await request(`overview?${params(kind, lastFilters, panel.next_cursor)}`, { signal: controller.signal });
      if (ticket !== generation) return;
      const known = new Set(panel.items.map(i => i.item_id));
      panel.items.push(...(data.items || []).filter(i => !known.has(i.item_id)));
      panel.next_cursor = data.next_cursor; panel.error = '';
    } catch (error) { if (ticket === generation) panel.error = error.message; }
    finally { if (ticket === generation) panel.loading = false; }
  }
  async function refresh(filters, kind) {
    refreshError.value = '';
    try { await request('refresh', { method: 'POST' }); await load(filters, kind); }
    catch (error) { refreshError.value = error.message; }
  }
  function dispose() { generation++; controller?.abort(); }
  return { panels, health, refreshError, load, more, refresh, dispose };
}
