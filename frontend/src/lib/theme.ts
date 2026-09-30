/**
 * Theme preference. `localStorage` holds a preference only (`light` | `dark`; absent = follow the
 * system). Every access is wrapped: storage can be blocked or throw (private windows).
 */
export type ThemePreference = 'light' | 'dark' | null;
export type EffectiveTheme = 'light' | 'dark';

export const THEME_STORAGE_KEY = 'lo_theme';

export function readThemePreference(): ThemePreference {
  try {
    const v = window.localStorage.getItem(THEME_STORAGE_KEY);
    return v === 'light' || v === 'dark' ? v : null;
  } catch {
    return null;
  }
}

export function writeThemePreference(pref: ThemePreference): void {
  try {
    if (pref === null) window.localStorage.removeItem(THEME_STORAGE_KEY);
    else window.localStorage.setItem(THEME_STORAGE_KEY, pref);
  } catch {
    /* preference is a convenience; the toggle still works for this page view */
  }
}

export function systemTheme(): EffectiveTheme {
  try {
    return window.matchMedia('(prefers-color-scheme: dark)').matches ? 'dark' : 'light';
  } catch {
    return 'light';
  }
}

export function resolveTheme(pref: ThemePreference): EffectiveTheme {
  return pref ?? systemTheme();
}

export function applyThemePreference(pref: ThemePreference): void {
  const root = document.documentElement;
  if (pref === null) root.removeAttribute('data-theme');
  else root.setAttribute('data-theme', pref);
}
