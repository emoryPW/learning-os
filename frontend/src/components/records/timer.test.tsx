import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { createQueryClient, LONG_TIMER_SECONDS, type TimerOut } from '../../api';
import { resetClientState } from '../../api/client';
import { resetServerClock } from '../../api/serverClock';
import { json, stubApi } from '../../test/session';
import { TimerConfirmDialog } from './TimerConfirmDialog';
import { TimerPanel } from './TimerPanel';

const NOW = new Date('2026-09-29T20:00:00Z');
const HOUR = 3600_000;
const iso = (ms: number) => new Date(ms).toISOString();
const ago = (ms: number) => iso(NOW.getTime() - ms);

function running(runningMs: number, extra: Partial<TimerOut> = {}, lastSeenAgoMs = 30_000): TimerOut {
  return {
    id: 't_run', status: 'running', block_id: null, block_title: null, title: '临时工作', category: 'coding',
    started_utc: ago(runningMs), open_since_utc: ago(runningMs), last_seen_utc: ago(lastSeenAgoMs), stopped_utc: null,
    record_id: null, stale: false, uncertain: null, elapsed_seconds: runningMs / 1000,
    segments: [{ start_utc: ago(runningMs), end_utc: null, seconds: 0 }],
    ...extra,
  };
}

function pending(spanMs: number, extra: Partial<TimerOut> = {}): TimerOut {
  return {
    id: 't_pend', status: 'pending', block_id: null, block_title: null, title: '临时工作', category: 'coding',
    started_utc: ago(spanMs), open_since_utc: null, last_seen_utc: ago(60_000), stopped_utc: ago(60_000), record_id: null,
    stale: false, uncertain: null, elapsed_seconds: spanMs / 1000,
    segments: [{ start_utc: ago(spanMs), end_utc: ago(60_000), seconds: spanMs / 1000 }],
    ...extra,
  };
}

const state = (active: TimerOut | null, list: TimerOut[] = []) => ({
  active, pending: list, server_now: NOW.toISOString(), stale_minutes: 20,
});

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['Date'] });
  vi.setSystemTime(NOW);
  resetClientState();
  resetServerClock();
});
afterEach(() => {
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

function renderPanel(timerState: ReturnType<typeof state>) {
  stubApi({ 'GET /api/v1/timer': () => json(200, timerState), 'GET /api/v1/settings': () => json(200, {}) });
  return render(
    <QueryClientProvider client={createQueryClient()}>
      <TimerPanel timezone="America/Chicago" />
    </QueryClientProvider>,
  );
}

describe('TimerPanel long-run review', () => {
  it('a timer that keeps its heartbeats but ran 9 h shows the review notice, and pause/stop stay available', async () => {
    renderPanel(state(running(9 * HOUR)));
    const notice = await screen.findByTestId('long-notice');
    expect(within(notice).getByText('长时间未停止或电脑休眠，请检查记录')).toBeInTheDocument();
    expect(notice).toHaveTextContent('已计入 9小时');
    expect(notice).toHaveTextContent('超过 8 小时');
    expect(screen.queryByTestId('stale-notice')).not.toBeInTheDocument();
    expect(screen.getByRole('timer')).toHaveTextContent('9:00:00');
    expect(screen.getByText('需要核对')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: '暂停' })).toBeEnabled();
    expect(screen.getByRole('button', { name: '停止并核对' })).toBeEnabled();
  });

  it('a 2 h timer shows no review notice', async () => {
    renderPanel(state(running(2 * HOUR)));
    expect(await screen.findByText('计时中')).toBeInTheDocument();
    expect(screen.queryByTestId('long-notice')).not.toBeInTheDocument();
    expect(screen.queryByTestId('stale-notice')).not.toBeInTheDocument();
  });

  it('a silent timer still shows only the stale notice', async () => {
    renderPanel(state(running(12 * HOUR, { stale: true, uncertain: { start_utc: ago(11 * HOUR), end_utc: ago(0), seconds: 11 * 3600 } }, 11 * HOUR)));
    expect(await screen.findByTestId('stale-notice')).toBeInTheDocument();
    expect(screen.queryByTestId('long-notice')).not.toBeInTheDocument();
  });

  it('flags a long pending draft in the list', async () => {
    renderPanel(state(null, [pending(9 * HOUR)]));
    expect(await screen.findByTestId('pending-timers')).toHaveTextContent('时间较长，请核对');
  });
});

describe('TimerConfirmDialog long-run review', () => {
  function renderDialog(timer: TimerOut, onConfirmed = vi.fn()) {
    const api = stubApi({
      'GET /api/v1/settings': () => json(200, {}),
      [`POST /api/v1/timer/${timer.id}/confirm`]: () => json(200, { ...state(null), record: { id: 'r_new' } }),
    });
    document.cookie = 'lo_csrf=csrf-test';
    render(
      <QueryClientProvider client={createQueryClient()}>
        <TimerConfirmDialog open timer={timer} onClose={() => undefined} timezone="America/Chicago" onConfirmed={onConfirmed} />
      </QueryClientProvider>,
    );
    return api;
  }

  it('asks to check a 9 h draft, and confirming is not blocked or altered', async () => {
    const onConfirmed = vi.fn();
    const api = renderDialog(pending(9 * HOUR), onConfirmed);
    const dialog = await screen.findByRole('dialog', { name: '核对并确认这段计时' });
    const notice = within(dialog).getByTestId('long-notice');
    expect(notice).toHaveTextContent('长时间未停止或电脑休眠，请检查记录');
    expect(notice).toHaveTextContent(`超过 ${LONG_TIMER_SECONDS / 3600} 小时`);
    expect(within(dialog).getByTestId('timer-summary')).toHaveTextContent('计时 9小时');

    const confirm = within(dialog).getByRole('button', { name: '确认记录' });
    expect(confirm).toBeEnabled();
    await userEvent.selectOptions(within(dialog).getByLabelText('类别', { exact: false }), 'coding');
    await userEvent.click(confirm);
    await vi.waitFor(() => expect(onConfirmed).toHaveBeenCalledTimes(1));
    const post = api.spy.mock.calls.find(([url]) => String(url).endsWith('/confirm'));
    const body = JSON.parse(String((post?.[1] as RequestInit).body)) as Record<string, unknown>;
    expect(body).toMatchObject({ category: 'coding' });
    expect(body).not.toHaveProperty('segments');
    expect(body).not.toHaveProperty('start_time');
  });

  it('shows nothing extra for a 2 h draft', async () => {
    renderDialog(pending(2 * HOUR));
    await screen.findByRole('dialog', { name: '核对并确认这段计时' });
    expect(screen.queryByTestId('long-notice')).not.toBeInTheDocument();
    expect(screen.queryByTestId('uncertain-notice')).not.toBeInTheDocument();
  });

  it('keeps the uncertain-gap notice as the only notice when the draft has one', async () => {
    const uncertain = { start_utc: ago(6 * HOUR), end_utc: ago(60_000), seconds: 6 * 3600 };
    renderDialog(pending(9 * HOUR, { uncertain, segments: [{ start_utc: ago(9 * HOUR), end_utc: ago(6 * HOUR), seconds: 9 * 3600 }] }));
    await screen.findByRole('dialog', { name: '核对并确认这段计时' });
    expect(screen.getByTestId('uncertain-notice')).toBeInTheDocument();
    expect(screen.queryByTestId('long-notice')).not.toBeInTheDocument();
  });
});
