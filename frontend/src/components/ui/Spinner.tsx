import { cx } from './cx';

export function Spinner({ label = '加载中', size = 'md' }: { label?: string; size?: 'sm' | 'md' }) {
  return (
    <span className={cx('spinner', size === 'sm' && 'spinner-sm')} role="status">
      <span className="spinner-ring" aria-hidden="true" />
      <span className="visually-hidden">{label}</span>
    </span>
  );
}
