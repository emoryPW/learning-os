import { describe, expect, it } from 'vitest';
import {
  addDays,
  daysBetween,
  formatDateZh,
  hhmmToMinutes,
  isoWeekDates,
  isValidDateStr,
  isValidHHMM,
  minutesOfDayInTz,
  minutesToHHMM,
  timeInTz,
  todayInTz,
  weekdayIndex,
  weekdayLabelZh,
  weekStart,
} from './time';

describe('todayInTz', () => {
  it('uses the explicit IANA zone, not the machine zone', () => {
    const instant = new Date('2026-06-15T03:30:00Z');
    expect(todayInTz('America/Chicago', instant)).toBe('2026-06-14');
    expect(todayInTz('Asia/Tokyo', instant)).toBe('2026-06-15');
    expect(todayInTz(undefined, instant)).toBe('2026-06-14');
  });

  it('handles the fall-back day 2026-11-01 (25 hours in America/Chicago)', () => {
    expect(todayInTz('America/Chicago', new Date('2026-11-01T04:59:59Z'))).toBe('2026-10-31');
    expect(todayInTz('America/Chicago', new Date('2026-11-01T05:00:00Z'))).toBe('2026-11-01');
    // 06:30Z is 01:30 CST (second occurrence of 01:30), still Nov 1
    expect(todayInTz('America/Chicago', new Date('2026-11-01T06:30:00Z'))).toBe('2026-11-01');
    expect(todayInTz('America/Chicago', new Date('2026-11-02T05:59:59Z'))).toBe('2026-11-01');
    expect(todayInTz('America/Chicago', new Date('2026-11-02T06:00:00Z'))).toBe('2026-11-02');
  });

  it('handles the spring-forward day 2027-03-14 (23 hours in America/Chicago)', () => {
    expect(todayInTz('America/Chicago', new Date('2027-03-14T05:59:59Z'))).toBe('2027-03-13');
    expect(todayInTz('America/Chicago', new Date('2027-03-14T06:00:00Z'))).toBe('2027-03-14');
    expect(todayInTz('America/Chicago', new Date('2027-03-15T04:59:59Z'))).toBe('2027-03-14');
    expect(todayInTz('America/Chicago', new Date('2027-03-15T05:00:00Z'))).toBe('2027-03-15');
  });

  it('rejects invalid instants instead of returning garbage', () => {
    expect(() => todayInTz('America/Chicago', 'not a date')).toThrow(RangeError);
  });
});

describe('timeInTz / minutesOfDayInTz', () => {
  it('does not use a fixed UTC offset', () => {
    expect(timeInTz('2026-07-01T14:00:00Z', 'America/Chicago')).toBe('09:00');
    expect(timeInTz('2026-12-01T15:00:00Z', 'America/Chicago')).toBe('09:00');
    expect(minutesOfDayInTz('2026-12-01T15:00:00Z', 'America/Chicago')).toBe(540);
  });

  it('shows midnight as 00:00, never 24:00', () => {
    expect(timeInTz('2026-07-01T05:00:00Z', 'America/Chicago')).toBe('00:00');
  });

  it('spring forward skips 02:00-03:00 local', () => {
    expect(timeInTz('2027-03-14T07:59:00Z', 'America/Chicago')).toBe('01:59');
    expect(timeInTz('2027-03-14T08:00:00Z', 'America/Chicago')).toBe('03:00');
  });

  it('fall back repeats 01:00-02:00 local', () => {
    expect(timeInTz('2026-11-01T06:30:00Z', 'America/Chicago')).toBe('01:30');
    expect(timeInTz('2026-11-01T07:30:00Z', 'America/Chicago')).toBe('01:30');
  });
});

describe('calendar arithmetic', () => {
  it('addDays crosses month, year and leap boundaries', () => {
    expect(addDays('2026-12-31', 1)).toBe('2027-01-01');
    expect(addDays('2027-03-01', -1)).toBe('2027-02-28');
    expect(addDays('2028-02-28', 1)).toBe('2028-02-29');
    expect(addDays('2026-01-01', 0)).toBe('2026-01-01');
  });

  it('addDays is not affected by DST transitions', () => {
    expect(addDays('2026-11-01', 1)).toBe('2026-11-02');
    expect(addDays('2026-10-31', 2)).toBe('2026-11-02');
    expect(addDays('2027-03-13', 1)).toBe('2027-03-14');
    expect(addDays('2027-03-14', 1)).toBe('2027-03-15');
    expect(addDays('2027-03-14', -1)).toBe('2027-03-13');
  });

  it('daysBetween counts calendar days over DST changes', () => {
    expect(daysBetween('2026-11-01', '2026-11-02')).toBe(1);
    expect(daysBetween('2027-03-13', '2027-03-15')).toBe(2);
    expect(daysBetween('2027-03-15', '2027-03-13')).toBe(-2);
    expect(daysBetween('2026-01-01', '2027-01-01')).toBe(365);
  });

  it('rejects malformed and impossible dates', () => {
    expect(() => addDays('2026-02-30', 1)).toThrow(RangeError);
    expect(() => addDays('2026-2-3', 1)).toThrow(RangeError);
    expect(() => addDays('2026-01-01', 1.5)).toThrow(RangeError);
    expect(isValidDateStr('2026-02-29')).toBe(false);
    expect(isValidDateStr('2028-02-29')).toBe(true);
    expect(isValidDateStr('20260101')).toBe(false);
  });
});

describe('weeks start on Monday', () => {
  it('weekdayIndex is 0=Mon..6=Sun', () => {
    expect(weekdayIndex('2027-01-04')).toBe(0);
    expect(weekdayIndex('2027-01-06')).toBe(2);
    expect(weekdayIndex('2027-01-10')).toBe(6);
    expect(weekdayIndex('2026-11-01')).toBe(6);
    expect(weekdayIndex('2027-03-14')).toBe(6);
  });

  it('weekStart returns the Monday of the week', () => {
    expect(weekStart('2027-01-04')).toBe('2027-01-04');
    expect(weekStart('2027-01-10')).toBe('2027-01-04');
    expect(weekStart('2027-01-11')).toBe('2027-01-11');
    expect(weekStart('2026-11-01')).toBe('2026-10-26');
    expect(weekStart('2027-03-14')).toBe('2027-03-08');
    expect(weekStart('2027-01-01')).toBe('2026-12-28');
  });

  it('isoWeekDates yields seven consecutive dates through DST weeks', () => {
    expect(isoWeekDates('2027-03-14')).toEqual([
      '2027-03-08',
      '2027-03-09',
      '2027-03-10',
      '2027-03-11',
      '2027-03-12',
      '2027-03-13',
      '2027-03-14',
    ]);
    const nov = isoWeekDates('2026-11-01');
    expect(nov).toHaveLength(7);
    expect(nov[0]).toBe('2026-10-26');
    expect(nov[6]).toBe('2026-11-01');
    expect(new Set(nov).size).toBe(7);
  });
});

describe('zh labels and formatting', () => {
  it('weekdayLabelZh accepts an index or a date', () => {
    expect(weekdayLabelZh(0)).toBe('周一');
    expect(weekdayLabelZh(6)).toBe('周日');
    expect(weekdayLabelZh('2027-01-06')).toBe('周三');
    expect(() => weekdayLabelZh(7)).toThrow(RangeError);
  });

  it('formatDateZh', () => {
    expect(formatDateZh('2026-11-01')).toBe('2026年11月1日');
    expect(formatDateZh('2026-11-01', { weekday: true })).toBe('2026年11月1日 周日');
    expect(formatDateZh('2027-03-14', { year: false, weekday: true })).toBe('3月14日 周日');
  });
});

describe('HH:MM helpers', () => {
  it('round-trips minutes and HH:MM', () => {
    expect(hhmmToMinutes('09:00')).toBe(540);
    expect(hhmmToMinutes('00:00')).toBe(0);
    expect(hhmmToMinutes('23:59')).toBe(1439);
    expect(minutesToHHMM(540)).toBe('09:00');
    expect(minutesToHHMM(1035)).toBe('17:15');
    for (let m = 0; m < 1440; m += 37) expect(hhmmToMinutes(minutesToHHMM(m))).toBe(m);
  });

  it('rejects invalid values with an explanatory error', () => {
    expect(() => hhmmToMinutes('9:00')).toThrow(/HH:MM/);
    expect(() => hhmmToMinutes('24:00')).toThrow(RangeError);
    expect(() => hhmmToMinutes('12:60')).toThrow(RangeError);
    expect(() => minutesToHHMM(-1)).toThrow(RangeError);
    expect(() => minutesToHHMM(1440)).toThrow(RangeError);
    expect(() => minutesToHHMM(1.5)).toThrow(RangeError);
    expect(isValidHHMM('21:00')).toBe(true);
    expect(isValidHHMM('21:0')).toBe(false);
  });
});
