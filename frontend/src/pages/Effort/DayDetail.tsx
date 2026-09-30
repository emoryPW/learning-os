import { useId, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import { useEffortDay, type EffortDetailBlock, type EffortDetailRecord, type LocalPoint } from '../../api';
import { Badge, EmptyState, ErrorNotice, Spinner } from '../../components/ui';
import { formatDuration, formatEffort, formatMinutes } from '../../lib/format';
import { formatDateZh } from '../../lib/time';
import {
  blockKindLabel,
  blockStatusLabel,
  categoryLabel,
  effortLevelLabel,
  orderedCategories,
  sourceLabel,
} from './labels';

export interface DayDetailProps {
  /** Local date (YYYY-MM-DD) in the user's time zone. */
  date: string;
  /** Local today, used only for the "今天" badge. */
  today: string;
  /** Omit to use the backend's `include_class_default` setting. */
  includeClass?: boolean;
  /**
   * Extension point for editing records later. Whatever this returns is rendered at the end of each record row,
   * e.g. an "编辑" button that opens the shared record form for `record.id`. The detail itself stays read-only.
   */
  renderRecordActions?: (record: EffortDetailRecord) => ReactNode;
}

const REVIEW_QUESTIONS = [
  ['done_text', '今天完成了什么？'],
  ['blocked_text', '卡在哪里？'],
  ['tomorrow_text', '明天最重要的一件事是什么？'],
] as const;

/** Only http(s) links become anchors; anything else is shown as plain text. */
function safeHref(link: string): string | null {
  return /^https?:\/\//i.test(link) ? link : null;
}

function pointText(point: LocalPoint, day: string): string {
  const prefix = point.date === day ? '' : `${formatDateZh(point.date, { year: false })} `;
  const fold = point.fold == null ? '' : point.fold === 0 ? '（重复时刻·第一次）' : '（重复时刻·第二次）';
  return `${prefix}${point.time}${fold}`;
}

function recordTitle(r: EffortDetailRecord): string {
  return r.title || r.block_title || categoryLabel(r.category);
}

function BlockLine({ block }: { block: EffortDetailBlock }) {
  const nonWork = block.kind === 'break' || block.kind === 'flex';
  return (
    <li className={nonWork ? 'effort-block is-muted' : 'effort-block'}>
      <span className="effort-time tabular">
        {block.start_time}–{block.end_time}
      </span>
      <span className="effort-block-title">{block.title}</span>
      <span className="effort-block-meta">
        {block.kind !== 'work' && <Badge>{blockKindLabel(block.kind)}</Badge>}
        {block.protected && <Badge tone="info">固定课程</Badge>}
        {!nonWork && block.status !== 'planned' && <Badge tone="accent">{blockStatusLabel(block.status)}</Badge>}
        <span className="text-muted">计划 {formatMinutes(block.duration_minutes)}</span>
        {block.record_count > 0 && <span>已记录 {formatDuration(block.actual_seconds)}</span>}
      </span>
    </li>
  );
}

function RecordLine({
  record,
  day,
  renderActions,
}: {
  record: EffortDetailRecord;
  day: string;
  renderActions?: (record: EffortDetailRecord) => ReactNode;
}) {
  const crossesMidnight = record.local_start.date !== day || record.local_end.date !== day;
  const href = record.output_link ? safeHref(record.output_link) : null;
  const actions = renderActions?.(record);
  return (
    <li className="effort-record" data-record-id={record.id}>
      <div className="effort-record-head">
        <span className="effort-time tabular">
          {pointText(record.local_start, day)}–{pointText(record.local_end, day)}
        </span>
        <span className="effort-record-title">{recordTitle(record)}</span>
        {record.block_title && record.title && record.title !== record.block_title && (
          <span className="text-muted">（计划：{record.block_title}）</span>
        )}
      </div>
      <div className="effort-record-meta">
        <Badge>{categoryLabel(record.category)}</Badge>
        <span>
          {effortLevelLabel(record.level)} ×{record.weight_snapshot}
        </span>
        <span>原始 {formatDuration(record.raw_seconds)}</span>
        <span>加权 {formatEffort(record.effort_seconds)}</span>
        <span className="text-muted">{sourceLabel(record.source)}</span>
        {record.is_class && (
          <Badge tone="info">{record.counted ? '课堂' : '课堂，本次统计未计入'}</Badge>
        )}
        {record.level === 'rest' && <span className="text-muted">休息/等待不计入投入</span>}
      </div>
      {crossesMidnight && <p className="effort-small text-muted">跨午夜：这里只计入当天的部分。</p>}
      {record.tags.length > 0 && <p className="effort-small text-muted">标签：{record.tags.join('、')}</p>}
      {record.note && <p className="effort-record-note">{record.note}</p>}
      {record.output_link &&
        (href ? (
          <a className="effort-small" href={href} target="_blank" rel="noopener noreferrer">
            产出链接
          </a>
        ) : (
          <p className="effort-small">产出：{record.output_link}</p>
        ))}
      {actions != null && <div className="effort-record-actions">{actions}</div>}
    </li>
  );
}

/** Read-only detail behind one heatmap cell. Plan, actual time and weighted effort are always separate numbers. */
export function DayDetail({ date, today, includeClass, renderRecordActions }: DayDetailProps) {
  const headingId = useId();
  const query = useEffortDay(date, { include_class: includeClass });
  const title = formatDateZh(date, { weekday: true });

  if (query.isPending) {
    return (
      <div className="effort-detail">
        <h3 className="effort-detail-title">{title}</h3>
        <Spinner label="正在读取当天明细" />
      </div>
    );
  }
  if (query.isError) {
    return (
      <div className="effort-detail">
        <h3 className="effort-detail-title">{title}</h3>
        <ErrorNotice error={query.error} title="无法读取当天明细" onRetry={() => void query.refetch()} />
      </div>
    );
  }

  const d = query.data;
  const t = d.totals;
  const categories = orderedCategories(Object.keys(d.by_category));
  return (
    <section className="effort-detail" aria-labelledby={headingId} data-testid="effort-day-detail">
      <header className="effort-detail-header">
        <h3 id={headingId} className="effort-detail-title">
          {title}
        </h3>
        <div className="effort-badges">
          <Badge tone={d.day_type === 'class' ? 'info' : 'neutral'}>{d.day_type_label}</Badge>
          {d.is_rest_day && <Badge>休息日</Badge>}
          {date === today && <Badge tone="accent">今天</Badge>}
          {d.is_future && <Badge>未来日期</Badge>}
          {!d.include_class && <Badge>不含课堂投入</Badge>}
        </div>
      </header>
      <p className="visually-hidden" role="status">
        已显示 {title} 的明细
      </p>

      <dl className="effort-stats effort-stats-compact">
        <div className="effort-stat">
          <dt>原始投入</dt>
          <dd className="tabular" data-testid="detail-raw">
            {formatDuration(t.raw_seconds)}
          </dd>
        </div>
        <div className="effort-stat">
          <dt>加权 effort</dt>
          <dd className="tabular" data-testid="detail-effort">
            {formatEffort(t.effort_seconds)}
          </dd>
        </div>
        <div className="effort-stat is-plan">
          <dt>计划工作时长（计划）</dt>
          <dd className="tabular">{formatMinutes(t.planned_work_minutes)}</dd>
        </div>
        {t.planned_class_minutes > 0 && (
          <div className="effort-stat is-plan">
            <dt>计划课堂时长（计划）</dt>
            <dd className="tabular">{formatMinutes(t.planned_class_minutes)}</dd>
          </div>
        )}
      </dl>
      {t.flex_minutes > 0 && (
        <p className="effort-small text-muted">
          晚间机动容量 {formatMinutes(t.flex_minutes)}：不算计划任务，也不算投入。
        </p>
      )}

      <section className="effort-detail-section" aria-label="实际投入记录">
        <h4>实际投入记录（{d.records.length} 条）</h4>
        {d.records.length === 0 ? (
          <EmptyState
            title="这一天没有实际记录"
            description={
              d.is_future ? '未来日期不会有实际记录。' : '计划本身不会计入投入。需要补记时，到今日页计时或手动补记。'
            }
            action={
              d.is_future ? undefined : (
                <Link className="btn btn-secondary btn-sm" to="/">
                  去今日补记
                </Link>
              )
            }
          />
        ) : (
          <ul className="effort-list">
            {d.records.map((r) => (
              <RecordLine key={r.id} record={r} day={date} renderActions={renderRecordActions} />
            ))}
          </ul>
        )}
      </section>

      {categories.length > 0 && (
        <section className="effort-detail-section" aria-label="当天各类别时间">
          <h4>各类别时间</h4>
          <CategoryTable byCategory={d.by_category} keys={categories} />
        </section>
      )}

      <section className="effort-detail-section" aria-label="完成与部分完成的任务">
        <h4>完成情况</h4>
        {d.completed_blocks.length === 0 && d.partial_blocks.length === 0 ? (
          <p className="text-muted">没有标记为完成或部分完成的任务。</p>
        ) : (
          <ul className="effort-list">
            {d.completed_blocks.map((b) => (
              <li key={b.id} className="effort-task">
                <Badge tone="accent">已完成</Badge> <span className="effort-time tabular">{b.start_time}</span>{' '}
                {b.title}
              </li>
            ))}
            {d.partial_blocks.map((b) => (
              <li key={b.id} className="effort-task">
                <Badge>部分完成</Badge> <span className="effort-time tabular">{b.start_time}</span> {b.title}
              </li>
            ))}
          </ul>
        )}
        <p className="effort-small text-muted">完成状态和投入时长分开统计：标记完成不会生成投入时间。</p>
      </section>

      <section className="effort-detail-section" aria-label="当天复盘">
        <h4>复盘</h4>
        {d.review.has_review ? (
          <dl className="effort-review">
            {REVIEW_QUESTIONS.map(([key, question]) => (
              <div key={key}>
                <dt>{question}</dt>
                <dd className={d.review[key] ? undefined : 'text-muted'}>{d.review[key] || '未填写'}</dd>
              </div>
            ))}
          </dl>
        ) : (
          <p className="text-muted">这一天没有填写复盘。</p>
        )}
      </section>

      <section className="effort-detail-section" aria-label="当天计划">
        <h4>当天计划（{d.plan_blocks.length} 项，计划不代表实际投入）</h4>
        {d.plan_blocks.length === 0 ? (
          <p className="text-muted">这一天没有计划块。</p>
        ) : (
          <ul className="effort-list effort-plan">
            {d.plan_blocks.map((b) => (
              <BlockLine key={b.id} block={b} />
            ))}
          </ul>
        )}
      </section>
    </section>
  );
}

export interface CategoryTableProps {
  byCategory: Record<string, { raw_seconds: number; effort_seconds: number }>;
  keys?: readonly string[];
  caption?: string;
}

/** Raw and weighted time per category, one row each (a record belongs to exactly one category). */
export function CategoryTable({ byCategory, keys, caption }: CategoryTableProps) {
  const rows = keys ?? orderedCategories(Object.keys(byCategory));
  return (
    <div className="effort-table-wrap">
      <table className="effort-table">
        {caption && <caption className="visually-hidden">{caption}</caption>}
        <thead>
          <tr>
            <th scope="col">类别</th>
            <th scope="col">原始投入</th>
            <th scope="col">加权 effort</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((key) => {
            const v = byCategory[key];
            if (!v) return null;
            return (
              <tr key={key} data-category={key}>
                <th scope="row">
                  {categoryLabel(key)} <span className="effort-key">{key}</span>
                </th>
                <td className="tabular">{formatDuration(v.raw_seconds)}</td>
                <td className="tabular">{formatEffort(v.effort_seconds)}</td>
              </tr>
            );
          })}
        </tbody>
      </table>
    </div>
  );
}
