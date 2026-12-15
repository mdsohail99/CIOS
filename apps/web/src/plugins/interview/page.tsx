import { useEffect, useMemo, useRef, useState, type CSSProperties, type RefObject } from 'react';
import { Link, useSearchParams } from 'react-router-dom';
import { useQuery, useQueryClient } from '@tanstack/react-query';
import { useTranslation } from 'react-i18next';
import type { TFunction } from 'i18next';
import { api, ApiError } from '../../lib/api';
import type { InterviewQuestion, RecruiterReviewConcern, VoiceSession } from '../../lib/types';
import { BackendOffline, EmptyState, STATUS_LABEL, formatDate, formatDateTime } from '@cios/design-system';

// Human labels for prep-question sources (the API returns raw slugs
// such as "master-resume").
const KNOWN_SOURCES = new Set(['master-resume', 'tailored-resume', 'company-research', 'job-description', 'recruiter-review']);
function sourceLabel(source: string, t: TFunction): string {
  if (KNOWN_SOURCES.has(source)) return t(`interview.sources.${source}`);
  return source.replace(/-/g, ' ').replace(/^\w/, (c) => c.toUpperCase());
}

const CATEGORY_ORDER = ['Technical', 'System Design', 'Behavioral', 'Concern Defense', 'Role-Specific'] as const;

const CATEGORY_KEY_MAP: Record<string, string> = {
  technical: 'technical',
  'system-design': 'system-design',
  system_design: 'system-design',
  behavioral: 'behavioral',
  'concern-defense': 'concern-defense',
  concern_defense: 'concern-defense',
  'role-specific': 'role-specific',
  role_specific: 'role-specific',
};

const CATEGORY_CANONICAL: Record<string, string> = {
  technical: 'Technical',
  'system-design': 'System Design',
  system_design: 'System Design',
  behavioral: 'Behavioral',
  'concern-defense': 'Concern Defense',
  concern_defense: 'Concern Defense',
  'role-specific': 'Role-Specific',
  role_specific: 'Role-Specific',
};

function normalizeCategoryKey(raw?: string): string {
  const cleaned = raw?.trim();
  if (!cleaned) return 'General';
  return CATEGORY_CANONICAL[cleaned.toLowerCase()]
    ?? cleaned.replace(/[-_]+/g, ' ').replace(/\b\w/g, (c) => c.toUpperCase());
}

function translateCategory(raw: string | undefined, t: TFunction): string {
  const cleaned = raw?.trim().toLowerCase();
  if (!cleaned) return t('interview.categories.general');
  const key = CATEGORY_KEY_MAP[cleaned];
  if (key) return t(`interview.categories.${key}`);
  return normalizeCategoryKey(raw);
}

function groupQuestions(questions: InterviewQuestion[]): Array<{ category: string | null; items: InterviewQuestion[] }> {
  const hasCategories = questions.some((q) => Boolean(q.category?.trim()));
  if (!hasCategories) return [{ category: null, items: questions }];

  const buckets = new Map<string, InterviewQuestion[]>();
  for (const q of questions) {
    const key = normalizeCategoryKey(q.category);
    const list = buckets.get(key) ?? [];
    list.push(q);
    buckets.set(key, list);
  }
  const orderedKeys: string[] = [];
  for (const c of CATEGORY_ORDER) if (buckets.has(c)) orderedKeys.push(c);
  for (const k of buckets.keys()) if (!orderedKeys.includes(k)) orderedKeys.push(k);
  return orderedKeys.map((category) => ({ category, items: buckets.get(category) ?? [] }));
}

function verdictStyle(verdict: 'YES' | 'MAYBE' | 'NO'): CSSProperties {
  if (verdict === 'YES') return { background: 'var(--color-success-bg)', color: 'var(--color-success)' };
  if (verdict === 'NO') return { background: 'var(--color-error-bg)', color: 'var(--color-error)' };
  return { background: 'var(--color-warning-bg)', color: 'var(--color-warning)' };
}

function severityStyle(severity: RecruiterReviewConcern['severity']): CSSProperties {
  if (severity === 'high') return { background: 'var(--color-error-bg)', color: 'var(--color-error)' };
  if (severity === 'medium') return { background: 'var(--color-warning-bg)', color: 'var(--color-warning)' };
  return { background: 'var(--color-surface-muted)', color: 'var(--color-muted)', border: '1px solid var(--color-border)' };
}

function checklistKey(applicationId: string): string {
  return `cios:interview-checklist:${applicationId}`;
}
function loadChecked(applicationId: string): string[] {
  try {
    const raw = localStorage.getItem(checklistKey(applicationId));
    const parsed: unknown = raw ? JSON.parse(raw) : [];
    return Array.isArray(parsed) ? parsed.filter((x): x is string => typeof x === 'string') : [];
  } catch { return []; }
}

/** Real checkboxes whose state persists in localStorage per application. */
function PersistentChecklist({ applicationId, items }: { applicationId: string; items: string[] }) {
  const { t } = useTranslation();
  const [checked, setChecked] = useState<string[]>(() => loadChecked(applicationId));
  const toggle = (item: string) => {
    setChecked((prev) => {
      const next = prev.includes(item) ? prev.filter((x) => x !== item) : [...prev, item];
      try { localStorage.setItem(checklistKey(applicationId), JSON.stringify(next)); } catch { /* storage unavailable — state still holds for this visit */ }
      return next;
    });
  };
  if (items.length === 0) return <p className="mt-2 text-sm text-muted">{t('interview.noChecklistItems')}</p>;
  return (
    <ul className="mt-2 space-y-2 text-sm">
      {items.map((c, i) => (
        <li key={`${c}-${i}`}>
          <label className="flex cursor-pointer items-start gap-2">
            <input type="checkbox" className="mt-0.5" checked={checked.includes(c)} onChange={() => toggle(c)} />
            <span className={checked.includes(c) ? 'line-through text-muted' : ''}>{c}</span>
          </label>
        </li>
      ))}
    </ul>
  );
}

/** Voice practice: real recording (MediaRecorder) -> upload -> transcribe
 * -> rubric score. Rendered ONLY when GET /api/v1/voice/status says the
 * pipeline is ready (a speech-to-text provider is configured); until
 * then the honest coming-soon note stays and no score is ever shown. */
function VoicePractice({
  applicationId,
  questions,
  question,
  onSelectQuestion,
  selectRef,
}: {
  applicationId: string;
  questions: string[];
  question: string;
  onSelectQuestion: (q: string) => void;
  selectRef: RefObject<HTMLSelectElement>;
}) {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const status = useQuery({ queryKey: ['voice-status'], queryFn: () => api.getVoiceStatus(), retry: false });
  const sessionsQ = useQuery({ queryKey: ['voice-sessions'], queryFn: () => api.listVoiceSessions(), retry: false, enabled: status.data?.ready === true });
  const [recording, setRecording] = useState(false);
  const [uploading, setUploading] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [result, setResult] = useState<VoiceSession | null>(null);
  // Spoken question (text-to-speech): the agent asks the selected
  // question out loud. Audio is per-session — played from a blob URL
  // that is revoked when playback ends, never stored.
  const [speaking, setSpeaking] = useState(false);
  const [speakError, setSpeakError] = useState<string | null>(null);
  const audioRef = useRef<HTMLAudioElement | null>(null);
  useEffect(() => () => { audioRef.current?.pause(); audioRef.current = null; }, []);

  const listenToQuestion = async () => {
    const text = question || '';
    if (!text) { setSpeakError(t('interview.voice.chooseQuestionFirst')); return; }
    if (!status.data?.canSpeak) {
      setSpeakError(t('interview.voice.needsTtsKey'));
      return;
    }
    setSpeakError(null);
    setSpeaking(true);
    try {
      const blob = await (api.speakText?.(text) ?? Promise.reject(new Error(t('interview.voice.notAvailable'))));
      const url = URL.createObjectURL(blob);
      const audio = new Audio(url);
      audioRef.current = audio;
      audio.onended = () => { URL.revokeObjectURL(url); setSpeaking(false); };
      audio.onerror = () => { URL.revokeObjectURL(url); setSpeaking(false); setSpeakError(t('interview.voice.playbackFailed')); };
      await audio.play();
    } catch (e) {
      setSpeaking(false);
      setSpeakError(e instanceof ApiError ? e.message : t('interview.voice.speakFailed'));
    }
  };
  const recorderRef = useRef<MediaRecorder | null>(null);
  const chunksRef = useRef<Blob[]>([]);
  const streamRef = useRef<MediaStream | null>(null);

  const stopTracks = () => { streamRef.current?.getTracks().forEach((t) => t.stop()); streamRef.current = null; };

  const startRecording = async () => {
    setError(null);
    setResult(null);
    if (!navigator.mediaDevices?.getUserMedia || typeof MediaRecorder === 'undefined') {
      setError(t('interview.voice.notSupported'));
      return;
    }
    try {
      const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
      streamRef.current = stream;
      const recorder = new MediaRecorder(stream);
      chunksRef.current = [];
      recorder.ondataavailable = (e) => { if (e.data.size > 0) chunksRef.current.push(e.data); };
      recorder.onstop = () => {
        stopTracks();
        const audio = new Blob(chunksRef.current, { type: recorder.mimeType || 'audio/webm' });
        void uploadAnswer(audio);
      };
      recorder.onerror = () => { stopTracks(); setRecording(false); setError(t('interview.voice.recordingFailed')); };
      recorderRef.current = recorder;
      recorder.start();
      setRecording(true);
    } catch {
      setError(t('interview.voice.micDenied'));
    }
  };

  const stopRecording = () => {
    if (recorderRef.current && recorderRef.current.state !== 'inactive') recorderRef.current.stop();
    setRecording(false);
  };

  const uploadAnswer = async (audio: Blob) => {
    setUploading(true);
    try {
      const session = await api.uploadVoiceAnswer(audio, question || undefined, applicationId || undefined);
      setResult(session);
      void queryClient.invalidateQueries({ queryKey: ['voice-sessions'] });
    } catch (e) {
      setError(e instanceof ApiError ? e.message : t('interview.voice.uploadFailed'));
    } finally {
      setUploading(false);
    }
  };

  if (status.isPending) return <p role="status" className="mt-1 text-sm">{t('interview.voice.checkingSetup')}</p>;
  if (status.isError || !status.data) {
    return <p className="mt-1 text-sm">{t('interview.voice.backendOfflineHint')}</p>;
  }
  if (!status.data.ready) {
    // Plain words only: the provider names are user-facing, but how a
    // provider is configured on the backend (setting names, stored
    // secrets) is never shown to the user.
    const names = status.data.sttProviders.map((p) => p.name);
    return (
      <div>
        {question && (
          <p role="status" className="mt-1 rounded-lg border border-border px-3 py-2 text-xs text-muted" style={{ background: 'var(--color-surface-muted)' }}>
            {t('interview.voice.selectedQuestion')} <strong className="text-ink">{question}</strong>
          </p>
        )}
        <p className="mt-1 text-sm">
          {t('interview.voice.notSetUpBody', {
            providers: names.length > 0 ? t('interview.voice.providersSuffix', { names: names.join(', ') }) : '',
          })}
        </p>
        <Link to="/settings/providers" className="btn-primary mt-3 inline-block">{t('interview.connectVoiceProvider')}</Link>
      </div>
    );
  }
  const sessions = sessionsQ.data ?? [];
  return (
    <div>
      <p className="mt-1 text-sm">{t('interview.voice.readyIntro')}</p>
      <p className="mt-1 text-sm text-muted">{t('interview.voice.scoringRubric', { rubric: status.data.rubric.join(' · ') })}</p>
      <div className="mt-3">
        <label htmlFor="voice-question" className="text-sm font-semibold text-ink">{t('interview.questionLabel')}</label>
        <select
          id="voice-question"
          ref={selectRef}
          className="input mt-1 max-w-md"
          value={question}
          onChange={(e) => onSelectQuestion(e.target.value)}
        >
          <option value="">{t('interview.voice.freePracticeOption')}</option>
          {questions.map((q) => <option key={q} value={q}>{q}</option>)}
        </select>
        <div className="mt-2 flex flex-wrap items-center gap-2">
          <button type="button" className="btn-secondary" disabled={speaking || !question} onClick={() => void listenToQuestion()}>
            {speaking ? t('interview.playingQuestion') : t('interview.listenToQuestion')}
          </button>
          {speaking && <span role="status" className="text-sm">{t('interview.voice.playingQuestionStatus')}</span>}
        </div>
        {speakError && <p role="alert" className="mt-2 text-sm text-error">{speakError}</p>}
        {!status.data?.canSpeak && question && (
          <p className="mt-2 text-sm text-muted">{t('interview.voice.needsTtsInline')}</p>
        )}
      </div>
      <div className="mt-3 flex flex-wrap items-center gap-2">
        {recording ? (
          <button type="button" className="btn-primary" onClick={stopRecording}>{t('interview.stopRecording')}</button>
        ) : (
          <button type="button" className="btn-primary" disabled={uploading} onClick={() => void startRecording()}>{t('interview.startRecording')}</button>
        )}
        {recording && <span role="status" className="text-sm font-semibold">{t('interview.voice.recordingStatus')}</span>}
        {uploading && <span role="status" className="text-sm">{t('interview.voice.transcribingStatus')}</span>}
      </div>
      {error && <p role="alert" className="mt-2 text-sm text-error">{error}</p>}
      {result && (
        <div className="mt-4 border-t pt-3" style={{ borderColor: 'var(--color-border)' }}>
          <h3 className="text-base font-semibold text-ink">{t('interview.voice.yourAnswer')}</h3>
          {result.transcript ? <p className="mt-1 whitespace-pre-wrap text-sm">{result.transcript}</p> : <p className="mt-1 text-sm">{t('interview.voice.noTranscript')}</p>}
          {result.scorable && result.score != null ? (
            <div className="mt-2">
              <p className="text-sm font-semibold">{t('interview.voice.scoreSummary', { score: result.score })}</p>
              <ul className="mt-1 space-y-1 text-sm">
                {result.rubric.map((r) => <li key={r.dimension}><strong>{r.label}: {r.score}/{r.maxScore}</strong> — {r.reason}</li>)}
              </ul>
            </div>
          ) : (
            <p className="mt-2 text-sm font-semibold">{t('interview.voice.notScoredWithFeedback', { feedback: result.feedback })}</p>
          )}
        </div>
      )}
      {sessions.length > 0 && (
        <div className="mt-4 border-t pt-3" style={{ borderColor: 'var(--color-border)' }}>
          <h3 className="text-base font-semibold text-ink">{t('interview.voice.pastSessions')}</h3>
          <ul className="mt-2 space-y-2 text-sm">
            {sessions.map((s) => (
              <li key={s.id}>
                {s.question ? <strong>{s.question}</strong> : t('interview.voice.freePracticeLabel')} —{' '}
                {s.scorable && s.score != null ? t('interview.voice.sessionScore', { score: s.score }) : t('interview.voice.notScored')} · {t('interview.voice.wordCount', { count: s.wordCount })}
                {s.createdAt ? ` · ${formatDate(s.createdAt)}` : ''}
              </li>
            ))}
          </ul>
        </div>
      )}
    </div>
  );
}

export function InterviewPage() {
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [searchParams, setSearchParams] = useSearchParams();
  const [applicationId, setApplicationId] = useState(() => searchParams.get('applicationId') ?? '');
  const [selectedVoiceQuestion, setSelectedVoiceQuestion] = useState('');
  const [refreshingPrep, setRefreshingPrep] = useState(false);
  const [refreshErr, setRefreshErr] = useState<string | null>(null);
  const voiceSelectRef = useRef<HTMLSelectElement | null>(null);
  const voiceHeadingRef = useRef<HTMLHeadingElement | null>(null);

  const apps = useQuery({ queryKey: ['applications'], queryFn: () => api.getApplications(undefined, 50), retry: false });
  // Calendar events from interview invites (spec §16.8): the real
  // scheduled time, location and reminder — or the honest note when
  // an invite could not be parsed. Optional-chained like the voice
  // query above, so pages/tests that mock a partial api still render.
  const eventsQ = useQuery({ queryKey: ['calendar-events'], queryFn: () => api.listCalendarEvents?.() ?? Promise.resolve([]), retry: false });
  const prep = useQuery({
    queryKey: ['interview-prep', applicationId],
    queryFn: () => api.getInterviewPrep(applicationId),
    retry: false, enabled: !!applicationId,
  });
  const offline = prep.isError && prep.error instanceof ApiError && prep.error.code === 'BACKEND_UNAVAILABLE';

  const items = apps.data?.items ?? [];
  // The interview pipeline, from the real application records: interview
  // status first, then shortlisted. There is no scheduled-date field on
  // the API, so the date shown is the record's last update, labelled as
  // such — never an invented interview date.
  const interviewApps = items.filter((a) => a.status === 'interview');
  const shortlistedApps = items.filter((a) => a.status === 'shortlisted');
  const upcoming = [...interviewApps, ...shortlistedApps]
    .sort((a, b) => new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime());
  const nextInterview = interviewApps
    .sort((a, b) => new Date(b.updatedAt).getTime() - new Date(a.updatedAt).getTime())[0] ?? null;

  // Auto-select the next interview when the list loads and nothing is
  // chosen yet (deep link ?applicationId=… wins over the auto-pick).
  useEffect(() => {
    if (applicationId || !apps.data) return;
    // eslint-disable-next-line react-hooks/set-state-in-effect -- one-shot seed on data load; the user may clear the selection afterwards
    if (nextInterview) setApplicationId(nextInterview.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [apps.data]);

  const selectApplication = (id: string) => {
    setApplicationId(id);
    setSelectedVoiceQuestion('');
    setRefreshErr(null);
    setSearchParams(id ? { applicationId: id } : {}, { replace: true });
  };
  const selectedApp = items.find((a) => a.id === applicationId) ?? null;

  const groupedQuestions = useMemo(
    () => groupQuestions(prep.data?.questions ?? []),
    [prep.data?.questions],
  );

  async function handleRefreshPrep() {
    if (!applicationId || refreshingPrep) return;
    setRefreshingPrep(true);
    setRefreshErr(null);
    try {
      const fresh = await api.getInterviewPrep(applicationId, true);
      queryClient.setQueryData(['interview-prep', applicationId], fresh);
    } catch (e) {
      setRefreshErr(e instanceof ApiError ? e.message : t('interview.refreshPrepFailed'));
    } finally {
      setRefreshingPrep(false);
    }
  }

  function handlePracticeWithVoice(questionText: string) {
    setSelectedVoiceQuestion(questionText);
    const target = voiceSelectRef.current ?? voiceHeadingRef.current;
    if (target) {
      target.scrollIntoView?.({ behavior: 'smooth', block: 'center' });
      target.focus();
    }
  }

  const concerns = prep.data?.concerns ?? [];
  const reviewSummary = prep.data?.recruiterReviewSummary ?? null;

  return (
    <div className="min-w-0">
      <h1 className="text-2xl font-bold text-ink">{t('interview.title')}</h1>
      <p className="mt-1 text-sm text-muted">{t('interview.subtitle')}</p>

      <section className="card mt-6 p-5" aria-labelledby="next-interview">
        <h2 id="next-interview" className="text-lg font-semibold text-ink">{t('interview.nextInterview')}</h2>
        {apps.isPending ? <p role="status" className="mt-2 text-sm">{t('common.loading')}</p>
          : nextInterview ? (
          <div className="mt-2">
            <p className="text-base font-semibold text-ink">{nextInterview.job?.title ?? t('interview.applicationFallback')}{nextInterview.job?.company ? ` — ${nextInterview.job.company}` : ''}</p>
            <p className="mt-1 text-sm">{t('interview.statusLastUpdate', { status: t(`applications.statuses.${nextInterview.status}`, { defaultValue: STATUS_LABEL[nextInterview.status] }), date: formatDate(nextInterview.updatedAt) })}</p>
            <button type="button" className="btn-primary mt-3" onClick={() => selectApplication(nextInterview.id)}>{t('interview.prepareForInterview')}</button>
          </div>
        ) : (
          <EmptyState
            flat
            title={t('interview.noInterviews')}
            body={items.length === 0
              ? t('interview.noApplicationsEmptyBody')
              : t('interview.noInterviewStageBody')}
            action={<Link to="/applications" className="btn-primary">{t('interview.viewApplications')}</Link>}
          />
        )}
      </section>

      {(eventsQ.data?.length ?? 0) > 0 && (
        <section className="card mt-6 p-5" aria-labelledby="scheduled">
          <h2 id="scheduled" className="text-lg font-semibold text-ink">{t('interview.scheduledInterviews')}</h2>
          {eventsQ.isPending ? <p role="status" className="mt-2 text-sm">{t('interview.loadingCalendar')}</p>
            : eventsQ.isError || !eventsQ.data ? <p className="mt-2 text-sm text-muted">{t('interview.calendarLoadError')}</p>
            : (
            <ul className="mt-3 space-y-3">
              {eventsQ.data.map((e) => (
                <li key={e.id} className="border-b pb-3 last:border-b-0 last:pb-0" style={{ borderColor: 'var(--color-border)' }}>
                  <p className="text-sm font-semibold text-ink">{e.title ?? t('interview.interviewFallback')}</p>
                  {e.status === 'unparsed' ? (
                    <p className="mt-1 text-sm text-muted">{t('interview.unparsedInvite', { note: e.parseNote ? ` — ${e.parseNote}` : '' })}</p>
                  ) : (
                    <>
                      <p className="mt-1 text-sm">{e.startsAt ? formatDateTime(e.startsAt) : t('interview.timeNotSet')}{e.endsAt ? ` – ${formatDateTime(e.endsAt)}` : ''}</p>
                      {e.location && <p className="mt-1 text-sm text-muted">{e.location}</p>}
                      <p className="mt-1 text-xs text-muted">
                        {t('interview.reminderSummary', {
                          minutes: e.reminderMinutes,
                          provider: e.provider === 'local'
                            ? t('interview.providerLocal')
                            : e.provider === 'google-calendar'
                              ? t('interview.providerGoogle')
                              : t('interview.providerOther', { provider: e.provider }),
                        })}
                      </p>
                    </>
                  )}
                </li>
              ))}
            </ul>)}
        </section>
      )}

      {upcoming.length > 0 && (
        <section className="card mt-6 p-5" aria-labelledby="upcoming">
          <h2 id="upcoming" className="text-lg font-semibold text-ink">{t('interview.interviewsShortlisted')}</h2>
          <ul className="mt-3 space-y-3">
            {upcoming.map((a) => (
              <li key={a.id} className="flex flex-wrap items-center justify-between gap-3 border-b pb-3 last:border-b-0 last:pb-0" style={{ borderColor: 'var(--color-border)' }}>
                <div className="min-w-0">
                  <p className="text-sm font-semibold text-ink">{a.job?.title ?? t('interview.applicationFallback')}{a.job?.company ? ` — ${a.job.company}` : ''}</p>
                  <p className="text-xs text-muted">{t('interview.shortlistedLastUpdate', { status: t(`applications.statuses.${a.status}`, { defaultValue: STATUS_LABEL[a.status] }), date: formatDate(a.updatedAt) })}</p>
                </div>
                <button type="button" className="btn-soft" onClick={() => selectApplication(a.id)}>{t('interview.prepareButton')}</button>
              </li>
            ))}
          </ul>
        </section>
      )}

      <div className="mt-6 flex flex-col gap-3 sm:flex-row sm:items-end sm:justify-between">
        <div className="min-w-0 flex-1">
          <label htmlFor="app-picker" className="mb-1.5 block text-sm font-semibold text-ink">{t('interview.applicationLabel')}</label>
          <select id="app-picker" className="input max-w-md" value={applicationId}
            onChange={(e) => selectApplication(e.target.value)}>
            <option value="">{t('interview.chooseApplication')}</option>
            {items.map((a) => (
              <option key={a.id} value={a.id}>
                {a.job?.title ?? t('interview.applicationFallback')}{a.job?.company ? ` — ${a.job.company}` : ''} ({t(`applications.statuses.${a.status}`, { defaultValue: STATUS_LABEL[a.status] })})
              </option>
            ))}
          </select>
          {apps.data && items.length === 0 && <p className="mt-1 text-sm text-muted">{t('interview.noApplicationsPickerHint')}</p>}
        </div>
        {applicationId && (
          <button
            type="button"
            className="btn-secondary shrink-0"
            disabled={refreshingPrep || prep.isFetching}
            onClick={() => void handleRefreshPrep()}
          >
            {refreshingPrep ? t('interview.refreshing') : t('interview.refreshPrep')}
          </button>
        )}
      </div>
      {refreshErr && <p role="alert" className="mt-2 text-sm text-error">{refreshErr}</p>}

      {offline ? <div className="mt-6"><BackendOffline onRetry={() => void prep.refetch()} /></div>
        : prep.data ? (
        <div className="mt-6 grid gap-6 lg:grid-cols-2">
          <section className="card min-w-0 p-5" aria-labelledby="qs">
            <h2 id="qs" className="text-lg font-semibold text-ink">{t('interview.questionsHeading')}{selectedApp?.job ? ` — ${selectedApp.job.title}` : ''}</h2>
            {prep.data.questions.length === 0 ? (
              <p className="mt-3 text-sm text-muted">{t('interview.noQuestions')}</p>
            ) : (
              <div className="mt-3 space-y-5">
                {groupedQuestions.map((group) => (
                  <div key={group.category ?? 'default'}>
                    {group.category && (
                      <h3 className="mb-2 text-xs font-semibold uppercase tracking-wide text-muted">
                        {translateCategory(group.category, t)}
                      </h3>
                    )}
                    <ul className="space-y-4">
                      {group.items.map((q, i) => (
                        <li
                          key={`${q.question}-${i}`}
                          className="rounded-lg border border-border p-3 text-sm"
                          style={{ background: 'var(--color-surface-muted)' }}
                        >
                          {(q.category || q.concernFlag) && (
                            <div className="mb-1.5 flex flex-wrap items-center gap-1.5">
                              {q.category && (
                                <span
                                  className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold"
                                  style={{ background: 'var(--color-primary-subtle)', color: 'var(--color-primary)' }}
                                >
                                  {translateCategory(q.category, t)}
                                </span>
                              )}
                              {q.concernFlag && (
                                <span
                                  className="inline-flex max-w-full items-center break-words rounded-full px-2 py-0.5 text-[11px] font-semibold"
                                  style={{ background: 'var(--color-warning-bg)', color: 'var(--color-warning)' }}
                                >
                                  {q.concernFlag}
                                </span>
                              )}
                            </div>
                          )}
                          <strong className="block text-ink">{q.question}</strong>
                          <p className="mt-1.5 whitespace-pre-wrap text-body">{q.suggestedAnswer}</p>
                          <div className="mt-2.5 flex flex-wrap items-center justify-between gap-2">
                            <span className="text-xs text-muted">{t('interview.questionSource', { source: sourceLabel(q.source, t) })}</span>
                            <button
                              type="button"
                              className="btn-soft text-xs"
                              onClick={() => handlePracticeWithVoice(q.question)}
                            >
                              {t('interview.practiceWithVoice')}
                            </button>
                          </div>
                        </li>
                      ))}
                    </ul>
                  </div>
                ))}
              </div>
            )}
          </section>

          <section className="min-w-0 space-y-6">
            {reviewSummary && (
              <div className="card p-5" aria-labelledby="recruiter-brief">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <h2 id="recruiter-brief" className="text-lg font-semibold text-ink">{t('interview.recruiterReviewBrief')}</h2>
                  <div className="flex flex-wrap items-center gap-2">
                    <span
                      className="inline-flex items-center rounded-full px-2.5 py-0.5 text-xs font-semibold"
                      style={verdictStyle(reviewSummary.verdict)}
                    >
                      {t('interview.verdictLabel', { verdict: reviewSummary.verdict })}
                    </span>
                    <span
                      className="inline-flex items-center rounded-full border border-border px-2.5 py-0.5 text-xs font-semibold text-ink"
                      style={{ background: 'var(--color-surface-muted)' }}
                    >
                      {t('interview.trustScoreLabel', { score: Math.round(reviewSummary.trustScore) })}
                    </span>
                  </div>
                </div>
                {reviewSummary.summary && <p className="mt-2 text-sm text-body">{reviewSummary.summary}</p>}
                {reviewSummary.whyMe.length > 0 && (
                  <div className="mt-3">
                    <h3 className="text-xs font-semibold uppercase tracking-wide text-muted">{t('interview.whyMe')}</h3>
                    <ul className="mt-1.5 list-disc space-y-1 ps-5 text-sm">
                      {reviewSummary.whyMe.map((point, idx) => <li key={`${point}-${idx}`}>{point}</li>)}
                    </ul>
                  </div>
                )}
              </div>
            )}

            {concerns.length > 0 && (
              <div className="card p-5" aria-labelledby="concern-drills">
                <h2 id="concern-drills" className="text-lg font-semibold text-ink">{t('interview.concernDrills')}</h2>
                <ul className="mt-3 space-y-3">
                  {concerns.map((c, idx) => (
                    <li
                      key={`${c.area}-${idx}`}
                      className="rounded-lg border border-border p-3 text-sm"
                      style={{ background: 'var(--color-surface-muted)' }}
                    >
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <strong className="text-ink">{c.area}</strong>
                        <span
                          className="inline-flex items-center rounded-full px-2 py-0.5 text-[11px] font-semibold uppercase"
                          style={severityStyle(c.severity)}
                        >
                          {c.severity}
                        </span>
                      </div>
                      <p className="mt-1 text-body">{c.detail}</p>
                      <p className="mt-1.5 text-body">
                        <strong className="text-ink">{t('interview.defenseStrategy')}</strong> {c.defenseStrategy}
                      </p>
                    </li>
                  ))}
                </ul>
              </div>
            )}

            {prep.data.companyResearch ? <div className="card p-5"><h2 className="text-lg font-semibold text-ink">{t('interview.companyResearch')}</h2><p className="mt-2 whitespace-pre-wrap text-sm">{prep.data.companyResearch}</p></div> : null}
            <div className="card p-5"><h2 className="text-lg font-semibold text-ink">{t('interview.questionsToAsk')}</h2><ul className="mt-2 list-disc space-y-1 ps-5 text-sm">{prep.data.questionsToAsk.map((q, i) => <li key={i}>{q}</li>)}</ul></div>
            <div className="card p-5"><h2 className="text-lg font-semibold text-ink">{t('interview.checklistHeading')}</h2>
              <PersistentChecklist key={applicationId} applicationId={applicationId} items={prep.data.checklist} />
            </div>
          </section>
        </div>
      ) : applicationId ? <p role="status" className="mt-6">{t('interview.loadingPrep')}</p>
        : <div className="mt-6"><EmptyState title={t('interview.noPrepTitle')} body={t('interview.noPrepBody')} action={<Link to="/applications" className="btn-primary">{t('interview.viewApplications')}</Link>} /></div>}
      <section className="card mt-6 p-5" aria-labelledby="voice">
        <h2 id="voice" ref={voiceHeadingRef} tabIndex={-1} className="text-lg font-semibold text-ink">{t('interview.voicePractice')}</h2>
        {/* The recorder renders only when the backend reports a working
            pipeline (GET /api/v1/voice/status ready=true). Until a
            speech-to-text key is configured, VoicePractice shows the
            honest coming-soon note instead — never a fake score. */}
        <VoicePractice
          applicationId={applicationId}
          questions={prep.data ? prep.data.questions.map((q) => q.question) : []}
          question={selectedVoiceQuestion}
          onSelectQuestion={setSelectedVoiceQuestion}
          selectRef={voiceSelectRef}
        />
      </section>
    </div>
  );
}
