from flow_archive_io import read_json as archive_read, files as archive_files, exists as archive_exists, stat as archive_stat
"""Dated turnover observations. Turnover is activity, never net capital inflow."""
from collections import Counter, defaultdict
from datetime import datetime, timedelta, time
from pathlib import Path
import json
import math
import re
from stock_bar_time import instant
from opportunity_queue import save_json

VERSION = 'stock-capital-activity-v1'
CLASSIFICATION_VERSION = 'tw-security-type-v2'
WINDOWS = (1, 5, 15)
HEATMAP_TYPES = {'stocks': {'stock'}, 'indices': {'etf', 'etn', 'fund', 'reit'}}
CLOSING_AUCTION = time(13, 25)
NOTICE = '成交額代表交易活躍度，不是淨流入；買賣力道為來源統計或推估，無法識別法人身份。僅供觀察，不保證獲利。'


def finite(value, minimum=0):
    try: return not isinstance(value,bool) and value is not None and math.isfinite(float(value)) and float(value)>=minimum
    except (ValueError,TypeError): return False


def instrument(row):
    """Do not classify unlabelled ordinary stocks as indices or funds."""
    symbol=str(row.get('symbol') or row.get('ticker','').split('.')[0])
    name=str(row.get('name') or '').upper()
    kind=str(row.get('security_type') or row.get('securityType') or row.get('type') or '').upper()
    if kind in ('INDEX','INDICES') or symbol.startswith('^'):return 'index'
    if kind=='01':return 'stock'
    if kind=='18':return 'fund'
    if kind in ('35','36'):return 'reit'
    if kind in ('37','38','39','40','41'):return 'etn'
    if kind in ('24','25','26','27','28','29','30','31','32','33','45','46','47'):return 'etf'
    if kind.isdigit() and kind!='00':return 'other'
    # Product names describe exposure, not legal instrument class: e.g. a
    # REIT-themed ETF remains an ETF; a financial stock may contain「基金」.
    if kind in ('REIT','REITS') or re.fullmatch(r'010\d{2}T',symbol):return 'reit'
    if kind=='ETN' or symbol.startswith('020'):return 'etn'
    if row.get('is_etf') in (True,1,'1') or kind=='ETF' or symbol.startswith('00'):return 'etf'
    if kind=='FUND':return 'fund'
    if re.fullmatch(r'\d{4}',symbol) and '存託' not in name and '特別' not in name:return 'stock'
    return 'other'


def frame_time(payload):
    text=str(payload['time']).replace(':','').zfill(6)
    return instant(f"{payload['date']}T{text[:2]}:{text[2:4]}:{text[4:6]}+08:00")


def snapshot_rejection(payload, market, now):
    """Check the provider clock against receipt time, without shifting either."""
    if not isinstance(payload, dict):
        return 'missing_snapshot'
    if payload.get('market') != market:
        return 'wrong_market'
    try:
        stamp = frame_time(payload)
    except (KeyError, TypeError, ValueError):
        return 'invalid_timestamp'
    if stamp.date() != now.date():
        return 'wrong_session_date'
    if not time(9) <= stamp.time() <= time(13, 35):
        return 'outside_session'
    if stamp > now:
        return 'future_snapshot'
    if (now - stamp).total_seconds() > 180:
        return 'expired_snapshot'
    if not isinstance(payload.get('data'), list):
        return 'invalid_rows'
    return None


def window_delta(frames, minutes):
    if not frames:return {'status':'unavailable','items':[],'reason':'尚無行情快照'}
    end=frames[-1];stamp=instant(end['event_time']);target=stamp-timedelta(minutes=minutes)
    expected_types=Counter(r['instrument_type'] for r in end['rows'].values())
    def diagnostics(items, reasons):
        # This denominator is the ending source snapshot, not the exchange roster.
        counts=Counter(r['instrument_type'] for r in items)
        return {'reason_counts':dict(reasons), 'coverage_by_type':{
            kind:{'expected':count,'valid':counts[kind],'unavailable':count-counts[kind]}
            for kind,count in sorted(expected_types.items())}}
    def unavailable(status, code, message):
        return {'status':status,'items':[],'reason':message,'expected':len(end['rows']),
                'valid':0, **diagnostics([], {code:len(end['rows'])})}
    candidates=[f for f in frames[:-1] if abs((instant(f['event_time'])-target).total_seconds())<=30]
    if not candidates:return unavailable('warming_up','missing_start','尚無完整區間起點')
    start=min(candidates,key=lambda f:abs((instant(f['event_time'])-target).total_seconds()))
    chain=[f for f in frames if start['event_time']<=f['event_time']<=end['event_time']]
    if any((instant(b['event_time'])-instant(a['event_time'])).total_seconds()>95 for a,b in zip(chain,chain[1:])):
        return unavailable('gap','snapshot_gap','快照間隔缺漏，暫停區間比較')
    members=set(chain[0]['rows'])
    for f in chain:members &= set(f['rows'])
    items=[];rejected=0;reasons=Counter()
    if len(end['rows'])>len(members):reasons['missing_member']=len(end['rows'])-len(members)
    for ticker in sorted(members):
        series=[f['rows'][ticker] for f in chain];a,b=series[0],series[-1]
        values=[r.get('trade_value') for r in series]
        # Count the first rejection once per ticker so reasons reconcile to the denominator.
        reason=('invalid_amount' if not all(finite(v) for v in values) else
                'amount_decreased' if any(float(y)<float(x) for x,y in zip(values,values[1:])) else
                'trial' if any(r.get('is_trial') for r in series) else
                'classification_changed' if len({(r['instrument_type'],r['sector']) for r in series})!=1 else None)
        if reason:
            reasons[reason]+=1;rejected+=1;continue
        items.append({**b,'ticker':ticker,'amount':float(values[-1])-float(values[0]),
                      'price_change_pct':(float(b['price'])/float(a['price'])-1)*100 if finite(a.get('price'),.000001) and finite(b.get('price'),.000001) else None})
    return {'status':'available' if items and not rejected and len(members)==len(end['rows']) else 'partial',
            'start':start['event_time'],'end':end['event_time'], 'actual_seconds':(stamp-instant(start['event_time'])).total_seconds(),
            'expected':len(end['rows']), 'valid':len(items),'rejected':rejected,
            'items':items,'reason':'同日同口徑累計成交額差分；缺漏與修正不補零',**diagnostics(items,reasons)}


def sector_summary(items, previous=()):
    groups=defaultdict(list);prior={r['ticker']:r for r in previous}
    for row in items:groups[(row['instrument_type'],row['sector'])].append(row)
    totals=defaultdict(float)
    for row in items:totals[row['instrument_type']]+=row['amount']
    # Share changes use the same complete ticker set in both periods.
    comparable=bool(items) and {r['ticker'] for r in items}==set(prior) and all(
        (r['sector'],r['instrument_type'])==(prior[r['ticker']]['sector'],prior[r['ticker']]['instrument_type']) for r in items)
    prior_totals=defaultdict(float)
    for row in previous:prior_totals[row['instrument_type']]+=row['amount']
    matched={r['ticker'] for r in items if r['ticker'] in prior and all(
        r.get(k)==prior[r['ticker']].get(k) for k in ('sector','instrument_type','market'))}
    output=[]
    for (kind,sector),rows in groups.items():
        amount=sum(r['amount'] for r in rows);total=totals[kind];share=amount/total*100 if total>0 else None
        prev_amount=sum(prior[r['ticker']]['amount'] for r in rows) if comparable else None
        prev_share=prev_amount/prior_totals[kind]*100 if comparable and prior_totals[kind]>0 else None
        ranked=sorted(rows,key=lambda r:r['amount'],reverse=True)
        current_kind=[r for r in items if r['instrument_type']==kind]
        previous_kind=[r for r in previous if r['instrument_type']==kind]
        common=[r for r in current_kind if r['ticker'] in matched]
        common_now=sum(r['amount'] for r in common)
        common_before=sum(prior[r['ticker']]['amount'] for r in common)
        coverage=min(len(common)/max(len(current_kind),1),len(common)/max(len(previous_kind),1),
            common_now/total if total else 0,common_before/prior_totals[kind] if prior_totals[kind] else 0)
        # Additional matched-universe statistic; preserve legacy full-universe
        # shares. A tiny intersection must never masquerade as sector rotation.
        comparable_share=sum(r['amount'] for r in rows if r['ticker'] in matched)/common_now*100 if common_now>0 else None
        comparable_prior=sum(prior[r['ticker']]['amount'] for r in rows if r['ticker'] in matched)/common_before*100 if common_before>0 else None
        output.append({'instrument_type':kind,'sector':sector,'amount':amount,'members':len(rows),'share_pct':share,
            'share_change_pp':share-prev_share if share is not None and prev_share is not None else None,
            'comparison_status':'same_members' if comparable else 'unavailable_members_or_history',
            'matched_share_change_pp':comparable_share-comparable_prior if coverage>=.9 and comparable_share is not None and comparable_prior is not None else None,
            'matched_coverage_pct':coverage*100,'matched_members':sum(r['ticker'] in matched for r in rows),
            'matched_comparison_status':'available' if coverage>=.9 and min(common_now,common_before)>0 else 'insufficient_coverage',
            'top1_pct':ranked[0]['amount']/amount*100 if amount>0 else None,
            'top3_pct':sum(r['amount'] for r in ranked[:3])/amount*100 if amount>0 else None,
            'rising_members':sum((r.get('price_change_pct') or 0)>0 for r in rows),
            'leaders':[{'ticker':r['ticker'],'name':r.get('name'),'amount':r['amount']} for r in ranked[:3]]})
    return sorted(output,key=lambda r:-r['amount'])


class CapitalFlowService:
    def __init__(self, folder):
        self.folder=Path(folder);self.latest={};self._frames={};self._day=None;self._tracked=None
        self._raw_frames={}
        from flow_baseline import SourceTimeBaselines
        self._baseline_service = SourceTimeBaselines(self.folder)

    def capture(self, snapshots, now, universe=()):
        from flow_storage import check_storage
        check_storage(self.folder)
        now=instant(now);day=str(now.date());members={r['ticker']:r for r in universe or []}
        errors=[]; captured={}
        rejected = {}
        for market,payload in snapshots.items():
            reason = snapshot_rejection(payload, market, now)
            if reason:
                errors.append(market)
                rejected[market] = {'reason': reason}
                if reason in ('future_snapshot', 'expired_snapshot'):
                    rejected[market]['source_minus_local_seconds'] = round((frame_time(payload)-now).total_seconds(), 3)
                continue
            try:
                stamp=frame_time(payload)
                rows={};duplicates=set()
                for raw in payload.get('data',[]):
                    if not isinstance(raw, dict):
                        raise ValueError('invalid_row')
                    ticker=raw.get('ticker')
                    if not ticker:continue
                    if ticker in rows:duplicates.add(ticker);continue
                    meta={**raw,**members.get(ticker,{})}
                    rows[ticker]={'ticker':ticker,'name':raw.get('name'),'market':market,'instrument_type':instrument(meta),
                        'sector':meta.get('sector') or '未分類','trade_value':raw.get('trade_value'),'price':raw.get('price'),
                        'trade_volume':raw.get('volume'),
                        'is_trial':raw.get('is_trial'), 'classification_source':'名冊／代碼與名稱規則', 'classification_effective_date':None}
                for ticker in duplicates:rows.pop(ticker,None)
                frame={'date':day,'market':market,'source':'fubon_snapshot','event_time':stamp.isoformat(),'available_at':now.isoformat(),
                       'volume_scope':'regular_lot_excludes_block','amount_currency':'TWD','rows':rows}
                folder=self.folder/'flow_snapshots'/day;folder.mkdir(parents=True,exist_ok=True)
                path=folder/f'{market}_{stamp:%H%M%S}.json'
                if archive_exists(path):frame=archive_read(path)
                else:save_json(path,frame)
                captured[market]=frame
            except (ValueError,TypeError,KeyError):
                errors.append(market)
                rejected[market] = {'reason': 'invalid_frame'}
        return {'frames':captured, 'errors':errors, 'rejections':rejected, 'as_of':now.isoformat()}

    def ingest(self, snapshots, now, universe=(), *, captured=None):
        now=instant(now);day=str(now.date())
        captured=captured if captured is not None else self.capture(snapshots,now,universe)
        errors=captured['errors']
        if self._day!=day:self._frames={};self._raw_frames.clear();self._day=day;self._tracked=None
        # Reload persisted raw observations: analysis may skip a queued revision,
        # but source captures between analysed revisions must remain in the chain.
        folder=self.folder/'flow_snapshots'/day
        for market in captured['frames']:
            paths=[p for p in archive_files(folder,market+'_*.json')
                   if p.stem.split('_')[-1]<=now.strftime('%H%M%S')][-36:]
            previous=self._raw_frames.get(market,{})
            current={}
            for path in paths:
                stat=archive_stat(path)
                key=(path,stat.st_mtime_ns,stat.st_size,stat.st_ino)
                # Archives are immutable once published. Keep only the exact
                # working window and reload any separately published revision.
                current[key]=previous[key] if key in previous else archive_read(path)
            self._raw_frames[market]=current
            history=current.values()
            self._frames[market]=[f for f in history if instant(f['event_time'])<=now and instant(f['available_at'])<=now]
        windows={}
        healthy={m:f for m,f in self._frames.items() if f and 0<=(now-instant(f[-1]['event_time'])).total_seconds()<=180 and m not in errors}
        aligned=len(healthy)==2 and abs((instant(healthy['TSE'][-1]['event_time'])-instant(healthy['OTC'][-1]['event_time'])).total_seconds())<=30
        for length in WINDOWS:
            parts={m:window_delta(f,length) for m,f in healthy.items()}
            items=[r for part in parts.values() for r in part['items']]
            previous=[]
            for m,frames in healthy.items():
                cutoff=instant(frames[-1]['event_time'])-timedelta(minutes=length)
                prior_frames=[f for f in frames if instant(f['event_time'])<=cutoff]
                previous.extend(window_delta(prior_frames,length)['items'])
            ready=aligned and all(p['status']=='available' for p in parts.values())
            gaps=any(p['status']=='gap' for p in parts.values())
            windows[str(length)]={'status':'available' if ready else 'partial' if items else 'unavailable' if errors or gaps else 'warming_up',
                'reason_code':'source_unavailable' if errors else 'snapshot_gap' if gaps else 'interval_pending' if not items else None,
                'items':sorted(items,key=lambda r:-r['amount']), 'sectors':sector_summary(items,previous) if aligned else [],
                'market_windows':{m:{k:v for k,v in p.items() if k!='items'} for m,p in parts.items()},
                'valid':len(items),'expected':sum(p.get('expected',0) for p in parts.values()),
                'unknown_sector_amount':sum(r['amount'] for r in items if r['sector']=='未分類'),
                'cross_market_aligned':aligned}
        result={'version':VERSION,'classification_version':CLASSIFICATION_VERSION,'date':day,'as_of':now.isoformat(),'source_cutoffs':{m:f[-1]['event_time'] for m,f in healthy.items()},
                'status':'available' if windows['1']['status']=='available' else 'partial', 'windows':windows,'source_errors':errors,'notice':NOTICE}
        result['source_rejections'] = captured.get('rejections', {})
        self._baselines(result)
        self.latest=result
        from flow_review import archive_frame
        archive_frame(self.folder,day,f'{now:%H%M}.json',result)
        save_json(self.folder/'capital_flow'/'latest.json',result)
        # Compact dated summaries keep report reads bounded; full constituent
        # observations remain separate evidence, never replaced by a narrative.
        review={'as_of':result['as_of'],'source_cutoffs':result['source_cutoffs'],'classification_version':CLASSIFICATION_VERSION,'windows':{}}
        for window,data in windows.items():
            review['windows'][window]={k:data[k] for k in ('status','valid','expected','cross_market_aligned')}
            review['windows'][window]['sectors']=[r for r in data['sectors'] if r['instrument_type']=='stock']
            review['windows'][window]['all_sectors']=data['sectors']
            from stock_minute_dataset import digest
            review['windows'][window]['stock_cohort_hash']=digest(sorted((r['ticker'],r['sector'],r['market']) for r in data['items'] if r['instrument_type']=='stock'))
            review['windows'][window]['leaders']=[{k:r.get(k) for k in ('ticker','name','price','price_change_pct','amount','same_time_history','classification_source','classification_effective_date')} for r in data['items'] if r['instrument_type']=='stock'][:10]
        if self._tracked is None:
            self._tracked=set()
            for path in archive_files(self.folder/'flow_daily'/day):
                old=archive_read(path)
                if instant(old['as_of'])>now:continue
                self._tracked.update(r['ticker'] for r in old.get('windows',{}).get('5',{}).get('leaders',[]))
                self._tracked.update(old.get('tracked_prices',{}))
        self._tracked.update(r['ticker'] for r in review['windows']['5']['leaders'])
        activity_path=self.folder/'flow_activity'/f'signals_{day}.json'
        if activity_path.exists():
            self._tracked.update(r['ticker'] for r in json.loads(activity_path.read_text(encoding='utf-8')).get('signals',[]) if instant(r['confirmed_at'])<=now)
        # Keep following valid quotes after leaving the turnover top ten.
        review['tracked_prices']={t:{'price':r['price'],'source_at':frames[-1]['event_time']}
            for frames in healthy.values() for t,r in frames[-1]['rows'].items()
            if t in self._tracked and r['instrument_type']=='stock' and not r.get('is_trial') and finite(r.get('price'),.000001)}
        archive_frame(self.folder,day,f'{now:%H%M}.json',review,category='flow_daily')
        return result

    def daily_review(self, day, cutoff):
        limit=instant(cutoff);frames=[]
        for path in archive_files(self.folder/'flow_daily'/day):
            row=archive_read(path)
            if instant(row['as_of'])<=limit and all(instant(t)<=limit for t in row.get('source_cutoffs',{}).values()):frames.append(row)
        if not frames:return {'status':'unavailable','date':day,'notice':NOTICE,'reason':'沒有截止前的股票成交額封存，不推測資金撤退。'}
        usable=[f for f in frames if f['windows'].get('5',{}).get('sectors')]
        first={};prices={};last=usable[-1] if usable else frames[-1];latest=last['windows'].get('5',{})
        for frame in frames:
            for row in frame['windows'].get('5',{}).get('leaders',[]):
                first.setdefault(row['ticker'],{'ticker':row['ticker'],'name':row.get('name'),'first_seen_at':frame['as_of'],'first_price':row.get('price')})
                if finite(row.get('price'),.000001):prices[row['ticker']]={'price':row['price'],'source_at':frame.get('source_cutoffs',{}).get('OTC' if row['ticker'].endswith('.TWO') else 'TSE',frame['as_of'])}
            for ticker,price in frame.get('tracked_prices',{}).items():
                if price.get('source_at') and instant(price['source_at'])<=limit and finite(price.get('price'),.000001):prices[ticker]=price
        latest_leaders={r['ticker']:r for r in latest.get('leaders',[])}
        for ticker,row in first.items():
            end=latest_leaders.get(ticker)
            row['latest_leader']=end is not None
            price=prices.get(ticker,{})
            row['latest_price_at']=price.get('source_at');row['latest_price']=price.get('price')
            row['observed_price_change_pct']=(price['price']/row['first_price']-1)*100 if finite(price.get('price'),.000001) and finite(row['first_price'],.000001) else None
            row['status']='仍在末次前十名' if end else '末次未在前十名，不能據此判定走弱'
        from flow_daily_review import session_summary,activity_summary
        return {'status':latest.get('status','unavailable'),'date':day,'as_of':last['as_of'],'source_cutoffs':last['source_cutoffs'],
                'session_summary':session_summary(frames,day,limit),'abnormal_activity':activity_summary(self.folder,day,limit,prices),
                'latest_collection_at':frames[-1]['as_of'],'latest_collection_status':frames[-1]['windows'].get('5',{}).get('status'),
                'closing_status':'close_observed' if len(last['source_cutoffs'])==2 and all(instant(t).time().replace(tzinfo=None)>=time(13,30) for t in last['source_cutoffs'].values()) else 'not_yet_verified',
                'sample_count':len(frames),'valid':latest.get('valid'),'expected':latest.get('expected'),
                'window_minutes':5,'sectors':latest.get('sectors',[]),'leaders':list(first.values()),'notice':NOTICE,
                'classification_note':'分類依名冊／代碼與名稱規則；生效日期未驗證。',
                'scope_note':'涵蓋數為混合商品來源樣本；下列產業與領先股僅普通股。首見是本系統採樣首見，不代表當日最早。'}

    def _baselines(self, result):
        self._baseline_service.enrich(result)

    def _heatmap_before_auction(self, latest, files, window, group):
        def usable(frame):
            return any(row.get('instrument_type') in HEATMAP_TYPES[group] and row.get('amount', 0) > 0
                       for row in frame.get('windows', {}).get(window, {}).get('items', ()))

        part = latest.get('windows', {}).get(window, {})
        if (instant(latest['as_of']).time() < CLOSING_AUCTION or usable(latest)
                or not any(m.get('reason_counts', {}).get('trial') for m in part.get('market_windows', {}).values())):
            return latest

        # Keep both exchanges on the same archived frame. Limit the search to
        # the final half hour before the auction, including compressed frames.
        for path in files:
            if not '1255' <= path.stem < '1325':
                continue
            frame = archive_read(path)
            clocks = frame.get('source_cutoffs', {})
            if (set(clocks) == {'TSE', 'OTC'} and instant(frame['as_of']).time() < CLOSING_AUCTION
                    and all(instant(stamp).time() < CLOSING_AUCTION for stamp in clocks.values()) and usable(frame)):
                return {**frame, 'heatmap_fallback': {'reason': 'closing_auction', 'latest_as_of': latest['as_of']}}
        return latest

    def snapshot(self, day=None, cutoff=None, *, heatmap_window=None, heatmap_group=None):
        now=instant(datetime.now().astimezone());day=day or str(now.date())
        limit=instant(cutoff) if cutoff else now
        files=list(reversed(archive_files(self.folder/'capital_flow'/day)))
        for path in files:
            value=archive_read(path)
            if instant(value['as_of'])<=limit:
                if cutoff is None and heatmap_window and heatmap_group in HEATMAP_TYPES:
                    value=self._heatmap_before_auction(value,files,heatmap_window,heatmap_group)
                stamp=instant(value['as_of'])
                value['stale']=bool(value.get('heatmap_fallback')) or (now-stamp).total_seconds()>180
                events=self.folder/'flow_activity'/f'signals_{day}.json'
                value['abnormal_activity']=[]
                if events.exists():
                    value['abnormal_activity']=[r for r in json.loads(events.read_text(encoding='utf-8')).get('signals',[])
                        if instant(r['confirmed_at'])<=(stamp if value.get('heatmap_fallback') else limit)][-30:]
                return value
        return {'status':'unavailable','date':day,'windows':{},'notice':NOTICE,'reason':'尚無截止前封存資料'}
