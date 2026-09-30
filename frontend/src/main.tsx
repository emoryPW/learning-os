import { QueryClientProvider } from '@tanstack/react-query';
import { StrictMode } from 'react';
import { createRoot } from 'react-dom/client';
import { BrowserRouter } from 'react-router-dom';
import App from './App';
import { createQueryClient } from './api/hooks';
import { applyThemePreference, readThemePreference } from './lib/theme';
import './styles/theme.css';
import './styles/layout.css';
import './styles/components.css';

// The backend's CSP forbids inline scripts, so the saved theme is applied here, before the first render.
applyThemePreference(readThemePreference());

const queryClient = createQueryClient();

const container = document.getElementById('root');
if (!container) throw new Error('缺少 #root 容器，无法启动界面。');

createRoot(container).render(
  <StrictMode>
    <QueryClientProvider client={queryClient}>
      <BrowserRouter>
        <App />
      </BrowserRouter>
    </QueryClientProvider>
  </StrictMode>,
);
