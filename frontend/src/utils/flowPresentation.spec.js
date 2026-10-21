import {describe,it,expect} from 'vitest';
import {activityView,freshAt} from './flowPresentation';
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
});
