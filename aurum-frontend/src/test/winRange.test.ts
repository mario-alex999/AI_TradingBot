import { describe, expect, it } from 'vitest';
import { winRange, winRangeLabel } from '@/utils/winRange';

describe('winRange', () => {
  it('gives the Wilson 95% range', () => {
    expect(winRange(16, 58)).toEqual({ low: 18, high: 40 });
    expect(winRange(0, 0)).toBeNull();
  });
  it('is wide on few trades', () => {
    const r = winRange(1, 3)!;
    expect(r.low).toBeLessThan(10);
    expect(r.high).toBeGreaterThan(75);
  });
  it('labels a percentage with its trade count', () => {
    expect(winRangeLabel(28, 58)).toBe('18–40%');
    expect(winRangeLabel(null, 10)).toBeNull();
    expect(winRangeLabel(50, 0)).toBeNull();
  });
});
