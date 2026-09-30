import { usePlanVersions, useTimezone } from '../../api';
import { Badge, Button, Card, ErrorNotice, Spinner } from '../../components/ui';
import { ChangeDiff } from './ChangeDiff';
import { formatInstant } from './format';

export function ChangeLogSection({ onOpenProposal }: { onOpenProposal: (id: string) => void }) {
  const query = usePlanVersions({ limit: 20, includeChanges: true });
  const tz = useTimezone();
  return <Card title="计划变更与版本">
    <p>手动编辑、AI 提案、撤销与恢复都保留独立版本。撤销不会覆盖已经确认的实际投入。</p>
    {query.isPending ? <Spinner /> : query.isError ? <ErrorNotice error={query.error} /> : query.data.items.map((v) => <details className="ai-change" key={v.version}>
      <summary>v{v.version} · {v.summary} <Badge>{v.source}</Badge> · {formatInstant(v.created_at, tz)}</summary>
      <p>{v.reason}</p><p>操作者：{v.actor} · {v.change_count} 项变更{v.undone ? ' · 已被撤销' : ''}</p>
      {v.proposal_id && <Button onClick={() => onOpenProposal(v.proposal_id!)}>查看关联提案</Button>}
      {v.changes?.map((c) => <ChangeDiff key={c.seq} change={c} />)}
    </details>)}
  </Card>;
}
