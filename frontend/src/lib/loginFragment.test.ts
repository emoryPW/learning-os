import { afterEach, describe, expect, it } from 'vitest';
import { dropLoginFragment, readLoginFragment } from './loginFragment';

const TICKET = 't1.1793321941.aJAZqn6WW-yodhmkfelGvw.GoTr8Yq0P_kU5m2cVbXn1ZsLdE7wQhAfJ9tBiOyCxNg';
const KEY = 'k9Xr2-LmQ8_vT4nBzY7cPq1WsD6eHfGaJ3uVoIbNcXd';

afterEach(() => window.history.replaceState(null, '', '/'));

describe('readLoginFragment', () => {
  it('returns a ticket as it is: the dots are part of it', () => {
    expect(readLoginFragment(`#login=${TICKET}`)).toBe(TICKET);
  });

  it('still returns the permanent login key', () => {
    expect(readLoginFragment(`#login=${KEY}`)).toBe(KEY);
  });

  it('trims whitespace, also when it arrives percent-encoded', () => {
    expect(readLoginFragment(`#login=%20${TICKET}%0A`)).toBe(TICKET);
    expect(readLoginFragment(`#login= ${KEY} `)).toBe(KEY);
  });

  it('passes an odd escape on as typed instead of throwing', () => {
    expect(readLoginFragment('#login=abc%E0%A4%A')).toBe('abc%E0%A4%A');
  });

  it('is null for anything that is not a login fragment', () => {
    expect(readLoginFragment('')).toBeNull();
    expect(readLoginFragment('#section')).toBeNull();
    expect(readLoginFragment('#login=')).toBeNull();
    expect(readLoginFragment('#login=%20%20')).toBeNull();
    expect(readLoginFragment(`?login=${KEY}`)).toBeNull();
  });

  it('reads the current address by default and does not change it', () => {
    window.history.replaceState(null, '', `/week#login=${TICKET}`);
    expect(readLoginFragment()).toBe(TICKET);
    expect(window.location.hash).toBe(`#login=${TICKET}`);
  });
});

describe('dropLoginFragment', () => {
  it('removes the credential and keeps path and query, without adding a history entry', () => {
    window.history.replaceState({ n: 1 }, '', `/week?x=1#login=${TICKET}`);
    const entries = window.history.length;
    dropLoginFragment();
    expect(window.location.pathname + window.location.search + window.location.hash).toBe('/week?x=1');
    expect(window.history.length).toBe(entries);
    expect(window.history.state).toEqual({ n: 1 });
    expect(window.location.href).not.toContain(TICKET);
  });

  it('leaves other fragments alone', () => {
    window.history.replaceState(null, '', '/#section');
    dropLoginFragment();
    expect(window.location.hash).toBe('#section');
  });
});
