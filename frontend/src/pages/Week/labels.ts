/**
 * Chinese labels for the week page. Keys mirror backend/app/constants.py; unknown keys fall back to the raw key so a
 * newer backend value is still readable instead of blank.
 */
import {
  CATEGORY_KEYS,
  type BlockDepth,
  type BlockKind,
  type BlockStatus,
  type Category,
  type DayType,
  type PlanChangeSource,
} from '../../api';
import type { SelectOption } from '../../components/ui';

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

export const CATEGORY_OPTIONS: readonly SelectOption[] = CATEGORY_KEYS.map((key) => ({
  value: key,
  label: `${CATEGORY_LABELS[key]}（${key}）`,
}));

export function isCategory(value: string): value is Category {
  return (CATEGORY_KEYS as readonly string[]).includes(value);
}

export function categoryLabel(key: string | null | undefined): string {
  if (!key) return '';
  return isCategory(key) ? CATEGORY_LABELS[key] : key;
}

/** Weekly budget groups (ai_application is budgeted inside personal_project). */
export const BUDGET_GROUPS = [
  'coding',
  'coursework',
  'engineering',
  'open_source',
  'personal_project',
  'resume_website',
  'job_search',
  'interview_soft_skills',
  'review',
] as const;
export type BudgetGroup = (typeof BUDGET_GROUPS)[number];

const GROUP_LABELS: Record<BudgetGroup, string> = {
  coding: '独立编码与算法',
  coursework: '课程作业与复习',
  engineering: 'SWE 工程专题',
  open_source: '开源贡献',
  personal_project: '个人项目（含 AI 应用）',
  resume_website: '网站与简历',
  job_search: '筛选、申请、联系、跟进',
  interview_soft_skills: '英文表达与行为面试',
  review: '周复盘',
};

export function groupLabel(key: string): string {
  return (GROUP_LABELS as Record<string, string>)[key] ?? key;
}

/** Budget groups in display order, followed by any extra group the backend reports. */
export function orderedGroups(keys: Iterable<string>): string[] {
  const extra = [...keys].filter((k) => !(BUDGET_GROUPS as readonly string[]).includes(k)).sort();
  return [...BUDGET_GROUPS, ...extra];
}

export const DAY_TYPE_LABELS: Record<DayType, string> = {
  focus: '主攻日',
  class: '上课日',
  recovery: '恢复日',
};

export const KIND_LABELS: Record<BlockKind, string> = {
  work: '任务',
  class: '课程',
  break: '休息',
  flex: '机动容量',
};

export const STATUS_LABELS: Record<BlockStatus, string> = {
  planned: '计划中',
  done: '已完成',
  partial: '部分完成',
  skipped: '已跳过',
  cancelled: '已取消',
};

export const DEPTH_LABELS: Record<BlockDepth, string> = {
  deep: '深度',
  regular: '常规',
};

export const DEPTH_OPTIONS: readonly SelectOption[] = [
  { value: 'deep', label: '深度块' },
  { value: 'regular', label: '常规块' },
];

const SOURCE_LABELS: Record<PlanChangeSource, string> = {
  seed: '初始化',
  manual: '手动修改',
  proposal: 'AI 提案',
  undo: '撤销',
  settings: '设置',
  stable_phase: '进入稳定阶段',
  restore: '恢复备份',
};

export function sourceLabel(source: string): string {
  return (SOURCE_LABELS as Record<string, string>)[source] ?? source;
}

const WARNING_LABELS: Record<string, string> = {
  outside_window: '有任务超出每天 09:00–21:00 的窗口',
  class_day_load: '上课日/恢复日的任务负荷明显增加',
};

export function warningLabel(code: string): string {
  return WARNING_LABELS[code] ?? code;
}

/** Field names used in before/after diffs. */
export const FIELD_LABELS: Record<string, string> = {
  title: '标题',
  category: '类别',
  definition_of_done: '完成条件',
  depth: '深度',
  date: '日期',
  start_time: '开始',
  end_time: '结束',
  status: '状态',
  kind: '类型',
};

export const WEEKDAY_KEYS = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'] as const;
