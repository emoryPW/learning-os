import { describe, expect, it } from 'vitest';
import { formatDuration, formatEffort, formatMinutes, secondsToMinutes, sumSecondsToMinutes } from './format';

describe('formatDuration', () => {
  it('formats hours and minutes', () => {
    expect(formatDuration(5400)).toBe('1小时30分');
    expect(formatDuration(45 * 60)).toBe('45分');
    expect(formatDuration(0)).toBe('0分');
    expect(formatDuration(500 * 60)).toBe('8小时20分');
    expect(formatDuration(3 * 3600)).toBe('3小时');
  });

  it('rounds once to the nearest minute', () => {
    expect(formatDuration(29)).toBe('0分');
    expect(formatDuration(30)).toBe('1分');
    expect(formatDuration(59 * 60 + 40)).toBe('1小时');
  });

  it('is safe for non-finite input and shows negatives explicitly', () => {
    expect(formatDuration(Number.NaN)).toBe('0分');
    expect(formatDuration(Number.POSITIVE_INFINITY)).toBe('0分');
    expect(formatDuration(-90 * 60)).toBe('-1小时30分');
  });

  it('formatMinutes matches formatDuration', () => {
    expect(formatMinutes(90)).toBe('1小时30分');
    expect(formatMinutes(2100)).toBe('35小时');
  });
});

describe('sum-then-round', () => {
  it('does not accumulate per-segment rounding error', () => {
    const segments = Array.from({ length: 6 }, () => 20); // six 20-second segments = 2 minutes
    const roundEach = segments.reduce((acc, s) => acc + secondsToMinutes(s), 0);
    expect(roundEach).toBe(0);
    expect(sumSecondsToMinutes(segments)).toBe(2);
  });

  it('ignores non-finite values instead of poisoning the total', () => {
    expect(sumSecondsToMinutes([60, Number.NaN, 120])).toBe(3);
    expect(sumSecondsToMinutes([])).toBe(0);
  });
});

describe('formatEffort', () => {
  it('labels weighted effort as effort minutes', () => {
    // 90 deep + 120 normal + 60 low = 165 effort minutes
    const effortSeconds = (90 * 1.0 + 120 * 0.5 + 60 * 0.25) * 60;
    expect(formatEffort(effortSeconds)).toBe('165 effort 分钟');
    expect(formatEffort(effortSeconds, { unit: false })).toBe('165');
    expect(formatEffort(0)).toBe('0 effort 分钟');
  });
});
