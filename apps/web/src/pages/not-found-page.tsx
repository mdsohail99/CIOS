import { Link } from 'react-router-dom';
import { useTranslation } from 'react-i18next';

export function NotFoundPage() {
  const { t } = useTranslation();
  return (
    <div className="text-center">
      <h1 className="text-2xl font-bold text-ink">{t('auth.notFoundTitle')}</h1>
      <p className="mt-2 text-sm">{t('auth.notFoundBody')}</p>
      <Link to="/" className="btn-primary mt-4">{t('auth.backToDashboard')}</Link>
    </div>
  );
}
