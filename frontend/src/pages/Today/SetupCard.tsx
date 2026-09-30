import { useState, type FormEvent } from 'react';
import { useInitPlan, type InitPlanInput } from '../../api';
import { Button, Card, ErrorNotice, Input } from '../../components/ui';
import { isValidDateStr, todayInTz } from '../../lib/time';

interface SetupErrors {
  start?: string;
  weeks?: string;
  from?: string;
  until?: string;
}

function validate(start: string, weeks: string, from: string, until: string): SetupErrors {
  const errors: SetupErrors = {};
  if (!isValidDateStr(start)) errors.start = '请选择计划起始日期。';
  const n = Number(weeks);
  if (!Number.isInteger(n) || n < 1 || n > 52) errors.weeks = '请输入 1 到 52 之间的整数。';
  if (from && !isValidDateStr(from)) errors.from = '日期格式应为 YYYY-MM-DD。';
  if (until && !isValidDateStr(until)) errors.until = '日期格式应为 YYYY-MM-DD。';
  if (!errors.from && !errors.until) {
    if (from && !until) errors.until = '请同时填写课程结束日期，或者两个都留空。';
    if (until && !from) errors.from = '请同时填写课程开始日期，或者两个都留空。';
    if (from && until && until < from) errors.until = '课程结束日期不能早于开始日期。';
  }
  return errors;
}

/** First run: choose where the plan starts. Only the plan is created; no actual records are ever generated. */
export function SetupCard({ timezone }: { timezone: string }) {
  const [start, setStart] = useState(() => todayInTz(timezone));
  const [weeks, setWeeks] = useState('6');
  const [from, setFrom] = useState('');
  const [until, setUntil] = useState('');
  const [tried, setTried] = useState(false);
  const init = useInitPlan();
  const errors = tried ? validate(start, weeks, from, until) : {};

  async function onSubmit(e: FormEvent) {
    e.preventDefault();
    setTried(true);
    if (Object.keys(validate(start, weeks, from, until)).length > 0) return;
    const body: InitPlanInput = { start_date: start, weeks: Number(weeks) };
    if (from && until) {
      body.course_valid_from = from;
      body.course_valid_until = until;
    }
    try {
      await init.mutateAsync(body);
    } catch {
      /* shown below */
    }
  }

  return (
    <Card title="开始使用：生成你的计划" className="today-setup">
      <form className="today-setup-form" onSubmit={onSubmit} noValidate>
        <p>
          按预置的每周模板生成计划：主攻日（周一、二、五、六、日）的固定时段、周三/周四的固定课程和留空的恢复时间。
          只会生成计划，不会生成任何实际投入记录。时区 {timezone}，24 小时制，周一为一周开始。
        </p>
        <div className="today-setup-row">
          <Input label="计划起始日期" type="date" required value={start} onChange={(e) => setStart(e.target.value)} error={errors.start} />
          <Input
            label="生成几周"
            type="number"
            inputMode="numeric"
            min={1}
            max={52}
            required
            value={weeks}
            onChange={(e) => setWeeks(e.target.value)}
            error={errors.weeks}
            hint="只是计划范围，不代表学期长度；以后可以延长。"
          />
        </div>
        <fieldset className="today-setup-course">
          <legend>课程生效日期（可选）</legend>
          <p className="field-hint">
            应用不知道你的学期何时开始和结束，也不会替你编造放假或期末日期。不填写时，课表会作为「待确认的课表模板」显示，之后可以在周计划页补上。
          </p>
          <div className="today-setup-row">
            <Input label="课程开始日期" type="date" value={from} onChange={(e) => setFrom(e.target.value)} error={errors.from} />
            <Input label="课程结束日期" type="date" value={until} onChange={(e) => setUntil(e.target.value)} error={errors.until} />
          </div>
        </fieldset>
        {init.isError && <ErrorNotice error={init.error} title="没有生成计划" />}
        {init.isSuccess && (
          <p role="status" className="today-saved">
            已生成 {init.data.blocks_created} 个计划块（到 {init.data.horizon_end}），正在载入今日……
          </p>
        )}
        <div>
          <Button variant="primary" type="submit" loading={init.isPending}>
            生成计划
          </Button>
        </div>
      </form>
    </Card>
  );
}
