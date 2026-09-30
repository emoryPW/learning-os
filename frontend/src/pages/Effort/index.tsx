import { useMemo, useState, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import {
  CATEGORY_KEYS,
  estimateServerNowMs,
  useEffortSummary,
  useSession,
  useTimezone,
  type Category,
  type EffortDay,
  type EffortDetailRecord,
  type EffortSummary,
} from '../../api';
import { Button, Card, EmptyState, ErrorNotice, Segmented, Select, Spinner } from '../../components/ui';
import { formatDuration, formatEffort, formatMinutes } from '../../lib/format';
import { formatDateZh, todayInTz } from '../../lib/time';
import { usePageTitle } from '../../lib/usePageTitle';
import { CategoryTable, DayDetail } from './DayDetail';
import { Heatmap } from './Heatmap';
import { buildEffortGrid, rangeFor, type HeatMetric, type HeatRange } from './heatmapModel';
import { CATEGORY_LABELS, categoryLabel } from './labels';
import './effort.css';

export interface EffortPageProps {
  /** Extension point, passed to the day detail: extra per-record actions such as a future "编辑" button. */
  renderRecordActions?: (record: EffortDetailRecord) => ReactNode;
}

const RANGE_OPTIONS = [
  { value: '16w', label: '最近 16 周' },
  { value: '1y', label: '最近一年' },
] as const;

const METRIC_OPTIONS = [
  { value: 'effort', label: '加权 effort' },
  { value: 'raw', label: '原始投入分钟' },
] as const;

const CATEGORY_OPTIONS = [
  { value: '', label: '全部类别' },
  ...CATEGORY_KEYS.map((key) => ({ value: key, label: `${CATEGORY_LABELS[key]}（${key}）` })),
];

export default function EffortPage({ renderRecordActions }: EffortPageProps = {}) {
  usePageTitle('Effort 统计');
  const session = useSession();

  let body: ReactNode;
  if (session.isPending) {
    body = <Spinner label="正在读取应用状态" />;
  } else if (session.isError) {
    body = <ErrorNotice error={session.error} title="无法读取应用状态" onRetry={() => void session.refetch()} />;
  } else if (!session.data.initialized) {
    body = (
      <Card>
        <EmptyState
          title="还没有初始化计划"
          description="Effort 统计只来自实际记录。请先在今日页选择计划起始日期，之后计时或补记的投入会显示在这里。"
          action={
            <Link className="btn btn-primary" to="/">
              去今日
            </Link>
          }
        />
      </Card>
    );
  } else {
    body = <EffortView renderRecordActions={renderRecordActions} />;
  }

  return (
    <div className="page effort-page">
      <header className="effort-page-header">
        <h1>Effort 统计</h1>
        <p className="text-muted">
          只根据你确认过的实际记录计算。计划、任务完成状态、提交数都不会让方格变色。
        </p>
      </header>
      {body}
    </div>
  );
}

function EffortView({ renderRecordActions }: EffortPageProps) {
  const tz = useTimezone();
  const today = todayInTz(tz, estimateServerNowMs());
  const [range, setRange] = useState<HeatRange>('16w');
  const [metric, setMetric] = useState<HeatMetric>('effort');
  const [category, setCategory] = useState<Category | ''>('');
  // undefined = let the backend apply the `include_class_default` setting; the response says what it used.
  const [includeClass, setIncludeClass] = useState<boolean | undefined>(undefined);
  const [selected, setSelected] = useState<string | null>(null);

  const { start, end } = rangeFor(range, today);
  const summary = useEffortSummary({ start, end, include_class: includeClass, category: category || null });
  const data = summary.data;

  const dayMap = useMemo(() => new Map<string, EffortDay>((data?.days ?? []).map((d) => [d.date, d])), [data]);
  const grid = useMemo(() => buildEffortGrid(data?.days ?? [], metric, range, today), [data, metric, range, today]);
  const effectiveInclude = includeClass ?? data?.include_class ?? true;
  const selectedDate = selected ?? today;
  const filtered = Boolean(category) || !effectiveInclude;

  return (
    <>
      <section className="card effort-controls" aria-label="统计条件">
        <Segmented label="时间范围" showLabel options={RANGE_OPTIONS} value={range} onChange={setRange} />
        <Segmented label="热力图口径" showLabel options={METRIC_OPTIONS} value={metric} onChange={setMetric} />
        <Select
          label="类别"
          fieldClassName="effort-category"
          options={CATEGORY_OPTIONS}
          value={category}
          onChange={(e) => setCategory(e.target.value as Category | '')}
        />
        <label className="effort-check">
          <input
            type="checkbox"
            checked={effectiveInclude}
            onChange={(e) => setIncludeClass(e.target.checked)}
          />
          包含已确认的课堂投入
        </label>
      </section>

      {summary.isError && (
        <ErrorNotice error={summary.error} title="无法读取 effort 统计" onRetry={() => void summary.refetch()} />
      )}

      {data ? (
        <TotalsCard summary={data} busy={summary.isPlaceholderData} includeClass={effectiveInclude} />
      ) : (
        !summary.isError && <Spinner label="正在读取 effort 统计" />
      )}

      <Card title="Effort 热力图" className="effort-heat-card">
        {data && data.totals.record_count === 0 && !summary.isPlaceholderData && (
          <EmptyState
            title={filtered ? '当前筛选条件下没有实际记录' : '还没有实际记录'}
            description={
              filtered
                ? '换一个类别、打开“包含已确认的课堂投入”，或切换到最近一年看看。'
                : '在今日页计时或补记后这里才会有颜色。计划本身不会让方格变色。'
            }
            action={
              filtered ? undefined : (
                <Link className="btn btn-secondary btn-sm" to="/">
                  去今日记录
                </Link>
              )
            }
          />
        )}
        {data ? (
          <Heatmap
            grid={grid}
            days={dayMap}
            metric={metric}
            selected={selectedDate}
            onSelect={setSelected}
            busy={summary.isPlaceholderData}
          />
        ) : (
          summary.isPending && <Spinner label="正在生成热力图" />
        )}
      </Card>

      <Card
        title="当天明细"
        className="effort-detail-card"
        actions={
          selectedDate !== today ? (
            <Button size="sm" variant="ghost" onClick={() => setSelected(null)}>
              回到今天
            </Button>
          ) : undefined
        }
      >
        <DayDetail
          date={selectedDate}
          today={today}
          includeClass={includeClass}
          renderRecordActions={renderRecordActions}
        />
        <p className="effort-small text-muted">
          明细只读。补记或修正记录请到
          <Link to="/">今日页</Link>；修改计划不会改变这里的实际投入。
        </p>
      </Card>
    </>
  );
}

function TotalsCard({
  summary,
  busy,
  includeClass,
}: {
  summary: EffortSummary;
  busy: boolean;
  includeClass: boolean;
}) {
  const t = summary.totals;
  const scope = summary.category ? `仅 ${categoryLabel(summary.category)}` : '全部类别';
  const hasCategories = Object.keys(t.by_category).length > 0;
  return (
    <Card
      title={`范围合计 · ${formatDateZh(summary.start, { year: false })}–${formatDateZh(summary.end, { year: false })}`}
      className="effort-totals"
      aria-busy={busy || undefined}
    >
      <p className="effort-note">
        {scope}；{includeClass ? '包含' : '不包含'}已确认的课堂投入（课表本身不会自动计入）。
      </p>
      <dl className="effort-stats">
        <div className="effort-stat">
          <dt>原始投入</dt>
          <dd className="effort-stat-value tabular" data-testid="total-raw">
            {formatDuration(t.raw_seconds)}
          </dd>
          <dd className="effort-stat-note">已确认的实际活动时间，不含暂停和休息。</dd>
        </div>
        <div className="effort-stat">
          <dt>加权 effort</dt>
          <dd className="effort-stat-value tabular" data-testid="total-effort">
            {formatEffort(t.effort_seconds)}
          </dd>
          <dd className="effort-stat-note">每段实际分钟 × 记录当时的投入权重，求和后再取整。</dd>
        </div>
        <div className="effort-stat is-plan">
          <dt>计划工作时长</dt>
          <dd className="effort-stat-value tabular" data-testid="total-planned">
            {formatMinutes(t.planned_work_minutes)}
          </dd>
          <dd className="effort-stat-note">
            这是计划，不是投入
            {t.planned_class_minutes > 0 ? `；另有计划课堂 ${formatMinutes(t.planned_class_minutes)}` : ''}。
          </dd>
        </div>
      </dl>
      <p className="effort-small text-muted">
        有记录的日期 {t.active_days} 天 · {t.record_count} 条记录 · 已完成 {t.blocks_done} 项 · 部分完成{' '}
        {t.blocks_partial} 项（完成状态不会生成投入时间）
      </p>
      <h3 className="effort-subtitle">按类别</h3>
      {hasCategories ? (
        <CategoryTable byCategory={t.by_category} caption="范围内各类别的原始投入和加权 effort" />
      ) : (
        <p className="text-muted">这个范围内还没有实际记录。</p>
      )}
      <p className="effort-note">
        加权 effort 的权重是用户自定义的记录口径，不是科学生产力评分。每条记录保存当时的权重快照，之后在设置里修改权重不会改变过去的记录。
      </p>
    </Card>
  );
}
