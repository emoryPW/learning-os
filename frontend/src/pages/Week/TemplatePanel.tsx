/**
 * The weekly template that generates future weeks, its totals against the weekly budget, and the entry points for
 * "修改之后的模板". Edits here never touch today, past dates or actual records.
 */
import { useState } from 'react';
import { usePlanStatus, usePlanTemplate, type TemplateBlock, type TemplateSet } from '../../api';
import { Badge, Button, ErrorNotice, Spinner } from '../../components/ui';
import { formatMinutes } from '../../lib/format';
import { formatDateZh, weekdayLabelZh } from '../../lib/time';
import { TemplateChangeDialog, type TemplateEditTarget } from './TemplateChangeDialog';
import { categoryLabel, DEPTH_LABELS, KIND_LABELS, WEEKDAY_KEYS } from './labels';
import { LockIcon } from './WeekGrid';

function SlotRow({ slot, onEdit }: { slot: TemplateBlock; onEdit: (t: TemplateEditTarget) => void }) {
  const label = `${slot.weekday_label} ${slot.start_time}「${slot.title}」`;
  return (
    <li className={`wk-slot wk-block-${slot.kind}`} data-slot-key={slot.slot_key}>
      <span className="wk-block-time tabular">
        {slot.start_time}–{slot.end_time}
      </span>
      <span className="wk-slot-title">
        {slot.protected && (
          <>
            <LockIcon />
            <span className="visually-hidden">受保护的固定课程：</span>
          </>
        )}
        {slot.title}
        <span className="text-muted">
          {' '}
          · {KIND_LABELS[slot.kind]}
          {slot.kind === 'work' && slot.category ? ` · ${categoryLabel(slot.category)}` : ''}
          {slot.depth ? ` · ${DEPTH_LABELS[slot.depth]}` : ''}
          {slot.kind === 'class' && slot.course_code ? ` · ${slot.course_code}` : ''}
          {slot.kind === 'class' && slot.location ? ` · ${slot.location}` : ''}
        </span>
      </span>
      {slot.kind === 'work' && !slot.protected ? (
        <span className="wk-slot-actions">
          <Button size="sm" variant="ghost" onClick={() => onEdit({ mode: 'set', slot })} aria-label={`改模板：${label}`}>
            改模板
          </Button>
          <Button size="sm" variant="ghost" onClick={() => onEdit({ mode: 'remove', slot })} aria-label={`移除：${label}`}>
            移除
          </Button>
        </span>
      ) : slot.protected ? (
        <span className="wk-slot-actions text-muted">受保护</span>
      ) : null}
    </li>
  );
}

function SetSummary({ set }: { set: TemplateSet }) {
  const t = set.totals;
  return (
    <div className="wk-template-summary">
      <p>
        <strong>{set.label ?? set.id}</strong>，{formatDateZh(set.effective_from)} 起生效。
      </p>
      <p className="tabular">
        固定任务 {formatMinutes(t.work_minutes)} / 周预算 {formatMinutes(t.target_total_minutes)}{' '}
        {t.matches_budget ? (
          <Badge tone="accent">与周预算一致</Badge>
        ) : (
          <Badge tone="warning">与周预算不一致</Badge>
        )}
      </p>
      <p className="text-muted tabular">
        课堂 {formatMinutes(t.class_minutes)}（单独统计）· 晚间机动容量 {formatMinutes(t.flex_minutes)}
        （不计入固定任务时长）· 休息 {formatMinutes(t.break_minutes)}（不计入工作时长）
      </p>
    </div>
  );
}

interface TemplatePanelProps {
  /** The viewed week's Monday: the template set in force on that date is shown. */
  weekStart: string;
  today: string;
}

export function TemplatePanel({ weekStart, today }: TemplatePanelProps) {
  const query = usePlanTemplate(weekStart);
  const planStart = usePlanStatus().data?.plan_start_date ?? null;
  const [target, setTarget] = useState<TemplateEditTarget | null>(null);
  const data = query.data;
  const set = data ? (data.sets.find((s) => s.id === data.active_set_id) ?? data.sets[0]) : undefined;

  return (
    <section className="card wk-template" aria-labelledby="wk-template-title">
      <header className="card-header">
        <h2 id="wk-template-title" className="card-title">
          每周模板（修改之后的模板）
        </h2>
        {set && (
          <div className="card-actions">
            <Button size="sm" onClick={() => setTarget({ mode: 'add' })}>
              新增模板时段
            </Button>
            <Button size="sm" onClick={() => setTarget({ mode: 'budget' })}>
              调整周预算
            </Button>
          </div>
        )}
      </header>
      <p className="wk-scope wk-scope-template">
        <strong>修改之后的模板</strong>：选择一个晚于今天的生效日期，从那天起之后的每一周都会按新模板生成。今天和过去的计划、已单独修改过的块、实际投入都不会被改写。只想改某一天，请用上面周视图里的「仅修改这一次」。
      </p>
      {query.isPending ? (
        <Spinner label="正在加载模板" />
      ) : query.isError ? (
        <ErrorNotice error={query.error} title="模板加载失败" onRetry={() => void query.refetch()} />
      ) : !set ? (
        <p className="wk-muted-line">还没有每周模板。请先在「今日」页初始化计划。</p>
      ) : (
        <>
          <p className="text-muted">显示 {formatDateZh(weekStart)} 这一周使用的模板版本。</p>
          <SetSummary set={set} />
          {data && data.sets.length > 1 && (
            <details className="wk-sets">
              <summary>全部模板版本（{data.sets.length}）</summary>
              <ul className="wk-change-list">
                {[...data.sets]
                  .sort((a, b) => a.effective_from.localeCompare(b.effective_from))
                  .map((s) => (
                    <li key={s.id}>
                      {formatDateZh(s.effective_from)} 起：{s.label ?? s.id}
                      {s.id === set.id ? '（本周使用）' : ''}
                    </li>
                  ))}
              </ul>
            </details>
          )}
          <div className="wk-template-days">
            {WEEKDAY_KEYS.map((_, wd) => {
              const slots = set.blocks
                .filter((b) => b.weekday === wd)
                .sort((a, b) => a.start_time.localeCompare(b.start_time) || a.sort - b.sort);
              return (
                <details key={wd} className="wk-template-day">
                  <summary>
                    {weekdayLabelZh(wd)}
                    <span className="text-muted tabular">
                      {' '}
                      · 固定任务{' '}
                      {formatMinutes(slots.filter((s) => s.kind === 'work').reduce((n, s) => n + s.duration_minutes, 0))}
                    </span>
                  </summary>
                  {slots.length === 0 ? (
                    <p className="wk-muted-line">这一天模板里没有时段（上课和恢复日默认留空）。</p>
                  ) : (
                    <ol className="wk-slots">
                      {slots.map((s) => (
                        <SlotRow key={s.slot_key} slot={s} onEdit={setTarget} />
                      ))}
                    </ol>
                  )}
                </details>
              );
            })}
          </div>
        </>
      )}
      {target && set && data && (
        <TemplateChangeDialog
          target={target}
          today={today}
          set={set}
          sets={data.sets}
          planStart={planStart}
          onClose={() => setTarget(null)}
        />
      )}
    </section>
  );
}
