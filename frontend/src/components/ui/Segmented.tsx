import { useId } from 'react';
import { cx } from './cx';

export interface SegmentedOption<T extends string> {
  value: T;
  label: string;
  disabled?: boolean;
}

export interface SegmentedProps<T extends string> {
  /** Accessible name of the group (also shown when `showLabel`). */
  label: string;
  showLabel?: boolean;
  options: readonly SegmentedOption<T>[];
  value: T;
  onChange: (value: T) => void;
  name?: string;
  className?: string;
}

/** Radio-group style toggle built on native radios: arrow keys and form semantics come for free. */
export function Segmented<T extends string>({
  label,
  showLabel = false,
  options,
  value,
  onChange,
  name,
  className,
}: SegmentedProps<T>) {
  const autoName = useId();
  const groupName = name ?? autoName;
  const labelId = `${autoName}-label`;
  return (
    <div className={cx('segmented-wrap', className)}>
      <span id={labelId} className={showLabel ? 'segmented-label' : 'visually-hidden'}>
        {label}
      </span>
      <div className="segmented" role="radiogroup" aria-labelledby={labelId}>
        {options.map((o) => (
          <label key={o.value} className={cx('segmented-option', o.disabled && 'is-disabled')}>
            <input
              type="radio"
              name={groupName}
              value={o.value}
              checked={o.value === value}
              disabled={o.disabled}
              onChange={() => onChange(o.value)}
            />
            <span>{o.label}</span>
          </label>
        ))}
      </div>
    </div>
  );
}
