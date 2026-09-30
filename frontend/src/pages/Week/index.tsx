/**
 * 周计划: browse weeks, see PLAN totals (fixed work vs budget, class time, flex, breaks — never actual effort), edit
 * one date ("仅修改这一次") or the template from a future date ("修改之后的模板"), undo the latest change, switch to the
 * stable phase and extend the plan. Every change goes through the same server dry run → confirm → apply path.
 */
import { useState, type ReactNode } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useExtendPlan, usePlanStatus, usePlanWeek, useTimezone, type PlanStatus } from '../../api';
import { Button, Card, EmptyState, ErrorNotice, Input, Spinner, useToast } from '../../components/ui';
import { addDays, formatDateZh, isValidDateStr, weekStart } from '../../lib/time';
import { usePageTitle } from '../../lib/usePageTitle';
import { BlockEditorDialog, targetKey, type BlockEditTarget } from './BlockEditorDialog';
import { CourseRangePanel } from './CourseRangePanel';
import { StablePhaseDialog } from './StablePhaseDialog';
import { TemplatePanel } from './TemplatePanel';
import { UndoDialog } from './UndoDialog';
import { VersionHistory } from './VersionHistory';
import { WeekGrid } from './WeekGrid';
import { WeekTotalsPanel } from './WeekTotalsPanel';
import './week.css';

export default function WeekPage() {
  usePageTitle('周计划');
  const status = usePlanStatus();
  const timezone = useTimezone();

  let body: ReactNode;
  if (status.isPending) {
    body = <Spinner label="正在读取计划状态" />;
  } else if (status.isError) {
    body = <ErrorNotice error={status.error} title="无法读取计划状态" onRetry={() => void status.refetch()} />;
  } else if (!status.data.initialized) {
    body = (
      <Card>
        <EmptyState
          title="还没有计划"
          description="周计划需要先在今日页选择计划起始日期并生成默认的 6 周计划。生成后只有计划，没有任何实际记录。"
          action={
            <Link className="btn btn-primary" to="/">
              去今日初始化
            </Link>
          }
        />
      </Card>
    );
  } else {
    body = <WeekView status={status.data} timezone={timezone} />;
  }

  return (
    <div className="page wk-page">
      <header className="wk-page-header">
        <h1>周计划</h1>
        {status.data?.initialized && (
          <p className="text-muted">
            当前计划版本 {status.data.plan_version} · 时区 {status.data.timezone} · 周一为一周开始
          </p>
        )}
      </header>
      {body}
    </div>
  );
}

function WeekView({ status, timezone }: { status: PlanStatus; timezone: string }) {
  const [params, setParams] = useSearchParams();
  const today = status.today;
  const thisWeek = weekStart(today);
  const raw = params.get('week');
  const ws = raw && isValidDateStr(raw) ? weekStart(raw) : thisWeek;
  const week = usePlanWeek(ws);
  const [edit, setEdit] = useState<BlockEditTarget | null>(null);
  const [dialog, setDialog] = useState<'undo' | 'stable' | null>(null);

  function goTo(date: string) {
    const next = weekStart(date);
    setParams(next === thisWeek ? {} : { week: next });
  }

  const weekEnd = addDays(ws, 6);
  return (
    <>
      <nav className="wk-nav" aria-label="切换周">
        <div className="wk-nav-buttons">
          <Button size="sm" onClick={() => goTo(addDays(ws, -7))}>
            上一周
          </Button>
          <Button size="sm" onClick={() => goTo(today)} disabled={ws === thisWeek}>
            本周
          </Button>
          <Button size="sm" onClick={() => goTo(addDays(ws, 7))}>
            下一周
          </Button>
        </div>
        <p className="wk-nav-range tabular" aria-live="polite">
          {formatDateZh(ws)} – {formatDateZh(weekEnd, { year: false })}
          {ws === thisWeek && '（本周）'}
        </p>
        <div className="wk-nav-jump">
          <Input
            label="跳到日期"
            type="date"
            value={ws}
            onChange={(e) => {
              if (isValidDateStr(e.target.value)) goTo(e.target.value);
            }}
          />
        </div>
      </nav>

      <CourseRangePanel status={status} />

      <div className="wk-toolbar">
        <Button size="sm" onClick={() => setDialog('undo')}>
          撤销最近一次修改
        </Button>
        <Button size="sm" onClick={() => setDialog('stable')}>
          进入稳定阶段…
        </Button>
        <span className="text-muted">
          {status.undo_available && status.undo_version
            ? `可撤销：版本 ${status.undo_version}`
            : '目前没有可以撤销的修改'}
        </span>
      </div>

      {week.isPending ? (
        <Spinner label="正在加载这一周" />
      ) : week.isError ? (
        <ErrorNotice error={week.error} title="这一周加载失败" onRetry={() => void week.refetch()} />
      ) : (
        <>
          <ExtendNotice status={status} weekStart={ws} weekEnd={weekEnd} missing={week.data.days.some((d) => !d.materialized)} />
          <WeekTotalsPanel totals={week.data.totals} />
          <section className="card wk-week" aria-labelledby="wk-week-title">
            <header className="card-header">
              <h2 id="wk-week-title" className="card-title">
                本周安排（仅修改这一次）
              </h2>
            </header>
            <p className="wk-scope wk-scope-once">
              <strong>仅修改这一次</strong>：这里的修改只影响所选日期的那一个计划块，不改每周模板。要让之后每一周都改变，请用下面的「每周模板」。
            </p>
            {!week.data.course_range_confirmed && week.data.days.some((d) => d.blocks.some((b) => b.kind === 'class')) && (
              <p className="wk-muted-line">本周的课程块来自待确认的课表模板。</p>
            )}
            <WeekGrid days={week.data.days} today={today} onEdit={setEdit} />
          </section>
        </>
      )}

      <TemplatePanel weekStart={ws} today={today} />
      <VersionHistory timezone={timezone} />

      {edit && <BlockEditorDialog key={targetKey(edit)} target={edit} onClose={() => setEdit(null)} />}
      {dialog === 'undo' && <UndoDialog status={status} timezone={timezone} onClose={() => setDialog(null)} />}
      {dialog === 'stable' && <StablePhaseDialog today={today} onClose={() => setDialog(null)} />}
    </>
  );
}

interface ExtendNoticeProps {
  status: PlanStatus;
  weekStart: string;
  weekEnd: string;
  missing: boolean;
}

function ExtendNotice({ status, weekStart: ws, weekEnd, missing }: ExtendNoticeProps) {
  const toast = useToast();
  const extend = useExtendPlan();
  const [error, setError] = useState<unknown>(null);
  if (!missing) return null;
  const start = status.plan_start_date ?? null;
  if (start && weekEnd < start) {
    return (
      <p className="wk-notice" role="status">
        这一周在计划起始日期（{formatDateZh(start)}）之前，没有计划。
      </p>
    );
  }
  const beyond = status.horizon_end ? ws > status.horizon_end || weekEnd > status.horizon_end : true;
  if (!beyond) return null;

  async function onExtend() {
    setError(null);
    try {
      const result = await extend.mutateAsync({ through_date: weekEnd });
      toast.show(`计划已生成到 ${result.horizon_end}（新增 ${result.blocks_created} 个计划块）`, { tone: 'success' });
    } catch (err) {
      setError(err);
    }
  }

  return (
    <div className="wk-notice" role="status">
      <p>
        这一周有日期还没有生成计划（目前生成到 {status.horizon_end ? formatDateZh(status.horizon_end) : '—'}）。可以按当前模板把计划生成到这一周结束；只会新增计划块，不会生成任何实际记录。
      </p>
      <div>
        <Button size="sm" variant="primary" onClick={() => void onExtend()} loading={extend.isPending}>
          把计划生成到 {formatDateZh(weekEnd, { year: false })}
        </Button>
      </div>
      {error !== null && <ErrorNotice error={error} title="没有生成计划" />}
    </div>
  );
}
