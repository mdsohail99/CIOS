import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { AppearanceTab } from './appearance-tab';
import { LANGUAGE_STORAGE_KEY, changeAppLanguage } from '../../../i18n';
import { useAppStore } from '../../../store/app-store';

const mocks = vi.hoisted(() => ({
  updateSettings: vi.fn(),
}));

vi.mock('../../../lib/api', () => ({
  api: {
    updateSettings: (...args: unknown[]) => mocks.updateSettings(...args),
  },
}));

describe('AppearanceTab — Language selector & RTL', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    localStorage.clear();
    changeAppLanguage('en');
    useAppStore.setState({ settings: null, theme: 'light', palette: 'nordic-slate' });
    mocks.updateSettings.mockResolvedValue({ locale: 'ar' });
  });

  afterEach(() => {
    localStorage.clear();
    changeAppLanguage('en');
  });

  it('renders all 5 languages in #appearance-language and switches to Arabic RTL + German LTR', async () => {
    const qc = new QueryClient({ defaultOptions: { queries: { retry: false } } });
    const invalidateSpy = vi.spyOn(qc, 'invalidateQueries');
    render(
      <QueryClientProvider client={qc}>
        <AppearanceTab />
      </QueryClientProvider>,
    );

    expect(screen.getByRole('heading', { name: 'Language' })).toBeTruthy();
    const select = screen.getByLabelText('Interface language') as HTMLSelectElement;
    expect(select.id).toBe('appearance-language');
    expect(Array.from(select.options).map((o) => o.value)).toEqual(['en', 'de', 'fr', 'es', 'ar']);

    fireEvent.change(select, { target: { value: 'ar' } });
    expect(document.documentElement.dir).toBe('rtl');
    expect(document.documentElement.lang).toBe('ar');
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('ar');
    expect(screen.getByRole('heading', { name: 'المظهر' })).toBeTruthy();
    expect(mocks.updateSettings).toHaveBeenCalledWith({ locale: 'ar' });
    await waitFor(() => expect(invalidateSpy).toHaveBeenCalledWith({ queryKey: ['settings'] }));

    fireEvent.change(select, { target: { value: 'de' } });
    expect(document.documentElement.dir).toBe('ltr');
    expect(document.documentElement.lang).toBe('de');
    expect(localStorage.getItem(LANGUAGE_STORAGE_KEY)).toBe('de');
    expect(screen.getByRole('heading', { name: 'Darstellung' })).toBeTruthy();
    expect(mocks.updateSettings).toHaveBeenCalledWith({ locale: 'de' });
  });

  it('silently ignores unauthenticated updateSettings errors without failing standalone UI', async () => {
    mocks.updateSettings.mockRejectedValueOnce(new Error('401 Unauthorized'));
    render(<AppearanceTab />);
    const select = screen.getByLabelText('Interface language') as HTMLSelectElement;
    fireEvent.change(select, { target: { value: 'fr' } });
    expect(document.documentElement.dir).toBe('ltr');
    expect(document.documentElement.lang).toBe('fr');
    expect(screen.getByRole('heading', { name: 'Apparence' })).toBeTruthy();
    await waitFor(() => expect(mocks.updateSettings).toHaveBeenCalledWith({ locale: 'fr' }));
  });
});
