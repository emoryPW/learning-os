/**
 * "修改之后的模板": one `update_template` operation that takes effect from a FUTURE date and applies to every later
 * week generated from the template. Today, past dates, individually edited blocks and actual records never change.
 */
import { useState, type FormEvent } from 'react';
import {
  useApplyOperations,
  type BlockDepth,
  type Category,
  type TemplateBlock,
  type TemplateChange,
  type TemplateSet,
  type TemplateSlotFields,
  type UpdateTemplateOp,
} from '../../api';
import { Button, Dialog, Input, Select, Textarea, useToast } from '../../components/ui';
import { addDays, formatDateZh, hhmmToMinutes, isValidDateStr, isValidHHMM, weekStart, weekdayLabelZh } from '../../lib/time';
import { ReviewPanel } from './ApplyResultView';
import { BUDGET_GROUPS, CATEGORY_OPTIONS, DEPTH_OPTIONS, groupLabel, isCategory, WEEKDAY_KEYS } from './labels';
import { useReviewFlow } from './useReviewFlow';

export type TemplateEditTarget =
  | { mode: 'set'; slot: TemplateBlock }
  | { mode: 'remove'; slot: TemplateBlock }
  | { mode: 'add'; weekday?: number }
  | { mode: 'budget' };

interface FormState {
  effectiveFrom: string;
  weekday: string;
  title: string;
  category: string;
  depth: string;
  dod: string;
  start: string;
  end: string;
  reason: string;
  budget: Record<string, string>;
}

type FormErrors = Partial<Record<Exclude<keyof FormState, 'budget'> | 'form' | `budget.${string}`, string>>;

/** A slot_key no set uses yet, e.g. `wed-add1`. */
export function nextSlotKey(weekday: number, sets: readonly TemplateSet[]): string {
  const prefix = `${WEEKDAY_KEYS[weekday] ?? `d${weekday}`}-add`;
  const used = new Set(sets.flatMap((s) => s.blocks.map((b) => b.slot_key)));
  let n = 1;
  while (used.has(`${prefix}${n}`)) n += 1;
  return `${prefix}${n}`;
}

function hoursText(minutes: number): string {
  return String(Math.round((minutes / 60) * 100) / 100);
}

function laterOf(a: string, b: string | null | undefined): string {
  return b && b > a ? b : a;
}

function initialForm(target: TemplateEditTarget, today: string, set: TemplateSet, planStart?: string | null): FormState {
  const slot = target.mode === 'set' || target.mode === 'remove' ? target.slot : null;
  const budget: Record<string, string> = {};
  for (const g of BUDGET_GROUPS) budget[g] = hoursText(set.budget[g] ?? 0);
  return {
    effectiveFrom: laterOf(weekStart(addDays(today, 7)), planStart),
    weekday: String(target.mode === 'add' ? (target.weekday ?? 0) : (slot?.weekday ?? 0)),
    title: slot?.title ?? '',
    category: slot?.category ?? 'coding',
    depth: slot?.depth ?? '',
    dod: slot?.definition_of_done ?? '',
    start: slot?.start_time ?? '19:00',
    end: slot?.end_time ?? '20:00',
    reason: '',
    budget,
  };
}

function checkTimes(form: FormState, errors: FormErrors) {
  if (!isValidHHMM(form.start)) errors.start = '请输入 24 小时制的 HH:MM，例如 09:00。';
  if (!isValidHHMM(form.end)) errors.end = '请输入 24 小时制的 HH:MM，例如 10:30。';
  if (!errors.start && !errors.end && hhmmToMinutes(form.end) <= hhmmToMinutes(form.start)) {
    errors.end = '结束时间必须晚于开始时间。';
  }
}

function buildOperation(
  target: TemplateEditTarget,
  form: FormState,
  today: string,
  set: TemplateSet,
  sets: readonly TemplateSet[],
  planStart?: string | null,
): { op: UpdateTemplateOp } | { errors: FormErrors } {
  const errors: FormErrors = {};
  if (!isValidDateStr(form.effectiveFrom)) errors.effectiveFrom = '请选择生效日期。';
  else if (form.effectiveFrom <= today) {
    errors.effectiveFrom = `模板修改只能从今天（${today}）之后生效；只想改今天或某一天，请在上面的周视图里「仅修改这一次」。`;
  } else if (planStart && form.effectiveFrom < planStart) {
    errors.effectiveFrom = `计划从 ${planStart} 才开始，早于这一天的模板修改不会影响任何计划块；请选择 ${planStart} 或更晚的日期。`;
  }
  const title = form.title.trim();
  const dod = form.dod.trim();
  const changes: TemplateChange[] = [];
  let budget: Record<string, number> | undefined;

  if (target.mode === 'set') {
    const slot = target.slot;
    const fields: TemplateSlotFields = {};
    if (!title) errors.title = '标题不能为空。';
    else if (title !== slot.title) fields.title = title;
    if (dod !== (slot.definition_of_done ?? '')) fields.definition_of_done = dod;
    if (isCategory(form.category) && form.category !== slot.category) fields.category = form.category;
    if (form.depth && form.depth !== slot.depth) fields.depth = form.depth as BlockDepth;
    checkTimes(form, errors);
    if (!errors.start && form.start !== slot.start_time) fields.start_time = form.start;
    if (!errors.end && form.end !== slot.end_time) fields.end_time = form.end;
    if (Object.keys(errors).length === 0 && Object.keys(fields).length === 0) {
      errors.form = '你还没有修改任何内容。';
    }
    changes.push({ slot_key: slot.slot_key, set: fields });
  } else if (target.mode === 'remove') {
    changes.push({ remove: target.slot.slot_key });
  } else if (target.mode === 'add') {
    const weekday = Number(form.weekday);
    if (!title) errors.title = '请填写标题。';
    if (!isCategory(form.category)) errors.category = '请选择类别。';
    checkTimes(form, errors);
    changes.push({
      add: {
        slot_key: nextSlotKey(weekday, sets),
        weekday,
        start_time: form.start,
        end_time: form.end,
        kind: 'work',
        title,
        category: form.category as Category,
        ...(dod ? { definition_of_done: dod } : {}),
        ...(form.depth ? { depth: form.depth as BlockDepth } : {}),
      },
    });
  } else {
    const next: Record<string, number> = {};
    for (const g of BUDGET_GROUPS) {
      const raw = (form.budget[g] ?? '').trim();
      const hours = Number(raw);
      if (raw === '' || !Number.isFinite(hours) || hours < 0 || hours > 168) {
        errors[`budget.${g}`] = '请输入 0–168 之间的小时数，例如 1.5。';
        continue;
      }
      const minutes = Math.round(hours * 60);
      if (minutes !== (set.budget[g] ?? 0)) next[g] = minutes;
    }
    if (Object.keys(errors).length === 0 && Object.keys(next).length === 0) errors.form = '周预算没有变化。';
    budget = next;
  }

  if (Object.keys(errors).length > 0) return { errors };
  return {
    op: {
      op: 'update_template',
      effective_from: form.effectiveFrom,
      changes,
      ...(budget ? { budget } : {}),
    },
  };
}

interface TemplateChangeDialogProps {
  target: TemplateEditTarget;
  today: string;
  /** The template set shown in the panel (the one the new version is based on in the common case). */
  set: TemplateSet;
  sets: readonly TemplateSet[];
  /** First date of the generated plan; a template change before it would affect nothing. */
  planStart?: string | null;
  onClose: () => void;
}

const TITLES: Record<TemplateEditTarget['mode'], string> = {
  set: '修改之后的模板：调整时段',
  remove: '修改之后的模板：移除时段',
  add: '修改之后的模板：新增时段',
  budget: '修改之后的模板：调整周预算',
};

export function TemplateChangeDialog({ target, today, set, sets, planStart, onClose }: TemplateChangeDialogProps) {
  const toast = useToast();
  const mutation = useApplyOperations();
  const flow = useReviewFlow();
  const [form, setForm] = useState<FormState>(() => initialForm(target, today, set, planStart));
  const [errors, setErrors] = useState<FormErrors>({});
  const [pending, setPending] = useState<{ operations: UpdateTemplateOp[]; reason?: string } | null>(null);
  const slot = target.mode === 'set' || target.mode === 'remove' ? target.slot : null;

  function update<K extends Exclude<keyof FormState, 'budget'>>(key: K, value: FormState[K]) {
    setForm((prev) => ({ ...prev, [key]: value }));
    setErrors((prev) => ({ ...prev, [key]: undefined, form: undefined }));
  }

  function preview(payload: { operations: UpdateTemplateOp[]; reason?: string }) {
    return flow.runPreview(() => mutation.mutateAsync({ ...payload, dry_run: true }));
  }

  async function onPreview(e?: FormEvent) {
    e?.preventDefault();
    const built = buildOperation(target, form, today, set, sets, planStart);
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
    const result = await flow.runApply((ack, baseVersion) =>
      mutation.mutateAsync({ ...pending, dry_run: false, acknowledge_warnings: ack, base_version: baseVersion }),
    );
    if (result) {
      toast.show(`模板已修改，${form.effectiveFrom} 起生效（计划版本 ${result.new_version ?? ''}）`, { tone: 'success' });
      onClose();
    }
  }

  const effText = isValidDateStr(form.effectiveFrom) ? formatDateZh(form.effectiveFrom, { weekday: true }) : '所选日期';
  const scopeNote = (
    <p className="wk-scope wk-scope-template">
      <strong>修改之后的模板</strong>：从 {effText} 起，之后每一周按模板生成的计划都会改变；今天和过去的计划、已经单独修改过的块、已记录的实际投入都不会被改写。
    </p>
  );

  const reviewing = pending !== null;
  const footer = reviewing ? (
    <>
      {flow.preview && !flow.allAcked && <span className="wk-footer-hint">请先勾选确认上面的提醒</span>}
      <Button
        variant="ghost"
        onClick={() => {
          setPending(null);
          flow.reset();
        }}
        disabled={flow.busy}
      >
        返回修改
      </Button>
      <Button variant="primary" onClick={onApply} disabled={!flow.canApply || flow.stale} loading={flow.busy}>
        确认修改模板
      </Button>
    </>
  ) : (
    <>
      <Button variant="ghost" onClick={onClose}>
        关闭
      </Button>
      <Button variant="primary" onClick={() => void onPreview()} loading={flow.busy}>
        预览影响
      </Button>
    </>
  );

  const showSlotFields = target.mode === 'set' || target.mode === 'add';
  return (
    <Dialog open onClose={onClose} title={TITLES[target.mode]} size="lg" footer={footer}>
      {reviewing ? (
        <ReviewPanel flow={flow} scopeNote={scopeNote} onRepreview={() => void preview(pending)} />
      ) : (
        <form className="wk-form" onSubmit={(e) => void onPreview(e)} noValidate>
          {scopeNote}
          <Input
            label="生效日期（必须晚于今天）"
            type="date"
            value={form.effectiveFrom}
            min={laterOf(addDays(today, 1), planStart)}
            onChange={(e) => update('effectiveFrom', e.target.value)}
            error={errors.effectiveFrom}
            hint="默认是下周一；计划还没开始时默认是计划开始日。生效日之前的计划保持不变。"
            required
          />
          {slot && (
            <p className="wk-muted-line">
              时段 {slot.slot_key} · {slot.weekday_label} {slot.start_time}–{slot.end_time}「{slot.title}」
            </p>
          )}
          {target.mode === 'remove' && (
            <p>从生效日期起，每周不再生成这个时段；生效日之前的计划和已有投入记录不受影响。</p>
          )}
          {target.mode === 'add' && (
            <Select
              label="星期"
              value={form.weekday}
              onChange={(e) => update('weekday', e.target.value)}
              options={WEEKDAY_KEYS.map((_, i) => ({ value: String(i), label: weekdayLabelZh(i) }))}
              hint="周三、周四是上课和恢复日，新增任务会提示负荷变化。"
            />
          )}
          {showSlotFields && (
            <>
              <Input
                label="标题"
                value={form.title}
                onChange={(e) => update('title', e.target.value)}
                error={errors.title}
                required
                maxLength={200}
              />
              <div className="wk-form-row">
                <Select
                  label="类别"
                  value={form.category}
                  onChange={(e) => update('category', e.target.value)}
                  options={CATEGORY_OPTIONS}
                  error={errors.category}
                />
                <Select
                  label="深度"
                  value={form.depth}
                  onChange={(e) => update('depth', e.target.value)}
                  options={slot?.depth ? DEPTH_OPTIONS : [{ value: '', label: '未设置' }, ...DEPTH_OPTIONS]}
                />
              </div>
              <Textarea
                label="具体完成条件"
                value={form.dod}
                onChange={(e) => update('dod', e.target.value)}
                maxLength={2000}
              />
              <div className="wk-form-row">
                <Input
                  label="开始时间"
                  value={form.start}
                  onChange={(e) => update('start', e.target.value)}
                  error={errors.start}
                  inputMode="numeric"
                  placeholder="HH:MM"
                  autoComplete="off"
                  maxLength={5}
                />
                <Input
                  label="结束时间"
                  value={form.end}
                  onChange={(e) => update('end', e.target.value)}
                  error={errors.end}
                  inputMode="numeric"
                  placeholder="HH:MM"
                  autoComplete="off"
                  maxLength={5}
                  hint="相邻时段不算冲突"
                />
              </div>
            </>
          )}
          {target.mode === 'budget' && (
            <fieldset className="wk-budget">
              <legend>每周预算（小时）</legend>
              <p className="wk-muted-line">
                预算只是目标，用来对照计划时长；不会生成或删除任务，也不会影响实际投入。
              </p>
              <div className="wk-budget-grid">
                {BUDGET_GROUPS.map((g) => (
                  <Input
                    key={g}
                    label={groupLabel(g)}
                    value={form.budget[g] ?? ''}
                    inputMode="decimal"
                    onChange={(e) => {
                      const value = e.target.value;
                      setForm((prev) => ({ ...prev, budget: { ...prev.budget, [g]: value } }));
                      setErrors((prev) => ({ ...prev, [`budget.${g}`]: undefined, form: undefined }));
                    }}
                    error={errors[`budget.${g}`]}
                  />
                ))}
              </div>
            </fieldset>
          )}
          <Input
            label="修改原因（可选）"
            value={form.reason}
            onChange={(e) => update('reason', e.target.value)}
            maxLength={500}
          />
          {errors.form && (
            <p className="field-error" role="alert">
              {errors.form}
            </p>
          )}
          <button type="submit" hidden aria-hidden="true" tabIndex={-1} />
        </form>
      )}
    </Dialog>
  );
}
