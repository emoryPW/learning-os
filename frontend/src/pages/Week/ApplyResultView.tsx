/**
 * Renders an ApplyResult (dry run or rejected apply): blocking errors with the conflicting blocks, warnings with
 * explicit acknowledgement checkboxes, what each operation changes, and the daily/weekly load before and after.
 * Everything is plain text; values from the plan are never rendered as HTML.
 */
import type { ReactNode } from 'react';
import type { ApplyIssue, ApplyResult, ApplyWarning, ChangeItem, DailyLoad, SkippedItem, WeeklyLoad } from '../../api';
import { Badge, Button, ErrorNotice } from '../../components/ui';
import { formatMinutes } from '../../lib/format';
import { formatDateZh, isValidDateStr, weekdayLabelZh } from '../../lib/time';
import {
  categoryLabel,
  DAY_TYPE_LABELS,
  DEPTH_LABELS,
  FIELD_LABELS,
  groupLabel,
  KIND_LABELS,
  orderedGroups,
  STATUS_LABELS,
  warningLabel,
} from './labels';
import { blockingErrors, type ReviewFlow } from './useReviewFlow';

const MAX_CHANGES_SHOWN = 40;

type Row = Record<string, unknown>;

function str(value: unknown): string {
  return typeof value === 'string' ? value : value === null || value === undefined ? '' : String(value);
}

function dateLabel(date: string | null | undefined): string {
  if (!date || !isValidDateStr(date)) return date ?? '';
  return formatDateZh(date, { year: false, weekday: true });
}

export function signedMinutes(delta: number): string {
  if (delta === 0) return '不变';
  return `${delta > 0 ? '+' : '−'}${formatMinutes(Math.abs(delta))}`;
}

function fieldValue(field: string, value: unknown): string {
  if (value === null || value === undefined || value === '') return '（空）';
  const text = str(value);
  if (field === 'category') return categoryLabel(text);
  if (field === 'depth') return (DEPTH_LABELS as Record<string, string>)[text] ?? text;
  if (field === 'status') return (STATUS_LABELS as Record<string, string>)[text] ?? text;
  if (field === 'kind') return (KIND_LABELS as Record<string, string>)[text] ?? text;
  if (field === 'date') return dateLabel(text);
  return text;
}

function blockLine(row: Row | null | undefined): string {
  if (!row) return '';
  return `${dateLabel(str(row.date))} ${str(row.start_time)}–${str(row.end_time)}「${str(row.title)}」`;
}

// ------------------------------------------------------------------ errors

interface BriefLike {
  title?: unknown;
  date?: unknown;
  start_time?: unknown;
  end_time?: unknown;
  kind?: unknown;
  slot_key?: unknown;
}

function asBriefs(value: unknown): BriefLike[] {
  return Array.isArray(value) ? value.filter((v): v is BriefLike => typeof v === 'object' && v !== null) : [];
}

function ConflictDetails({ issue }: { issue: ApplyIssue }) {
  const details = issue.details ?? {};
  const blocks = asBriefs(details.blocks);
  if (blocks.length > 0) {
    return (
      <ul className="wk-conflict" aria-label="冲突的两个计划块">
        {blocks.map((b, i) => (
          <li key={i}>
            <span className="tabular">
              {str(b.start_time)}–{str(b.end_time)}
            </span>{' '}
            「{str(b.title)}」
            <span className="text-muted">
              {' '}
              {dateLabel(str(b.date))}
              {b.kind ? ` · ${fieldValue('kind', b.kind)}` : ''}
            </span>
          </li>
        ))}
      </ul>
    );
  }
  const conflicts = Array.isArray(details.conflicts) ? (details.conflicts as { weekday?: unknown; slots?: unknown }[]) : [];
  if (conflicts.length > 0) {
    return (
      <ul className="wk-conflict" aria-label="模板里重叠的时段">
        {conflicts.map((c, i) => (
          <li key={i}>
            {typeof c.weekday === 'number' ? weekdayLabelZh(c.weekday) : ''}：
            {asBriefs(c.slots)
              .map((s) => `${str(s.slot_key)} ${str(s.start_time)}–${str(s.end_time)}「${str(s.title)}」`)
              .join(' 与 ')}
          </li>
        ))}
      </ul>
    );
  }
  return null;
}

export function IssueList({ issues, title = '不能保存' }: { issues: readonly ApplyIssue[]; title?: string }) {
  if (issues.length === 0) return null;
  return (
    <div className="notice notice-danger" role="alert">
      <p className="notice-title">{title}</p>
      <ul className="wk-issue-list">
        {issues.map((issue, i) => (
          <li key={`${issue.code}-${i}`} data-code={issue.code}>
            <p>{issue.message}</p>
            <ConflictDetails issue={issue} />
            {issue.hint && <p className="notice-hint">{issue.hint}</p>}
          </li>
        ))}
      </ul>
      <p className="notice-hint">整批修改不会部分生效：修正上面的问题后再预览。</p>
    </div>
  );
}

// ------------------------------------------------------------------ warnings

interface WarningListProps {
  warnings: readonly ApplyWarning[];
  needsAck: readonly string[];
  acked: readonly string[];
  onAck?: (code: string, checked: boolean) => void;
}

export function WarningList({ warnings, needsAck, acked, onAck }: WarningListProps) {
  if (warnings.length === 0 && needsAck.length === 0) return null;
  const codes = [...new Set([...warnings.map((w) => w.code), ...needsAck])];
  return (
    <div className="wk-notice wk-notice-warn" role="status">
      <p className="wk-notice-title">需要你确认的提醒</p>
      {codes.map((code) => {
        const items = warnings.filter((w) => w.code === code);
        const needs = needsAck.includes(code);
        return (
          <div key={code} className="wk-warning-group" data-code={code}>
            <ul className="wk-issue-list">
              {items.map((w, i) => (
                <li key={i}>
                  <p>{w.message}</p>
                  {w.hint && <p className="wk-muted-line">{w.hint}</p>}
                </li>
              ))}
            </ul>
            {needs && onAck && (
              <label className="wk-check">
                <input
                  type="checkbox"
                  checked={acked.includes(code)}
                  onChange={(e) => onAck(code, e.target.checked)}
                />
                <span>我已了解并仍要保存：{warningLabel(code)}</span>
              </label>
            )}
          </div>
        );
      })}
      <p className="wk-muted-line">应用不会替你自动调整时间，也不会自动放行；不想保存可以返回修改。</p>
    </div>
  );
}

// ------------------------------------------------------------------ changes

function changedFields(before: Row, after: Row): string[] {
  return Object.keys(FIELD_LABELS).filter((key) => str(before[key]) !== str(after[key]));
}

function ChangeLine({ change }: { change: ChangeItem }) {
  const before = (change.before ?? null) as Row | null;
  const after = (change.after ?? null) as Row | null;
  if (change.entity === 'template_set') {
    if (change.op === 'create' && after) {
      return <li>新建每周模板版本：{dateLabel(str(after.effective_from))} 起生效</li>;
    }
    if (change.op === 'deactivate') return <li>停用同一天生效的旧模板版本 {change.entity_id}</li>;
    return (
      <li>
        模板版本 {change.entity_id}：{change.op}
      </li>
    );
  }
  if (change.entity === 'setting') {
    return <li>修改设置 {change.entity_id}</li>;
  }
  if (change.op === 'create') return <li>新增 {blockLine(after)}</li>;
  if (change.op === 'cancel') return <li>取消 {blockLine(before ?? after)}</li>;
  if (change.op === 'restore') return <li>恢复 {blockLine(after ?? before)}</li>;
  if (before && after) {
    const fields = changedFields(before, after);
    return (
      <li>
        {blockLine(before)}
        {fields.length > 0 && (
          <ul className="wk-diff">
            {fields.map((f) => (
              <li key={f}>
                {FIELD_LABELS[f]}：<del>{fieldValue(f, before[f])}</del> → <ins>{fieldValue(f, after[f])}</ins>
              </li>
            ))}
          </ul>
        )}
      </li>
    );
  }
  return <li>{blockLine(after ?? before)}</li>;
}

function OperationList({ result }: { result: ApplyResult }) {
  const operations = result.operations ?? [];
  if (operations.length === 0) return null;
  return (
    <section className="wk-review-section" aria-label="修改内容">
      <h3 className="wk-subhead">修改内容</h3>
      <ol className="wk-op-list">
        {operations.map((op) => {
          const changes = op.changes ?? [];
          const shown = changes.slice(0, MAX_CHANGES_SHOWN);
          return (
            <li key={op.index}>
              <p className="wk-op-summary">{op.summary}</p>
              {shown.length > 0 && (
                <ul className="wk-change-list">
                  {shown.map((c, i) => (
                    <ChangeLine key={`${c.entity_id}-${i}`} change={c} />
                  ))}
                </ul>
              )}
              {changes.length > shown.length && (
                <p className="wk-muted-line">另有 {changes.length - shown.length} 处变动未列出。</p>
              )}
            </li>
          );
        })}
      </ol>
    </section>
  );
}

function SkippedList({ items }: { items: readonly SkippedItem[] }) {
  if (items.length === 0) return null;
  return (
    <section className="wk-review-section" aria-label="不会自动修改的块">
      <h3 className="wk-subhead">不会自动修改的块</h3>
      <ul className="wk-change-list">
        {items.map((s, i) => (
          <li key={`${s.entity_id}-${i}`}>
            {s.date ? `${dateLabel(s.date)}：` : ''}
            {s.message}
          </li>
        ))}
      </ul>
    </section>
  );
}

// ------------------------------------------------------------------ loads

export function DailyLoadTable({ rows }: { rows: readonly DailyLoad[] }) {
  if (rows.length === 0) return null;
  return (
    <table className="wk-table">
      <caption>每天的固定任务负荷（不含课程、机动容量和休息）</caption>
      <thead>
        <tr>
          <th scope="col">日期</th>
          <th scope="col">类型</th>
          <th scope="col">修改前</th>
          <th scope="col">修改后</th>
          <th scope="col">变化</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((d) => (
          <tr key={d.date}>
            <th scope="row">{dateLabel(d.date)}</th>
            <td>{(DAY_TYPE_LABELS as Record<string, string>)[d.day_type] ?? d.day_type}</td>
            <td className="tabular">{formatMinutes(d.before_minutes)}</td>
            <td className="tabular">{formatMinutes(d.after_minutes)}</td>
            <td className="tabular">{signedMinutes(d.delta_minutes)}</td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}

export function WeeklyLoadTable({ rows }: { rows: readonly WeeklyLoad[] }) {
  if (rows.length === 0) return null;
  return (
    <table className="wk-table">
      <caption>每周固定任务合计</caption>
      <thead>
        <tr>
          <th scope="col">周（周一起）</th>
          <th scope="col">修改前</th>
          <th scope="col">修改后</th>
          <th scope="col">变化</th>
          <th scope="col">变化的分组</th>
        </tr>
      </thead>
      <tbody>
        {rows.map((w) => {
          const groups = orderedGroups([...Object.keys(w.before.by_group), ...Object.keys(w.after.by_group)]).filter(
            (g) => (w.before.by_group[g] ?? 0) !== (w.after.by_group[g] ?? 0),
          );
          return (
            <tr key={w.week_start}>
              <th scope="row">{dateLabel(w.week_start)}</th>
              <td className="tabular">{formatMinutes(w.before.total_minutes)}</td>
              <td className="tabular">{formatMinutes(w.after.total_minutes)}</td>
              <td className="tabular">{signedMinutes(w.delta_minutes)}</td>
              <td>
                {groups.length === 0
                  ? '—'
                  : groups
                      .map(
                        (g) =>
                          `${groupLabel(g)} ${formatMinutes(w.before.by_group[g] ?? 0)} → ${formatMinutes(
                            w.after.by_group[g] ?? 0,
                          )}`,
                      )
                      .join('；')}
              </td>
            </tr>
          );
        })}
      </tbody>
    </table>
  );
}

// ------------------------------------------------------------------ composite

interface ApplyResultViewProps {
  result: ApplyResult;
  acked?: readonly string[];
  onAck?: (code: string, checked: boolean) => void;
  errorTitle?: string;
}

export function ApplyResultView({ result, acked = [], onAck, errorTitle }: ApplyResultViewProps) {
  const errors = blockingErrors(result);
  const daily = result.daily_load ?? [];
  const weekly = result.weekly_load ?? [];
  return (
    <div className="wk-review">
      <IssueList issues={errors} title={errorTitle} />
      <WarningList warnings={result.warnings ?? []} needsAck={result.needs_ack ?? []} acked={acked} onAck={onAck} />
      <OperationList result={result} />
      <SkippedList items={result.skipped ?? []} />
      {(daily.length > 0 || weekly.length > 0) && (
        <section className="wk-review-section" aria-label="负荷变化">
          <h3 className="wk-subhead">负荷变化</h3>
          <DailyLoadTable rows={daily} />
          <WeeklyLoadTable rows={weekly} />
        </section>
      )}
    </div>
  );
}

interface ReviewPanelProps {
  flow: ReviewFlow;
  onRepreview?: () => void;
  /** Shown above the preview, e.g. "仅修改这一次" vs "修改之后的模板". */
  scopeNote?: ReactNode;
}

/** Everything the review step shows: preview, a rejected apply, a stale version or a plain error. */
export function ReviewPanel({ flow, onRepreview, scopeNote }: ReviewPanelProps) {
  const { preview, failure, error, stale } = flow;
  return (
    <div className="wk-review-panel">
      {scopeNote}
      {stale ? (
        <div className="wk-notice wk-notice-warn" role="alert">
          <p className="wk-notice-title">计划在你预览之后已经更新</p>
          <p>为避免覆盖较新的计划，这次没有保存任何修改。请重新预览，确认最新的差异后再保存。</p>
          {onRepreview && (
            <div>
              <Button size="sm" onClick={onRepreview}>
                重新预览
              </Button>
            </div>
          )}
        </div>
      ) : failure || error ? (
        <>
          {failure ? (
            <ApplyResultView result={failure} errorTitle="没有保存：请修正后再试" />
          ) : (
            <ErrorNotice error={error} title="没有保存" />
          )}
          {preview && onRepreview && (
            <div>
              <Button size="sm" onClick={onRepreview}>
                重新预览
              </Button>
            </div>
          )}
        </>
      ) : null}
      {preview && !stale && !failure && !error && (
        <>
          {preview.ok && (preview.warnings ?? []).length === 0 && (
            <p className="wk-ok-line">
              <Badge tone="accent">可以保存</Badge> 预览通过（基于计划版本 {preview.base_version}），确认后才会生效。
            </p>
          )}
          <ApplyResultView result={preview} acked={flow.acked} onAck={flow.setAck} />
        </>
      )}
    </div>
  );
}
