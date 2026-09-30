/**
 * Course date range. The app never guesses school dates: until the user enters and confirms them, the fixed classes
 * are shown as "待确认的课表模板".
 */
import { useState, type FormEvent } from 'react';
import { resultFromError, useSetCourseRange, type PlanStatus } from '../../api';
import { Button, ErrorNotice, Input, useToast } from '../../components/ui';
import { formatDateZh, isValidDateStr } from '../../lib/time';
import { ApplyResultView } from './ApplyResultView';

function rangeText(from: string | null | undefined, until: string | null | undefined): string {
  if (!from || !until || !isValidDateStr(from) || !isValidDateStr(until)) return '未填写';
  return `${formatDateZh(from)} 至 ${formatDateZh(until)}`;
}

export function CourseRangePanel({ status }: { status: PlanStatus }) {
  const range = status.course_range;
  const confirmed = status.course_range_confirmed;
  const [editing, setEditing] = useState(false);
  const open = !confirmed || editing;

  return (
    <section
      className={confirmed ? 'card wk-course' : 'wk-notice wk-notice-warn wk-course'}
      aria-labelledby="wk-course-title"
    >
      <h2 id="wk-course-title" className={confirmed ? 'card-title' : 'wk-notice-title'}>
        {confirmed ? '课程日期已确认' : '待确认的课表模板'}
      </h2>
      {confirmed ? (
        <p>
          固定课程只在 {rangeText(range.valid_from, range.valid_until)} 之间生效。
          {!editing && (
            <Button size="sm" variant="ghost" onClick={() => setEditing(true)}>
              修改课程日期
            </Button>
          )}
        </p>
      ) : (
        <p>
          周三、周四的固定课程目前只是模板，还没有确认本学期实际的开始和结束日期；应用不会替你猜测学校的开学、放假或期末日期。
          {range.valid_from || range.valid_until
            ? `已填写但未确认：${rangeText(range.valid_from, range.valid_until)}。`
            : ' 请填写课程实际的起止日期并确认。'}
        </p>
      )}
      {open && <CourseRangeForm status={status} onDone={() => setEditing(false)} canCancel={confirmed} />}
    </section>
  );
}

interface CourseRangeFormProps {
  status: PlanStatus;
  onDone: () => void;
  canCancel: boolean;
}

function CourseRangeForm({ status, onDone, canCancel }: CourseRangeFormProps) {
  const toast = useToast();
  const mutation = useSetCourseRange();
  const [from, setFrom] = useState(status.course_range.valid_from ?? '');
  const [until, setUntil] = useState(status.course_range.valid_until ?? '');
  const [confirm, setConfirm] = useState(status.course_range.confirmed);
  const [errors, setErrors] = useState<{ from?: string; until?: string; confirm?: string }>({});
  const [error, setError] = useState<unknown>(null);

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    const next: typeof errors = {};
    if (!isValidDateStr(from)) next.from = '请选择课程开始日期。';
    if (!isValidDateStr(until)) next.until = '请选择课程结束日期。';
    if (!next.from && !next.until && until < from) next.until = '结束日期不能早于开始日期。';
    if (!confirm) next.confirm = '请勾选确认，表示这两个日期来自课程安排，而不是估计。';
    setErrors(next);
    if (Object.keys(next).length > 0) return;
    setError(null);
    try {
      const result = await mutation.mutateAsync({ valid_from: from, valid_until: until, confirmed: true });
      toast.show(`课程日期已保存（计划版本 ${result.new_version ?? ''}）`, { tone: 'success' });
      onDone();
    } catch (err) {
      setError(err);
    }
  }

  const failure = resultFromError(error);
  return (
    <form className="wk-form" onSubmit={(e) => void onSubmit(e)} noValidate>
      <div className="wk-form-row">
        <Input
          label="课程开始日期"
          type="date"
          value={from}
          onChange={(e) => {
            setFrom(e.target.value);
            setErrors((p) => ({ ...p, from: undefined }));
          }}
          error={errors.from}
          required
        />
        <Input
          label="课程结束日期"
          type="date"
          value={until}
          onChange={(e) => {
            setUntil(e.target.value);
            setErrors((p) => ({ ...p, until: undefined }));
          }}
          error={errors.until}
          required
        />
      </div>
      <label className="wk-check">
        <input
          type="checkbox"
          checked={confirm}
          onChange={(e) => {
            setConfirm(e.target.checked);
            setErrors((p) => ({ ...p, confirm: undefined }));
          }}
        />
        <span>我确认这两个日期就是课程实际的开始与结束</span>
      </label>
      {errors.confirm && <p className="field-error">{errors.confirm}</p>}
      <p className="wk-muted-line">
        保存后，范围之外的未来课程块会被取消（有投入记录的保留）；今天之前的计划不会被修改。这次修改会生成新的计划版本，可以撤销。
      </p>
      {failure ? (
        <ApplyResultView result={failure} errorTitle="课程日期没有保存" />
      ) : (
        error !== null && <ErrorNotice error={error} title="课程日期没有保存" />
      )}
      <div className="wk-form-actions">
        {canCancel && (
          <Button variant="ghost" onClick={onDone} disabled={mutation.isPending}>
            不修改
          </Button>
        )}
        <Button type="submit" variant="primary" loading={mutation.isPending}>
          保存课程日期
        </Button>
      </div>
    </form>
  );
}
