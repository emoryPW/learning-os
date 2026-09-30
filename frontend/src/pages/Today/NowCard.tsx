import { useTimer, type TodayBlock, type TodayView } from '../../api';
import { StartTimerButton, categoryLabel } from '../../components/records';
import { Badge, Card } from '../../components/ui';
import { formatMinutes } from '../../lib/format';
import { blockAt, blockById, kindLabel, minutesLeft, planGapMessage, type PlanGap } from './helpers';

function BlockLine({ block }: { block: TodayBlock }) {
  return (
    <p className="today-now-title">
      <span className="today-mono">
        {block.start_time}–{block.end_time}
      </span>{' '}
      {block.title}
    </p>
  );
}

/** "现在做什么": the current task (or what the time is for), one click to start timing it, and what comes next. */
export function NowCard({ today, planGap = null }: { today: TodayView; planGap?: PlanGap | null }) {
  const timer = useTimer();
  const active = timer.active;
  const current = blockById(today, today.current_block_id);
  const next = blockById(today, today.next_block_id);
  const around = current ? undefined : blockAt(today.blocks, today.local_time);
  const tasks = today.blocks.filter((b) => b.kind === 'work' || b.kind === 'class');

  let idle: string;
  if (around?.kind === 'break') idle = `现在是${around.title || '休息'}时间（到 ${around.end_time}）。休息不计入工作时长。`;
  else if (around?.kind === 'flex')
    idle = `现在是机动容量（到 ${around.end_time}）：不是已安排任务，可以休息，也可以处理临时事项并补记。`;
  else if (tasks.length === 0 && planGap) idle = planGapMessage(planGap);
  else if (tasks.length === 0)
    idle = today.day_type === 'focus' ? '今天没有安排。' : '今天除了固定课程没有别的安排，不需要额外学习。';
  else if (next) idle = '现在没有安排。';
  else idle = '今天的安排已经结束。';

  return (
    <Card title="现在做什么" className="today-now" data-testid="now-card">
      {current ? (
        <div className="today-now-current" data-testid="now-current">
          <div className="today-now-badges">
            <Badge tone="accent">当前</Badge>
            <Badge>{kindLabel(current)}</Badge>
            {current.category && <Badge>{categoryLabel(current.category)}</Badge>}
            {current.protected && <Badge tone="info">🔒 固定课程</Badge>}
          </div>
          <BlockLine block={current} />
          {current.definition_of_done && <p className="today-dod">完成条件：{current.definition_of_done}</p>}
          <p className="field-hint">还剩约 {formatMinutes(minutesLeft(current, today.local_time))}（计划时间，不等于实际投入）</p>
          <div className="today-now-actions">
            {active ? (
              <p className="today-now-timing" role="status">
                {active.block_id === current.id ? '正在为这一项计时。' : '已有一个计时在进行；同一时间只能计一项。'}
              </p>
            ) : (
              <StartTimerButton
                blockId={current.id}
                category={current.category}
                label={`开始计时：${current.title}`}
                size="md"
                variant="primary"
              />
            )}
          </div>
        </div>
      ) : (
        <p className="today-now-idle" data-testid="now-idle">
          {idle}
        </p>
      )}
      <div className="today-now-next" data-testid="now-next">
        <span className="today-label">下一项</span>
        {next ? <BlockLine block={next} /> : <p className="field-hint">今天没有更多安排。</p>}
      </div>
    </Card>
  );
}
