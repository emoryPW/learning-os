/**
 * "进入稳定阶段": from a chosen future date, Monday's D block becomes 求职批处理 and the weekly budget moves website
 * time to job search; Tuesday's 17:00–17:30 résumé/website maintenance stays. Preview first, then confirm.
 */
import { useState } from 'react';
import { useStablePhaseApply, useStablePhasePreview } from '../../api';
import { Button, Dialog, Input, useToast } from '../../components/ui';
import { addDays, formatDateZh, isValidDateStr, weekStart } from '../../lib/time';
import { ReviewPanel } from './ApplyResultView';
import { useReviewFlow } from './useReviewFlow';

export function StablePhaseDialog({ today, onClose }: { today: string; onClose: () => void }) {
  const toast = useToast();
  const previewMutation = useStablePhasePreview();
  const applyMutation = useStablePhaseApply();
  const flow = useReviewFlow();
  const [date, setDate] = useState(() => weekStart(addDays(today, 7)));
  const [dateError, setDateError] = useState<string | null>(null);
  const [previewedFor, setPreviewedFor] = useState<string | null>(null);

  async function onPreview() {
    if (!isValidDateStr(date)) {
      setDateError('请选择生效日期。');
      return;
    }
    if (date <= today) {
      setDateError(`生效日期必须晚于今天（${today}）；过去和今天的计划不会被修改。`);
      return;
    }
    setDateError(null);
    setPreviewedFor(date);
    await flow.runPreview(() => previewMutation.mutateAsync({ effective_from: date }));
  }

  async function onApply() {
    if (!previewedFor) return;
    const result = await flow.runApply((ack) =>
      applyMutation.mutateAsync({ effective_from: previewedFor, acknowledge_warnings: ack }),
    );
    if (result) {
      toast.show(`已进入稳定阶段，${previewedFor} 起生效（计划版本 ${result.new_version ?? ''}）`, { tone: 'success' });
      onClose();
    }
  }

  const reviewing = previewedFor !== null;
  const footer = reviewing ? (
    <>
      <Button
        variant="ghost"
        onClick={() => {
          setPreviewedFor(null);
          flow.reset();
        }}
        disabled={flow.busy}
      >
        换个日期
      </Button>
      <Button variant="primary" onClick={() => void onApply()} disabled={!flow.canApply || flow.stale} loading={flow.busy}>
        确认进入稳定阶段
      </Button>
    </>
  ) : (
    <>
      <Button variant="ghost" onClick={onClose}>
        关闭
      </Button>
      <Button variant="primary" onClick={() => void onPreview()} loading={flow.busy}>
        预览变更
      </Button>
    </>
  );

  return (
    <Dialog open onClose={onClose} title="进入稳定阶段" footer={footer} size="lg">
      <div className="wk-form">
        <ul className="wk-change-list">
          <li>从生效日期起，每周一 D 块（14:45–16:15）由「个人网站 / 简历建设」改为「求职批处理」。</li>
          <li>周二 17:00–17:30 的简历/网站资料维护保留。</li>
          <li>这是一次「修改之后的模板」；今天和过去的计划、单独修改过的块、实际投入都不会被改写。</li>
        </ul>
        {reviewing ? (
          <ReviewPanel
            flow={flow}
            scopeNote={
              <p className="wk-scope wk-scope-template">
                <strong>预览</strong>：{formatDateZh(previewedFor, { weekday: true })} 起生效。确认之前不会保存任何修改。
              </p>
            }
            onRepreview={() => void flow.runPreview(() => previewMutation.mutateAsync({ effective_from: previewedFor }))}
          />
        ) : (
          <Input
            label="生效日期（必须晚于今天）"
            type="date"
            value={date}
            min={addDays(today, 1)}
            onChange={(e) => {
              setDate(e.target.value);
              setDateError(null);
            }}
            error={dateError ?? undefined}
            hint="默认是下周一。"
            required
          />
        )}
      </div>
    </Dialog>
  );
}
