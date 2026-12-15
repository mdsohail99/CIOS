import { describe, it, expect } from 'vitest';
import { render, screen } from '@testing-library/react';
import { MatchScore } from './match-score';
import { SalaryDisplay } from './salary-display';
import { ScamSignals } from './scam-signals';
describe('MatchScore', () => {
  it('announces score and band accessibly', () => {
    render(<MatchScore score={82} />);
    expect(screen.getByRole('img', { name: /match score 82 percent, strong/i })).toBeInTheDocument();
  });
  it('handles no score', () => {
    render(<MatchScore score={null} />);
    expect(screen.getByText(/no score yet/i)).toBeInTheDocument();
  });
  it('supports localized labels on MatchScore, SalaryDisplay, and ScamSignals', () => {
    render(
      <>
        <MatchScore score={45} labels={{ fair: 'Mittel', ariaLabel: 'Übereinstimmung 45 Prozent, Mittel' }} />
        <SalaryDisplay
          salary={{ currency: null, min: null, max: null, payPeriod: 'year', disclosed: false }}
          undisclosedLabel="Gehalt nicht angegeben"
        />
        <ScamSignals
          signals={[]}
          score={0}
          qualityStatus="clean"
          labels={{ highQuality: 'Hohe Qualität' }}
        />
      </>,
    );
    expect(screen.getByRole('img', { name: 'Übereinstimmung 45 Prozent, Mittel' })).toBeInTheDocument();
    expect(screen.getByText('Mittel')).toBeInTheDocument();
    expect(screen.getByText('Gehalt nicht angegeben')).toBeInTheDocument();
    expect(screen.getByText('Hohe Qualität')).toBeInTheDocument();
  });
});
