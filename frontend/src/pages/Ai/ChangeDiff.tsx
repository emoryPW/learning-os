/** Field-level before/after view of one plan change (proposal previews and plan version history). */
import { categoryLabel } from '../../components/records/labels';
import { changeOpLabel, changedKeys, fieldLabel, formatFieldValue, isPlainObject } from './format';

export interface DiffChange {
  entity: string;
  entity_id: string;
  op?: string | null;
  date?: string | null;
  before?: Record<string, unknown> | null;
  after?: Record<string, unknown> | null;
}

function text(field: string, value: unknown): string {
  return formatFieldValue(field, value, categoryLabel);
}

function str(value: unknown): string | null {
  return typeof value === 'string' && value ? value : null;
}

/** `2026-10-02 09:00–10:30「标题」（机动容量）` from whichever snapshot exists. */
function blockHeading(change: DiffChange): string {
  const snap = change.after ?? change.before ?? {};
  const date = str(snap.date) ?? change.date ?? '';
  const start = str(snap.start_time);
  const end = str(snap.end_time);
  const title = str(change.before?.title) ?? str(snap.title);
  const flex = snap.kind === 'flex' || change.before?.kind === 'flex';
  const time = start && end ? ` ${start}–${end}` : '';
  return `${date}${time}${title ? `「${title}」` : ''}${flex ? '（机动容量）' : ''}`.trim();
}

const CREATE_FIELDS = ['date', 'start_time', 'end_time', 'kind', 'title', 'category', 'depth', 'definition_of_done'];

function FieldTable({ rows, caption }: { rows: { key: string; before: unknown; after: unknown }[]; caption: string }) {
  if (rows.length === 0) return <p className="ai-muted">没有字段变化。</p>;
  return (
    <div className="ai-table-wrap">
      <table className="ai-table ai-diff-table">
        <caption className="visually-hidden">{caption}</caption>
        <thead>
          <tr>
            <th scope="col">字段</th>
            <th scope="col">修改前</th>
            <th scope="col">修改后</th>
          </tr>
        </thead>
        <tbody>
          {rows.map((r) => (
            <tr key={r.key}>
              <th scope="row">{fieldLabel(r.key)}</th>
              <td className="ai-diff-before">{text(r.key, r.before)}</td>
              <td className="ai-diff-after">{text(r.key, r.after)}</td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export function ChangeDiff({ change }: { change: DiffChange }) {
  const before = isPlainObject(change.before) ? change.before : null;
  const after = isPlainObject(change.after) ? change.after : null;
  const op = change.op ?? (before && after ? 'update' : after ? 'create' : 'delete');

  if (change.entity === 'template_set') {
    const snap = after ?? before ?? {};
    const keys = ['effective_from', 'based_on', 'slot_changes', 'budget', 'flex_adjusted'].filter((k) => k in snap);
    return (
      <div className="ai-change">
        <p className="ai-change-head">
          {changeOpLabel(op)}每周模板版本 <code>{change.entity_id}</code>
        </p>
        <dl className="ai-dl">
          {keys.map((k) => (
            <div key={k}>
              <dt>{fieldLabel(k)}</dt>
              <dd>{text(k, snap[k])}</dd>
            </div>
          ))}
        </dl>
      </div>
    );
  }

  if (change.entity === 'block') {
    const heading = blockHeading(change);
    if (op === 'create' && after) {
      const rows = CREATE_FIELDS.filter((k) => after[k] !== undefined && after[k] !== null && after[k] !== '');
      return (
        <div className="ai-change">
          <p className="ai-change-head">新增计划块 {heading}</p>
          <dl className="ai-dl">
            {rows.map((k) => (
              <div key={k}>
                <dt>{fieldLabel(k)}</dt>
                <dd>{text(k, after[k])}</dd>
              </div>
            ))}
          </dl>
        </div>
      );
    }
    const rows = changedKeys(before, after).map((key) => ({ key, before: before?.[key], after: after?.[key] }));
    return (
      <div className="ai-change">
        <p className="ai-change-head">
          {changeOpLabel(op)}计划块 {heading}
        </p>
        <FieldTable rows={rows} caption={`${heading} 的字段变化`} />
      </div>
    );
  }

  // Settings or anything new: show the changed keys generically.
  const rows = changedKeys(before, after).map((key) => ({ key, before: before?.[key], after: after?.[key] }));
  return (
    <div className="ai-change">
      <p className="ai-change-head">
        {changeOpLabel(op)} <code>{change.entity}</code> <code>{change.entity_id}</code>
      </p>
      <FieldTable rows={rows} caption={`${change.entity_id} 的字段变化`} />
    </div>
  );
}
