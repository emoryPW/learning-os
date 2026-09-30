import { useRef, useState } from 'react';
import { useBackupList, useDownloadBackup, useInspectBackup, useRestoreBackup, MAX_BACKUP_UPLOAD_BYTES } from '../../api';
import { Button, Card, Dialog, ErrorNotice, Input } from '../../components/ui';
import { checkFileSize, parseJsonObject, readFileText } from './files';
import { formatBytes, isPlainObject } from './format';

export function BackupSection() {
  const list = useBackupList();
  const download = useDownloadBackup();
  const inspect = useInspectBackup();
  const restore = useRestoreBackup();
  const [document, setDocument] = useState<string | null>(null);
  const [confirm, setConfirm] = useState(false);
  const [error, setError] = useState<unknown>(null);
  const uploadVersion = useRef(0);
  async function upload(file?: File) {
    const version = ++uploadVersion.current;
    setDocument(null); inspect.reset(); restore.reset(); setError(null); setConfirm(false);
    if (!file) return;
    try {
      const tooLarge = checkFileSize(file, MAX_BACKUP_UPLOAD_BYTES, '备份');
      if (tooLarge && !tooLarge.ok) throw tooLarge.error;
      const text = await readFileText(file);
      const parsed = parseJsonObject(text, { maxBytes: MAX_BACKUP_UPLOAD_BYTES, label: '备份' });
      if (!parsed.ok) throw parsed.error;
      if (!isPlainObject(parsed.value) || version !== uploadVersion.current) return;
      // Parsing is only for a friendly format check; send the file's original numeric literals to the server.
      await inspect.mutateAsync(text);
      if (version === uploadVersion.current) setDocument(text);
    } catch (err) { if (version === uploadVersion.current) setError(err); }
  }
  async function apply() {
    if (!document) return;
    try { await restore.mutateAsync({ backup: document, confirm: true }); setConfirm(false); setDocument(null); inspect.reset(); } catch (err) { setError(err); }
  }
  return <div className="ai-stack-lg">
    <Card title="完整逻辑备份"><p>备份包含计划、模板、实际记录、复盘和版本，不包含 API token、服务密钥或浏览器会话。文件只下载到本机。</p>
      <Button onClick={() => download.mutate()} loading={download.isPending}>下载完整 JSON 备份</Button>
      {download.isError && <ErrorNotice error={download.error} />}
    </Card>
    <Card title="恢复前检查"><div className="ai-stack">
      <Input label="选择备份 JSON 文件" type="file" accept=".json,application/json" disabled={inspect.isPending || restore.isPending} onChange={(e) => void upload(e.target.files?.[0])} />
      {inspect.isPending && <p role="status">正在校验格式、引用与时间记录……</p>}
      {document && inspect.data && <><dl className="ai-dl"><div><dt>导出时间</dt><dd>{inspect.data.exported_at}</dd></div><div><dt>时区</dt><dd>{inspect.data.timezone}</dd></div><div><dt>实际记录</dt><dd>{inspect.data.records_count} 条</dd></div><div><dt>记录日期范围</dt><dd>{inspect.data.record_date_range ? `${inspect.data.record_date_range.start} 至 ${inspect.data.record_date_range.end}` : '无记录'}</dd></div></dl>
        <details><summary>各表数据量与版本</summary><pre>{JSON.stringify({ counts: inspect.data.counts, versions: inspect.data.plan_version_range }, null, 2)}</pre></details>
        {inspect.data.warnings.map((w) => <p key={w} className="ai-notice-warn">{w}</p>)}
        <div><Button variant="danger" onClick={() => setConfirm(true)}>恢复这份备份…</Button></div></>}
      {error != null && <ErrorNotice error={error} />}
      {restore.isSuccess && <p role="status">恢复完成。恢复前的数据已保存为 {restore.data.pre_restore_backup}，新计划版本 v{restore.data.plan_version}。</p>}
    </div></Card>
    <Card title="本机自动备份">{list.isError ? <ErrorNotice error={list.error} /> : <><p className="ai-muted">数据目录的 backups/ 中保存恢复前快照。</p><ul>{list.data?.items.map((b) => <li key={b.name}>{b.name} · {formatBytes(b.size_bytes)} · {b.modified_at}</li>)}</ul>{list.data?.items.length === 0 && <p>尚无自动备份。</p>}</>}</Card>
    <Dialog open={confirm} onClose={() => { if (!restore.isPending) setConfirm(false); }} title="确认替换当前数据？" description="恢复将替换当前全部计划与记录。程序会先备份当前数据，成功后再恢复上传的内容。此操作不会上传云端。" footer={<><Button onClick={() => setConfirm(false)} disabled={restore.isPending}>取消</Button><Button variant="danger" loading={restore.isPending} onClick={() => void apply()}>确认恢复并替换</Button></>}>
      <p>请确认已经检查上述摘要，并且选择的是需要恢复的文件。</p>{restore.isError && <ErrorNotice error={restore.error} />}
    </Dialog>
  </div>;
}
