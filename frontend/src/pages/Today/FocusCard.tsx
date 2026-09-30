import { useId, useState } from 'react';
import { useSaveDayLog, type TodayView } from '../../api';
import { Badge, Button, Card, Dialog, EmptyState, ErrorNotice } from '../../components/ui';
import { STATUS_LABELS, STATUS_TONES, blockById } from './helpers';

export const MAX_FOCUS = 3;

/** Today's 1–3 most important tasks, picked from the existing schedule and saved with the day log. */
export function FocusCard({ today }: { today: TodayView }) {
  const [picking, setPicking] = useState(false);
  const focus = today.focus_block_ids.map((id) => blockById(today, id)).filter((b) => b !== undefined);
  const candidates = today.blocks.filter((b) => b.kind === 'work');

  return (
    <Card
      title="今日重点"
      className="today-focus"
      data-testid="focus-card"
      actions={
        candidates.length > 0 && (
          <Button size="sm" variant="secondary" onClick={() => setPicking(true)}>
            {focus.length > 0 ? '调整重点' : '选择重点'}
          </Button>
        )
      }
    >
      {focus.length > 0 ? (
        <ol className="today-focus-list">
          {focus.map((b) => (
            <li key={b.id} data-testid="focus-item">
              <span className="today-mono">
                {b.start_time}–{b.end_time}
              </span>{' '}
              <span className="today-focus-title">{b.title}</span>{' '}
              {b.status !== 'planned' && <Badge tone={STATUS_TONES[b.status]}>{STATUS_LABELS[b.status]}</Badge>}
            </li>
          ))}
        </ol>
      ) : candidates.length > 0 ? (
        <EmptyState title="还没有选今日重点" description="从今天的安排里选 1–3 项最重要的任务，时间紧时先保证它们。" />
      ) : (
        <p className="field-hint">今天没有可选的任务块，不需要设置重点。</p>
      )}
      {picking && <FocusPicker today={today} onClose={() => setPicking(false)} />}
    </Card>
  );
}

function FocusPicker({ today, onClose }: { today: TodayView; onClose: () => void }) {
  const idBase = useId();
  const candidates = today.blocks.filter((b) => b.kind === 'work');
  const [selected, setSelected] = useState<string[]>(() =>
    today.focus_block_ids.filter((id) => candidates.some((b) => b.id === id)),
  );
  const save = useSaveDayLog();

  function toggle(id: string, on: boolean) {
    setSelected((cur) => (on ? (cur.includes(id) ? cur : [...cur, id]) : cur.filter((x) => x !== id)));
  }

  async function onSave() {
    try {
      // keep the schedule order so the list reads top to bottom
      const ordered = candidates.map((b) => b.id).filter((id) => selected.includes(id));
      await save.mutateAsync({ date: today.date, focus_block_ids: ordered });
      onClose();
    } catch {
      /* shown below */
    }
  }

  return (
    <Dialog
      open
      onClose={onClose}
      title="选择今日重点"
      description={`最多 ${MAX_FOCUS} 项。只是标记重点，不会改动计划或生成投入记录。`}
      footer={
        <>
          <Button variant="ghost" onClick={onClose} disabled={save.isPending}>
            取消
          </Button>
          <Button variant="primary" onClick={onSave} loading={save.isPending}>
            保存重点
          </Button>
        </>
      }
    >
      <fieldset className="today-focus-picker">
        <legend className="visually-hidden">今天的任务块</legend>
        {candidates.map((b, i) => {
          const checked = selected.includes(b.id);
          const id = `${idBase}-${i}`;
          return (
            <div className="rec-check" key={b.id}>
              <input
                id={id}
                type="checkbox"
                checked={checked}
                disabled={!checked && selected.length >= MAX_FOCUS}
                onChange={(e) => toggle(b.id, e.target.checked)}
              />
              <label htmlFor={id}>
                <span className="today-mono">
                  {b.start_time}–{b.end_time}
                </span>{' '}
                {b.title}
              </label>
            </div>
          );
        })}
      </fieldset>
      <p className="field-hint" role="status">
        已选 {selected.length}/{MAX_FOCUS}
      </p>
      {save.isError && <ErrorNotice error={save.error} title="没有保存" />}
    </Dialog>
  );
}
