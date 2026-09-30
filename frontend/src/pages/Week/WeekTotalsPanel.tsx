/**
 * PLAN totals of one week: fixed work against the weekly budget (per budget group), class time, evening flex and
 * breaks, each shown on its own. None of these numbers are actual effort.
 */
import type { WeekTotals } from '../../api';
import { formatMinutes } from '../../lib/format';
import { signedMinutes } from './ApplyResultView';
import { groupLabel, orderedGroups } from './labels';

export function WeekTotalsPanel({ totals }: { totals: WeekTotals }) {
  const groups = orderedGroups(Object.keys(totals.by_group)).filter((g) => totals.by_group[g]);
  const diff = totals.work_minutes - totals.target_total_minutes;
  return (
    <section className="card wk-totals" aria-labelledby="wk-totals-title">
      <header className="card-header">
        <h2 id="wk-totals-title" className="card-title">
          本周计划时长
        </h2>
        <span className="text-muted">计划时长，不是实际投入</span>
      </header>
      <dl className="wk-stats">
        <div className="wk-stat" data-stat="work">
          <dt>固定任务</dt>
          <dd>
            <span className="wk-stat-value tabular">{formatMinutes(totals.work_minutes)}</span>
            <span className="wk-stat-sub tabular">
              目标 {formatMinutes(totals.target_total_minutes)}
              {totals.target_total_minutes > 0 && `（${diff === 0 ? '与目标一致' : `差 ${signedMinutes(diff)}`}）`}
            </span>
          </dd>
        </div>
        <div className="wk-stat" data-stat="class">
          <dt>课堂时间</dt>
          <dd>
            <span className="wk-stat-value tabular">{formatMinutes(totals.class_minutes)}</span>
            <span className="wk-stat-sub">单独统计，不在固定任务里</span>
          </dd>
        </div>
        <div className="wk-stat" data-stat="flex">
          <dt>晚间机动容量</dt>
          <dd>
            <span className="wk-stat-value tabular">{formatMinutes(totals.flex_minutes)}</span>
            <span className="wk-stat-sub">最多 10 小时，可选，不计入固定任务时长</span>
          </dd>
        </div>
        <div className="wk-stat" data-stat="break">
          <dt>休息与生活</dt>
          <dd>
            <span className="wk-stat-value tabular">{formatMinutes(totals.break_minutes)}</span>
            <span className="wk-stat-sub">不计入任何工作时长</span>
          </dd>
        </div>
      </dl>
      {groups.length > 0 && (
        <details className="wk-groups">
          <summary>按分组查看固定任务与周预算</summary>
          <table className="wk-table">
            <caption className="visually-hidden">各分组的计划时长与周预算</caption>
            <thead>
              <tr>
                <th scope="col">分组</th>
                <th scope="col">计划</th>
                <th scope="col">目标</th>
                <th scope="col">差额</th>
              </tr>
            </thead>
            <tbody>
              {groups.map((g) => {
                const row = totals.by_group[g];
                if (!row) return null;
                return (
                  <tr key={g}>
                    <th scope="row">{groupLabel(g)}</th>
                    <td className="tabular">{formatMinutes(row.scheduled_minutes)}</td>
                    <td className="tabular">{formatMinutes(row.target_minutes)}</td>
                    <td className="tabular">{signedMinutes(row.scheduled_minutes - row.target_minutes)}</td>
                  </tr>
                );
              })}
            </tbody>
            <tfoot>
              <tr>
                <th scope="row">合计</th>
                <td className="tabular">{formatMinutes(totals.work_minutes)}</td>
                <td className="tabular">{formatMinutes(totals.target_total_minutes)}</td>
                <td className="tabular">{signedMinutes(diff)}</td>
              </tr>
            </tfoot>
          </table>
        </details>
      )}
    </section>
  );
}
