import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { useState } from 'react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '../../api/client';
import { Badge, Button, Card, Dialog, EmptyState, ErrorNotice, Input, Segmented, Select, Spinner, Tabs, Textarea, ToastProvider, useToast } from '.';

afterEach(() => {
  vi.useRealTimers();
});

describe('Button', () => {
  it('defaults to type=button and fires onClick', async () => {
    const onClick = vi.fn();
    render(<Button onClick={onClick}>保存</Button>);
    const btn = screen.getByRole('button', { name: '保存' });
    expect(btn).toHaveAttribute('type', 'button');
    await userEvent.click(btn);
    expect(onClick).toHaveBeenCalledTimes(1);
  });

  it('is disabled and busy while loading, with an accessible status', () => {
    render(<Button loading>保存</Button>);
    const btn = screen.getByRole('button', { name: /保存/ });
    expect(btn).toBeDisabled();
    expect(btn).toHaveAttribute('aria-busy', 'true');
    expect(screen.getByRole('status')).toHaveTextContent('处理中');
  });
});

describe('Field controls', () => {
  it('Input associates label, hint and error', () => {
    render(<Input label="标题" hint="不超过 200 字" error="标题不能为空" required />);
    const input = screen.getByLabelText(/标题/);
    expect(input).toBeRequired();
    expect(input).toHaveAttribute('aria-invalid', 'true');
    const described = input.getAttribute('aria-describedby') ?? '';
    expect(described.split(' ')).toHaveLength(2);
    expect(document.getElementById(described.split(' ')[0] ?? '')).toHaveTextContent('不超过 200 字');
    expect(document.getElementById(described.split(' ')[1] ?? '')).toHaveTextContent('标题不能为空');
  });

  it('Input without hint/error has no aria-describedby or aria-invalid', () => {
    render(<Input label="备注" />);
    const input = screen.getByLabelText('备注');
    expect(input).not.toHaveAttribute('aria-describedby');
    expect(input).not.toHaveAttribute('aria-invalid');
  });

  it('Select renders options and reports changes', async () => {
    const onChange = vi.fn();
    render(
      <Select
        label="类别"
        defaultValue="coding"
        onChange={(e) => onChange(e.target.value)}
        options={[
          { value: 'coding', label: 'coding 编码' },
          { value: 'review', label: 'review 复盘' },
        ]}
      />,
    );
    await userEvent.selectOptions(screen.getByLabelText('类别'), 'review');
    expect(onChange).toHaveBeenCalledWith('review');
  });

  it('Textarea is labelled and renders user text as text', async () => {
    render(<Textarea label="备注" defaultValue="<b>x</b>" />);
    const ta = screen.getByLabelText('备注') as HTMLTextAreaElement;
    expect(ta.value).toBe('<b>x</b>');
  });
});

describe('Segmented', () => {
  function Harness() {
    const [v, setV] = useState<'weighted' | 'raw'>('weighted');
    return (
      <Segmented
        label="统计口径"
        value={v}
        onChange={setV}
        options={[
          { value: 'weighted', label: '加权 effort' },
          { value: 'raw', label: '原始投入' },
        ]}
      />
    );
  }

  it('is a labelled radiogroup with one selected option', () => {
    render(<Harness />);
    const group = screen.getByRole('radiogroup', { name: '统计口径' });
    expect(within(group).getAllByRole('radio')).toHaveLength(2);
    expect(screen.getByRole('radio', { name: '加权 effort' })).toBeChecked();
  });

  it('changes by click and by arrow keys', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('radio', { name: '原始投入' }));
    expect(screen.getByRole('radio', { name: '原始投入' })).toBeChecked();
    screen.getByRole('radio', { name: '原始投入' }).focus();
    await user.keyboard('{ArrowLeft}');
    expect(screen.getByRole('radio', { name: '加权 effort' })).toBeChecked();
  });
});

describe('Badge, Card, EmptyState, Spinner', () => {
  it('render plain text without interpreting HTML', () => {
    render(
      <>
        <Badge>{'<img src=x onerror=alert(1)>'}</Badge>
        <Card title="今日">内容</Card>
        <EmptyState title="还没有记录" description="开始一次计时" action={<button type="button">开始</button>} />
        <Spinner label="正在加载今日" />
      </>,
    );
    expect(document.querySelector('img')).toBeNull();
    expect(screen.getByText('<img src=x onerror=alert(1)>')).toBeInTheDocument();
    expect(screen.getByRole('region', { name: '今日' })).toHaveTextContent('内容');
    expect(screen.getByText('还没有记录')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '开始' })).toBeInTheDocument();
    expect(screen.getByRole('status')).toHaveTextContent('正在加载今日');
  });
});

describe('ErrorNotice', () => {
  it('shows message, hint and code of an ApiError as text', async () => {
    const onRetry = vi.fn();
    const err = new ApiError({
      status: 409,
      code: 'stale_plan_version',
      message: '计划版本已过期 <script>alert(1)</script>',
      hint: '请重新导出上下文。',
    });
    render(<ErrorNotice error={err} onRetry={onRetry} />);
    const alert = screen.getByRole('alert');
    expect(alert).toHaveTextContent('计划版本已过期 <script>alert(1)</script>');
    expect(alert.querySelector('script')).toBeNull();
    expect(alert).toHaveTextContent('请重新导出上下文。');
    expect(alert).toHaveTextContent('stale_plan_version');
    await userEvent.click(screen.getByRole('button', { name: '重试' }));
    expect(onRetry).toHaveBeenCalled();
  });

  it('handles plain Errors and unknown values', () => {
    const { rerender } = render(<ErrorNotice error={new Error('坏了')} />);
    expect(screen.getByRole('alert')).toHaveTextContent('坏了');
    rerender(<ErrorNotice error={'boom'} />);
    expect(screen.getByRole('alert')).toHaveTextContent('发生了未知错误。');
  });
});

describe('Dialog', () => {
  function Harness({ closeOnBackdrop = false }: { closeOnBackdrop?: boolean }) {
    const [open, setOpen] = useState(false);
    return (
      <div id="root">
        <button type="button" onClick={() => setOpen(true)}>
          打开
        </button>
        <Dialog
          open={open}
          onClose={() => setOpen(false)}
          title="补记投入"
          description="填写开始和结束时间"
          closeOnBackdrop={closeOnBackdrop}
          footer={<button type="button">保存</button>}
        >
          <label>
            开始
            <input />
          </label>
        </Dialog>
      </div>
    );
  }

  it('is a named modal dialog that moves focus inside and marks the app inert', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    expect(screen.queryByRole('dialog')).toBeNull();
    await user.click(screen.getByRole('button', { name: '打开' }));
    const dialog = screen.getByRole('dialog', { name: '补记投入' });
    expect(dialog).toHaveAttribute('aria-modal', 'true');
    expect(dialog).toHaveAccessibleDescription('填写开始和结束时间');
    expect(screen.getByLabelText('开始')).toHaveFocus();
    expect(document.getElementById('root')).toHaveAttribute('inert');
  });

  it('closes on Escape, restores focus to the opener and removes inert', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    const opener = screen.getByRole('button', { name: '打开' });
    await user.click(opener);
    await user.keyboard('{Escape}');
    expect(screen.queryByRole('dialog')).toBeNull();
    expect(opener).toHaveFocus();
    expect(document.getElementById('root')).not.toHaveAttribute('inert');
    expect(document.body.style.overflow).toBe('');
  });

  it('traps Tab in both directions', async () => {
    const user = userEvent.setup();
    render(<Harness />);
    await user.click(screen.getByRole('button', { name: '打开' }));
    const input = screen.getByLabelText('开始');
    const close = screen.getByRole('button', { name: '关闭对话框' });
    const save = screen.getByRole('button', { name: '保存' });
    expect(input).toHaveFocus();
    await user.tab();
    expect(save).toHaveFocus();
    await user.tab();
    expect(close).toHaveFocus();
    await user.tab();
    expect(input).toHaveFocus();
    await user.tab({ shift: true });
    expect(close).toHaveFocus();
  });

  it('closes via the close button; backdrop click only when enabled', async () => {
    const user = userEvent.setup();
    const { unmount } = render(<Harness />);
    await user.click(screen.getByRole('button', { name: '打开' }));
    const backdrop = document.querySelector('.dialog-backdrop') as HTMLElement;
    await user.pointer({ keys: '[MouseLeft]', target: backdrop });
    expect(screen.getByRole('dialog')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '关闭对话框' }));
    expect(screen.queryByRole('dialog')).toBeNull();
    unmount();

    render(<Harness closeOnBackdrop />);
    await user.click(screen.getByRole('button', { name: '打开' }));
    await user.pointer({ keys: '[MouseLeft]', target: document.querySelector('.dialog-backdrop') as HTMLElement });
    expect(screen.queryByRole('dialog')).toBeNull();
  });

  it('only the topmost of two stacked dialogs handles Escape', async () => {
    const user = userEvent.setup();
    function Stack() {
      const [a, setA] = useState(true);
      const [b, setB] = useState(true);
      return (
        <>
          <Dialog open={a} onClose={() => setA(false)} title="外层">
            <input aria-label="外层输入" />
          </Dialog>
          <Dialog open={b} onClose={() => setB(false)} title="内层">
            <input aria-label="内层输入" />
          </Dialog>
        </>
      );
    }
    render(<Stack />);
    expect(screen.getAllByRole('dialog')).toHaveLength(2);
    await user.keyboard('{Escape}');
    expect(screen.getAllByRole('dialog')).toHaveLength(1);
    expect(screen.getByRole('dialog', { name: '外层' })).toBeInTheDocument();
  });
});

describe('Tabs', () => {
  const tabs = [
    { id: 'export', label: '导出', content: <p>导出面板</p> },
    { id: 'import', label: '导入', content: <p>导入面板</p> },
    { id: 'history', label: '历史', content: <p>历史面板</p> },
  ];

  it('shows the first panel and switches by click', async () => {
    const user = userEvent.setup();
    render(<Tabs label="AI 协作" tabs={tabs} />);
    expect(screen.getByRole('tablist', { name: 'AI 协作' })).toBeInTheDocument();
    expect(screen.getByRole('tab', { name: '导出' })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('tabpanel')).toHaveTextContent('导出面板');
    await user.click(screen.getByRole('tab', { name: '导入' }));
    expect(screen.getByRole('tabpanel')).toHaveTextContent('导入面板');
    expect(screen.queryByText('导出面板')).toBeNull();
  });

  it('supports roving tabindex with arrows, Home and End', async () => {
    const user = userEvent.setup();
    render(<Tabs label="AI 协作" tabs={tabs} />);
    const first = screen.getByRole('tab', { name: '导出' });
    expect(first).toHaveAttribute('tabindex', '0');
    expect(screen.getByRole('tab', { name: '导入' })).toHaveAttribute('tabindex', '-1');
    first.focus();
    await user.keyboard('{ArrowRight}');
    expect(await screen.findByRole('tab', { name: '导入', selected: true })).toHaveFocus();
    await user.keyboard('{End}');
    expect(await screen.findByRole('tab', { name: '历史', selected: true })).toHaveFocus();
    await user.keyboard('{ArrowRight}');
    expect(await screen.findByRole('tab', { name: '导出', selected: true })).toHaveFocus();
    await user.keyboard('{ArrowLeft}');
    expect(await screen.findByRole('tab', { name: '历史', selected: true })).toHaveFocus();
    await user.keyboard('{Home}');
    expect(await screen.findByRole('tab', { name: '导出', selected: true })).toHaveFocus();
  });

  it('can be controlled', async () => {
    const user = userEvent.setup();
    const onChange = vi.fn();
    render(<Tabs label="x" tabs={tabs} value="import" onChange={onChange} />);
    expect(screen.getByRole('tabpanel')).toHaveTextContent('导入面板');
    await user.click(screen.getByRole('tab', { name: '历史' }));
    expect(onChange).toHaveBeenCalledWith('history');
    expect(screen.getByRole('tabpanel')).toHaveTextContent('导入面板');
  });
});

describe('Toast', () => {
  function Trigger({ tone }: { tone?: 'neutral' | 'success' | 'danger' }) {
    const toast = useToast();
    return (
      <button type="button" onClick={() => toast.show('已保存', tone ? { tone } : {})}>
        提示
      </button>
    );
  }

  it('announces politely in a persistent live region and auto-dismisses', () => {
    vi.useFakeTimers();
    render(
      <ToastProvider>
        <Trigger />
      </ToastProvider>,
    );
    const region = screen.getByRole('status', { name: '通知' });
    expect(region).toHaveAttribute('aria-live', 'polite');
    act(() => screen.getByRole('button', { name: '提示' }).click());
    expect(region).toHaveTextContent('已保存');
    act(() => {
      vi.advanceTimersByTime(3999);
    });
    expect(region).toHaveTextContent('已保存');
    act(() => {
      vi.advanceTimersByTime(2);
    });
    expect(region).not.toHaveTextContent('已保存');
  });

  it('keeps error toasts longer and can be dismissed manually', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime });
    render(
      <ToastProvider>
        <Trigger tone="danger" />
      </ToastProvider>,
    );
    await user.click(screen.getByRole('button', { name: '提示' }));
    act(() => {
      vi.advanceTimersByTime(5000);
    });
    expect(screen.getByText('已保存')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: '关闭通知' }));
    expect(screen.queryByText('已保存')).toBeNull();
  });

  it('useToast outside a provider explains the misuse', () => {
    const spy = vi.spyOn(console, 'error').mockImplementation(() => {});
    expect(() => render(<Trigger />)).toThrow('ToastProvider');
    spy.mockRestore();
  });
});
