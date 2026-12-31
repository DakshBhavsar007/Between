import React, { useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'react-hot-toast';
import {
  Mail,
  Eye,
  Send,
  History,
  FileEdit,
  RotateCcw,
  HardDrive,
  AlertTriangle,
  CheckCircle2,
  FlaskConical,
  Save,
  Search,
  Plus,
  X,
  ChevronLeft,
  ChevronRight,
  ShieldAlert,
  RefreshCw,
  Link2,
  KeyRound,
  Lock,
} from 'lucide-react';
import { adminRecruitmentAPI } from '../../lib/api';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;
const SLUG_RE = /^[a-z0-9][a-z0-9_-]{1,62}$/;
const TOKEN_URL_RE = /(?:[?&]token=|\/test\/entry\?)/i;
const ASSESSMENT_TEMPLATE_SLUGS = new Set(['aptitude', 'coding', 'ai_interview']);
const PAGE_SIZE = 25;

const TEMPLATE_TYPE_OPTIONS = [
  { value: 'aptitude', label: 'Aptitude / MCQ' },
  { value: 'coding', label: 'Technical / Coding' },
  { value: 'ai_interview', label: 'AI Interview' },
  { value: 'human_interview', label: 'Human Interview' },
  { value: 'shortlisting', label: 'Shortlisting' },
  { value: 'offer', label: 'Offer' },
  { value: 'rejection', label: 'Rejection' },
  { value: 'custom', label: 'Custom' },
];

const TRANSIENT_TEMPLATE_FIELDS = new Set([
  'action_url',
  'custom_message',
  'interview_datetime',
  'joining_date',
  'token_expires_at',
  'assessment_name',
  'round_name',
  'instructions',
]);

function roundTypeToTemplateSlug(roundType) {
  const rt = String(roundType || '').trim().toLowerCase();
  if (rt === 'mcq' || rt === 'aptitude') return 'aptitude';
  if (rt === 'coding') return 'coding';
  if (rt === 'interview' || rt === 'ai_interview') return 'ai_interview';
  if (rt === 'human_interview') return 'human_interview';
  return 'custom';
}

function formatExpiryDisplay(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return String(iso);
  }
}

function formatProctoringRequirements(policy, roundType) {
  if (String(roundType || '').toLowerCase() === 'human_interview') {
    return 'Camera and microphone are needed for the live video call; continuous exam recording and GPS/location tracking are not used for human interviews.';
  }
  const p = policy && typeof policy === 'object' ? policy : {};
  const parts = [];
  if (p.require_camera !== false) parts.push('camera');
  if (p.require_microphone !== false) parts.push('microphone');
  const locMode = String(p.location_mode || 'required_gps').toLowerCase();
  if (locMode === 'required_gps') {
    parts.push('required GPS/location verification');
  } else if (locMode === 'optional_gps') {
    parts.push('optional GPS/location verification');
  } else if (locMode === 'coarse_ip') {
    parts.push('coarse IP region check');
  }
  const retention = Number(p.retention_days) > 0 ? Number(p.retention_days) : 30;
  const reqText = parts.length > 0 ? parts.join(', ') : 'standard assessment integrity checks';
  return `Active ${reqText} are required. Recordings and location checks are retained per policy (${retention} days) and reviewed only by authorized human hiring reviewers — never used for automated rejection.`;
}

function generateIdempotencyKey() {
  if (typeof crypto !== 'undefined' && typeof crypto.randomUUID === 'function') {
    return `mail-${crypto.randomUUID()}`;
  }
  return `mail-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

export function parseRecipientsClient(rawText = '') {
  const lines = rawText
    .split(/[\r\n,;]+/)
    .map((l) => l.trim())
    .filter(Boolean);
  const seen = new Set();
  const valid = [];
  const duplicates = [];
  const invalid = [];

  for (const item of lines) {
    const m = item.match(/^([^<]+)<([^>]+)>$/);
    const name = m ? m[1].trim().replace(/^"|"$/g, '') : '';
    const email = (m ? m[2] : item).trim().toLowerCase();
    if (!EMAIL_RE.test(email)) {
      invalid.push(item);
      continue;
    }
    if (seen.has(email)) {
      duplicates.push(email);
      continue;
    }
    seen.add(email);
    valid.push({ name, email });
  }
  return { total: lines.length, valid, duplicates, invalid };
}

function StatusBadge({ status }) {
  const styles = {
    draft: 'bg-slate-500/10 text-slate-600 dark:text-zinc-300 border-slate-500/20',
    sent: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/20',
    test: 'bg-blue-500/10 text-blue-700 dark:text-blue-400 border-blue-500/20',
    unknown: 'bg-amber-500/15 text-amber-800 dark:text-amber-300 border-amber-500/30',
    blocked: 'bg-orange-500/15 text-orange-800 dark:text-orange-300 border-orange-500/30',
    blocked_unknown_delivery: 'bg-orange-500/15 text-orange-800 dark:text-orange-300 border-orange-500/30',
    queued: 'bg-slate-500/10 text-slate-700 dark:text-zinc-300 border-slate-500/20',
    invited: 'bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 border-indigo-500/20',
    started: 'bg-cyan-500/10 text-cyan-700 dark:text-cyan-300 border-cyan-500/20',
    in_progress: 'bg-cyan-500/10 text-cyan-700 dark:text-cyan-300 border-cyan-500/20',
    completed: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/20',
    submitted: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-400 border-emerald-500/20',
    expired: 'bg-amber-500/10 text-amber-700 dark:text-amber-300 border-amber-500/20',
    revoked: 'bg-rose-500/10 text-rose-700 dark:text-rose-300 border-rose-500/20',
    skipped: 'bg-zinc-500/10 text-zinc-600 dark:text-zinc-400 border-zinc-500/20',
    missing: 'bg-zinc-500/10 text-zinc-600 dark:text-zinc-400 border-zinc-500/20',
    failed: 'bg-red-500/10 text-red-600 dark:text-red-400 border-red-500/20',
  };
  const labels = {
    blocked_unknown_delivery: 'blocked',
    in_progress: 'started',
    submitted: 'completed',
  };
  const norm = String(status || 'failed').toLowerCase();
  return (
    <span
      className={`inline-flex px-2 py-0.5 rounded-full text-[10px] font-bold uppercase border ${
        styles[norm] || styles.failed
      }`}
    >
      {labels[norm] || norm.replace(/_/g, ' ')}
    </span>
  );
}

export default function AdminMailStudioTab({
  adminToken,
  prefillCandidate = null,
  onPrefillConsumed = null,
}) {
  const [subTab, setSubTab] = useState('compose'); // compose | templates | history
  const [templates, setTemplates] = useState([]);
  const [selectedSlug, setSelectedSlug] = useState('aptitude');
  const [storageInfo, setStorageInfo] = useState(null);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState('');

  // Compose state
  const [subject, setSubject] = useState('');
  const [bodyHtml, setBodyHtml] = useState('');
  const [bodyText, setBodyText] = useState('');
  const [variables, setVariables] = useState({
    role_title: 'Full Stack Developer Intern',
    company_name: 'Between',
    assessment_name: 'Aptitude Assessment',
    round_name: 'Aptitude / MCQ Round',
    instructions: 'Complete the assessment in one uninterrupted sitting using a desktop or laptop with a stable internet connection.',
    token_expires_at: '',
    proctoring_requirements: 'Active camera, microphone, and required GPS/location verification are needed during this assessment.',
    location: 'Remote',
    stipend: '₹10,000/month',
    duration_minutes: '30',
    question_count: '30',
    passing_score: '50',
    deadline: 'Before your invitation link expires',
    action_label: 'Start Aptitude Test',
    action_url: '',
    meeting_url: '',
    interview_datetime: '',
    joining_date: '',
    custom_message: '',
    contact_email: 'support@between.indevs.in',
  });
  const [recipientsText, setRecipientsText] = useState('');
  const [linkedContext, setLinkedContext] = useState(null); // { candidate_id, session_id, email, name }
  // Per-recipient invitation batch strictly held in React memory (never localStorage/sessionStorage)
  const [inviteBatch, setInviteBatch] = useState(null);
  const [previewRowKey, setPreviewRowKey] = useState('');
  const [testEmail, setTestEmail] = useState('');
  const [previewData, setPreviewData] = useState(null);
  const [previewSnapshotKey, setPreviewSnapshotKey] = useState('');
  const [previewError, setPreviewError] = useState('');
  const [previewing, setPreviewing] = useState(false);
  const [sendingTest, setSendingTest] = useState(false);
  const [sendingBulk, setSendingBulk] = useState(false);
  const [savingTpl, setSavingTpl] = useState(false);
  const [lastReport, setLastReport] = useState(null);

  // Confirmation modal state
  const [confirmOpen, setConfirmOpen] = useState(false);
  const [pendingIdempotencyKey, setPendingIdempotencyKey] = useState('');
  const lastSendPayloadKeyRef = useRef('');

  // Create template modal state
  const [createOpen, setCreateOpen] = useState(false);
  const [createError, setCreateError] = useState('');
  const [creatingTpl, setCreatingTpl] = useState(false);
  const [newTemplate, setNewTemplate] = useState({
    slug: '',
    name: '',
    template_type: 'custom',
    subject_template: 'Update from {{company_name}} — {{role_title}}',
    body_html_template: '<p>Hi <strong>{{candidate_name}}</strong>,</p>\n<p>{{custom_message}}</p>',
    body_text_template: 'Hi {{candidate_name}},\n\n{{custom_message}}\n\n— {{company_name}}',
  });

  // History state
  const [historyItems, setHistoryItems] = useState([]);
  const [historyTotal, setHistoryTotal] = useState(0);
  const [historyPage, setHistoryPage] = useState(1);
  const [historySearch, setHistorySearch] = useState('');
  const [historyRecipient, setHistoryRecipient] = useState('');
  const [historyCandidateId, setHistoryCandidateId] = useState('');
  const [historySessionId, setHistorySessionId] = useState('');
  const [historyRoundId, setHistoryRoundId] = useState('');
  const [historyTemplateType, setHistoryTemplateType] = useState('');
  const [historyStatus, setHistoryStatus] = useState('');
  const [historyIncludeTests, setHistoryIncludeTests] = useState(true);
  const [historyError, setHistoryError] = useState('');
  const [loadingHistory, setLoadingHistory] = useState(false);

  // Reconcile modal state
  const [reconcileTarget, setReconcileTarget] = useState(null);
  const [reconcileResolution, setReconcileResolution] = useState('mark_failed_for_retry');
  const [reconcileReason, setReconcileReason] = useState('');
  const [reconcileError, setReconcileError] = useState('');
  const [reconciling, setReconciling] = useState(false);

  const selectedTemplate = useMemo(
    () => templates.find((t) => t.slug === selectedSlug) || templates[0] || null,
    [templates, selectedSlug]
  );

  const parsedRecipients = useMemo(
    () => parseRecipientsClient(recipientsText),
    [recipientsText]
  );

  const activeCtaUrl = useMemo(
    () =>
      selectedSlug === 'human_interview'
        ? (variables.meeting_url || variables.action_url || '').trim()
        : (variables.action_url || variables.meeting_url || '').trim(),
    [selectedSlug, variables.meeting_url, variables.action_url]
  );

  const activeLinkForSend = useMemo(() => {
    if (inviteBatch) return null;
    if (!linkedContext || parsedRecipients.valid.length !== 1) return null;
    const onlyEmail = parsedRecipients.valid[0].email;
    if (linkedContext.email && onlyEmail !== linkedContext.email.toLowerCase()) return null;
    return linkedContext;
  }, [inviteBatch, linkedContext, parsedRecipients.valid]);

  const sendableBatchItems = useMemo(() => {
    if (!inviteBatch?.items) return [];
    return inviteBatch.items.filter(
      (it) => it && it.assessment_url && it.email && EMAIL_RE.test(String(it.email).trim())
    );
  }, [inviteBatch]);

  const isAssessmentTemplate = useMemo(() => {
    const slug = String(selectedSlug || '').toLowerCase();
    const type = String(selectedTemplate?.template_type || '').toLowerCase();
    return ASSESSMENT_TEMPLATE_SLUGS.has(slug) || ASSESSMENT_TEMPLATE_SLUGS.has(type);
  }, [selectedSlug, selectedTemplate]);

  const hasSharedTokenUrlError = useMemo(() => {
    const sharedTextHasToken =
      TOKEN_URL_RE.test(subject) ||
      TOKEN_URL_RE.test(bodyHtml) ||
      TOKEN_URL_RE.test(bodyText);
    if (inviteBatch) {
      return inviteBatch.items.length > 1 && sharedTextHasToken;
    }
    return (
      parsedRecipients.valid.length > 1 &&
      (sharedTextHasToken || TOKEN_URL_RE.test(activeCtaUrl))
    );
  }, [inviteBatch, parsedRecipients.valid.length, activeCtaUrl, subject, bodyHtml, bodyText]);

  const missingAssessmentUrlError = useMemo(() => {
    if (!isAssessmentTemplate) return false;
    if (inviteBatch) {
      return sendableBatchItems.length === 0;
    }
    return !activeCtaUrl;
  }, [isAssessmentTemplate, inviteBatch, sendableBatchItems.length, activeCtaUrl]);

  const sendBlockReason = useMemo(() => {
    if (hasSharedTokenUrlError) {
      return 'Blocked: A personal assessment token URL (?token= or /test/entry?) cannot be shared across multiple recipients. Use per-recipient invitation batch mode from the Pipeline tab.';
    }
    if (inviteBatch && sendableBatchItems.length === 0) {
      return 'Blocked: None of the selected invitations have an issuable one-time link (they may already be issued, locked, or in progress).';
    }
    if (!inviteBatch && missingAssessmentUrlError) {
      return 'Blocked: Assessment templates (Aptitude, Coding, AI Interview) require a valid assessment link URL before sending.';
    }
    return '';
  }, [hasSharedTokenUrlError, inviteBatch, sendableBatchItems.length, missingAssessmentUrlError]);

  const effectiveRecipientCount = inviteBatch ? sendableBatchItems.length : parsedRecipients.valid.length;

  const currentComposeSnapshotKey = useMemo(
    () =>
      JSON.stringify({
        selectedSlug,
        subject,
        bodyHtml,
        bodyText,
        variables,
        activeCtaUrl,
        previewRowKey,
      }),
    [selectedSlug, subject, bodyHtml, bodyText, variables, activeCtaUrl, previewRowKey]
  );

  const previewIsCurrent = Boolean(previewData?.html) && previewSnapshotKey === currentComposeSnapshotKey;

  const applyTemplateToEditor = (tpl, options = {}) => {
    if (!tpl) return;
    setSelectedSlug(tpl.slug);
    setSubject(tpl.subject_template || '');
    setBodyHtml(tpl.body_html_template || '');
    setBodyText(tpl.body_text_template || '');
    const defs = tpl.default_values || {};
    setVariables((prev) => ({
      ...prev,
      role_title: defs.role_title ?? prev.role_title,
      company_name: defs.company_name ?? 'Between',
      assessment_name: defs.assessment_name ?? prev.assessment_name,
      round_name: defs.round_name ?? prev.round_name,
      instructions: defs.instructions ?? prev.instructions,
      token_expires_at: defs.token_expires_at ?? '',
      proctoring_requirements: defs.proctoring_requirements ?? prev.proctoring_requirements,
      location: defs.location ?? prev.location,
      stipend: defs.stipend ?? prev.stipend,
      duration_minutes: defs.duration_minutes ?? prev.duration_minutes,
      question_count: defs.question_count ?? prev.question_count,
      passing_score: defs.passing_score ?? prev.passing_score,
      deadline: defs.deadline ?? 'Before your invitation link expires',
      action_label: defs.action_label ?? '',
      // Clear stale per-candidate action_url unless explicitly supplied by prefill
      action_url: options.actionUrl !== undefined ? options.actionUrl : '',
      meeting_url: options.meetingUrl !== undefined ? options.meetingUrl : (defs.meeting_url ?? ''),
      interview_datetime: '',
      joining_date: '',
      custom_message: defs.custom_message ?? '',
      contact_email: defs.contact_email ?? 'support@between.indevs.in',
    }));
    setPreviewData(null);
    setPreviewSnapshotKey('');
    setPreviewRowKey('');
    setPreviewError('');
    setLastReport(null);
    setPendingIdempotencyKey('');
    lastSendPayloadKeyRef.current = '';
  };

  const loadInitial = async () => {
    setLoading(true);
    setLoadError('');
    try {
      const [tplRes, statusRes] = await Promise.all([
        adminRecruitmentAPI.getTemplates(adminToken),
        adminRecruitmentAPI.getStorageStatus(adminToken).catch(() => null),
      ]);
      const list = tplRes?.templates || [];
      setTemplates(list);
      if (list.length > 0 && !prefillCandidate) {
        const preferred = list.find((t) => t.slug === 'aptitude') || list[0];
        applyTemplateToEditor(preferred);
      }
      if (statusRes) setStorageInfo(statusRes);
    } catch (err) {
      const msg = err.message || 'Failed to load recruitment templates';
      setLoadError(msg);
      toast.error(msg);
    } finally {
      setLoading(false);
    }
  };

  const loadHistory = async (pageOverride = null, overrides = null) => {
    const targetPage = pageOverride ?? historyPage;
    const searchVal = overrides?.search !== undefined ? overrides.search : historySearch;
    const recipientVal = overrides?.recipient !== undefined ? overrides.recipient : historyRecipient;
    const candIdVal = overrides?.candidateId !== undefined ? overrides.candidateId : historyCandidateId;
    const sessionIdVal = overrides?.sessionId !== undefined ? overrides.sessionId : historySessionId;
    const roundIdVal = overrides?.roundId !== undefined ? overrides.roundId : historyRoundId;
    const tplTypeVal = overrides?.templateType !== undefined ? overrides.templateType : historyTemplateType;
    const statusVal = overrides?.status !== undefined ? overrides.status : historyStatus;
    const includeTestsVal = overrides?.includeTests !== undefined ? overrides.includeTests : historyIncludeTests;

    setLoadingHistory(true);
    setHistoryError('');
    try {
      const params = {
        page: String(targetPage),
        page_size: String(PAGE_SIZE),
        include_tests: includeTestsVal ? 'true' : 'false',
      };
      if (searchVal.trim()) params.q = searchVal.trim();
      if (recipientVal.trim()) params.recipient_email = recipientVal.trim().toLowerCase();
      if (candIdVal.trim()) params.candidate_id = candIdVal.trim();
      if (sessionIdVal.trim()) params.session_id = sessionIdVal.trim();
      if (roundIdVal.trim()) params.round_id = roundIdVal.trim();
      if (tplTypeVal) params.template_type = tplTypeVal;
      if (statusVal) params.status = statusVal;
      const res = await adminRecruitmentAPI.getHistory(params, adminToken);
      setHistoryItems(res?.items || []);
      setHistoryTotal(res?.total || 0);
      setHistoryPage(res?.page || targetPage);
    } catch (err) {
      const msg = err.message || 'Failed to load email history';
      setHistoryError(msg);
      toast.error(msg);
    } finally {
      setLoadingHistory(false);
    }
  };

  useEffect(() => {
    loadInitial();
    // Wipe any one-time invitation links from memory on unmount.
    return () => {
      setInviteBatch(null);
    };
  }, []);

  useEffect(() => {
    if (!prefillCandidate || templates.length === 0) return;

    if (
      prefillCandidate.mode === 'bulk_invites' ||
      prefillCandidate.mode === 'single_invite'
    ) {
      const rawItems =
        prefillCandidate.mode === 'single_invite'
          ? Array.isArray(prefillCandidate.items)
            ? prefillCandidate.items
            : [prefillCandidate.item || prefillCandidate]
          : Array.isArray(prefillCandidate.items)
          ? prefillCandidate.items
          : [];
      const firstItem = rawItems[0] || {};
      const sessionMeta = prefillCandidate.session || {};
      const roundMeta = prefillCandidate.round || {};
      const targetSlug =
        prefillCandidate.recommended_email_template ||
        roundTypeToTemplateSlug(roundMeta.round_type || firstItem.round_type);
      const matched =
        templates.find((t) => t.slug === targetSlug) ||
        templates.find((t) => t.slug === 'aptitude') ||
        templates[0];
      if (matched) {
        // Keep shared action_url blank so one candidate's token can never bleed into another.
        applyTemplateToEditor(matched, { actionUrl: '' });
      }
      const normalizedItems = rawItems.map((it) => ({
        candidate_id: it.candidate_id || it.id || null,
        name: it.name || it.candidate_name || '',
        email: String(it.email || it.candidate_email || it.normalized_email || '').trim().toLowerCase(),
        attempt_id: it.attempt_id || null,
        round_id: it.round_id || roundMeta.id || null,
        round_name: it.round_name || roundMeta.name || '',
        round_type: it.round_type || roundMeta.round_type || '',
        token_prefix: it.token_prefix || '',
        token_expires_at: it.token_expires_at || null,
        invitation_status: it.invitation_status || 'draft',
        already_issued: Boolean(it.already_issued),
        rotated: Boolean(it.rotated),
        skipped_reason: it.skipped_reason || '',
        assessment_url: it.assessment_url || it.action_url || '',
        duration_minutes: it.duration_minutes ?? roundMeta.time_limit_minutes ?? '',
        question_count: it.question_count ?? roundMeta.question_count ?? '',
        passing_score: it.passing_score ?? roundMeta.passing_score ?? '',
        instructions: it.instructions ?? roundMeta.instructions ?? '',
        proctoring_policy: it.proctoring_policy || roundMeta.proctoring_policy || null,
      }));
      setInviteBatch({
        mode: prefillCandidate.mode,
        session: sessionMeta,
        round: roundMeta,
        items: normalizedItems,
      });
      setRecipientsText('');
      setLinkedContext(null);
      setVariables((prev) => ({
        ...prev,
        role_title: sessionMeta.job_title || prev.role_title,
        company_name: sessionMeta.company_name || prev.company_name,
        location: sessionMeta.work_location || prev.location,
        stipend: sessionMeta.stipend_display || prev.stipend,
        assessment_name: roundMeta.name || firstItem.round_name || prev.assessment_name,
        round_name: roundMeta.name || firstItem.round_name || prev.round_name,
        duration_minutes: String(roundMeta.time_limit_minutes ?? firstItem.duration_minutes ?? prev.duration_minutes),
        question_count: String(roundMeta.question_count ?? firstItem.question_count ?? prev.question_count),
        passing_score: String(roundMeta.passing_score ?? firstItem.passing_score ?? prev.passing_score),
        instructions: roundMeta.instructions || firstItem.instructions || prev.instructions,
        token_expires_at:
          normalizedItems.length === 1 && normalizedItems[0].token_expires_at
            ? formatExpiryDisplay(normalizedItems[0].token_expires_at)
            : '',
        deadline:
          normalizedItems.length === 1 && normalizedItems[0].token_expires_at
            ? `Expires ${formatExpiryDisplay(normalizedItems[0].token_expires_at)}`
            : 'Before your personal invitation expiry timestamp',
        proctoring_requirements: formatProctoringRequirements(
          roundMeta.proctoring_policy || firstItem.proctoring_policy,
          roundMeta.round_type || firstItem.round_type
        ),
        action_url: '',
      }));
      setSubTab('compose');
      if (typeof onPrefillConsumed === 'function') {
        onPrefillConsumed();
      }
      return;
    }

    setInviteBatch(null);
    const targetSlug = prefillCandidate.recommended_email_template || 'custom';
    const matched =
      templates.find((t) => t.slug === targetSlug) ||
      templates.find((t) => t.slug === 'custom') ||
      templates[0];
    if (matched) {
      applyTemplateToEditor(matched, {
        actionUrl: prefillCandidate.action_url || '',
        meetingUrl: prefillCandidate.meeting_url !== undefined ? prefillCandidate.meeting_url : undefined,
      });
    }
    const email = (prefillCandidate.normalized_email || prefillCandidate.email || '').trim().toLowerCase();
    const displayRecipient = prefillCandidate.name ? `${prefillCandidate.name} <${email}>` : email;
    setRecipientsText(displayRecipient);
    setLinkedContext({
      candidate_id: prefillCandidate.id || prefillCandidate.candidate_id || null,
      session_id: prefillCandidate.session_id || null,
      name: prefillCandidate.name || '',
      email,
    });
    setVariables((prev) => ({
      ...prev,
      role_title: prefillCandidate.job_title || prev.role_title,
      company_name: prefillCandidate.company_name || prev.company_name,
      location: prefillCandidate.session_work_location || prefillCandidate.location || prev.location,
      stipend: prefillCandidate.session_stipend_display || prev.stipend,
    }));
    setSubTab('compose');
    if (typeof onPrefillConsumed === 'function') {
      onPrefillConsumed();
    }
  }, [prefillCandidate, templates.length]);

  useEffect(() => {
    if (subTab === 'history') {
      loadHistory(1);
    }
  }, [subTab, historyStatus, historyTemplateType, historyIncludeTests]);

  useEffect(() => {
    const onKeyDown = (e) => {
      if (e.key !== 'Escape') return;
      if (confirmOpen && !sendingBulk) setConfirmOpen(false);
      if (createOpen && !creatingTpl) setCreateOpen(false);
      if (reconcileTarget && !reconciling) setReconcileTarget(null);
    };
    window.addEventListener('keydown', onKeyDown);
    return () => window.removeEventListener('keydown', onKeyDown);
  }, [confirmOpen, sendingBulk, createOpen, creatingTpl, reconcileTarget, reconciling]);

  const buildBatchItemVariables = (it) => ({
    ...variables,
    candidate_name: it.name || it.email,
    assessment_name: it.round_name || inviteBatch?.round?.name || variables.assessment_name,
    round_name: it.round_name || inviteBatch?.round?.name || variables.round_name,
    duration_minutes: String(it.duration_minutes ?? variables.duration_minutes ?? ''),
    question_count: String(it.question_count ?? variables.question_count ?? ''),
    passing_score: String(it.passing_score ?? variables.passing_score ?? ''),
    instructions: it.instructions || variables.instructions || '',
    token_expires_at: it.token_expires_at ? formatExpiryDisplay(it.token_expires_at) : '',
    deadline: it.token_expires_at
      ? `Expires ${formatExpiryDisplay(it.token_expires_at)}`
      : variables.deadline,
    proctoring_requirements: formatProctoringRequirements(
      it.proctoring_policy || inviteBatch?.round?.proctoring_policy,
      it.round_type || inviteBatch?.round?.round_type
    ),
    action_url: it.assessment_url || '',
  });

  const handlePreview = async (batchRow = null) => {
    setPreviewing(true);
    setPreviewError('');
    const targetRow =
      batchRow ||
      (inviteBatch && sendableBatchItems.length > 0 ? sendableBatchItems[0] : null);
    const previewVars = targetRow ? buildBatchItemVariables(targetRow) : variables;
    const previewCtaUrl = targetRow ? targetRow.assessment_url || '' : activeCtaUrl;
    const rowKey = targetRow ? String(targetRow.attempt_id || targetRow.candidate_id || targetRow.email) : '';
    try {
      const res = await adminRecruitmentAPI.previewMail(
        {
          template_slug: selectedSlug,
          subject_template: subject,
          body_html_template: bodyHtml,
          body_text_template: bodyText,
          variables: previewVars,
          preview_name: targetRow?.name || undefined,
          cta_label: variables.action_label,
          cta_url: previewCtaUrl,
        },
        adminToken
      );
      setPreviewData(res);
      setPreviewRowKey(rowKey);
      setPreviewSnapshotKey(
        JSON.stringify({
          selectedSlug,
          subject,
          bodyHtml,
          bodyText,
          variables,
          activeCtaUrl,
          previewRowKey: rowKey,
        })
      );
    } catch (err) {
      const msg = err.message || 'Preview failed';
      setPreviewError(msg);
      toast.error(msg);
    } finally {
      setPreviewing(false);
    }
  };

  const handleSendTest = async () => {
    if (!testEmail.trim() || !EMAIL_RE.test(testEmail.trim())) {
      toast.error('Enter a valid test email address.');
      return;
    }
    setSendingTest(true);
    try {
      const res = await adminRecruitmentAPI.sendTestMail(
        {
          template_slug: selectedSlug,
          subject_template: subject,
          body_html_template: bodyHtml,
          body_text_template: bodyText,
          variables: inviteBatch ? { ...variables, action_url: '' } : variables,
          cta_label: variables.action_label,
          cta_url: activeCtaUrl,
          allow_missing_action_url: !activeCtaUrl && isAssessmentTemplate,
          test_email: testEmail.trim(),
        },
        adminToken
      );
      const modeLabel = res.delivery_mode === 'local_mock' ? 'local mock backend' : 'live provider';
      toast.success(`Test email dispatched via ${res.provider} (${modeLabel})`);
      setLastReport({ ...res, isTest: true });
    } catch (err) {
      if (err.data) setLastReport({ ...err.data, isTest: true });
      toast.error(err.message || 'Test email failed');
    } finally {
      setSendingTest(false);
    }
  };

  const handleOpenConfirmModal = () => {
    if (sendBlockReason) {
      toast.error(sendBlockReason);
      return;
    }
    if (effectiveRecipientCount === 0) {
      toast.error('Add at least one valid recipient email.');
      return;
    }
    const payloadKey = JSON.stringify({
      compose: {
        selectedSlug,
        subject,
        bodyHtml,
        bodyText,
        variables,
        activeCtaUrl,
      },
      mode: inviteBatch ? 'items' : 'recipients',
      recipients: inviteBatch
        ? sendableBatchItems.map((r) => `${r.email}:${r.token_prefix}`)
        : parsedRecipients.valid.map((r) => r.email),
      candidate_id: activeLinkForSend?.candidate_id || null,
      session_id: activeLinkForSend?.session_id || inviteBatch?.session?.id || null,
    });
    if (!pendingIdempotencyKey || lastSendPayloadKeyRef.current !== payloadKey) {
      lastSendPayloadKeyRef.current = payloadKey;
      setPendingIdempotencyKey(generateIdempotencyKey());
    }
    setConfirmOpen(true);
  };

  const handleConfirmSend = async () => {
    if (sendBlockReason || effectiveRecipientCount === 0) {
      setConfirmOpen(false);
      return;
    }
    setSendingBulk(true);
    setLastReport(null);
    const batchIdemKey = pendingIdempotencyKey || generateIdempotencyKey();
    const payload = inviteBatch
      ? {
          template_slug: selectedSlug,
          template_type: selectedTemplate?.template_type || 'custom',
          subject_template: subject,
          body_html_template: bodyHtml,
          body_text_template: bodyText,
          // Keep shared variables/cta_url strictly token-free in batch mode.
          variables: { ...variables, action_url: '' },
          cta_label: variables.action_label,
          cta_url: '',
          items: sendableBatchItems.map((it) => ({
            email: it.email,
            name: it.name,
            candidate_id: it.candidate_id || undefined,
            session_id: inviteBatch.session?.id || undefined,
            round_id: it.round_id || inviteBatch.round?.id || undefined,
            attempt_id: it.attempt_id || undefined,
            cta_url: it.assessment_url,
            cta_label: variables.action_label,
            variables: buildBatchItemVariables(it),
            idempotency_key: `${batchIdemKey}-${it.attempt_id || it.email}`.slice(0, 128),
          })),
          confirmed: true,
          idempotency_key: batchIdemKey,
        }
      : {
          template_slug: selectedSlug,
          template_type: selectedTemplate?.template_type || 'custom',
          subject_template: subject,
          body_html_template: bodyHtml,
          body_text_template: bodyText,
          variables,
          cta_label: variables.action_label,
          cta_url: activeCtaUrl,
          recipients: parsedRecipients.valid,
          confirmed: true,
          idempotency_key: batchIdemKey,
        };
    if (!inviteBatch && activeLinkForSend?.candidate_id) payload.candidate_id = activeLinkForSend.candidate_id;
    if (!inviteBatch && activeLinkForSend?.session_id) payload.session_id = activeLinkForSend.session_id;

    try {
      const res = await adminRecruitmentAPI.sendMail(payload, adminToken);
      setLastReport(res);
      setConfirmOpen(false);
      setPendingIdempotencyKey('');
      lastSendPayloadKeyRef.current = '';
      if (inviteBatch) {
        // Clear raw one-time assessment URLs from React memory right after dispatch.
        setInviteBatch(null);
        setPreviewRowKey('');
      }
      if (res.partial_failure) {
        toast.error(
          `Sent ${res.sent_count}, failed ${res.failed_count}, unknown ${res.unknown_count || 0}, blocked ${res.blocked_count || 0}. Review rows below.`
        );
      } else {
        toast.success(`Sent ${res.sent_count} email(s) successfully!`);
      }
    } catch (err) {
      if (err.data) setLastReport(err.data);
      setConfirmOpen(false);
      // Keep pendingIdempotencyKey only on ambiguous/network failures so retrying stays idempotent
      if (err.status && err.status >= 400 && err.status < 500) {
        setPendingIdempotencyKey('');
        lastSendPayloadKeyRef.current = '';
      }
      toast.error(err.message || 'Bulk email send failed');
    } finally {
      setSendingBulk(false);
    }
  };

  const handleSaveTemplate = async () => {
    if (!selectedSlug) return;
    setSavingTpl(true);
    try {
      const cleanDefaults = Object.fromEntries(
        Object.entries(variables).filter(([k]) => !TRANSIENT_TEMPLATE_FIELDS.has(k))
      );
      const updated = await adminRecruitmentAPI.updateTemplate(
        selectedSlug,
        {
          subject_template: subject,
          body_html_template: bodyHtml,
          body_text_template: bodyText,
          default_values: cleanDefaults,
        },
        adminToken
      );
      setTemplates((prev) => prev.map((t) => (t.slug === updated.slug ? updated : t)));
      toast.success(`Saved template "${updated.name}" (per-candidate fields excluded)`);
    } catch (err) {
      toast.error(err.message || 'Failed to save template');
    } finally {
      setSavingTpl(false);
    }
  };

  const handleResetTemplate = async () => {
    if (!selectedSlug) return;
    setSavingTpl(true);
    try {
      const reset = await adminRecruitmentAPI.resetTemplate(selectedSlug, adminToken);
      setTemplates((prev) => prev.map((t) => (t.slug === reset.slug ? reset : t)));
      applyTemplateToEditor(reset);
      toast.success('Template restored to system default');
    } catch (err) {
      toast.error(err.message || 'Failed to reset template');
    } finally {
      setSavingTpl(false);
    }
  };

  const handleCreateTemplate = async (e) => {
    e.preventDefault();
    setCreateError('');
    const slug = newTemplate.slug.trim().toLowerCase();
    const name = newTemplate.name.trim();
    const subj = newTemplate.subject_template.trim();
    const html = newTemplate.body_html_template.trim();
    if (!SLUG_RE.test(slug)) {
      setCreateError('Slug must be 2–63 lowercase letters, digits, hyphens, or underscores.');
      return;
    }
    if (!name || !subj || !html) {
      setCreateError('Name, subject template, and HTML body template are required.');
      return;
    }
    setCreatingTpl(true);
    try {
      const created = await adminRecruitmentAPI.createTemplate(
        {
          slug,
          name,
          template_type: newTemplate.template_type,
          subject_template: subj,
          body_html_template: html,
          body_text_template: newTemplate.body_text_template.trim(),
          default_values: {
            company_name: 'Between',
            contact_email: 'support@between.indevs.in',
          },
        },
        adminToken
      );
      setTemplates((prev) => [...prev, created]);
      applyTemplateToEditor(created);
      setSubTab('templates');
      setCreateOpen(false);
      setNewTemplate({
        slug: '',
        name: '',
        template_type: 'custom',
        subject_template: 'Update from {{company_name}} — {{role_title}}',
        body_html_template: '<p>Hi <strong>{{candidate_name}}</strong>,</p>\n<p>{{custom_message}}</p>',
        body_text_template: 'Hi {{candidate_name}},\n\n{{custom_message}}\n\n— {{company_name}}',
      });
      toast.success(`Created template "${created.name}"`);
    } catch (err) {
      setCreateError(err.message || 'Failed to create template');
    } finally {
      setCreatingTpl(false);
    }
  };

  const handleOpenReconcile = (logRow) => {
    setReconcileTarget(logRow);
    setReconcileResolution('mark_failed_for_retry');
    setReconcileReason('');
    setReconcileError('');
  };

  const handleSubmitReconcile = async (e) => {
    e.preventDefault();
    if (!reconcileTarget) return;
    const cleanReason = reconcileReason.trim();
    if (cleanReason.length < 5) {
      setReconcileError('Please enter a reason of at least 5 characters.');
      return;
    }
    if (typeof adminRecruitmentAPI?.reconcileLog !== 'function') {
      setReconcileError('Reconcile API client method (adminRecruitmentAPI.reconcileLog) is not configured.');
      return;
    }
    setReconciling(true);
    setReconcileError('');
    try {
      await adminRecruitmentAPI.reconcileLog(
        reconcileTarget.id,
        {
          resolution: reconcileResolution,
          reason: cleanReason,
        },
        adminToken
      );
      toast.success(
        reconcileResolution === 'mark_sent'
          ? 'Email log reconciled as Sent.'
          : 'Email log reconciled as Failed (safe to retry).'
      );
      setReconcileTarget(null);
      loadHistory(historyPage);
    } catch (err) {
      setReconcileError(err.message || 'Failed to reconcile email log.');
    } finally {
      setReconciling(false);
    }
  };

  const handleResetHistoryFilters = () => {
    const hadSelectChange = Boolean(historyTemplateType || historyStatus || !historyIncludeTests);
    setHistorySearch('');
    setHistoryRecipient('');
    setHistoryCandidateId('');
    setHistorySessionId('');
    setHistoryRoundId('');
    setHistoryTemplateType('');
    setHistoryStatus('');
    setHistoryIncludeTests(true);
    setHistoryPage(1);
    if (!hadSelectChange) {
      loadHistory(1, {
        search: '',
        recipient: '',
        candidateId: '',
        sessionId: '',
        roundId: '',
        templateType: '',
        status: '',
        includeTests: true,
      });
    }
  };

  const totalPages = Math.max(1, Math.ceil(historyTotal / PAGE_SIZE));
  const deliveryMode = storageInfo?.delivery_mode || 'unknown';
  const isMockMode = deliveryMode === 'local_mock';
  const rangeStart = historyTotal === 0 ? 0 : (historyPage - 1) * PAGE_SIZE + 1;
  const rangeEnd = Math.min(historyTotal, historyPage * PAGE_SIZE);

  if (loading) {
    return (
      <div className="flex flex-col items-center justify-center py-16 gap-3">
        <div className="w-7 h-7 rounded-full border-2 border-t-blue-500 border-r-transparent border-b-transparent border-l-transparent animate-spin" />
        <p className="text-xs text-slate-500 dark:text-zinc-400">Loading Recruitment Mail Studio...</p>
      </div>
    );
  }

  if (loadError && templates.length === 0) {
    return (
      <div className="p-8 rounded-2xl border border-red-200 dark:border-red-900 bg-red-50/70 dark:bg-red-950/30 text-center space-y-3">
        <AlertTriangle className="w-7 h-7 text-red-500 mx-auto" />
        <p className="text-sm font-semibold text-red-700 dark:text-red-300">{loadError}</p>
        <button
          type="button"
          onClick={loadInitial}
          className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-red-600 hover:bg-red-500 text-white text-xs font-bold"
        >
          <RefreshCw className="w-3.5 h-3.5" />
          Retry
        </button>
      </div>
    );
  }

  return (
    <div className="space-y-6">
      {/* Header & R2 Status Banner */}
      <div className="flex flex-col lg:flex-row lg:items-center justify-between gap-4">
        <div>
          <h3 className="text-base font-bold text-slate-900 dark:text-white flex items-center gap-2">
            <Mail className="w-5 h-5 text-blue-500" />
            <span>Recruitment Mail Studio</span>
          </h3>
          <p className="text-xs text-slate-500 dark:text-zinc-400 mt-0.5">
            Editable templates for all recruitment rounds &bull; Provider:{' '}
            <strong className="font-mono">{storageInfo?.email_provider || 'brevo'}</strong>{' '}
            &bull; Mode:{' '}
            <strong
              className={`font-mono ${
                isMockMode ? 'text-blue-600 dark:text-blue-400' : 'text-amber-600 dark:text-amber-400'
              }`}
            >
              {deliveryMode}
            </strong>{' '}
            &bull; Location default: <strong className="font-mono">required_gps</strong>
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          {storageInfo?.storage && (
            <div
              className={`inline-flex items-center gap-2 px-3 py-1.5 rounded-xl border text-xs font-medium ${
                storageInfo.storage.configured
                  ? 'bg-emerald-50 border-emerald-200 text-emerald-700 dark:bg-emerald-950/40 dark:border-emerald-900 dark:text-emerald-300'
                  : 'bg-amber-50 border-amber-200 text-amber-800 dark:bg-amber-950/40 dark:border-amber-900 dark:text-amber-300'
              }`}
              title={storageInfo.storage.message}
            >
              <HardDrive className="w-3.5 h-3.5 shrink-0" />
              <span>
                R2 Storage: {storageInfo.storage.configured ? 'Configured' : 'Not Configured (Phase 5)'}
              </span>
            </div>
          )}

          <button
            type="button"
            onClick={() => {
              setCreateError('');
              setCreateOpen(true);
            }}
            className="inline-flex items-center gap-1.5 px-3 py-1.5 rounded-xl border border-blue-500/40 text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950/40 text-xs font-bold"
          >
            <Plus className="w-3.5 h-3.5" />
            <span>Create Template</span>
          </button>

          <div className="flex gap-1 p-1 rounded-xl bg-slate-100 dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800">
            {[
              { id: 'compose', label: 'Compose & Send', icon: Send },
              { id: 'templates', label: 'Edit Templates', icon: FileEdit },
              { id: 'history', label: 'History', icon: History },
            ].map(({ id, label, icon: Icon }) => (
              <button
                key={id}
                type="button"
                onClick={() => setSubTab(id)}
                className={`inline-flex items-center gap-1.5 px-3 py-1.5 rounded-lg text-xs transition ${
                  subTab === id
                    ? 'bg-white text-slate-900 dark:bg-zinc-100 dark:text-zinc-950 font-bold shadow-sm'
                    : 'text-slate-600 dark:text-zinc-400 hover:text-slate-900 dark:hover:text-zinc-200 font-medium'
                }`}
              >
                <Icon className="w-3.5 h-3.5" />
                <span>{label}</span>
              </button>
            ))}
          </div>
        </div>
      </div>

      {/* Template Pills */}
      {subTab !== 'history' && (
        <div className="flex flex-wrap gap-2">
          {templates.map((tpl) => (
            <button
              key={tpl.slug}
              type="button"
              onClick={() => applyTemplateToEditor(tpl)}
              className={`px-3 py-1.5 rounded-xl text-xs font-semibold border transition ${
                selectedSlug === tpl.slug
                  ? 'bg-blue-600 text-white border-blue-600 shadow-sm'
                  : 'bg-slate-50 dark:bg-zinc-900 text-slate-700 dark:text-zinc-300 border-slate-200 dark:border-zinc-800 hover:border-blue-400'
              }`}
            >
              {tpl.name}
            </button>
          ))}
        </div>
      )}

      {subTab === 'history' ? (
        <div className="space-y-4">
          {/* History Filters */}
          <div className="p-3.5 rounded-2xl border border-slate-200 dark:border-zinc-800 bg-slate-50/70 dark:bg-zinc-900/50 space-y-3">
            <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-2.5">
              <div className="relative">
                <Search className="w-3.5 h-3.5 absolute left-3 top-2.5 text-slate-400" />
                <input
                  type="text"
                  value={historySearch}
                  onChange={(e) => setHistorySearch(e.target.value)}
                  onKeyDown={(e) => {
                    if (e.key === 'Enter') {
                      setHistoryPage(1);
                      loadHistory(1);
                    }
                  }}
                  placeholder="Search subject, name, sender..."
                  className="w-full pl-8 pr-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-slate-900 dark:text-zinc-100"
                />
              </div>
              <input
                type="text"
                value={historyRecipient}
                onChange={(e) => setHistoryRecipient(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    setHistoryPage(1);
                    loadHistory(1);
                  }
                }}
                placeholder="Exact recipient email"
                className="w-full px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-slate-900 dark:text-zinc-100 font-mono"
              />
              <input
                type="text"
                value={historyCandidateId}
                onChange={(e) => setHistoryCandidateId(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    setHistoryPage(1);
                    loadHistory(1);
                  }
                }}
                placeholder="Candidate UUID"
                className="w-full px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-slate-900 dark:text-zinc-100 font-mono"
              />
              <input
                type="text"
                value={historySessionId}
                onChange={(e) => setHistorySessionId(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    setHistoryPage(1);
                    loadHistory(1);
                  }
                }}
                placeholder="Session UUID"
                className="w-full px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-slate-900 dark:text-zinc-100 font-mono"
              />
              <input
                type="text"
                value={historyRoundId}
                onChange={(e) => setHistoryRoundId(e.target.value)}
                onKeyDown={(e) => {
                  if (e.key === 'Enter') {
                    setHistoryPage(1);
                    loadHistory(1);
                  }
                }}
                placeholder="Round UUID"
                className="w-full px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-slate-900 dark:text-zinc-100 font-mono"
              />
              <select
                value={historyTemplateType}
                onChange={(e) => {
                  setHistoryPage(1);
                  setHistoryTemplateType(e.target.value);
                }}
                className="px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-slate-900 dark:text-zinc-100"
              >
                <option value="">All Template Types</option>
                {TEMPLATE_TYPE_OPTIONS.map((opt) => (
                  <option key={opt.value} value={opt.value}>{opt.label}</option>
                ))}
              </select>
              <select
                value={historyStatus}
                onChange={(e) => {
                  setHistoryPage(1);
                  setHistoryStatus(e.target.value);
                }}
                className="px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-slate-900 dark:text-zinc-100"
              >
                <option value="">All Statuses</option>
                <option value="queued">Queued</option>
                <option value="sent">Sent</option>
                <option value="failed">Failed</option>
                <option value="unknown">Unknown</option>
                <option value="test">Test</option>
              </select>
            </div>

            <div className="flex flex-wrap items-center justify-between gap-3">
              <div className="flex flex-wrap items-center gap-3">
                <label className="inline-flex items-center gap-2 text-xs text-slate-700 dark:text-zinc-300 cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={historyIncludeTests}
                    onChange={(e) => {
                      setHistoryPage(1);
                      setHistoryIncludeTests(e.target.checked);
                    }}
                    className="rounded border-slate-300 text-blue-600 focus:ring-blue-500"
                  />
                  <span>Include test sends</span>
                </label>
                <span className="text-[11px] text-slate-500 dark:text-zinc-400">
                  No open-tracking pixels are used; statuses reflect backend/provider dispatch results only.
                </span>
              </div>
              <div className="flex items-center gap-2">
                <button
                  type="button"
                  onClick={handleResetHistoryFilters}
                  className="px-3 py-1.5 text-xs font-semibold rounded-xl border border-slate-300 dark:border-zinc-700 text-slate-700 dark:text-zinc-300 hover:bg-slate-100 dark:hover:bg-zinc-800"
                >
                  Clear
                </button>
                <button
                  type="button"
                  onClick={() => {
                    setHistoryPage(1);
                    loadHistory(1);
                  }}
                  className="px-4 py-1.5 text-xs font-bold rounded-xl bg-slate-900 dark:bg-zinc-100 text-white dark:text-zinc-950"
                >
                  Apply Filters
                </button>
              </div>
            </div>
          </div>

          {historyError && (
            <div className="p-3 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-xs text-red-700 dark:text-red-300 flex items-center justify-between gap-2">
              <span className="flex items-center gap-1.5">
                <AlertTriangle className="w-4 h-4 shrink-0" />
                {historyError}
              </span>
              <button
                type="button"
                onClick={() => loadHistory(historyPage)}
                className="font-bold underline shrink-0"
              >
                Retry
              </button>
            </div>
          )}

          <div className="overflow-x-auto border border-slate-200 dark:border-zinc-800 rounded-xl">
            <table className="w-full text-left text-xs border-collapse">
              <thead>
                <tr className="bg-slate-100 dark:bg-zinc-900 border-b border-slate-200 dark:border-zinc-800 text-slate-700 dark:text-zinc-300 font-bold">
                  <th className="p-3">Recipient</th>
                  <th className="p-3">Template</th>
                  <th className="p-3">Subject</th>
                  <th className="p-3">Status &amp; Error</th>
                  <th className="p-3">Provider / Request ID</th>
                  <th className="p-3">Sent At</th>
                  <th className="p-3 text-right">Actions</th>
                </tr>
              </thead>
              <tbody>
                {loadingHistory ? (
                  <tr>
                    <td colSpan={7} className="p-8 text-center text-slate-500">Loading history...</td>
                  </tr>
                ) : historyItems.length === 0 ? (
                  <tr>
                    <td colSpan={7} className="p-8 text-center text-slate-500">
                      No recruitment emails match the current filters.
                    </td>
                  </tr>
                ) : (
                  historyItems.map((item) => (
                    <tr key={item.id} className="border-b border-slate-200/70 dark:border-zinc-800/70 align-top">
                      <td className="p-3">
                        <div className="font-semibold text-slate-900 dark:text-zinc-100">{item.recipient_name || '—'}</div>
                        <div className="text-[11px] font-mono text-slate-500">{item.recipient_email}</div>
                        {item.candidate_id && (
                          <div className="text-[10px] font-mono text-slate-400 mt-0.5" title={item.candidate_id}>
                            cand: {item.candidate_id.slice(0, 8)}…
                          </div>
                        )}
                      </td>
                      <td className="p-3">
                        <div className="font-mono text-[11px] text-slate-800 dark:text-zinc-200">
                          {item.template_slug || item.template_type}
                        </div>
                        <div className="text-[10px] text-slate-400">{item.template_type}</div>
                      </td>
                      <td className="p-3 max-w-xs">
                        <div className="truncate" title={item.subject}>{item.subject}</div>
                        {item.metadata?.delivery_mode && (
                          <span className="text-[10px] font-mono text-slate-400">
                            {item.metadata.delivery_mode}
                          </span>
                        )}
                      </td>
                      <td className="p-3 max-w-xs">
                        <StatusBadge status={item.status} />
                        {item.error_summary && (
                          <div className="text-[10px] text-red-600 dark:text-red-400 mt-1 break-words">
                            {item.error_summary}
                          </div>
                        )}
                      </td>
                      <td className="p-3">
                        <div className="font-mono text-[11px] text-slate-700 dark:text-zinc-300">{item.provider || '—'}</div>
                        <div className="font-mono text-[10px] text-slate-500 break-all max-w-[180px]">
                          {item.provider_request_id || '—'}
                        </div>
                      </td>
                      <td className="p-3 text-[11px] text-slate-500 whitespace-nowrap">
                        {item.created_at ? new Date(item.created_at).toLocaleString() : '—'}
                      </td>
                      <td className="p-3 text-right whitespace-nowrap">
                        {item.status === 'unknown' ? (
                          <button
                            type="button"
                            onClick={() => handleOpenReconcile(item)}
                            className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg bg-amber-500/15 hover:bg-amber-500/25 text-amber-800 dark:text-amber-300 border border-amber-500/30 text-[11px] font-bold"
                          >
                            <ShieldAlert className="w-3 h-3" />
                            Reconcile
                          </button>
                        ) : (
                          <span className="text-[11px] text-slate-400">—</span>
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>

          {/* Pagination */}
          <div className="flex flex-wrap items-center justify-between gap-3 text-xs text-slate-600 dark:text-zinc-400">
            <span>
              Showing <strong>{rangeStart}</strong>–<strong>{rangeEnd}</strong> of <strong>{historyTotal}</strong> records
            </span>
            <div className="flex items-center gap-2">
              <button
                type="button"
                disabled={loadingHistory || historyPage <= 1}
                onClick={() => loadHistory(historyPage - 1)}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-slate-300 dark:border-zinc-700 disabled:opacity-40 hover:bg-slate-100 dark:hover:bg-zinc-800 font-semibold"
              >
                <ChevronLeft className="w-3.5 h-3.5" />
                Prev
              </button>
              <span className="font-mono text-[11px]">
                Page {historyPage} / {totalPages}
              </span>
              <button
                type="button"
                disabled={loadingHistory || historyPage >= totalPages}
                onClick={() => loadHistory(historyPage + 1)}
                className="inline-flex items-center gap-1 px-3 py-1.5 rounded-xl border border-slate-300 dark:border-zinc-700 disabled:opacity-40 hover:bg-slate-100 dark:hover:bg-zinc-800 font-semibold"
              >
                Next
                <ChevronRight className="w-3.5 h-3.5" />
              </button>
            </div>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
          {/* Left Editor Column */}
          <div className="space-y-4">
            {activeLinkForSend && (
              <div className="px-3 py-2 rounded-xl border border-blue-200 dark:border-blue-900 bg-blue-50/70 dark:bg-blue-950/40 flex items-center justify-between gap-2 text-xs">
                <span className="flex items-center gap-1.5 text-blue-800 dark:text-blue-200 font-medium">
                  <Link2 className="w-3.5 h-3.5 shrink-0" />
                  Linked to candidate{' '}
                  <strong className="font-mono">{activeLinkForSend.candidate_id?.slice(0, 8)}…</strong>
                  {activeLinkForSend.session_id && (
                    <> / session <strong className="font-mono">{activeLinkForSend.session_id.slice(0, 8)}…</strong></>
                  )}
                </span>
                <button
                  type="button"
                  onClick={() => setLinkedContext(null)}
                  className="text-[11px] font-bold text-blue-700 dark:text-blue-300 hover:underline"
                >
                  Unlink
                </button>
              </div>
            )}

            {/* Group 1: Role & Assessment Parameters */}
            <div className="p-3.5 rounded-2xl border border-slate-200 dark:border-zinc-800 bg-slate-50/60 dark:bg-zinc-900/40 space-y-3">
              <p className="text-[11px] uppercase tracking-wider font-bold text-slate-500">
                Role &amp; Assessment Details
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Role Title</span>
                  <input
                    type="text"
                    value={variables.role_title}
                    onChange={(e) => setVariables({ ...variables, role_title: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Company Name</span>
                  <input
                    type="text"
                    value={variables.company_name}
                    onChange={(e) => setVariables({ ...variables, company_name: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Location</span>
                  <input
                    type="text"
                    value={variables.location}
                    onChange={(e) => setVariables({ ...variables, location: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Stipend / Compensation</span>
                  <input
                    type="text"
                    value={variables.stipend}
                    onChange={(e) => setVariables({ ...variables, stipend: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Duration (minutes)</span>
                  <input
                    type="text"
                    value={variables.duration_minutes}
                    onChange={(e) => setVariables({ ...variables, duration_minutes: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Question Count</span>
                  <input
                    type="text"
                    value={variables.question_count}
                    onChange={(e) => setVariables({ ...variables, question_count: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Passing Score (%)</span>
                  <input
                    type="text"
                    value={variables.passing_score}
                    onChange={(e) => setVariables({ ...variables, passing_score: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Contact Email</span>
                  <input
                    type="email"
                    value={variables.contact_email}
                    onChange={(e) => setVariables({ ...variables, contact_email: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs font-mono"
                  />
                </label>
                <label className="text-xs space-y-1 sm:col-span-2">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Assessment / Round Name</span>
                  <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                    <input
                      type="text"
                      value={variables.assessment_name}
                      onChange={(e) => setVariables({ ...variables, assessment_name: e.target.value })}
                      placeholder="Assessment name"
                      className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                    />
                    <input
                      type="text"
                      value={variables.round_name}
                      onChange={(e) => setVariables({ ...variables, round_name: e.target.value })}
                      placeholder="Round name"
                      className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                    />
                  </div>
                </label>
                <label className="text-xs space-y-1 sm:col-span-2">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Exact Invitation Expiry</span>
                  <input
                    type="text"
                    value={variables.token_expires_at}
                    onChange={(e) => setVariables({ ...variables, token_expires_at: e.target.value })}
                    placeholder={inviteBatch ? 'Populated per recipient from token_expires_at' : 'e.g. 7 Jan 2027, 11:59 PM IST'}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1 sm:col-span-2">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Deadline</span>
                  <input
                    type="text"
                    value={variables.deadline}
                    onChange={(e) => setVariables({ ...variables, deadline: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1 sm:col-span-2">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Instructions</span>
                  <textarea
                    rows={2}
                    value={variables.instructions}
                    onChange={(e) => setVariables({ ...variables, instructions: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1 sm:col-span-2">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Proctoring Requirements (camera, mic, GPS/location)</span>
                  <textarea
                    rows={2}
                    value={variables.proctoring_requirements}
                    onChange={(e) => setVariables({ ...variables, proctoring_requirements: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
              </div>
            </div>

            {/* Group 2: Schedule, Links & CTA */}
            <div className="p-3.5 rounded-2xl border border-slate-200 dark:border-zinc-800 bg-slate-50/60 dark:bg-zinc-900/40 space-y-3">
              <p className="text-[11px] uppercase tracking-wider font-bold text-slate-500">
                Schedule, Links &amp; Button
              </p>
              <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Interview Date &amp; Time</span>
                  <input
                    type="text"
                    value={variables.interview_datetime}
                    onChange={(e) => setVariables({ ...variables, interview_datetime: e.target.value })}
                    placeholder="e.g. 15 Jan 2027, 4:00 PM IST"
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Joining Date</span>
                  <input
                    type="text"
                    value={variables.joining_date}
                    onChange={(e) => setVariables({ ...variables, joining_date: e.target.value })}
                    placeholder="e.g. 1 Feb 2027"
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
                <label className="text-xs space-y-1 sm:col-span-2">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">
                    {selectedSlug === 'human_interview'
                      ? 'Meeting URL'
                      : inviteBatch
                      ? 'Assessment URL (assigned per recipient in memory — leave blank here)'
                      : 'Assessment / Action URL (per-candidate — not saved into template defaults)'}
                  </span>
                  <input
                    type="url"
                    disabled={Boolean(inviteBatch && selectedSlug !== 'human_interview')}
                    value={selectedSlug === 'human_interview' ? variables.meeting_url : variables.action_url}
                    onChange={(e) =>
                      setVariables({
                        ...variables,
                        [selectedSlug === 'human_interview' ? 'meeting_url' : 'action_url']: e.target.value,
                      })
                    }
                    placeholder={
                      selectedSlug === 'human_interview'
                        ? 'https://meet.google.com/...'
                        : inviteBatch
                        ? 'Unique token URL attached per recipient row'
                        : 'https://between.indevs.in/test/entry?token=...'
                    }
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs font-mono disabled:opacity-60"
                  />
                </label>
                <label className="text-xs space-y-1 sm:col-span-2">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Button / Action Label</span>
                  <input
                    type="text"
                    value={variables.action_label}
                    onChange={(e) => setVariables({ ...variables, action_label: e.target.value })}
                    placeholder="e.g. Start Aptitude Test"
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 text-xs"
                  />
                </label>
              </div>
            </div>

            <label className="block text-xs space-y-1">
              <span className="font-semibold text-slate-700 dark:text-zinc-300">Subject Template</span>
              <input
                type="text"
                value={subject}
                onChange={(e) => setSubject(e.target.value)}
                className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs"
              />
            </label>

            <label className="block text-xs space-y-1">
              <span className="font-semibold text-slate-700 dark:text-zinc-300">
                Custom Message Note (<code>{'{{custom_message}}'}</code> — not saved into template defaults)
              </span>
              <textarea
                rows={2}
                value={variables.custom_message}
                onChange={(e) => setVariables({ ...variables, custom_message: e.target.value })}
                className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs"
              />
            </label>

            {subTab === 'templates' && (
              <>
                <label className="block text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">HTML Body Template</span>
                  <textarea
                    rows={7}
                    value={bodyHtml}
                    onChange={(e) => setBodyHtml(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-[11px] font-mono"
                  />
                </label>
                <label className="block text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Plain Text Template</span>
                  <textarea
                    rows={4}
                    value={bodyText}
                    onChange={(e) => setBodyText(e.target.value)}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-[11px] font-mono"
                  />
                </label>
                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={savingTpl}
                    onClick={handleSaveTemplate}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold disabled:opacity-50"
                  >
                    <Save className="w-3.5 h-3.5" />
                    {savingTpl ? 'Saving...' : 'Save Template'}
                  </button>
                  {selectedTemplate?.is_system_default && (
                    <button
                      type="button"
                      disabled={savingTpl}
                      onClick={handleResetTemplate}
                      className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border border-slate-300 dark:border-zinc-700 text-slate-700 dark:text-zinc-200 text-xs font-semibold hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-50"
                    >
                      <RotateCcw className="w-3.5 h-3.5" />
                      Reset to Default
                    </button>
                  )}
                </div>
              </>
            )}

            {subTab === 'compose' && (
              <div className="space-y-3 pt-2 border-t border-slate-200 dark:border-zinc-800">
                {inviteBatch ? (
                  <div className="space-y-2.5">
                    <div className="px-3 py-2.5 rounded-xl border border-indigo-200 dark:border-indigo-900 bg-indigo-50/70 dark:bg-indigo-950/40 text-xs space-y-1">
                      <div className="flex flex-wrap items-center justify-between gap-2">
                        <span className="inline-flex items-center gap-1.5 font-bold text-indigo-800 dark:text-indigo-200">
                          <KeyRound className="w-3.5 h-3.5 shrink-0" />
                          Per-Recipient Invitation Batch ({sendableBatchItems.length} ready / {inviteBatch.items.length} total)
                        </span>
                        <button
                          type="button"
                          onClick={() => {
                            setInviteBatch(null);
                            setPreviewData(null);
                            setPreviewRowKey('');
                            setPreviewSnapshotKey('');
                          }}
                          className="text-[11px] font-bold text-indigo-700 dark:text-indigo-300 hover:underline"
                        >
                          Clear Batch
                        </button>
                      </div>
                      <p className="text-[11px] text-indigo-700/90 dark:text-indigo-300/90 flex items-center gap-1">
                        <Lock className="w-3 h-3 shrink-0" />
                        One-time links live strictly in React memory (never persisted to localStorage/sessionStorage) and are wiped after send, clear, or closing this tab.
                      </p>
                    </div>

                    <div className="overflow-x-auto rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950">
                      <table className="w-full text-left text-[11px] border-collapse">
                        <thead>
                          <tr className="bg-slate-100/80 dark:bg-zinc-900 border-b border-slate-200 dark:border-zinc-800 text-slate-600 dark:text-zinc-400 font-bold">
                            <th className="p-2">Name</th>
                            <th className="p-2">Email</th>
                            <th className="p-2">Token Prefix</th>
                            <th className="p-2">Expires At</th>
                            <th className="p-2">Status</th>
                            <th className="p-2 text-right">Preview</th>
                          </tr>
                        </thead>
                        <tbody>
                          {inviteBatch.items.map((it, idx) => {
                            const rowId = String(it.attempt_id || it.candidate_id || it.email || idx);
                            const ready = Boolean(it.assessment_url);
                            return (
                              <tr
                                key={rowId}
                                className={`border-b last:border-b-0 border-slate-100 dark:border-zinc-800/70 ${
                                  previewRowKey === rowId ? 'bg-blue-50/50 dark:bg-blue-950/20' : ''
                                }`}
                              >
                                <td className="p-2 font-semibold text-slate-900 dark:text-zinc-100">{it.name || '—'}</td>
                                <td className="p-2 font-mono text-slate-600 dark:text-zinc-300">{it.email || '—'}</td>
                                <td className="p-2 font-mono text-slate-500">{it.token_prefix || '—'}</td>
                                <td className="p-2 text-slate-500 whitespace-nowrap">{formatExpiryDisplay(it.token_expires_at)}</td>
                                <td className="p-2 space-y-0.5">
                                  <StatusBadge status={it.invitation_status || 'draft'} />
                                  {!ready && (
                                    <div className="text-[10px] text-amber-700 dark:text-amber-300">
                                      {it.skipped_reason ? it.skipped_reason.replace(/_/g, ' ') : 'no one-time link'}
                                    </div>
                                  )}
                                  {ready && it.rotated && (
                                    <div className="text-[10px] text-blue-600 dark:text-blue-400">rotated</div>
                                  )}
                                </td>
                                <td className="p-2 text-right">
                                  <button
                                    type="button"
                                    disabled={previewing || !ready}
                                    onClick={() => handlePreview(it)}
                                    className="inline-flex items-center gap-1 px-2.5 py-1 rounded-lg border border-slate-300 dark:border-zinc-700 text-[10px] font-bold hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-40"
                                  >
                                    <Eye className="w-3 h-3" />
                                    Preview
                                  </button>
                                </td>
                              </tr>
                            );
                          })}
                        </tbody>
                      </table>
                    </div>
                  </div>
                ) : (
                  <>
                    <label className="block text-xs space-y-1">
                      <span className="font-semibold text-slate-700 dark:text-zinc-300">
                        Recipients (one per line or comma-separated — supports <code>Name &lt;email&gt;</code>)
                      </span>
                      <textarea
                        rows={4}
                        value={recipientsText}
                        onChange={(e) => setRecipientsText(e.target.value)}
                        placeholder="Priya Sharma <priya@example.com>&#10;rohan@example.com"
                        className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs font-mono"
                      />
                    </label>

                    <div className="flex flex-wrap gap-3 text-[11px] font-semibold">
                      <span className="text-emerald-600 dark:text-emerald-400">
                        Valid unique: {parsedRecipients.valid.length}
                      </span>
                      <span className="text-amber-600 dark:text-amber-400">
                        Duplicates skipped: {parsedRecipients.duplicates.length}
                      </span>
                      <span className="text-red-500">
                        Invalid: {parsedRecipients.invalid.length}
                      </span>
                    </div>
                  </>
                )}

                {sendBlockReason && (
                  <div
                    role="alert"
                    className="p-3 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/40 text-xs text-red-700 dark:text-red-300 flex items-start gap-2"
                  >
                    <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                    <span>{sendBlockReason}</span>
                  </div>
                )}

                <div className="flex flex-col sm:flex-row gap-2">
                  <input
                    type="email"
                    value={testEmail}
                    onChange={(e) => setTestEmail(e.target.value)}
                    placeholder="Admin inbox for [TEST] email"
                    className="flex-1 px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs"
                  />
                  <button
                    type="button"
                    disabled={sendingTest}
                    onClick={handleSendTest}
                    className="inline-flex items-center justify-center gap-1.5 px-4 py-2 rounded-xl border border-blue-500/40 text-blue-600 dark:text-blue-400 hover:bg-blue-50 dark:hover:bg-blue-950/40 text-xs font-bold disabled:opacity-50"
                  >
                    <FlaskConical className="w-3.5 h-3.5" />
                    {sendingTest ? 'Sending...' : 'Send Test Email'}
                  </button>
                </div>

                <div className="flex flex-wrap gap-2">
                  <button
                    type="button"
                    disabled={previewing}
                    onClick={() => handlePreview()}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border border-slate-300 dark:border-zinc-700 text-slate-800 dark:text-zinc-200 text-xs font-bold hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-50"
                  >
                    <Eye className="w-3.5 h-3.5" />
                    {previewing ? 'Rendering...' : 'Preview HTML'}
                  </button>
                  <button
                    type="button"
                    disabled={sendingBulk || effectiveRecipientCount === 0 || Boolean(sendBlockReason)}
                    onClick={handleOpenConfirmModal}
                    className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold shadow-sm disabled:opacity-50"
                  >
                    <Send className="w-3.5 h-3.5" />
                    {`Review & Send (${effectiveRecipientCount})`}
                  </button>
                </div>
              </div>
            )}

            {/* Dispatch Report with Per-Recipient Rows */}
            {lastReport && (
              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900/70 text-xs space-y-2.5">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <div className="font-bold flex items-center gap-1.5 text-slate-900 dark:text-white">
                    {lastReport.failed_count > 0 || lastReport.unknown_count > 0 || lastReport.blocked_count > 0 ? (
                      <AlertTriangle className="w-4 h-4 text-amber-500" />
                    ) : (
                      <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                    )}
                    <span>
                      {lastReport.isTest ? 'Test Send Report' : 'Dispatch Report'} ({lastReport.provider})
                    </span>
                  </div>
                  {lastReport.delivery_mode && (
                    <span
                      className={`px-2 py-0.5 rounded-full text-[10px] font-mono font-bold border ${
                        lastReport.delivery_mode === 'local_mock'
                          ? 'bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20'
                          : 'bg-amber-500/10 text-amber-700 dark:text-amber-300 border-amber-500/30'
                      }`}
                    >
                      {lastReport.delivery_mode}
                    </span>
                  )}
                </div>

                <p className="text-slate-600 dark:text-zinc-300">
                  Sent: <strong>{lastReport.sent_count ?? 0}</strong> &bull; Failed:{' '}
                  <strong>{lastReport.failed_count ?? 0}</strong> &bull; Unknown:{' '}
                  <strong>{lastReport.unknown_count ?? 0}</strong> &bull; Blocked:{' '}
                  <strong>{lastReport.blocked_count ?? 0}</strong>
                  {lastReport.replayed_count > 0 && (
                    <> &bull; Replayed: <strong>{lastReport.replayed_count}</strong></>
                  )}
                  {!lastReport.isTest && (
                    <>
                      {' '}
                      &bull; Duplicates skipped:{' '}
                      <strong>{lastReport.skipped_duplicates?.length || 0}</strong> &bull; Invalid:{' '}
                      <strong>{lastReport.invalid_recipients?.length || 0}</strong>
                    </>
                  )}
                </p>

                {Array.isArray(lastReport.results) && lastReport.results.length > 0 && (
                  <div className="overflow-x-auto rounded-lg border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950">
                    <table className="w-full text-left text-[11px] border-collapse">
                      <thead>
                        <tr className="bg-slate-100/80 dark:bg-zinc-900 border-b border-slate-200 dark:border-zinc-800 text-slate-600 dark:text-zinc-400 font-bold">
                          <th className="p-2">Recipient</th>
                          <th className="p-2">Status</th>
                          <th className="p-2">Request ID</th>
                          <th className="p-2">Detail</th>
                        </tr>
                      </thead>
                      <tbody>
                        {lastReport.results.map((r, idx) => (
                          <tr
                            key={r.log_id ? `${r.log_id}-${idx}` : `${r.email}-${idx}`}
                            className="border-b last:border-b-0 border-slate-100 dark:border-zinc-800/70"
                          >
                            <td className="p-2 font-mono">{r.email}</td>
                            <td className="p-2">
                              <StatusBadge status={r.status} />
                              {r.idempotent_replay && (
                                <span className="ml-1 text-[10px] text-slate-400">(replay)</span>
                              )}
                            </td>
                            <td className="p-2 font-mono text-[10px] text-slate-500 break-all">
                              {r.provider_request_id || '—'}
                            </td>
                            <td className="p-2 text-slate-600 dark:text-zinc-400">
                              {r.error || (r.status === 'sent' || r.status === 'test' ? 'Accepted by backend' : '—')}
                            </td>
                          </tr>
                        ))}
                      </tbody>
                    </table>
                  </div>
                )}

                {(lastReport.unknown_count > 0 || lastReport.blocked_count > 0) && (
                  <button
                    type="button"
                    onClick={() => {
                      setHistoryStatus('unknown');
                      setSubTab('history');
                    }}
                    className="inline-flex items-center gap-1 text-[11px] font-bold text-amber-700 dark:text-amber-300 hover:underline"
                  >
                    <ShieldAlert className="w-3.5 h-3.5" />
                    View unknown deliveries in History to reconcile
                  </button>
                )}
              </div>
            )}
          </div>

          {/* Right Live Preview Column (Sandboxed iframe for XSS safety) */}
          <div className="border border-slate-200 dark:border-zinc-800 rounded-2xl overflow-hidden bg-slate-50 dark:bg-zinc-950 flex flex-col min-h-[480px]">
            <div className="px-4 py-3 border-b border-slate-200 dark:border-zinc-800 flex items-center justify-between bg-white dark:bg-zinc-900">
              <div className="min-w-0">
                <p className="text-[11px] uppercase tracking-wider font-bold text-slate-500 flex items-center gap-2">
                  <span>HTML Email Preview</span>
                  {previewData?.html && (
                    <span
                      className={`px-1.5 py-0.5 rounded text-[9px] font-bold ${
                        previewIsCurrent
                          ? 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400'
                          : 'bg-amber-500/15 text-amber-700 dark:text-amber-300'
                      }`}
                    >
                      {previewIsCurrent ? 'Up to date' : 'Stale — refresh'}
                    </span>
                  )}
                </p>
                <p className="text-xs font-semibold text-slate-900 dark:text-zinc-100 truncate">
                  {previewData?.subject || subject || 'Click "Preview HTML" to render'}
                </p>
              </div>
              <button
                type="button"
                disabled={previewing}
                onClick={() => handlePreview()}
                className="text-xs font-bold text-blue-600 dark:text-blue-400 hover:underline shrink-0 disabled:opacity-50"
              >
                {previewing ? 'Rendering...' : 'Refresh'}
              </button>
            </div>

            {previewError && (
              <div className="px-4 py-2 bg-red-50 dark:bg-red-950/50 border-b border-red-200 dark:border-red-900 text-[11px] text-red-700 dark:text-red-300">
                {previewError}
              </div>
            )}

            {previewData?.missing_variables?.length > 0 && (
              <div className="px-4 py-2 bg-amber-50 dark:bg-amber-950/50 border-b border-amber-200 dark:border-amber-900 text-[11px] text-amber-800 dark:text-amber-300">
                Unfilled variables: <span className="font-mono">{previewData.missing_variables.join(', ')}</span>
              </div>
            )}

            {previewData?.html ? (
              <iframe
                title="Recruitment email HTML preview"
                sandbox=""
                srcDoc={previewData.html}
                className="w-full flex-1 bg-white min-h-[420px] border-0"
              />
            ) : (
              <div className="flex-1 flex flex-col items-center justify-center p-8 text-center text-xs text-slate-500">
                <Eye className="w-8 h-8 mb-2 opacity-40" />
                <p>Click <strong>Preview HTML</strong> to inspect the sanitized email inside a sandboxed frame.</p>
              </div>
            )}
          </div>
        </div>
      )}

      {/* Explicit Confirmation Modal before Sending */}
      {confirmOpen && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/60 backdrop-blur-sm flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="mail-confirm-title"
        >
          <div className="w-full max-w-lg rounded-2xl bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 shadow-2xl overflow-hidden">
            <div className="px-5 py-4 border-b border-slate-200 dark:border-zinc-800 flex items-center justify-between">
              <h4 id="mail-confirm-title" className="text-sm font-bold text-slate-900 dark:text-white">
                Confirm Recruitment Email Dispatch
              </h4>
              <button
                type="button"
                disabled={sendingBulk}
                onClick={() => setConfirmOpen(false)}
                className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-zinc-800 text-slate-500"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-5 space-y-4 text-xs">
              <div
                className={`p-3 rounded-xl border flex items-start gap-2.5 ${
                  isMockMode
                    ? 'bg-blue-50 border-blue-200 text-blue-800 dark:bg-blue-950/40 dark:border-blue-900 dark:text-blue-200'
                    : 'bg-amber-50 border-amber-200 text-amber-900 dark:bg-amber-950/40 dark:border-amber-900 dark:text-amber-200'
                }`}
              >
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <div>
                  <p className="font-bold">
                    {isMockMode
                      ? 'Local Mock Backend Active (local_mock)'
                      : `Live Email Provider Active (${storageInfo?.email_provider || 'brevo'})`}
                  </p>
                  <p className="mt-0.5 opacity-90">
                    {isMockMode
                      ? 'Emails will be captured in Django local memory/console rather than delivered externally.'
                      : 'Confirming will dispatch real outbound emails to the listed recipient(s).'}
                  </p>
                </div>
              </div>

              <dl className="grid grid-cols-3 gap-y-2.5 gap-x-3">
                <dt className="text-slate-500 font-semibold">Recipients</dt>
                <dd className="col-span-2 font-bold text-slate-900 dark:text-zinc-100">
                  {inviteBatch ? (
                    <>
                      {sendableBatchItems.length} personalized invitation recipient(s)
                      {inviteBatch.items.length > sendableBatchItems.length && (
                        <span className="text-amber-600 font-normal">
                          {' '}({inviteBatch.items.length - sendableBatchItems.length} skipped without new link)
                        </span>
                      )}
                      <div className="font-mono font-normal text-[11px] text-slate-500 mt-0.5">
                        {sendableBatchItems.slice(0, 4).map((r) => r.email).join(', ')}
                        {sendableBatchItems.length > 4 ? ` +${sendableBatchItems.length - 4} more` : ''}
                      </div>
                    </>
                  ) : (
                    <>
                      {parsedRecipients.valid.length} unique recipient(s)
                      {parsedRecipients.duplicates.length > 0 && (
                        <span className="text-amber-600 font-normal"> ({parsedRecipients.duplicates.length} duplicate skipped)</span>
                      )}
                      {parsedRecipients.invalid.length > 0 && (
                        <span className="text-red-500 font-normal"> ({parsedRecipients.invalid.length} invalid ignored)</span>
                      )}
                      <div className="font-mono font-normal text-[11px] text-slate-500 mt-0.5">
                        {parsedRecipients.valid.slice(0, 4).map((r) => r.email).join(', ')}
                        {parsedRecipients.valid.length > 4 ? ` +${parsedRecipients.valid.length - 4} more` : ''}
                      </div>
                    </>
                  )}
                </dd>

                <dt className="text-slate-500 font-semibold">Template</dt>
                <dd className="col-span-2 font-medium text-slate-900 dark:text-zinc-100">
                  {selectedTemplate?.name || selectedSlug}{' '}
                  <span className="font-mono text-[11px] text-slate-400">({selectedSlug})</span>
                </dd>

                <dt className="text-slate-500 font-semibold">Subject</dt>
                <dd className="col-span-2 text-slate-900 dark:text-zinc-100 break-words">
                  {previewData?.subject || subject}
                </dd>

                <dt className="text-slate-500 font-semibold">Preview Status</dt>
                <dd className="col-span-2">
                  {previewIsCurrent ? (
                    <span className="inline-flex items-center gap-1 text-emerald-600 dark:text-emerald-400 font-semibold">
                      <CheckCircle2 className="w-3.5 h-3.5" />
                      Preview opened for current edits
                    </span>
                  ) : (
                    <span className="inline-flex items-center gap-1 text-amber-600 dark:text-amber-400 font-semibold">
                      <AlertTriangle className="w-3.5 h-3.5" />
                      Preview has not been opened for the latest edits
                    </span>
                  )}
                </dd>

                {activeLinkForSend && (
                  <>
                    <dt className="text-slate-500 font-semibold">Linked Record</dt>
                    <dd className="col-span-2 font-mono text-[11px] text-slate-600 dark:text-zinc-300">
                      candidate={activeLinkForSend.candidate_id || 'none'} / session={activeLinkForSend.session_id || 'none'}
                    </dd>
                  </>
                )}
              </dl>
            </div>
            <div className="px-5 py-3.5 bg-slate-50 dark:bg-zinc-950/60 border-t border-slate-200 dark:border-zinc-800 flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={sendingBulk}
                onClick={() => setConfirmOpen(false)}
                className="px-4 py-2 rounded-xl border border-slate-300 dark:border-zinc-700 text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={sendingBulk || Boolean(sendBlockReason)}
                onClick={handleConfirmSend}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold disabled:opacity-50"
              >
                <Send className="w-3.5 h-3.5" />
                {sendingBulk ? 'Dispatching...' : `Confirm & Send (${effectiveRecipientCount})`}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Create Template Modal */}
      {createOpen && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/60 backdrop-blur-sm flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="mail-create-tpl-title"
        >
          <form
            onSubmit={handleCreateTemplate}
            className="w-full max-w-2xl max-h-[90vh] flex flex-col rounded-2xl bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 shadow-2xl overflow-hidden"
          >
            <div className="px-5 py-4 border-b border-slate-200 dark:border-zinc-800 flex items-center justify-between">
              <h4 id="mail-create-tpl-title" className="text-sm font-bold text-slate-900 dark:text-white">
                Create Custom Recruitment Email Template
              </h4>
              <button
                type="button"
                disabled={creatingTpl}
                onClick={() => setCreateOpen(false)}
                className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-zinc-800 text-slate-500"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-5 space-y-3 overflow-y-auto text-xs">
              {createError && (
                <div className="p-2.5 rounded-xl bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-900 text-red-700 dark:text-red-300">
                  {createError}
                </div>
              )}
              <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
                <label className="space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Slug *</span>
                  <input
                    type="text"
                    required
                    value={newTemplate.slug}
                    onChange={(e) => setNewTemplate({ ...newTemplate, slug: e.target.value.toLowerCase() })}
                    placeholder="campus-drive-2026"
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 font-mono"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Display Name *</span>
                  <input
                    type="text"
                    required
                    value={newTemplate.name}
                    onChange={(e) => setNewTemplate({ ...newTemplate, name: e.target.value })}
                    placeholder="Campus Drive Invite"
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950"
                  />
                </label>
                <label className="space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">Type *</span>
                  <select
                    value={newTemplate.template_type}
                    onChange={(e) => setNewTemplate({ ...newTemplate, template_type: e.target.value })}
                    className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950"
                  >
                    {TEMPLATE_TYPE_OPTIONS.map((opt) => (
                      <option key={opt.value} value={opt.value}>{opt.label}</option>
                    ))}
                  </select>
                </label>
              </div>
              <label className="block space-y-1">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">Subject Template *</span>
                <input
                  type="text"
                  required
                  value={newTemplate.subject_template}
                  onChange={(e) => setNewTemplate({ ...newTemplate, subject_template: e.target.value })}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950"
                />
              </label>
              <label className="block space-y-1">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">HTML Body Template *</span>
                <textarea
                  rows={6}
                  required
                  value={newTemplate.body_html_template}
                  onChange={(e) => setNewTemplate({ ...newTemplate, body_html_template: e.target.value })}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 font-mono text-[11px]"
                />
              </label>
              <label className="block space-y-1">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">Plain Text Template (optional)</span>
                <textarea
                  rows={3}
                  value={newTemplate.body_text_template}
                  onChange={(e) => setNewTemplate({ ...newTemplate, body_text_template: e.target.value })}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950 font-mono text-[11px]"
                />
              </label>
            </div>
            <div className="px-5 py-3.5 bg-slate-50 dark:bg-zinc-950/60 border-t border-slate-200 dark:border-zinc-800 flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={creatingTpl}
                onClick={() => setCreateOpen(false)}
                className="px-4 py-2 rounded-xl border border-slate-300 dark:border-zinc-700 text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={creatingTpl}
                className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold disabled:opacity-50"
              >
                <Plus className="w-3.5 h-3.5" />
                {creatingTpl ? 'Creating...' : 'Create Template'}
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Reconcile Unknown Delivery Modal */}
      {reconcileTarget && (
        <div
          className="fixed inset-0 z-50 bg-slate-950/60 backdrop-blur-sm flex items-center justify-center p-4"
          role="dialog"
          aria-modal="true"
          aria-labelledby="mail-reconcile-title"
        >
          <form
            onSubmit={handleSubmitReconcile}
            className="w-full max-w-md rounded-2xl bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 shadow-2xl overflow-hidden"
          >
            <div className="px-5 py-4 border-b border-slate-200 dark:border-zinc-800 flex items-center justify-between">
              <h4 id="mail-reconcile-title" className="text-sm font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                <ShieldAlert className="w-4 h-4 text-amber-500" />
                <span>Reconcile Unknown Delivery</span>
              </h4>
              <button
                type="button"
                disabled={reconciling}
                onClick={() => setReconcileTarget(null)}
                className="p-1 rounded-lg hover:bg-slate-100 dark:hover:bg-zinc-800 text-slate-500"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="p-5 space-y-3 text-xs">
              <div className="p-3 rounded-xl bg-slate-50 dark:bg-zinc-950 border border-slate-200 dark:border-zinc-800 space-y-1">
                <div className="font-mono text-[11px]">{reconcileTarget.recipient_email}</div>
                <div className="text-slate-600 dark:text-zinc-400 truncate">{reconcileTarget.subject}</div>
                <div className="text-[10px] font-mono text-slate-500">
                  provider: {reconcileTarget.provider || '—'} &bull; req_id: {reconcileTarget.provider_request_id || '—'}
                </div>
              </div>

              {reconcileError && (
                <div className="p-2.5 rounded-xl bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-900 text-red-700 dark:text-red-300">
                  {reconcileError}
                </div>
              )}

              <div className="space-y-2">
                <p className="font-semibold text-slate-700 dark:text-zinc-300">Resolution *</p>
                <label className="flex items-start gap-2 p-2.5 rounded-xl border border-slate-200 dark:border-zinc-800 cursor-pointer hover:border-blue-400">
                  <input
                    type="radio"
                    name="reconcileResolution"
                    value="mark_sent"
                    checked={reconcileResolution === 'mark_sent'}
                    onChange={(e) => setReconcileResolution(e.target.value)}
                    className="mt-0.5"
                  />
                  <span>
                    <strong className="block text-slate-900 dark:text-zinc-100">Mark as Sent</strong>
                    <span className="text-[11px] text-slate-500">
                      Confirmed delivered in provider logs. Keeps resend blocked.
                    </span>
                  </span>
                </label>
                <label className="flex items-start gap-2 p-2.5 rounded-xl border border-slate-200 dark:border-zinc-800 cursor-pointer hover:border-blue-400">
                  <input
                    type="radio"
                    name="reconcileResolution"
                    value="mark_failed_for_retry"
                    checked={reconcileResolution === 'mark_failed_for_retry'}
                    onChange={(e) => setReconcileResolution(e.target.value)}
                    className="mt-0.5"
                  />
                  <span>
                    <strong className="block text-slate-900 dark:text-zinc-100">Mark as Failed for Retry</strong>
                    <span className="text-[11px] text-slate-500">
                      Confirmed NOT delivered. Unblocks future resend attempts.
                    </span>
                  </span>
                </label>
              </div>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">
                  Audit Reason * ({reconcileReason.trim().length}/5 min chars)
                </span>
                <textarea
                  rows={3}
                  required
                  value={reconcileReason}
                  onChange={(e) => setReconcileReason(e.target.value)}
                  placeholder="Describe what you verified in Zoho CPaaS / Brevo logs..."
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950"
                />
              </label>
            </div>
            <div className="px-5 py-3.5 bg-slate-50 dark:bg-zinc-950/60 border-t border-slate-200 dark:border-zinc-800 flex items-center justify-end gap-2">
              <button
                type="button"
                disabled={reconciling}
                onClick={() => setReconcileTarget(null)}
                className="px-4 py-2 rounded-xl border border-slate-300 dark:border-zinc-700 text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-50"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={reconciling || reconcileReason.trim().length < 5}
                className="px-4 py-2 rounded-xl bg-amber-600 hover:bg-amber-500 text-white text-xs font-bold disabled:opacity-50"
              >
                {reconciling ? 'Reconciling...' : 'Save Reconciliation'}
              </button>
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
