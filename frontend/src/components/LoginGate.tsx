import { useEffect, useRef, useState, type FormEvent } from 'react';
import { isApiError, useLogin } from '../api';
import { dropLoginFragment, readLoginFragment } from '../lib/loginFragment';
import { usePageTitle } from '../lib/usePageTitle';
import { ThemeToggle } from './ThemeToggle';
import { Badge } from './ui/Badge';
import { Button } from './ui/Button';
import { ErrorNotice } from './ui/ErrorNotice';
import { Input } from './ui/Field';
import './LoginGate.css';

/** Seconds left of a `429 login_throttled` lock, counting down once per tick; 0 when nothing is locked. */
function useLockCountdown(): [number, (seconds: number) => void] {
  const [until, setUntil] = useState<number | null>(null);
  const [now, setNow] = useState(() => Date.now());
  useEffect(() => {
    if (until === null) return;
    const timer = window.setInterval(() => {
      const t = Date.now();
      setNow(t);
      if (t >= until) setUntil(null);
    }, 250);
    return () => window.clearInterval(timer);
  }, [until]);
  const remaining = until === null ? 0 : Math.max(0, Math.ceil((until - now) / 1000));
  return [
    remaining,
    (seconds) => {
      const t = Date.now();
      setNow(t);
      setUntil(t + seconds * 1000);
    },
  ];
}

function retryAfterSeconds(error: unknown): number | null {
  if (!isApiError(error) || error.code !== 'login_throttled') return null;
  const seconds = Number(error.details?.retry_after_seconds);
  return Number.isFinite(seconds) && seconds > 0 ? Math.ceil(seconds) : null;
}

/** A login link that can no longer be used: past its 90 seconds, or already used once. The server says which. */
function isSpentTicket(error: unknown): boolean {
  return isApiError(error) && (error.code === 'login_ticket_expired' || error.code === 'login_ticket_used');
}

/**
 * The screen shown to a browser that has no login session. The credential is typed or arrives in the address
 * fragment (a single-use ticket from `make open`, or the permanent login key); it is held in memory only until the
 * request is sent: never stored, logged, put in a URL or rendered back.
 */
export function LoginGate({ demo }: { demo: boolean }) {
  usePageTitle('登录');
  const login = useLogin();
  const [key, setKey] = useState('');
  const [empty, setEmpty] = useState(false);
  const [fromLink, setFromLink] = useState(false);
  const [locked, lockFor] = useLockCountdown();
  const inputRef = useRef<HTMLInputElement>(null);
  const started = useRef(false);
  const pending = login.isPending;

  function submit(raw: string) {
    const value = raw.trim();
    if (pending) return;
    if (!value) {
      setEmpty(true);
      inputRef.current?.focus();
      return;
    }
    setEmpty(false);
    login.mutate(value, {
      onError: (error) => {
        setKey('');
        const wait = retryAfterSeconds(error);
        if (wait !== null) lockFor(wait);
      },
    });
  }

  // The mount effect and the hashchange listener outlive the render they were made in: they call the latest submit().
  const submitRef = useRef(submit);
  useEffect(() => {
    submitRef.current = submit;
  });

  /** Uses (and removes from the address bar) a `#login=` credential, if there is one. */
  function consumeLink(): boolean {
    const linked = readLoginFragment();
    dropLoginFragment();
    if (!linked) return false;
    setFromLink(true);
    submitRef.current(linked);
    return true;
  }

  useEffect(() => {
    if (started.current) return; // StrictMode runs effects twice; the link must be consumed exactly once
    started.current = true;
    if (!consumeLink()) inputRef.current?.focus();
  }, []);

  useEffect(() => {
    // A link pasted into the address bar of this very tab only changes the fragment: no reload, no fresh mount.
    const onHashChange = () => {
      consumeLink();
    };
    window.addEventListener('hashchange', onHashChange);
    return () => window.removeEventListener('hashchange', onHashChange);
  }, []);

  useEffect(() => {
    if (login.isError) inputRef.current?.focus();
  }, [login.isError]);

  // The lock only refuses WRONG credentials, so the form stays usable while it counts down. When it is over, the
  // "too many attempts" notice is stale; a different error that arrived meanwhile (say, a used ticket) stays.
  const wasLocked = useRef(false);
  const { reset, error } = login;
  useEffect(() => {
    if (locked > 0) wasLocked.current = true;
    else if (wasLocked.current) {
      wasLocked.current = false;
      if (isApiError(error) && error.code === 'login_throttled') reset();
    }
  }, [locked, error, reset]);

  function onSubmit(event: FormEvent) {
    event.preventDefault();
    submit(key);
  }

  return (
    <div className="login-shell">
      <header className="login-bar">
        <div className="brand">
          <span className="brand-mark" aria-hidden="true" />
          <span className="brand-name">Learning OS</span>
        </div>
        <ThemeToggle />
      </header>
      <main className="login-main">
        <section className="card login-card" aria-labelledby="login-title">
          {demo && (
            <div className="login-demo">
              <Badge tone="info">演示模式</Badge>
              <span>这是与真实数据隔离的演示实例。</span>
            </div>
          )}
          <h1 id="login-title" className="login-title">
            需要登录
          </h1>
          <p>本机其他程序也能访问这个端口，所以浏览器需要用本机登录密钥登录一次。</p>
          <p>
            在终端运行 <code>make open</code> 会打开已登录的页面。这个链接只能用一次、约 90 秒内有效；用过或过期之后，再运行一次 make
            open 得到新链接。也可以把数据目录里 <code>login_key</code> 文件的内容粘贴到下面。
          </p>
          <p className="login-note">「退出登录」会让所有浏览器一起退出，所以其他浏览器也要重新登录。</p>
          {pending && fromLink && <p role="status">正在使用地址里的登录链接登录……</p>}
          {/* The field has no name on purpose: even a native submit could never put the key into the URL. */}
          <form className="login-form" onSubmit={onSubmit} noValidate>
            <Input
              ref={inputRef}
              label="登录密钥"
              type="password"
              autoComplete="off"
              autoCapitalize="off"
              autoCorrect="off"
              spellCheck={false}
              value={key}
              readOnly={pending}
              onChange={(event) => setKey(event.target.value)}
              error={empty ? '请先输入登录密钥（login_key 文件里的全部内容）。' : undefined}
              hint="只在这次登录请求里发送，不会保存在浏览器里。"
            />
            <Button type="submit" variant="primary" loading={pending}>
              登录
            </Button>
          </form>
          {login.isError && (
            <ErrorNotice error={login.error} title={isSpentTicket(login.error) ? '登录链接不能再用了' : '登录失败'} />
          )}
          {locked > 0 && (
            <p role="status">
              输错次数过多：约 {locked} 秒内不再受理错误的密钥。正确的登录密钥或新的登录链接不受影响，随时可以登录。
            </p>
          )}
        </section>
      </main>
    </div>
  );
}
