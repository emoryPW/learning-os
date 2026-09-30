import { describe, expect, it } from 'vitest';
import type { TimerOut } from './models';
import { computeTimerDisplay, LONG_TIMER_SECONDS, TIMER_GRACE_SECONDS } from './timer';

const NOW = Date.parse('2026-09-29T20:00:00Z');
const iso = (ms: number) => new Date(ms).toISOString();
const HOUR = 3600_000;

/** A running timer whose open segment started `runningMs` ago; heartbeats are fresh unless `lastSeenAgoMs` says otherwise. */
function running(runningMs: number, extra: Partial<TimerOut> = {}, lastSeenAgoMs = 30_000): TimerOut {
  return {
    id: 't1', status: 'running', block_id: null, block_title: null, title: '临时工作', category: 'coding',
    started_utc: iso(NOW - runningMs), open_since_utc: iso(NOW - runningMs), last_seen_utc: iso(NOW - lastSeenAgoMs),
    stopped_utc: null, record_id: null, stale: false, uncertain: null, elapsed_seconds: runningMs / 1000,
    segments: [{ start_utc: iso(NOW - runningMs), end_utc: null, seconds: 0 }],
    ...extra,
  };
}

describe('computeTimerDisplay long-run review', () => {
  it('a heartbeat-fed timer past the threshold is flagged for review but keeps counting every second', () => {
    const d = computeTimerDisplay(running(9 * HOUR), NOW);
    expect(d).toMatchObject({ running: true, stale: false, uncertainSeconds: 0, longRunning: true, needsCheck: true });
    expect(d.elapsedSeconds).toBe(9 * 3600);
    expect(d.clock).toBe('9:00:00');
  });

  it('is not flagged just below the threshold, and is flagged exactly at it', () => {
    const below = computeTimerDisplay(running(LONG_TIMER_SECONDS * 1000 - 1000), NOW);
    expect(below).toMatchObject({ longRunning: false, needsCheck: false });
    expect(computeTimerDisplay(running(LONG_TIMER_SECONDS * 1000), NOW).longRunning).toBe(true);
    expect(LONG_TIMER_SECONDS).toBe(8 * 3600);
  });

  it('counts pauses out: 5 h closed + 4 h open is flagged, 5 h closed + 1 h open is not', () => {
    const closed = { start_utc: iso(NOW - 12 * HOUR), end_utc: iso(NOW - 7 * HOUR), seconds: 5 * 3600 };
    const long = running(4 * HOUR, { segments: [closed, { start_utc: iso(NOW - 4 * HOUR), end_utc: null, seconds: 0 }] });
    expect(computeTimerDisplay(long, NOW)).toMatchObject({ longRunning: true, elapsedSeconds: 9 * 3600 });
    const short = running(1 * HOUR, { segments: [closed, { start_utc: iso(NOW - HOUR), end_utc: null, seconds: 0 }] });
    expect(computeTimerDisplay(short, NOW)).toMatchObject({ longRunning: false, needsCheck: false, elapsedSeconds: 6 * 3600 });
  });

  it('a paused timer that already holds 9 counted hours is flagged too, without growing', () => {
    const paused = running(0, {
      status: 'paused', open_since_utc: null, elapsed_seconds: 9 * 3600,
      segments: [{ start_utc: iso(NOW - 12 * HOUR), end_utc: iso(NOW - 3 * HOUR), seconds: 9 * 3600 }],
    });
    expect(computeTimerDisplay(paused, NOW)).toMatchObject({ paused: true, longRunning: true, elapsedSeconds: 9 * 3600 });
    expect(computeTimerDisplay(paused, NOW + 5 * HOUR).elapsedSeconds).toBe(9 * 3600);
  });

  it('a silent timer keeps the stale behaviour: frozen at last seen + grace, the rest uncertain, not long', () => {
    const silent = running(12 * HOUR, {}, 11 * HOUR + 30 * 60_000);
    const d = computeTimerDisplay(silent, NOW, 20);
    expect(d).toMatchObject({ stale: true, longRunning: false, needsCheck: true });
    expect(d.elapsedSeconds).toBeCloseTo(30 * 60 + TIMER_GRACE_SECONDS, 3);
    expect(d.uncertainSeconds).toBeGreaterThan(10 * 3600);
  });

  it('no timer means nothing to review', () => {
    expect(computeTimerDisplay(null, NOW)).toMatchObject({ longRunning: false, needsCheck: false });
  });
});
