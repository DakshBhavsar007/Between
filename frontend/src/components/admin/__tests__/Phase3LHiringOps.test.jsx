import React from 'react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import AdminJobsTab from '../AdminJobsTab';
import CandidateDetailDrawer from '../CandidateDetailDrawer';

vi.mock('react-hot-toast', () => ({
  toast: Object.assign(vi.fn(), {
    success: vi.fn(),
    error: vi.fn(),
  }),
}));

vi.mock('../../../lib/api', () => ({
  API_HOST: 'http://127.0.0.1:8000',
  adminSessionsAPI: {
    list: vi.fn(),
    get: vi.fn(),
    create: vi.fn(),
    update: vi.fn(),
    remove: vi.fn(),
    getRounds: vi.fn(),
    saveRounds: vi.fn(),
  },
  adminPipelineAPI: {
    getMeta: vi.fn(),
    getCandidate: vi.fn(),
    transitionStage: vi.fn(),
    recordDecision: vi.fn(),
    assignRecruiter: vi.fn(),
    addNote: vi.fn(),
    updateCandidate: vi.fn(),
  },
  adminInvitationsAPI: {
    issue: vi.fn(),
    resend: vi.fn(),
    revoke: vi.fn(),
  },
  adminInterviewsAPI: {
    list: vi.fn(),
    schedule: vi.fn(),
    update: vi.fn(),
    reschedule: vi.fn(),
    cancel: vi.fn(),
    addFeedback: vi.fn(),
  },
  adminProctoringAPI: {
    listSessions: vi.fn(),
  },
}));

import {
  adminSessionsAPI,
  adminPipelineAPI,
  adminInvitationsAPI,
  adminInterviewsAPI,
  adminProctoringAPI,
} from '../../../lib/api';

const BASE_CANDIDATE = {
  id: 'cand-1',
  session_id: 'sess-1',
  session_name: 'Intern Batch',
  job_title: 'Full Stack Developer Intern',
  name: 'Aarav Sharma',
  email: 'aarav@example.com',
  normalized_email: 'aarav@example.com',
  phone: '9999999999',
  location: 'Remote',
  source: 'seeker_apply',
  is_registered_seeker: true,
  applied_at: '2026-12-30T10:00:00Z',
  pipeline_stage: 'aptitude',
  pipeline_stage_label: 'Aptitude',
  legacy_status: 'shortlisted',
  version: 2,
  match_score: 88,
  recommendation: 'strong_fit',
  match_details: {
    skill_score: 90,
    experience_score: 82,
    location_score: 100,
    matched_skills: ['React'],
    missing_skills: ['Docker'],
  },
  normalized_skills: ['React', 'Python'],
  resume_reference: {
    filename: 'aarav_resume.pdf',
    url: '/api/v1/documents/candidate_resume/cand-1?exp=9999999999&sig=abc',
    available: true,
  },
  application: { status: 'shortlisted', cover_note: 'Excited!', has_offer_letter: false },
  accommodations: {},
  allowed_next_stages: ['coding', 'human_interview', 'offer', 'rejected'],
  stage_history: [],
  decisions: [],
  interviews: [],
  assessments: { aptitude: [], coding: [], ai_interview: [], human_interview: [] },
  email_history: [],
  notes: [],
};

describe('Phase 3L Admin Hiring Operations UI', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('AdminJobsTab creates a draft job and renders backend jobs', async () => {
    adminSessionsAPI.list.mockResolvedValue([
      {
        id: 'sess-1',
        title: 'Full Stack Developer Intern',
        name: 'Intern Batch',
        company_name: 'Between',
        status: 'active',
        work_location: 'Remote',
        candidate_count: 3,
        rounds_table_count: 2,
        created_at: '2026-12-30T10:00:00Z',
      },
    ]);
    adminSessionsAPI.create.mockResolvedValue({ id: 'sess-2', status: 'draft' });

    render(
      <AdminJobsTab
        adminToken="tok"
        recruiters={[{ id: 'comp-1', name: 'Between', email: 'hiring@between.test' }]}
        adminRole="super_admin"
      />
    );

    expect(await screen.findByText('Full Stack Developer Intern')).toBeTruthy();

    fireEvent.click(screen.getByRole('button', { name: /create job/i }));
    fireEvent.change(screen.getByPlaceholderText(/Summer 2026/i), { target: { value: 'Winter Batch' } });
    fireEvent.change(screen.getByPlaceholderText(/Full Stack Developer Intern/i), { target: { value: 'Backend Intern' } });
    fireEvent.change(screen.getByPlaceholderText(/Role responsibilities/i), { target: { value: 'Django work' } });
    fireEvent.click(screen.getByRole('button', { name: /save as draft/i }));

    await waitFor(() => {
      expect(adminSessionsAPI.create).toHaveBeenCalledWith(
        expect.objectContaining({ status: 'draft', job_title: 'Backend Intern', company_id: 'comp-1' }),
        'tok'
      );
    });
  });

  it('AdminJobsTab loads companies via pipeline/meta for hiring_manager when recruiters prop is empty', async () => {
    adminSessionsAPI.list.mockResolvedValue([]);
    adminPipelineAPI.getMeta.mockResolvedValue({
      companies: [{ id: 'comp-hm', name: 'HM Corp', email: 'hm@corp.test' }],
    });
    adminSessionsAPI.create.mockResolvedValue({ id: 'sess-hm', status: 'draft' });

    render(<AdminJobsTab adminToken="tok-hm" recruiters={[]} adminRole="hiring_manager" />);
    fireEvent.click(await screen.findByRole('button', { name: /create job/i }));
    await waitFor(() => {
      expect(adminPipelineAPI.getMeta).toHaveBeenCalledWith('tok-hm');
    });
    expect(await screen.findByRole('option', { name: /HM Corp/i })).toBeTruthy();
  });

  it('CandidateDetailDrawer exposes signed resume URL, ATS breakdown, one-time invite modal, interviews, and mandatory decision confirm', async () => {
    adminPipelineAPI.getCandidate.mockResolvedValue(BASE_CANDIDATE);
    adminSessionsAPI.getRounds.mockResolvedValue({
      rounds: [{ id: 'rnd-1', round_number: 1, name: 'Aptitude', round_type: 'mcq' }],
    });
    adminInvitationsAPI.issue.mockResolvedValue({
      invitation: { attempt_id: 'att-1', round_name: 'Aptitude', token_prefix: 'abc123', token_expires_at: '2027-01-06T00:00:00Z' },
      raw_token: 'SECRET_ONE_TIME',
      assessment_url: 'https://between.indevs.in/test/entry?token=SECRET_ONE_TIME',
    });
    adminInterviewsAPI.list.mockResolvedValue({ items: [] });
    adminPipelineAPI.recordDecision.mockResolvedValue({
      candidate: { ...BASE_CANDIDATE, pipeline_stage: 'offer', pipeline_stage_label: 'Offer', version: 3 },
    });
    adminProctoringAPI.listSessions.mockResolvedValue({ items: [] });

    render(
      <CandidateDetailDrawer
        candidateId="cand-1"
        sessionId="sess-1"
        adminToken="tok"
        allStages={[{ id: 'aptitude', label: 'Aptitude' }, { id: 'offer', label: 'Offer' }]}
        assignableRecruiters={[]}
        permissions={{ can_manage: true, can_transition: true, can_assign: true }}
        onClose={vi.fn()}
      />
    );

    const resumeLink = await screen.findByRole('link', { name: /aarav_resume\.pdf/i });
    expect(resumeLink.getAttribute('href')).toContain('http://127.0.0.1:8000/api/v1/documents/candidate_resume/cand-1');
    expect(screen.getByText('90')).toBeTruthy();
    expect(screen.getByText('Docker')).toBeTruthy();

    // Assessments & Invites -> issue link -> one-time modal appears
    fireEvent.click(screen.getByRole('button', { name: /Assessments & Invites/i }));
    const issueBtn = await screen.findByRole('button', { name: /Issue Link/i });
    fireEvent.click(issueBtn);
    expect(await screen.findByText(/Invitation Link Issued/i)).toBeTruthy();
    fireEvent.click(screen.getByRole('button', { name: /I Have Copied It/i }));

    // Final Decision requires reason >= 5 chars and explicit confirmation
    fireEvent.click(screen.getByRole('button', { name: /Final Decision/i }));
    fireEvent.change(screen.getByPlaceholderText(/Internal decision rationale/i), {
      target: { value: 'Strong aptitude and panel consensus' },
    });
    fireEvent.click(screen.getByRole('checkbox', { name: /deliberate human hiring decision/i }));
    fireEvent.click(screen.getByRole('button', { name: /Record Decision/i }));

    await waitFor(() => {
      expect(adminPipelineAPI.recordDecision).toHaveBeenCalledWith(
        'cand-1',
        expect.objectContaining({
          decision_stage: 'offer',
          reason: 'Strong aptitude and panel consensus',
        }),
        'tok'
      );
    });
  });
});
