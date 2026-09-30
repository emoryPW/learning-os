import { useState } from 'react';
import { useDeleteRecord } from '../../api';
import { Button, Dialog, ErrorNotice } from '../ui';
import { RecordDialog } from './RecordDialog';
import './records.css';

/** Historical records can be corrected from a heatmap day's detail, not just from Today. */
export function RecordActions({ id }: { id: string }) {
  const [edit, setEdit] = useState(false);
  const [confirm, setConfirm] = useState(false);
  const remove = useDeleteRecord();
  async function deleteRecord() {
    try { await remove.mutateAsync({ id, confirm: true }); setConfirm(false); } catch { /* shown below */ }
  }
  return <div className="rec-actions">
    <Button size="sm" onClick={() => setEdit(true)}>修改记录</Button>
    <Button size="sm" variant="ghost" onClick={() => setConfirm(true)}>删除记录</Button>
    <RecordDialog open={edit} recordId={id} onClose={() => setEdit(false)} />
    <Dialog open={confirm} onClose={() => setConfirm(false)} title="删除这条投入记录？" description="删除会留下审计记录，并重新计算实际投入与热力图，不会删除计划。" footer={<><Button disabled={remove.isPending} onClick={() => setConfirm(false)}>保留</Button><Button variant="danger" loading={remove.isPending} onClick={() => void deleteRecord()}>确定删除</Button></>}>{remove.isError && <ErrorNotice error={remove.error} />}</Dialog>
  </div>;
}
