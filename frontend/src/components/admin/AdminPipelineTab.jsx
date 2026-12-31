import React, { useCallback, useEffect, useMemo, useState } from 'react';
import { toast } from 'react-hot-toast';
import {
  Search,
  Plus,
  LayoutGrid,
  List,
  RefreshCw,
  ShieldAlert,
  UserCheck,
  Calendar,
  ChevronLeft,
  ChevronRight,
  AlertTriangle,
  GitMerge,
  X,
} from 'lucide-react';
import { adminPipelineAPI } from '../../lib/api';
import AddCandidateModal from './AddCandidateModal';
import CandidateDetailDrawer from './CandidateDetailDrawer';

const STAGE_BADGE_CLASSES = {
  applied: 'bg-slate-100 text-slate-700 dark:bg-zinc-800 dark:text-zinc-300',
  aptitude: 'bg-blue-50 text-blue-700 dark:bg-blue-950/60 dark:text-blue-300',
  coding: 'bg-indigo-50 text-indigo-700 dark:bg-indigo-950/60 dark:text-indigo-300',
  ai_interview: 'bg-purple-50 text-purple-700 dark:bg-purple-950/60 dark:text-purple-300',
  human_interview: 'bg-cyan-50 text-cyan-700 dark:bg-cyan-950/60 dark:text-cyan-300',
  final_selection: 'bg-amber-50 text-amber-700 dark:bg-amber-950/60 dark:text-amber-300',
  offer: 'bg-emerald-50 text-emerald-700 dark:bg-emerald-950/60 dark:text-emerald-300',
  hired: 'bg-emerald-600 text-white',
  rejected: 'bg-red-50 text-red-700 dark:bg-red-950/60 dark:text-red-300',
  withdrawn: 'bg-slate-200 text-slate-600 dark:bg-zinc-800 dark:text-zinc-400',
  on_hold: 'bg-orange-50 text-orange-700 dark:bg-orange-950/60 dark:text-orange-300',
};

function shortDate(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleDateString();
  } catch {
    return iso;
  }
}

export default function AdminPipelineTab({
  adminToken,
  onPrepareEmail,
  onOpenProctoring,
  onOpenReviews,
}) {
  const [meta, setMeta] = useState(null);
  const [items, setItems] = useState([]);
  const [stageCounts, setStageCounts] = useState({});
  const [total, setTotal] = useState(0);
  const [pages, setPages] = useState(1);

  const [viewMode, setViewMode] = useState('kanban'); // kanban | table
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [permissionDenied, setPermissionDenied] = useState(false);

  // Server-side filters
  const [search, setSearch] = useState('');
  const [sessionId, setSessionId] = useState('');
  const [stageFilter, setStageFilter] = useState('');
  const [assignedFilter, setAssignedFilter] = useState('');
  const [dateFrom, setDateFrom] = useState('');
  const [dateTo, setDateTo] = useState('');
  const [page, setPage] = useState(1);
  const pageSize = viewMode === 'kanban' ? 100 : 25;

  // Modals / Drawers
  const [showAddModal, setShowAddModal] = useState(false);
  const [selectedCandidateId, setSelectedCandidateId] = useState(null);
  const [selectedCandidateSession, setSelectedCandidateSession] = useState('');

  // Safe non-optimistic drag-and-drop confirmation state
  const [draggingCandidate, setDraggingCandidate] = useState(null);
  const [pendingDrop, setPendingDrop] = useState(null); // { candidate, targetStage }
  const [dropReason, setDropReason] = useState('');
  const [dropOverride, setDropOverride] = useState(false);
  const [dropError, setDropError] = useState('');
  const [dropSubmitting, setDropSubmitting] = useState(false);

  // Manual duplicate merge modal state
  const [showMergeModal, setShowMergeModal] = useState(false);
  const [mergeSessionId, setMergeSessionId] = useState('');
  const [mergeCandidates, setMergeCandidates] = useState([]);
  const [mergeLoadingCandidates, setMergeLoadingCandidates] = useState(false);
  const [mergeTargetId, setMergeTargetId] = useState('');
  const [mergeSourceId, setMergeSourceId] = useState('');
  const [mergeReason, setMergeReason] = useState('');
  const [mergeConfirmed, setMergeConfirmed] = useState(false);
  const [mergeError, setMergeError] = useState('');
  const [mergeSubmitting, setMergeSubmitting] = useState(false);

  const coreStages = meta?.core_stages || [];
  const outcomeStages = meta?.outcome_stages || [];
  const allStages = useMemo(() => [...coreStages, ...outcomeStages], [coreStages, outcomeStages]);
  const permissions = meta?.permissions || {};

  const loadMeta = useCallback(async () => {
    try {
      const m = await adminPipelineAPI.getMeta(adminToken);
      setMeta(m);
      setPermissionDenied(false);
      return m;
    } catch (err) {
      if (err.status === 403) {
        setPermissionDenied(true);
      } else {
        setError(err.message || 'Failed to load pipeline metadata.');
      }
      return null;
    }
  }, [adminToken]);

  const loadCandidates = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const res = await adminPipelineAPI.listCandidates(
        {
          q: search.trim(),
          session_id: sessionId,
          stage: stageFilter,
          assigned_recruiter: assignedFilter,
          date_from: dateFrom,
          date_to: dateTo,
          page,
          page_size: pageSize,
        },
        adminToken
      );
      setItems(res.items || []);
      setStageCounts(res.stage_counts || {});
      setTotal(res.total || 0);
      setPages(res.pages || 1);
      setPermissionDenied(false);
    } catch (err) {
      if (err.status === 403) {
        setPermissionDenied(true);
      } else {
        setError(err.message || 'Failed to load candidates.');
      }
    } finally {
      setLoading(false);
    }
  }, [adminToken, search, sessionId, stageFilter, assignedFilter, dateFrom, dateTo, page, pageSize]);

  useEffect(() => {
    loadMeta();
  }, [loadMeta]);

  useEffect(() => {
    if (!permissionDenied) loadCandidates();
  }, [loadCandidates, permissionDenied]);

  const groupedByStage = useMemo(() => {
    const map = {};
    for (const s of allStages) map[s.id] = [];
    for (const c of items) {
      if (!map[c.pipeline_stage]) map[c.pipeline_stage] = [];
      map[c.pipeline_stage].push(c);
    }
    return map;
  }, [items, allStages]);

  const openCandidate = (c) => {
    setSelectedCandidateId(c.id);
    setSelectedCandidateSession(c.session_id || '');
  };

  const handleDropOnStage = (targetStage) => {
    if (!permissions.can_transition || !draggingCandidate) return;
    if (draggingCandidate.pipeline_stage === targetStage) {
      setDraggingCandidate(null);
      return;
    }
    const allowed = meta?.allowed_transitions?.[draggingCandidate.pipeline_stage] || [];
    setDropOverride(!allowed.includes(targetStage));
    setDropReason('');
    setDropError('');
    setPendingDrop({ candidate: draggingCandidate, targetStage });
    setDraggingCandidate(null);
  };

  const confirmDropTransition = async (e) => {
    e.preventDefault();
    if (!pendingDrop) return;
    setDropSubmitting(true);
    setDropError('');
    const { candidate, targetStage } = pendingDrop;
    try {
      await adminPipelineAPI.transitionStage(
        candidate.id,
        {
          to_stage: targetStage,
          reason: dropReason.trim(),
          manual_override: dropOverride,
          expected_version: candidate.version,
          idempotency_key: `dnd-${candidate.id}-${candidate.version}-${targetStage}-${Date.now()}`,
          session_id: candidate.session_id,
        },
        adminToken
      );
      toast.success(`Moved ${candidate.name} to ${allStages.find((s) => s.id === targetStage)?.label || targetStage}`);
      setPendingDrop(null);
      await loadCandidates();
    } catch (err) {
      setDropError(err.message || 'Server rejected the stage transition.');
      toast.error(err.message || 'Transition rejected');
    } finally {
      setDropSubmitting(false);
    }
  };

  const clearFilters = () => {
    setSearch('');
    setSessionId('');
    setStageFilter('');
    setAssignedFilter('');
    setDateFrom('');
    setDateTo('');
    setPage(1);
  };

  const loadMergeCandidates = useCallback(async (sid) => {
    if (!sid) {
      setMergeCandidates([]);
      return;
    }
    setMergeLoadingCandidates(true);
    setMergeError('');
    try {
      const res = await adminPipelineAPI.listCandidates(
        { session_id: sid, page: 1, page_size: 100 },
        adminToken
      );
      setMergeCandidates(res.items || []);
    } catch (err) {
      setMergeError(err.message || 'Failed to load candidates for this session.');
      setMergeCandidates([]);
    } finally {
      setMergeLoadingCandidates(false);
    }
  }, [adminToken]);

  const openMergeModal = () => {
    const initialSid = sessionId || meta?.sessions?.[0]?.id || '';
    setMergeSessionId(initialSid);
    setMergeTargetId('');
    setMergeSourceId('');
    setMergeReason('');
    setMergeConfirmed(false);
    setMergeError('');
    setShowMergeModal(true);
    if (initialSid) loadMergeCandidates(initialSid);
  };

  const handleMergeSessionChange = (sid) => {
    setMergeSessionId(sid);
    setMergeTargetId('');
    setMergeSourceId('');
    setMergeConfirmed(false);
    setMergeError('');
    loadMergeCandidates(sid);
  };

  const handleMergeSubmit = async (e) => {
    e.preventDefault();
    setMergeError('');
    if (!mergeSessionId || !mergeTargetId || !mergeSourceId) {
      setMergeError('Select a session, target candidate, and source candidate.');
      return;
    }
    if (mergeTargetId === mergeSourceId) {
      setMergeError('Target and source must be two distinct candidates.');
      return;
    }
    if (mergeReason.trim().length < 5) {
      setMergeError('Please enter a merge reason (at least 5 characters).');
      return;
    }
    if (!mergeConfirmed) {
      setMergeError('Please confirm the merge before proceeding.');
      return;
    }
    setMergeSubmitting(true);
    try {
      const res = await adminPipelineAPI.mergeCandidates(
        {
          session_id: mergeSessionId,
          target_candidate_id: mergeTargetId,
          source_candidate_id: mergeSourceId,
          reason: mergeReason.trim(),
        },
        adminToken
      );
      const summary = res?.merge_summary || {};
      toast.success(
        `Merged duplicate into target (${summary.moved_attempts || 0} attempt(s), ${summary.moved_interviews || 0} interview(s), ${summary.moved_applications || 0} application(s) preserved).`
      );
      setShowMergeModal(false);
      await loadCandidates();
    } catch (err) {
      setMergeError(err.message || 'Merge failed.');
    } finally {
      setMergeSubmitting(false);
    }
  };

  if (permissionDenied) {
    return (
      <div role="alert" className="rounded-2xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/30 p-10 text-center space-y-2">
        <ShieldAlert className="w-8 h-8 text-red-500 mx-auto" />
        <h3 className="text-base font-bold text-red-800 dark:text-red-300">Permission Denied</h3>
        <p className="text-xs text-red-700 dark:text-red-400">
          Your admin role does not have access to the Recruitment Pipeline.
        </p>
      </div>
    );
  }

  return (
    <div className="space-y-5">
      {/* Header Bar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-base font-bold text-slate-900 dark:text-white">
            Recruitment Pipeline
          </h3>
          <p className="text-xs text-slate-500 dark:text-zinc-400">
            7-stage human-controlled hiring pipeline &bull; {total} candidate{total === 1 ? '' : 's'} matching filters
            {meta?.admin_role && (
              <span className="ml-2 px-2 py-0.5 rounded-full bg-slate-100 dark:bg-zinc-800 text-[10px] font-bold uppercase text-slate-600 dark:text-zinc-300">
                Role: {meta.admin_role}
              </span>
            )}
          </p>
        </div>

        <div className="flex flex-wrap items-center gap-2">
          <div className="flex p-0.5 rounded-xl bg-slate-100 dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800">
            <button
              type="button"
              onClick={() => { setViewMode('kanban'); setPage(1); }}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 ${
                viewMode === 'kanban'
                  ? 'bg-white dark:bg-zinc-100 text-slate-900 dark:text-zinc-950 shadow-sm'
                  : 'text-slate-500 dark:text-zinc-400'
              }`}
            >
              <LayoutGrid className="w-3.5 h-3.5" /> Kanban
            </button>
            <button
              type="button"
              onClick={() => { setViewMode('table'); setPage(1); }}
              className={`px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 ${
                viewMode === 'table'
                  ? 'bg-white dark:bg-zinc-100 text-slate-900 dark:text-zinc-950 shadow-sm'
                  : 'text-slate-500 dark:text-zinc-400'
              }`}
            >
              <List className="w-3.5 h-3.5" /> Table
            </button>
          </div>

          <button
            type="button"
            onClick={loadCandidates}
            className="px-3 py-1.5 rounded-xl border border-slate-200 dark:border-zinc-700 text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-slate-50 dark:hover:bg-zinc-800 flex items-center gap-1.5"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
          </button>

          {permissions.can_manage && (
            <>
              <button
                type="button"
                onClick={openMergeModal}
                className="px-3 py-1.5 rounded-xl border border-slate-200 dark:border-zinc-700 text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-slate-50 dark:hover:bg-zinc-800 flex items-center gap-1.5"
              >
                <GitMerge className="w-3.5 h-3.5" /> Merge Duplicate
              </button>
              <button
                type="button"
                onClick={() => setShowAddModal(true)}
                className="px-3.5 py-1.5 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold shadow flex items-center gap-1.5"
              >
                <Plus className="w-4 h-4" /> Add Candidate
              </button>
            </>
          )}
        </div>
      </div>

      {/* Filters */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-7 gap-2.5 p-3.5 rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50/60 dark:bg-zinc-900/40 text-xs">
        <div className="relative lg:col-span-2">
          <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            aria-label="Search candidates"
            placeholder="Search name, email, or phone..."
            value={search}
            onChange={(e) => { setSearch(e.target.value); setPage(1); }}
            className="w-full rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 pl-8 pr-3 py-1.5 text-slate-900 dark:text-zinc-100"
          />
        </div>

        <select
          aria-label="Filter by session"
          value={sessionId}
          onChange={(e) => { setSessionId(e.target.value); setPage(1); }}
          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Sessions / Jobs</option>
          {(meta?.sessions || []).map((s) => (
            <option key={s.id} value={s.id}>{s.job_title} ({s.name})</option>
          ))}
        </select>

        <select
          aria-label="Filter by stage"
          value={stageFilter}
          onChange={(e) => { setStageFilter(e.target.value); setPage(1); }}
          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Stages</option>
          {allStages.map((s) => (
            <option key={s.id} value={s.id}>{s.label}</option>
          ))}
        </select>

        <select
          aria-label="Filter by assigned recruiter"
          value={assignedFilter}
          onChange={(e) => { setAssignedFilter(e.target.value); setPage(1); }}
          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Recruiters</option>
          {(meta?.assignable_recruiters || []).map((r) => (
            <option key={r.email} value={r.email}>
              {r.full_name || r.email}
            </option>
          ))}
        </select>

        <input
          type="date"
          aria-label="Application date from"
          value={dateFrom}
          onChange={(e) => { setDateFrom(e.target.value); setPage(1); }}
          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-slate-900 dark:text-zinc-100"
        />

        <div className="flex gap-1.5">
          <input
            type="date"
            aria-label="Application date to"
            value={dateTo}
            onChange={(e) => { setDateTo(e.target.value); setPage(1); }}
            className="flex-1 min-w-0 rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5 text-slate-900 dark:text-zinc-100"
          />
          <button
            type="button"
            onClick={clearFilters}
            title="Clear filters"
            className="px-2 rounded-lg border border-slate-200 dark:border-zinc-700 text-slate-500 hover:text-slate-900 dark:hover:text-white"
          >
            <X className="w-3.5 h-3.5" />
          </button>
        </div>
      </div>

      {/* Outcome Counts Strip */}
      <div className="flex flex-wrap gap-2">
        {outcomeStages.map((out) => (
          <button
            key={out.id}
            type="button"
            onClick={() => { setStageFilter(stageFilter === out.id ? '' : out.id); setPage(1); }}
            onDragOver={(e) => { if (permissions.can_transition) e.preventDefault(); }}
            onDrop={() => handleDropOnStage(out.id)}
            className={`px-3 py-1.5 rounded-xl text-xs font-semibold border transition flex items-center gap-2 ${
              stageFilter === out.id
                ? 'border-blue-500 bg-blue-500/10 text-blue-600 dark:text-blue-400'
                : 'border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] text-slate-600 dark:text-zinc-300'
            }`}
          >
            <span>{out.label}</span>
            <span className="px-1.5 py-0.5 rounded-full bg-slate-100 dark:bg-zinc-800 text-[10px] font-bold">
              {stageCounts[out.id] ?? 0}
            </span>
          </button>
        ))}
      </div>

      {/* States */}
      {loading ? (
        <div className="py-16 text-center text-xs text-slate-500 dark:text-zinc-400 flex flex-col items-center gap-3">
          <div className="w-7 h-7 rounded-full border-2 border-blue-500 border-t-transparent animate-spin" />
          <span>Loading recruitment pipeline...</span>
        </div>
      ) : error ? (
        <div role="alert" className="rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/30 p-6 text-center space-y-2 text-xs text-red-700 dark:text-red-300">
          <AlertTriangle className="w-5 h-5 mx-auto" />
          <p>{error}</p>
          <button type="button" onClick={loadCandidates} className="px-3 py-1 rounded-lg bg-red-600 text-white font-bold">
            Retry
          </button>
        </div>
      ) : items.length === 0 ? (
        <div className="rounded-2xl border border-dashed border-slate-300 dark:border-zinc-800 p-12 text-center space-y-2">
          <p className="text-sm font-semibold text-slate-700 dark:text-zinc-300">No candidates found</p>
          <p className="text-xs text-slate-500 dark:text-zinc-500">
            Try adjusting filters or add a candidate to begin tracking the 7-stage pipeline.
          </p>
        </div>
      ) : viewMode === 'kanban' ? (
        <div className="space-y-2.5">
          {total > items.length && (
            <div className="flex flex-wrap items-center justify-between gap-2 rounded-xl border border-amber-200 dark:border-amber-900/60 bg-amber-50 dark:bg-amber-950/30 px-3.5 py-2 text-xs text-amber-800 dark:text-amber-300">
              <span className="flex items-center gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0" />
                Showing {items.length} of {total} — switch to Table view to paginate all
              </span>
              <button
                type="button"
                onClick={() => { setViewMode('table'); setPage(1); }}
                className="px-2.5 py-1 rounded-lg bg-amber-600 hover:bg-amber-500 text-white font-semibold"
              >
                Switch to Table
              </button>
            </div>
          )}
          <div className="overflow-x-auto pb-3">
          <div className="grid grid-flow-col auto-cols-[minmax(250px,1fr)] gap-3 min-w-max">
            {coreStages.map((stage) => {
              const colCards = groupedByStage[stage.id] || [];
              return (
                <div
                  key={stage.id}
                  data-testid={`pipeline-col-${stage.id}`}
                  onDragOver={(e) => { if (permissions.can_transition) e.preventDefault(); }}
                  onDrop={() => handleDropOnStage(stage.id)}
                  className="rounded-2xl border border-slate-200 dark:border-zinc-800 bg-slate-50/70 dark:bg-zinc-900/40 flex flex-col max-h-[620px]"
                >
                  <div className="px-3.5 py-2.5 border-b border-slate-200/80 dark:border-zinc-800 flex items-center justify-between gap-2">
                    <span className="text-xs font-bold text-slate-800 dark:text-zinc-100 truncate">
                      {stage.label}
                    </span>
                    <span className="px-2 py-0.5 rounded-full text-[10px] font-bold bg-white dark:bg-zinc-800 text-slate-700 dark:text-zinc-200 border border-slate-200 dark:border-zinc-700">
                      {stageCounts[stage.id] ?? colCards.length}
                    </span>
                  </div>
                  <div className="p-2.5 space-y-2.5 overflow-y-auto flex-1">
                    {colCards.length === 0 ? (
                      <p className="text-[11px] text-slate-400 dark:text-zinc-600 text-center py-6">
                        Empty
                      </p>
                    ) : (
                      colCards.map((c) => (
                        <div
                          key={c.id}
                          draggable={Boolean(permissions.can_transition)}
                          onDragStart={() => setDraggingCandidate(c)}
                          onDragEnd={() => setDraggingCandidate(null)}
                          onClick={() => openCandidate(c)}
                          role="button"
                          tabIndex={0}
                          onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') openCandidate(c); }}
                          className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-[#121217] p-3 space-y-2 hover:border-blue-500/60 transition cursor-pointer shadow-sm"
                        >
                          <div className="flex items-start justify-between gap-2">
                            <p className="text-xs font-bold text-slate-900 dark:text-white leading-snug">
                              {c.name}
                            </p>
                            {c.match_score !== null && c.match_score !== undefined && (
                              <span className="text-[10px] font-bold px-1.5 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-600 dark:text-zinc-300 shrink-0">
                                {c.match_score}%
                              </span>
                            )}
                          </div>
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400 truncate">
                            {c.job_title} · {c.session_name}
                          </p>
                          <div className="flex flex-wrap items-center justify-between gap-1 text-[10px] text-slate-400 dark:text-zinc-500">
                            <span className="flex items-center gap-1">
                              <Calendar className="w-3 h-3" /> {shortDate(c.applied_at)}
                            </span>
                            {c.assigned_recruiter_email && (
                              <span className="flex items-center gap-1 truncate max-w-[120px]">
                                <UserCheck className="w-3 h-3 text-blue-500 shrink-0" />
                                {c.assigned_recruiter_email.split('@')[0]}
                              </span>
                            )}
                          </div>
                        </div>
                      ))
                    )}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
        </div>
      ) : (
        <div className="overflow-x-auto rounded-xl border border-slate-200 dark:border-zinc-800">
          <table className="w-full text-left border-collapse text-xs">
            <thead className="bg-slate-50 dark:bg-zinc-900/70 text-slate-500 dark:text-zinc-400 uppercase text-[10px]">
              <tr>
                <th className="py-3 px-4">Candidate</th>
                <th className="py-3 px-4">Role / Session</th>
                <th className="py-3 px-4">Stage</th>
                <th className="py-3 px-4">Applied</th>
                <th className="py-3 px-4">Recruiter</th>
                <th className="py-3 px-4">Rounds</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-100 dark:divide-zinc-800/80">
              {items.map((c) => (
                <tr
                  key={c.id}
                  onClick={() => openCandidate(c)}
                  className="hover:bg-slate-50 dark:hover:bg-zinc-900/50 cursor-pointer transition"
                >
                  <td className="py-3 px-4">
                    <div className="font-bold text-slate-900 dark:text-white">{c.name}</div>
                    <div className="text-[11px] text-slate-500 font-mono">{c.normalized_email}</div>
                  </td>
                  <td className="py-3 px-4 text-slate-600 dark:text-zinc-300">
                    <div>{c.job_title}</div>
                    <div className="text-[11px] text-slate-400">{c.session_name}</div>
                  </td>
                  <td className="py-3 px-4">
                    <span className={`px-2.5 py-0.5 rounded-full text-[10px] font-bold ${STAGE_BADGE_CLASSES[c.pipeline_stage] || ''}`}>
                      {c.pipeline_stage_label}
                    </span>
                  </td>
                  <td className="py-3 px-4 text-slate-500">{shortDate(c.applied_at)}</td>
                  <td className="py-3 px-4 text-slate-500">{c.assigned_recruiter_email || 'Unassigned'}</td>
                  <td className="py-3 px-4 text-slate-500">{c.completed_rounds_count}/{c.total_attempts_count}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Pagination */}
      {total > 0 && pages > 1 && (
        <div className="flex items-center justify-between text-xs text-slate-500 dark:text-zinc-400">
          <span>Page {page} of {pages} ({total} total)</span>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="px-3 py-1 rounded-lg border border-slate-200 dark:border-zinc-700 disabled:opacity-40 flex items-center gap-1"
            >
              <ChevronLeft className="w-3.5 h-3.5" /> Prev
            </button>
            <button
              type="button"
              disabled={page >= pages}
              onClick={() => setPage((p) => Math.min(pages, p + 1))}
              className="px-3 py-1 rounded-lg border border-slate-200 dark:border-zinc-700 disabled:opacity-40 flex items-center gap-1"
            >
              Next <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* Safe Non-Optimistic Drag-Drop Confirmation Modal */}
      {pendingDrop && (
        <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4">
          <form
            onSubmit={confirmDropTransition}
            className="w-full max-w-md bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 rounded-2xl p-6 space-y-4 shadow-2xl text-xs"
          >
            <h4 className="text-sm font-bold text-slate-900 dark:text-white">
              Confirm Stage Transition
            </h4>
            <p className="text-slate-600 dark:text-zinc-300">
              Move <strong>{pendingDrop.candidate.name}</strong> from{' '}
              <strong>{pendingDrop.candidate.pipeline_stage_label}</strong> to{' '}
              <strong>{allStages.find((s) => s.id === pendingDrop.targetStage)?.label || pendingDrop.targetStage}</strong>.
            </p>
            {dropError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 dark:bg-red-950/40 dark:border-red-900/60 px-3 py-2 text-red-700 dark:text-red-300">
                {dropError}
              </div>
            )}
            <input
              type="text"
              value={dropReason}
              onChange={(e) => setDropReason(e.target.value)}
              placeholder={dropOverride ? 'Reason required for manual override (min 5 chars)' : 'Reason for moving candidate'}
              className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
            />
            <label className="flex items-center gap-2 cursor-pointer">
              <input
                type="checkbox"
                checked={dropOverride}
                onChange={(e) => setDropOverride(e.target.checked)}
                className="h-4 w-4 rounded"
              />
              <span>Manual override (required when skipping stages or reopening)</span>
            </label>
            <div className="flex justify-end gap-2">
              <button
                type="button"
                onClick={() => setPendingDrop(null)}
                className="px-3.5 py-2 rounded-xl border border-slate-200 dark:border-zinc-700 font-semibold"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={dropSubmitting}
                className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-bold disabled:opacity-40"
              >
                {dropSubmitting ? 'Updating...' : 'Confirm Move'}
              </button>
            </div>
          </form>
        </div>
      )}

      {showMergeModal && (
        <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4">
          <form
            onSubmit={handleMergeSubmit}
            className="w-full max-w-lg bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 rounded-2xl p-6 space-y-4 shadow-2xl text-xs"
          >
            <div className="flex items-start justify-between gap-3">
              <div>
                <h4 className="text-sm font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                  <GitMerge className="w-4 h-4 text-blue-500" /> Merge Duplicate Candidates
                </h4>
                <p className="text-slate-500 dark:text-zinc-400 mt-0.5">
                  Same-session manual merge only. Source is archived while attempts, interviews, notes, and applications move to target.
                </p>
              </div>
              <button
                type="button"
                onClick={() => setShowMergeModal(false)}
                aria-label="Close merge modal"
                className="p-1 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-white"
              >
                <X className="w-4 h-4" />
              </button>
            </div>

            {mergeError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 dark:bg-red-950/40 dark:border-red-900/60 px-3 py-2 text-red-700 dark:text-red-300">
                {mergeError}
              </div>
            )}

            <label className="block space-y-1">
              <span className="font-semibold text-slate-600 dark:text-zinc-300">Recruitment Session *</span>
              <select
                required
                value={mergeSessionId}
                onChange={(e) => handleMergeSessionChange(e.target.value)}
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-slate-900 dark:text-zinc-100"
              >
                <option value="">Select session...</option>
                {(meta?.sessions || []).map((s) => (
                  <option key={s.id} value={s.id}>{s.job_title} ({s.name})</option>
                ))}
              </select>
            </label>

            {mergeLoadingCandidates ? (
              <p className="text-slate-500 dark:text-zinc-400 py-2">Loading session candidates...</p>
            ) : (
              <>
                <label className="block space-y-1">
                  <span className="font-semibold text-slate-600 dark:text-zinc-300">Target Candidate (Keep) *</span>
                  <select
                    required
                    value={mergeTargetId}
                    onChange={(e) => {
                      const val = e.target.value;
                      setMergeTargetId(val);
                      if (val && val === mergeSourceId) setMergeSourceId('');
                    }}
                    className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-slate-900 dark:text-zinc-100"
                  >
                    <option value="">Select target candidate to keep...</option>
                    {mergeCandidates.map((c) => (
                      <option key={c.id} value={c.id}>
                        {c.name} ({c.normalized_email || c.email}) — {c.pipeline_stage_label}
                      </option>
                    ))}
                  </select>
                </label>

                <label className="block space-y-1">
                  <span className="font-semibold text-slate-600 dark:text-zinc-300">Source Candidate (Merge & Archive) *</span>
                  <select
                    required
                    value={mergeSourceId}
                    onChange={(e) => setMergeSourceId(e.target.value)}
                    className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-slate-900 dark:text-zinc-100"
                  >
                    <option value="">Select duplicate candidate to merge...</option>
                    {mergeCandidates
                      .filter((c) => c.id !== mergeTargetId)
                      .map((c) => (
                        <option key={c.id} value={c.id}>
                          {c.name} ({c.normalized_email || c.email}) — {c.pipeline_stage_label}
                        </option>
                      ))}
                  </select>
                </label>
              </>
            )}

            <label className="block space-y-1">
              <span className="font-semibold text-slate-600 dark:text-zinc-300">Reason (min 5 characters) *</span>
              <textarea
                rows={2}
                required
                value={mergeReason}
                onChange={(e) => setMergeReason(e.target.value)}
                placeholder="e.g. Same applicant submitted with alternate email, verified by phone and interview."
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-slate-900 dark:text-zinc-100"
              />
            </label>

            <label className="flex items-start gap-2 cursor-pointer text-slate-600 dark:text-zinc-300">
              <input
                type="checkbox"
                checked={mergeConfirmed}
                onChange={(e) => setMergeConfirmed(e.target.checked)}
                className="h-4 w-4 rounded mt-0.5"
              />
              <span>
                I confirm these records represent the same candidate. The source record will be archived and cannot be merged again.
              </span>
            </label>

            <div className="flex justify-end gap-2 pt-2 border-t border-slate-200 dark:border-zinc-800">
              <button
                type="button"
                onClick={() => setShowMergeModal(false)}
                className="px-3.5 py-2 rounded-xl border border-slate-200 dark:border-zinc-700 font-semibold"
              >
                Cancel
              </button>
              <button
                type="submit"
                disabled={mergeSubmitting || mergeLoadingCandidates || !mergeConfirmed}
                className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-bold disabled:opacity-40"
              >
                {mergeSubmitting ? 'Merging...' : 'Confirm Merge'}
              </button>
            </div>
          </form>
        </div>
      )}

      {showAddModal && (
        <AddCandidateModal
          adminToken={adminToken}
          sessions={meta?.sessions || []}
          coreStages={coreStages}
          assignableRecruiters={meta?.assignable_recruiters || []}
          defaultSessionId={sessionId}
          onClose={() => setShowAddModal(false)}
          onCreated={() => {
            setShowAddModal(false);
            loadCandidates();
          }}
        />
      )}

      {selectedCandidateId && (
        <CandidateDetailDrawer
          candidateId={selectedCandidateId}
          sessionId={selectedCandidateSession}
          adminToken={adminToken}
          allStages={allStages}
          assignableRecruiters={meta?.assignable_recruiters || []}
          permissions={permissions}
          onClose={() => setSelectedCandidateId(null)}
          onUpdated={() => loadCandidates()}
          onPrepareEmail={onPrepareEmail}
          onOpenProctoring={onOpenProctoring}
          onOpenReviews={onOpenReviews}
        />
      )}
    </div>
  );
}
