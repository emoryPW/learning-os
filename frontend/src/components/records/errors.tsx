/**
 * Reading the backend's record/timer errors and explaining them: what went wrong, how to fix it, and for an
 * overlap exactly which saved records are in the way. Text only.
 */
import {
  isApiError,
  type AmbiguousTimeDetails,
  type NonexistentTimeDetails,
  type RecordConflict,
} from '../../api';
import { ErrorNotice } from '../ui';
import { categoryLabel } from './labels';

function isObject(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value);
}

export function errorCode(error: unknown): string | null {
  return isApiError(error) ? error.code : null;
}

export function overlapConflicts(error: unknown): RecordConflict[] {
  if (!isApiError(error) || error.code !== 'record_overlap') return [];
  const list = error.details?.conflicts;
  if (!Array.isArray(list)) return [];
  return list.filter(
    (c): c is RecordConflict => isObject(c) && typeof c.id === 'string' && isObject(c.local_start) && isObject(c.local_end),
  );
}

export function ambiguousTime(error: unknown): AmbiguousTimeDetails | null {
  if (!isApiError(error) || error.code !== 'ambiguous_local_time' || !error.details) return null;
  const d = error.details;
  if (typeof d.date !== 'string' || typeof d.time !== 'string') return null;
  return {
    date: d.date,
    time: d.time,
    timezone: typeof d.timezone === 'string' ? d.timezone : '',
    first_utc: typeof d.first_utc === 'string' ? d.first_utc : '',
    second_utc: typeof d.second_utc === 'string' ? d.second_utc : '',
  };
}

export function nonexistentTime(error: unknown): NonexistentTimeDetails | null {
  if (!isApiError(error) || error.code !== 'nonexistent_local_time' || !error.details) return null;
  const d = error.details;
  if (typeof d.date !== 'string' || typeof d.time !== 'string') return null;
  return { date: d.date, time: d.time, timezone: typeof d.timezone === 'string' ? d.timezone : '' };
}

/** Error codes that concern the time fields of a record form. */
export const TIME_ERROR_CODES = new Set([
  'future_record',
  'record_invalid_range',
  'invalid_range',
  'invalid_date',
  'invalid_timestamp',
  'nonexistent_local_time',
  'ambiguous_local_time',
  'record_overlap',
  'segments_overlap',
]);

function conflictRange(c: RecordConflict): string {
  const start = `${c.local_start.date} ${c.local_start.time}`;
  const end = c.local_end.date === c.local_start.date ? c.local_end.time : `${c.local_end.date} ${c.local_end.time}`;
  return `${start}–${end}`;
}

export interface RecordErrorNoticeProps {
  error: unknown;
  title?: string;
}

/**
 * ErrorNotice plus, for `record_overlap`, the list of conflicting records. Ambiguous local times are answered by
 * the fold chooser in the time fields, so they are not repeated here.
 */
export function RecordErrorNotice({ error, title = '没有保存' }: RecordErrorNoticeProps) {
  if (!error || errorCode(error) === 'ambiguous_local_time') return null;
  const conflicts = overlapConflicts(error);
  return (
    <div className="rec-error">
      <ErrorNotice error={error} title={title} />
      {conflicts.length > 0 && (
        <div className="rec-conflicts">
          <p className="rec-conflicts-title">与这些已有记录重叠（同一时刻只能记一次）：</p>
          <ul>
            {conflicts.map((c) => (
              <li key={c.id} data-testid="record-conflict">
                <span className="rec-mono">{conflictRange(c)}</span>
                <span> · {c.title || categoryLabel(c.category)}</span>
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}
