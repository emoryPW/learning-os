import { useCallback, useEffect, useState } from 'react';
import {
  applyThemePreference,
  readThemePreference,
  resolveTheme,
  systemTheme,
  writeThemePreference,
  type EffectiveTheme,
  type ThemePreference,
} from './theme';

/** Order chosen so the first click always changes what you see: system -> opposite -> same -> system. */
export function nextThemePreference(current: ThemePreference, system: EffectiveTheme): ThemePreference {
  const opposite: EffectiveTheme = system === 'dark' ? 'light' : 'dark';
  if (current === null) return opposite;
  if (current === opposite) return system;
  return null;
}

export function useTheme() {
  const [preference, setPreference] = useState<ThemePreference>(() => readThemePreference());
  const [system, setSystem] = useState<EffectiveTheme>(() => systemTheme());

  useEffect(() => {
    applyThemePreference(preference);
  }, [preference]);

  useEffect(() => {
    let mql: MediaQueryList | null = null;
    try {
      mql = window.matchMedia('(prefers-color-scheme: dark)');
    } catch {
      return undefined;
    }
    const onChange = () => setSystem(systemTheme());
    mql.addEventListener('change', onChange);
    return () => mql?.removeEventListener('change', onChange);
  }, []);

  const cycle = useCallback(() => {
    setPreference((cur) => {
      const next = nextThemePreference(cur, systemTheme());
      writeThemePreference(next);
      return next;
    });
  }, []);

  return { preference, effective: resolveTheme(preference), system, cycle };
}
