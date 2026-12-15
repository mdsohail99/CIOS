import { formatSalary } from '../lib/format';
import type { Salary } from '@cios/shared-types';
export function SalaryDisplay({
  salary,
  locale,
  undisclosedLabel = 'Salary not disclosed',
}: {
  salary: Salary;
  locale?: string;
  undisclosedLabel?: string;
}) {
  if (!salary.disclosed) return <span className="text-sm text-muted">{undisclosedLabel}</span>;
  return <span className="text-sm font-semibold text-ink">{formatSalary(salary, locale, undisclosedLabel)}</span>;
}
