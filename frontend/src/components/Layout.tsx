import { Link, NavLink, Outlet } from 'react-router-dom';
import { useSession } from '../api/hooks';
import { AiIcon, EffortIcon, TodayIcon, WeekIcon } from './icons';
import { ErrorBoundary } from './ErrorBoundary';
import { ThemeToggle } from './ThemeToggle';
import { Badge } from './ui/Badge';
import { ErrorNotice } from './ui/ErrorNotice';

export const NAV_ITEMS = [
  { to: '/', label: '今日', icon: <TodayIcon /> },
  { to: '/week', label: '周计划', icon: <WeekIcon /> },
  { to: '/effort', label: 'Effort 统计', icon: <EffortIcon /> },
  { to: '/ai', label: 'AI 协作与设置', icon: <AiIcon /> },
] as const;

function PlanVersionBadge() {
  const { data } = useSession();
  if (!data || !data.initialized) return null;
  return (
    <Badge tone="neutral" title="当前计划版本；每次接受的计划修改都会生成新版本" data-testid="plan-version">
      计划版本 v{data.plan_version}
    </Badge>
  );
}

function DemoBanner() {
  const { data } = useSession();
  if (!data?.demo) return null;
  return (
    <div className="demo-banner" role="status" data-testid="demo-banner">
      <strong>演示模式</strong>
      <span>当前显示的是与真实数据库完全隔离的演示数据，不会影响你的真实记录。</span>
    </div>
  );
}

function ConnectionNotice() {
  const session = useSession();
  if (!session.isError) return null;
  return (
    <div className="container">
      <ErrorNotice error={session.error} title="无法读取应用状态" onRetry={() => void session.refetch()} />
    </div>
  );
}

export function Layout() {
  return (
    <div className="app-shell">
      <a className="skip-link" href="#main">
        跳到主要内容
      </a>
      <header className="app-header">
        <div className="app-header-inner">
          <Link to="/" className="brand" aria-label="Learning OS 首页">
            <span className="brand-mark" aria-hidden="true" />
            <span className="brand-name">Learning OS</span>
          </Link>
          <nav className="app-nav" aria-label="主导航">
            {NAV_ITEMS.map((item) => (
              <NavLink key={item.to} to={item.to} end={item.to === '/'} className="app-nav-link">
                {item.icon}
                <span className="app-nav-label">{item.label}</span>
              </NavLink>
            ))}
          </nav>
          <div className="app-header-tools">
            <PlanVersionBadge />
            <ThemeToggle />
          </div>
        </div>
      </header>
      <DemoBanner />
      <ConnectionNotice />
      <main id="main" className="app-main container" tabIndex={-1}>
        <ErrorBoundary>
          <Outlet />
        </ErrorBoundary>
      </main>
    </div>
  );
}
