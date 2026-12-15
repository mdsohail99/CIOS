import { Component, type ReactNode } from 'react';
import { Link } from 'react-router-dom';
import i18n from '../i18n';

interface RouteErrorBoundaryProps {
  routeKey: string;
  children: ReactNode;
}

interface RouteErrorBoundaryState {
  hasError: boolean;
  message: string;
}

export class RouteErrorBoundary extends Component<RouteErrorBoundaryProps, RouteErrorBoundaryState> {
  state: RouteErrorBoundaryState = { hasError: false, message: '' };

  static getDerivedStateFromError(error: Error): RouteErrorBoundaryState {
    return {
      hasError: true,
      message: error?.message || '',
    };
  }

  componentDidUpdate(prevProps: RouteErrorBoundaryProps) {
    if (prevProps.routeKey !== this.props.routeKey && this.state.hasError) {
      this.setState({ hasError: false, message: '' });
    }
  }

  private handleReset = () => {
    this.setState({ hasError: false, message: '' });
  };

  render() {
    if (!this.state.hasError) return this.props.children;
    const t = i18n.t.bind(i18n);
    return (
      <section role="alert" className="card p-6" data-testid="route-error-boundary">
        <h1 className="text-xl font-bold text-ink">{t('shell.errorBoundaryTitle')}</h1>
        <p className="mt-2 text-sm text-muted">
          {this.state.message || t('shell.errorBoundaryBody')}
        </p>
        <div className="mt-4 flex flex-wrap gap-2">
          <button type="button" className="btn-primary" onClick={this.handleReset}>
            {t('common.retry')}
          </button>
          <Link to="/" className="btn-secondary" onClick={this.handleReset}>
            {t('shell.backToDashboard')}
          </Link>
        </div>
      </section>
    );
  }
}
