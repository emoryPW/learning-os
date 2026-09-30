import { Link, Route, Routes } from 'react-router-dom';
import { AuthGate } from './components/AuthGate';
import { ErrorBoundary } from './components/ErrorBoundary';
import { Layout } from './components/Layout';
import { ToastProvider } from './components/ui/Toast';
import { EmptyState } from './components/ui/EmptyState';
import { usePageTitle } from './lib/usePageTitle';
import AiPage from './pages/Ai';
import EffortPage from './pages/Effort';
import TodayPage from './pages/Today';
import WeekPage from './pages/Week';
import { RecordActions } from './components/records/RecordActions';

function NotFoundPage() {
  usePageTitle('页面不存在');
  return (
    <EmptyState
      title="没有找到这个页面"
      description="链接可能已经过期。"
      action={<Link to="/">回到今日</Link>}
    />
  );
}

/** Routes and app-wide providers that do not depend on the router implementation (tests use MemoryRouter).
 *  Everything but the login screen sits behind AuthGate. */
export default function App() {
  return (
    <ErrorBoundary>
      <ToastProvider>
        <AuthGate>
          <Routes>
            <Route element={<Layout />}>
              <Route index element={<TodayPage />} />
              <Route path="week" element={<WeekPage />} />
              <Route path="effort" element={<EffortPage renderRecordActions={(record) => <RecordActions id={record.id} />} />} />
              <Route path="ai" element={<AiPage />} />
              <Route path="*" element={<NotFoundPage />} />
            </Route>
          </Routes>
        </AuthGate>
      </ToastProvider>
    </ErrorBoundary>
  );
}
