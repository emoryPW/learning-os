import type { HTMLAttributes } from 'react';
import { cx } from './cx';

/** `danger` is only for real errors; class/rest/recovery states use neutral or info tones. */
export type BadgeTone = 'neutral' | 'accent' | 'info' | 'warning' | 'danger';

export interface BadgeProps extends HTMLAttributes<HTMLSpanElement> {
  tone?: BadgeTone;
}

export function Badge({ tone = 'neutral', className, ...rest }: BadgeProps) {
  return <span className={cx('badge', `badge-${tone}`, className)} {...rest} />;
}
