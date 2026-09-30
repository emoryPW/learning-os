import { useState } from 'react';
import { useApplyProposal, useCreateProposal, useProposal, useProposals, useRebaseProposal, useRejectProposal, type ProposalDetail } from '../../api';
import { Badge, Button, Card, Dialog, EmptyState, ErrorNotice, Input, Spinner, Textarea } from '../../components/ui';
import { DailyLoadTable, WeeklyLoadTable, IssueList, WarningList } from '../Week/ApplyResultView';
import { ChangeDiff } from './ChangeDiff';
import { checkFileSize, parseJsonObject, readFileText } from './files';
import { isPlainObject } from './format';

const MAX_PROPOSAL_BYTES = 256 * 1024;
const STATUS = { pending: '待确认', applied: '已应用', rejected: '已拒绝' };

export function ProposalsSection({ selectedId, onOpen, onReexport }: {
  selectedId: string | null; onOpen: (id: string | null) => void; onReexport: () => void;
}) {
  const list = useProposals();
  const detail = useProposal(selectedId);
  const create = useCreateProposal();
  const [text, setText] = useState('');
  const [error, setError] = useState<unknown>(null);
  const [notice, setNotice] = useState('');
  async function submit() {
    setError(null); setNotice('');
    const parsed = parseJsonObject(text, { maxBytes: MAX_PROPOSAL_BYTES, label: 'proposal JSON' });
    if (!parsed.ok) { setError(parsed.error); return; }
    if (!isPlainObject(parsed.value)) return;
    try {
      const result = await create.mutateAsync(parsed.value);
      setNotice(result.idempotent ? '同一 proposal_id 的相同提案已存在，没有重复创建。' : '已保存为待确认提案，尚未修改计划。');
      onOpen(result.proposal_id);
    } catch (err) { setError(err); }
  }
  async function upload(file?: File) {
    setError(null); if (!file) return;
    try {
      const size = checkFileSize(file, MAX_PROPOSAL_BYTES, '提案');
      if (size && !size.ok) throw size.error;
      setText(await readFileText(file));
    } catch (err) { setError(err); }
  }
  return <div className="ai-stack-lg">
    <Card title="导入调整提案"><div className="ai-stack">
      <p>只读取 JSON 数据，不执行自然语言、SQL 或代码。AI 不能修改历史 effort、已完成记录、复盘或自行解除课程保护。</p>
      <Input label="上传 proposal.json" type="file" accept=".json,application/json" onChange={(e) => void upload(e.target.files?.[0])} />
      <Textarea label="粘贴 proposal JSON" rows={10} value={text} onChange={(e) => setText(e.target.value)} />
      <div><Button variant="primary" loading={create.isPending} onClick={() => void submit()}>校验并预览提案</Button></div>
      {error != null && <ErrorNotice error={error} />}{notice && <p role="status">{notice}</p>}
    </div></Card>
    {selectedId && (detail.isPending ? <Spinner label="正在重新计算预览" /> : detail.isError ? <ErrorNotice error={detail.error} onRetry={() => void detail.refetch()} /> :
      <ProposalReview key={`${detail.data.proposal.id}-${detail.data.current_plan_version}-${detail.data.proposal.status}`} detail={detail.data} onOpen={onOpen} onReexport={onReexport} onRefresh={() => void detail.refetch()} />)}
    <Card title="提案列表（与生效计划分开保存）">
      {list.isPending ? <Spinner /> : list.isError ? <ErrorNotice error={list.error} /> : list.data.items.length === 0 ? <EmptyState title="还没有提案" description="导出上下文后，把 AI 返回的 JSON 粘贴到上方。" /> :
        <ul className="ai-proposal-list">{list.data.items.map((p) => <li key={p.id}><Button variant="ghost" onClick={() => onOpen(p.id)}>{p.summary ?? p.id}</Button> <Badge>{STATUS[p.status]}</Badge>{p.stale && <Badge tone="warning">版本过期</Badge>}<p className="ai-muted">{p.source} · 基于 v{p.base_plan_version} · {p.created_at}</p></li>)}</ul>}
    </Card>
  </div>;
}

function ProposalReview({ detail, onOpen, onReexport, onRefresh }: {
  detail: ProposalDetail; onOpen: (id: string | null) => void; onReexport: () => void; onRefresh: () => void;
}) {
  const [acked, setAcked] = useState<string[]>([]);
  const [confirm, setConfirm] = useState(false);
  const apply = useApplyProposal();
  const reject = useRejectProposal();
  const rebase = useRebaseProposal();
  // OpenAPI marks fields with server-side empty-list defaults as optional.
  const {
    needs_ack: needsAck = [], errors = [], warnings = [], operations = [],
    daily_load: dailyLoad = [], weekly_load: weeklyLoad = [], skipped = [],
  } = detail;
  const pending = detail.proposal.status === 'pending';
  const busy = apply.isPending || reject.isPending || rebase.isPending;
  const valid = pending && detail.validity === 'valid';
  const canApply = valid && operations.length > 0 && needsAck.every((code) => acked.includes(code));
  async function commit() {
    if (!canApply) return;
    try { await apply.mutateAsync({ id: detail.proposal.id, confirm: true, acknowledgedWarnings: acked }); setConfirm(false); } catch { setConfirm(false); onRefresh(); }
  }
  async function clone() {
    try { const result = await rebase.mutateAsync({ id: detail.proposal.id }); onOpen(result.proposal_id); } catch { /* shown below */ }
  }
  return <Card title="调整预览"><div className="ai-stack">
    <h3>{detail.proposal.summary}</h3>
    <p><Badge>{STATUS[detail.proposal.status]}</Badge> 基于 v{detail.base_plan_version} · 当前 v{detail.current_plan_version} · {detail.totals.operations} 个操作</p>
    {pending && detail.validity === 'stale' && <div className="ai-notice-warn" role="alert"><p>版本过期，不能直接应用。请重新导出，或在最新计划上创建一个新预览并再次检查差异。</p><div className="ai-actions"><Button onClick={onReexport}>重新导出</Button><Button loading={rebase.isPending} onClick={() => void clone()}>基于最新版本重新预览</Button></div></div>}
    <IssueList issues={errors.filter((e) => e.code !== 'warnings_require_ack')} title="提案未通过校验" />
    <WarningList warnings={warnings} needsAck={needsAck} acked={acked} onAck={(code, checked) => setAcked((old) => checked ? [...new Set([...old, code])] : old.filter((v) => v !== code))} />
    {operations.map((op) => <section className="ai-change" key={op.index}><h4>{op.index + 1}. {op.summary}</h4>{op.reason && <p>原因：{op.reason}</p>}{(op.changes ?? []).map((c, i) => <ChangeDiff key={`${c.entity_id}-${i}`} change={c} />)}</section>)}
    <section className="ai-table-wrap" aria-label="负荷变化"><DailyLoadTable rows={dailyLoad} /><WeeklyLoadTable rows={weeklyLoad} /></section>
    {skipped.length > 0 && <details><summary>保持不变的项目</summary><ul>{skipped.map((s, i) => <li key={i}>{s.date} {s.message}</li>)}</ul></details>}
    {pending && <div className="ai-actions"><Button variant="primary" disabled={!canApply || busy} onClick={() => setConfirm(true)}>确认应用提案…</Button><Button disabled={busy} onClick={() => reject.mutate({ id: detail.proposal.id })}>拒绝提案</Button><Button onClick={onRefresh} disabled={busy}>刷新预览</Button></div>}
    {apply.isError && <ErrorNotice error={apply.error} />}{reject.isError && <ErrorNotice error={reject.error} />}{rebase.isError && <ErrorNotice error={rebase.error} />}
    <Dialog open={confirm} onClose={() => { if (!apply.isPending) setConfirm(false); }} title="确认应用这份提案？" description="整批变更将一次事务应用，并生成新计划版本；不会改写实际投入。" footer={<><Button disabled={apply.isPending} onClick={() => setConfirm(false)}>取消</Button><Button variant="primary" loading={apply.isPending} disabled={!canApply} onClick={() => void commit()}>确认并应用</Button></>}><p>{detail.proposal.summary}</p><p>应用前服务器会再次校验版本与冲突。</p></Dialog>
  </div></Card>;
}
