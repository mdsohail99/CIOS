import { api } from '../../../lib/api';
import type {
  CoverLetter,
  Resume,
  ResumeDiffItem,
  TailoredResume,
  TailorLanguageMode,
  TailorProgressEvent,
} from '../../../lib/types';

export function deriveDiffVsMaster(
  masterContent: Record<string, unknown> | null | undefined,
  tailoredContent: Record<string, unknown>,
): ResumeDiffItem[] {
  const diffs: ResumeDiffItem[] = [];
  const masterSummary = typeof masterContent?.summary === 'string' ? masterContent.summary : '';
  const tailoredSummary = typeof tailoredContent.summary === 'string' ? tailoredContent.summary : '';
  if (tailoredSummary && tailoredSummary !== masterSummary) {
    diffs.push({ field: 'summary', before: masterSummary, after: tailoredSummary });
  }
  const highlighted = Array.isArray(tailoredContent.highlighted_skills)
    ? tailoredContent.highlighted_skills.map(String).filter(Boolean)
    : [];
  if (highlighted.length > 0) {
    diffs.push({ field: 'highlighted_skills', before: '', after: highlighted.join(', ') });
  }
  const gaps = Array.isArray(tailoredContent.gaps)
    ? tailoredContent.gaps.map(String).filter(Boolean)
    : [];
  if (gaps.length > 0) {
    diffs.push({ field: 'gaps', before: '', after: gaps.join(', ') });
  }
  return diffs;
}

export async function runTailorSession(
  opts: {
    jobId: string;
    resumeId?: string;
    profileId?: string;
    languageMode?: TailorLanguageMode;
    includeCoverLetter?: boolean;
    masterResume?: Resume | null;
    signal?: AbortSignal;
  },
  onEvent: (ev: TailorProgressEvent) => void,
): Promise<{ tailoredResume: TailoredResume; coverLetter: CoverLetter | null; streamed: boolean }> {
  if (typeof api.streamTailorJob !== 'function') {
    const res = await api.tailorResume(opts.jobId, opts.resumeId, opts.profileId, opts.languageMode);
    return { tailoredResume: res, coverLetter: null, streamed: false };
  }

  const terminal = await api.streamTailorJob(
    opts.jobId,
    {
      resumeId: opts.resumeId,
      profileId: opts.profileId,
      languageMode: opts.languageMode,
      includeCoverLetter: opts.includeCoverLetter,
      signal: opts.signal,
    },
    onEvent,
  );

  let hydratedResume: Resume | null = null;
  if (typeof api.listResumes === 'function') {
    try {
      const list = await api.listResumes({
        ...(opts.profileId ? { profileId: opts.profileId } : {}),
        kind: 'tailored',
      });
      hydratedResume =
        (terminal.resumeId ? list.find((r) => r.id === terminal.resumeId) : undefined)
        ?? list.find((r) => r.jobId === opts.jobId)
        ?? list[0]
        ?? null;
    } catch {
      /* keep fallback hydration below if list fetch fails */
    }
  }

  let coverLetter: CoverLetter | null = null;
  if ((opts.includeCoverLetter || terminal.coverLetterId) && typeof api.listCoverLetters === 'function') {
    try {
      const covers = await api.listCoverLetters({
        ...(opts.profileId ? { profileId: opts.profileId } : {}),
        kind: 'tailored',
        jobId: opts.jobId,
      });
      coverLetter =
        (terminal.coverLetterId ? covers.find((c) => c.id === terminal.coverLetterId) : undefined)
        ?? covers[0]
        ?? null;
    } catch {
      /* cover tab can still fetch or generate on demand */
    }
  }

  const baseContent = (hydratedResume?.content ?? opts.masterResume?.content ?? {}) as Record<string, unknown>;
  const hydratedDiffs = (hydratedResume as Partial<TailoredResume> | null)?.diffVsMaster;
  const baseDiffs = Array.isArray(hydratedDiffs) && hydratedDiffs.length > 0
    ? hydratedDiffs
    : deriveDiffVsMaster(opts.masterResume?.content as Record<string, unknown> | undefined, baseContent);

  const tailoredResume: TailoredResume = {
    id: hydratedResume?.id ?? terminal.resumeId ?? `tailored-${opts.jobId}`,
    userId: hydratedResume?.userId ?? opts.masterResume?.userId ?? '',
    profileId: hydratedResume?.profileId ?? opts.profileId ?? opts.masterResume?.profileId ?? null,
    kind: 'tailored',
    version: hydratedResume?.version ?? 1,
    approved: hydratedResume?.approved ?? false,
    content: baseContent,
    atsScore: terminal.atsScore ?? hydratedResume?.atsScore ?? null,
    atsBefore: terminal.atsBefore ?? null,
    atsAfter: terminal.atsAfter ?? terminal.atsScore ?? hydratedResume?.atsScore ?? null,
    jobId: hydratedResume?.jobId ?? opts.jobId,
    language: terminal.language ?? hydratedResume?.language ?? null,
    judgeScore: terminal.judgeScore ?? hydratedResume?.judgeScore ?? null,
    judgeStatus: terminal.judgeStatus ?? null,
    judgeFeedback: hydratedResume?.judgeFeedback ?? null,
    groundingReport: terminal.groundingReport ?? hydratedResume?.groundingReport ?? null,
    qualityReport: terminal.qualityReport ?? (hydratedResume as Partial<TailoredResume> | null)?.qualityReport ?? null,
    recruiterReview: hydratedResume?.recruiterReview ?? null,
    pdfArtifactKey: hydratedResume?.pdfArtifactKey ?? null,
    docxArtifactKey: hydratedResume?.docxArtifactKey ?? null,
    diffVsMaster: baseDiffs,
    createdAt: hydratedResume?.createdAt ?? new Date().toISOString(),
    updatedAt: hydratedResume?.updatedAt ?? new Date().toISOString(),
  };

  return { tailoredResume, coverLetter, streamed: true };
}
