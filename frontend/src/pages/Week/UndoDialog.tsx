/**
 * "撤销最近一次修改": shows which version would be undone and asks for confirmation. Undo writes a NEW plan version
 * that reverses the plan changes; actual records, day reviews and the database as a whole are left alone.
 */
import { useState } from 'react';
import { resultFromError, usePlanVersion, useUndoPlan, type PlanStatus } from '../../api';
import { Button, Dialog, ErrorNotice, Spinner, useToast } from '../../components/ui';
import { ApplyResultView } from './ApplyResultView';
import { sourceLabel } from './labels';
import { formatInstant } from './VersionHistory';

interface UndoDialogProps {
  status: PlanStatus;
  timezone: string;
  onClose: () => void;
}

export function UndoDialog({ status, timezone, onClose }: UndoDialogProps) {
  const toast = useToast();
  const undo = useUndoPlan();
  const target = status.undo_available ? (status.undo_version ?? null) : null;
  const version = usePlanVersion(target);
  const [error, setError] = useState<unknown>(null);

  async function onConfirm() {
    setError(null);
    try {
      const result = await undo.mutateAsync();
      toast.show(`已撤销版本 ${target ?? ''}，生成新的计划版本 ${result.new_version ?? ''}`, { tone: 'success' });
      onClose();
    } catch (err) {
      setError(err);
    }
  }

  const failure = resultFromError(error);
  const footer = (
    <>
      <Button variant="ghost" onClick={onClose}>
        {target === null ? '知道了' : '不撤销'}
      </Button>
      {target !== null && (
        <Button variant="primary" onClick={() => void onConfirm()} loading={undo.isPending} disabled={error !== null}>
          确认撤销
        </Button>
      )}
    </>
  );

  return (
    <Dialog open onClose={onClose} title="撤销最近一次计划修改" footer={footer}>
      {target === null ? (
        <p>目前没有可以撤销的计划修改。初始化、撤销本身和恢复备份生成的版本不能再被撤销。</p>
      ) : (
        <>
          <p>
            撤销会生成一个<strong>新的计划版本</strong>，把版本 {target} 做的计划修改反过来；不会恢复整个数据库，也不会改动已记录的实际投入和每日复盘。
          </p>
          {version.isPending ? (
            <Spinner label="正在加载要撤销的版本" />
          ) : version.isError ? (
            <ErrorNotice error={version.error} title="无法加载要撤销的版本" />
          ) : (
            version.data && (
              <dl className="wk-undo-target">
                <div>
                  <dt>将撤销</dt>
                  <dd>
                    版本 {version.data.version}（{sourceLabel(version.data.source)}）
                  </dd>
                </div>
                <div>
                  <dt>内容</dt>
                  <dd>{version.data.summary}</dd>
                </div>
                {version.data.reason && (
                  <div>
                    <dt>原因</dt>
                    <dd>{version.data.reason}</dd>
                  </div>
                )}
                <div>
                  <dt>时间</dt>
                  <dd>{formatInstant(version.data.created_at, timezone)}</dd>
                </div>
                <div>
                  <dt>变动数</dt>
                  <dd className="tabular">{version.data.change_count}</dd>
                </div>
              </dl>
            )
          )}
        </>
      )}
      {failure ? (
        <ApplyResultView result={failure} errorTitle="没有撤销" />
      ) : (
        error !== null && <ErrorNotice error={error} title="没有撤销" />
      )}
    </Dialog>
  );
}
