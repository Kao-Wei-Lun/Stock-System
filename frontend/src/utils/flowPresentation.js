// Observation thresholds, not a trading recommendation or cash-flow estimate.
export const ACTIVITY_MIN_BASE = 200000;
export const finiteNumber = v => v != null && v !== '' && Number.isFinite(Number(v));
export const freshAt = (stamp, now, seconds) => !!stamp && Number.isFinite(Date.parse(stamp)) && now-Date.parse(stamp)>=0 && now-Date.parse(stamp)<=seconds*1000;
export function activityView(row, stale = false) {
  const h=row.same_time_history || {};
  if(stale) return {known:false,label:'歷史快照',color:'#454b59',size:0.3};
  if(h.status==='zero_baseline') return {known:false,label:'歷史基準為零',color:'#454b59',size:0.3};
  if(h.status!=='available' || h.sample_count<5 || !finiteNumber(h.ratio))
    return {known:false,label:`基準不足 ${h.sample_count || 0}/5 天`,color:'#454b59',size:0.3};
  if(!finiteNumber(h.median_amount) || h.median_amount<ACTIVITY_MIN_BASE)
    return {known:false,label:'歷史流動性不足',color:'#454b59',size:0.3};
  const ratio=Number(h.ratio);
  return {known:true,ratio,label:`${ratio.toFixed(2)} 倍`,size:Math.max(.3,Math.min(ratio,8)),
    color:ratio>=4?'#a65bef':ratio>=2?'#6e58c7':ratio>=1?'#3979a8':'#294257'};
}
export const exclusionText = values => Object.entries(values || {}).map(([k,v])=>`${({missing_archive:'缺少封存',gap_or_unavailable:'區間缺口',source_time_mismatch:'來源時刻不符',duration_mismatch:'區間長度不符',classification_changed:'分類變更',missing_ticker:'缺少標的',invalid_amount:'成交額無效',invalid_archive:'封存無效',invalid_date:'日期不符'})[k] || k} ${v} 天`).join('、') || '無排除紀錄';
export function pressureView(item, window, asOf, now) {
  const p=item?.windows?.[window]?.pressure;
  if(!freshAt(asOf,now,10) || !p || p.status!=='available' || !freshAt(p.end,now,10) || !finiteNumber(p.imbalance_pct))
    return {label:p?.status==='available' ? '買賣力道已過期' : p?.label || '買賣力道未知',color:'#454b59',known:false};
  return {known:true,label:`${p.label} ${Number(p.imbalance_pct).toFixed(1)}%`,basis:p.basis,
    color:p.imbalance_pct>=20?'#b44d61':p.imbalance_pct<=-20?'#218879':'#59677d'};
}

export function pressureReason(item, window, asOf, now) {
  if (!item) return '未納入串流訂閱';
  if (item.status === 'awaiting_subscription') return '等待訂閱成交資料';
  if (!freshAt(asOf, now, 10)) return '串流快照已過期';
  const period = item.windows?.[window];
  const pressure = pressureView(item, window, asOf, now);
  if (pressure.known) return pressure.label;
  return period?.reason || (period?.volume === 0 ? '區間沒有新增成交' : pressure.label);
}
