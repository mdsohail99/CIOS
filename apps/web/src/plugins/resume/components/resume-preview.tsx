// Formatted document preview of a resume — how it reads as a document,
// not a diff or a data dump. Renders only fields the resume actually has;
// nothing is invented for missing fields.
import { useTranslation } from 'react-i18next';
import type { ResumeContent } from '../../../lib/types';
import { normalizeCertifications } from '../utils/certifications';

function dateRange(start: string, end?: string): string {
  return end ? `${start} – ${end}` : start;
}

export function ResumePreview({ content, title }: { content: ResumeContent; title?: string }) {
  const { t } = useTranslation();
  const contact = [
    content.email,
    content.phone,
    content.location,
    content.linkedin,
    content.github,
    content.portfolio,
  ].filter(Boolean).join(' · ');
  const experience = content.experience ?? [];
  const education = content.education ?? [];
  const skills = content.skills ?? [];
  const projects = content.projects ?? [];
  const certifications = normalizeCertifications(content.certifications);
  const languages = content.languages ?? [];
  const isEmpty =
    !content.summary &&
    experience.length === 0 &&
    education.length === 0 &&
    skills.length === 0 &&
    projects.length === 0 &&
    certifications.length === 0 &&
    languages.length === 0;

  return (
    <div className="rounded border p-5" style={{ borderColor: 'var(--color-border)' }}>
      {title && <h3 className="text-base font-semibold text-ink">{title}</h3>}
      <div className={title ? 'mt-3' : ''}>
        {(content.fullName ?? (content as { name?: string }).name) && (
          <p className="text-xl font-bold text-ink">{content.fullName ?? (content as { name?: string }).name}</p>
        )}
        {content.headline && <p className="mt-1 text-sm font-semibold text-ink">{content.headline}</p>}
        {contact && <p className="mt-1 break-words text-sm text-muted">{contact}</p>}
        {content.summary && (
          <>
            <h4 className="mt-4 text-sm font-bold uppercase tracking-wide text-ink">{t('resume.summaryLabel')}</h4>
            <p className="mt-1 text-sm">{content.summary}</p>
          </>
        )}
        {experience.length > 0 && (
          <>
            <h4 className="mt-4 text-sm font-bold uppercase tracking-wide text-ink">{t('resume.experienceHeading')}</h4>
            <ul className="mt-1 space-y-3">
              {experience.map((e, i) => (
                <li key={i} className="text-sm">
                  <p><strong>{e.role}</strong>{e.company ? ` — ${e.company}` : ''}</p>
                  {(e.start || (e as { dates?: string }).dates) && (
                    <p className="text-xs text-muted">
                      {e.start ? dateRange(e.start, e.end) : (e as { dates?: string }).dates}
                    </p>
                  )}
                  {e.bullets && e.bullets.length > 0 && (
                    <ul className="mt-1 list-disc space-y-1 ps-5">
                      {e.bullets.map((b, j) => <li key={j}>{b}</li>)}
                    </ul>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
        {projects.length > 0 && (
          <>
            <h4 className="mt-4 text-sm font-bold uppercase tracking-wide text-ink">{t('resume.projectsHeading')}</h4>
            <ul className="mt-1 space-y-2 text-sm">
              {projects.map((p, i) => (
                <li key={i}>
                  <p>
                    <strong>{p.name}</strong>
                    {p.url ? <span className="text-xs text-muted"> ({p.url})</span> : null}
                  </p>
                  {p.description && <p className="text-xs text-muted">{p.description}</p>}
                  {p.technologies && p.technologies.length > 0 && (
                    <p className="text-xs text-muted">{p.technologies.join(', ')}</p>
                  )}
                </li>
              ))}
            </ul>
          </>
        )}
        {education.length > 0 && (
          <>
            <h4 className="mt-4 text-sm font-bold uppercase tracking-wide text-ink">{t('resume.educationHeading')}</h4>
            <ul className="mt-1 space-y-1 text-sm">
              {education.map((e, i) => (
                <li key={i}>
                  {e.qualification ?? (e as { degree?: string }).degree}
                  {e.institution ? ` — ${e.institution}` : ''}
                  {e.year ? ` (${e.year})` : ''}
                </li>
              ))}
            </ul>
          </>
        )}
        {certifications.length > 0 && (
          <>
            <h4 className="mt-4 text-sm font-bold uppercase tracking-wide text-ink">{t('resume.certificationsHeading')}</h4>
            <ul className="mt-1 space-y-1 text-sm">
              {certifications.map((c, i) => (
                <li key={i}>
                  {c.name}
                  {c.issuer ? ` — ${c.issuer}` : ''}
                  {c.year ? ` (${c.year})` : ''}
                </li>
              ))}
            </ul>
          </>
        )}
        {skills.length > 0 && (
          <>
            <h4 className="mt-4 text-sm font-bold uppercase tracking-wide text-ink">{t('skills.title')}</h4>
            <p className="mt-1 text-sm">{skills.join(', ')}</p>
          </>
        )}
        {languages.length > 0 && (
          <>
            <h4 className="mt-4 text-sm font-bold uppercase tracking-wide text-ink">{t('resume.languagesHeading')}</h4>
            <p className="mt-1 text-sm">{languages.join(', ')}</p>
          </>
        )}
        {isEmpty && (
          <p className="mt-2 text-sm text-muted">{t('resume.previewEmpty')}</p>
        )}
      </div>
    </div>
  );
}
