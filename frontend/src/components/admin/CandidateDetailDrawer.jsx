import React, { useEffect, useRef, useState } from 'react';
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
  Calendar,
  KeyRound,
  Copy,
  CheckCircle2,
  RotateCcw,
  Ban,
  Gavel,
} from 'lucide-react';
import {
  API_HOST,
  adminInterviewsAPI,
  adminInvitationsAPI,
  adminPipelineAPI,
  adminProctoringAPI,
  adminSessionsAPI,
} from '../../lib/api';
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

function resolveSafeResumeUrl(raw) {
  if (!raw || typeof raw !== 'string') return '';
  if (raw.startsWith('/api/v1/documents/')) {
    return `${API_HOST}${raw}`;
  }
  return isSafeHttpUrl(raw) ? raw : '';
}

function makeStableKey(prefix) {
  return `${prefix}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`;
}

const RELEASE_BADGE_CLASS = {
  released: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/20',
  pending_release: 'bg-amber-500/10 text-amber-700 dark:text-amber-300 border-amber-500/20',
  pending_evaluation: 'bg-blue-500/10 text-blue-700 dark:text-blue-300 border-blue-500/20',
  release_rejected: 'bg-red-500/10 text-red-700 dark:text-red-300 border-red-500/20',
  release_failed: 'bg-red-500/10 text-red-700 dark:text-red-300 border-red-500/20',
};

const EMAIL_BADGE_CLASS = {
  sent: 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400',
  test: 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400',
  queued: 'bg-blue-500/10 text-blue-600 dark:text-blue-400',
  unknown: 'bg-amber-500/10 text-amber-700 dark:text-amber-300',
  failed: 'bg-red-500/10 text-red-600 dark:text-red-400',
};

const INTERVIEW_STATUS_CLASS = {
  scheduled: 'bg-blue-500/10 text-blue-700 dark:text-blue-300 border-blue-500/20',
  rescheduled: 'bg-indigo-500/10 text-indigo-700 dark:text-indigo-300 border-indigo-500/20',
  completed: 'bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 border-emerald-500/20',
  cancelled: 'bg-zinc-500/10 text-zinc-500 dark:text-zinc-400 border-zinc-400/30',
  no_show: 'bg-amber-500/10 text-amber-700 dark:text-amber-300 border-amber-500/20',
};

const DECISION_OPTIONS = [
  { id: 'final_selection', label: 'Final Selection (Shortlisted for Decision)' },
  { id: 'offer', label: 'Extend Offer' },
  { id: 'hired', label: 'Mark Hired / Selected' },
  { id: 'on_hold', label: 'Place On Hold' },
  { id: 'rejected', label: 'Reject Candidate' },
];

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
  onOpenReviews,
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
  const transitionIdemRef = useRef('');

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

  // Session rounds & invitation lifecycle
  const [sessionRounds, setSessionRounds] = useState([]);
  const [inviteRoundId, setInviteRoundId] = useState('');
  const [inviteExpiryDays, setInviteExpiryDays] = useState(7);
  const [inviting, setInviting] = useState(false);
  const [inviteActionBusyId, setInviteActionBusyId] = useState('');
  const [inviteError, setInviteError] = useState('');
  const [issuedTokenInfo, setIssuedTokenInfo] = useState(null); // one-time raw token dialog
  const [roundsLoadedFor, setRoundsLoadedFor] = useState('');

  // Interviews & structured feedback
  const [interviews, setInterviews] = useState([]);
  const [interviewsLoading, setInterviewsLoading] = useState(false);
  const [interviewsError, setInterviewsError] = useState('');
  const [interviewsLoadedFor, setInterviewsLoadedFor] = useState('');
  const [showScheduleForm, setShowScheduleForm] = useState(false);
  const [scheduleForm, setScheduleForm] = useState({
    round_label: 'Technical / Human Interview',
    scheduled_at: '',
    duration_minutes: 45,
    mode: 'video',
    meeting_url: '',
    location: '',
    instructions: '',
    interviewer_email: '',
    interviewer_name: '',
  });
  const [scheduling, setScheduling] = useState(false);
  const [scheduleError, setScheduleError] = useState('');
  const scheduleIdemRef = useRef('');

  const [rescheduleTarget, setRescheduleTarget] = useState(null);
  const [rescheduleAt, setRescheduleAt] = useState('');
  const [rescheduleReason, setRescheduleReason] = useState('');
  const [rescheduleBusy, setRescheduleBusy] = useState(false);

  const [cancelTarget, setCancelTarget] = useState(null);
  const [cancelReason, setCancelReason] = useState('');
  const [cancelBusy, setCancelBusy] = useState(false);

  const [feedbackTarget, setFeedbackTarget] = useState(null);
  const [feedbackForm, setFeedbackForm] = useState({
    recommendation: 'yes',
    score: '',
    strengths: '',
    concerns: '',
    notes: '',
  });
  const [feedbackSaving, setFeedbackSaving] = useState(false);

  // Final hiring decision
  const [decisionStage, setDecisionStage] = useState('offer');
  const [decisionReason, setDecisionReason] = useState('');
  const [decisionNotes, setDecisionNotes] = useState('');
  const [decisionOverride, setDecisionOverride] = useState(false);
  const [decisionConfirmed, setDecisionConfirmed] = useState(false);
  const [decisionOfferCompensation, setDecisionOfferCompensation] = useState('');
  const [decisionOfferJoining, setDecisionOfferJoining] = useState('');
  const [decisionError, setDecisionError] = useState('');
  const [decisionSaving, setDecisionSaving] = useState(false);
  const decisionIdemRef = useRef('');

  const [prevCandidateId, setPrevCandidateId] = useState(candidateId);
  if (candidateId !== prevCandidateId) {
    setPrevCandidateId(candidateId);
    setLoading(true);
    setError('');
    setActiveSection('overview');
    setEditing(false);
    setTransitionError('');
    setManualOverride(false);
    setReason('');
    setTransitionNotes('');
    setNoteBody('');
    setNoteType('internal');
    setProctoringSessions([]);
    setProctoringLoadedId(null);
    setProctoringError('');
    setProctoringDenied(false);
    setProctoringModalAttemptId(null);
    setSessionRounds([]);
    setInviteRoundId('');
    setInviteError('');
    setIssuedTokenInfo(null);
    setRoundsLoadedFor('');
    setInterviews([]);
    setInterviewsLoadedFor('');
    setInterviewsError('');
    setShowScheduleForm(false);
    setScheduleError('');
    setRescheduleTarget(null);
    setCancelTarget(null);
    setFeedbackTarget(null);
    setDecisionReason('');
    setDecisionNotes('');
    setDecisionOverride(false);
    setDecisionConfirmed(false);
    setDecisionError('');
    transitionIdemRef.current = '';
    scheduleIdemRef.current = '';
    decisionIdemRef.current = '';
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
      setTargetStage(data.allowed_next_stages?.[0] || '');
      setTransitionError('');
      if (Array.isArray(data.interviews)) {
        setInterviews(data.interviews);
      }
    } catch (err) {
      setError(err.message || 'Failed to load candidate details.');
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    if (!candidateId) return;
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
        if (Array.isArray(data.interviews)) {
          setInterviews(data.interviews);
        }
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
    loadProctoring(candidate.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSection, candidate?.id, proctoringLoadedId, adminToken]);

  useEffect(() => {
    if (activeSection !== 'assessments' || !candidate?.session_id || roundsLoadedFor === candidate.session_id) {
      return;
    }
    let cancelled = false;
    adminSessionsAPI
      .getRounds(candidate.session_id, adminToken)
      .then((data) => {
        if (cancelled) return;
        const list = (data?.rounds || []).filter((r) => r.round_type !== 'human_interview');
        setSessionRounds(list);
        if (list.length > 0 && !inviteRoundId) setInviteRoundId(list[0].id);
        setRoundsLoadedFor(candidate.session_id);
      })
      .catch(() => {
        if (!cancelled) setRoundsLoadedFor(candidate.session_id);
      });
    return () => {
      cancelled = true;
    };
  }, [activeSection, candidate?.session_id, roundsLoadedFor, adminToken, inviteRoundId]);

  const loadInterviews = async (targetCandId) => {
    const cid = targetCandId || candidate?.id;
    if (!cid) return;
    setInterviewsLoading(true);
    setInterviewsError('');
    try {
      const data = await adminInterviewsAPI.list({ candidate_id: cid }, adminToken);
      setInterviews(data?.items || []);
      setInterviewsLoadedFor(cid);
    } catch (err) {
      setInterviewsError(err.message || 'Failed to load interviews.');
      setInterviewsLoadedFor(cid);
    } finally {
      setInterviewsLoading(false);
    }
  };

  useEffect(() => {
    if (activeSection !== 'interviews' || !candidate?.id || interviewsLoadedFor === candidate.id) {
      return;
    }
    loadInterviews(candidate.id);
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [activeSection, candidate?.id, interviewsLoadedFor, adminToken]);

  const handleTransition = async (e) => {
    e.preventDefault();
    if (!candidate || !targetStage) return;
    setTransitioning(true);
    setTransitionError('');
    if (!transitionIdemRef.current) {
      transitionIdemRef.current = makeStableKey(`stage-${candidate.id}-v${candidate.version}-${targetStage}`);
    }
    try {
      const res = await adminPipelineAPI.transitionStage(
        candidate.id,
        {
          to_stage: targetStage,
          reason: reason.trim(),
          notes: transitionNotes.trim(),
          manual_override: manualOverride,
          expected_version: candidate.version,
          idempotency_key: transitionIdemRef.current,
          session_id: candidate.session_id,
        },
        adminToken
      );
      transitionIdemRef.current = '';
      setCandidate(res.candidate);
      setReason('');
      setTransitionNotes('');
      setManualOverride(false);
      setTargetStage(res.candidate.allowed_next_stages?.[0] || '');
      toast.success(`Stage updated to ${res.candidate.pipeline_stage_label}`);
      onUpdated?.(res.candidate);
    } catch (err) {
      if (err.status && err.status >= 400 && err.status < 500) {
        transitionIdemRef.current = '';
      }
      setTransitionError(err.message || 'Stage transition rejected by server.');
      toast.error(err.message || 'Stage transition failed');
    } finally {
      setTransitioning(false);
    }
  };

  const handleRecordDecision = async (e) => {
    e.preventDefault();
    if (!candidate) return;
    setDecisionError('');
    if (decisionReason.trim().length < 5) {
      setDecisionError('Decision reason must be at least 5 characters.');
      return;
    }
    if (!decisionConfirmed) {
      setDecisionError('Please confirm this human hiring decision before saving.');
      return;
    }
    setDecisionSaving(true);
    if (!decisionIdemRef.current) {
      decisionIdemRef.current = makeStableKey(`decision-${candidate.id}-v${candidate.version}-${decisionStage}`);
    }
    const offerDetails =
      decisionStage === 'offer' && (decisionOfferCompensation.trim() || decisionOfferJoining.trim())
        ? {
            compensation: decisionOfferCompensation.trim(),
            joining_date: decisionOfferJoining.trim(),
          }
        : undefined;
    try {
      const res = await adminPipelineAPI.recordDecision(
        candidate.id,
        {
          decision_stage: decisionStage,
          reason: decisionReason.trim(),
          notes: decisionNotes.trim(),
          manual_override: decisionOverride,
          expected_version: candidate.version,
          idempotency_key: decisionIdemRef.current,
          offer_details: offerDetails,
          session_id: candidate.session_id,
        },
        adminToken
      );
      decisionIdemRef.current = '';
      setCandidate(res.candidate);
      setDecisionReason('');
      setDecisionNotes('');
      setDecisionOverride(false);
      setDecisionConfirmed(false);
      setDecisionOfferCompensation('');
      setDecisionOfferJoining('');
      toast.success(`Decision recorded: ${res.candidate.pipeline_stage_label}`);
      onUpdated?.(res.candidate);
    } catch (err) {
      if (err.status && err.status >= 400 && err.status < 500) {
        decisionIdemRef.current = '';
      }
      setDecisionError(err.message || 'Failed to record hiring decision.');
      toast.error(err.message || 'Decision failed');
    } finally {
      setDecisionSaving(false);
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

  const handleIssueInvitation = async (e) => {
    e.preventDefault();
    if (!candidate || !inviteRoundId) return;
    setInviting(true);
    setInviteError('');
    try {
      const res = await adminInvitationsAPI.issue(
        {
          candidate_id: candidate.id,
          round_id: inviteRoundId,
          session_id: candidate.session_id,
          expires_in_days: Number(inviteExpiryDays) || 7,
        },
        adminToken
      );
      const roundObj = sessionRounds.find((r) => r.id === inviteRoundId) || null;
      setIssuedTokenInfo({
        label: res.invitation?.round_name || 'Assessment Round',
        assessmentUrl: res.assessment_url || '',
        expiresAt: res.invitation?.token_expires_at || '',
        prefix: res.invitation?.token_prefix || '',
        attemptId: res.invitation?.attempt_id || '',
        roundId: res.invitation?.round_id || inviteRoundId,
        roundType: res.invitation?.round_type || roundObj?.round_type || 'mcq',
        roundName: res.invitation?.round_name || roundObj?.name || 'Assessment Round',
        durationMinutes: roundObj?.time_limit_minutes || 30,
        questionCount: roundObj?.mcq_question_count || 0,
        passingScore: roundObj?.passing_score ?? 50,
        instructions: roundObj?.instructions || '',
        proctoringPolicy: roundObj?.proctoring_policy || null,
      });
      toast.success('Assessment invitation link issued.');
      await loadDetail();
    } catch (err) {
      setInviteError(err.message || 'Failed to issue invitation.');
      toast.error(err.message || 'Failed to issue invitation');
    } finally {
      setInviting(false);
    }
  };

  const handleResendInvitation = async (att) => {
    setInviteActionBusyId(att.attempt_id);
    setInviteError('');
    try {
      const res = await adminInvitationsAPI.resend(
        att.attempt_id,
        { expires_in_days: 7, reason: 'Admin rotated and re-issued invitation link' },
        adminToken
      );
      const roundObj = sessionRounds.find((r) => r.id === att.round_id) || null;
      setIssuedTokenInfo({
        label: att.round_name || 'Assessment Round',
        assessmentUrl: res.assessment_url || '',
        expiresAt: res.invitation?.token_expires_at || '',
        prefix: res.invitation?.token_prefix || '',
        attemptId: att.attempt_id,
        roundId: att.round_id || roundObj?.id || '',
        roundType: att.round_type || roundObj?.round_type || 'mcq',
        roundName: att.round_name || roundObj?.name || 'Assessment Round',
        durationMinutes: roundObj?.time_limit_minutes || 30,
        questionCount: roundObj?.mcq_question_count || 0,
        passingScore: roundObj?.passing_score ?? 50,
        instructions: roundObj?.instructions || '',
        proctoringPolicy: roundObj?.proctoring_policy || null,
        rotated: true,
      });
      toast.success('Previous link invalidated; new link issued.');
      await loadDetail();
    } catch (err) {
      setInviteError(err.message || 'Failed to resend invitation.');
      toast.error(err.message || 'Resend failed');
    } finally {
      setInviteActionBusyId('');
    }
  };

  const handleRevokeInvitation = async (att) => {
    setInviteActionBusyId(att.attempt_id);
    setInviteError('');
    try {
      await adminInvitationsAPI.revoke(
        att.attempt_id,
        { reason: 'Revoked by administrator from candidate profile' },
        adminToken
      );
      toast.success('Assessment invitation revoked.');
      await loadDetail();
    } catch (err) {
      setInviteError(err.message || 'Failed to revoke invitation.');
      toast.error(err.message || 'Revoke failed');
    } finally {
      setInviteActionBusyId('');
    }
  };

  const handleScheduleInterview = async (e) => {
    e.preventDefault();
    if (!candidate || !scheduleForm.scheduled_at) return;
    setScheduling(true);
    setScheduleError('');
    if (!scheduleIdemRef.current) {
      scheduleIdemRef.current = makeStableKey(`intv-${candidate.id}`);
    }
    try {
      const isoDate = new Date(scheduleForm.scheduled_at).toISOString();
      await adminInterviewsAPI.schedule(
        {
          candidate_id: candidate.id,
          session_id: candidate.session_id,
          round_label: scheduleForm.round_label.trim() || 'Human Interview',
          scheduled_at: isoDate,
          duration_minutes: Number(scheduleForm.duration_minutes) || 45,
          mode: scheduleForm.mode,
          meeting_url: scheduleForm.mode === 'video' ? scheduleForm.meeting_url.trim() : '',
          location: scheduleForm.mode === 'in_person' ? scheduleForm.location.trim() : '',
          instructions: scheduleForm.instructions.trim(),
          interviewer_email: scheduleForm.interviewer_email.trim(),
          interviewer_name: scheduleForm.interviewer_name.trim(),
          idempotency_key: scheduleIdemRef.current,
        },
        adminToken
      );
      scheduleIdemRef.current = '';
      setShowScheduleForm(false);
      setScheduleForm({
        round_label: 'Technical / Human Interview',
        scheduled_at: '',
        duration_minutes: 45,
        mode: 'video',
        meeting_url: '',
        location: '',
        instructions: '',
        interviewer_email: '',
        interviewer_name: '',
      });
      toast.success('Interview scheduled.');
      await loadInterviews(candidate.id);
      await loadDetail();
    } catch (err) {
      if (err.status && err.status >= 400 && err.status < 500) {
        scheduleIdemRef.current = '';
      }
      setScheduleError(err.message || 'Failed to schedule interview.');
    } finally {
      setScheduling(false);
    }
  };

  const handleUpdateInterviewStatus = async (intv, status) => {
    try {
      await adminInterviewsAPI.update(intv.id, { status, expected_version: intv.version }, adminToken);
      toast.success(`Interview marked as ${status.replace('_', ' ')}.`);
      await loadInterviews(candidate.id);
    } catch (err) {
      toast.error(err.message || 'Failed to update interview status.');
    }
  };

  const handleRescheduleSubmit = async (e) => {
    e.preventDefault();
    if (!rescheduleTarget || !rescheduleAt) return;
    setRescheduleBusy(true);
    try {
      await adminInterviewsAPI.reschedule(
        rescheduleTarget.id,
        {
          scheduled_at: new Date(rescheduleAt).toISOString(),
          reason: rescheduleReason.trim() || 'Rescheduled by admin',
          expected_version: rescheduleTarget.version,
        },
        adminToken
      );
      setRescheduleTarget(null);
      setRescheduleAt('');
      setRescheduleReason('');
      toast.success('Interview rescheduled.');
      await loadInterviews(candidate.id);
    } catch (err) {
      toast.error(err.message || 'Failed to reschedule interview.');
    } finally {
      setRescheduleBusy(false);
    }
  };

  const handleCancelSubmit = async (e) => {
    e.preventDefault();
    if (!cancelTarget) return;
    setCancelBusy(true);
    try {
      await adminInterviewsAPI.cancel(
        cancelTarget.id,
        { reason: cancelReason.trim(), expected_version: cancelTarget.version },
        adminToken
      );
      setCancelTarget(null);
      setCancelReason('');
      toast.success('Interview cancelled.');
      await loadInterviews(candidate.id);
    } catch (err) {
      toast.error(err.message || 'Failed to cancel interview.');
    } finally {
      setCancelBusy(false);
    }
  };

  const handleFeedbackSubmit = async (e) => {
    e.preventDefault();
    if (!feedbackTarget) return;
    setFeedbackSaving(true);
    try {
      await adminInterviewsAPI.addFeedback(
        feedbackTarget.id,
        {
          recommendation: feedbackForm.recommendation,
          score: feedbackForm.score === '' ? null : Number(feedbackForm.score),
          strengths: feedbackForm.strengths.trim(),
          concerns: feedbackForm.concerns.trim(),
          notes: feedbackForm.notes.trim(),
        },
        adminToken
      );
      setFeedbackTarget(null);
      setFeedbackForm({ recommendation: 'yes', score: '', strengths: '', concerns: '', notes: '' });
      toast.success('Internal interview feedback saved.');
      await loadInterviews(candidate.id);
    } catch (err) {
      toast.error(err.message || 'Failed to save feedback.');
    } finally {
      setFeedbackSaving(false);
    }
  };

  const copyText = (text) => {
    if (navigator?.clipboard?.writeText) {
      navigator.clipboard.writeText(text).then(() => toast.success('Copied to clipboard.'));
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
          {rows.map((att) => {
            const canMutateInvite =
              permissions.can_manage &&
              att.round_type !== 'human_interview' &&
              !['submitted', 'completed', 'evaluated'].includes(att.status);
            const relState = att.release_state || (att.result_released ? 'released' : '');
            return (
              <div key={att.attempt_id} className="rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-white dark:bg-[#121217] p-3 text-xs space-y-2">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-bold text-slate-900 dark:text-white">
                    Round {att.round_number}: {att.round_name}
                  </span>
                  <div className="flex flex-wrap items-center gap-1.5">
                    <span className="px-2 py-0.5 rounded-full bg-slate-100 dark:bg-zinc-800 text-[10px] font-bold uppercase text-slate-600 dark:text-zinc-300">
                      Invite: {att.invitation_status}
                    </span>
                    <span className="px-2 py-0.5 rounded-full bg-blue-500/10 text-blue-600 dark:text-blue-400 text-[10px] font-bold uppercase">
                      {att.status}
                    </span>
                    {relState && (
                      <span className={`px-2 py-0.5 rounded-full border text-[10px] font-bold uppercase ${RELEASE_BADGE_CLASS[relState] || 'bg-slate-100 text-slate-600 border-slate-200'}`}>
                        {att.result_released ? 'Released' : relState.replace(/_/g, ' ')}
                      </span>
                    )}
                    {att.round_type === 'coding' && att.coding_verified === false && (
                      <span className="px-2 py-0.5 rounded-full bg-amber-500/10 text-amber-700 dark:text-amber-300 text-[10px] font-bold uppercase">
                        Coding Unverified
                      </span>
                    )}
                  </div>
                </div>
                <div className="flex flex-wrap gap-x-4 gap-y-1 text-slate-600 dark:text-zinc-400">
                  <span>
                    Score: <strong className="text-slate-900 dark:text-white">{att.score !== null && att.score !== undefined ? att.score : '—'}</strong>
                    {att.passing_score ? ` / target ${att.passing_score}` : ''}
                  </span>
                  <span>Submitted: {formatDate(att.submitted_at)}</span>
                  {att.released_at && <span>Released: {formatDate(att.released_at)}</span>}
                  {att.token_prefix && <span className="font-mono">Prefix: {att.token_prefix}…</span>}
                  {att.token_expires_at && <span>Expires: {formatDate(att.token_expires_at)}</span>}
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
                <div className="flex flex-wrap justify-end gap-2 pt-1 border-t border-slate-100 dark:border-zinc-800">
                  {canMutateInvite && (
                    <>
                      <button
                        type="button"
                        disabled={inviteActionBusyId === att.attempt_id}
                        onClick={() => handleResendInvitation(att)}
                        className="px-2.5 py-1 rounded-lg border border-blue-200 dark:border-blue-800 text-blue-700 dark:text-blue-300 font-semibold inline-flex items-center gap-1 hover:bg-blue-50 dark:hover:bg-blue-950/30 disabled:opacity-40"
                      >
                        <RotateCcw className="w-3 h-3" /> Resend (Rotate)
                      </button>
                      {att.invitation_status !== 'revoked' && (
                        <button
                          type="button"
                          disabled={inviteActionBusyId === att.attempt_id}
                          onClick={() => handleRevokeInvitation(att)}
                          className="px-2.5 py-1 rounded-lg border border-red-200 dark:border-red-900 text-red-600 dark:text-red-400 font-semibold inline-flex items-center gap-1 hover:bg-red-50 dark:hover:bg-red-950/30 disabled:opacity-40"
                        >
                          <Ban className="w-3 h-3" /> Revoke
                        </button>
                      )}
                    </>
                  )}
                  {onOpenReviews && ['submitted', 'completed', 'evaluated'].includes(att.status) && (
                    <button
                      type="button"
                      onClick={() => onOpenReviews(candidate.id)}
                      className="px-2.5 py-1 rounded-lg bg-slate-900 dark:bg-zinc-100 text-white dark:text-zinc-900 font-bold inline-flex items-center gap-1"
                    >
                      <ClipboardCheck className="w-3 h-3" /> Open in Reviews
                    </button>
                  )}
                </div>
              </div>
            );
          })}
        </div>
      )}
    </div>
  );

  const matchDetails = candidate?.match_details || {};
  const resumeUrl = resolveSafeResumeUrl(candidate?.resume_reference?.url);

  return (
    <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex justify-end">
      <div className="w-full max-w-4xl h-full bg-white dark:bg-[#0f0f14] border-l border-slate-200 dark:border-zinc-800 shadow-2xl flex flex-col overflow-hidden">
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

        {/* Sub-nav covering all 11 areas cleanly */}
        <div className="px-6 py-2.5 border-b border-slate-200 dark:border-zinc-800 flex flex-wrap gap-1.5 bg-white dark:bg-[#121217]">
          {[
            ['overview', 'Overview & ATS'],
            ['stage', 'Stage & History'],
            ['assessments', 'Assessments & Invites'],
            ['proctoring', 'Proctoring'],
            ['interviews', 'Interviews'],
            ['notes', 'Internal Notes'],
            ['decision', 'Final Decision'],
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
              {/* Human control banner */}
              <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900/50 px-3.5 py-2 text-[11px] text-slate-500 dark:text-zinc-400 flex items-center gap-2">
                <Lock className="w-3.5 h-3.5 shrink-0 text-emerald-500" />
                <span>
                  Human review required: AI/ATS scores and proctoring flags never advance, reject, or hire candidates automatically. Internal notes and unreleased scores are never exposed to candidates.
                </span>
              </div>

              {/* 1, 2, 3: Profile & Resume + Application Info + Internal ATS Analysis */}
              {activeSection === 'overview' && (
                <div className="space-y-5">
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

                  {/* Section 1 & 2: Profile & Application */}
                  <div className="rounded-xl border border-slate-200 dark:border-zinc-800 p-4 bg-white dark:bg-[#121217] space-y-3">
                    <div className="flex items-center justify-between">
                      <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                        Profile, Resume &amp; Application Info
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
                        <div><span className="text-slate-400">Application Status:</span> <strong className="text-slate-800 dark:text-zinc-200 uppercase">{candidate.application?.status || candidate.legacy_status || '—'}</strong></div>
                        <div><span className="text-slate-400">Experience:</span> <strong className="text-slate-800 dark:text-zinc-200">{candidate.total_experience_years != null ? `${candidate.total_experience_years} yrs` : '—'}</strong></div>
                        <div><span className="text-slate-400">Offer Letter:</span> <strong className="text-slate-800 dark:text-zinc-200">{candidate.application?.has_offer_letter ? 'Attached' : 'None'}</strong></div>
                        <div className="sm:col-span-2 flex flex-wrap items-center gap-2 pt-1 border-t border-slate-100 dark:border-zinc-800">
                          <FileText className="w-3.5 h-3.5 text-slate-400" />
                          <span className="text-slate-400">Resume:</span>
                          {resumeUrl ? (
                            <a
                              href={resumeUrl}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="text-blue-600 dark:text-blue-400 hover:underline font-semibold inline-flex items-center gap-1"
                            >
                              {candidate.resume_reference?.filename || 'Download Resume'} (Signed Link)
                              <ExternalLink className="w-3 h-3" />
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
                            <p className="text-slate-700 dark:text-zinc-300 whitespace-pre-wrap">{candidate.application.cover_note}</p>
                          </div>
                        )}
                        {candidate.accommodations && Object.keys(candidate.accommodations).length > 0 && (
                          <div className="sm:col-span-2 pt-2 border-t border-slate-100 dark:border-zinc-800 flex items-center gap-2">
                            <ShieldCheck className="w-4 h-4 text-emerald-500 shrink-0" />
                            <span className="text-slate-700 dark:text-zinc-300">
                              Accommodations: {candidate.accommodations.waive_location ? 'Authorized location waiver active' : 'Custom accommodation recorded'}
                            </span>
                          </div>
                        )}
                      </div>
                    )}
                  </div>

                  {/* Section 3: Internal ATS Analysis */}
                  <div className="rounded-xl border border-slate-200 dark:border-zinc-800 p-4 bg-white dark:bg-[#121217] space-y-3 text-xs">
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                        ATS Analysis (Internal Recruiter View — Advisory Only)
                      </h3>
                      <span className="px-2.5 py-0.5 rounded-full bg-blue-500/10 text-blue-700 dark:text-blue-300 font-bold">
                        Match: {candidate.match_score !== null && candidate.match_score !== undefined ? `${candidate.match_score}%` : 'Not Scored'}
                      </span>
                    </div>
                    <div className="grid grid-cols-2 sm:grid-cols-4 gap-2.5">
                      <div className="rounded-lg bg-slate-50 dark:bg-zinc-900 p-2.5 border border-slate-200/70 dark:border-zinc-800">
                        <div className="text-[10px] text-slate-400 uppercase">Skill Score</div>
                        <div className="font-bold text-slate-900 dark:text-white">{matchDetails.skill_score ?? '—'}</div>
                      </div>
                      <div className="rounded-lg bg-slate-50 dark:bg-zinc-900 p-2.5 border border-slate-200/70 dark:border-zinc-800">
                        <div className="text-[10px] text-slate-400 uppercase">Experience Score</div>
                        <div className="font-bold text-slate-900 dark:text-white">{matchDetails.experience_score ?? '—'}</div>
                      </div>
                      <div className="rounded-lg bg-slate-50 dark:bg-zinc-900 p-2.5 border border-slate-200/70 dark:border-zinc-800">
                        <div className="text-[10px] text-slate-400 uppercase">Location Score</div>
                        <div className="font-bold text-slate-900 dark:text-white">{matchDetails.location_score ?? '—'}</div>
                      </div>
                      <div className="rounded-lg bg-slate-50 dark:bg-zinc-900 p-2.5 border border-slate-200/70 dark:border-zinc-800">
                        <div className="text-[10px] text-slate-400 uppercase">Recommendation</div>
                        <div className="font-bold text-slate-900 dark:text-white capitalize">{candidate.recommendation || '—'}</div>
                      </div>
                    </div>
                    {Array.isArray(matchDetails.matched_skills) && matchDetails.matched_skills.length > 0 && (
                      <div>
                        <span className="text-[10px] uppercase font-bold text-emerald-600 dark:text-emerald-400 block mb-1">Matched Skills</span>
                        <div className="flex flex-wrap gap-1">
                          {matchDetails.matched_skills.map((s, i) => (
                            <span key={i} className="px-2 py-0.5 rounded bg-emerald-500/10 text-emerald-700 dark:text-emerald-300 text-[11px] font-medium">
                              {typeof s === 'string' ? s : s?.name || JSON.stringify(s)}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                    {Array.isArray(matchDetails.missing_skills) && matchDetails.missing_skills.length > 0 && (
                      <div>
                        <span className="text-[10px] uppercase font-bold text-amber-600 dark:text-amber-400 block mb-1">Missing Skills</span>
                        <div className="flex flex-wrap gap-1">
                          {matchDetails.missing_skills.map((s, i) => (
                            <span key={i} className="px-2 py-0.5 rounded bg-amber-500/10 text-amber-700 dark:text-amber-300 text-[11px] font-medium">
                              {typeof s === 'string' ? s : s?.name || JSON.stringify(s)}
                            </span>
                          ))}
                        </div>
                      </div>
                    )}
                    {Array.isArray(candidate.normalized_skills) && candidate.normalized_skills.length > 0 && (
                      <div>
                        <span className="text-[10px] uppercase font-bold text-slate-400 block mb-1">Extracted Resume Skills</span>
                        <div className="flex flex-wrap gap-1">
                          {candidate.normalized_skills.slice(0, 25).map((s, i) => (
                            <span key={i} className="px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300 text-[11px]">
                              {typeof s === 'string' ? s : s?.name || s?.canonical_name || ''}
                            </span>
                          ))}
                        </div>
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
                </div>
              )}

              {/* Section 4: Recruitment Stage & Immutable Stage History */}
              {activeSection === 'stage' && (
                <div className="space-y-5">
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
                              onChange={(e) => {
                                setTargetStage(e.target.value);
                                transitionIdemRef.current = '';
                              }}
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

                  <div className="space-y-3">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                      Immutable Stage History Ledger
                    </h3>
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
                                {evt.metadata?.is_final_decision && (
                                  <span className="ml-2 px-1.5 py-0.5 rounded bg-indigo-500/15 text-indigo-600 dark:text-indigo-400 text-[10px]">
                                    Decision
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
                </div>
              )}

              {/* Section 5 & 6: Assessment Invitations + Results & Release Status */}
              {activeSection === 'assessments' && (
                <div className="space-y-4">
                  {inviteError && (
                    <div role="alert" className="rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 p-3 text-xs text-red-700 dark:text-red-300">
                      {inviteError}
                    </div>
                  )}

                  {permissions.can_manage && sessionRounds.length > 0 && (
                    <form onSubmit={handleIssueInvitation} className="rounded-xl border border-blue-200 dark:border-blue-900/50 bg-blue-50/50 dark:bg-blue-950/20 p-4 space-y-2.5 text-xs">
                      <div className="font-bold text-blue-900 dark:text-blue-200 flex items-center gap-1.5">
                        <KeyRound className="w-4 h-4" /> Issue New Assessment Invitation
                      </div>
                      <div className="flex flex-wrap gap-2 items-center">
                        <select
                          aria-label="Select assessment round"
                          value={inviteRoundId}
                          onChange={(e) => setInviteRoundId(e.target.value)}
                          className="flex-1 min-w-[180px] rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        >
                          {sessionRounds.map((r) => (
                            <option key={r.id} value={r.id}>
                              Round {r.round_number}: {r.name} ({r.round_type})
                            </option>
                          ))}
                        </select>
                        <input
                          type="number"
                          min="1"
                          max="30"
                          aria-label="Expiry days"
                          value={inviteExpiryDays}
                          onChange={(e) => setInviteExpiryDays(e.target.value)}
                          className="w-20 rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5"
                          title="Expiry in days (1-30)"
                        />
                        <span className="text-[11px] text-slate-500">days</span>
                        <button
                          type="submit"
                          disabled={inviting || !inviteRoundId}
                          className="px-3.5 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-bold disabled:opacity-40"
                        >
                          {inviting ? 'Issuing...' : 'Issue Link'}
                        </button>
                      </div>
                      <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                        Generates a cryptographically hashed token shown once only. Use Mail Studio to send it explicitly.
                      </p>
                    </form>
                  )}

                  {renderAssessmentGroup('Aptitude / MCQ Assessment', ClipboardCheck, candidate.assessments?.aptitude || [])}
                  {renderAssessmentGroup('Technical / Coding Assessment', Code2, candidate.assessments?.coding || [])}
                  {renderAssessmentGroup('AI Interview', Bot, candidate.assessments?.ai_interview || [])}
                  {renderAssessmentGroup('Human Interview (Legacy Round View)', Users, candidate.assessments?.human_interview || [])}
                </div>
              )}

              {/* Section 7: Proctoring Evidence & Review */}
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
                          <div key={attId} className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-4 space-y-3 text-xs">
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

              {/* Section 8: Interview Schedule & Structured Feedback */}
              {activeSection === 'interviews' && (
                <div className="space-y-4 text-xs">
                  <div className="flex flex-wrap items-center justify-between gap-2">
                    <p className="text-slate-500 dark:text-zinc-400">
                      Human interviews &amp; structured internal feedback (never auto-advances candidate stage).
                    </p>
                    <div className="flex gap-2">
                      <button
                        type="button"
                        onClick={() => loadInterviews(candidate.id)}
                        className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700 font-semibold inline-flex items-center gap-1"
                      >
                        <RefreshCw className={`w-3.5 h-3.5 ${interviewsLoading ? 'animate-spin' : ''}`} /> Refresh
                      </button>
                      {permissions.can_manage && (
                        <button
                          type="button"
                          onClick={() => { setShowScheduleForm((v) => !v); setScheduleError(''); }}
                          className="px-3 py-1.5 rounded-lg bg-blue-600 hover:bg-blue-500 text-white font-bold inline-flex items-center gap-1"
                        >
                          <Calendar className="w-3.5 h-3.5" /> {showScheduleForm ? 'Close Form' : 'Schedule Interview'}
                        </button>
                      )}
                    </div>
                  </div>

                  {showScheduleForm && (
                    <form onSubmit={handleScheduleInterview} className="rounded-xl border border-blue-200 dark:border-blue-900/50 bg-blue-50/40 dark:bg-blue-950/20 p-4 space-y-3">
                      {scheduleError && (
                        <div role="alert" className="rounded-lg bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-900 p-2.5 text-red-700 dark:text-red-300">
                          {scheduleError}
                        </div>
                      )}
                      <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                        <input
                          required
                          value={scheduleForm.round_label}
                          onChange={(e) => setScheduleForm({ ...scheduleForm, round_label: e.target.value })}
                          placeholder="Round label (e.g. Technical Panel)"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        <input
                          required
                          type="datetime-local"
                          value={scheduleForm.scheduled_at}
                          onChange={(e) => setScheduleForm({ ...scheduleForm, scheduled_at: e.target.value })}
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        <select
                          value={scheduleForm.mode}
                          onChange={(e) => setScheduleForm({ ...scheduleForm, mode: e.target.value })}
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        >
                          <option value="video">Video Call (HTTPS link)</option>
                          <option value="phone">Phone Call</option>
                          <option value="in_person">In Person</option>
                        </select>
                        <input
                          type="number"
                          min="10"
                          max="480"
                          value={scheduleForm.duration_minutes}
                          onChange={(e) => setScheduleForm({ ...scheduleForm, duration_minutes: e.target.value })}
                          placeholder="Duration (minutes)"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        {scheduleForm.mode === 'video' && (
                          <input
                            type="url"
                            value={scheduleForm.meeting_url}
                            onChange={(e) => setScheduleForm({ ...scheduleForm, meeting_url: e.target.value })}
                            placeholder="https://meet.google.com/..."
                            className="sm:col-span-2 rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                          />
                        )}
                        {scheduleForm.mode === 'in_person' && (
                          <input
                            required
                            value={scheduleForm.location}
                            onChange={(e) => setScheduleForm({ ...scheduleForm, location: e.target.value })}
                            placeholder="Office address / room *"
                            className="sm:col-span-2 rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                          />
                        )}
                        <input
                          type="email"
                          value={scheduleForm.interviewer_email}
                          onChange={(e) => setScheduleForm({ ...scheduleForm, interviewer_email: e.target.value })}
                          placeholder="Interviewer email"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        <input
                          value={scheduleForm.interviewer_name}
                          onChange={(e) => setScheduleForm({ ...scheduleForm, interviewer_name: e.target.value })}
                          placeholder="Interviewer name"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                        <textarea
                          rows={2}
                          value={scheduleForm.instructions}
                          onChange={(e) => setScheduleForm({ ...scheduleForm, instructions: e.target.value })}
                          placeholder="Instructions for candidate / panel..."
                          className="sm:col-span-2 rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-1.5"
                        />
                      </div>
                      <div className="flex justify-end gap-2">
                        <button type="button" onClick={() => setShowScheduleForm(false)} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700">Cancel</button>
                        <button type="submit" disabled={scheduling} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white font-bold disabled:opacity-40">
                          {scheduling ? 'Scheduling...' : 'Confirm Schedule'}
                        </button>
                      </div>
                    </form>
                  )}

                  {interviewsError && (
                    <div role="alert" className="rounded-lg bg-red-50 dark:bg-red-950/40 border border-red-200 dark:border-red-900 p-3 text-red-700 dark:text-red-300">
                      {interviewsError}
                    </div>
                  )}

                  {interviewsLoading ? (
                    <p className="py-10 text-center text-slate-500">Loading interviews...</p>
                  ) : interviews.length === 0 ? (
                    <div className="py-10 text-center rounded-xl border border-dashed border-slate-300 dark:border-zinc-800 text-slate-500">
                      No human interviews scheduled yet.
                    </div>
                  ) : (
                    <div className="space-y-3">
                      {interviews.map((intv) => {
                        const isActive = intv.status === 'scheduled' || intv.status === 'rescheduled';
                        return (
                          <div key={intv.id} className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-4 space-y-2.5">
                            <div className="flex flex-wrap items-start justify-between gap-2">
                              <div>
                                <div className="font-bold text-slate-900 dark:text-white">{intv.round_label}</div>
                                <div className="text-[11px] text-slate-500">
                                  {formatDate(intv.scheduled_at)} · {intv.duration_minutes} min · {intv.mode.replace('_', ' ')}
                                  {intv.interviewer_name || intv.interviewer_email ? ` · Interviewer: ${intv.interviewer_name || intv.interviewer_email}` : ''}
                                </div>
                              </div>
                              <span className={`px-2 py-0.5 rounded-full border text-[10px] font-bold uppercase ${INTERVIEW_STATUS_CLASS[intv.status] || INTERVIEW_STATUS_CLASS.cancelled}`}>
                                {intv.status.replace('_', ' ')}
                              </span>
                            </div>

                            {intv.meeting_url && isSafeHttpUrl(intv.meeting_url) && (
                              <a href={intv.meeting_url} target="_blank" rel="noopener noreferrer" className="inline-flex items-center gap-1 text-blue-600 dark:text-blue-400 hover:underline font-semibold">
                                Join Link <ExternalLink className="w-3 h-3" />
                              </a>
                            )}
                            {intv.location && <p className="text-slate-600 dark:text-zinc-300">Location: {intv.location}</p>}
                            {intv.instructions && <p className="text-slate-600 dark:text-zinc-300">Instructions: {intv.instructions}</p>}
                            {intv.cancel_reason && <p className="text-amber-600 dark:text-amber-400 italic">Reason: {intv.cancel_reason}</p>}

                            <div className="flex flex-wrap gap-2 pt-2 border-t border-slate-100 dark:border-zinc-800">
                              {permissions.can_manage && isActive && (
                                <>
                                  <button type="button" onClick={() => handleUpdateInterviewStatus(intv, 'completed')} className="px-2.5 py-1 rounded-lg bg-emerald-600/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20 font-semibold">
                                    Mark Completed
                                  </button>
                                  <button type="button" onClick={() => handleUpdateInterviewStatus(intv, 'no_show')} className="px-2.5 py-1 rounded-lg bg-amber-500/10 text-amber-700 dark:text-amber-300 border border-amber-500/20 font-semibold">
                                    No Show
                                  </button>
                                  <button type="button" onClick={() => { setRescheduleTarget(intv); setRescheduleAt(''); setRescheduleReason(''); }} className="px-2.5 py-1 rounded-lg border border-slate-200 dark:border-zinc-700 font-semibold">
                                    Reschedule
                                  </button>
                                  <button type="button" onClick={() => { setCancelTarget(intv); setCancelReason(''); }} className="px-2.5 py-1 rounded-lg border border-red-200 dark:border-red-900 text-red-600 dark:text-red-400 font-semibold">
                                    Cancel
                                  </button>
                                </>
                              )}
                              {intv.status !== 'cancelled' && (
                                <button type="button" onClick={() => { setFeedbackTarget(intv); setFeedbackForm({ recommendation: 'yes', score: '', strengths: '', concerns: '', notes: '' }); }} className="px-2.5 py-1 rounded-lg bg-indigo-600 text-white font-bold ml-auto">
                                  Record Feedback
                                </button>
                              )}
                            </div>

                            {(intv.feedback_entries || []).length > 0 && (
                              <div className="pt-2 border-t border-slate-100 dark:border-zinc-800 space-y-1.5">
                                <span className="text-[10px] font-bold uppercase text-slate-400">Internal Feedback ({intv.feedback_entries.length})</span>
                                {intv.feedback_entries.map((fb) => (
                                  <div key={fb.id} className="rounded-lg bg-slate-50 dark:bg-zinc-900/70 p-2.5 border border-slate-200/70 dark:border-zinc-800 space-y-0.5">
                                    <div className="flex items-center justify-between">
                                      <span className="font-bold text-slate-800 dark:text-zinc-200">
                                        {fb.author_name || fb.author_email} — <span className="uppercase text-indigo-600 dark:text-indigo-400">{fb.recommendation.replace('_', ' ')}</span>
                                      </span>
                                      {fb.score != null && <span className="font-bold">Score: {fb.score}/100</span>}
                                    </div>
                                    {fb.strengths && <p className="text-slate-600 dark:text-zinc-300"><strong>Strengths:</strong> {fb.strengths}</p>}
                                    {fb.concerns && <p className="text-slate-600 dark:text-zinc-300"><strong>Concerns:</strong> {fb.concerns}</p>}
                                    {fb.notes && <p className="text-slate-500 dark:text-zinc-400 italic">{fb.notes}</p>}
                                  </div>
                                ))}
                              </div>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}

              {/* Section 9: Recruiter Notes */}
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

              {/* Section 10: Final Hiring Decision */}
              {activeSection === 'decision' && (
                <div className="space-y-5 text-xs">
                  <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-4 space-y-3">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400 flex items-center gap-1.5">
                      <Gavel className="w-4 h-4 text-indigo-500" /> Record Final Hiring Decision
                    </h3>
                    {!permissions.can_transition ? (
                      <p className="text-slate-500">Read-only role: you do not have permission to record hiring decisions.</p>
                    ) : (
                      <form onSubmit={handleRecordDecision} className="space-y-3">
                        {decisionError && (
                          <div role="alert" className="rounded-lg border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 p-2.5 text-red-700 dark:text-red-300">
                            {decisionError}
                          </div>
                        )}
                        <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                          <label className="block space-y-1">
                            <span className="font-semibold text-slate-600 dark:text-zinc-300">Decision Outcome *</span>
                            <select
                              value={decisionStage}
                              onChange={(e) => {
                                setDecisionStage(e.target.value);
                                decisionIdemRef.current = '';
                              }}
                              className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                            >
                              {DECISION_OPTIONS.map((opt) => (
                                <option key={opt.id} value={opt.id}>{opt.label}</option>
                              ))}
                            </select>
                          </label>
                          <label className="flex items-end pb-2 gap-2 cursor-pointer">
                            <input
                              type="checkbox"
                              checked={decisionOverride}
                              onChange={(e) => setDecisionOverride(e.target.checked)}
                              className="h-4 w-4 rounded"
                            />
                            <span className="text-slate-700 dark:text-zinc-300 font-medium">
                              Manual override (if non-standard transition)
                            </span>
                          </label>
                        </div>

                        {decisionStage === 'offer' && (
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
                            <input
                              value={decisionOfferCompensation}
                              onChange={(e) => setDecisionOfferCompensation(e.target.value)}
                              placeholder="Offer compensation (e.g. ₹10,000/month)"
                              className="rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                            />
                            <input
                              type="date"
                              value={decisionOfferJoining}
                              onChange={(e) => setDecisionOfferJoining(e.target.value)}
                              className="rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                            />
                          </div>
                        )}

                        <input
                          required
                          value={decisionReason}
                          onChange={(e) => setDecisionReason(e.target.value)}
                          placeholder="Internal decision rationale (required, min 5 chars) *"
                          className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                        />
                        <textarea
                          rows={2}
                          value={decisionNotes}
                          onChange={(e) => setDecisionNotes(e.target.value)}
                          placeholder="Additional internal decision notes (never visible to candidates)"
                          className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                        />
                        <label className="flex items-start gap-2 cursor-pointer text-slate-600 dark:text-zinc-300">
                          <input
                            type="checkbox"
                            checked={decisionConfirmed}
                            onChange={(e) => setDecisionConfirmed(e.target.checked)}
                            className="h-4 w-4 rounded mt-0.5"
                          />
                          <span>
                            I confirm this is a deliberate human hiring decision. It does not send any email automatically; use Mail Studio to notify the candidate when ready.
                          </span>
                        </label>
                        <div className="flex justify-end">
                          <button
                            type="submit"
                            disabled={decisionSaving || !decisionConfirmed}
                            className="px-4 py-2 rounded-xl bg-indigo-600 hover:bg-indigo-500 text-white font-bold disabled:opacity-40"
                          >
                            {decisionSaving ? 'Recording...' : 'Record Decision'}
                          </button>
                        </div>
                      </form>
                    )}
                  </div>

                  <div className="space-y-2.5">
                    <h3 className="text-xs font-bold uppercase tracking-wider text-slate-500 dark:text-zinc-400">
                      Auditable Decision History
                    </h3>
                    {(candidate.decisions || []).length === 0 ? (
                      <p className="text-slate-500 py-6 text-center">No formal hiring decisions recorded yet.</p>
                    ) : (
                      (candidate.decisions || []).map((dec) => (
                        <div key={dec.id} className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-3 space-y-1">
                          <div className="flex items-center justify-between gap-2">
                            <span className="font-bold text-slate-900 dark:text-white">
                              {dec.from_stage_label ? `${dec.from_stage_label} → ` : ''}{dec.to_stage_label}
                            </span>
                            <span className="text-[11px] text-slate-400">{formatDate(dec.created_at)}</span>
                          </div>
                          <p className="text-slate-700 dark:text-zinc-300">{dec.reason}</p>
                          {dec.notes && <p className="text-slate-500 italic">{dec.notes}</p>}
                          <p className="text-[11px] text-slate-400">By {dec.changed_by}</p>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              )}

              {/* Section 11: Communication History */}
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
                      {candidate.email_history.map((mail) => {
                        const statusKey = mail.is_test_send ? 'test' : mail.status;
                        return (
                          <div key={mail.id} className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-3 text-xs space-y-1">
                            <div className="flex items-center justify-between gap-2">
                              <span className="font-bold text-slate-900 dark:text-white">{mail.subject}</span>
                              <span className={`px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${EMAIL_BADGE_CLASS[statusKey] || EMAIL_BADGE_CLASS.failed}`}>
                                {statusKey}
                              </span>
                            </div>
                            <p className="text-[11px] text-slate-500">
                              Template: {mail.template_slug} · Provider: {mail.provider || '—'} · Sent by: {mail.sent_by} · {formatDate(mail.created_at)}
                            </p>
                            {mail.provider_request_id && (
                              <p className="text-[11px] font-mono text-slate-400">Request ID: {mail.provider_request_id}</p>
                            )}
                            {mail.error_summary && (
                              <p className="text-[11px] text-amber-600 dark:text-amber-400">{mail.error_summary}</p>
                            )}
                          </div>
                        );
                      })}
                    </div>
                  )}
                </div>
              )}
            </>
          ) : null}
        </div>
      </div>

      {/* One-Time Issued Assessment Link Modal */}
      {issuedTokenInfo && (
        <div className="fixed inset-0 z-[70] bg-black/75 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="w-full max-w-lg rounded-2xl bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 shadow-2xl p-6 space-y-4 text-xs">
            <div className="flex items-center justify-between">
              <h4 className="text-sm font-bold text-slate-900 dark:text-white flex items-center gap-2">
                <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                {issuedTokenInfo.rotated ? 'Invitation Link Rotated' : 'Invitation Link Issued'}
              </h4>
              <button type="button" onClick={() => setIssuedTokenInfo(null)} className="text-slate-400 hover:text-white">
                <X className="w-4 h-4" />
              </button>
            </div>
            <p className="text-slate-600 dark:text-zinc-300">
              For security, the raw link for <strong>{issuedTokenInfo.label}</strong> (prefix <code className="font-mono">{issuedTokenInfo.prefix}</code>) is displayed <strong>once only</strong> and is not stored in plaintext. Copy it now before closing.
            </p>
            <div className="flex gap-2">
              <input
                readOnly
                value={issuedTokenInfo.assessmentUrl}
                className="flex-1 rounded-lg border border-slate-200 dark:border-zinc-700 bg-slate-50 dark:bg-zinc-900 px-3 py-2 font-mono text-[11px]"
              />
              <button
                type="button"
                onClick={() => copyText(issuedTokenInfo.assessmentUrl)}
                className="px-3 py-2 rounded-lg bg-blue-600 text-white font-bold inline-flex items-center gap-1"
              >
                <Copy className="w-3.5 h-3.5" /> Copy
              </button>
            </div>
            <p className="text-[11px] text-slate-500">Expires: {formatDate(issuedTokenInfo.expiresAt)}</p>
            <div className="flex flex-wrap justify-end gap-2">
              {onPrepareEmail && candidate && issuedTokenInfo.assessmentUrl && (
                <button
                  type="button"
                  onClick={() => {
                    const info = issuedTokenInfo;
                    setIssuedTokenInfo(null);
                    onPrepareEmail({
                      ...candidate,
                      mode: 'single_invite',
                      recommended_email_template:
                        info.roundType === 'mcq'
                          ? 'aptitude'
                          : info.roundType === 'interview'
                            ? 'ai_interview'
                            : info.roundType || 'aptitude',
                      action_url: info.assessmentUrl,
                      attempt_id: info.attemptId,
                      round_id: info.roundId,
                      round_name: info.roundName,
                      round_type: info.roundType,
                      token_prefix: info.prefix,
                      token_expires_at: info.expiresAt,
                      duration_minutes: info.durationMinutes,
                      question_count: info.questionCount,
                      passing_score: info.passingScore,
                      instructions: info.instructions,
                      proctoring_policy: info.proctoringPolicy,
                    });
                  }}
                  className="px-4 py-1.5 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white font-bold inline-flex items-center gap-1.5"
                >
                  <Mail className="w-3.5 h-3.5" /> Send in Mail Studio
                </button>
              )}
              <button type="button" onClick={() => setIssuedTokenInfo(null)} className="px-4 py-1.5 rounded-lg bg-slate-900 dark:bg-zinc-100 text-white dark:text-zinc-950 font-bold">
                I Have Copied It
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Reschedule Modal */}
      {rescheduleTarget && (
        <div className="fixed inset-0 z-[70] bg-black/75 flex items-center justify-center p-4">
          <form onSubmit={handleRescheduleSubmit} className="w-full max-w-md rounded-2xl bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 p-5 space-y-3 text-xs">
            <h4 className="text-sm font-bold text-slate-900 dark:text-white">Reschedule — {rescheduleTarget.round_label}</h4>
            <input required type="datetime-local" value={rescheduleAt} onChange={(e) => setRescheduleAt(e.target.value)} className="w-full rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2" />
            <input value={rescheduleReason} onChange={(e) => setRescheduleReason(e.target.value)} placeholder="Reason for rescheduling" className="w-full rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2" />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setRescheduleTarget(null)} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700">Cancel</button>
              <button type="submit" disabled={rescheduleBusy} className="px-4 py-1.5 rounded-lg bg-blue-600 text-white font-bold">{rescheduleBusy ? 'Saving...' : 'Confirm'}</button>
            </div>
          </form>
        </div>
      )}

      {/* Cancel Interview Modal */}
      {cancelTarget && (
        <div className="fixed inset-0 z-[70] bg-black/75 flex items-center justify-center p-4">
          <form onSubmit={handleCancelSubmit} className="w-full max-w-md rounded-2xl bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 p-5 space-y-3 text-xs">
            <h4 className="text-sm font-bold text-slate-900 dark:text-white">Cancel — {cancelTarget.round_label}</h4>
            <textarea required rows={2} value={cancelReason} onChange={(e) => setCancelReason(e.target.value)} placeholder="Cancellation reason (min 5 chars) *" className="w-full rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2" />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setCancelTarget(null)} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700">Back</button>
              <button type="submit" disabled={cancelBusy || cancelReason.trim().length < 5} className="px-4 py-1.5 rounded-lg bg-red-600 text-white font-bold disabled:opacity-40">{cancelBusy ? 'Cancelling...' : 'Cancel Interview'}</button>
            </div>
          </form>
        </div>
      )}

      {/* Record Interview Feedback Modal */}
      {feedbackTarget && (
        <div className="fixed inset-0 z-[70] bg-black/75 flex items-center justify-center p-4">
          <form onSubmit={handleFeedbackSubmit} className="w-full max-w-md rounded-2xl bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 p-5 space-y-3 text-xs">
            <h4 className="text-sm font-bold text-slate-900 dark:text-white">Internal Feedback — {feedbackTarget.round_label}</h4>
            <div className="grid grid-cols-2 gap-2.5">
              <select value={feedbackForm.recommendation} onChange={(e) => setFeedbackForm({ ...feedbackForm, recommendation: e.target.value })} className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2">
                <option value="strong_yes">Strong Yes</option>
                <option value="yes">Yes</option>
                <option value="neutral">Neutral</option>
                <option value="no">No</option>
                <option value="strong_no">Strong No</option>
              </select>
              <input type="number" min="0" max="100" value={feedbackForm.score} onChange={(e) => setFeedbackForm({ ...feedbackForm, score: e.target.value })} placeholder="Score 0-100 (optional)" className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2" />
            </div>
            <textarea rows={2} value={feedbackForm.strengths} onChange={(e) => setFeedbackForm({ ...feedbackForm, strengths: e.target.value })} placeholder="Strengths" className="w-full rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2" />
            <textarea rows={2} value={feedbackForm.concerns} onChange={(e) => setFeedbackForm({ ...feedbackForm, concerns: e.target.value })} placeholder="Concerns" className="w-full rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2" />
            <textarea rows={2} value={feedbackForm.notes} onChange={(e) => setFeedbackForm({ ...feedbackForm, notes: e.target.value })} placeholder="Additional notes (internal only)" className="w-full rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2" />
            <div className="flex justify-end gap-2">
              <button type="button" onClick={() => setFeedbackTarget(null)} className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700">Cancel</button>
              <button type="submit" disabled={feedbackSaving} className="px-4 py-1.5 rounded-lg bg-indigo-600 text-white font-bold disabled:opacity-40">{feedbackSaving ? 'Saving...' : 'Save Feedback'}</button>
            </div>
          </form>
        </div>
      )}

      {/* Nested Proctoring Modal Fallback (when parent does not pass onOpenProctoring) */}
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
