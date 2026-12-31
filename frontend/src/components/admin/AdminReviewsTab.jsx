import React, { useCallback, useEffect, useState } from 'react';
import { toast } from 'react-hot-toast';
import {
  Search,
  RefreshCw,
  ShieldAlert,
  ShieldCheck,
  CheckCircle2,
  XCircle,
  Clock,
  Mail,
  Send,
  AlertTriangle,
  Bot,
  Code2,
  ClipboardCheck,
  Users,
  X,
  MessageSquare,
  ExternalLink,
  Video,
} from 'lucide-react';
import { adminPipelineAPI, adminReviewsAPI } from '../../lib/api';

const BUCKETS = [
  { id: 'pending_evaluation', label: 'Pending Evaluation' },
  { id: 'pending_review', label: 'Pending Review' },
  { id: 'ready_for_release', label: 'Ready for Release' },
  { id: 'released', label: 'Released' },
  { id: 'failed_email_delivery', label: 'Failed Email Delivery' },
  { id: '', label: 'All' },
];

const STATE_BADGE = {
  pending_evaluation: 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900',
  evaluated: 'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-900',
  pending_release: 'bg-indigo-50 text-indigo-700 border-indigo-200 dark:bg-indigo-950/40 dark:text-indigo-300 dark:border-indigo-900',
  released: 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900',
  release_failed: 'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900',
};

const STATE_LABEL = {
  pending_evaluation: 'Submitted · Pending Evaluation',
  evaluated: 'Evaluated · Pending Review',
  pending_release: 'Evaluated · Ready for Release',
  released: 'Released',
  release_failed: 'Released · Email Failed',
};

function fmtDate(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

function roundIcon(type) {
  if (type === 'coding') return <Code2 className="w-4 h-4 text-indigo-500" />;
  if (type === 'interview') return <Bot className="w-4 h-4 text-purple-500" />;
  if (type === 'human_interview') return <Users className="w-4 h-4 text-cyan-500" />;
  return <ClipboardCheck className="w-4 h-4 text-blue-500" />;
}

function safeHttpUrl(raw) {
  if (!raw || typeof raw !== 'string') return '';
  try {
    const parsed = new URL(raw.trim());
    if (parsed.protocol === 'https:' || parsed.protocol === 'http:') {
      return parsed.href;
    }
  } catch {
    return '';
  }
  return '';
}

export default function AdminReviewsTab({ adminToken, initialCandidateId = '', onOpenProctoring = null }) {
  const [items, setItems] = useState([]);
  const [bucketCounts, setBucketCounts] = useState({});
  const [sessions, setSessions] = useState([]);
  const [permissions, setPermissions] = useState({ can_evaluate: false, can_release: false, can_send_email: false });
  const [adminRole, setAdminRole] = useState('');
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [permissionDenied, setPermissionDenied] = useState(false);

  const [bucket, setBucket] = useState(initialCandidateId ? '' : 'pending_evaluation');
  const [sessionId, setSessionId] = useState('');
  const [candidateId, setCandidateId] = useState(initialCandidateId || '');
  const [roundType, setRoundType] = useState('');
  const [search, setSearch] = useState('');

  // Drawer detail state
  const [selectedId, setSelectedId] = useState(null);
  const [detail, setDetail] = useState(null);
  const [history, setHistory] = useState([]);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [actionBusy, setActionBusy] = useState(false);
  const [actionSuccess, setActionSuccess] = useState('');

  // Manual coding verification state
  const [codingScoreInput, setCodingScoreInput] = useState('');
  const [codingNoteInput, setCodingNoteInput] = useState('');
  const [codingVerifyConfirmed, setCodingVerifyConfirmed] = useState(false);
  const [codingVerifyBusy, setCodingVerifyBusy] = useState(false);
  const [codingVerifyError, setCodingVerifyError] = useState('');
  const [codingVerifySuccess, setCodingVerifySuccess] = useState('');

  // Action forms & explicit confirmation dialog
  const [evalNote, setEvalNote] = useState('');
  const [feedbackDraft, setFeedbackDraft] = useState('');
  const [approvalReason, setApprovalReason] = useState('');
  const [includeScore, setIncludeScore] = useState(false);
  const [rejectReason, setRejectReason] = useState('');
  const [internalNote, setInternalNote] = useState('');
  const [reconcileResolution, setReconcileResolution] = useState('mark_sent');
  const [reconcileRequestId, setReconcileRequestId] = useState('');
  const [reconcileReason, setReconcileReason] = useState('');
  const [confirmAction, setConfirmAction] = useState(null); // 'evaluate' | 'approve' | 'reject' | 'email' | 'reconcile' | null

  useEffect(() => {
    const nextCandidateId = (initialCandidateId || '').trim();
    if (nextCandidateId) {
      setCandidateId(nextCandidateId);
      setBucket('');
    }
  }, [initialCandidateId]);

  const loadQueue = useCallback(async () => {
    setLoading(true);
    setError('');
    setPermissionDenied(false);
    try {
      const data = await adminReviewsAPI.list(
        { bucket, session_id: sessionId, candidate_id: candidateId, round_type: roundType, q: search.trim() },
        adminToken
      );
      setItems(data.items || []);
      setBucketCounts(data.bucket_counts || {});
      setSessions(data.sessions || []);
      setPermissions(data.permissions || {});
      setAdminRole(data.admin_role || '');
    } catch (err) {
      if (err.status === 401 || err.status === 403) {
        setPermissionDenied(true);
      } else {
        setError(err.message || 'Failed to load assessment review queue.');
      }
    } finally {
      setLoading(false);
    }
  }, [bucket, sessionId, candidateId, roundType, search, adminToken]);

  useEffect(() => {
    loadQueue();
  }, [loadQueue]);

  const openDetail = async (attemptId) => {
    setSelectedId(attemptId);
    setDetailLoading(true);
    setDetailError('');
    setActionSuccess('');
    setCodingVerifyError('');
    setCodingVerifySuccess('');
    setCodingScoreInput('');
    setCodingNoteInput('');
    setCodingVerifyConfirmed(false);
    setConfirmAction(null);
    try {
      const [det, hist] = await Promise.all([
        adminReviewsAPI.getDetail(attemptId, '', adminToken),
        adminReviewsAPI.getHistory(attemptId, '', adminToken),
      ]);
      setDetail(det);
      setHistory(hist.items || []);
      setFeedbackDraft(det.release?.approved_feedback || '');
      setIncludeScore(Boolean(det.release?.include_score));
      setEvalNote('');
      setApprovalReason('');
      setRejectReason('');
      setInternalNote('');
      setReconcileResolution('mark_sent');
      setReconcileRequestId(det.release?.email_provider_request_id || '');
      setReconcileReason('');
    } catch (err) {
      const msg = err.message || 'Failed to load review details';
      setDetailError(msg);
      toast.error(msg);
      setSelectedId(null);
    } finally {
      setDetailLoading(false);
    }
  };

  const refreshSelected = async (attemptId) => {
    const [det, hist] = await Promise.all([
      adminReviewsAPI.getDetail(attemptId, '', adminToken),
      adminReviewsAPI.getHistory(attemptId, '', adminToken),
    ]);
    setDetail(det);
    setHistory(hist.items || []);
    loadQueue();
  };

  const handleVerifyCoding = async (e) => {
    e.preventDefault();
    if (!detail) return;
    setCodingVerifyError('');
    setCodingVerifySuccess('');

    const rawScore = codingScoreInput.trim();
    const numericScore = rawScore === '' ? NaN : Number(rawScore);
    if (!Number.isFinite(numericScore) || numericScore < 0 || numericScore > 100) {
      setCodingVerifyError('Enter a valid verified score between 0 and 100.');
      return;
    }
    const trimmedNote = codingNoteInput.trim();
    if (!trimmedNote) {
      setCodingVerifyError('A verification note is required for the audit log.');
      return;
    }
    if (!codingVerifyConfirmed) {
      setCodingVerifyError('Please confirm that you manually reviewed the coding submission.');
      return;
    }

    setCodingVerifyBusy(true);
    try {
      await adminReviewsAPI.verifyCoding(
        detail.attempt_id,
        {
          score: numericScore,
          note: trimmedNote,
          notes: trimmedNote,
          confirmed: true,
          session_id: detail.session_id,
        },
        adminToken
      );
      setCodingVerifySuccess(`Coding score verified at ${numericScore}%. Attempt can now be marked evaluated.`);
      setCodingScoreInput('');
      setCodingNoteInput('');
      setCodingVerifyConfirmed(false);
      toast.success('Coding submission manually verified.');
      await refreshSelected(detail.attempt_id);
    } catch (err) {
      const msg = err.message || 'Failed to verify coding submission.';
      setCodingVerifyError(msg);
      toast.error(msg);
    } finally {
      setCodingVerifyBusy(false);
    }
  };

  const executeConfirmedAction = async () => {
    if (!detail || !confirmAction) return;
    setActionBusy(true);
    setDetailError('');
    setActionSuccess('');
    try {
      let successMsg = '';
      if (confirmAction === 'evaluate') {
        await adminReviewsAPI.markEvaluated(detail.attempt_id, { note: evalNote.trim(), session_id: detail.session_id }, adminToken);
        successMsg = 'Attempt marked evaluated (still unreleased).';
      } else if (confirmAction === 'approve') {
        await adminReviewsAPI.approveRelease(
          detail.attempt_id,
          {
            confirmed: true,
            approved_feedback: feedbackDraft.trim(),
            include_score: includeScore,
            reason: approvalReason.trim(),
            idempotency_key: `rel-${detail.attempt_id}-${Date.now()}`,
            session_id: detail.session_id,
          },
          adminToken
        );
        successMsg = 'Result approved & released (no email sent automatically).';
      } else if (confirmAction === 'reject') {
        await adminReviewsAPI.rejectRelease(
          detail.attempt_id,
          { reason: rejectReason.trim(), session_id: detail.session_id },
          adminToken
        );
        successMsg = 'Release rejected; result remains hidden from candidate.';
      } else if (confirmAction === 'email') {
        await adminReviewsAPI.sendEmail(
          detail.attempt_id,
          {
            confirmed: true,
            idempotency_key: `mail-${detail.attempt_id}-${Date.now()}`,
            session_id: detail.session_id,
          },
          adminToken
        );
        successMsg = 'Approved result email sent.';
      } else if (confirmAction === 'reconcile') {
        await adminReviewsAPI.reconcileEmail(
          detail.attempt_id,
          {
            resolution: reconcileResolution,
            reason: reconcileReason.trim(),
            provider_request_id: reconcileResolution === 'mark_sent' ? reconcileRequestId.trim() : '',
            session_id: detail.session_id,
          },
          adminToken
        );
        successMsg =
          reconcileResolution === 'mark_sent'
            ? 'Email delivery reconciled as sent.'
            : 'Email delivery reconciled as not sent; retry is now unlocked.';
        setReconcileReason('');
        setReconcileRequestId('');
        setReconcileResolution('mark_sent');
      }
      if (successMsg) {
        setActionSuccess(successMsg);
        toast.success(successMsg);
      }
      setConfirmAction(null);
      await refreshSelected(detail.attempt_id);
    } catch (err) {
      const msg = err.message || 'Action failed';
      setDetailError(msg);
      toast.error(msg);
      setConfirmAction(null);
      try {
        await refreshSelected(detail.attempt_id);
      } catch {
        // ignore follow-up refresh error
      }
    } finally {
      setActionBusy(false);
    }
  };

  const handleAddInternalNote = async (e) => {
    e.preventDefault();
    if (!detail || !internalNote.trim()) return;
    setActionBusy(true);
    try {
      await adminPipelineAPI.addNote(
        detail.candidate_id,
        { body: internalNote.trim(), note_type: 'internal', session_id: detail.session_id },
        adminToken
      );
      setInternalNote('');
      toast.success('Internal note added (never visible to candidate).');
      await refreshSelected(detail.attempt_id);
    } catch (err) {
      toast.error(err.message || 'Failed to add internal note');
    } finally {
      setActionBusy(false);
    }
  };

  if (permissionDenied) {
    return (
      <div className="p-8 rounded-xl border border-red-200 dark:border-red-900 bg-red-50/70 dark:bg-red-950/30 text-center space-y-2">
        <ShieldAlert className="w-8 h-8 text-red-500 mx-auto" />
        <h3 className="text-sm font-bold text-red-700 dark:text-red-300">Access Restricted</h3>
        <p className="text-xs text-red-600 dark:text-red-400">
          Your role does not have permission to view assessment reviews or control result releases.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Header & policy banner */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-bold text-slate-900 dark:text-white flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-blue-500" />
            Assessment Reviews &amp; Result Release
          </h2>
          <p className="text-xs text-slate-500 dark:text-zinc-400 mt-0.5">
            Human review required. Submissions never auto-release, auto-email, hire, reject, or advance pipeline stages.
            {adminRole ? ` Signed in as ${adminRole}.` : ''}
          </p>
        </div>
        <button
          onClick={loadQueue}
          className="self-start sm:self-auto px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-zinc-900 dark:hover:bg-zinc-800 text-slate-700 dark:text-zinc-200 border border-slate-200 dark:border-zinc-700 flex items-center gap-1.5 transition"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh Queue
        </button>
      </div>

      {/* Queue Bucket Tabs */}
      <div className="flex flex-wrap gap-2">
        {BUCKETS.map((b) => {
          const count = b.id
            ? bucketCounts[b.id] || 0
            : Object.values(bucketCounts).reduce((sum, n) => sum + (Number(n) || 0), 0);
          const active = bucket === b.id;
          return (
            <button
              key={b.id || 'all'}
              onClick={() => setBucket(b.id)}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold border transition flex items-center gap-1.5 ${
                active
                  ? 'bg-blue-600 text-white border-blue-600 shadow-sm'
                  : 'bg-white dark:bg-zinc-900 text-slate-700 dark:text-zinc-300 border-slate-200 dark:border-zinc-800 hover:border-slate-300 dark:hover:border-zinc-700'
              }`}
            >
              <span>{b.label}</span>
              <span
                className={`px-1.5 py-0.2 rounded-full text-[10px] font-bold ${
                  active ? 'bg-white/20 text-white' : 'bg-slate-100 dark:bg-zinc-800 text-slate-600 dark:text-zinc-400'
                }`}
              >
                {count}
              </span>
            </button>
          );
        })}
      </div>

      {/* Active Candidate Filter Pill */}
      {candidateId && (
        <div className="flex items-center gap-2">
          <span className="inline-flex items-center gap-1.5 px-3 py-1 rounded-full text-xs font-semibold bg-blue-50 text-blue-700 border border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-800">
            Filtered by candidate: <span className="font-mono text-[11px]">{candidateId}</span>
            <button
              type="button"
              onClick={() => setCandidateId('')}
              className="ml-1 rounded-full hover:bg-blue-100 dark:hover:bg-blue-900/60 p-0.5 transition"
              aria-label="Clear candidate filter"
            >
              <X className="w-3 h-3" />
            </button>
          </span>
        </div>
      )}

      {/* Filters */}
      <div className="grid grid-cols-1 sm:grid-cols-3 gap-3">
        <div className="relative">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-2.5" />
          <input
            type="text"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            placeholder="Search candidate, email, or round..."
            className="w-full pl-9 pr-3 py-2 text-xs rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-900 dark:text-zinc-100"
          />
        </div>
        <select
          value={sessionId}
          onChange={(e) => setSessionId(e.target.value)}
          className="px-3 py-2 text-xs rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Sessions</option>
          {sessions.map((s) => (
            <option key={s.id} value={s.id}>
              {s.name} — {s.job_title}
            </option>
          ))}
        </select>
        <select
          value={roundType}
          onChange={(e) => setRoundType(e.target.value)}
          className="px-3 py-2 text-xs rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Round Types</option>
          <option value="mcq">Aptitude / MCQ</option>
          <option value="coding">Coding</option>
          <option value="interview">AI Interview</option>
          <option value="human_interview">Human Interview</option>
        </select>
      </div>

      {/* Queue List */}
      {loading ? (
        <div className="py-14 text-center text-xs text-slate-500 dark:text-zinc-400">Loading review queue...</div>
      ) : error ? (
        <div className="p-4 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-xs text-red-700 dark:text-red-300">
          {error}
        </div>
      ) : items.length === 0 ? (
        <div className="py-12 text-center rounded-xl border border-dashed border-slate-300 dark:border-zinc-800 text-xs text-slate-500 dark:text-zinc-400">
          No assessment attempts match this review queue filter.
        </div>
      ) : (
        <div className="overflow-x-auto border border-slate-200 dark:border-zinc-800 rounded-xl">
          <table className="w-full text-left border-collapse text-xs">
            <thead className="bg-slate-50 dark:bg-zinc-900/80 text-slate-500 dark:text-zinc-400 uppercase tracking-wider text-[10px]">
              <tr>
                <th className="py-3 px-4">Candidate</th>
                <th className="py-3 px-4">Round</th>
                <th className="py-3 px-4">Score / Verification</th>
                <th className="py-3 px-4">Release State</th>
                <th className="py-3 px-4">Email</th>
                <th className="py-3 px-4 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-zinc-800">
              {items.map((item) => (
                <tr key={item.attempt_id} className="hover:bg-slate-50/70 dark:hover:bg-zinc-900/40">
                  <td className="py-3 px-4">
                    <div className="font-semibold text-slate-900 dark:text-white">{item.candidate_name}</div>
                    <div className="text-[11px] text-slate-500 dark:text-zinc-400">{item.candidate_email}</div>
                  </td>
                  <td className="py-3 px-4">
                    <div className="flex items-center gap-1.5 font-medium text-slate-800 dark:text-zinc-200">
                      {roundIcon(item.round_type)}
                      <span>{item.round_name}</span>
                    </div>
                    <div className="text-[11px] text-slate-500 dark:text-zinc-400">{item.job_title}</div>
                  </td>
                  <td className="py-3 px-4">
                    {item.round_type === 'coding' && !item.coding_verified ? (
                      <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-50 dark:bg-amber-950/50 text-amber-700 dark:text-amber-300 border border-amber-200 dark:border-amber-900 text-[10px] font-semibold">
                        <AlertTriangle className="w-3 h-3" /> Unverified
                      </span>
                    ) : item.score !== null && item.score !== undefined ? (
                      <span className="font-bold text-slate-900 dark:text-white">{item.score}%</span>
                    ) : (
                      <span className="text-slate-400">Pending</span>
                    )}
                  </td>
                  <td className="py-3 px-4">
                    <span
                      className={`inline-flex px-2 py-0.5 rounded border text-[10px] font-semibold ${
                        item.email_status === 'unknown_delivery' || item.stale_sending
                          ? 'bg-amber-50 text-amber-800 border-amber-300 dark:bg-amber-950/50 dark:text-amber-200 dark:border-amber-800'
                          : STATE_BADGE[item.release_state] || STATE_BADGE.pending_evaluation
                      }`}
                    >
                      {item.email_status === 'unknown_delivery' || item.stale_sending
                        ? 'Delivery Unknown — Verify in Zoho'
                        : STATE_LABEL[item.release_state] || item.release_state}
                    </span>
                  </td>
                  <td className="py-3 px-4 text-[11px] text-slate-600 dark:text-zinc-400">
                    <div>
                      {item.email_status === 'sent'
                        ? 'Sent'
                        : item.email_status === 'unknown_delivery' || item.stale_sending
                          ? 'Delivery Unknown — Verify in Zoho'
                          : item.email_status === 'sending'
                            ? 'Sending...'
                            : item.email_status === 'failed'
                              ? 'Failed (Retry)'
                              : 'Not sent'}
                    </div>
                    {item.email_provider_request_id && (
                      <div className="text-[10px] font-mono text-slate-400 dark:text-zinc-500 mt-0.5 truncate max-w-[160px]" title={item.email_provider_request_id}>
                        ID: {item.email_provider_request_id}
                      </div>
                    )}
                  </td>
                  <td className="py-3 px-4 text-right">
                    <button
                      onClick={() => openDetail(item.attempt_id)}
                      className="px-3 py-1 rounded-lg bg-slate-900 dark:bg-zinc-100 text-white dark:text-zinc-900 font-semibold text-xs hover:opacity-90 transition"
                    >
                      Review
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Detail Slide-Over Drawer */}
      {selectedId && (
        <div className="fixed inset-0 z-50 bg-black/60 backdrop-blur-sm flex justify-end">
          <div className="w-full max-w-2xl h-full bg-white dark:bg-[#0d0d11] border-l border-slate-200 dark:border-zinc-800 shadow-2xl flex flex-col overflow-hidden">
            <div className="p-4 border-b border-slate-200 dark:border-zinc-800 flex items-center justify-between gap-3">
              <div className="min-w-0">
                <h3 className="text-sm font-bold text-slate-900 dark:text-white truncate">
                  {detail ? `${detail.candidate_name} — ${detail.round_name}` : 'Loading Review...'}
                </h3>
                {detail && (
                  <p className="text-[11px] text-slate-500 dark:text-zinc-400 truncate">
                    {detail.job_title} · Submitted {fmtDate(detail.submitted_at)}
                  </p>
                )}
              </div>
              <div className="flex items-center gap-2 shrink-0">
                {onOpenProctoring && detail && (
                  <button
                    type="button"
                    onClick={() => onOpenProctoring(detail.attempt_id, detail.candidate_email || '')}
                    className="px-2.5 py-1.5 rounded-lg border border-blue-200 dark:border-blue-800 bg-blue-50 hover:bg-blue-100 dark:bg-blue-950/40 dark:hover:bg-blue-950/70 text-blue-700 dark:text-blue-300 text-[11px] font-semibold inline-flex items-center gap-1.5 transition"
                  >
                    <Video className="w-3.5 h-3.5" />
                    Open Proctoring Evidence
                    <ExternalLink className="w-3 h-3" />
                  </button>
                )}
                <button
                  onClick={() => {
                    setSelectedId(null);
                    setDetail(null);
                    setConfirmAction(null);
                  }}
                  className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-zinc-800 text-slate-500"
                  aria-label="Close review drawer"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            {detailLoading || !detail ? (
              <div className="flex-1 flex items-center justify-center text-xs text-slate-500">Loading details...</div>
            ) : (
              <div className="flex-1 overflow-y-auto p-5 space-y-5 text-xs">
                {detailError && (
                  <div className="p-3 rounded-lg border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300">
                    {detailError}
                  </div>
                )}
                {actionSuccess && (
                  <div className="p-3 rounded-lg border border-emerald-200 dark:border-emerald-900 bg-emerald-50 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300">
                    {actionSuccess}
                  </div>
                )}
                {/* Status summary */}
                <div className="flex flex-wrap items-center gap-2">
                  <span
                    className={`px-2.5 py-1 rounded border text-[11px] font-bold ${
                      detail.email_status === 'unknown_delivery' || detail.stale_sending
                        ? 'bg-amber-50 text-amber-800 border-amber-300 dark:bg-amber-950/50 dark:text-amber-200 dark:border-amber-800'
                        : STATE_BADGE[detail.release_state] || STATE_BADGE.pending_evaluation
                    }`}
                  >
                    {detail.email_status === 'unknown_delivery' || detail.stale_sending
                      ? 'Delivery Unknown — Verify in Zoho'
                      : STATE_LABEL[detail.release_state] || detail.release_state}
                  </span>
                  <span className="px-2 py-1 rounded bg-slate-100 dark:bg-zinc-800 text-slate-600 dark:text-zinc-300 text-[11px]">
                    Attempt: {detail.attempt_status}
                  </span>
                  <span className="px-2 py-1 rounded bg-slate-100 dark:bg-zinc-800 text-slate-600 dark:text-zinc-300 text-[11px]">
                    Pipeline Stage: {detail.candidate_pipeline_stage}
                  </span>
                  {detail.email_provider_request_id && (
                    <span className="px-2 py-1 rounded bg-slate-100 dark:bg-zinc-800 text-slate-600 dark:text-zinc-300 text-[10px] font-mono">
                      Zoho Req ID: {detail.email_provider_request_id}
                    </span>
                  )}
                </div>

                {/* Evidence Cards */}
                {detail.mcq && (
                  <div className="p-4 rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50/60 dark:bg-zinc-900/40 space-y-2.5">
                    <div className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                      <ClipboardCheck className="w-4 h-4 text-blue-500" /> MCQ Results (Internal)
                    </div>
                    <p>Score: <strong>{detail.mcq.score !== null ? `${detail.mcq.score}%` : 'Unavailable'}</strong> (Passing threshold: {detail.passing_score}%)</p>
                    <p>Correct: {detail.mcq.correct_count ?? '—'} / {detail.mcq.total_served} · Answered: {detail.mcq.answers_count}</p>
                    {Array.isArray(detail.mcq.questions) && detail.mcq.questions.length > 0 ? (
                      <div className="pt-2 border-t border-slate-200 dark:border-zinc-700 space-y-2 max-h-80 overflow-y-auto">
                        <div className="text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                          Per-Question Breakdown ({detail.mcq.questions.length})
                        </div>
                        {detail.mcq.questions.map((q, idx) => {
                          const selected = q?.candidate_answer ?? q?.selected_answer ?? q?.selected ?? null;
                          const correct = q?.correct_answer ?? q?.answer ?? null;
                          const isCorrect =
                            typeof q?.is_correct === 'boolean'
                              ? q.is_correct
                              : selected !== null && correct !== null
                                ? String(selected) === String(correct)
                                : null;
                          return (
                            <div
                              key={q?.id || `mcq-q-${idx}`}
                              className="p-2.5 rounded-lg border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950/60 space-y-1 text-[11px]"
                            >
                              <div className="flex items-start justify-between gap-2">
                                <span className="font-semibold text-slate-900 dark:text-white whitespace-pre-wrap">
                                  Q{idx + 1}. {q?.question_text || q?.prompt || q?.text || q?.id || 'Question'}
                                </span>
                                {isCorrect !== null && (
                                  <span
                                    className={`px-1.5 py-0.5 rounded border text-[10px] font-bold shrink-0 ${
                                      isCorrect
                                        ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900'
                                        : 'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900'
                                    }`}
                                  >
                                    {isCorrect ? 'Correct' : 'Incorrect'}
                                  </span>
                                )}
                              </div>
                              <div className="text-slate-600 dark:text-zinc-300">
                                Candidate Answer: <span className="font-mono">{selected !== null && selected !== '' ? String(selected) : 'Unanswered'}</span>
                                {correct !== null && correct !== '' ? (
                                  <>
                                    {' · '}Correct Answer: <span className="font-mono">{String(correct)}</span>
                                  </>
                                ) : null}
                              </div>
                            </div>
                          );
                        })}
                      </div>
                    ) : Array.isArray(detail.mcq.answers) && detail.mcq.answers.length > 0 ? (
                      <div className="pt-2 border-t border-slate-200 dark:border-zinc-700 space-y-2 max-h-80 overflow-y-auto">
                        <div className="text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                          Per-Question Answers ({detail.mcq.answers.length})
                        </div>
                        {detail.mcq.answers.map((ans, idx) => (
                          <div
                            key={ans?.question_id || ans?.id || `mcq-a-${idx}`}
                            className="p-2.5 rounded-lg border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950/60 space-y-1 text-[11px]"
                          >
                            <div className="flex items-start justify-between gap-2">
                              <span className="font-semibold text-slate-900 dark:text-white whitespace-pre-wrap">
                                Q{idx + 1}. {ans?.question_text || ans?.prompt || ans?.question_id || 'Question'}
                              </span>
                              {typeof ans?.is_correct === 'boolean' && (
                                <span
                                  className={`px-1.5 py-0.5 rounded border text-[10px] font-bold shrink-0 ${
                                    ans.is_correct
                                      ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900'
                                      : 'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900'
                                  }`}
                                >
                                  {ans.is_correct ? 'Correct' : 'Incorrect'}
                                </span>
                              )}
                            </div>
                            <div className="text-slate-600 dark:text-zinc-300">
                              Selected: <span className="font-mono">{ans?.selected_answer ?? ans?.answer ?? 'Unanswered'}</span>
                              {ans?.correct_answer !== undefined && ans?.correct_answer !== null ? (
                                <>
                                  {' · '}Correct: <span className="font-mono">{String(ans.correct_answer)}</span>
                                </>
                              ) : null}
                            </div>
                          </div>
                        ))}
                      </div>
                    ) : detail.mcq.answers && typeof detail.mcq.answers === 'object' && Object.keys(detail.mcq.answers).length > 0 ? (
                      <div className="pt-2 border-t border-slate-200 dark:border-zinc-700 space-y-1 max-h-60 overflow-y-auto">
                        <div className="text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                          Recorded Answers ({Object.keys(detail.mcq.answers).length})
                        </div>
                        {Object.entries(detail.mcq.answers).map(([qKey, ansVal]) => (
                          <div
                            key={qKey}
                            className="flex items-center justify-between gap-2 px-2.5 py-1.5 rounded border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950/60 text-[11px]"
                          >
                            <span className="font-mono text-slate-600 dark:text-zinc-300 truncate">{qKey}</span>
                            <span className="font-semibold text-slate-900 dark:text-white font-mono">
                              {ansVal !== null && ansVal !== undefined ? String(ansVal) : '—'}
                            </span>
                          </div>
                        ))}
                      </div>
                    ) : null}
                  </div>
                )}

                {detail.coding && (() => {
                  const rawSubmissions = Array.isArray(detail.coding.submissions)
                    ? detail.coding.submissions
                    : Array.isArray(detail.coding.problems)
                      ? detail.coding.problems
                      : [];
                  const hasSourceCode = rawSubmissions.some(
                    (s) => typeof (s?.code ?? s?.source_code ?? s?.solution) === 'string'
                  );
                  return (
                  <div className="p-4 rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50/60 dark:bg-zinc-900/40 space-y-3">
                    <div className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                      <Code2 className="w-4 h-4 text-indigo-500" /> Coding Verification Status
                    </div>
                    {!detail.coding.verified ? (
                      <p className="text-amber-700 dark:text-amber-300 flex items-center gap-1.5">
                        <AlertTriangle className="w-4 h-4 shrink-0" />
                        Pending Verification — unverified coding submissions cannot be released as verified results.
                      </p>
                    ) : (
                      <p>Verified Score: <strong>{detail.score}%</strong></p>
                    )}
                    <p className="text-slate-500 dark:text-zinc-400">
                      Submissions: {detail.coding.submission_count} · Client-reported passed: {detail.coding.client_reported_passed_count} (untrusted)
                    </p>

                    {rawSubmissions.length > 0 && (
                      <div className="pt-2 border-t border-slate-200 dark:border-zinc-700 space-y-2.5">
                        <div className="text-[10px] font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                          {hasSourceCode ? 'Submitted Source Code' : 'Submitted Problems'} ({rawSubmissions.length})
                        </div>
                        {rawSubmissions.map((sub, idx) => {
                          const codeText =
                            typeof sub?.code === 'string'
                              ? sub.code
                              : typeof sub?.source_code === 'string'
                                ? sub.source_code
                                : typeof sub?.solution === 'string'
                                  ? sub.solution
                                  : null;
                          return (
                            <div
                              key={sub?.id || sub?.slug || `code-sub-${idx}`}
                              className="rounded-lg border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-950/70 overflow-hidden"
                            >
                              <div className="px-3 py-2 border-b border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                                <div className="flex flex-wrap items-center gap-1.5">
                                  <span className="font-bold text-slate-900 dark:text-white">
                                    {sub?.title || sub?.slug || `Problem #${idx + 1}`}
                                  </span>
                                  {sub?.language && (
                                    <span className="px-1.5 py-0.5 rounded bg-indigo-50 dark:bg-indigo-950/40 text-indigo-700 dark:text-indigo-300 border border-indigo-200 dark:border-indigo-900 text-[10px] font-mono">
                                      {sub.language}
                                    </span>
                                  )}
                                </div>
                                <div className="flex flex-wrap items-center gap-1.5 text-[10px]">
                                  <span className="text-slate-500 dark:text-zinc-400">
                                    Client-reported: {sub?.client_reported_all_passed ? 'All passed (untrusted)' : 'Not all passed (untrusted)'}
                                  </span>
                                  <span
                                    className={`px-1.5 py-0.5 rounded border font-semibold ${
                                      sub?.verified
                                        ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900'
                                        : 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900'
                                    }`}
                                  >
                                    {sub?.verified ? 'Verified' : 'Unverified'}
                                  </span>
                                </div>
                              </div>
                              {codeText !== null ? (
                                <pre className="p-3 text-[11px] font-mono text-slate-800 dark:text-zinc-100 bg-slate-50/70 dark:bg-[#09090d] overflow-x-auto max-h-72 whitespace-pre">
                                  <code>{codeText || '// (empty submission)'}</code>
                                </pre>
                              ) : (
                                <div className="px-3 py-2 text-[11px] text-slate-500 dark:text-zinc-400">
                                  Source code is not included in this summary payload.
                                </div>
                              )}
                            </div>
                          );
                        })}
                      </div>
                    )}

                    {codingVerifySuccess && (
                      <div className="p-2.5 rounded-lg border border-emerald-200 dark:border-emerald-900 bg-emerald-50 dark:bg-emerald-950/30 text-emerald-700 dark:text-emerald-300 text-[11px]">
                        {codingVerifySuccess}
                      </div>
                    )}

                    {/* Manual Coding Verification Panel */}
                    {(!detail.coding.verified || detail.coding.verification_status === 'pending_verification') &&
                      permissions.can_evaluate && (
                        <div className="pt-3 border-t border-slate-200 dark:border-zinc-700 space-y-2.5">
                          <div className="font-semibold text-slate-900 dark:text-white text-[11px]">
                            Manual Coding Verification (Human Review)
                          </div>
                          {detail.release_state === 'pending_release' ||
                          detail.release_state === 'released' ||
                          detail.release_state === 'release_failed' ? (
                            <p className="text-[11px] text-amber-700 dark:text-amber-300">
                              Manual coding verification is locked because this result is already pending release or released.
                            </p>
                          ) : detail.coding.submission_count === 0 ? (
                            <p className="text-[11px] text-amber-700 dark:text-amber-300">
                              No coding submissions were recorded for this attempt, so manual verification is unavailable.
                            </p>
                          ) : (
                            <form onSubmit={handleVerifyCoding} className="space-y-2.5">
                              {codingVerifyError && (
                                <div className="p-2.5 rounded-lg border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300 text-[11px]">
                                  {codingVerifyError}
                                </div>
                              )}
                              <div className="grid grid-cols-1 sm:grid-cols-3 gap-2">
                                <div>
                                  <label className="block text-[10px] font-semibold text-slate-500 dark:text-zinc-400 mb-1">
                                    Verified Score (0–100)
                                  </label>
                                  <input
                                    type="number"
                                    min="0"
                                    max="100"
                                    step="0.5"
                                    value={codingScoreInput}
                                    onChange={(e) => setCodingScoreInput(e.target.value)}
                                    placeholder="e.g. 75"
                                    className="w-full px-2.5 py-1.5 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-700 text-xs"
                                    required
                                  />
                                </div>
                                <div className="sm:col-span-2">
                                  <label className="block text-[10px] font-semibold text-slate-500 dark:text-zinc-400 mb-1">
                                    Verification Note (required for audit log)
                                  </label>
                                  <input
                                    type="text"
                                    value={codingNoteInput}
                                    onChange={(e) => setCodingNoteInput(e.target.value)}
                                    placeholder="Summarize manual code review and test verification..."
                                    className="w-full px-2.5 py-1.5 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-700 text-xs"
                                    required
                                  />
                                </div>
                              </div>
                              <label className="flex items-start gap-2 text-[11px] text-slate-700 dark:text-zinc-300 cursor-pointer">
                                <input
                                  type="checkbox"
                                  checked={codingVerifyConfirmed}
                                  onChange={(e) => setCodingVerifyConfirmed(e.target.checked)}
                                  className="mt-0.5"
                                />
                                <span>
                                  I have manually reviewed the coding submission and confirm this verified score (does not auto-release or email).
                                </span>
                              </label>
                              <button
                                type="submit"
                                disabled={codingVerifyBusy || !codingVerifyConfirmed || codingScoreInput.trim() === '' || !codingNoteInput.trim()}
                                className="px-3.5 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 disabled:opacity-40 text-white font-semibold text-xs transition"
                              >
                                {codingVerifyBusy ? 'Verifying...' : 'Confirm Verified Score'}
                              </button>
                            </form>
                          )}
                        </div>
                      )}
                  </div>
                  );
                })()}

                {detail.human_interview && (
                  <div className="p-4 rounded-xl border border-cyan-200 dark:border-cyan-900/60 bg-cyan-50/40 dark:bg-cyan-950/20 space-y-2">
                    <div className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                      <Users className="w-4 h-4 text-cyan-500" /> Human Interview Evidence (Internal)
                    </div>
                    <p>
                      Score:{' '}
                      <strong>
                        {detail.human_interview.score !== null && detail.human_interview.score !== undefined
                          ? `${detail.human_interview.score}%`
                          : 'Not scored'}
                      </strong>
                    </p>
                    <p>
                      Scheduled At: <strong>{fmtDate(detail.human_interview.scheduled_at)}</strong>
                    </p>
                    <p className="whitespace-pre-wrap text-slate-700 dark:text-zinc-300">
                      {detail.human_interview.notes || 'No interview notes recorded.'}
                    </p>
                    {safeHttpUrl(detail.human_interview.meeting_url) && (
                      <p>
                        Meeting Link:{' '}
                        <a
                          href={safeHttpUrl(detail.human_interview.meeting_url)}
                          target="_blank"
                          rel="noopener noreferrer"
                          className="text-cyan-700 dark:text-cyan-300 underline break-all"
                        >
                          {safeHttpUrl(detail.human_interview.meeting_url)}
                        </a>
                      </p>
                    )}
                  </div>
                )}

                {detail.ai_interview && (
                  <div className="p-4 rounded-xl border border-purple-200 dark:border-purple-900/60 bg-purple-50/40 dark:bg-purple-950/20 space-y-2">
                    <div className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                      <Bot className="w-4 h-4 text-purple-500" /> AI Interview Evaluation (Confidential · Advisory Only)
                    </div>
                    <p>Score: <strong>{detail.ai_interview.score ?? '—'}%</strong> · Advisory recommendation: <strong>{detail.ai_interview.recommendation_advisory || '—'}</strong></p>
                    <p className="whitespace-pre-wrap text-slate-700 dark:text-zinc-300">{detail.ai_interview.summary || 'No summary generated.'}</p>
                    <p className="text-[11px] text-purple-700 dark:text-purple-300">
                      Internal AI summaries and recommendations are never sent to candidates unless manually rewritten as approved feedback below.
                    </p>
                  </div>
                )}

                {/* Rejection banner if previously rejected */}
                {detail.release?.last_decision === 'rejected' && detail.release?.rejected_reason && (
                  <div className="p-3 rounded-lg border border-amber-200 dark:border-amber-900 bg-amber-50 dark:bg-amber-950/30 text-amber-800 dark:text-amber-200">
                    <strong>Previous release rejected:</strong> {detail.release.rejected_reason} ({detail.release.rejected_by})
                  </div>
                )}

                {/* Actions */}
                <div className="space-y-4 border-t border-slate-200 dark:border-zinc-800 pt-4">
                  {/* Step 1: Mark Evaluated */}
                  {detail.release_state !== 'released' && detail.release_state !== 'release_failed' && detail.attempt_status !== 'evaluated' && (
                    <div className="space-y-2">
                      <h4 className="font-bold text-slate-900 dark:text-white">1. Complete Human Evaluation</h4>
                      <input
                        type="text"
                        value={evalNote}
                        onChange={(e) => setEvalNote(e.target.value)}
                        placeholder="Optional evaluation note..."
                        className="w-full px-3 py-2 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800"
                      />
                      <button
                        disabled={!detail.evaluable || actionBusy || !permissions.can_evaluate}
                        onClick={() => setConfirmAction('evaluate')}
                        className="px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white font-semibold transition"
                      >
                        Mark Evaluated
                      </button>
                      {!detail.evaluable && detail.evaluation_block_reason && (
                        <p className="text-[11px] text-amber-600 dark:text-amber-400">{detail.evaluation_block_reason}</p>
                      )}
                    </div>
                  )}

                  {/* Step 2: Approve / Reject Release (super_admin / hiring_manager only) */}
                  {permissions.can_release && detail.release_state !== 'released' && detail.release_state !== 'release_failed' && detail.attempt_status === 'evaluated' && (
                    <div className="space-y-3 p-4 rounded-xl border border-slate-200 dark:border-zinc-800">
                      <h4 className="font-bold text-slate-900 dark:text-white">2. Approve or Reject Result Release</h4>
                      <textarea
                        rows={3}
                        value={feedbackDraft}
                        onChange={(e) => setFeedbackDraft(e.target.value)}
                        placeholder="Candidate-facing approved feedback (optional; do NOT paste internal notes or AI prompts)..."
                        className="w-full px-3 py-2 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800"
                      />
                      <label className="flex items-center gap-2 text-xs text-slate-700 dark:text-zinc-300 cursor-pointer">
                        <input
                          type="checkbox"
                          checked={includeScore}
                          onChange={(e) => setIncludeScore(e.target.checked)}
                        />
                        Include numeric score in released candidate view / email
                      </label>
                      <input
                        type="text"
                        value={approvalReason}
                        onChange={(e) => setApprovalReason(e.target.value)}
                        placeholder="Approval reason (audit log)..."
                        className="w-full px-3 py-2 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800"
                      />
                      <div className="flex flex-wrap gap-2">
                        <button
                          disabled={actionBusy}
                          onClick={() => setConfirmAction('approve')}
                          className="px-3.5 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 disabled:opacity-40 text-white font-semibold flex items-center gap-1.5"
                        >
                          <CheckCircle2 className="w-3.5 h-3.5" /> Approve Result Release
                        </button>
                      </div>
                      <div className="pt-2 border-t border-slate-200 dark:border-zinc-800 flex gap-2">
                        <input
                          type="text"
                          value={rejectReason}
                          onChange={(e) => setRejectReason(e.target.value)}
                          placeholder="Reason required to reject release..."
                          className="flex-1 px-3 py-1.5 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800"
                        />
                        <button
                          disabled={actionBusy || !rejectReason.trim()}
                          onClick={() => setConfirmAction('reject')}
                          className="px-3 py-1.5 rounded-lg bg-red-600 hover:bg-red-500 disabled:opacity-40 text-white font-semibold flex items-center gap-1"
                        >
                          <XCircle className="w-3.5 h-3.5" /> Reject
                        </button>
                      </div>
                    </div>
                  )}

                  {/* Step 3: Send / Retry / Reconcile Approved Result Email */}
                  {permissions.can_send_email && (detail.release_state === 'released' || detail.release_state === 'release_failed') && (
                    <div className="p-4 rounded-xl border border-slate-200 dark:border-zinc-800 space-y-3">
                      <h4 className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                        <Mail className="w-4 h-4 text-blue-500" /> Approved Candidate Result Email
                      </h4>
                      <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                        Recipient: <strong>{detail.candidate_email}</strong> · Status:{' '}
                        <strong>
                          {detail.release?.email_status === 'unknown_delivery' || detail.stale_sending
                            ? 'Delivery Unknown — Verify in Zoho'
                            : detail.release?.email_status || 'not_sent'}
                        </strong>
                        {Number(detail.release?.email_attempt_count) > 0
                          ? ` · Attempts: ${detail.release.email_attempt_count}`
                          : ''}
                      </p>
                      {(detail.release?.email_provider_request_id || detail.email_provider_request_id) && (
                        <p className="text-[11px] text-slate-600 dark:text-zinc-300 font-mono">
                          Provider Request ID: {detail.release?.email_provider_request_id || detail.email_provider_request_id}
                        </p>
                      )}
                      {detail.release?.email_claimed_at && (
                        <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                          Last claimed: {fmtDate(detail.release.email_claimed_at)}
                        </p>
                      )}
                      {detail.release?.email_last_error && (
                        <p className="text-[11px] text-red-600 dark:text-red-400">Last error: {detail.release.email_last_error}</p>
                      )}
                      {detail.release?.email_reconciled_at && (
                        <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                          Last reconciled by {detail.release.email_reconciled_by || 'admin'} on {fmtDate(detail.release.email_reconciled_at)}
                          {detail.release.email_reconcile_reason ? ` — ${detail.release.email_reconcile_reason}` : ''}
                        </p>
                      )}

                      {detail.release?.email_status === 'unknown_delivery' || detail.stale_sending ? (
                        <div className="p-3 rounded-lg border border-amber-200 dark:border-amber-900 bg-amber-50/70 dark:bg-amber-950/30 space-y-3">
                          <div className="flex items-start gap-2 text-amber-800 dark:text-amber-200 text-[11px]">
                            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                            <span>
                              <strong>Delivery Unknown — Verify in Zoho.</strong> The previous send may have been accepted by Zoho CPaaS.
                              Blind retry is disabled to prevent duplicate candidate emails. Verify delivery in Zoho logs, then reconcile below.
                            </span>
                          </div>
                          <div className="space-y-1.5 text-[11px]">
                            <label className="flex items-center gap-2 cursor-pointer text-slate-800 dark:text-zinc-200">
                              <input
                                type="radio"
                                name="reconcileResolution"
                                value="mark_sent"
                                checked={reconcileResolution === 'mark_sent'}
                                onChange={() => setReconcileResolution('mark_sent')}
                              />
                              Confirmed Sent (Mark Sent)
                            </label>
                            <label className="flex items-center gap-2 cursor-pointer text-slate-800 dark:text-zinc-200">
                              <input
                                type="radio"
                                name="reconcileResolution"
                                value="mark_failed_for_retry"
                                checked={reconcileResolution === 'mark_failed_for_retry'}
                                onChange={() => setReconcileResolution('mark_failed_for_retry')}
                              />
                              Confirmed Not Sent (Allow Retry)
                            </label>
                          </div>
                          {reconcileResolution === 'mark_sent' && (
                            <input
                              type="text"
                              value={reconcileRequestId}
                              onChange={(e) => setReconcileRequestId(e.target.value)}
                              placeholder="Optional Zoho request_id for audit trail..."
                              className="w-full px-3 py-1.5 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 font-mono text-[11px]"
                            />
                          )}
                          <input
                            type="text"
                            value={reconcileReason}
                            onChange={(e) => setReconcileReason(e.target.value)}
                            placeholder="Required verification reason (e.g. Verified delivered in Zoho logs)..."
                            className="w-full px-3 py-1.5 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-[11px]"
                          />
                          <button
                            disabled={actionBusy || !reconcileReason.trim()}
                            onClick={() => setConfirmAction('reconcile')}
                            className="px-3.5 py-1.5 rounded-lg bg-amber-600 hover:bg-amber-500 disabled:opacity-40 text-white font-semibold flex items-center gap-1.5"
                          >
                            <ShieldCheck className="w-3.5 h-3.5" />
                            Reconcile Email Delivery
                          </button>
                        </div>
                      ) : detail.release?.email_status === 'sending' ? (
                        <p className="text-[11px] text-amber-700 dark:text-amber-300">
                          Email delivery is currently in progress. Please wait before retrying.
                        </p>
                      ) : detail.release?.email_status !== 'sent' ? (
                        <button
                          disabled={actionBusy}
                          onClick={() => setConfirmAction('email')}
                          className="px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white font-semibold flex items-center gap-1.5"
                        >
                          <Send className="w-3.5 h-3.5" />
                          {detail.release?.email_status === 'failed' ? 'Retry Result Email' : 'Send Approved Result Email'}
                        </button>
                      ) : null}
                    </div>
                  )}

                  {/* Internal Note */}
                  <form onSubmit={handleAddInternalNote} className="space-y-2">
                    <h4 className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                      <MessageSquare className="w-3.5 h-3.5" /> Internal Note (Never Visible to Candidate)
                    </h4>
                    <div className="flex gap-2">
                      <input
                        type="text"
                        value={internalNote}
                        onChange={(e) => setInternalNote(e.target.value)}
                        placeholder="Add private reviewer note..."
                        className="flex-1 px-3 py-1.5 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800"
                      />
                      <button
                        type="submit"
                        disabled={actionBusy || !internalNote.trim()}
                        className="px-3 py-1.5 rounded-lg bg-slate-800 dark:bg-zinc-200 text-white dark:text-zinc-900 font-semibold disabled:opacity-40"
                      >
                        Save
                      </button>
                    </div>
                  </form>
                </div>

                {/* History Timeline */}
                <div className="border-t border-slate-200 dark:border-zinc-800 pt-4 space-y-2">
                  <h4 className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                    <Clock className="w-3.5 h-3.5" /> Release &amp; Audit History
                  </h4>
                  {history.length === 0 ? (
                    <p className="text-[11px] text-slate-400">No review actions recorded yet.</p>
                  ) : (
                    <div className="space-y-2">
                      {history.map((h) => (
                        <div key={`${h.source}-${h.id}`} className="p-2.5 rounded-lg bg-slate-50 dark:bg-zinc-900/60 border border-slate-200/70 dark:border-zinc-800 text-[11px]">
                          <div className="flex justify-between gap-2">
                            <span className="font-semibold text-slate-800 dark:text-zinc-200">
                              {h.action || h.verdict || h.status}
                            </span>
                            <span className="text-slate-400">{fmtDate(h.timestamp)}</span>
                          </div>
                          <div className="text-slate-500 dark:text-zinc-400">
                            {h.actor_email || 'system'} ({h.source})
                            {h.note ? ` — ${h.note}` : ''}
                            {h.error_summary ? ` — ${h.error_summary}` : ''}
                          </div>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              </div>
            )}

            {/* Explicit Confirmation Modal */}
            {confirmAction && detail && (
              <div className="fixed inset-0 z-60 bg-black/70 flex items-center justify-center p-4">
                <div className="w-full max-w-md rounded-2xl bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-700 p-5 space-y-3 shadow-2xl">
                  <h4 className="text-sm font-bold text-slate-900 dark:text-white">
                    {confirmAction === 'evaluate' && 'Confirm Evaluation'}
                    {confirmAction === 'approve' && 'Confirm Result Release'}
                    {confirmAction === 'reject' && 'Confirm Release Rejection'}
                    {confirmAction === 'email' && 'Confirm Candidate Result Email'}
                    {confirmAction === 'reconcile' && 'Confirm Email Delivery Reconciliation'}
                  </h4>
                  <p className="text-xs text-slate-600 dark:text-zinc-300">
                    {confirmAction === 'evaluate' && 'This marks the attempt evaluated for recruiter review. It will NOT release the score or email the candidate.'}
                    {confirmAction === 'approve' && 'This releases only your approved feedback (and numeric score if checked) in the candidate portal. No email is sent until you explicitly click Send Email, and pipeline stages will not change.'}
                    {confirmAction === 'reject' && 'This records your rejection reason and keeps the result hidden from the candidate.'}
                    {confirmAction === 'email' && `Send the approved result email to ${detail.candidate_email}? This action is audited and does not change the candidate's pipeline stage.`}
                    {confirmAction === 'reconcile' &&
                      (reconcileResolution === 'mark_sent'
                        ? `Mark the result email to ${detail.candidate_email} as confirmed sent${reconcileRequestId.trim() ? ` (Zoho request ID: ${reconcileRequestId.trim()})` : ''}? This locks out further sends and writes an audit entry.`
                        : `Mark the result email to ${detail.candidate_email} as confirmed not sent and unlock retry? Only proceed after confirming in Zoho logs that no email was delivered.`)}
                  </p>
                  <div className="flex justify-end gap-2 pt-2">
                    <button
                      onClick={() => setConfirmAction(null)}
                      disabled={actionBusy}
                      className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700 text-xs font-semibold"
                    >
                      Cancel
                    </button>
                    <button
                      onClick={executeConfirmedAction}
                      disabled={actionBusy}
                      className="px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white text-xs font-semibold disabled:opacity-40"
                    >
                      {actionBusy ? 'Processing...' : 'Confirm'}
                    </button>
                  </div>
                </div>
              </div>
            )}
          </div>
        </div>
      )}
    </div>
  );
}
