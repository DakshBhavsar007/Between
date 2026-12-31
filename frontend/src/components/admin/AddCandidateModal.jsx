import React, { useState } from 'react';
import { toast } from 'react-hot-toast';
import { X, AlertTriangle, CheckCircle2, Info, Search } from 'lucide-react';
import { adminPipelineAPI } from '../../lib/api';

export default function AddCandidateModal({
  adminToken,
  sessions = [],
  coreStages = [],
  assignableRecruiters = [],
  defaultSessionId = '',
  onClose,
  onCreated,
}) {
  const [form, setForm] = useState({
    session_id: defaultSessionId || sessions[0]?.id || '',
    name: '',
    email: '',
    phone: '',
    location: '',
    pipeline_stage: coreStages[0]?.id || 'applied',
    source: 'admin_manual',
    assigned_recruiter_email: '',
    initial_note: '',
  });
  const [checking, setChecking] = useState(false);
  const [dupResult, setDupResult] = useState(null);
  const [submitting, setSubmitting] = useState(false);
  const [formError, setFormError] = useState('');

  const handleCheckDuplicates = async () => {
    if (!form.email.trim() && !form.phone.trim()) {
      toast.error('Enter an email or phone number to check duplicates.');
      return;
    }
    setChecking(true);
    setFormError('');
    try {
      const res = await adminPipelineAPI.checkDuplicates(
        {
          session_id: form.session_id || undefined,
          email: form.email.trim(),
          phone: form.phone.trim(),
        },
        adminToken
      );
      setDupResult(res);
    } catch (err) {
      toast.error(err.message || 'Duplicate check failed');
    } finally {
      setChecking(false);
    }
  };

  const handleSubmit = async (e) => {
    e.preventDefault();
    setFormError('');
    if (!form.session_id || !form.name.trim() || !form.email.trim()) {
      setFormError('Session, full name, and email are required.');
      return;
    }
    setSubmitting(true);
    try {
      const res = await adminPipelineAPI.createCandidate(
        {
          session_id: form.session_id,
          name: form.name.trim(),
          email: form.email.trim(),
          phone: form.phone.trim(),
          location: form.location.trim(),
          pipeline_stage: form.pipeline_stage,
          source: form.source,
          assigned_recruiter_email: form.assigned_recruiter_email.trim(),
          initial_note: form.initial_note.trim(),
        },
        adminToken
      );
      const phoneWarnCount = res?.warnings?.phone_soft_matches?.length || 0;
      const crossSessionWarnCount = res?.warnings?.cross_session_email_matches?.length || 0;
      const warnParts = [];
      if (phoneWarnCount > 0) {
        warnParts.push(`${phoneWarnCount} phone soft-match warning${phoneWarnCount > 1 ? 's' : ''}`);
      }
      if (crossSessionWarnCount > 0) {
        warnParts.push(`${crossSessionWarnCount} cross-session email match${crossSessionWarnCount > 1 ? 'es' : ''}`);
      }
      if (warnParts.length > 0) {
        toast(`Candidate added (${warnParts.join('; ')}).`, { icon: '⚠️', duration: 6000 });
      } else {
        toast.success('Candidate added to recruitment pipeline.');
      }
      onCreated?.(res.candidate, res.warnings);
    } catch (err) {
      setFormError(err.message || 'Failed to add candidate.');
      if (err.data?.duplicate_matches) {
        setDupResult({
          has_same_session_email_duplicate: true,
          exact_email_matches: err.data.duplicate_matches,
          cross_session_email_matches: [],
          phone_soft_matches: [],
        });
      }
    } finally {
      setSubmitting(false);
    }
  };

  return (
    <div className="fixed inset-0 z-50 bg-black/70 backdrop-blur-sm flex items-center justify-center p-4">
      <div className="w-full max-w-xl bg-white dark:bg-[#121217] border border-slate-200 dark:border-zinc-800 rounded-2xl shadow-2xl overflow-hidden">
        <div className="px-6 py-4 border-b border-slate-200 dark:border-zinc-800 flex items-center justify-between">
          <div>
            <h3 className="text-base font-bold text-slate-900 dark:text-white">Add Candidate</h3>
            <p className="text-xs text-slate-500 dark:text-zinc-400">
              Email is normalized automatically; same-session duplicates are blocked.
            </p>
          </div>
          <button
            type="button"
            onClick={onClose}
            aria-label="Close modal"
            className="p-1.5 rounded-lg text-slate-400 hover:text-slate-700 dark:hover:text-white"
          >
            <X className="w-5 h-5" />
          </button>
        </div>

        <form onSubmit={handleSubmit} className="p-6 space-y-4 max-h-[78vh] overflow-y-auto text-sm">
          {formError && (
            <div role="alert" className="rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/40 px-4 py-2.5 text-xs text-red-700 dark:text-red-300">
              {formError}
            </div>
          )}

          <div className="grid grid-cols-1 sm:grid-cols-2 gap-4">
            <label className="sm:col-span-2 block space-y-1">
              <span className="text-xs font-semibold text-slate-600 dark:text-zinc-300">Recruitment Session / Job *</span>
              <select
                required
                value={form.session_id}
                onChange={(e) => { setForm({ ...form, session_id: e.target.value }); setDupResult(null); }}
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-slate-900 dark:text-zinc-100"
              >
                <option value="">Select session...</option>
                {sessions.map((s) => (
                  <option key={s.id} value={s.id}>
                    {s.job_title} — {s.name} ({s.company_name})
                  </option>
                ))}
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-600 dark:text-zinc-300">Full Name *</span>
              <input
                type="text"
                required
                value={form.name}
                onChange={(e) => setForm({ ...form, name: e.target.value })}
                placeholder="e.g. Priya Sharma"
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-slate-900 dark:text-zinc-100"
              />
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-600 dark:text-zinc-300">Email *</span>
              <input
                type="email"
                required
                value={form.email}
                onChange={(e) => { setForm({ ...form, email: e.target.value }); setDupResult(null); }}
                placeholder="candidate@example.com"
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-slate-900 dark:text-zinc-100"
              />
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-600 dark:text-zinc-300">Phone</span>
              <input
                type="text"
                value={form.phone}
                onChange={(e) => { setForm({ ...form, phone: e.target.value }); setDupResult(null); }}
                placeholder="+91 98765 43210"
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-slate-900 dark:text-zinc-100"
              />
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-600 dark:text-zinc-300">Location</span>
              <input
                type="text"
                value={form.location}
                onChange={(e) => setForm({ ...form, location: e.target.value })}
                placeholder="Remote / Bengaluru"
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-slate-900 dark:text-zinc-100"
              />
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-600 dark:text-zinc-300">Initial Stage</span>
              <select
                value={form.pipeline_stage}
                onChange={(e) => setForm({ ...form, pipeline_stage: e.target.value })}
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-slate-900 dark:text-zinc-100"
              >
                {coreStages.map((st) => (
                  <option key={st.id} value={st.id}>{st.label}</option>
                ))}
              </select>
            </label>

            <label className="block space-y-1">
              <span className="text-xs font-semibold text-slate-600 dark:text-zinc-300">Assigned Recruiter</span>
              <select
                value={form.assigned_recruiter_email}
                onChange={(e) => setForm({ ...form, assigned_recruiter_email: e.target.value })}
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-slate-900 dark:text-zinc-100"
              >
                <option value="">Unassigned</option>
                {assignableRecruiters.map((r) => (
                  <option key={r.email} value={r.email}>
                    {r.full_name} ({r.email})
                  </option>
                ))}
              </select>
            </label>

            <label className="sm:col-span-2 block space-y-1">
              <span className="text-xs font-semibold text-slate-600 dark:text-zinc-300">Initial Internal Note (optional)</span>
              <textarea
                rows={2}
                value={form.initial_note}
                onChange={(e) => setForm({ ...form, initial_note: e.target.value })}
                placeholder="Context for hiring team (never shown to candidates)"
                className="w-full rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 px-3 py-2 text-xs text-slate-900 dark:text-zinc-100"
              />
            </label>
          </div>

          <div className="flex items-center justify-between gap-2 pt-1">
            <button
              type="button"
              onClick={handleCheckDuplicates}
              disabled={checking}
              className="px-3 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700 text-xs font-semibold text-slate-700 dark:text-zinc-200 hover:bg-slate-50 dark:hover:bg-zinc-800 flex items-center gap-1.5"
            >
              <Search className="w-3.5 h-3.5" />
              {checking ? 'Checking...' : 'Check Duplicates'}
            </button>
          </div>

          {dupResult && (
            <div className="space-y-2 text-xs">
              {dupResult.has_same_session_email_duplicate ? (
                <div className="rounded-xl border border-red-200 dark:border-red-900/60 bg-red-50 dark:bg-red-950/30 p-3 text-red-700 dark:text-red-300 flex gap-2">
                  <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                  <div>
                    <p className="font-bold">Duplicate email detected in this session (blocked)</p>
                    {dupResult.exact_email_matches.map((m) => (
                      <p key={m.id}>{m.name} ({m.normalized_email}) — {m.pipeline_stage_label}</p>
                    ))}
                  </div>
                </div>
              ) : (
                <div className="rounded-xl border border-emerald-200 dark:border-emerald-900/60 bg-emerald-50 dark:bg-emerald-950/30 p-3 text-emerald-700 dark:text-emerald-300 flex items-center gap-2">
                  <CheckCircle2 className="w-4 h-4 shrink-0" />
                  <span>No duplicate email found in this session.</span>
                </div>
              )}

              {dupResult.phone_soft_matches?.length > 0 && (
                <div className="rounded-xl border border-amber-200 dark:border-amber-900/60 bg-amber-50 dark:bg-amber-950/30 p-3 text-amber-800 dark:text-amber-300 flex gap-2">
                  <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                  <div>
                    <p className="font-bold">Phone soft-match warning (manual review only — never auto-merged)</p>
                    {dupResult.phone_soft_matches.map((m) => (
                      <p key={m.id}>{m.name} · {m.email} · {m.phone}</p>
                    ))}
                  </div>
                </div>
              )}

              {dupResult.cross_session_email_matches?.length > 0 && (
                <div className="rounded-xl border border-blue-200 dark:border-blue-900/60 bg-blue-50 dark:bg-blue-950/30 p-3 text-blue-800 dark:text-blue-300 flex gap-2">
                  <Info className="w-4 h-4 shrink-0 mt-0.5" />
                  <div>
                    <p className="font-bold">Also found in other recruitment session(s)</p>
                    {dupResult.cross_session_email_matches.map((m) => (
                      <p key={m.id}>{m.job_title} ({m.session_name}) — {m.pipeline_stage_label}</p>
                    ))}
                  </div>
                </div>
              )}
            </div>
          )}

          <div className="flex justify-end gap-2 pt-3 border-t border-slate-200 dark:border-zinc-800">
            <button
              type="button"
              onClick={onClose}
              className="px-4 py-2 rounded-xl border border-slate-200 dark:border-zinc-700 text-xs font-semibold text-slate-600 dark:text-zinc-300"
            >
              Cancel
            </button>
            <button
              type="submit"
              disabled={submitting || Boolean(dupResult?.has_same_session_email_duplicate)}
              className="px-4 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold shadow disabled:opacity-40"
            >
              {submitting ? 'Adding...' : 'Add Candidate'}
            </button>
          </div>
        </form>
      </div>
    </div>
  );
}
