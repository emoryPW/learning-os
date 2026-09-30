/**
 * "仅修改这一次": add, edit or cancel ONE dated plan block. The weekly template and every other date stay as they are.
 *
 * Step 1 is a form with minimal checks (required title, HH:MM, end after start). Step 2 is the server dry run:
 * conflicts, protected courses, the 09:00–21:00 window and class-day load are judged there, never guessed here.
 */
import { useState, type FormEvent } from 'react';
import {
  useApplyOperations,
  type ApplyResult,
  type BlockChanges,
  type BlockDepth,
  type Category,
  type PlanBlock,
  type PlanOperation,
} from '../../api';
import { Button, Dialog, Input, Select, Textarea, useToast } from '../../components/ui';
import { formatDateZh, hhmmToMinutes, isValidDateStr, isValidHHMM } from '../../lib/time';
import { ReviewPanel } from './ApplyResultView';
import { CATEGORY_OPTIONS, DEPTH_OPTIONS, isCategory, KIND_LABELS } from './labels';
import { useReviewFlow } from './useReviewFlow';

export type BlockEditTarget =
  | { mode: 'edit'; block: PlanBlock }
  | { mode: 'cancel'; block: PlanBlock }
  | { mode: 'add'; date: string };

export function targetKey(target: BlockEditTarget): string {
  return target.mode === 'add' ? `add:${target.date}` : `${target.mode}:${target.block.id}`;
}

interface FormState {
  title: string;
  category: string;
  depth: string;
  dod: string;
  date: string;
  start: string;
  end: string;
  reason: string;
}

type FormErrors = Partial<Record<keyof FormState | 'form', string>>;

function initialForm(target: BlockEditTarget): FormState {
  if (target.mode === 'add') {
    return {
      title: '',
      category: 'coding',
      depth: '',
      dod: '',
      date: target.date,
      start: '19:00',
      end: '20:00',
      reason: '',
    };
  }
  const b = target.block;
  return {
    title: b.title,
    category: b.category ?? '',
    depth: b.depth ?? '',
    dod: b.definition_of_done ?? '',
    date: b.date,
    start: b.start_time,
    end: b.end_time,
    reason: '',
  };
}

function checkTimes(form: FormState, errors: FormErrors) {
  if (!isValidHHMM(form.start)) errors.start = '请输入 24 小时制的 HH:MM，例如 09:00。';
  if (!isValidHHMM(form.end)) errors.end = '请输入 24 小时制的 HH:MM，例如 10:30。';
  if (!errors.start && !errors.end && hhmmToMinutes(form.end) <= hhmmToMinutes(form.start)) {
    errors.end = '结束时间必须晚于开始时间（同一天内；跨午夜请拆成两块）。';
  }
}

function buildOperation(target: BlockEditTarget, form: FormState): { op: PlanOperation } | { errors: FormErrors } {
  const errors: FormErrors = {};
  const title = form.title.trim();
  const dod = form.dod.trim();

  if (target.mode === 'cancel') return { op: { op: 'cancel_block', block_id: target.block.id } };

  if (target.mode === 'add') {
    if (!title) errors.title = '请填写标题。';
    if (!isValidDateStr(form.date)) errors.date = '请选择日期。';
    if (!isCategory(form.category)) errors.category = '请选择类别。';
    checkTimes(form, errors);
    if (Object.keys(errors).length > 0) return { errors };
    return {
      op: {
        op: 'add_block',
        date: form.date,
        start_time: form.start,
        end_time: form.end,
        title,
        category: form.category as Category,
        ...(dod ? { definition_of_done: dod } : {}),
        ...(form.depth ? { depth: form.depth as BlockDepth } : {}),
      },
    };
  }

  const block = target.block;
  const changes: BlockChanges = {};
  if (!title) errors.title = '标题不能为空。';
  else if (title !== block.title) changes.title = title;
  if (block.kind !== 'break' && dod !== (block.definition_of_done ?? '')) changes.definition_of_done = dod;
  if (block.kind === 'work') {
    if (form.category && form.category !== block.category && isCategory(form.category)) {
      changes.category = form.category;
    }
    if (form.depth && form.depth !== block.depth) changes.depth = form.depth as BlockDepth;
    if (!isValidDateStr(form.date)) errors.date = '请选择日期。';
    else if (form.date !== block.date) changes.date = form.date;
  }
  if (block.kind === 'work' || block.kind === 'break') {
    checkTimes(form, errors);
    if (!errors.start && form.start !== block.start_time) changes.start_time = form.start;
    if (!errors.end && form.end !== block.end_time) changes.end_time = form.end;
  }
  if (Object.keys(errors).length > 0) return { errors };
  if (Object.keys(changes).length === 0) return { errors: { form: '你还没有修改任何内容。' } };
  return { op: { op: 'update_block', block_id: block.id, changes } };
}

interface BlockEditorDialogProps {
  target: BlockEditTarget;
  onClose: () => void;
}

export function BlockEditorDialog({ target, onClose }: BlockEditorDialogProps) {
  const toast = useToast();
  const mutation = useApplyOperations();
  const flow = useReviewFlow();
  const [form, setForm] = useState<FormState>(() => initialForm(target));
  const [errors, setErrors] = useState<FormErrors>({});
  const [pending, setPending] = useState<{ operations: PlanOperation[]; reason?: string } | null>(null);

  const block = target.mode === 'add' ? null : target.block;
  const kind = block?.kind ?? 'work';
  const date = block?.date ?? (target.mode === 'add' ? target.date : '');
  const dateText = isValidDateStr(date) ? formatDateZh(date, { weekday: true }) : date;
  const title =
    target.mode === 'add'
      ? `仅这一天新增任务：${dateText}`
      : target.mode === 'cancel'
        ? `仅取消这一次：${block?.title ?? ''}`
        : `仅修改这一次：${block?.title ?? ''}`;

  function set<K extends keyof FormState>(key: K, value: FormState[K]) {
    setForm((prev) => ({ ...prev, [key]: value }));
    setErrors((prev) => ({ ...prev, [key]: undefined, form: undefined }));
  }

  function preview(payload: { operations: PlanOperation[]; reason?: string }) {
    return flow.runPreview(() => mutation.mutateAsync({ ...payload, dry_run: true }));
  }

  async function onPreview(e?: FormEvent) {
    e?.preventDefault();
    const built = buildOperation(target, form);
    if ('errors' in built) {
      setErrors(built.errors);
      return;
    }
    const reason = form.reason.trim();
    const payload = { operations: [built.op], ...(reason ? { reason } : {}) };
    setPending(payload);
    await preview(payload);
  }

  async function onApply() {
    if (!pending) return;
    const result: ApplyResult | null = await flow.runApply((ack, baseVersion) =>
      mutation.mutateAsync({
        ...pending,
        dry_run: false,
        acknowledge_warnings: ack,
        base_version: baseVersion,
      }),
    );
    if (result) {
      toast.show(`已保存（计划版本 ${result.new_version ?? ''}）`, { tone: 'success' });
      onClose();
    }
  }

  function backToForm() {
    setPending(null);
    flow.reset();
  }

  const reviewing = pending !== null;
  const scopeNote = (
    <p className="wk-scope wk-scope-once">
      <strong>仅修改这一次</strong>：只影响 {dateText} 的这一个计划块；每周模板和其他日期都不变。已记录的实际投入不会改变。
    </p>
  );

  const footer = reviewing ? (
    <>
      {flow.preview && !flow.allAcked && <span className="wk-footer-hint">请先勾选确认上面的提醒</span>}
      <Button variant="ghost" onClick={backToForm} disabled={flow.busy}>
        返回修改
      </Button>
      <Button variant="primary" onClick={onApply} disabled={!flow.canApply || flow.stale} loading={flow.busy}>
        {target.mode === 'cancel' ? '确认取消这一次' : '确认保存'}
      </Button>
    </>
  ) : (
    <>
      <Button variant="ghost" onClick={onClose}>
        关闭
      </Button>
      <Button variant="primary" onClick={() => void onPreview()} loading={flow.busy}>
        预览修改
      </Button>
    </>
  );

  return (
    <Dialog open onClose={onClose} title={title} size="lg" footer={footer}>
      {reviewing ? (
        <ReviewPanel flow={flow} scopeNote={scopeNote} onRepreview={() => void preview(pending)} />
      ) : (
        <form className="wk-form" onSubmit={(e) => void onPreview(e)} noValidate>
          {scopeNote}
          {target.mode === 'cancel' ? (
            <p>
              取消后这个块会从 {dateText} 的计划中移除；已经记录的实际投入会保留，也不会被改写。之后可以用「撤销最近一次修改」恢复。
            </p>
          ) : (
            <>
              {kind === 'flex' && (
                <p className="wk-muted-line">
                  机动容量不能直接改日期或时间。要在晚间机动时段做具体的事，请「在这一天新增任务」，应用会自动切分这段容量，不会重复计算。
                </p>
              )}
              {kind === 'break' && (
                <p className="wk-muted-line">休息块只能改标题和时间；休息不计入任何工作时长。</p>
              )}
              <Input
                label="标题"
                value={form.title}
                onChange={(e) => set('title', e.target.value)}
                error={errors.title}
                required
                maxLength={200}
              />
              {kind === 'work' && (
                <div className="wk-form-row">
                  <Select
                    label="类别"
                    value={form.category}
                    onChange={(e) => set('category', e.target.value)}
                    options={CATEGORY_OPTIONS}
                    error={errors.category}
                  />
                  <Select
                    label="深度"
                    value={form.depth}
                    onChange={(e) => set('depth', e.target.value)}
                    options={block?.depth ? DEPTH_OPTIONS : [{ value: '', label: '未设置' }, ...DEPTH_OPTIONS]}
                  />
                </div>
              )}
              {kind !== 'break' && (
                <Textarea
                  label="具体完成条件"
                  value={form.dod}
                  onChange={(e) => set('dod', e.target.value)}
                  hint="写清楚做到什么程度算完成；留空表示清除。"
                  maxLength={2000}
                />
              )}
              {kind === 'work' && (
                <Input
                  label="日期"
                  type="date"
                  value={form.date}
                  onChange={(e) => set('date', e.target.value)}
                  error={errors.date}
                  hint={target.mode === 'edit' ? '改日期就是把这一次移到另一天，不影响模板。' : undefined}
                />
              )}
              {(kind === 'work' || kind === 'break') && (
                <div className="wk-form-row">
                  <Input
                    label="开始时间"
                    value={form.start}
                    onChange={(e) => set('start', e.target.value)}
                    error={errors.start}
                    inputMode="numeric"
                    placeholder="HH:MM"
                    autoComplete="off"
                    maxLength={5}
                    hint="24 小时制"
                  />
                  <Input
                    label="结束时间"
                    value={form.end}
                    onChange={(e) => set('end', e.target.value)}
                    error={errors.end}
                    inputMode="numeric"
                    placeholder="HH:MM"
                    autoComplete="off"
                    maxLength={5}
                    hint="相邻时段（一个结束、另一个开始）不算冲突"
                  />
                </div>
              )}
            </>
          )}
          <Input
            label="修改原因（可选）"
            value={form.reason}
            onChange={(e) => set('reason', e.target.value)}
            maxLength={500}
            hint="会写进计划版本记录，方便以后复盘。"
          />
          {errors.form && (
            <p className="field-error" role="alert">
              {errors.form}
            </p>
          )}
          {block && (
            <p className="wk-muted-line">
              {KIND_LABELS[block.kind]} · {block.date} {block.start_time}–{block.end_time} · ID {block.id}
            </p>
          )}
          <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
        </form>
      )}
    </Dialog>
  );
}
