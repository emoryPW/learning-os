import { describe, expect, it, vi } from 'vitest';
import { installMatchMedia } from '../test/matchMedia';
import {
  applyThemePreference,
  readThemePreference,
  resolveTheme,
  THEME_STORAGE_KEY,
  writeThemePreference,
} from './theme';

describe('theme preference', () => {
  it('is null until the user chooses', () => {
    expect(readThemePreference()).toBeNull();
  });

  it('round-trips light and dark and clears with null', () => {
    writeThemePreference('dark');
    expect(window.localStorage.getItem(THEME_STORAGE_KEY)).toBe('dark');
    expect(readThemePreference()).toBe('dark');
    writeThemePreference('light');
    expect(readThemePreference()).toBe('light');
    writeThemePreference(null);
    expect(readThemePreference()).toBeNull();
  });

  it('ignores unexpected stored values', () => {
    window.localStorage.setItem(THEME_STORAGE_KEY, 'purple');
    expect(readThemePreference()).toBeNull();
  });

  it('survives blocked storage', () => {
    vi.spyOn(Storage.prototype, 'getItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    vi.spyOn(Storage.prototype, 'setItem').mockImplementation(() => {
      throw new Error('blocked');
    });
    expect(readThemePreference()).toBeNull();
    expect(() => writeThemePreference('dark')).not.toThrow();
  });

  it('resolves to the system theme when there is no preference', () => {
    installMatchMedia(true);
    expect(resolveTheme(null)).toBe('dark');
    expect(resolveTheme('light')).toBe('light');
    installMatchMedia(false);
    expect(resolveTheme(null)).toBe('light');
    expect(resolveTheme('dark')).toBe('dark');
  });

  it('applies the preference to <html data-theme>', () => {
    applyThemePreference('dark');
    expect(document.documentElement.getAttribute('data-theme')).toBe('dark');
    applyThemePreference(null);
    expect(document.documentElement.hasAttribute('data-theme')).toBe(false);
  });
});
