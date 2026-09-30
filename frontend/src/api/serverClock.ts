/**
 * Offset between the server clock and this browser's clock.
 *
 * The timer display must never be a naive "+1 every second" counter: it is derived from the server's timestamps
 * plus `Date.now() + offset`. The offset is refreshed by every response that carries `server_now` (timer polling,
 * the Today view, timer actions). Because it is measured against the wall clock, a laptop that slept for hours
 * shows the right elapsed time as soon as the page wakes up.
 */

let offsetMs = 0;

/** Record `server_now` (ISO instant) as observed right now. Ignores unparsable values. */
export function noteServerNow(serverNow: string | null | undefined, clientNowMs: number = Date.now()): void {
  if (!serverNow) return;
  const server = Date.parse(serverNow);
  if (Number.isNaN(server)) return;
  offsetMs = server - clientNowMs;
}

/** server time minus client time, in ms (0 until the first response). */
export function getServerOffsetMs(): number {
  return offsetMs;
}

/** Best estimate of the server's current time in ms since the epoch. */
export function estimateServerNowMs(clientNowMs: number = Date.now(), offset: number = offsetMs): number {
  return clientNowMs + offset;
}

/** Test hook. */
export function resetServerClock(): void {
  offsetMs = 0;
}
