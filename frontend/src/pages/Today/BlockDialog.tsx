/**
 * Edit or move one of today's work blocks ("仅修改这一次"). Uses the same validated plan-operation path as every
 * other plan change: a dry run first, blocking problems (e.g. a time conflict) are explained, warnings that need
 * the user's explicit acknowledgement are shown with a checkbox, and only then the change is applied as a new
 * plan version. Recorded effort is never touched by this.
 */
import { useId, useState, type FormEvent } from 'react';
import {
  resultFromError,
  useApplyOperations,
  type ApplyIssue,
  type ApplyResult,
  type BlockChanges,
  type Category,
  type TodayBlock,
} from '../../api';
import { CATEGORY_OPTIONS, isCategory, normalizeHHMM } from '../../components/records';
import { Button, Dialog, ErrorNotice, Input, Select, Textarea } from '../../components/ui';
import { formatMinutes } from '../../lib/format';
import { addDays, isValidDateStr, isValidHHMM } from '../../lib/time';

export type BlockDialogMode = 'edit' | 'move';

export interface BlockDialogProps {
  block: TodayBlock | null;
  mode: BlockDialogMode;
  planVersion: number;
  onClose: () => void;
}

interface Form {
  title: string;
  dod: string;
  category: string;
  date: string;
  start: string;
  end: string;
}

function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function IssueItem({ issue }: { issue: ApplyIssue }) {
  const raw: unknown = issue.details?.blocks;
  const blocks = Array.isArray(raw) ? raw.filter(isRecord) : [];
  return (
    <li data-testid="apply-issue">
      <p>{issue.message}</p>
      {issue.hint && <p className="notice-hint">{issue.hint}</p>}
      {blocks.length > 0 && (
        <ul className="today-conflicts">
          {blocks.map((b, i) => (
            <li key={i}>
              {String(b.date ?? '')} {String(b.start_time ?? '')}–{String(b.end_time ?? '')}「{String(b.title ?? '')}」
            </li>
          ))}
        </ul>
      )}
    </li>
  );
}

function blockingErrors(result: ApplyResult | null): ApplyIssue[] {
  return (result?.errors ?? []).filter((e) => e.code !== 'warnings_require_ack');
}

export function BlockDialog(props: BlockDialogProps) {
  if (!props.block) return null;
  return <BlockForm key={`${props.block.id}-${props.mode}`} {...props} block={props.block} />;
}

function BlockForm({ block, mode, planVersion, onClose }: BlockDialogProps & { block: TodayBlock }) {
  const formId = useId();
  const ackId = useId();
  const [form, setForm] = useState<Form>(() => ({
    title: block.title,
    dod: block.definition_of_done ?? '',
    category: block.category ?? '',
    date: mode === 'move' ? addDays(block.date, 1) : block.date,
    start: block.start_time,
    end: block.end_time,
  }));
  const [preview, setPreview] = useState<ApplyResult | null>(null);
  const [ack, setAck] = useState(false);
  const [failure, setFailure] = useState<unknown>(null);
  const [nothing, setNothing] = useState(false);
  const apply = useApplyOperations();

  function patch(p: Partial<Form>) {
    setForm((f) => ({ ...f, ...p }));
    setPreview(null);
    setAck(false);
    setFailure(null);
    setNothing(false);
  }

  const start = normalizeHHMM(form.start);
  const end = normalizeHHMM(form.end);
  const localError = !isValidDateStr(form.date)
    ? '请选择日期。'
    : !isValidHHMM(start) || !isValidHHMM(end)
      ? '时间应为 24 小时制 HH:MM。'
      : end <= start
        ? '结束时间需要晚于开始时间；计划块不能跨午夜。'
        : mode === 'edit' && !form.title.trim()
          ? '标题不能为空。'
          : null;

  function changes(): BlockChanges {
    const c: BlockChanges = {};
    if (mode === 'edit') {
      if (form.title.trim() !== block.title) c.title = form.title.trim();
      if (form.dod.trim() !== (block.definition_of_done ?? '')) c.definition_of_done = form.dod.trim();
      if (form.category && form.category !== block.category && isCategory(form.category)) c.category = form.category as Category;
    }
    if (form.date !== block.date) c.date = form.date;
    if (start !== block.start_time) c.start_time = start;
    if (end !== block.end_time) c.end_time = end;
    return c;
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setFailure(null);
    if (localError) return;
    const c = changes();
    if (Object.keys(c).length === 0) {
      setNothing(true);
      return;
    }
    const base = {
      operations: [{ op: 'update_block' as const, block_id: block.id, changes: c }],
      reason: mode === 'move' ? '今日页：移到其他日期' : '今日页：仅修改这一次',
      base_version: planVersion,
    };
    try {
      let result = preview;
      if (!result) {
        result = await apply.mutateAsync({ ...base, dry_run: true });
        setPreview(result);
        if (blockingErrors(result).length > 0) return;
        if ((result.needs_ack ?? []).length > 0) return; // wait for the explicit acknowledgement
      } else if ((result.needs_ack ?? []).length > 0 && !ack) {
        return;
      }
      await apply.mutateAsync({ ...base, acknowledge_warnings: result.needs_ack ?? [] });
      onClose();
    } catch (err) {
      const rejected = resultFromError(err);
      if (rejected) setPreview(rejected);
      setFailure(rejected ? null : err);
    }
  }

  const errors = blockingErrors(preview);
  const warnings = preview?.warnings ?? [];
  const needsAck = (preview?.needs_ack ?? []).length > 0;
  const day = preview?.daily_load?.find((d) => d.date === form.date);
  const canSubmit = !localError && errors.length === 0 && (!needsAck || ack);

  return (
    <Dialog
      open
      onClose={onClose}
      title={mode === 'move' ? `移到其他日期：${block.title}` : `修改这一次：${block.title}`}
      description="只改这一个日期的安排，不改每周模板。会生成新的计划版本，可以撤销；已记录的实际投入不受影响。"
      size="md"
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={apply.isPending}>
            取消
          </Button>
          <Button variant="primary" type="submit" form={formId} loading={apply.isPending} disabled={!canSubmit}>
            {needsAck ? '确认并保存' : '检查并保存'}
          </Button>
        </>
      }
    >
      <form id={formId} className="today-form" onSubmit={onSubmit} noValidate>
        {mode === 'edit' && (
          <>
            <Input label="标题" required maxLength={200} value={form.title} onChange={(e) => patch({ title: e.target.value })} />
            <Textarea
              label="具体完成条件"
              rows={2}
              value={form.dod}
              onChange={(e) => patch({ dod: e.target.value })}
              placeholder="例如：独立完成两道中等题并写出复杂度"
            />
            <Select label="类别" value={form.category} onChange={(e) => patch({ category: e.target.value })}>
              {!form.category && <option value="">未分类</option>}
              {CATEGORY_OPTIONS.map((o) => (
                <option key={o.value} value={o.value}>
                  {o.label}
                </option>
              ))}
            </Select>
          </>
        )}
        <div className="today-form-row">
          <Input
            label="日期"
            type="date"
            required
            min={block.date}
            value={form.date}
            onChange={(e) => patch({ date: e.target.value })}
            hint={mode === 'move' ? '未完成的安排不会自动顺延，这里由你明确选择。' : undefined}
          />
          <Input
            label="开始"
            inputMode="numeric"
            maxLength={5}
            value={form.start}
            onChange={(e) => patch({ start: e.target.value })}
            onBlur={() => start !== form.start && patch({ start })}
          />
          <Input
            label="结束"
            inputMode="numeric"
            maxLength={5}
            value={form.end}
            onChange={(e) => patch({ end: e.target.value })}
            onBlur={() => end !== form.end && patch({ end })}
          />
        </div>
        {localError && (
          <p className="field-error" role="alert">
            {localError}
          </p>
        )}
        {nothing && <p className="field-hint" role="status">没有改动需要保存。</p>}

        {errors.length > 0 && (
          <div className="notice notice-danger" role="alert" data-testid="apply-errors">
            <p className="notice-title">不能这样保存</p>
            <ul className="today-issues">
              {errors.map((issue, i) => (
                <IssueItem key={i} issue={issue} />
              ))}
            </ul>
          </div>
        )}
        {errors.length === 0 && warnings.length > 0 && (
          <div className="notice today-warn" data-testid="apply-warnings">
            <p className="notice-title">请注意</p>
            <ul className="today-issues">
              {warnings.map((w, i) => (
                <li key={i}>
                  {w.message}
                  {w.hint ? `（${w.hint}）` : ''}
                </li>
              ))}
            </ul>
            {needsAck && (
              <div className="rec-check">
                <input id={ackId} type="checkbox" checked={ack} onChange={(e) => setAck(e.target.checked)} />
                <label htmlFor={ackId}>我已了解这些提醒，仍然保存</label>
              </div>
            )}
          </div>
        )}
        {day && errors.length === 0 && (
          <p className="field-hint">
            {form.date} 的计划时长：{formatMinutes(day.before_minutes)} → {formatMinutes(day.after_minutes)}
          </p>
        )}
        {failure != null && <ErrorNotice error={failure} title="没有保存" />}
      </form>
    </Dialog>
  );
}
