import React, { useEffect, useState } from 'react';
import { toast } from 'react-hot-toast';
import {
  X,
  Mail,
  UserCheck,
  Clock,
  ShieldCheck,
  FileText,
  AlertTriangle,
  MessageSquare,
  Send,
  RefreshCw,
  ClipboardCheck,
  Code2,
  Bot,
  Users,
  Lock,
  ExternalLink,
  Video,
  Mic,
  MapPin,
  ShieldAlert,
  Eye,
} from 'lucide-react';
import { adminPipelineAPI, adminProctoringAPI } from '../../lib/api';
import AdminProctoringTab from './AdminProctoringTab';

function formatDate(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return iso;
  }
}

function isSafeHttpUrl(raw) {
  if (!raw || typeof raw !== 'string') return false;
  try {
    const parsed = new URL(raw);
    return parsed.protocol === 'http:' || parsed.protocol === 'https:';
  } catch {
    return false;
  }
}

export default function CandidateDetailDrawer({
  candidateId,
  sessionId = '',
  adminToken,
  allStages = [],
  assignableRecruiters = [],
  permissions = {},
  onClose,
  onUpdated,
  onPrepareEmail,
  onOpenProctoring,
}) {
  const [candidate, setCandidate] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [activeSection, setActiveSection] = useState('overview');

  // Stage transition state (never optimistic — only updates from server response)
  const [targetStage, setTargetStage] = useState('');
  const [reason, setReason] = useState('');
  const [transitionNotes, setTransitionNotes] = useState('');
  const [manualOverride, setManualOverride] = useState(false);
  const [transitionError, setTransitionError] = useState('');
  const [transitioning, setTransitioning] = useState(false);

  // Recruiter assignment
  const [recruiterEmail, setRecruiterEmail] = useState('');
  const [assigning, setAssigning] = useState(false);

  // Internal notes
  const [noteBody, setNoteBody] = useState('');
  const [noteType, setNoteType] = useState('internal');
  const [addingNote, setAddingNote] = useState(false);

  // Edit profile
  const [editing, setEditing] = useState(false);
  const [editForm, setEditForm] = useState({ name: '', email: '', phone: '', location: '' });
  const [savingProfile, setSavingProfile] = useState(false);

  // Proctoring summary state (lazy-loaded on Proctoring tab)
  const [proctoringSessions, setProctoringSessions] = useState([]);
  const [proctoringStorageStatus, setProctoringStorageStatus] = useState(null);
  const [proctoringLoading, setProctoringLoading] = useState(false);
  const [proctoringError, setProctoringError] = useState('');
  const [proctoringDenied, setProctoringDenied] = useState(false);
  const [proctoringLoadedId, setProctoringLoadedId] = useState(null);
  const [proctoringModalAttemptId, setProctoringModalAttemptId] = useState(null);
  const [prevCandidateId, setPrevCandidateId] = useState(candidateId);
  if (candidateId !== prevCandidateId) {
    setPrevCandidateId(candidateId);
    setLoading(true);
    setProctoringSessions([]);
    setProctoringLoadedId(null);
    setProctoringError('');
    setProctoringDenied(false);
    setProctoringModalAttemptId(null);
  }

  const loadDetail = async () => {
    setLoading(true);
    setError('');
    try {
      const data = await adminPipelineAPI.getCandidate(candidateId, sessionId, adminToken);
      setCandidate(data);
      setRecruiterEmail(data.assigned_recruiter_email || '');
      setEditForm({
        name: data.name || '',
        email: data.email || '',
        phone: data.phone || '',
        location: data.location || '',
      });
      const firstNext = data.allowed_next_stages?.[0] || '';
      setTargetStage(firstNext);
      setTransitionError('');
    } catch (err) {
      setError(err.message || 'Failed to load candidate details.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (candidateId) {
      let cancelled = false;
      adminPipelineAPI
        .getCandidate(candidateId, sessionId, adminToken)
        .then((data) => {
          if (cancelled) return;
          setCandidate(data);
          setError('');
          setRecruiterEmail(data.assigned_recruiter_email || '');
          setEditForm({
            name: data.name || '',
            email: data.email || '',
            phone: data.phone || '',
            location: data.location || '',
          });
          setTargetStage(data.allowed_next_stages?.[0] || '');
          setTransitionError('');
        })
        .catch((err) => {
          if (!cancelled) setError(err.message || 'Failed to load candidate details.');
        })
        .finally(() => {
          if (!cancelled) setLoading(false);
        });
      return () => {
        cancelled = true;
      };
    }
  }, [candidateId, sessionId, adminToken]);

  const loadProctoring = async (targetCandId) => {
    const cid = targetCandId || candidate?.id;
    if (!cid) return;
    setProctoringLoading(true);
    setProctoringError('');
    setProctoringDenied(false);
    try {
      const data = await adminProctoringAPI.listSessions({ candidate_id: cid }, adminToken);
      setProctoringSessions(data?.items || []);
      setProctoringStorageStatus(data?.storage_status || null);
      setProctoringLoadedId(cid);
    } catch (err) {
      if (err.status === 401 || err.status === 403) {
        setProctoringDenied(true);
        setProctoringSessions([]);
        setProctoringLoadedId(cid);
      } else {
        setProctoringError(err.message || 'Failed to load proctoring sessions.');
        setProctoringLoadedId(cid);
      }
    } finally {
      setProctoringLoading(false);
    }
  };

  useEffect(() => {
    if (activeSection !== 'proctoring' || !candidate?.id || proctoringLoadedId === candidate.id) {
      return;
    }
    const cid = candidate.id;
    let cancelled = false;
    adminProctoringAPI
      .listSessions({ candidate_id: cid }, adminToken)
      .then((data) => {
        if (cancelled) return;
        setProctoringDenied(false);
        setProctoringError('');
        setProctoringSessions(data?.items || []);
        setProctoringStorageStatus(data?.storage_status || null);
        setProctoringLoadedId(cid);
      })
      .catch((err) => {
        if (cancelled) return;
        if (err.status === 401 || err.status === 403) {
          setProctoringDenied(true);
          setProctoringSessions([]);
        } else {
          setProctoringError(err.message || 'Failed to load proctoring sessions.');
        }
        setProctoringLoadedId(cid);
      })
      .finally(() => {
        if (!cancelled) setProctoringLoading(false);
      });
    return () => {
      cancelled = true;
    };
  }, [activeSection, candidate?.id, proctoringLoadedId, adminToken]);

  const handleTransition = async (e) => {
    e.preventDefault();
    if (!candidate || !targetStage) return;
    setTransitioning(true);
    setTransitionError('');
    const idemKey = `ui-${candidate.id}-${candidate.version}-${targetStage}-${Date.now()}`;
    try {
      const res = await adminPipelineAPI.transitionStage(
        candidate.id,
        {
          to_stage: targetStage,
          reason: reason.trim(),
          notes: transitionNotes.trim(),
          manual_override: manualOverride,
          expected_version: candidate.version,
          idempotency_key: idemKey,
          session_id: candidate.session_id,
        },
        adminToken
      );
      setCandidate(res.candidate);
      setReason('');
      setTransitionNotes('');
      setManualOverride(false);
      setTargetStage(res.candidate.allowed_next_stages?.[0] || '');
      toast.success(`Stage updated to ${res.candidate.pipeline_stage_label}`);
      onUpdated?.(res.candidate);
    } catch (err) {
      setTransitionError(err.message || 'Stage transition rejected by server.');
      toast.error(err.message || 'Stage transition failed');
    } finally {
      setTransitioning(false);
    }
  };

  const handleAssignRecruiter = async () => {
    if (!candidate) return;
    setAssigning(true);
    try {
      await adminPipelineAPI.assignRecruiter(
        candidate.id,
        { assigned_recruiter_email: recruiterEmail, session_id: candidate.session_id },
        adminToken
      );
      toast.success('Recruiter assignment updated.');
      await loadDetail();
      onUpdated?.();
    } catch (err) {
      toast.error(err.message || 'Failed to assign recruiter');
    } finally {
      setAssigning(false);
    }
  };

  const handleAddNote = async (e) => {
    e.preventDefault();
    if (!candidate || !noteBody.trim()) return;
    setAddingNote(true);
    try {
      await adminPipelineAPI.addNote(
        candidate.id,
        { body: noteBody.trim(), note_type: noteType, session_id: candidate.session_id },
        adminToken
      );
      setNoteBody('');
      toast.success('Internal note added.');
      await loadDetail();
    } catch (err) {
      toast.error(err.message || 'Failed to save note');
    } finally {
      setAddingNote(false);
    }
  };

  const handleSaveProfile = async (e) => {
    e.preventDefault();
    if (!candidate) return;
    setSavingProfile(true);
    try {
      const res = await adminPipelineAPI.updateCandidate(
        candidate.id,
        { ...editForm, session_id: candidate.session_id },
        adminToken
      );
      setCandidate(res.candidate);
      setEditing(false);
      toast.success('Candidate profile updated.');
      onUpdated?.(res.candidate);
    } catch (err) {
      toast.error(err.message || 'Failed to update profile');
    } finally {
      setSavingProfile(false);
    }
  };

  const renderAssessmentGroup = (title, Icon, rows) => (
    <div className="rounded-xl border border-slate-200 dark:border-zinc-800 p-4 space-y-2.5 bg-slate-50/50 dark:bg-zinc-900/40">
      <h4 className="text-xs font-bold text-slate-800 dark:text-zinc-200 flex items-center gap-2 uppercase tracking-wider">
        <Icon className="w-4 h-4 text-blue-500" />
        <span>{title}</span>
        <span className="ml-auto text-[10px] font-semibold px-2 py-0.5 rounded-full bg-slate-200 dark:bg-zinc-800 text-slate-600 dark:text-zinc-300">
          {rows.length}
        </span>
      </h4>
      {rows.length === 0 ? (
        <p className="text-xs text-slate-500 dark:text-zinc-500">No attempts recorded.</p>
      ) : (
        <div className="space-y-2">
          {rows.map((att) => (
            <div key={att.attempt_id} className="rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-white dark:bg-[#121217] p-3 text-xs space-y-1.5">
              <div className="flex flex-wrap items-center justify-between gap-2">
                <span className="font-bold text-slate-900 dark:text-white">
                  Round {att.round_number}: {att.round_name}
                </span>
                <div className="flex items-center gap-2">
                  <span className="px-2 py-0.5 rounded-full bg-slate-100 dark:bg-zinc-800 text-[10px] font-bold uppercase text-slate-600 dark:text-zinc-300">
                    Invite: {att.invitation_status}
                  </span>
                  <span className="px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-600 dark:text-blue-400 text-[10px] font-bold uppercase">
                    {att.status}
                  </span>
                </div>
              </div>
              <div className="flex flex-wrap gap-4 text-slate-600 dark:text-zinc-400">
                <span>Score: <strong className="text-slate-900 dark:text-white">{att.score !== null && att.score !== undefined ? att.score : '—'}</strong>{att.passing_score ? ` / pass ${att.passing_score}` : ''}</span>
                <span>Submitted: {formatDate(att.submitted_at)}</span>
                {att.token_prefix && <span className="font-mono">Token: {att.token_prefix}…</span>}
              </div>
              {att.interview_summary && (
                <p className="text-slate-600 dark:text-zinc-300 pt-1 border-t border-slate-100 dark:border-zinc-800">
                  <strong>AI Summary (advisory only):</strong> {att.interview_summary}
                </p>
              )}
              {att.human_interview_notes && (
                <p className="text-slate-600 dark:text-zinc-300 pt-1 border-t border-slate-100 dark:border-zinc-800">
                  <strong>Human Interview Notes:</strong> {att.human_interview_notes}
                </p>
              )}
              {isSafeHttpUrl(att.human_interview_meeting_url) && (
                <a
                  href={att.human_interview_meeting_url}
                  target="_blank"
                  rel="noopener noreferrer"
                  className="inline-flex items-center gap-1 text-blue-600 dark:text-blue-400 hover:underline font-medium"
                >
                  Meeting Link <ExternalLink className="w-3 h-3" />
                </a>
              )}
            </div>
          ))}
        </div>
      )}
    </div>
  );

  return (
    <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex justify-end">
      <div className="w-full max-w-3xl h-full bg-white dark:bg-[#0f0f14] border-l border-slate-200 dark:border-zinc-800 shadow-2xl flex flex-col overflow-hidden">
        {/* Header */}
        <div className="px-6 py-4 border-b border-slate-200 dark:border-zinc-800 flex items-start justify-between gap-4 bg-slate-50/70 dark:bg-[#121217]">
          <div className="min-w-0">
            {candidate ? (
              <>
                <div className="flex flex-wrap items-center gap-2">
                  <h2 className="text-lg font-bold text-slate-900 dark:text-white truncate">{candidate.name}</h2>
                  <span className="px-2.5 py-0.5 rounded-full text-[11px] font-bold bg-blue-600 text-white">
                    {candidate.pipeline_stage_label}
                  </span>
                  <span className="px-2 py-0.5 rounded-full text-[10px] font-semibold bg-slate-200 dark:bg-zinc-800 text-slate-600 dark:text-zinc-300">
                    {candidate.is_registered_seeker ? 'Registered Seeker' : 'External Candidate'}
                  </span>
                </div>
                <p className="text-xs text-slate-500 dark:text-zinc-400 mt-1">
                  {candidate.job_title} ({candidate.session_name}) · {candidate.normalized_email} · v{candidate.version}
                </p>
              </>
            ) : (
              <h2 className="text-base font-bold text-slate-900 dark:text-white">Candidate Details</h2>
            )}
          </div>
          <div className="flex items-center gap-2 shrink-0">
            {candidate && onPrepareEmail && (
              <button
                type="button"
                onClick={() => onPrepareEmail(candidate)}
                className="px-3 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-xs font-bold flex items-center gap-1.5"
                title="Open Mail Studio pre-filled (no email sent automatically)"
              >
                <Mail className="w-3.5 h-3.5" /> Prepare Email
              </button>
            )}
            <button
              type="button"
              onClick={loadDetail}
              className="p-1.5 rounded-lg border border-slate-200 dark:border-zinc-700 text-slate-500 hover:text-slate-900 dark:hover:text-white"
              title="Refresh"
            >
              <RefreshCw className={`w-4 h-4 ${loading ? 'animate-spin' : ''}`} />
            </button>
            <button
              type="button"
              onClick={onClose}
              aria-label="Close drawer"
              className="p-1.5 rounded-lg text-slate-400 hover:text-slate-800 dark:hover:text-white"
            >
              <X className="w-5 h-5" />
            </button>
          </div>
        </div>

        {/* Sub-nav */}
        <div className="px-6 py-2.5 border-b border-slate-200 dark:border-zinc-800 flex flex-wrap gap-1.5 bg-white dark:bg-[#121217]">
          {[
            ['overview', 'Overview & Stage'],
            ['assessments', 'Assessments'],
            ['proctoring', 'Proctoring'],
            ['history', 'Stage History'],
            ['notes', 'Internal Notes'],
            ['emails', 'Email History'],
          ].map(([id, label]) => (
            <button
              key={id}
              type="button"
              onClick={() => setActiveSection(id)}
              className={`px-3 py-1 rounded-lg text-xs font-semibold transition ${
                activeSection === id
                  ? 'bg-slate-900 text-white dark:bg-zinc-100 dark:text-zinc-950'
                  : 'text-slate-600 dark:text-zinc-400 hover:bg-slate-100 dark:hover:bg-zinc-800'
              }`}
            >
              {label}
            </button>
          ))}
        </div>

        {/* Content */}
        <div className="flex-1 overflow-y-auto p-6 space-y-6 text-sm">
          {loading ? (
            <div className="py-16 text-center text-xs text-slate-500 dark:text-zinc-400">
              Loading candidate profile...
            </div>
          ) : error ? (
            <div role="alert" className="rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 p-4 text-xs text-red-700 dark:text-red-300">
              {error}
            </div>
          ) : candidate ? (
            <>
              {/* Privacy guard banner */}
              <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900/50 px-3.5 py-2 text-[11px] text-slate-500 dark:text-zinc-400 flex items-center gap-2">
                <Lock className="w-3.5 h-3.5 shrink-0 text-emerald-500" />
                <span>
                  Human review required: AI scores never advance candidates automatically. Sensitive GPS coordinates and raw recording metadata are excluded from this profile.
                </span>
              </div>

              {activeSection === 'overview' && (
                <div className="space-y-5">
                  {/* Duplicate soft warnings */}
                  {(candidate.duplicate_warnings?.phone_soft_matches?.length > 0 ||
                    candidate.duplicate_warnings?.cross_session_email_matches?.length > 0 ||
                    candidate.duplicate_warnings?.exact_email_matches?.length > 0) && (
                    <div className="rounded-xl border border-amber-200 dark:border-amber-900/60 bg-amber-50 dark:bg-amber-950/30 p-3.5 text-xs text-amber-800 dark:text-amber-200 space-y-1">
                      <p className="font-bold flex items-center gap-1.5">
                        <AlertTriangle className="w-4 h-4" /> Potential Duplicate Notice (Manual Review Only)
                      </p>
                      {candidate.duplicate_warnings.exact_email_matches?.map((m) => (
                        <p key={m.id}>Same-session email match: {m.name} ({m.normalized_email})</p>
                      ))}
                      {candidate.duplicate_warnings.phone_soft_matches?.map((m) => (
                        <p key={m.id}>Phone soft-match: {m.name} · {m.phone} ({m.pipeline_stage_label})</p>
                      ))}
                      {candidate.duplicate_warnings.cross_session_email_matches?.map((m) => (
                        <p key={m.id}>Also applied to: {m.job_title} ({m.pipeline_stage_label})</p>
                      ))}
                    </div>
                  )}

                  {/* Profile Details */}
                  <div className="rounded-xl border border-slate-200 dark:border-zinc-800 p-4 bg-white dark:bg-[#121217] space-y-3">
                    <div className="flex items-center justify-between">
                      <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                        Profile &amp; Application
                      </h3>
                      {permissions.can_manage && !editing && (
                        <button
                          type="button"
                          onClick={() => setEditing(true)}
                          className="text-xs font-semibold text-blue-600 dark:text-blue-400 hover:underline"
                        >
                          Edit Profile
                        </button>
                      )}
                    </div>

                    {editing ? (
                      <form onSubmit={handleSaveProfile} className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                        <input
                          value={editForm.name}
                          onChange={(e) => setEditForm({ ...editForm, name: e.target.value })}
                          placeholder="Full name"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        <input
                          value={editForm.email}
                          onChange={(e) => setEditForm({ ...editForm, email: e.target.value })}
                          placeholder="Email"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        <input
                          value={editForm.phone}
                          onChange={(e) => setEditForm({ ...editForm, phone: e.target.value })}
                          placeholder="Phone"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        <input
                          value={editForm.location}
                          onChange={(e) => setEditForm({ ...editForm, location: e.target.value })}
                          placeholder="Location"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        <div className="sm:col-span-2 flex justify-end gap-2">
                          <button type="button" onClick={() => setEditing(false)} className="px-3 py-1 rounded-lg border border-slate-200 dark:border-zinc-700">
                            Cancel
                          </button>
                          <button type="submit" disabled={savingProfile} className="px-3 py-1 rounded-lg bg-blue-600 text-white font-bold">
                            {savingProfile ? 'Saving...' : 'Save'}
                          </button>
                        </div>
                      </form>
                    ) : (
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3 text-xs">
                        <div><span className="text-slate-400">Email:</span> <strong className="text-slate-800 dark:text-zinc-200 font-mono">{candidate.normalized_email || '—'}</strong></div>
                        <div><span className="text-slate-400">Phone:</span> <strong className="text-slate-800 dark:text-zinc-200">{candidate.phone || '—'}</strong></div>
                        <div><span className="text-slate-400">Location:</span> <strong className="text-slate-800 dark:text-zinc-200">{candidate.location || '—'}</strong></div>
                        <div><span className="text-slate-400">Source:</span> <strong className="text-slate-800 dark:text-zinc-200">{candidate.source}</strong></div>
                        <div><span className="text-slate-400">Applied:</span> <strong className="text-slate-800 dark:text-zinc-200">{formatDate(candidate.applied_at)}</strong></div>
                        <div><span className="text-slate-400">Resume Match (advisory):</span> <strong className="text-slate-800 dark:text-zinc-200">{candidate.match_score !== null && candidate.match_score !== undefined ? `${candidate.match_score}%` : '—'}</strong></div>
                        <div className="sm:col-span-2 flex items-center gap-2">
                          <FileText className="w-3.5 h-3.5 text-slate-400" />
                          <span className="text-slate-400">Resume:</span>
                          {isSafeHttpUrl(candidate.resume_reference?.url) ? (
                            <a href={candidate.resume_reference.url} target="_blank" rel="noopener noreferrer" className="text-blue-600 hover:underline font-medium">
                              {candidate.resume_reference.filename}
                            </a>
                          ) : candidate.resume_reference ? (
                            <span className="text-slate-700 dark:text-zinc-300 font-mono">{candidate.resume_reference.filename}</span>
                          ) : (
                            <span className="text-slate-500">Not uploaded</span>
                          )}
                        </div>
                        {candidate.application?.cover_note && (
                          <div className="sm:col-span-2 pt-2 border-t border-slate-100 dark:border-zinc-800">
                            <span className="text-slate-400 block mb-0.5">Application Cover Note:</span>
                            <p className="text-slate-700 dark:text-zinc-300">{candidate.application.cover_note}</p>
                          </div>
                        )}
                        {candidate.accommodations && Object.keys(candidate.accommodations).length > 0 && (
                          <div className="sm:col-span-2 pt-2 border-t border-slate-100 dark:border-zinc-800 flex items-center gap-2">
                            <ShieldCheck className="w-4 h-4 text-emerald-500" />
                            <span className="text-slate-700 dark:text-zinc-300">
                              Accommodations recorded: {candidate.accommodations.waive_location ? 'Authorized location waiver active' : 'Custom accommodation settings present'}
                            </span>
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Assigned Recruiter */}
                  <div className="rounded-xl border border-slate-200 dark:border-zinc-800 p-4 bg-white dark:bg-[#121217] space-y-2.5">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400 flex items-center gap-1.5">
                      <UserCheck className="w-4 h-4 text-blue-500" /> Assigned Recruiter
                    </h3>
                    <div className="flex flex-wrap gap-2">
                      <select
                        value={recruiterEmail}
                        disabled={!permissions.can_assign}
                        onChange={(e) => setRecruiterEmail(e.target.value)}
                        className="flex-1 min-w-[200px] rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-xs disabled:opacity-60"
                      >
                        <option value="">Unassigned</option>
                        {assignableRecruiters.map((r) => (
                          <option key={r.email} value={r.email}>{r.full_name} ({r.email})</option>
                        ))}
                      </select>
                      {permissions.can_assign && (
                        <button
                          type="button"
                          onClick={handleAssignRecruiter}
                          disabled={assigning}
                          className="px-4 py-2 rounded-xl bg-slate-900 dark:bg-zinc-100 text-white dark:text-zinc-950 text-xs font-bold disabled:opacity-40"
                        >
                          {assigning ? 'Saving...' : 'Assign'}
                        </button>
                      )}
                    </div>
                  </div>

                  {/* Centralized Stage Transition */}
                  <div className="rounded-xl border border-slate-200 dark:border-zinc-800 p-4 bg-white dark:bg-[#121217] space-y-3">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                      Move Recruitment Stage
                    </h3>
                    {!permissions.can_transition ? (
                      <p className="text-xs text-slate-500 dark:text-zinc-400">
                        Read-only role: you do not have permission to change candidate stages.
                      </p>
                    ) : (
                      <form onSubmit={handleTransition} className="space-y-3 text-xs">
                        {transitionError && (
                          <div role="alert" className="rounded-lg border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/30 px-3 py-2 text-red-700 dark:text-red-300">
                            {transitionError}
                          </div>
                        )}
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                          <label className="block space-y-1">
                            <span className="font-semibold text-slate-600 dark:text-zinc-300">Target Stage</span>
                            <select
                              value={targetStage}
                              onChange={(e) => setTargetStage(e.target.value)}
                              className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                            >
                              <option value="">Select stage...</option>
                              {allStages
                                .filter((s) => s.id !== candidate.pipeline_stage)
                                .map((s) => {
                                  const isStandard = candidate.allowed_next_stages?.includes(s.id);
                                  return (
                                    <option key={s.id} value={s.id}>
                                      {s.label}{isStandard ? '' : ' (requires override)'}
                                    </option>
                                  );
                                })}
                            </select>
                          </label>
                          <label className="flex items-end pb-2 gap-2 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={manualOverride}
                              onChange={(e) => setManualOverride(e.target.checked)}
                              className="h-4 w-4 rounded"
                            />
                            <span className="text-slate-700 dark:text-zinc-300 font-medium">
                              Manual override (skip/reopen with reason)
                            </span>
                          </label>
                        </div>
                        <input
                          type="text"
                          value={reason}
                          onChange={(e) => setReason(e.target.value)}
                          placeholder="Reason for stage change (required for overrides)"
                          className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                        />
                        <textarea
                          rows={2}
                          value={transitionNotes}
                          onChange={(e) => setTransitionNotes(e.target.value)}
                          placeholder="Optional transition notes (recorded in immutable stage history)"
                          className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                        />
                        <div className="flex items-center justify-between gap-2">
                          <span className="text-[11px] text-slate-500">
                            Stage changes do NOT send real emails automatically.
                          </span>
                          <button
                            type="submit"
                            disabled={!targetStage || transitioning}
                            className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-bold disabled:opacity-40"
                          >
                            {transitioning ? 'Updating...' : 'Update Stage'}
                          </button>
                        </div>
                      </form>
                    )}
                  </div>
                </div>
              )}

              {activeSection === 'assessments' && (
                <div className="space-y-4">
                  {renderAssessmentGroup('Aptitude / MCQ Assessment', ClipboardCheck, candidate.assessments?.aptitude || [])}
                  {renderAssessmentGroup('Technical / Coding Assessment', Code2, candidate.assessments?.coding || [])}
                  {renderAssessmentGroup('AI Interview', Bot, candidate.assessments?.ai_interview || [])}
                  {renderAssessmentGroup('Human Interview', Users, candidate.assessments?.human_interview || [])}
                </div>
              )}

              {activeSection === 'proctoring' && (
                <div className="space-y-4">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-xs text-slate-500 dark:text-zinc-400">
                      Human evidence review only — proctoring never automatically rejects, disqualifies, or hires a candidate.
                    </p>
                    <button
                      type="button"
                      onClick={() => loadProctoring(candidate.id)}
                      disabled={proctoringLoading}
                      className="px-3 py-1 rounded-lg border border-slate-200 dark:border-zinc-700 text-xs font-semibold flex items-center gap-1.5 text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-50"
                    >
                      <RefreshCw className={`w-3.5 h-3.5 ${proctoringLoading ? 'animate-spin' : ''}`} />
                      Refresh
                    </button>
                  </div>

                  {proctoringStorageStatus &&
                    (proctoringStorageStatus.configured === false || proctoringStorageStatus.verified_live === false) && (
                      <div className="rounded-xl border border-amber-200 dark:border-amber-900/60 bg-amber-50/70 dark:bg-amber-950/30 px-3.5 py-2 text-[11px] text-amber-800 dark:text-amber-200 flex items-center gap-2">
                        <AlertTriangle className="w-4 h-4 shrink-0" />
                        <span>Storage not live-verified / unconfigured — metadata is shown, media playback may be unavailable.</span>
                      </div>
                    )}

                  {proctoringDenied ? (
                    <div className="p-6 rounded-xl border border-red-200 dark:border-red-900 bg-red-50/70 dark:bg-red-950/30 text-center space-y-1.5">
                      <ShieldAlert className="w-6 h-6 text-red-500 mx-auto" />
                      <div className="text-xs font-bold text-red-700 dark:text-red-300">Access Restricted</div>
                      <p className="text-[11px] text-red-600 dark:text-red-400">
                        Your role does not have permission to view this candidate&apos;s proctoring evidence.
                      </p>
                    </div>
                  ) : proctoringLoading ? (
                    <div className="py-12 text-center text-xs text-slate-500 dark:text-zinc-400">
                      Loading proctoring sessions...
                    </div>
                  ) : proctoringError ? (
                    <div role="alert" className="rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 p-3.5 text-xs text-red-700 dark:text-red-300">
                      {proctoringError}
                    </div>
                  ) : proctoringSessions.length === 0 ? (
                    <div className="py-10 text-center rounded-xl border border-dashed border-slate-300 dark:border-zinc-800 text-xs text-slate-500 dark:text-zinc-400">
                      No proctoring sessions recorded for this candidate.
                    </div>
                  ) : (
                    <div className="space-y-3">
                      {proctoringSessions.map((ps) => {
                        const attId = ps.attempt_id || ps.id;
                        const videoCount = Number(ps.video_chunks_uploaded ?? ps.video_chunks_count ?? 0);
                        const audioCount = Number(ps.audio_chunks_uploaded ?? ps.audio_chunks_count ?? 0);
                        const gpsCount = Number(ps.location_samples_count ?? 0);
                        const gapCount = Number(ps.gap_count ?? 0);
                        const failCount = Number(ps.failed_chunks_count ?? 0);
                        const reviewLabel = String(ps.review_status || 'pending_review').replace(/[_-]+/g, ' ');
                        const recLabel = String(ps.recording_status || 'pending').replace(/[_-]+/g, ' ');
                        return (
                          <div
                            key={attId}
                            className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-4 space-y-3 text-xs"
                          >
                            <div className="flex flex-wrap items-start justify-between gap-2">
                              <div>
                                <div className="font-bold text-slate-900 dark:text-white">
                                  {ps.round?.name || ps.round_name || 'Assessment Round'}
                                </div>
                                <div className="text-[11px] text-slate-500 dark:text-zinc-400">
                                  Recording: <span className="capitalize">{recLabel}</span>
                                  {ps.session_state ? ` · State: ${String(ps.session_state).replace(/[_-]+/g, ' ')}` : ''}
                                  {' · '}Updated {formatDate(ps.last_heartbeat_at || ps.recording_ended_at || ps.updated_at || ps.created_at)}
                                </div>
                              </div>
                              <span
                                className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase border ${
                                  ps.review_status === 'cleared'
                                    ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900'
                                    : ps.review_status === 'flagged'
                                      ? 'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900'
                                      : ps.review_status === 'needs_investigation'
                                        ? 'bg-purple-50 text-purple-700 border-purple-200 dark:bg-purple-950/40 dark:text-purple-300 dark:border-purple-900'
                                        : ps.review_status === 'in_review'
                                          ? 'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-900'
                                          : 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900'
                                }`}
                              >
                                {reviewLabel}
                              </span>
                            </div>

                            <div className="flex flex-wrap items-center gap-2 text-[11px]">
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300 font-semibold">
                                <Video className="w-3.5 h-3.5 text-blue-500" />
                                Camera: {videoCount} seg
                              </span>
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300 font-semibold">
                                <Mic className="w-3.5 h-3.5 text-indigo-500" />
                                Audio: {audioCount} seg
                              </span>
                              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300 font-semibold">
                                <MapPin className="w-3.5 h-3.5 text-emerald-500" />
                                GPS: {ps.location_mode ? `${String(ps.location_mode).replace(/[_-]+/g, ' ')} (${gpsCount})` : `${gpsCount} pts`}
                              </span>
                              {(gapCount > 0 || failCount > 0) && (
                                <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded bg-amber-50 text-amber-700 border border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900 font-semibold">
                                  <AlertTriangle className="w-3.5 h-3.5" />
                                  {gapCount} gap{gapCount === 1 ? '' : 's'} · {failCount} fail
                                </span>
                              )}
                            </div>

                            <div className="flex justify-end pt-1 border-t border-slate-100 dark:border-zinc-800">
                              <button
                                type="button"
                                onClick={() => {
                                  if (onOpenProctoring) {
                                    onOpenProctoring(candidate, ps);
                                  } else {
                                    setProctoringModalAttemptId(attId);
                                  }
                                }}
                                className="px-3 py-1.5 rounded-lg bg-slate-900 dark:bg-zinc-100 text-white dark:text-zinc-900 text-xs font-bold flex items-center gap-1.5 hover:opacity-90 transition"
                              >
                                <Eye className="w-3.5 h-3.5" />
                                Open Evidence Review
                              </button>
                            </div>
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}

              {activeSection === 'history' && (
                <div className="space-y-3">
                  <p className="text-xs text-slate-500 dark:text-zinc-400">
                    Immutable transition ledger — events cannot be edited or deleted.
                  </p>
                  {(candidate.stage_history || []).length === 0 ? (
                    <p className="text-xs text-slate-500 py-8 text-center">No stage transitions recorded yet.</p>
                  ) : (
                    <ol className="space-y-2.5 border-l-2 border-slate-200 dark:border-zinc-800 pl-4">
                      {candidate.stage_history.map((evt) => (
                        <li key={evt.id} className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-3 text-xs space-y-1">
                          <div className="flex flex-wrap items-center justify-between gap-2">
                            <span className="font-bold text-slate-900 dark:text-white">
                              {evt.from_stage_label ? `${evt.from_stage_label} → ` : 'Added → '}
                              {evt.to_stage_label}
                              {evt.metadata?.manual_override && (
                                <span className="ml-2 px-1.5 py-0.5 rounded bg-amber-500/15 text-amber-600 dark:text-amber-400 text-[10px]">
                                  Override
                                </span>
                              )}
                            </span>
                            <span className="text-[11px] text-slate-400 flex items-center gap-1">
                              <Clock className="w-3 h-3" /> {formatDate(evt.created_at)}
                            </span>
                          </div>
                          <p className="text-slate-600 dark:text-zinc-300">{evt.reason}</p>
                          {evt.notes && <p className="text-slate-500 dark:text-zinc-400 italic">Notes: {evt.notes}</p>}
                          <p className="text-[11px] text-slate-400">Actor: {evt.changed_by} ({evt.actor_type})</p>
                        </li>
                      ))}
                    </ol>
                  )}
                </div>
              )}

              {activeSection === 'notes' && (
                <div className="space-y-4">
                  <div className="rounded-lg bg-amber-50 dark:bg-amber-950/30 border border-amber-200 dark:border-amber-900/50 px-3 py-2 text-[11px] text-amber-800 dark:text-amber-300 font-medium">
                    Internal only — recruiter and human interview notes are never exposed to candidates.
                  </div>

                  <form onSubmit={handleAddNote} className="space-y-2.5 text-xs">
                    <div className="flex gap-2">
                      <select
                        value={noteType}
                        onChange={(e) => setNoteType(e.target.value)}
                        className="rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                      >
                        <option value="internal">Internal Note</option>
                        <option value="human_interview">Human Interview Note</option>
                        <option value="accommodation">Accommodation Note</option>
                      </select>
                    </div>
                    <textarea
                      rows={3}
                      value={noteBody}
                      onChange={(e) => setNoteBody(e.target.value)}
                      placeholder="Write an internal note..."
                      className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                    />
                    <div className="flex justify-end">
                      <button
                        type="submit"
                        disabled={addingNote || !noteBody.trim()}
                        className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-bold flex items-center gap-1.5 disabled:opacity-40"
                      >
                        <Send className="w-3.5 h-3.5" />
                        {addingNote ? 'Saving...' : 'Add Note'}
                      </button>
                    </div>
                  </form>

                  <div className="space-y-2">
                    {(candidate.notes || []).length === 0 ? (
                      <p className="text-xs text-slate-500 text-center py-6">No internal notes yet.</p>
                    ) : (
                      candidate.notes.map((n) => (
                        <div key={n.id} className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-3 text-xs space-y-1">
                          <div className="flex items-center justify-between text-[11px] text-slate-400">
                            <span className="font-bold text-slate-700 dark:text-zinc-200 flex items-center gap-1.5">
                              <MessageSquare className="w-3.5 h-3.5 text-blue-500" />
                              {n.note_type.replace('_', ' ')} · {n.author_email}
                            </span>
                            <span>{formatDate(n.created_at)}</span>
                          </div>
                          <p className="text-slate-700 dark:text-zinc-300 whitespace-pre-wrap">{n.body}</p>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              )}

              {activeSection === 'emails' && (
                <div className="space-y-3">
                  <div className="flex items-center justify-between">
                    <p className="text-xs text-slate-500 dark:text-zinc-400">
                      Recruitment email history (invitation tokens are redacted).
                    </p>
                    {onPrepareEmail && (
                      <button
                        type="button"
                        onClick={() => onPrepareEmail(candidate)}
                        className="px-3 py-1.5 rounded-lg bg-indigo-600 text-white text-xs font-bold flex items-center gap-1.5"
                      >
                        <Mail className="w-3.5 h-3.5" /> Prepare Email
                      </button>
                    )}
                  </div>
                  {(candidate.email_history || []).length === 0 ? (
                    <p className="text-xs text-slate-500 text-center py-8">No emails logged for this candidate.</p>
                  ) : (
                    <div className="space-y-2">
                      {candidate.email_history.map((mail) => (
                        <div key={mail.id} className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-3 text-xs space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-bold text-slate-900 dark:text-white">{mail.subject}</span>
                            <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${
                              mail.status === 'sent' || mail.status === 'test'
                                ? 'bg-emerald-500/10 text-emerald-600'
                                : 'bg-red-500/10 text-red-500'
                            }`}>
                              {mail.is_test_send ? 'test' : mail.status}
                            </span>
                          </div>
                          <p className="text-[11px] text-slate-500">
                            Template: {mail.template_slug} · Provider: {mail.provider || '—'} · Sent by: {mail.sent_by} · {formatDate(mail.created_at)}
                          </p>
                        </div>
                      ))}
                    </div>
                  )}
                </div>
              )}
            </>
          ) : null}
        </div>
      </div>

      {proctoringModalAttemptId && (
        <div className="fixed inset-0 z-[60] bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="w-full max-w-6xl max-h-[92vh] bg-white dark:bg-[#09090b] border border-slate-200 dark:border-zinc-800 rounded-2xl shadow-2xl flex flex-col overflow-hidden">
            <div className="px-5 py-3.5 border-b border-slate-200 dark:border-zinc-800 flex items-center justify-between bg-slate-50 dark:bg-[#121217]">
              <div className="flex items-center gap-2">
                <ShieldCheck className="w-4 h-4 text-blue-500" />
                <span className="text-sm font-bold text-slate-900 dark:text-white">
                  Proctoring Evidence Review — {candidate?.name || 'Candidate'}
                </span>
              </div>
              <button
                type="button"
                onClick={() => {
                  setProctoringModalAttemptId(null);
                  if (candidate?.id) loadProctoring(candidate.id);
                }}
                aria-label="Close evidence review modal"
                className="p-1.5 rounded-lg hover:bg-slate-200 dark:hover:bg-zinc-800 text-slate-500"
              >
                <X className="w-4 h-4" />
              </button>
            </div>
            <div className="flex-1 overflow-y-auto p-5">
              <AdminProctoringTab
                adminToken={adminToken}
                initialAttemptId={proctoringModalAttemptId}
                initialSearch={candidate?.email || candidate?.normalized_email || ''}
              />
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
