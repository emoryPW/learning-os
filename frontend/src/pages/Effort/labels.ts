/** zh-CN display labels for the Effort page (mirrors backend/app/constants.py). Keys stay the API's English values. */
import { CATEGORY_KEYS, type BlockKind, type BlockStatus, type Category, type DayType, type EffortLevelKey } from '../../api';

export const CATEGORY_LABELS: Record<Category, string> = {
  coding: '编码与算法',
  coursework: '课程作业',
  engineering: 'SWE 工程',
  open_source: '开源贡献',
  personal_project: '个人项目',
  ai_application: 'AI 应用',
  resume_website: '简历与网站',
  job_search: '求职与申请',
  interview_soft_skills: '面试与表达',
  review: '复盘',
};

/** Default level names; each record also carries the weight that was in force when it was saved. */
export const EFFORT_LEVEL_LABELS: Record<EffortLevelKey, string> = {
  deep: '深度投入',
  normal: '普通投入',
  low: '低投入',
  rest: '休息/纯等待',
};

export const DAY_TYPE_LABELS: Record<DayType, string> = {
  focus: '主攻日',
  class: '上课日',
  recovery: '恢复日',
};

export const BLOCK_KIND_LABELS: Record<BlockKind, string> = {
  work: '任务',
  class: '课程',
  break: '休息',
  flex: '机动容量',
};

export const BLOCK_STATUS_LABELS: Record<BlockStatus, string> = {
  planned: '计划中',
  done: '已完成',
  partial: '部分完成',
  skipped: '已跳过',
  cancelled: '已取消',
};

export const SOURCE_LABELS: Record<string, string> = {
  timer: '计时',
  manual: '手动补记',
};

function lookup<K extends string>(table: Record<K, string>, key: string | null | undefined, fallback: string): string {
  if (!key) return fallback;
  return (table as Record<string, string>)[key] ?? key;
}

export function categoryLabel(key: string | null | undefined): string {
  return lookup(CATEGORY_LABELS, key, '未分类');
}

export function effortLevelLabel(key: string | null | undefined): string {
  return lookup(EFFORT_LEVEL_LABELS, key, '未知等级');
}

export function dayTypeLabel(key: string | null | undefined): string {
  return lookup(DAY_TYPE_LABELS, key, '');
}

export function blockKindLabel(key: string | null | undefined): string {
  return lookup(BLOCK_KIND_LABELS, key, '');
}

export function blockStatusLabel(key: string | null | undefined): string {
  return lookup(BLOCK_STATUS_LABELS, key, '');
}

export function sourceLabel(key: string | null | undefined): string {
  return lookup(SOURCE_LABELS, key, '');
}

/** Category keys of a by-category map in the canonical order; unknown keys (future categories) go last. */
export function orderedCategories(keys: Iterable<string>): string[] {
  const present = new Set(keys);
  const known = CATEGORY_KEYS.filter((k) => present.has(k));
  const unknown = [...present].filter((k) => !(CATEGORY_KEYS as readonly string[]).includes(k)).sort();
  return [...known, ...unknown];
}
