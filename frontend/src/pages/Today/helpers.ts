import type { BlockStatus, DayType, PlanStatus, SettableBlockStatus, TodayBlock, TodayView } from '../../api';
import type { RecordBlockOption } from '../../components/records';
import type { BadgeTone } from '../../components/ui';
import { formatDateZh, hhmmToMinutes } from '../../lib/time';

export const DAY_TYPE_TONES: Record<DayType, BadgeTone> = {
  focus: 'accent',
  class: 'info',
  recovery: 'neutral',
};

/** Calm, factual lines; a class or recovery day is never "behind". */
export const DAY_TYPE_MESSAGES: Record<DayType, string> = {
  focus: '主攻日：3 小时深度块 + 4 小时常规块，晚间机动容量可用可不用。',
  class: '上课日：除了固定课程，默认留空，不自动安排额外学习。上完课好好恢复。',
  recovery: '恢复日：没有固定安排，这不代表落后。需要的话可以补记临时投入。',
};

export const STATUS_LABELS: Record<BlockStatus, string> = {
  planned: '未标记',
  done: '已完成',
  partial: '部分完成',
  skipped: '已跳过',
  cancelled: '已取消',
};

export const STATUS_OPTIONS: { value: SettableBlockStatus; label: string }[] = [
  { value: 'planned', label: '未标记' },
  { value: 'done', label: '已完成' },
  { value: 'partial', label: '部分完成' },
  { value: 'skipped', label: '已跳过' },
];

/** Neutral tones only: a skipped block is a choice, not a failure. */
export const STATUS_TONES: Record<BlockStatus, BadgeTone> = {
  planned: 'neutral',
  done: 'accent',
  partial: 'info',
  skipped: 'neutral',
  cancelled: 'neutral',
};

export function isTask(block: Pick<TodayBlock, 'kind'>): boolean {
  return block.kind === 'work' || block.kind === 'class';
}

/** Blocks the user can change on Today (title/time/date). Classes are protected; rest and flex are fixed slots. */
export function isEditable(block: Pick<TodayBlock, 'kind' | 'protected'>): boolean {
  return block.kind === 'work' && !block.protected;
}

export function blockById(today: TodayView, id: string | null | undefined): TodayBlock | undefined {
  return id ? today.blocks.find((b) => b.id === id) : undefined;
}

/** The block (of any kind) that contains `hhmm`, e.g. a break or the flex capacity when no task is current. */
export function blockAt(blocks: readonly TodayBlock[], hhmm: string): TodayBlock | undefined {
  const now = hhmmToMinutes(hhmm);
  return blocks.find((b) => hhmmToMinutes(b.start_time) <= now && now < hhmmToMinutes(b.end_time));
}

export function minutesLeft(block: Pick<TodayBlock, 'end_time'>, hhmm: string): number {
  return Math.max(0, hhmmToMinutes(block.end_time) - hhmmToMinutes(hhmm));
}

export function recordBlockOptions(blocks: readonly TodayBlock[]): RecordBlockOption[] {
  return blocks.filter(isTask).map((b) => ({
    id: b.id,
    title: b.title,
    start_time: b.start_time,
    end_time: b.end_time,
    category: b.category,
    date: b.date,
    kind: b.kind,
    depth: b.depth,
  }));
}

export function kindLabel(block: Pick<TodayBlock, 'kind' | 'depth' | 'protected'>): string {
  if (block.kind === 'class') return '固定课程';
  if (block.kind === 'break') return '休息';
  if (block.kind === 'flex') return '机动容量';
  if (block.depth === 'deep') return '深度块';
  if (block.depth === 'regular') return '常规块';
  return '任务';
}

/** Today is outside the generated plan: before its first day, or after the last generated week. */
export type PlanGap = { kind: 'before' | 'after'; start: string; horizon: string | null };

export function planGapFor(
  date: string,
  status: Pick<PlanStatus, 'plan_start_date' | 'horizon_end'> | undefined,
): PlanGap | null {
  const start = status?.plan_start_date;
  if (!start) return null;
  const horizon = status.horizon_end ?? null;
  if (date < start) return { kind: 'before', start, horizon };
  if (horizon && date > horizon) return { kind: 'after', start, horizon };
  return null;
}

export function planGapMessage(gap: PlanGap): string {
  if (gap.kind === 'before')
    return `计划从 ${formatDateZh(gap.start)} 开始，今天还没有生成计划，所以没有安排。想看计划可以去周计划；需要的话仍可补记临时投入。`;
  return `计划目前只生成到 ${formatDateZh(gap.horizon ?? gap.start)}，今天不在范围内，所以没有安排。去周计划可以把计划延长；需要的话仍可补记临时投入。`;
}
