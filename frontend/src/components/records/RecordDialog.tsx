/**
 * Create (manual quick log) or edit one actual-effort record.
 *
 * The same backend validation applies to every path: overlaps, future ends, nonexistent/ambiguous local times and
 * bad links come back as errors that are explained here. Editing only sends the fields that changed; the backend
 * audits every edit.
 */
import { useId, useRef, useState, type FormEvent } from 'react';
import {
  useApiQuery,
  useCreateRecord,
  useSettings,
  useUpdateRecord,
  type AmbiguousTimeDetails,
  type BlockDepth,
  type BlockKind,
  type Category,
  type RecordCreatePayload,
  type RecordItem,
  type RecordPatchPayload,
} from '../../api';
import { formatDuration, formatEffort } from '../../lib/format';
import { daysBetween, DEFAULT_TZ, hhmmToMinutes, todayInTz } from '../../lib/time';
import { Button, Dialog, ErrorNotice, Input, Select, Spinner, Textarea } from '../ui';
import { ambiguousTime, errorCode, RecordErrorNotice } from './errors';
import { CATEGORY_OPTIONS, defaultLevelForDepth, orderedLevels } from './labels';
import { LevelPicker } from './LevelPicker';
import {
  emptyTime,
  hasTimeErrors,
  normalizeHHMM,
  sameTimeValue,
  timeToPayload,
  TimeFields,
  validateTime,
  type Fold,
  type TimeValue,
} from './TimeFields';

/** A plan block the record may be linked to. */
export interface RecordBlockOption {
  id: string;
  title: string;
  start_time: string;
  end_time: string;
  category: Category | null;
  date?: string;
  kind?: BlockKind;
  depth?: BlockDepth | null;
}

/** Prefill for a new record, e.g. from a plan block. */
export interface RecordDefaults {
  date?: string;
  start_time?: string;
  end_time?: string;
  category?: Category | null;
  level?: string;
  block_id?: string | null;
  title?: string;
}

export interface RecordDialogProps {
  open: boolean;
  onClose: () => void;
  /** Edit this record. */
  record?: RecordItem | null;
  /** Or edit the record with this id (loaded from GET /records/{id}). */
  recordId?: string | null;
  /** Prefill for a new record (ignored when editing). */
  defaults?: RecordDefaults;
  /** Plan blocks offered in the "关联计划块" select. */
  blocks?: readonly RecordBlockOption[];
  timezone?: string;
  onSaved?: (record: RecordItem) => void;
}

interface FormState {
  time: TimeValue;
  level: string;
  category: string;
  blockId: string;
  title: string;
  note: string;
  link: string;
}

function asFold(value: number | null | undefined): Fold | null {
  return value === 0 || value === 1 ? value : null;
}

function formFromRecord(r: RecordItem): FormState {
  const crosses = r.local_end.date !== r.local_start.date;
  return {
    time: {
      date: r.local_start.date,
      start: r.local_start.time,
      end: r.local_end.time,
      crossesMidnight: crosses,
      endDate: crosses ? r.local_end.date : '',
      fold: asFold(r.local_start.fold),
      endFold: asFold(r.local_end.fold),
    },
    level: r.level,
    category: r.category,
    blockId: r.block_id ?? '',
    title: r.title ?? '',
    note: r.note ?? '',
    link: r.output_link ?? '',
  };
}

function formFromDefaults(d: RecordDefaults, blocks: readonly RecordBlockOption[] | undefined, tz: string): FormState {
  const block = d.block_id ? blocks?.find((b) => b.id === d.block_id) : undefined;
  return {
    time: { ...emptyTime(d.date ?? todayInTz(tz)), start: d.start_time ?? '', end: d.end_time ?? '' },
    level: d.level ?? defaultLevelForDepth(block?.depth),
    category: d.category ?? block?.category ?? '',
    blockId: d.block_id ?? '',
    title: d.title ?? '',
    note: '',
    link: '',
  };
}

/** Approximate wall-clock minutes of the form's range (display only; DST days may differ by an hour). */
function approxMinutes(time: TimeValue): number | null {
  if (hasTimeErrors(validateTime(time))) return null;
  const days = time.crossesMidnight ? daysBetween(time.date, time.endDate) : 0;
  return days * 1440 + hhmmToMinutes(normalizeHHMM(time.end)) - hhmmToMinutes(normalizeHHMM(time.start));
}

function timeChanged(a: TimeValue, b: TimeValue): boolean {
  return (
    a.date !== b.date ||
    a.start !== b.start ||
    a.end !== b.end ||
    a.crossesMidnight !== b.crossesMidnight ||
    a.endDate !== b.endDate
  );
}

function useRecordById(id: string | null | undefined) {
  return useApiQuery<RecordItem>(['records', 'one', id ?? ''], `/records/${encodeURIComponent(id ?? '')}`, {
    enabled: Boolean(id),
  });
}

export function RecordDialog(props: RecordDialogProps) {
  if (!props.open) return null;
  if (props.record) return <RecordForm key={props.record.id} {...props} record={props.record} />;
  if (props.recordId) return <RecordLoader {...props} recordId={props.recordId} />;
  return <RecordForm {...props} record={null} />;
}

function RecordLoader(props: RecordDialogProps & { recordId: string }) {
  const query = useRecordById(props.recordId);
  if (query.data) return <RecordForm key={query.data.id} {...props} record={query.data} />;
  return (
    <Dialog open onClose={props.onClose} title="修改投入记录" size="sm">
      {query.isError ? <ErrorNotice error={query.error} title="读取记录失败" /> : <Spinner label="正在读取记录" />}
    </Dialog>
  );
}

function RecordForm({ onClose, record, defaults = {}, blocks, timezone, onSaved }: RecordDialogProps & { record: RecordItem | null }) {
  const tz = timezone ?? DEFAULT_TZ;
  const editing = record !== null;
  const formId = useId();
  const startRef = useRef<HTMLInputElement>(null);
  const [initial] = useState<FormState>(() => (record ? formFromRecord(record) : formFromDefaults(defaults, blocks, tz)));
  const [form, setForm] = useState<FormState>(initial);
  const [tried, setTried] = useState(false);
  const [submitError, setSubmitError] = useState<unknown>(null);
  const [ambiguous, setAmbiguous] = useState<AmbiguousTimeDetails | null>(null);
  const [nothingChanged, setNothingChanged] = useState(false);

  const settings = useSettings();
  const levels = settings.data?.effort_levels;
  const create = useCreateRecord();
  const update = useUpdateRecord();
  const pending = create.isPending || update.isPending;

  const timeErrors = tried ? validateTime(form.time) : {};
  const categoryError = tried && !form.category ? '请选择一个主类别。' : undefined;
  const code = errorCode(submitError);
  const linkError = code === 'invalid_output_link' && submitError instanceof Error ? submitError.message : undefined;

  const blockOptions = [...(blocks ?? [])];
  if (record?.block_id && !blockOptions.some((b) => b.id === record.block_id)) {
    blockOptions.unshift({
      id: record.block_id,
      title: record.block_title ?? record.block_id,
      start_time: '',
      end_time: '',
      category: null,
    });
  }

  const minutes = approxMinutes(form.time);
  const weight = orderedLevels(levels).find((l) => l.key === form.level)?.weight ?? 0;

  function patchForm(patch: Partial<FormState>) {
    setNothingChanged(false);
    setForm((f) => ({ ...f, ...patch }));
  }

  function onTimeChange(next: TimeValue) {
    if (timeChanged(form.time, next)) setAmbiguous(null);
    patchForm({ time: next });
  }

  function onBlockChange(blockId: string) {
    const prev = blockOptions.find((b) => b.id === form.blockId);
    const next = blockOptions.find((b) => b.id === blockId);
    const patch: Partial<FormState> = { blockId };
    if (next?.category && (!form.category || form.category === prev?.category)) patch.category = next.category;
    if (!editing && next && next.start_time && !form.time.start && !form.time.end) {
      patch.time = { ...form.time, start: next.start_time, end: next.end_time };
    }
    patchForm(patch);
  }

  function buildCreate(): RecordCreatePayload {
    const body: RecordCreatePayload = { ...timeToPayload(form.time), level: form.level, category: form.category };
    if (form.blockId) body.block_id = form.blockId;
    if (form.title.trim()) body.title = form.title.trim();
    if (form.note.trim()) body.note = form.note.trim();
    if (form.link.trim()) body.output_link = form.link.trim();
    return body;
  }

  function buildPatch(): RecordPatchPayload {
    const patch: RecordPatchPayload = {};
    if (!sameTimeValue(form.time, initial.time)) Object.assign(patch, timeToPayload(form.time));
    if (form.level !== initial.level) patch.level = form.level;
    if (form.category && form.category !== initial.category) patch.category = form.category;
    if (form.blockId !== initial.blockId) patch.block_id = form.blockId || null;
    for (const [key, field] of [
      ['title', 'title'],
      ['note', 'note'],
      ['link', 'output_link'],
    ] as const) {
      const now = form[key].trim();
      if (now !== initial[key].trim()) patch[field] = now || null;
    }
    return patch;
  }

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setTried(true);
    setSubmitError(null);
    if (hasTimeErrors(validateTime(form.time)) || !form.category) return;
    try {
      let saved: RecordItem;
      if (record) {
        const patch = buildPatch();
        if (Object.keys(patch).length === 0) {
          setNothingChanged(true);
          return;
        }
        saved = await update.mutateAsync({ id: record.id, patch });
      } else {
        saved = await create.mutateAsync(buildCreate());
      }
      onSaved?.(saved);
      onClose();
    } catch (err) {
      setSubmitError(err);
      setAmbiguous(ambiguousTime(err));
    }
  }

  const multiSegment = record !== null && record.segments.length > 1;

  return (
    <Dialog
      open
      onClose={onClose}
      title={editing ? '修改投入记录' : '补记投入'}
      description={
        editing
          ? '只会保存你改动的字段；每次修改都会留下审计记录。'
          : '记录你实际投入的时间。计划时长不会自动变成投入，标记完成也不会。'
      }
      size="md"
      initialFocusRef={startRef}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={pending}>
            取消
          </Button>
          <Button variant="primary" type="submit" form={formId} loading={pending}>
            {editing ? '保存修改' : '保存记录'}
          </Button>
        </>
      }
    >
      <form id={formId} className="rec-form" onSubmit={onSubmit} noValidate>
        <TimeFields
          startRef={startRef}
          value={form.time}
          onChange={onTimeChange}
          errors={timeErrors}
          ambiguous={ambiguous}
          disabled={pending}
        />
        {multiSegment && (
          <p className="field-hint">
            这条记录由 {record.segments.length} 段计时组成（暂停不计入）。修改起止时间会把它变成一整段连续时间。
          </p>
        )}
        <LevelPicker value={form.level} onChange={(level) => patchForm({ level })} levels={levels} />
        {minutes !== null && minutes > 0 && (
          <p className="rec-preview" data-testid="record-preview">
            时长约 {formatDuration(minutes * 60)} · 加权约 {formatEffort(minutes * 60 * weight)}（以保存结果为准）
          </p>
        )}
        <div className="rec-form-row">
          <Select
            label="类别"
            required
            value={form.category}
            onChange={(e) => patchForm({ category: e.target.value })}
            error={categoryError}
            disabled={pending}
          >
            <option value="" disabled>
              请选择类别
            </option>
            {CATEGORY_OPTIONS.map((o) => (
              <option key={o.value} value={o.value}>
                {o.label}
              </option>
            ))}
          </Select>
          <Select
            label="关联计划块"
            value={form.blockId}
            onChange={(e) => onBlockChange(e.target.value)}
            hint="可以不关联：临时工作也能记录。"
            disabled={pending}
          >
            <option value="">不关联（临时工作）</option>
            {blockOptions.map((b) => (
              <option key={b.id} value={b.id}>
                {b.start_time ? `${b.start_time}–${b.end_time} ` : ''}
                {b.title}
              </option>
            ))}
          </Select>
        </div>
        <Input
          label="标题（可选）"
          value={form.title}
          maxLength={200}
          onChange={(e) => patchForm({ title: e.target.value })}
          placeholder="例如：LeetCode 两道中等题"
          disabled={pending}
        />
        <Textarea
          label="备注（可选，默认不导出）"
          value={form.note}
          rows={2}
          onChange={(e) => patchForm({ note: e.target.value })}
          disabled={pending}
        />
        <Input
          label="产出链接（可选）"
          type="url"
          inputMode="url"
          value={form.link}
          onChange={(e) => patchForm({ link: e.target.value })}
          placeholder="https://"
          error={linkError}
          disabled={pending}
        />
        {nothingChanged && <p className="field-hint" role="status">没有改动需要保存。</p>}
        {code !== 'invalid_output_link' && <RecordErrorNotice error={submitError} />}
      </form>
    </Dialog>
  );
}
