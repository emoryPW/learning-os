import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetClientState } from '../../api/client';
import { qk } from '../../api/hooks';
import { json, LOGGED_IN, LOGGED_OUT, stubApi } from '../../test/session';
import { SettingsSection } from './SettingsSection';

function renderSection() {
  const client = new QueryClient({ defaultOptions: { queries: { retry: false }, mutations: { retry: false } } });
  client.setQueryData(qk.session(), LOGGED_IN);
  render(
    <QueryClientProvider client={client}>
      <MemoryRouter>
        <SettingsSection />
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return client;
}

// The settings form is not what these tests are about: its request never answers, the login card renders anyway.
const neverAnswers = () => new Promise<Response>(() => undefined);

beforeEach(() => {
  resetClientState();
  document.cookie = 'lo_csrf=out.tok; path=/';
});

afterEach(() => {
  document.cookie = 'lo_csrf=; path=/; max-age=0';
  vi.unstubAllGlobals();
});

describe('本机登录 card', () => {
  it('says that 退出登录 signs out every browser, and how to get back in', () => {
    stubApi({ 'GET /api/v1/settings': neverAnswers });
    renderSection();
    const note = screen.getByText('所有浏览器').closest('p') as HTMLElement;
    expect(note).toHaveTextContent('「退出登录」会让所有浏览器一起退出');
    expect(note).toHaveTextContent('包括其他浏览器和已经被复制走的登录会话');
    expect(note).toHaveTextContent('make open');
    const button = screen.getByRole('button', { name: '退出登录' });
    expect(button).toHaveAccessibleDescription(/所有浏览器/);
  });

  it('no longer claims that only this browser is logged out', () => {
    stubApi({ 'GET /api/v1/settings': neverAnswers });
    renderSection();
    expect(document.body.textContent).not.toContain('只退出这个浏览器');
    expect(document.body.textContent).not.toContain('其他浏览器保持登录');
  });

  it('posts the logout with the CSRF token and turns the cached session into a logged-out one', async () => {
    const { spy } = stubApi({
      'GET /api/v1/settings': neverAnswers,
      'POST /api/v1/session/logout': () => json(200, LOGGED_OUT),
    });
    const client = renderSection();
    await userEvent.setup().click(screen.getByRole('button', { name: '退出登录' }));
    await waitFor(() => expect(client.getQueryData(qk.session())).toEqual(LOGGED_OUT));
    const call = spy.mock.calls.find(([url]) => url === '/api/v1/session/logout');
    expect(call?.[1]?.method).toBe('POST');
    expect((call?.[1]?.headers as Record<string, string>)['X-CSRF-Token']).toBe('out.tok');
  });
});
