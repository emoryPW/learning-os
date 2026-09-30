/**
 * Display vocabulary shared by record and timer UIs: category names, effort levels with their weights, sources.
 * Keys stay the backend's English identifiers; only the labels are localized.
 */
import {
  CATEGORY_KEYS,
  EFFORT_LEVEL_KEYS,
  type BlockDepth,
  type Category,
  type EffortLevelKey,
  type EffortLevels,
  type RecordSource,
} from '../../api';

export const CATEGORY_LABELS: Record<Category, string> = {
  coding: '独立编码与算法',
  coursework: '课程作业与复习',
  engineering: 'SWE 工程专题',
  open_source: '开源贡献',
  personal_project: '个人项目',
  ai_application: 'AI 应用实践',
  resume_website: '网站与简历',
  job_search: '筛选、申请与跟进',
  interview_soft_skills: '英文表达与行为面试',
  review: '复盘',
};

export function isCategory(value: unknown): value is Category {
  return typeof value === 'string' && (CATEGORY_KEYS as readonly string[]).includes(value);
}

export function categoryLabel(category: string | null | undefined): string {
  if (!category) return '未分类';
  return isCategory(category) ? CATEGORY_LABELS[category] : category;
}

export const CATEGORY_OPTIONS = CATEGORY_KEYS.map((key) => ({ value: key, label: `${CATEGORY_LABELS[key]}（${key}）` }));

/** Used until /settings has loaded; the saved record always carries its own weight snapshot. */
export const DEFAULT_EFFORT_LEVELS: EffortLevels = {
  deep: { label: '深度投入', weight: 1 },
  normal: { label: '普通投入', weight: 0.5 },
  low: { label: '低投入', weight: 0.25 },
  rest: { label: '休息/纯等待', weight: 0 },
};

export interface LevelChoice {
  key: string;
  label: string;
  weight: number;
}

/** Known levels in their canonical order, then any extra levels the settings define. */
export function orderedLevels(levels: EffortLevels | null | undefined): LevelChoice[] {
  const source = levels && Object.keys(levels).length > 0 ? levels : DEFAULT_EFFORT_LEVELS;
  const keys = [
    ...EFFORT_LEVEL_KEYS.filter((k) => k in source),
    ...Object.keys(source).filter((k) => !(EFFORT_LEVEL_KEYS as readonly string[]).includes(k)),
  ];
  return keys.map((key) => ({ key, label: source[key]?.label ?? key, weight: source[key]?.weight ?? 0 }));
}

export function levelLabel(level: string, levels?: EffortLevels | null): string {
  return (levels ?? DEFAULT_EFFORT_LEVELS)[level]?.label ?? DEFAULT_EFFORT_LEVELS[level]?.label ?? level;
}

/** `×1.0`, `×0.5`, `×0.25`, `×0`. */
export function formatWeight(weight: number): string {
  if (!Number.isFinite(weight)) return '×?';
  if (weight === 0) return '×0';
  return `×${Number.isInteger(weight) ? weight.toFixed(1) : String(weight)}`;
}

/** Deep blocks default to deep effort, everything else to normal; the user can always change it. */
export function defaultLevelForDepth(depth: BlockDepth | null | undefined): EffortLevelKey {
  return depth === 'deep' ? 'deep' : 'normal';
}

export const SOURCE_LABELS: Record<RecordSource, string> = {
  timer: '计时',
  manual: '手动补记',
};
