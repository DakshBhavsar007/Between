import React, { useEffect, useMemo, useState } from 'react';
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
} from 'lucide-react';
import { adminRecruitmentAPI } from '../../lib/api';

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]+$/;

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

export default function AdminMailStudioTab({ adminToken, prefillCandidate = null }) {
  const [subTab, setSubTab] = useState('compose'); // compose | templates | history
  const [templates, setTemplates] = useState([]);
  const [selectedSlug, setSelectedSlug] = useState('aptitude');
  const [storageInfo, setStorageInfo] = useState(null);
  const [loading, setLoading] = useState(true);

  // Compose state
  const [subject, setSubject] = useState('');
  const [bodyHtml, setBodyHtml] = useState('');
  const [bodyText, setBodyText] = useState('');
  const [variables, setVariables] = useState({
    role_title: 'Full Stack Developer Intern',
    company_name: 'Between',
    location: 'Remote',
    stipend: '₹10,000/month',
    duration_minutes: '30',
    question_count: '30',
    passing_score: '50',
    deadline: 'Within 72 hours of receiving this email',
    action_label: 'Start Aptitude Test',
    action_url: '',
    meeting_url: '',
    interview_datetime: '',
    joining_date: '',
    custom_message: '',
    contact_email: 'support@between.indevs.in',
  });
  const [recipientsText, setRecipientsText] = useState('');
  const [testEmail, setTestEmail] = useState('');
  const [previewData, setPreviewData] = useState(null);
  const [previewing, setPreviewing] = useState(false);
  const [sendingTest, setSendingTest] = useState(false);
  const [sendingBulk, setSendingBulk] = useState(false);
  const [savingTpl, setSavingTpl] = useState(false);
  const [lastReport, setLastReport] = useState(null);

  // History state
  const [historyItems, setHistoryItems] = useState([]);
  const [historySearch, setHistorySearch] = useState('');
  const [historyStatus, setHistoryStatus] = useState('');
  const [loadingHistory, setLoadingHistory] = useState(false);

  const selectedTemplate = useMemo(
    () => templates.find((t) => t.slug === selectedSlug) || templates[0] || null,
    [templates, selectedSlug]
  );

  const parsedRecipients = useMemo(
    () => parseRecipientsClient(recipientsText),
    [recipientsText]
  );

  const applyTemplateToEditor = (tpl) => {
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
      location: defs.location ?? prev.location,
      stipend: defs.stipend ?? prev.stipend,
      duration_minutes: defs.duration_minutes ?? prev.duration_minutes,
      question_count: defs.question_count ?? prev.question_count,
      passing_score: defs.passing_score ?? prev.passing_score,
      deadline: defs.deadline ?? prev.deadline,
      action_label: defs.action_label ?? '',
      meeting_url: defs.meeting_url ?? '',
      interview_datetime: defs.interview_datetime ?? '',
      joining_date: defs.joining_date ?? '',
      custom_message: defs.custom_message ?? '',
      contact_email: defs.contact_email ?? 'support@between.indevs.in',
    }));
    setPreviewData(null);
    setLastReport(null);
  };

  const loadInitial = async () => {
    setLoading(true);
    try {
      const [tplRes, statusRes] = await Promise.all([
        adminRecruitmentAPI.getTemplates(adminToken),
        adminRecruitmentAPI.getStorageStatus(adminToken).catch(() => null),
      ]);
      const list = tplRes?.templates || [];
      setTemplates(list);
      if (list.length > 0) {
        const preferred = list.find((t) => t.slug === 'aptitude') || list[0];
        applyTemplateToEditor(preferred);
      }
      if (statusRes) setStorageInfo(statusRes);
    } catch (err) {
      toast.error(err.message || 'Failed to load recruitment templates');
    } finally {
      setLoading(false);
    }
  };

  const loadHistory = async () => {
    setLoadingHistory(true);
    try {
      const params = {};
      if (historySearch.trim()) params.q = historySearch.trim();
      if (historyStatus) params.status = historyStatus;
      const res = await adminRecruitmentAPI.getHistory(params, adminToken);
      setHistoryItems(res?.items || []);
    } catch (err) {
      toast.error(err.message || 'Failed to load email history');
    } finally {
      setLoadingHistory(false);
    }
  };

  useEffect(() => {
    loadInitial();
  }, []);

  useEffect(() => {
    if (!prefillCandidate || templates.length === 0) return;
    const targetSlug = prefillCandidate.recommended_email_template || 'custom';
    const matched = templates.find((t) => t.slug === targetSlug) || templates.find((t) => t.slug === 'custom') || templates[0];
    if (matched) applyTemplateToEditor(matched);
    const displayRecipient = prefillCandidate.name
      ? `${prefillCandidate.name} <${prefillCandidate.normalized_email || prefillCandidate.email}>`
      : (prefillCandidate.normalized_email || prefillCandidate.email || '');
    setRecipientsText(displayRecipient);
    setVariables((prev) => ({
      ...prev,
      role_title: prefillCandidate.job_title || prev.role_title,
      company_name: prefillCandidate.company_name || prev.company_name,
      location: prefillCandidate.session_work_location || prefillCandidate.location || prev.location,
      stipend: prefillCandidate.session_stipend_display || prev.stipend,
    }));
    setSubTab('compose');
  }, [prefillCandidate, templates.length]);

  useEffect(() => {
    if (subTab === 'history') loadHistory();
  }, [subTab, historyStatus]);

  const handlePreview = async () => {
    setPreviewing(true);
    try {
      const res = await adminRecruitmentAPI.previewMail(
        {
          template_slug: selectedSlug,
          subject_template: subject,
          body_html_template: bodyHtml,
          body_text_template: bodyText,
          variables,
          cta_label: variables.action_label,
          cta_url: variables.action_url || variables.meeting_url || '',
        },
        adminToken
      );
      setPreviewData(res);
    } catch (err) {
      toast.error(err.message || 'Preview failed');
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
          variables,
          cta_label: variables.action_label,
          cta_url: variables.action_url || variables.meeting_url || '',
          test_email: testEmail.trim(),
        },
        adminToken
      );
      toast.success(`Test email dispatched via ${res.provider}`);
      setLastReport({ ...res, isTest: true });
    } catch (err) {
      toast.error(err.message || 'Test email failed');
    } finally {
      setSendingTest(false);
    }
  };

  const handleSendBulk = async () => {
    if (parsedRecipients.valid.length === 0) {
      toast.error('Add at least one valid recipient email.');
      return;
    }
    setSendingBulk(true);
    setLastReport(null);
    try {
      const res = await adminRecruitmentAPI.sendMail(
        {
          template_slug: selectedSlug,
          template_type: selectedTemplate?.template_type || 'custom',
          subject_template: subject,
          body_html_template: bodyHtml,
          body_text_template: bodyText,
          variables,
          cta_label: variables.action_label,
          cta_url: variables.action_url || variables.meeting_url || '',
          recipients: parsedRecipients.valid,
        },
        adminToken
      );
      setLastReport(res);
      if (res.partial_failure) {
        toast.error(`Sent ${res.sent_count}, failed ${res.failed_count}. Review summary below.`);
      } else {
        toast.success(`Sent ${res.sent_count} email(s) successfully!`);
      }
    } catch (err) {
      if (err.data) setLastReport(err.data);
      toast.error(err.message || 'Bulk email send failed');
    } finally {
      setSendingBulk(false);
    }
  };

  const handleSaveTemplate = async () => {
    if (!selectedSlug) return;
    setSavingTpl(true);
    try {
      const updated = await adminRecruitmentAPI.updateTemplate(
        selectedSlug,
        {
          subject_template: subject,
          body_html_template: bodyHtml,
          body_text_template: bodyText,
          default_values: variables,
        },
        adminToken
      );
      setTemplates((prev) => prev.map((t) => (t.slug === updated.slug ? updated : t)));
      toast.success(`Saved template "${updated.name}"`);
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

  if (loading) {
    return (
      <div className="flex flex-col items-center justify-center py-16 gap-3">
        <div className="w-7 h-7 rounded-full border-2 border-t-blue-500 border-r-transparent border-b-transparent border-l-transparent animate-spin" />
        <p className="text-xs text-slate-500 dark:text-zinc-400">Loading Recruitment Mail Studio...</p>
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
            Editable templates for all recruitment rounds &bull; Default provider:{' '}
            <strong className="font-mono">{storageInfo?.email_provider || 'brevo'}</strong>{' '}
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

      {subTab === 'history' ? (
        <div className="space-y-4">
          <div className="flex flex-col sm:flex-row gap-3">
            <div className="relative flex-1 max-w-sm">
              <Search className="w-4 h-4 absolute left-3 top-2.5 text-slate-400" />
              <input
                type="text"
                value={historySearch}
                onChange={(e) => setHistorySearch(e.target.value)}
                onKeyDown={(e) => e.key === 'Enter' && loadHistory()}
                placeholder="Search email, name, subject..."
                className="w-full pl-9 pr-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-slate-900 dark:text-zinc-100"
              />
            </div>
            <select
              value={historyStatus}
              onChange={(e) => setHistoryStatus(e.target.value)}
              className="px-3 py-2 text-xs rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-slate-900 dark:text-zinc-100"
            >
              <option value="">All Statuses</option>
              <option value="sent">Sent</option>
              <option value="test">Test</option>
              <option value="failed">Failed</option>
            </select>
            <button
              type="button"
              onClick={loadHistory}
              className="px-4 py-2 text-xs font-bold rounded-xl bg-slate-900 dark:bg-zinc-100 text-white dark:text-zinc-950"
            >
              Filter
            </button>
          </div>

          <div className="overflow-x-auto border border-slate-200 dark:border-zinc-800 rounded-xl">
            <table className="w-full text-left text-xs border-collapse">
              <thead>
                <tr className="bg-slate-100 dark:bg-zinc-900 border-b border-slate-200 dark:border-zinc-800 text-slate-700 dark:text-zinc-300 font-bold">
                  <th className="p-3">Recipient</th>
                  <th className="p-3">Template</th>
                  <th className="p-3">Subject</th>
                  <th className="p-3">Status</th>
                  <th className="p-3">Provider</th>
                  <th className="p-3">Sent At</th>
                </tr>
              </thead>
              <tbody>
                {loadingHistory ? (
                  <tr>
                    <td colSpan={6} className="p-6 text-center text-slate-500">Loading history...</td>
                  </tr>
                ) : historyItems.length === 0 ? (
                  <tr>
                    <td colSpan={6} className="p-6 text-center text-slate-500">No recruitment emails sent yet.</td>
                  </tr>
                ) : (
                  historyItems.map((item) => (
                    <tr key={item.id} className="border-b border-slate-200/70 dark:border-zinc-800/70">
                      <td className="p-3">
                        <div className="font-semibold text-slate-900 dark:text-zinc-100">{item.recipient_name}</div>
                        <div className="text-[11px] font-mono text-slate-500">{item.recipient_email}</div>
                      </td>
                      <td className="p-3 font-mono text-[11px]">{item.template_slug || item.template_type}</td>
                      <td className="p-3 max-w-xs truncate">{item.subject}</td>
                      <td className="p-3">
                        <span
                          className={`inline-flex px-2 py-0.5 rounded-full text-[10px] font-bold uppercase ${
                            item.status === 'sent'
                              ? 'bg-emerald-500/10 text-emerald-600 border border-emerald-500/20'
                              : item.status === 'test'
                              ? 'bg-blue-500/10 text-blue-600 border border-blue-500/20'
                              : 'bg-red-500/10 text-red-500 border border-red-500/20'
                          }`}
                        >
                          {item.status}
                        </span>
                        {item.error_summary && (
                          <div className="text-[10px] text-red-500 mt-0.5">{item.error_summary}</div>
                        )}
                      </td>
                      <td className="p-3 font-mono text-[11px]">{item.provider}</td>
                      <td className="p-3 text-[11px] text-slate-500">
                        {item.created_at ? new Date(item.created_at).toLocaleString() : '—'}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>
      ) : (
        <div className="grid grid-cols-1 xl:grid-cols-2 gap-6">
          {/* Left Editor Column */}
          <div className="space-y-4">
            <div className="grid grid-cols-1 sm:grid-cols-2 gap-3">
              <label className="text-xs space-y-1">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">Role Title</span>
                <input
                  type="text"
                  value={variables.role_title}
                  onChange={(e) => setVariables({ ...variables, role_title: e.target.value })}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs"
                />
              </label>
              <label className="text-xs space-y-1">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">Location</span>
                <input
                  type="text"
                  value={variables.location}
                  onChange={(e) => setVariables({ ...variables, location: e.target.value })}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs"
                />
              </label>
              <label className="text-xs space-y-1">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">Stipend / Compensation</span>
                <input
                  type="text"
                  value={variables.stipend}
                  onChange={(e) => setVariables({ ...variables, stipend: e.target.value })}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs"
                />
              </label>
              <label className="text-xs space-y-1">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">Duration (minutes)</span>
                <input
                  type="text"
                  value={variables.duration_minutes}
                  onChange={(e) => setVariables({ ...variables, duration_minutes: e.target.value })}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs"
                />
              </label>
              <label className="text-xs space-y-1 sm:col-span-2">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">Deadline</span>
                <input
                  type="text"
                  value={variables.deadline}
                  onChange={(e) => setVariables({ ...variables, deadline: e.target.value })}
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs"
                />
              </label>
              <label className="text-xs space-y-1 sm:col-span-2">
                <span className="font-semibold text-slate-700 dark:text-zinc-300">
                  {selectedSlug === 'human_interview' ? 'Meeting URL' : 'Assessment / Action URL (optional in Phase 1; auto-generated in Phase 3)'}
                </span>
                <input
                  type="url"
                  value={selectedSlug === 'human_interview' ? variables.meeting_url : variables.action_url}
                  onChange={(e) =>
                    setVariables({
                      ...variables,
                      [selectedSlug === 'human_interview' ? 'meeting_url' : 'action_url']: e.target.value,
                    })
                  }
                  placeholder="https://between.indevs.in/test/entry?token=..."
                  className="w-full px-3 py-2 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900 text-xs font-mono"
                />
              </label>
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
              <span className="font-semibold text-slate-700 dark:text-zinc-300">Custom Message Note (`{`{{custom_message}}`}`)</span>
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
                    Save Template
                  </button>
                  <button
                    type="button"
                    disabled={savingTpl}
                    onClick={handleResetTemplate}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border border-slate-300 dark:border-zinc-700 text-slate-700 dark:text-zinc-200 text-xs font-semibold hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-50"
                  >
                    <RotateCcw className="w-3.5 h-3.5" />
                    Reset to Default
                  </button>
                </div>
              </>
            )}

            {subTab === 'compose' && (
              <div className="space-y-3 pt-2 border-t border-slate-200 dark:border-zinc-800">
                <label className="block text-xs space-y-1">
                  <span className="font-semibold text-slate-700 dark:text-zinc-300">
                    Recipients (one per line or comma-separated — supports `Name &lt;email&gt;`)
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
                    onClick={handlePreview}
                    className="inline-flex items-center gap-1.5 px-4 py-2 rounded-xl border border-slate-300 dark:border-zinc-700 text-slate-800 dark:text-zinc-200 text-xs font-bold hover:bg-slate-100 dark:hover:bg-zinc-800 disabled:opacity-50"
                  >
                    <Eye className="w-3.5 h-3.5" />
                    {previewing ? 'Rendering...' : 'Preview HTML'}
                  </button>
                  <button
                    type="button"
                    disabled={sendingBulk || parsedRecipients.valid.length === 0}
                    onClick={handleSendBulk}
                    className="inline-flex items-center gap-1.5 px-5 py-2 rounded-xl bg-blue-600 hover:bg-blue-500 text-white text-xs font-bold shadow-sm disabled:opacity-50"
                  >
                    <Send className="w-3.5 h-3.5" />
                    {sendingBulk ? 'Dispatching...' : `Send to ${parsedRecipients.valid.length} Recipient(s)`}
                  </button>
                </div>
              </div>
            )}

            {lastReport && (
              <div className="p-3.5 rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900/70 text-xs space-y-1.5">
                <div className="font-bold flex items-center gap-1.5 text-slate-900 dark:text-white">
                  {lastReport.failed_count > 0 ? (
                    <AlertTriangle className="w-4 h-4 text-amber-500" />
                  ) : (
                    <CheckCircle2 className="w-4 h-4 text-emerald-500" />
                  )}
                  <span>
                    {lastReport.isTest ? 'Test Send Report' : 'Dispatch Report'} ({lastReport.provider})
                  </span>
                </div>
                <p className="text-slate-600 dark:text-zinc-300">
                  Sent: <strong>{lastReport.sent_count}</strong> &bull; Failed:{' '}
                  <strong>{lastReport.failed_count}</strong>
                  {!lastReport.isTest && (
                    <>
                      {' '}
                      &bull; Duplicates skipped:{' '}
                      <strong>{lastReport.skipped_duplicates?.length || 0}</strong> &bull; Invalid:{' '}
                      <strong>{lastReport.invalid_recipients?.length || 0}</strong>
                    </>
                  )}
                </p>
              </div>
            )}
          </div>

          {/* Right Live Preview Column (Sandboxed iframe for XSS safety) */}
          <div className="border border-slate-200 dark:border-zinc-800 rounded-2xl overflow-hidden bg-slate-50 dark:bg-zinc-950 flex flex-col min-h-[480px]">
            <div className="px-4 py-3 border-b border-slate-200 dark:border-zinc-800 flex items-center justify-between bg-white dark:bg-zinc-900">
              <div className="min-w-0">
                <p className="text-[11px] uppercase tracking-wider font-bold text-slate-500">HTML Email Preview</p>
                <p className="text-xs font-semibold text-slate-900 dark:text-zinc-100 truncate">
                  {previewData?.subject || subject || 'Click "Preview HTML" to render'}
                </p>
              </div>
              <button
                type="button"
                onClick={handlePreview}
                className="text-xs font-bold text-blue-600 dark:text-blue-400 hover:underline shrink-0"
              >
                Refresh
              </button>
            </div>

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
    </div>
  );
}
