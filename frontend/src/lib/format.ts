/**
 * Durations are stored as float seconds. Always sum first and round once for display,
 * so many small segments never accumulate rounding error.
 */

export function secondsToMinutes(seconds: number): number {
  if (!Number.isFinite(seconds)) return 0;
  return Math.round(seconds / 60);
}

/** Sum seconds first, then round once to whole minutes. */
export function sumSecondsToMinutes(values: readonly number[]): number {
  let total = 0;
  for (const v of values) if (Number.isFinite(v)) total += v;
  return secondsToMinutes(total);
}

/** `1小时30分`, `45分`, `2小时` (exact hours drop the minutes), `0分`. Rounds once to whole minutes. */
export function formatDuration(seconds: number): string {
  const total = secondsToMinutes(seconds);
  if (total === 0) return '0分';
  const sign = total < 0 ? '-' : '';
  const abs = Math.abs(total);
  const h = Math.floor(abs / 60);
  const m = abs % 60;
  if (h === 0) return `${sign}${m}分`;
  if (m === 0) return `${sign}${h}小时`;
  return `${sign}${h}小时${m}分`;
}

/** Same as formatDuration but takes minutes (e.g. planned durations from the API). */
export function formatMinutes(minutes: number): string {
  return formatDuration(minutes * 60);
}

/**
 * Weighted effort is shown as "effort minutes" so it is never confused with raw time:
 * `165 effort 分钟`, or just `165` with `{ unit: false }`.
 */
export function formatEffort(effortSeconds: number, opts: { unit?: boolean } = {}): string {
  const { unit = true } = opts;
  const n = secondsToMinutes(effortSeconds);
  return unit ? `${n} effort 分钟` : String(n);
}
