/** The latest plan versions (who/what/why), newest first. Read-only. */
import { usePlanVersions } from '../../api';
import { Badge, ErrorNotice, Spinner } from '../../components/ui';
import { sourceLabel } from './labels';

export function formatInstant(iso: string, timezone: string): string {
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return new Intl.DateTimeFormat('zh-CN', {
    timeZone: timezone,
    year: 'numeric',
    month: '2-digit',
    day: '2-digit',
    hour: '2-digit',
    minute: '2-digit',
    hourCycle: 'h23',
  }).format(d);
}

export function VersionHistory({ timezone, limit = 10 }: { timezone: string; limit?: number }) {
  const query = usePlanVersions({ limit });
  return (
    <section className="card wk-versions" aria-labelledby="wk-versions-title">
      <header className="card-header">
        <h2 id="wk-versions-title" className="card-title">
          最近的计划版本
        </h2>
        {query.data && <span className="text-muted">当前版本 {query.data.current_version}</span>}
      </header>
      {query.isPending ? (
        <Spinner label="正在加载版本记录" />
      ) : query.isError ? (
        <ErrorNotice error={query.error} title="版本记录加载失败" onRetry={() => void query.refetch()} />
      ) : query.data.items.length === 0 ? (
        <p className="wk-muted-line">还没有计划版本。</p>
      ) : (
        <ol className="wk-version-list">
          {query.data.items.map((v) => (
            <li key={v.version} className="wk-version">
              <div className="wk-version-head">
                <span className="tabular">版本 {v.version}</span>
                <Badge>{sourceLabel(v.source)}</Badge>
                {v.is_undo && <Badge tone="info">撤销了版本 {v.undo_of_version ?? ''}</Badge>}
                {v.undone && <Badge>已被版本 {v.undone_by_version ?? ''} 撤销</Badge>}
                <span className="text-muted tabular">{formatInstant(v.created_at, timezone)}</span>
              </div>
              <p className="wk-version-summary">{v.summary}</p>
              {v.reason && v.reason !== v.summary && <p className="wk-muted-line">原因：{v.reason}</p>}
            </li>
          ))}
        </ol>
      )}
    </section>
  );
}
