import type { EffortLevels } from '../../api';
import { Segmented } from '../ui';
import { formatWeight, orderedLevels } from './labels';

export interface LevelPickerProps {
  value: string;
  onChange: (level: string) => void;
  /** From /settings `effort_levels`; defaults are used while it loads. */
  levels?: EffortLevels | null;
}

/** Effort level with its current weight. The weight is snapshotted into the record when it is saved. */
export function LevelPicker({ value, onChange, levels }: LevelPickerProps) {
  const choices = orderedLevels(levels);
  return (
    <div className="rec-levels">
      <Segmented
        label="投入等级"
        showLabel
        options={choices.map((c) => ({ value: c.key, label: `${c.label} ${formatWeight(c.weight)}` }))}
        value={value}
        onChange={onChange}
      />
      <p className="field-hint">加权 effort = 实际分钟 × 权重。权重是你自己的记录口径，保存时随记录一起固定。</p>
    </div>
  );
}
