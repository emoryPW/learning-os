/**
 * `make open` opens `http://127.0.0.1:<port>/#login=<credential>`. The credential is a single-use ticket
 * (`t1.<expires>.<nonce>.<signature>`, about 80 characters, contains dots, valid for about 90 seconds); the permanent
 * 43-character login key is accepted in the same place. A URL fragment is never sent to any server, so the credential
 * only reaches this page. It is read once and removed from the address bar (history entry replaced, no reload).
 * Nothing here checks the shape of the value: the server decides, and says why it refuses.
 */

const PREFIX = '#login=';

/** The credential in `#login=<credential>`, or null when the address has none. Does not touch the address. */
export function readLoginFragment(hash: string = window.location.hash): string | null {
  if (!hash.startsWith(PREFIX)) return null;
  let raw = hash.slice(PREFIX.length);
  try {
    raw = decodeURIComponent(raw);
  } catch {
    /* keys and tickets only use URL-safe characters; an odd escape is passed on as typed and the server will say it is wrong */
  }
  return raw.trim() || null;
}

/** Removes a `#login=...` fragment from the address bar; any other fragment is left alone. */
export function dropLoginFragment(): void {
  if (!window.location.hash.startsWith(PREFIX)) return;
  window.history.replaceState(window.history.state, '', window.location.pathname + window.location.search);
}
