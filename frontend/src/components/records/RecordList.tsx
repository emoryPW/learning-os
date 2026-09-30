/**
 * A list of actual-effort records with edit and (explicitly confirmed) delete. Each item shows raw time and weighted
 * effort as two separate numbers, the level with the weight that was snapshotted when it was saved, and where it
 * came from (timer or manual). Notes are plain text.
 */
import { useState } from 'react';
import { useDeleteRecord, type EffortLevels, type RecordItem } from '../../api';
import { formatDuration, formatEffort } from '../../lib/format';
import { Badge, Button, Dialog, EmptyState, ErrorNotice } from '../ui';
import { categoryLabel, formatWeight, levelLabel, SOURCE_LABELS } from './labels';
import { RecordDialog, type RecordBlockOption } from './RecordDialog';

export interface RecordListProps {
  records: readonly RecordItem[];
  /** Current level labels (the weight shown is always the record's own snapshot). */
  levels?: EffortLevels | null;
  /** Plan blocks offered when editing a record. */
  blocks?: readonly RecordBlockOption[];
  timezone?: string;
  /** When set, records spanning several local days also show the share that falls on this date. */
  date?: string;
  emptyTitle?: string;
  emptyText?: string;
}

export function recordRange(r: Pick<RecordItem, 'local_start' | 'local_end'>, date?: string): string {
  const start = r.local_start.date === date ? r.local_start.time : `${r.local_start.date} ${r.local_start.time}`;
  const end = r.local_end.date === r.local_start.date ? r.local_end.time : `${r.local_end.date} ${r.local_end.time}`;
  return `${start}–${end}`;
}

export function recordTitle(r: Pick<RecordItem, 'title' | 'block_title' | 'category'>): string {
  return r.title || r.block_title || categoryLabel(r.category);
}

export function RecordList({ records, levels, blocks, timezone, date, emptyTitle, emptyText }: RecordListProps) {
  const [editing, setEditing] = useState<RecordItem | null>(null);
  const [deleting, setDeleting] = useState<RecordItem | null>(null);
  const del = useDeleteRecord();

  async function onDelete() {
    if (!deleting) return;
    try {
      await del.mutateAsync({ id: deleting.id, confirm: true });
      setDeleting(null);
    } catch {
      /* shown in the dialog */
    }
  }

  if (records.length === 0) {
    return (
      <EmptyState
        title={emptyTitle ?? '还没有投入记录'}
        description={emptyText ?? '计时确认后或手动补记后，记录会出现在这里。标记任务完成不会自动生成时长。'}
      />
    );
  }

  return (
    <>
      <ul className="rec-list">
        {records.map((r) => {
          const part = date && r.day_parts.length > 1 ? r.day_parts.find((p) => p.date === date) : undefined;
          const isRest = r.raw_seconds === 0 && r.duration_seconds > 0;
          return (
            <li key={r.id} className="rec-item" data-testid="record-item">
              <div className="rec-item-main">
                <p className="rec-item-time rec-mono">{recordRange(r, date)}</p>
                <p className="rec-item-title">{recordTitle(r)}</p>
                <div className="rec-item-badges">
                  <Badge>{categoryLabel(r.category)}</Badge>
                  <Badge tone={r.source === 'timer' ? 'info' : 'neutral'}>{SOURCE_LABELS[r.source]}</Badge>
                  {r.is_class && <Badge tone="info">课堂</Badge>}
                </div>
              </div>
              <dl className="rec-item-numbers">
                <div>
                  <dt>实际投入</dt>
                  <dd>{isRest ? `0分（${formatDuration(r.duration_seconds)} 休息）` : formatDuration(r.raw_seconds)}</dd>
                </div>
                <div>
                  <dt>加权</dt>
                  <dd>{formatEffort(r.effort_seconds)}</dd>
                </div>
                <div>
                  <dt>等级</dt>
                  <dd>
                    {levelLabel(r.level, levels)} · 保存时权重 {formatWeight(r.weight_snapshot)}
                  </dd>
                </div>
                {part && (
                  <div>
                    <dt>本日计入</dt>
                    <dd>
                      {formatDuration(part.raw_seconds)} · {formatEffort(part.effort_seconds)}
                    </dd>
                  </div>
                )}
              </dl>
              {r.note && <p className="rec-item-note">{r.note}</p>}
              {r.output_link && (
                <p className="rec-item-link">
                  产出：
                  <a href={r.output_link} target="_blank" rel="noopener noreferrer">
                    {r.output_link}
                  </a>
                </p>
              )}
              <div className="rec-actions">
                <Button size="sm" variant="ghost" onClick={() => setEditing(r)} aria-label={`修改记录 ${recordRange(r, date)}`}>
                  修改
                </Button>
                <Button
                  size="sm"
                  variant="ghost"
                  onClick={() => {
                    del.reset();
                    setDeleting(r);
                  }}
                  aria-label={`删除记录 ${recordRange(r, date)}`}
                >
                  删除
                </Button>
              </div>
            </li>
          );
        })}
      </ul>

      <RecordDialog open={editing !== null} record={editing} onClose={() => setEditing(null)} blocks={blocks} timezone={timezone} />

      <Dialog
        open={deleting !== null}
        onClose={() => setDeleting(null)}
        title="删除这条投入记录？"
        description="删除后它不再计入实际投入、effort 和热力图。删除会留下审计信息。"
        size="sm"
        footer={
          <>
            <Button variant="ghost" onClick={() => setDeleting(null)} disabled={del.isPending}>
              保留
            </Button>
            <Button variant="danger" onClick={() => void onDelete()} loading={del.isPending}>
              确定删除
            </Button>
          </>
        }
      >
        {deleting && (
          <p>
            {recordRange(deleting, date)} · {recordTitle(deleting)} · {formatDuration(deleting.raw_seconds)}
          </p>
        )}
        {del.isError && <ErrorNotice error={del.error} title="没有删除" />}
      </Dialog>
    </>
  );
}
