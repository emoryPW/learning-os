import { Component, type ErrorInfo, type ReactNode } from 'react';

interface Props {
  children: ReactNode;
}

interface State {
  error: Error | null;
}

/** Last-resort guard so a rendering bug shows an explanation instead of a blank page. */
export class ErrorBoundary extends Component<Props, State> {
  override state: State = { error: null };

  static getDerivedStateFromError(error: Error): State {
    return { error };
  }

  override componentDidCatch(error: Error, info: ErrorInfo): void {
    console.error('界面渲染出错', error, info.componentStack);
  }

  override render(): ReactNode {
    if (!this.state.error) return this.props.children;
    return (
      <div className="notice notice-danger error-boundary" role="alert">
        <p className="notice-title">页面出现了意外错误</p>
        <p>{this.state.error.message || '未知错误'}</p>
        <p className="notice-hint">你已记录的数据不受影响。请刷新页面重试；如果问题反复出现，请查看后端与浏览器控制台日志。</p>
        <div className="notice-footer">
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => this.setState({ error: null })}>
            重试渲染
          </button>
          <button type="button" className="btn btn-secondary btn-sm" onClick={() => window.location.reload()}>
            刷新页面
          </button>
        </div>
      </div>
    );
  }
}
