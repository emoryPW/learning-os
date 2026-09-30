import type { TodayView } from '../../api';
import { formatDuration, formatEffort, formatMinutes } from '../../lib/format';

/** Planned, actual and weighted effort, always as three separate numbers. */
export function TotalsCard({ today }: { today: TodayView }) {
  const t = today.totals;
  const work = today.blocks.filter((b) => b.kind === 'work');
  const done = work.filter((b) => b.status === 'done').length;
  const partial = work.filter((b) => b.status === 'partial').length;
  return (
    <section className="card today-totals" aria-label="今日计划与投入" data-testid="totals">
      <div className="today-total" data-testid="total-planned">
        <p className="today-total-label">计划时长</p>
        <p className="today-total-value">{formatMinutes(t.planned_work_minutes)}</p>
        <p className="today-total-sub">
          {t.planned_class_minutes > 0 ? `另有课堂 ${formatMinutes(t.planned_class_minutes)}，单独计。` : '不含课堂与休息。'}
          {t.flex_minutes > 0 ? ` 机动容量 ${formatMinutes(t.flex_minutes)} 不计入。` : ''}
          {work.length > 0 ? ` 完成 ${done}/${work.length} 项${partial ? `，部分完成 ${partial} 项` : ''}。` : ''}
        </p>
      </div>
      <div className="today-total" data-testid="total-actual">
        <p className="today-total-label">实际投入</p>
        <p className="today-total-value">{formatDuration(t.actual_raw_seconds)}</p>
        <p className="today-total-sub">
          已确认的记录，不含暂停和休息{today.include_class ? '；含你确认过的课堂投入' : '；不含课堂'}。
        </p>
      </div>
      <div className="today-total" data-testid="total-effort">
        <p className="today-total-label">加权 effort</p>
        <p className="today-total-value">{formatEffort(t.actual_effort_seconds)}</p>
        <p className="today-total-sub">每段实际分钟 × 你选的投入权重。这是你自己的记录口径，不是生产力评分。</p>
      </div>
    </section>
  );
}
