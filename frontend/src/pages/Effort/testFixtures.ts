/**
 * Test-only fixtures for the Effort page: a fetch stub that answers /session, /effort/summary and /effort/day/{date}
 * with payloads shaped exactly like the backend's (field names and aggregation rules of backend/app/services/effort.py).
 * Days are aggregated from per-record slices the same way the backend does: raw = slice seconds (level != rest),
 * effort = slice seconds x the record's weight snapshot, summed per day and per category, never rounded.
 * The 2026-09-28 day mirrors a real payload captured from a local backend: 90 deep + 120 normal + 60 low minutes
 * -> raw_seconds 16200, effort_seconds 9900.
 */
import { vi } from 'vitest';
import type {
  Category,
  DayType,
  EffortDay,
  EffortDayDetail,
  EffortDetailBlock,
  EffortDetailRecord,
  EffortLevelKey,
  EffortSummary,
  SessionInfo,
} from '../../api';
import { addDays, daysBetween, weekdayIndex } from '../../lib/time';

export const TZ = 'America/Chicago';
/** 2026-09-29 12:00 in Chicago (CDT, UTC-5): a Tuesday. */
export const NOW = new Date('2026-09-29T17:00:00Z');
export const TODAY = '2026-09-29';

export const SESSION: SessionInfo = {
  app_version: '0.1.0',
  csrf_token: 'csrf-test',
  demo: false,
  initialized: true,
  plan_version: 3,
  timezone: TZ,
};

const WEIGHTS: Record<EffortLevelKey, number> = { deep: 1, normal: 0.5, low: 0.25, rest: 0 };

export interface RecordFixture {
  id: string;
  category: Category;
  level: EffortLevelKey;
  start: string;
  end: string;
  title?: string | null;
  note?: string | null;
  is_class?: boolean;
  block_id?: string | null;
  block_title?: string | null;
}

export interface DayFixture {
  date: string;
  day_type?: DayType;
  is_rest_day?: boolean;
  records?: RecordFixture[];
  blocks?: EffortDetailBlock[];
  review?: { done_text: string; blocked_text: string; tomorrow_text: string };
}

function minutesOf(hhmm: string): number {
  const [h = 0, m = 0] = hhmm.split(':').map(Number);
  return h * 60 + m;
}

/** September/October 2026 in Chicago is CDT (UTC-5). */
function utc(date: string, hhmm: string): string {
  return new Date(`${date}T${hhmm}:00-05:00`).toISOString().replace('.000Z', 'Z');
}

function recordSeconds(r: RecordFixture): { seconds: number; raw: number; effort: number } {
  const seconds = (minutesOf(r.end) - minutesOf(r.start)) * 60;
  if (r.level === 'rest') return { seconds, raw: 0, effort: 0 };
  return { seconds, raw: seconds, effort: seconds * WEIGHTS[r.level] };
}

function defaultDayType(date: string): DayType {
  const wd = weekdayIndex(date);
  return wd === 2 || wd === 3 ? 'class' : 'focus';
}

/** Plan horizon of the seeded 6-week plan used in these tests. */
const PLAN_START = '2026-09-14';
const PLAN_END = '2026-10-25';

function plannedMinutes(date: string): { work: number; cls: number } {
  if (date < PLAN_START || date > PLAN_END) return { work: 0, cls: 0 };
  const wd = weekdayIndex(date);
  if (wd === 2) return { work: 0, cls: 330 };
  if (wd === 3) return { work: 0, cls: 170 };
  return { work: 420, cls: 0 };
}

export interface StubOptions {
  session?: SessionInfo;
  days?: DayFixture[];
  /** What the backend uses when include_class is omitted (the `include_class_default` setting). */
  includeClassDefault?: boolean;
  today?: string;
}

interface Filter {
  includeClass: boolean;
  category: Category | null;
}

function countedRecords(fx: DayFixture | undefined, f: Filter): RecordFixture[] {
  return (fx?.records ?? []).filter(
    (r) => (f.includeClass || !r.is_class) && (f.category == null || r.category === f.category),
  );
}

function aggregate(records: RecordFixture[]) {
  let raw = 0;
  let effort = 0;
  const byCategory: Record<string, { raw_seconds: number; effort_seconds: number }> = {};
  for (const r of records) {
    const s = recordSeconds(r);
    raw += s.raw;
    effort += s.effort;
    const cat = (byCategory[r.category] ??= { raw_seconds: 0, effort_seconds: 0 });
    cat.raw_seconds += s.raw;
    cat.effort_seconds += s.effort;
  }
  return { raw, effort, byCategory };
}

export function effortDay(date: string, fx: DayFixture | undefined, f: Filter, today: string): EffortDay {
  const records = countedRecords(fx, f);
  const agg = aggregate(records);
  const planned = plannedMinutes(date);
  const blocks = fx?.blocks ?? [];
  const inCategory = (b: EffortDetailBlock) => f.category == null || b.category === f.category;
  return {
    date,
    raw_seconds: agg.raw,
    effort_seconds: agg.effort,
    by_category: agg.byCategory,
    record_count: records.length,
    planned_work_minutes: planned.work,
    planned_class_minutes: planned.cls,
    blocks_done: blocks.filter((b) => b.status === 'done' && inCategory(b)).length,
    blocks_partial: blocks.filter((b) => b.status === 'partial' && inCategory(b)).length,
    blocks_skipped: blocks.filter((b) => b.status === 'skipped' && inCategory(b)).length,
    day_type: fx?.is_rest_day ? 'recovery' : (fx?.day_type ?? defaultDayType(date)),
    is_rest_day: Boolean(fx?.is_rest_day),
    is_future: date > today,
    has_review: Boolean(fx?.review),
  };
}

export function summaryPayload(
  start: string,
  end: string,
  days: DayFixture[],
  f: Filter,
  today: string = TODAY,
): EffortSummary {
  const byDate = new Map(days.map((d) => [d.date, d]));
  const out: EffortDay[] = [];
  for (let i = 0; i <= daysBetween(start, end); i += 1) {
    const date = addDays(start, i);
    out.push(effortDay(date, byDate.get(date), f, today));
  }
  const totals: EffortSummary['totals'] = {
    raw_seconds: 0,
    effort_seconds: 0,
    by_category: {},
    record_count: 0,
    active_days: 0,
    planned_work_minutes: 0,
    planned_class_minutes: 0,
    blocks_done: 0,
    blocks_partial: 0,
    blocks_skipped: 0,
  };
  for (const d of out) {
    totals.raw_seconds += d.raw_seconds;
    totals.effort_seconds += d.effort_seconds;
    totals.record_count += d.record_count;
    totals.active_days += d.record_count > 0 ? 1 : 0;
    totals.planned_work_minutes += d.planned_work_minutes;
    totals.planned_class_minutes += d.planned_class_minutes;
    totals.blocks_done += d.blocks_done;
    totals.blocks_partial += d.blocks_partial;
    totals.blocks_skipped += d.blocks_skipped;
    for (const [key, v] of Object.entries(d.by_category)) {
      const cat = (totals.by_category[key] ??= { raw_seconds: 0, effort_seconds: 0 });
      cat.raw_seconds += v.raw_seconds;
      cat.effort_seconds += v.effort_seconds;
    }
  }
  return {
    start,
    end,
    timezone: TZ,
    include_class: f.includeClass,
    category: f.category,
    days: out,
    totals,
  };
}

const DAY_TYPE_ZH: Record<DayType, string> = { focus: '主攻日', class: '上课日', recovery: '恢复日' };
const WEEKDAY_ZH = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'];

export function detailPayload(date: string, fx: DayFixture | undefined, includeClass: boolean, today = TODAY): EffortDayDetail {
  const all = fx?.records ?? [];
  const counted = countedRecords(fx, { includeClass, category: null });
  const agg = aggregate(counted);
  const planned = plannedMinutes(date);
  const blocks = fx?.blocks ?? [];
  const records: EffortDetailRecord[] = all.map((r) => {
    const s = recordSeconds(r);
    return {
      id: r.id,
      block_id: r.block_id ?? null,
      block_title: r.block_title ?? null,
      title: r.title ?? null,
      category: r.category,
      level: r.level,
      weight_snapshot: WEIGHTS[r.level],
      source: 'manual',
      is_class: Boolean(r.is_class),
      tags: [],
      note: r.note ?? null,
      output_link: null,
      start_utc: utc(date, r.start),
      end_utc: utc(date, r.end),
      local_start: { date, time: r.start, fold: null },
      local_end: { date, time: r.end, fold: null },
      seconds: s.seconds,
      raw_seconds: s.raw,
      effort_seconds: s.effort,
      counted: includeClass || !r.is_class,
    };
  });
  const dayType: DayType = fx?.is_rest_day ? 'recovery' : (fx?.day_type ?? defaultDayType(date));
  return {
    date,
    weekday: weekdayIndex(date),
    weekday_label: WEEKDAY_ZH[weekdayIndex(date)] ?? '',
    timezone: TZ,
    day_type: dayType,
    day_type_label: DAY_TYPE_ZH[dayType],
    is_rest_day: Boolean(fx?.is_rest_day),
    is_future: date > today,
    include_class: includeClass,
    plan_blocks: blocks,
    records,
    by_category: agg.byCategory,
    completed_blocks: blocks.filter((b) => b.status === 'done'),
    partial_blocks: blocks.filter((b) => b.status === 'partial'),
    review: fx?.review
      ? { ...fx.review, focus_block_ids: [], has_review: true }
      : { done_text: '', blocked_text: '', tomorrow_text: '', focus_block_ids: [], has_review: false },
    totals: {
      raw_seconds: agg.raw,
      effort_seconds: agg.effort,
      record_count: counted.length,
      planned_work_minutes: planned.work,
      planned_class_minutes: planned.cls,
      flex_minutes: blocks.filter((b) => b.kind === 'flex').reduce((n, b) => n + b.duration_minutes, 0),
      blocks_done: blocks.filter((b) => b.status === 'done').length,
      blocks_partial: blocks.filter((b) => b.status === 'partial').length,
      blocks_skipped: blocks.filter((b) => b.status === 'skipped').length,
    },
  };
}

function block(
  date: string,
  slot: string,
  start: string,
  end: string,
  title: string,
  extra: Partial<EffortDetailBlock> = {},
): EffortDetailBlock {
  return {
    id: `b_${date.replaceAll('-', '')}_${slot}`,
    date,
    start_time: start,
    end_time: end,
    kind: 'work',
    title,
    category: null,
    definition_of_done: null,
    status: 'planned',
    protected: false,
    duration_minutes: minutesOf(end) - minutesOf(start),
    actual_seconds: 0,
    effort_seconds: 0,
    record_count: 0,
    ...extra,
  };
}

/** The 90 deep + 120 normal + 60 low day, with plan blocks, a note that looks like HTML, and a review. */
export const MONDAY_0928: DayFixture = {
  date: '2026-09-28',
  records: [
    { id: 'r_d68db8edce59', category: 'coding', level: 'deep', start: '09:00', end: '10:30', title: 'LeetCode' },
    {
      id: 'r_4c8c3288817a',
      category: 'coursework',
      level: 'normal',
      start: '10:45',
      end: '12:45',
      note: '<b>not html</b>',
    },
    { id: 'r_9be1fdfcfb65', category: 'job_search', level: 'low', start: '13:00', end: '14:00' },
  ],
  blocks: [
    block('2026-09-28', 'mon_A', '09:00', '10:30', '独立编码 / 算法', { category: 'coding', status: 'done' }),
    block('2026-09-28', 'mon_brk1', '10:30', '10:45', '休息', { kind: 'break' }),
    block('2026-09-28', 'mon_B', '10:45', '12:15', 'Intermediate Python 作业', {
      category: 'coursework',
      status: 'partial',
    }),
    block('2026-09-28', 'mon_flex', '19:00', '21:00', '机动容量', { kind: 'flex' }),
  ],
  review: { done_text: '完成两道题', blocked_text: 'DP 状态设计', tomorrow_text: '数据库作业' },
};

/** Days whose weighted effort is exactly 59, 60, 239 and 240 minutes, plus a rest day and a class-day record. */
export const THRESHOLD_DAYS: DayFixture[] = [
  // 118 normal minutes -> raw 118, effort 59
  {
    date: '2026-09-21',
    records: [{ id: 'r_0921', category: 'coursework', level: 'normal', start: '09:00', end: '10:58', title: '作业' }],
  },
  // 60 deep minutes -> 60 / 60
  { date: '2026-09-22', records: [{ id: 'r_0922', category: 'coding', level: 'deep', start: '09:00', end: '10:00' }] },
  // Wednesday class, 180 normal minutes, is_class -> counted only when include_class
  {
    date: '2026-09-23',
    records: [
      { id: 'r_0923', category: 'coursework', level: 'normal', start: '14:00', end: '17:00', is_class: true },
    ],
  },
  { date: '2026-09-25', is_rest_day: true },
  // 239 deep minutes
  {
    date: '2026-09-26',
    records: [{ id: 'r_0926', category: 'personal_project', level: 'deep', start: '09:00', end: '12:59' }],
  },
  // 240 deep minutes
  {
    date: '2026-09-27',
    records: [{ id: 'r_0927', category: 'personal_project', level: 'deep', start: '09:00', end: '13:00' }],
  },
  MONDAY_0928,
];

export interface StubbedApi {
  fetch: ReturnType<typeof vi.fn>;
  /** URLs of every /effort/summary request, in order. */
  summaryUrls: () => URL[];
  dayUrls: () => URL[];
}

export function stubEffortApi(opts: StubOptions = {}): StubbedApi {
  const session = opts.session ?? SESSION;
  const days = opts.days ?? [];
  const today = opts.today ?? TODAY;
  const byDate = new Map(days.map((d) => [d.date, d]));
  const includeDefault = opts.includeClassDefault ?? true;
  const json = (body: unknown, status = 200) => new Response(JSON.stringify(body), { status });

  const fetchSpy = vi.fn(async (input: string) => {
    const url = new URL(input, 'http://127.0.0.1');
    const includeParam = url.searchParams.get('include_class');
    const includeClass = includeParam == null ? includeDefault : includeParam === 'true';
    if (url.pathname === '/api/v1/session') return json(session);
    if (url.pathname === '/api/v1/effort/summary') {
      const start = url.searchParams.get('start') ?? today;
      const end = url.searchParams.get('end') ?? today;
      const category = (url.searchParams.get('category') as Category | null) ?? null;
      return json(summaryPayload(start, end, days, { includeClass, category }, today));
    }
    const dayMatch = /^\/api\/v1\/effort\/day\/(\d{4}-\d{2}-\d{2})$/.exec(url.pathname);
    if (dayMatch?.[1]) return json(detailPayload(dayMatch[1], byDate.get(dayMatch[1]), includeClass, today));
    return json({ error: { code: 'not_found', message: '没有这个接口。', hint: null, details: null } }, 404);
  });
  vi.stubGlobal('fetch', fetchSpy);

  const urls = (path: RegExp) =>
    fetchSpy.mock.calls.map(([u]) => new URL(u, 'http://127.0.0.1')).filter((u) => path.test(u.pathname));
  return {
    fetch: fetchSpy,
    summaryUrls: () => urls(/^\/api\/v1\/effort\/summary$/),
    dayUrls: () => urls(/^\/api\/v1\/effort\/day\//),
  };
}
