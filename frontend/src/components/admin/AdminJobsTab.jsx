import React, { useCallback, useEffect, useState } from 'react';
import { toast } from 'react-hot-toast';
import {
  Plus,
  RefreshCw,
  Search,
  Edit3,
  Layers,
  Archive,
  Play,
  PauseCircle,
  Lock,
  X,
  AlertTriangle,
  Trash2,
} from 'lucide-react';
import { adminPipelineAPI, adminSessionsAPI } from '../../lib/api';

const STATUS_BADGE = {
  active: 'bg-emerald-500/10 text-emerald-600 dark:text-emerald-400 border-emerald-500/20',
  draft: 'bg-amber-500/10 text-amber-600 dark:text-amber-400 border-amber-500/20',
  closed: 'bg-slate-500/10 text-slate-600 dark:text-zinc-300 border-slate-400/30',
  completed: 'bg-blue-500/10 text-blue-600 dark:text-blue-400 border-blue-500/20',
  archived: 'bg-zinc-500/10 text-zinc-500 dark:text-zinc-400 border-zinc-400/30',
  analysis: 'bg-purple-500/10 text-purple-600 dark:text-purple-400 border-purple-500/20',
};

const EMPTY_JOB_FORM = {
  company_id: '',
  name: '',
  job_title: '',
  job_description: '',
  work_location: '',
  stipend_display: '',
  min_salary: '',
  max_salary: '',
  salary_currency: 'INR',
  employment_type: 'Full-time',
  workplace_type: 'Remote',
  required_skills_text: '',
  preferred_locations_text: '',
  min_experience: '',
  is_internal_recruitment: false,
  default_retention_days: 30,
};

function makeDefaultRound(order) {
  return {
    name: order === 1 ? 'Aptitude / MCQ Round' : `Round ${order}`,
    round_type: order === 1 ? 'mcq' : 'human_interview',
    order,
    time_limit_minutes: 30,
    passing_score: 50,
    mcq_question_count: 15,
    human_interview_url: '',
    human_interview_notes: '',
  };
}

export default function AdminJobsTab({ adminToken, recruiters = [], adminRole = '' }) {
  const canWrite = adminRole === 'super_admin' || adminRole === 'admin' || adminRole === 'hiring_manager';

  const [sessions, setSessions] = useState([]);
  const [fallbackCompanies, setFallbackCompanies] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [search, setSearch] = useState('');
  const [statusFilter, setStatusFilter] = useState('');

  const companyOptions = recruiters.length > 0 ? recruiters : fallbackCompanies;

  useEffect(() => {
    if (recruiters.length > 0 || !canWrite || !adminToken) return;
    let cancelled = false;
    adminPipelineAPI
      .getMeta(adminToken)
      .then((meta) => {
        if (!cancelled && Array.isArray(meta?.companies)) {
          setFallbackCompanies(meta.companies);
        }
      })
      .catch(() => {});
    return () => {
      cancelled = true;
    };
  }, [recruiters.length, canWrite, adminToken]);

  // Create/Edit job modal
  const [showJobModal, setShowJobModal] = useState(false);
  const [editingSessionId, setEditingSessionId] = useState(null);
  const [jobForm, setJobForm] = useState(EMPTY_JOB_FORM);
  const [jobSaving, setJobSaving] = useState(false);
  const [jobModalError, setJobModalError] = useState('');

  // Rounds configuration modal
  const [roundsModalSession, setRoundsModalSession] = useState(null);
  const [roundsDraft, setRoundsDraft] = useState([]);
  const [roundsLoading, setRoundsLoading] = useState(false);
  const [roundsSaving, setRoundsSaving] = useState(false);
  const [roundsError, setRoundsError] = useState('');
  const [roundsSuccess, setRoundsSuccess] = useState('');

  const loadSessions = useCallback(async () => {
    setLoading(true);
    setError('');
    try {
      const params = {};
      if (statusFilter) params.status = statusFilter;
      if (search.trim()) params.q = search.trim();
      const data = await adminSessionsAPI.list(params, adminToken);
      setSessions(Array.isArray(data) ? data : data?.items || []);
    } catch (err) {
      setError(err.message || 'Failed to load jobs.');
    } finally {
      setLoading(false);
    }
  }, [adminToken, search, statusFilter]);

  useEffect(() => {
    loadSessions();
  }, [loadSessions]);

  const openCreateModal = () => {
    setEditingSessionId(null);
    setJobModalError('');
    setJobForm({
      ...EMPTY_JOB_FORM,
      company_id: companyOptions?.[0]?.id || '',
    });
    setShowJobModal(true);
  };

  const openEditModal = async (sessionId) => {
    setJobModalError('');
    setEditingSessionId(sessionId);
    setShowJobModal(true);
    try {
      const detail = await adminSessionsAPI.get(sessionId, adminToken);
      const criteria = detail.criteria || {};
      setJobForm({
        company_id: detail.company_id || '',
        name: detail.name || '',
        job_title: detail.job_title || '',
        job_description: detail.job_description || '',
        work_location: detail.work_location || '',
        stipend_display: detail.stipend_display || '',
        min_salary: detail.min_salary ?? '',
        max_salary: detail.max_salary ?? '',
        salary_currency: detail.salary_currency || 'INR',
        employment_type: criteria.employment_type || 'Full-time',
        workplace_type: criteria.workplace_type || 'Remote',
        required_skills_text: Array.isArray(criteria.required_skills) ? criteria.required_skills.join(', ') : '',
        preferred_locations_text: Array.isArray(criteria.preferred_locations) ? criteria.preferred_locations.join(', ') : '',
        min_experience: criteria.min_experience ?? '',
        is_internal_recruitment: Boolean(detail.is_internal_recruitment),
        default_retention_days: detail.default_retention_days || 30,
      });
    } catch (err) {
      setJobModalError(err.message || 'Failed to load job details.');
    }
  };

  const handleSaveJob = async (targetStatus) => {
    setJobModalError('');
    if (!editingSessionId && !jobForm.company_id) {
      setJobModalError('Please select a company for this job.');
      return;
    }
    if (!jobForm.name.trim() || !jobForm.job_title.trim() || !jobForm.job_description.trim()) {
      setJobModalError('Session name, job title, and job description are required.');
      return;
    }

    const payload = {
      name: jobForm.name.trim(),
      job_title: jobForm.job_title.trim(),
      job_description: jobForm.job_description.trim(),
      work_location: jobForm.work_location.trim(),
      stipend_display: jobForm.stipend_display.trim(),
      min_salary: jobForm.min_salary === '' ? null : Number(jobForm.min_salary),
      max_salary: jobForm.max_salary === '' ? null : Number(jobForm.max_salary),
      salary_currency: jobForm.salary_currency || 'INR',
      is_internal_recruitment: Boolean(jobForm.is_internal_recruitment),
      default_retention_days: Number(jobForm.default_retention_days) || 30,
      criteria: {
        employment_type: jobForm.employment_type,
        workplace_type: jobForm.workplace_type,
        required_skills: jobForm.required_skills_text
          .split(',')
          .map((x) => x.trim())
          .filter(Boolean),
        preferred_locations: jobForm.preferred_locations_text
          .split(',')
          .map((x) => x.trim())
          .filter(Boolean),
        min_experience: jobForm.min_experience === '' ? null : Number(jobForm.min_experience),
      },
    };
    if (targetStatus) payload.status = targetStatus;
    if (!editingSessionId) payload.company_id = jobForm.company_id;

    setJobSaving(true);
    try {
      if (editingSessionId) {
        await adminSessionsAPI.update(editingSessionId, payload, adminToken);
        toast.success(targetStatus ? `Job updated (${targetStatus}).` : 'Job details saved.');
      } else {
        await adminSessionsAPI.create(payload, adminToken);
        toast.success(targetStatus === 'draft' ? 'Job saved as draft.' : 'Job created and published.');
      }
      setShowJobModal(false);
      await loadSessions();
    } catch (err) {
      setJobModalError(err.message || 'Failed to save job.');
    } finally {
      setJobSaving(false);
    }
  };

  const handleStatusChange = async (session, nextStatus) => {
    try {
      await adminSessionsAPI.update(session.id, { status: nextStatus }, adminToken);
      toast.success(`"${session.title || session.job_title}" moved to ${nextStatus}.`);
      await loadSessions();
    } catch (err) {
      toast.error(err.message || 'Failed to update job status.');
    }
  };

  const handleArchive = async (session) => {
    try {
      await adminSessionsAPI.remove(session.id, adminToken);
      toast.success(`"${session.title || session.job_title}" archived.`);
      await loadSessions();
    } catch (err) {
      toast.error(err.message || 'Failed to archive job.');
    }
  };

  const openRoundsModal = async (session) => {
    setRoundsModalSession(session);
    setRoundsError('');
    setRoundsSuccess('');
    setRoundsLoading(true);
    try {
      const data = await adminSessionsAPI.getRounds(session.id, adminToken);
      const existing = data?.rounds || [];
      setRoundsDraft(
        existing.length > 0
          ? existing.map((r, i) => ({
              name: r.name || `Round ${i + 1}`,
              round_type: r.round_type || 'mcq',
              order: r.round_number || i + 1,
              time_limit_minutes: r.time_limit_minutes || 30,
              passing_score: r.passing_score ?? 50,
              mcq_question_count: r.mcq_question_count || 15,
              human_interview_url: r.human_interview_url || '',
              human_interview_notes: r.human_interview_notes || '',
            }))
          : [makeDefaultRound(1)]
      );
    } catch (err) {
      setRoundsError(err.message || 'Failed to load rounds.');
    } finally {
      setRoundsLoading(false);
    }
  };

  const handleSaveRounds = async (e) => {
    e.preventDefault();
    if (!roundsModalSession) return;
    setRoundsError('');
    setRoundsSuccess('');
    setRoundsSaving(true);
    try {
      const normalized = roundsDraft.map((r, i) => ({
        name: r.name.trim() || `Round ${i + 1}`,
        round_type: r.round_type,
        order: Number(r.order) || i + 1,
        time_limit_minutes: Number(r.time_limit_minutes) || 30,
        passing_score: Number(r.passing_score),
        mcq_question_count: r.round_type === 'mcq' ? Number(r.mcq_question_count) || 15 : 0,
        human_interview_url: r.round_type === 'human_interview' ? r.human_interview_url.trim() : '',
        human_interview_notes: r.round_type === 'human_interview' ? r.human_interview_notes.trim() : '',
      }));
      await adminSessionsAPI.saveRounds(roundsModalSession.id, normalized, adminToken);
      setRoundsSuccess('Assessment rounds saved successfully.');
      toast.success('Assessment rounds saved.');
      await loadSessions();
    } catch (err) {
      setRoundsError(err.message || 'Failed to save rounds.');
    } finally {
      setRoundsSaving(false);
    }
  };

  return (
    <div className="space-y-5">
      {/* Toolbar */}
      <div className="flex flex-wrap items-center justify-between gap-3">
        <div>
          <h3 className="text-base font-bold text-slate-900 dark:text-white">Jobs &amp; Hiring Sessions</h3>
          <p className="text-xs text-slate-500 dark:text-zinc-400">
            Create, edit, publish, close, archive, and configure assessment rounds.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <button
            type="button"
            onClick={loadSessions}
            className="px-3 py-1.5 rounded-xl border border-slate-200 dark:border-zinc-700 text-xs font-semibold flex items-center gap-1.5 text-slate-700 dark:text-zinc-200 hover:bg-slate-50 dark:hover:bg-zinc-800"
          >
            <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} /> Refresh
          </button>
          {canWrite && (
            <button
              type="button"
              onClick={openCreateModal}
              className="px-3.5 py-1.5 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold flex items-center gap-1.5 shadow"
            >
              <Plus className="w-4 h-4" /> Create Job
            </button>
          )}
        </div>
      </div>

      {/* Filters */}
      <div className="flex flex-wrap gap-2.5 text-xs">
        <div className="relative flex-1 min-w-[200px] max-w-sm">
          <Search className="w-3.5 h-3.5 text-slate-400 absolute left-3 top-1/2 -translate-y-1/2" />
          <input
            type="text"
            aria-label="Search jobs"
            placeholder="Search job title, company, or location..."
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 pl-8 pr-3 py-2 text-slate-900 dark:text-zinc-100"
          />
        </div>
        <select
          aria-label="Filter jobs by status"
          value={statusFilter}
          onChange={(e) => setStatusFilter(e.target.value)}
          className="rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Statuses</option>
          <option value="draft">Draft</option>
          <option value="active">Active (Published)</option>
          <option value="closed">Closed</option>
          <option value="completed">Completed</option>
          <option value="archived">Archived</option>
          <option value="analysis">Analysis</option>
        </select>
      </div>

      {error && (
        <div role="alert" className="rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/30 p-3.5 text-xs text-red-700 dark:text-red-300 flex items-center justify-between gap-2">
          <span>{error}</span>
          <button type="button" onClick={loadSessions} className="font-bold underline">Retry</button>
        </div>
      )}

      {loading ? (
        <div className="py-12 text-center text-xs text-slate-500 dark:text-zinc-400">Loading jobs...</div>
      ) : sessions.length === 0 ? (
        <div className="py-12 text-center rounded-xl border border-dashed border-slate-300 dark:border-zinc-800 text-xs text-slate-500 dark:text-zinc-400">
          No jobs match the current filters.
        </div>
      ) : (
        <div className="overflow-x-auto border border-slate-200 dark:border-zinc-800 rounded-xl">
          <table className="w-full text-left border-collapse text-xs">
            <thead>
              <tr className="border-b border-slate-200 dark:border-zinc-800 bg-slate-100 dark:bg-zinc-900 font-bold text-slate-700 dark:text-zinc-300">
                <th className="p-3">Job Title</th>
                <th className="p-3">Company</th>
                <th className="p-3">Status</th>
                <th className="p-3">Location</th>
                <th className="p-3">Candidates</th>
                <th className="p-3">Rounds</th>
                <th className="p-3">Created</th>
                <th className="p-3 text-right">Actions</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-zinc-800 font-medium">
              {sessions.map((s) => (
                <tr key={s.id} className="hover:bg-slate-50 dark:hover:bg-zinc-900/50">
                  <td className="p-3">
                    <div className="font-bold text-slate-900 dark:text-white">{s.title || s.job_title || s.name}</div>
                    <div className="text-[11px] text-slate-500 dark:text-zinc-400">{s.name}</div>
                  </td>
                  <td className="p-3 text-slate-600 dark:text-zinc-400">{s.company_name}</td>
                  <td className="p-3">
                    <span className={`px-2 py-0.5 rounded-full font-bold text-[10px] uppercase border ${STATUS_BADGE[s.status] || STATUS_BADGE.closed}`}>
                      {s.status}
                    </span>
                  </td>
                  <td className="p-3 text-slate-600 dark:text-zinc-400">{s.work_location || '—'}</td>
                  <td className="p-3 font-bold text-slate-900 dark:text-zinc-200">{s.candidate_count}</td>
                  <td className="p-3 text-slate-600 dark:text-zinc-400">{s.rounds_table_count ?? s.rounds_count ?? 0}</td>
                  <td className="p-3 text-slate-500 dark:text-zinc-500">
                    {s.created_at ? new Date(s.created_at).toLocaleDateString() : 'N/A'}
                  </td>
                  <td className="p-3 text-right">
                    <div className="flex flex-wrap justify-end gap-1.5">
                      <button
                        type="button"
                        onClick={() => openRoundsModal(s)}
                        className="px-2 py-1 rounded-lg border border-slate-200 dark:border-zinc-700 hover:bg-slate-100 dark:hover:bg-zinc-800 inline-flex items-center gap-1 font-semibold"
                        title="Configure assessment rounds"
                      >
                        <Layers className="w-3 h-3" /> Rounds
                      </button>
                      {canWrite && (
                        <>
                          <button
                            type="button"
                            onClick={() => openEditModal(s.id)}
                            className="px-2 py-1 rounded-lg border border-slate-200 dark:border-zinc-700 hover:bg-slate-100 dark:hover:bg-zinc-800 inline-flex items-center gap-1 font-semibold"
                          >
                            <Edit3 className="w-3 h-3" /> Edit
                          </button>
                          {s.status !== 'active' && (
                            <button
                              type="button"
                              onClick={() => handleStatusChange(s, 'active')}
                              className="px-2 py-1 rounded-lg bg-emerald-600/10 text-emerald-700 dark:text-emerald-300 border border-emerald-500/20 inline-flex items-center gap-1 font-semibold"
                              title="Publish / Reopen job"
                            >
                              <Play className="w-3 h-3" /> {s.status === 'draft' ? 'Publish' : 'Reopen'}
                            </button>
                          )}
                          {s.status === 'active' && (
                            <>
                              <button
                                type="button"
                                onClick={() => handleStatusChange(s, 'draft')}
                                className="px-2 py-1 rounded-lg bg-amber-500/10 text-amber-700 dark:text-amber-300 border border-amber-500/20 inline-flex items-center gap-1 font-semibold"
                                title="Unpublish to draft"
                              >
                                <PauseCircle className="w-3 h-3" /> Draft
                              </button>
                              <button
                                type="button"
                                onClick={() => handleStatusChange(s, 'closed')}
                                className="px-2 py-1 rounded-lg bg-slate-500/10 text-slate-700 dark:text-zinc-300 border border-slate-400/30 inline-flex items-center gap-1 font-semibold"
                                title="Close applications"
                              >
                                <Lock className="w-3 h-3" /> Close
                              </button>
                            </>
                          )}
                          {s.status !== 'archived' && (
                            <button
                              type="button"
                              onClick={() => handleArchive(s)}
                              className="px-2 py-1 rounded-lg bg-red-500/10 text-red-600 dark:text-red-400 border border-red-500/20 inline-flex items-center gap-1 font-semibold"
                              title="Soft-archive job"
                            >
                              <Archive className="w-3 h-3" /> Archive
                            </button>
                          )}
                        </>
                      )}
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}

      {/* Create / Edit Job Modal */}
      {showJobModal && (
        <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4">
          <div className="w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-2xl bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 shadow-2xl p-6 space-y-4 text-xs">
            <div className="flex items-center justify-between border-b border-slate-200 dark:border-zinc-800 pb-3">
              <h4 className="text-sm font-bold text-slate-900 dark:text-white">
                {editingSessionId ? 'Edit Job / Session' : 'Create New Job / Session'}
              </h4>
              <button type="button" onClick={() => setShowJobModal(false)} className="p-1 text-slate-400 hover:text-slate-900 dark:hover:text-white">
                <X className="w-4 h-4" />
              </button>
            </div>

            {jobModalError && (
              <div role="alert" className="rounded-lg border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 p-3 text-red-700 dark:text-red-300">
                {jobModalError}
              </div>
            )}

            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              {!editingSessionId && (
                <label className="sm:col-span-2 block space-y-1">
                  <span className="font-semibold text-slate-600 dark:text-zinc-300">Company *</span>
                  <select
                    value={jobForm.company_id}
                    onChange={(e) => setJobForm({ ...jobForm, company_id: e.target.value })}
                    className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                  >
                    <option value="">Select company...</option>
                    {companyOptions.map((c) => (
                      <option key={c.id} value={c.id}>{c.name} ({c.email})</option>
                    ))}
                  </select>
                </label>
              )}

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Session Name *</span>
                <input
                  value={jobForm.name}
                  onChange={(e) => setJobForm({ ...jobForm, name: e.target.value })}
                  placeholder="e.g. Summer 2026 Intern Batch"
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Job Title *</span>
                <input
                  value={jobForm.job_title}
                  onChange={(e) => setJobForm({ ...jobForm, job_title: e.target.value })}
                  placeholder="e.g. Full Stack Developer Intern"
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="sm:col-span-2 block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Job Description *</span>
                <textarea
                  rows={4}
                  value={jobForm.job_description}
                  onChange={(e) => setJobForm({ ...jobForm, job_description: e.target.value })}
                  placeholder="Role responsibilities, requirements, and qualifications..."
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Location</span>
                <input
                  value={jobForm.work_location}
                  onChange={(e) => setJobForm({ ...jobForm, work_location: e.target.value })}
                  placeholder="e.g. Remote / Bengaluru"
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Stipend / Compensation Display</span>
                <input
                  value={jobForm.stipend_display}
                  onChange={(e) => setJobForm({ ...jobForm, stipend_display: e.target.value })}
                  placeholder="e.g. ₹10,000/month"
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Employment Type</span>
                <select
                  value={jobForm.employment_type}
                  onChange={(e) => setJobForm({ ...jobForm, employment_type: e.target.value })}
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                >
                  <option value="Full-time">Full-time</option>
                  <option value="Internship">Internship</option>
                  <option value="Part-time">Part-time</option>
                  <option value="Contract">Contract</option>
                </select>
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Workplace Type</span>
                <select
                  value={jobForm.workplace_type}
                  onChange={(e) => setJobForm({ ...jobForm, workplace_type: e.target.value })}
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                >
                  <option value="Remote">Remote</option>
                  <option value="Hybrid">Hybrid</option>
                  <option value="On-site">On-site</option>
                </select>
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Min Salary</span>
                <input
                  type="number"
                  min="0"
                  value={jobForm.min_salary}
                  onChange={(e) => setJobForm({ ...jobForm, min_salary: e.target.value })}
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Max Salary</span>
                <input
                  type="number"
                  min="0"
                  value={jobForm.max_salary}
                  onChange={(e) => setJobForm({ ...jobForm, max_salary: e.target.value })}
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Currency</span>
                <input
                  value={jobForm.salary_currency}
                  onChange={(e) => setJobForm({ ...jobForm, salary_currency: e.target.value })}
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Min Experience (Years)</span>
                <input
                  type="number"
                  min="0"
                  step="0.5"
                  value={jobForm.min_experience}
                  onChange={(e) => setJobForm({ ...jobForm, min_experience: e.target.value })}
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="sm:col-span-2 block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Required Skills (comma-separated)</span>
                <input
                  value={jobForm.required_skills_text}
                  onChange={(e) => setJobForm({ ...jobForm, required_skills_text: e.target.value })}
                  placeholder="React, Django, PostgreSQL"
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="sm:col-span-2 block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Preferred Locations (comma-separated)</span>
                <input
                  value={jobForm.preferred_locations_text}
                  onChange={(e) => setJobForm({ ...jobForm, preferred_locations_text: e.target.value })}
                  placeholder="Remote, Bengaluru, Mumbai"
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="block space-y-1">
                <span className="font-semibold text-slate-600 dark:text-zinc-300">Proctoring Retention (days)</span>
                <input
                  type="number"
                  min="1"
                  max="365"
                  value={jobForm.default_retention_days}
                  onChange={(e) => setJobForm({ ...jobForm, default_retention_days: e.target.value })}
                  className="w-full rounded-xl border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-3 py-2"
                />
              </label>

              <label className="flex items-end pb-2 gap-2 cursor-pointer">
                <input
                  type="checkbox"
                  checked={jobForm.is_internal_recruitment}
                  onChange={(e) => setJobForm({ ...jobForm, is_internal_recruitment: e.target.checked })}
                  className="h-4 w-4 rounded"
                />
                <span className="text-slate-700 dark:text-zinc-300 font-medium">Internal recruitment role</span>
              </label>
            </div>

            <div className="flex flex-wrap justify-end gap-2 pt-3 border-t border-slate-200 dark:border-zinc-800">
              <button
                type="button"
                onClick={() => setShowJobModal(false)}
                className="px-3.5 py-2 rounded-xl border border-slate-200 dark:border-zinc-700 font-semibold"
              >
                Cancel
              </button>
              <button
                type="button"
                disabled={jobSaving}
                onClick={() => handleSaveJob('draft')}
                className="px-3.5 py-2 rounded-xl bg-amber-600 hover:bg-amber-500 text-white font-bold disabled:opacity-40"
              >
                {jobSaving ? 'Saving...' : 'Save as Draft'}
              </button>
              <button
                type="button"
                disabled={jobSaving}
                onClick={() => handleSaveJob('active')}
                className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-bold disabled:opacity-40"
              >
                {jobSaving ? 'Saving...' : editingSessionId ? 'Save & Publish' : 'Create & Publish'}
              </button>
            </div>
          </div>
        </div>
      )}

      {/* Configure Assessment Rounds Modal */}
      {roundsModalSession && (
        <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4">
          <form onSubmit={handleSaveRounds} className="w-full max-w-2xl max-h-[90vh] overflow-y-auto rounded-2xl bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 shadow-2xl p-6 space-y-4 text-xs">
            <div className="flex items-center justify-between border-b border-slate-200 dark:border-zinc-800 pb-3">
              <div>
                <h4 className="text-sm font-bold text-slate-900 dark:text-white">
                  Assessment Rounds — {roundsModalSession.title || roundsModalSession.job_title}
                </h4>
                <p className="text-[11px] text-slate-500">
                  Existing invitations and submissions cannot be destructively replaced (server returns 409).
                </p>
              </div>
              <button type="button" onClick={() => setRoundsModalSession(null)} className="p-1 text-slate-400 hover:text-slate-900 dark:hover:text-white">
                <X className="w-4 h-4" />
              </button>
            </div>

            {roundsError && (
              <div role="alert" className="rounded-lg border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 p-3 text-red-700 dark:text-red-300 flex items-start gap-2">
                <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                <span>{roundsError}</span>
              </div>
            )}
            {roundsSuccess && (
              <div className="rounded-lg border border-emerald-200 dark:border-emerald-900 bg-emerald-50 dark:bg-emerald-950/30 p-3 text-emerald-700 dark:text-emerald-300">
                {roundsSuccess}
              </div>
            )}

            {roundsLoading ? (
              <p className="py-8 text-center text-slate-500">Loading rounds...</p>
            ) : (
              <div className="space-y-3">
                {roundsDraft.map((r, idx) => (
                  <div key={idx} className="rounded-xl border border-slate-200 dark:border-zinc-800 p-3.5 space-y-2.5 bg-slate-50/50 dark:bg-zinc-900/40">
                    <div className="flex items-center justify-between">
                      <span className="font-bold text-slate-800 dark:text-zinc-200">Round {idx + 1}</span>
                      {canWrite && roundsDraft.length > 1 && (
                        <button
                          type="button"
                          onClick={() => setRoundsDraft(roundsDraft.filter((_, i) => i !== idx))}
                          className="text-red-500 hover:underline inline-flex items-center gap-1"
                        >
                          <Trash2 className="w-3 h-3" /> Remove
                        </button>
                      )}
                    </div>
                    <div className="grid grid-cols-1 sm:grid-cols-3 gap-2.5">
                      <input
                        value={r.name}
                        disabled={!canWrite}
                        onChange={(e) => {
                          const next = [...roundsDraft];
                          next[idx] = { ...r, name: e.target.value };
                          setRoundsDraft(next);
                        }}
                        placeholder="Round name"
                        className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5"
                      />
                      <select
                        value={r.round_type}
                        disabled={!canWrite}
                        onChange={(e) => {
                          const next = [...roundsDraft];
                          next[idx] = { ...r, round_type: e.target.value };
                          setRoundsDraft(next);
                        }}
                        className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5"
                      >
                        <option value="mcq">Aptitude / MCQ</option>
                        <option value="coding">Coding</option>
                        <option value="interview">AI Interview</option>
                        <option value="human_interview">Human Interview</option>
                      </select>
                      <input
                        type="number"
                        min="1"
                        disabled={!canWrite}
                        value={r.time_limit_minutes}
                        onChange={(e) => {
                          const next = [...roundsDraft];
                          next[idx] = { ...r, time_limit_minutes: e.target.value };
                          setRoundsDraft(next);
                        }}
                        placeholder="Minutes"
                        className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5"
                      />
                      <input
                        type="number"
                        min="0"
                        max="100"
                        disabled={!canWrite}
                        value={r.passing_score}
                        onChange={(e) => {
                          const next = [...roundsDraft];
                          next[idx] = { ...r, passing_score: e.target.value };
                          setRoundsDraft(next);
                        }}
                        placeholder="Advisory target %"
                        className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5"
                      />
                      {r.round_type === 'mcq' && (
                        <input
                          type="number"
                          min="1"
                          disabled={!canWrite}
                          value={r.mcq_question_count}
                          onChange={(e) => {
                            const next = [...roundsDraft];
                            next[idx] = { ...r, mcq_question_count: e.target.value };
                            setRoundsDraft(next);
                          }}
                          placeholder="Question count"
                          className="rounded-lg border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-900 px-2.5 py-1.5"
                        />
                      )}
                    </div>
                  </div>
                ))}
                {canWrite && (
                  <button
                    type="button"
                    onClick={() => setRoundsDraft([...roundsDraft, makeDefaultRound(roundsDraft.length + 1)])}
                    className="w-full py-2 rounded-xl border border-dashed border-slate-300 dark:border-zinc-700 text-slate-600 dark:text-zinc-300 font-semibold hover:bg-slate-50 dark:hover:bg-zinc-800/50"
                  >
                    + Add Round
                  </button>
                )}
              </div>
            )}

            <div className="flex justify-end gap-2 pt-3 border-t border-slate-200 dark:border-zinc-800">
              <button
                type="button"
                onClick={() => setRoundsModalSession(null)}
                className="px-3.5 py-2 rounded-xl border border-slate-200 dark:border-zinc-700 font-semibold"
              >
                Close
              </button>
              {canWrite && (
                <button
                  type="submit"
                  disabled={roundsSaving || roundsLoading}
                  className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white font-bold disabled:opacity-40"
                >
                  {roundsSaving ? 'Saving...' : 'Save Rounds'}
                </button>
              )}
            </div>
          </form>
        </div>
      )}
    </div>
  );
}
