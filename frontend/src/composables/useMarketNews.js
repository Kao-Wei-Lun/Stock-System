import { reactive, ref } from 'vue';
import { fetchWithPolicy } from '../utils/requestPolicy';

export async function marketRequest(path, options = {}) {
  const base = (import.meta.env.VITE_API_BASE || '').replace(/\/$/, '');
  const response = await fetchWithPolicy(`${base}/api/intelligence/${path}`, options, { timeoutMs: 15000 });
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
  let activeLoad = null;
  let controller = null;
  function params(kind, filters, cursor = 0) {
    const p = new URLSearchParams({ kind, limit: '18', upcoming_only: String(kind === 'event'), ...filters, cursor: String(cursor) });
    for (const [key, value] of [...p]) if (value === '' || value === 'undefined') p.delete(key);
    return p;
  }
  function load(filters = {}) {
    const key = JSON.stringify(filters);
    if (activeLoad?.key === key) return activeLoad.promise;
    controller?.abort();
    controller = new AbortController();
    const promise = loadPanels(filters, controller.signal);
    const entry = {key, promise};
    activeLoad = entry;
    promise.finally(() => { if (activeLoad === entry) activeLoad = null; });
    return promise;
  }
  async function loadPanels(filters = {}, signal) {
    const ticket = ++generation;
    const changed = JSON.stringify(filters) !== currentKey;
    currentKey = JSON.stringify(filters); lastFilters = { ...filters };
    // Independent commits let one panel fail without hiding other responses.
    await Promise.all(kinds.map(async kind => {
      const panel = panels[kind];
      if (changed) Object.assign(panel, { items: [], total: 0, assessment_counts: {}, next_cursor: null, loaded: false });
      panel.loading = true; panel.error = '';
      try {
        const data = await request(`overview?${params(kind, filters)}`, {signal});
        if (ticket !== generation) return;
        Object.assign(panel, { items: data.items || [], total: data.total || 0, assessment_counts: data.assessment_counts || {}, next_cursor: data.next_cursor, loaded: true });
        health.value = data;
      } catch (error) {
        if (ticket === generation) panel.error = error.message || '暫時無法讀取';
      } finally {
        if (ticket === generation) panel.loading = false;
      }
    }));
  }
  async function more(kind) {
    const panel = panels[kind];
    if (panel.loading || panel.next_cursor == null) return;
    const ticket = generation; panel.loading = true;
    try {
      const data = await request(`overview?${params(kind, lastFilters, panel.next_cursor)}`);
      if (ticket !== generation) return;
      const known = new Set(panel.items.map(i => i.item_id));
      panel.items.push(...(data.items || []).filter(i => !known.has(i.item_id)));
      panel.next_cursor = data.next_cursor; panel.error = '';
    } catch (error) { if (ticket === generation) panel.error = error.message; }
    finally { if (ticket === generation) panel.loading = false; }
  }
  async function refresh(filters) {
    refreshError.value = '';
    try { await request('refresh', { method: 'POST' }); await load(filters); }
    catch (error) { refreshError.value = error.message; }
  }
  function dispose() { generation++; controller?.abort(); }
  return { panels, health, refreshError, load, more, refresh, dispose };
}
