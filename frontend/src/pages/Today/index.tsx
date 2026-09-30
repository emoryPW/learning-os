import { useState, type FormEvent } from 'react';
import { Link } from 'react-router-dom';
import {
  useToday, useRecords, useSaveDayLog, useSetBlockStatus, usePlanStatus,
  type TodayView, type TodayBlock, type DayLog, type SettableBlockStatus,
} from '../../api';
import { RecordDialog, RecordList, TimerPanel, StartTimerButton, type RecordDefaults } from '../../components/records';
import { Badge, Button, Card, EmptyState, ErrorNotice, Select, Spinner, Textarea } from '../../components/ui';
import { formatDateZh } from '../../lib/time';
import { usePageTitle } from '../../lib/usePageTitle';
import { SetupCard } from './SetupCard';
import { NowCard } from './NowCard';
import { TotalsCard } from './TotalsCard';
import { FocusCard } from './FocusCard';
import { BlockDialog, type BlockDialogMode } from './BlockDialog';
import { AnnotationDialog } from './AnnotationDialog';
import { DAY_TYPE_MESSAGES, DAY_TYPE_TONES, STATUS_OPTIONS, isTask, isEditable, kindLabel, planGapFor, recordBlockOptions } from './helpers';
import './today.css';

export default function TodayPage() {
  usePageTitle('今日');
  const query = useToday();
  return <div className="page today-page">
    <header><h1>今日</h1>{query.data && <p className="text-muted">{query.data.date} · {query.data.weekday_label} · {query.data.timezone} · 计划 v{query.data.plan_version}</p>}</header>
    {query.isPending ? <Spinner label="正在读取今日" /> : query.isError ? <ErrorNotice error={query.error} onRetry={() => void query.refetch()} /> :
      !query.data.initialized ? <SetupCard timezone={query.data.timezone} /> : <TodayContent key={query.data.date} today={query.data} />}
  </div>;
}

function TodayContent({ today }: { today: TodayView }) {
  const records = useRecords({ start: today.date, end: today.date });
  const [manual, setManual] = useState<RecordDefaults | null>(null);
  const [edit, setEdit] = useState<{ block: TodayBlock; mode: BlockDialogMode } | null>(null);
  const [annotation, setAnnotation] = useState<TodayBlock | null>(null);
  const planStatus = usePlanStatus();
  const planGap = planGapFor(today.date, planStatus.data);
  const blocks = recordBlockOptions(today.blocks);
  const unfinished = today.blocks.filter((b) => today.unfinished_block_ids.includes(b.id));
  function log(block: TodayBlock) {
    setManual({ date: block.date, block_id: block.id, category: block.category, title: block.title });
  }
  return <>
    <p><Badge tone={DAY_TYPE_TONES[today.day_type]}>{today.day_type_label}</Badge> {DAY_TYPE_MESSAGES[today.day_type]}</p>
    {!today.course_range_confirmed && <p className="notice" role="note"><span>待确认的课表模板：请在<Link to="/week">周计划</Link>填写课程生效日期，不根据课表自动记录投入。</span></p>}
    <div className="today-top"><NowCard today={today} planGap={planGap} /><TimerPanel blocks={blocks} timezone={today.timezone} /></div>
    <TotalsCard today={today} />
    <FocusCard today={today} />
    <Card title="按时间排列的安排" actions={<Button onClick={() => setManual({ date: today.date })}>快速补记</Button>}>
      <p className="field-hint">标记完成和记录时间是两件事。机动容量不计入固定任务时长与完成率。</p>
      {today.blocks.length === 0 ? (planGap ?
        <EmptyState title="今天不在已生成的计划范围内"
          description={planGap.kind === 'before' ? `计划从 ${formatDateZh(planGap.start)} 开始，这之前没有生成安排。` : `计划目前只生成到 ${formatDateZh(planGap.horizon ?? planGap.start)}，之后的日期还没有安排。`}
          action={planGap.kind === 'before' ? <Link to={`/week?week=${planGap.start}`}>查看计划的第一周</Link> : <Link to="/week">去周计划延长计划</Link>} /> :
        <EmptyState title="今天没有计划块" description="可以留作恢复，也可以在周计划添加具体任务。" action={<Link to="/week">查看周计划</Link>} />) :
        <ol className="today-timeline">{today.blocks.map((block) => <TimelineBlock key={block.id} block={block} focused={today.focus_block_ids.includes(block.id)} onLog={() => log(block)} onEdit={() => setEdit({ block, mode: 'edit' })} onMove={() => setEdit({ block, mode: 'move' })} onAnnotation={() => setAnnotation(block)} />)}</ol>}
    </Card>
    {unfinished.length > 0 && <Card title="尚未完成的安排">
      <p className="field-hint">不会自动堆到明天。可以保留原样，或逐项选择新的日期。</p>
      <ul className="today-unfinished">{unfinished.map((block) => <li key={block.id}><span>{block.title}</span>{isEditable(block) && <Button size="sm" onClick={() => setEdit({ block, mode: 'move' })}>移到未来日期</Button>}</li>)}</ul>
    </Card>}
    <Card title="今日实际记录" actions={<Button onClick={() => setManual({ date: today.date })}>补记实际投入</Button>}>
      {records.isPending ? <Spinner /> : records.isError ? <ErrorNotice error={records.error} /> : <RecordList records={records.data.items} blocks={blocks} timezone={today.timezone} date={today.date} />}
    </Card>
    <ReviewCard key={today.date} log={today.log} />
    <RecordDialog open={manual !== null} defaults={manual ?? undefined} onClose={() => setManual(null)} blocks={blocks} timezone={today.timezone} />
    <BlockDialog block={edit?.block ?? null} mode={edit?.mode ?? 'edit'} planVersion={today.plan_version} onClose={() => setEdit(null)} />
    <AnnotationDialog block={annotation} onClose={() => setAnnotation(null)} />
  </>;
}

function TimelineBlock({ block, focused, onLog, onEdit, onMove, onAnnotation }: {
  block: TodayBlock; focused: boolean; onLog: () => void; onEdit: () => void; onMove: () => void; onAnnotation: () => void;
}) {
  const status = useSetBlockStatus();
  return <li className={`today-block today-block-${block.kind}${focused ? ' today-block-focus' : ''}`}>
    <div className="today-block-heading"><time className="today-mono">{block.start_time}–{block.end_time}</time><strong>{block.title}</strong><Badge>{kindLabel(block)}</Badge>{focused && <Badge tone="accent">重点</Badge>}{block.protected && <Badge tone="info">🔒 protected</Badge>}</div>
    {block.definition_of_done && <p>完成条件：{block.definition_of_done}</p>}
    {block.course_code && <p>{block.course_code} · {block.location}</p>}
    {block.note && <p className="today-note">{block.note}</p>}
    {block.output_link && <a href={block.output_link} target="_blank" rel="noopener noreferrer">产出链接</a>}
    {block.kind === 'flex' && <p className="field-hint">机动容量，不是任务，不计入完成率。在周计划里添加具体任务会切分这段容量。</p>}
    {isTask(block) && <div className="today-block-actions">
      <StartTimerButton blockId={block.id} category={block.category} />
      <Button size="sm" onClick={onLog}>补记</Button>
      {isEditable(block) && <><Button size="sm" onClick={onEdit}>编辑这一次</Button><Button size="sm" onClick={onMove}>移到未来日期</Button></>}
      <Button size="sm" variant="ghost" onClick={onAnnotation}>备注与产出</Button>
      <Select label={`任务状态：${block.title}`} value={block.status} options={STATUS_OPTIONS} disabled={status.isPending} onChange={(e) => status.mutate({ blockId: block.id, status: e.target.value as SettableBlockStatus })} />
    </div>}
    {status.isError && <ErrorNotice error={status.error} />}
  </li>;
}

function ReviewCard({ log }: { log: DayLog }) {
  // Keep unsaved text intact while the polling query updates totals in the background.
  const [done, setDone] = useState(log.done_text);
  const [blocked, setBlocked] = useState(log.blocked_text);
  const [tomorrow, setTomorrow] = useState(log.tomorrow_text);
  const [recovery, setRecovery] = useState(log.day_type_override === 'recovery');
  const save = useSaveDayLog();
  async function submit(e: FormEvent) {
    e.preventDefault();
    try { await save.mutateAsync({ date: log.date, done_text: done, blocked_text: blocked, tomorrow_text: tomorrow, day_type_override: recovery ? 'recovery' : null }); } catch { /* shown below */ }
  }
  return <Card title="三句复盘"><form className="today-form" onSubmit={submit}>
    <label className="rec-check"><input type="checkbox" checked={recovery} onChange={(e) => setRecovery(e.target.checked)} />将今天标为休息 / 恢复日（不改动计划与实际记录）</label>
    <Textarea label="今天完成了什么？" value={done} onChange={(e) => setDone(e.target.value)} maxLength={2000} />
    <Textarea label="卡在哪里？" value={blocked} onChange={(e) => setBlocked(e.target.value)} maxLength={2000} />
    <Textarea label="明天最重要的一件事是什么？" value={tomorrow} onChange={(e) => setTomorrow(e.target.value)} maxLength={2000} />
    <div><Button type="submit" loading={save.isPending}>保存复盘</Button></div>
    {save.isError && <ErrorNotice error={save.error} />}{save.isSuccess && <p role="status">复盘已保存。</p>}
  </form></Card>;
}
