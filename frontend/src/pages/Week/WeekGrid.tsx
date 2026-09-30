/**
 * The seven days of one week, Monday first. Each block shows its time, kind and status; protected courses show a
 * lock, course code and location and offer no edit/cancel buttons. Everything here is plain text.
 */
import type { PlanBlock, PlanDay } from '../../api';
import { Badge, Button, cx, type BadgeTone } from '../../components/ui';
import { formatMinutes } from '../../lib/format';
import { formatDateZh } from '../../lib/time';
import type { BlockEditTarget } from './BlockEditorDialog';
import { categoryLabel, DAY_TYPE_LABELS, DEPTH_LABELS, KIND_LABELS, STATUS_LABELS } from './labels';

const DAY_TONES: Record<PlanDay['day_type'], BadgeTone> = {
  focus: 'accent',
  class: 'info',
  recovery: 'neutral',
};

const STATUS_TONES: Record<PlanBlock['status'], BadgeTone> = {
  planned: 'neutral',
  done: 'accent',
  partial: 'info',
  skipped: 'neutral',
  cancelled: 'neutral',
};

export function LockIcon() {
  return (
    <svg className="wk-lock" viewBox="0 0 16 16" width="14" height="14" aria-hidden="true" focusable="false">
      <rect x="3" y="7" width="10" height="7" rx="1.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
      <path d="M5.5 7V5a2.5 2.5 0 0 1 5 0v2" fill="none" stroke="currentColor" strokeWidth="1.5" />
    </svg>
  );
}

function sortBlocks(blocks: readonly PlanBlock[]): PlanBlock[] {
  return [...blocks].sort((a, b) =>
    a.start_time === b.start_time ? a.end_time.localeCompare(b.end_time) : a.start_time.localeCompare(b.start_time),
  );
}

interface BlockItemProps {
  block: PlanBlock;
  editable: boolean;
  onEdit: (target: BlockEditTarget) => void;
}

function BlockItem({ block, editable, onEdit }: BlockItemProps) {
  const isWork = block.kind === 'work';
  return (
    <li className={cx('wk-block', `wk-block-${block.kind}`)} data-block-id={block.id}>
      <div className="wk-block-head">
        <span className="wk-block-time tabular">
          {block.start_time}–{block.end_time}
        </span>
        <span className="wk-block-kind">{KIND_LABELS[block.kind]}</span>
      </div>
      <p className="wk-block-title">
        {block.protected && (
          <>
            <LockIcon />
            <span className="visually-hidden">受保护的固定课程：</span>
          </>
        )}
        {block.title}
      </p>
      {block.kind === 'class' && (block.course_code || block.location) && (
        <p className="wk-block-meta">{[block.course_code, block.location].filter(Boolean).join(' · ')}</p>
      )}
      {(isWork || block.status !== 'planned') && (
        <div className="wk-block-badges">
          {isWork && block.category && <span className="wk-block-meta">{categoryLabel(block.category)}</span>}
          {block.depth && <Badge tone={block.depth === 'deep' ? 'accent' : 'neutral'}>{DEPTH_LABELS[block.depth]}</Badge>}
          {block.status !== 'planned' && <Badge tone={STATUS_TONES[block.status]}>{STATUS_LABELS[block.status]}</Badge>}
          {block.customized && <Badge tone="info">已单独修改</Badge>}
        </div>
      )}
      {block.kind === 'flex' && <p className="wk-block-meta">可选，不计入固定任务时长和完成率</p>}
      {block.note && <p className="wk-block-note">{block.note}</p>}
      {block.protected ? (
        <p className="wk-block-meta">固定课程受保护，不能在这里修改或取消。</p>
      ) : (
        editable && (
          <div className="wk-block-actions">
            <Button size="sm" variant="ghost" onClick={() => onEdit({ mode: 'edit', block })} aria-label={`修改「${block.title}」`}>
              修改
            </Button>
            {isWork && (
              <Button
                size="sm"
                variant="ghost"
                onClick={() => onEdit({ mode: 'cancel', block })}
                aria-label={`取消这一次「${block.title}」`}
              >
                取消这一次
              </Button>
            )}
          </div>
        )
      )}
    </li>
  );
}

interface WeekGridProps {
  days: readonly PlanDay[];
  today: string;
  onEdit: (target: BlockEditTarget) => void;
}

export function WeekGrid({ days, today, onEdit }: WeekGridProps) {
  return (
    <div className="wk-grid">
      {days.map((day) => {
        const past = day.date < today;
        const blocks = sortBlocks(day.blocks.filter((b) => b.status !== 'cancelled'));
        const t = day.totals;
        const headingId = `wk-day-${day.date}`;
        return (
          <section
            key={day.date}
            className={cx('wk-day', `wk-day-${day.day_type}`, day.date === today && 'wk-day-today', past && 'wk-day-past')}
            aria-labelledby={headingId}
          >
            <header className="wk-day-head">
              <h3 id={headingId} className="wk-day-title">
                {day.weekday_label} <span className="wk-day-date">{formatDateZh(day.date, { year: false })}</span>
              </h3>
              <div className="wk-day-badges">
                <Badge tone={DAY_TONES[day.day_type]}>{DAY_TYPE_LABELS[day.day_type]}</Badge>
                {day.date === today && <Badge className="wk-today-badge">今天</Badge>}
              </div>
              {day.materialized && (
                <p className="wk-day-totals tabular">
                  固定任务 {formatMinutes(t.planned_work_minutes)}
                  {t.class_minutes > 0 && ` · 课堂 ${formatMinutes(t.class_minutes)}`}
                  {t.flex_minutes > 0 && ` · 机动 ${formatMinutes(t.flex_minutes)}`}
                </p>
              )}
            </header>
            {!day.materialized ? (
              <p className="wk-muted-line">这一天还没有生成计划。</p>
            ) : blocks.length === 0 ? (
              <p className="wk-muted-line">
                {day.day_type === 'focus' ? '这一天没有安排。' : '没有额外安排，留给上课和恢复。'}
              </p>
            ) : (
              <ol className="wk-blocks">
                {blocks.map((b) => (
                  <BlockItem key={b.id} block={b} editable={!past} onEdit={onEdit} />
                ))}
              </ol>
            )}
            {past ? (
              day.materialized && <p className="wk-muted-line">过去的计划保持原样。</p>
            ) : (
              day.materialized && (
                <div className="wk-day-foot">
                  <Button
                    size="sm"
                    variant="secondary"
                    onClick={() => onEdit({ mode: 'add', date: day.date })}
                    aria-label={`在这一天新增任务：${day.weekday_label} ${day.date}`}
                  >
                    在这一天新增任务
                  </Button>
                </div>
              )
            )}
          </section>
        );
      })}
    </div>
  );
}
