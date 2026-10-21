import {describe,it,expect} from 'vitest';
import {activityView,freshAt,pressureView} from './flowPresentation';
describe('activity evidence',()=>{
  const row={same_time_history:{status:'available',sample_count:5,median_amount:300000,ratio:4}};
  it('requires liquidity and five days, even when a ratio is supplied',()=>{
    expect(activityView(row).known).toBe(true);
    expect(activityView({same_time_history:{...row.same_time_history,sample_count:4}}).known).toBe(false);
    expect(activityView({same_time_history:{...row.same_time_history,median_amount:100}}).known).toBe(false);
    expect(activityView({same_time_history:{...row.same_time_history,ratio:null}}).known).toBe(false);
    expect(activityView(row,true).known).toBe(false);
  });
  it('keeps zero distinct from missing and bounds tile area',()=>{
    expect(activityView({same_time_history:{...row.same_time_history,ratio:0}}).label).toBe('0.00 倍');
    expect(activityView({same_time_history:{...row.same_time_history,ratio:1000}}).size).toBe(8);
    expect(freshAt('2030-01-01T00:00:00Z',Date.parse('2026-01-01T00:00:00Z'),180)).toBe(false);
  });
  it('expires directional labels and does not imply 15-minute pressure',()=>{
    const now=Date.now(),stamp=new Date(now).toISOString();
    const row={windows:{'5':{pressure:{status:'available',label:'買方主動偏高',basis:'來源內外盤量',imbalance_pct:50,end:stamp}}}};
    expect(pressureView(row,'5',stamp,now).known).toBe(true);
    expect(pressureView(row,'5',stamp,now+11000).label).toBe('買賣力道已過期');
    expect(pressureView(row,'15',stamp,now).known).toBe(false);
  });
});
