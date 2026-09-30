import { useTheme } from '../lib/useTheme';

const PREF_LABEL = { light: '浅色', dark: '深色', system: '跟随系统' } as const;

export function ThemeToggle() {
  const { preference, effective, cycle } = useTheme();
  const key = preference ?? 'system';
  return (
    <button
      type="button"
      className="theme-toggle"
      onClick={cycle}
      aria-label={`切换主题，当前：${PREF_LABEL[key]}`}
      title={`当前：${PREF_LABEL[key]}（点击切换）`}
      data-theme-pref={key}
      data-theme-effective={effective}
    >
      <span aria-hidden="true" className="theme-toggle-icon">
        {effective === 'dark' ? '☾' : '☼'}
      </span>
      <span className="theme-toggle-text">{PREF_LABEL[key]}</span>
    </button>
  );
}
