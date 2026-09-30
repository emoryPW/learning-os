import { useEffect, useId, useRef, useState, type KeyboardEvent } from 'react';
import type { EffortDay } from '../../api';
import { HEAT_LEVELS, LEVEL_LABELS, type HeatGrid } from '../../lib/heatmap';
import { cellAt, describeCell, findPos, METRIC_LABELS, moveInGrid, type GridPos, type HeatMetric } from './heatmapModel';

const WEEKDAYS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'] as const;
const WEEKDAY_SHORT = ['一', '二', '三', '四', '五', '六', '日'] as const;

export interface HeatmapProps {
  grid: HeatGrid;
  /** Summary days by date; used for the raw/effort numbers in each cell's label. */
  days: ReadonlyMap<string, EffortDay>;
  metric: HeatMetric;
  selected: string | null;
  onSelect: (date: string) => void;
  /** True while the grid shows the previous range's data during a refetch. */
  busy?: boolean;
}

/** Month axis labels; a label closer than 3 columns to the next one is dropped so text never overlaps. */
function monthAxis(grid: HeatGrid): (string | null)[] {
  const labels = grid.columns.map((c) => (c.monthLabel == null ? null : `${c.monthLabel}月`));
  return labels.map((label, i) => {
    if (!label) return null;
    const soon = labels.slice(i + 1, i + 3).some(Boolean);
    return soon ? null : label;
  });
}

/**
 * GitHub-style day grid: 7 rows (Monday first) x N week columns, fixed levels, roving tabindex.
 * Arrows move focus, Enter/Space/click select. Every state is in the cell's accessible name and tooltip.
 */
export function Heatmap({ grid, days, metric, selected, onSelect, busy = false }: HeatmapProps) {
  const legendId = useId();
  const scrollRef = useRef<HTMLDivElement>(null);
  const cellRefs = useRef(new Map<string, HTMLButtonElement>());
  const [focusDate, setFocusDate] = useState<string | null>(null);

  const tabStop =
    [focusDate, selected, grid.today].find((d): d is string => d != null && findPos(grid, d) != null) ??
    grid.columns.flatMap((c) => c.cells).find((c) => c != null)?.date ??
    null;

  // Newest week is on the right: keep it in view when the range changes (the year view scrolls on phones).
  useEffect(() => {
    const el = scrollRef.current;
    if (el) el.scrollLeft = el.scrollWidth;
  }, [grid.start, grid.end]);

  function moveFocus(pos: GridPos) {
    const cell = cellAt(grid, pos);
    if (!cell) return;
    setFocusDate(cell.date);
    cellRefs.current.get(cell.date)?.focus();
  }

  function onKeyDown(event: KeyboardEvent<HTMLButtonElement>, pos: GridPos, date: string) {
    if (event.key === 'Enter' || event.key === ' ') {
      event.preventDefault();
      setFocusDate(date);
      onSelect(date);
      return;
    }
    const target = moveInGrid(grid, pos, event.key, { ctrl: event.ctrlKey || event.metaKey });
    if (target) {
      event.preventDefault();
      moveFocus(target);
    }
  }

  const axis = monthAxis(grid);
  const weeks = grid.columns.length;

  return (
    <div className="effort-heat" aria-busy={busy || undefined} data-busy={busy || undefined}>
      <div className="effort-heat-scroll" ref={scrollRef}>
        <div className="effort-heat-inner" style={{ ['--weeks' as string]: weeks }}>
          <div className="effort-heat-months" aria-hidden="true">
            <span />
            {grid.columns.map((col, i) => (
              <span key={col.weekStart} className="effort-heat-month">
                {axis[i] ?? ''}
              </span>
            ))}
          </div>
          <div
            role="grid"
            className="effort-heat-grid"
            aria-label={`Effort 热力图（${METRIC_LABELS[metric]}），${grid.start} 至 ${grid.end}`}
            aria-describedby={legendId}
            aria-rowcount={7}
            aria-colcount={weeks}
          >
            {WEEKDAYS.map((weekday, row) => (
              <div role="row" key={weekday} className="effort-heat-row">
                <span className="effort-heat-rowhead" aria-hidden="true">
                  {WEEKDAY_SHORT[row]}
                </span>
                {grid.columns.map((col, colIndex) => {
                  const cell = col.cells[row];
                  if (!cell) return <span key={col.weekStart} className="effort-heat-pad" aria-hidden="true" />;
                  const label = describeCell(cell, days.get(cell.date));
                  return (
                    <button
                      key={cell.date}
                      ref={(el) => {
                        if (el) cellRefs.current.set(cell.date, el);
                        else cellRefs.current.delete(cell.date);
                      }}
                      type="button"
                      role="gridcell"
                      className="heat-cell effort-heat-cell"
                      data-date={cell.date}
                      data-state={cell.state}
                      data-level={cell.level}
                      data-daytype={cell.dayType ?? undefined}
                      data-today={cell.isToday || undefined}
                      aria-selected={cell.date === selected}
                      aria-label={label}
                      title={label}
                      tabIndex={cell.date === tabStop ? 0 : -1}
                      onClick={() => {
                        setFocusDate(cell.date);
                        onSelect(cell.date);
                      }}
                      onFocus={() => setFocusDate(cell.date)}
                      onKeyDown={(e) => onKeyDown(e, { col: colIndex, row }, cell.date)}
                    />
                  );
                })}
              </div>
            ))}
          </div>
        </div>
      </div>
      <HeatLegend id={legendId} metric={metric} />
    </div>
  );
}

export function HeatLegend({ id, metric }: { id?: string; metric: HeatMetric }) {
  return (
    <div className="effort-legend" id={id}>
      <p className="effort-legend-title">
        色阶按{METRIC_LABELS[metric]}，分级固定，不随最大值缩放；方格颜色只来自实际记录。
      </p>
      <ul className="effort-legend-list" aria-label="色阶">
        {HEAT_LEVELS.map((level) => (
          <li key={level}>
            <span className="heat-cell" data-level={level} aria-hidden="true" />
            {level === 0 ? '0 分钟 / 无记录' : LEVEL_LABELS[level]}
          </li>
        ))}
      </ul>
      <ul className="effort-legend-list" aria-label="日期状态">
        <li>
          <span className="heat-cell" data-state="empty" data-daytype="class" aria-hidden="true" />
          上课日，无记录
        </li>
        <li>
          <span className="heat-cell" data-state="rest" aria-hidden="true" />
          休息日（不算缺勤）
        </li>
        <li>
          <span className="heat-cell" data-state="future" aria-hidden="true" />
          未来日期
        </li>
        <li>
          <span className="heat-cell" data-today="true" aria-hidden="true" />
          今天
        </li>
      </ul>
    </div>
  );
}
