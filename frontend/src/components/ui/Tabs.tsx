import { useEffect, useId, useRef, useState, type KeyboardEvent, type ReactNode } from 'react';
import { cx } from './cx';

export interface TabItem {
  id: string;
  label: string;
  content: ReactNode;
}

export interface TabsProps {
  label: string;
  tabs: readonly TabItem[];
  value?: string;
  defaultValue?: string;
  onChange?: (id: string) => void;
  className?: string;
}

/** Accessible tabs: roving tabindex, Arrow/Home/End keys, only the active panel is rendered. */
export function Tabs({ label, tabs, value, defaultValue, onChange, className }: TabsProps) {
  const uid = useId();
  const [inner, setInner] = useState(defaultValue ?? tabs[0]?.id ?? '');
  const current = value ?? inner;
  const active = tabs.find((t) => t.id === current) ?? tabs[0];
  const listRef = useRef<HTMLDivElement>(null);
  const focusTabId = useRef<string | null>(null);

  useEffect(() => {
    const id = focusTabId.current;
    focusTabId.current = null;
    if (id === null || id !== active?.id) return;
    listRef.current?.querySelector<HTMLElement>(`[data-tab-id="${CSS.escape(id)}"]`)?.focus();
  }, [active?.id]);

  function select(id: string, focus: boolean) {
    if (focus) focusTabId.current = id;
    if (value === undefined) setInner(id);
    onChange?.(id);
  }

  function onKeyDown(e: KeyboardEvent<HTMLDivElement>) {
    const idx = tabs.findIndex((t) => t.id === active?.id);
    let next = -1;
    if (e.key === 'ArrowRight') next = (idx + 1) % tabs.length;
    else if (e.key === 'ArrowLeft') next = (idx - 1 + tabs.length) % tabs.length;
    else if (e.key === 'Home') next = 0;
    else if (e.key === 'End') next = tabs.length - 1;
    if (next < 0) return;
    e.preventDefault();
    const target = tabs[next];
    if (target) select(target.id, true);
  }

  return (
    <div className={cx('tabs', className)}>
      <div ref={listRef} className="tabs-list" role="tablist" aria-label={label} onKeyDown={onKeyDown}>
        {tabs.map((t) => {
          const selected = t.id === active?.id;
          return (
            <button
              key={t.id}
              type="button"
              role="tab"
              id={`${uid}-tab-${t.id}`}
              data-tab-id={t.id}
              aria-selected={selected}
              aria-controls={`${uid}-panel-${t.id}`}
              tabIndex={selected ? 0 : -1}
              className="tabs-tab"
              onClick={() => select(t.id, false)}
            >
              {t.label}
            </button>
          );
        })}
      </div>
      {active && (
        <div
          key={active.id}
          role="tabpanel"
          id={`${uid}-panel-${active.id}`}
          aria-labelledby={`${uid}-tab-${active.id}`}
          className="tabs-panel"
          tabIndex={0}
        >
          {active.content}
        </div>
      )}
    </div>
  );
}
