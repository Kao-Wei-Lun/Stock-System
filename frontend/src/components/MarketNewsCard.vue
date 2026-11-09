<template>
  <article class="market-item" :class="{ scheduled: item.kind === 'event' }">
    <div class="item-top"><span>{{ sourceLabel || item.source }}</span><span class="importance" :class="item.importance">{{ importanceLabels[item.importance] || '未評級' }}</span></div>
    <a v-if="safeUrl" class="headline" :href="safeUrl" target="_blank" rel="noopener noreferrer">{{ item.title }} <span aria-hidden="true">↗</span></a>
    <h4 v-else class="headline">{{ item.title }}</h4>
    <div class="timestamp" v-if="item.kind === 'event'">{{ item.event_date }} · {{ item.event_time ? formatTime(item.event_time) : '時刻未定' }}<span v-if="!item.event_time && item.original_timezone">（{{ item.original_timezone }}）</span></div>
    <div class="timestamp" v-else>{{ item.published_at ? `發布 ${formatTime(item.published_at)}` : '來源未提供發布時間' }}</div>
    <p v-if="item.summary">{{ item.summary }}</p>
    <div class="entity-list"><button v-for="entity in item.entities" :key="entity.id || entity.ticker" @click="$emit('open-ticker', entity.ticker)">{{ entity.name }} <span>{{ entity.ticker }}</span></button></div>
    <div class="item-bottom"><span>{{ relationLabels[item.selected_relation] || (item.entities?.length ? '直接關聯' : '市場背景') }}</span><span>{{ item.source_class === 'official' ? '官方來源' : '來源署名' }}</span><span>價量待確認</span></div>
    <small v-if="item.relation_reason" class="relation-reason">{{ item.relation_reason }}</small>
    <details class="provenance"><summary>資料時間與版本</summary><p>實際取得 {{ formatTime(item.available_at) }} · 版本 {{ item.revision?.slice(0, 10) || '未提供' }}</p><p v-if="item.original_date">原始日期 {{ item.original_date }} · {{ item.original_timezone }}</p><p>新聞與事件僅供觀察；需核對價量、風險及後續表現。</p><a v-for="source in item.other_sources" :key="source.source" :href="source.url" target="_blank" rel="noopener noreferrer">其他來源 {{ source.source }}</a></details>
    <button v-if="item.kind === 'event'" class="reminder" @click="$emit('create-alert', item)">＋ 建立事件提醒</button>
  </article>
</template>
<script setup>
import { computed } from 'vue';
const props = defineProps({ item: { type: Object, required: true }, sourceLabel: { type: String, default: '' } });
defineEmits(['open-ticker','create-alert']);
const importanceLabels = { high:'高重要度', medium:'中重要度', low:'低重要度', unrated:'未評級' };
const relationLabels = { direct:'直接關聯', family:'商品家族 · 間接', market_context:'市場背景 · 間接' };
const safeUrl = computed(() => /^https?:\/\//i.test(props.item.url || '') ? props.item.url : '');
function formatTime(value) { if (!value) return '未提供'; return new Date(value).toLocaleString('zh-TW',{timeZone:'Asia/Taipei',hour12:false}); }
</script>
<style scoped>
.market-item{padding:18px;background:#101b25;border:1px solid #243543;border-radius:14px;min-width:0;display:flex;flex-direction:column;gap:10px}.scheduled{border-left:3px solid #5dcfbd}.item-top,.item-bottom{display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;font-size:11px;color:#a8bccd}.importance{padding:3px 7px;background:#253340;border-radius:5px}.importance.high{color:#ffd495;background:#453929}.headline{font-size:15px;line-height:1.65;font-weight:600;color:#edf4fa;text-decoration:none;overflow-wrap:anywhere}.headline:hover{color:#83d8f3}.headline span{font-size:12px;color:#84a6b9}.timestamp,.relation-reason{font-size:11px;color:#a8bccd}.market-item p{font-size:12px;line-height:1.7;color:#b6c8d6;margin:0}.entity-list{display:flex;gap:6px;flex-wrap:wrap}.entity-list button,.reminder{border:1px solid #345064;background:#172d3a;color:#b8e4f5;border-radius:6px;padding:6px 9px;cursor:pointer;font-size:11px}.entity-list span{color:#95afc2;margin-left:4px}.item-bottom{justify-content:flex-start;margin-top:auto}.item-bottom span{border:1px solid #2d404f;padding:3px 6px;border-radius:5px}.provenance{font-size:11px;color:#91a9bc;line-height:1.7}.provenance summary{cursor:pointer}.provenance p{margin-top:5px;font-size:11px}.provenance a{color:#92d7ed}.reminder{align-self:flex-start}
</style>
