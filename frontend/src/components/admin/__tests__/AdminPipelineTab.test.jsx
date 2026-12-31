import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import AdminPipelineTab from '../AdminPipelineTab';
import { adminPipelineAPI } from '../../../lib/api';

vi.mock('react-hot-toast', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}));

vi.mock('../../../lib/api', () => ({
  API_HOST: 'http://127.0.0.1:8000',
  adminSessionsAPI: {
    getRounds: vi.fn().mockResolvedValue({ rounds: [] }),
  },
  adminInvitationsAPI: {
    issue: vi.fn(),
    resend: vi.fn(),
    revoke: vi.fn(),
  },
  adminInterviewsAPI: {
    list: vi.fn().mockResolvedValue({ items: [] }),
  },
  adminProctoringAPI: {
    listSessions: vi.fn().mockResolvedValue({ items: [] }),
  },
  adminPipelineAPI: {
    getMeta: vi.fn(),
    listCandidates: vi.fn(),
    getCandidate: vi.fn(),
    createCandidate: vi.fn(),
    updateCandidate: vi.fn(),
    checkDuplicates: vi.fn(),
    mergeCandidates: vi.fn(),
    transitionStage: vi.fn(),
    getHistory: vi.fn(),
    assignRecruiter: vi.fn(),
    getNotes: vi.fn(),
    addNote: vi.fn(),
  },
}));

const META_ADMIN = {
  admin_email: 'hm@between.indevs.in',
  admin_role: 'hiring_manager',
  permissions: {
    can_view: true,
    can_manage: true,
    can_transition: true,
    can_assign: true,
    can_merge: true,
    can_add_notes: true,
  },
  core_stages: [
    { id: 'applied', label: 'Applied / Added', email_template: 'custom' },
    { id: 'aptitude', label: 'Aptitude Assessment', email_template: 'aptitude' },
    { id: 'coding', label: 'Technical / Coding Assessment', email_template: 'coding' },
    { id: 'ai_interview', label: 'AI Interview', email_template: 'ai_interview' },
    { id: 'human_interview', label: 'Human Interview', email_template: 'human_interview' },
    { id: 'final_selection', label: 'Final Selection', email_template: 'shortlisting' },
    { id: 'offer', label: 'Offer Extended', email_template: 'offer' },
  ],
  outcome_stages: [
    { id: 'hired', label: 'Hired', email_template: 'offer' },
    { id: 'rejected', label: 'Rejected', email_template: 'rejection' },
    { id: 'withdrawn', label: 'Withdrawn', email_template: 'custom' },
    { id: 'on_hold', label: 'On Hold', email_template: 'custom' },
  ],
  allowed_transitions: {
    applied: ['aptitude', 'coding', 'on_hold', 'rejected', 'withdrawn'],
    aptitude: ['coding', 'on_hold', 'rejected', 'withdrawn'],
  },
  sessions: [
    { id: 'sess-1', name: 'Winter Drive', job_title: 'Full Stack Developer Intern', company_name: 'Between' },
  ],
  assignable_recruiters: [
    { id: 'u1', email: 'hm@between.indevs.in', full_name: 'Hiring Manager', role: 'hiring_manager' },
  ],
};

const CANDIDATE_CARD = {
  id: 'cand-1',
  name: 'Priya Sharma',
  normalized_email: 'priya@example.com',
  phone: '+91 98765 43210',
  session_id: 'sess-1',
  session_name: 'Winter Drive',
  job_title: 'Full Stack Developer Intern',
  company_name: 'Between',
  pipeline_stage: 'applied',
  pipeline_stage_label: 'Applied / Added',
  assigned_recruiter_email: 'hm@between.indevs.in',
  match_score: 88,
  version: 1,
  completed_rounds_count: 1,
  total_attempts_count: 1,
  applied_at: '2026-12-20T10:00:00Z',
};

const CANDIDATE_DETAIL = {
  ...CANDIDATE_CARD,
  source: 'registered_seeker',
  is_registered_seeker: true,
  allowed_next_stages: ['aptitude', 'coding', 'on_hold', 'rejected', 'withdrawn'],
  recommended_email_template: 'custom',
  stage_history: [
    {
      id: 'evt-1',
      from_stage: '',
      from_stage_label: '',
      to_stage: 'applied',
      to_stage_label: 'Applied / Added',
      changed_by: 'hm@between.indevs.in',
      actor_type: 'admin',
      reason: 'Candidate added to recruitment pipeline',
      notes: '',
      metadata: {},
      created_at: '2026-12-20T10:00:00Z',
    },
  ],
  assessments: { aptitude: [], coding: [], ai_interview: [], human_interview: [] },
  notes: [],
  email_history: [],
  duplicate_warnings: { exact_email_matches: [], cross_session_email_matches: [], phone_soft_matches: [] },
};

describe('AdminPipelineTab', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    adminPipelineAPI.getMeta.mockResolvedValue(META_ADMIN);
    adminPipelineAPI.listCandidates.mockResolvedValue({
      items: [CANDIDATE_CARD],
      total: 1,
      page: 1,
      pages: 1,
      stage_counts: { applied: 1, aptitude: 0, coding: 0, ai_interview: 0, human_interview: 0, final_selection: 0, offer: 0, hired: 0, rejected: 0, withdrawn: 0, on_hold: 0 },
    });
    adminPipelineAPI.getCandidate.mockResolvedValue(CANDIDATE_DETAIL);
  });

  it('renders 7 Kanban columns, candidate card, and handles search filtering', async () => {
    render(<AdminPipelineTab adminToken="tok" />);
    expect(await screen.findByText('Priya Sharma')).toBeInTheDocument();
    expect(screen.getByTestId('pipeline-col-applied')).toBeInTheDocument();
    expect(screen.getByTestId('pipeline-col-aptitude')).toBeInTheDocument();
    expect(screen.getByTestId('pipeline-col-coding')).toBeInTheDocument();
    expect(screen.getByTestId('pipeline-col-ai_interview')).toBeInTheDocument();
    expect(screen.getByTestId('pipeline-col-human_interview')).toBeInTheDocument();
    expect(screen.getByTestId('pipeline-col-final_selection')).toBeInTheDocument();
    expect(screen.getByTestId('pipeline-col-offer')).toBeInTheDocument();

    fireEvent.change(screen.getByLabelText('Search candidates'), { target: { value: 'priya' } });
    await waitFor(() =>
      expect(adminPipelineAPI.listCandidates).toHaveBeenLastCalledWith(
        expect.objectContaining({ q: 'priya' }),
        'tok'
      )
    );
  });

  it('opens candidate detail drawer, shows immutable stage history, and handles transition success & rejection', async () => {
    render(<AdminPipelineTab adminToken="tok" />);
    fireEvent.click(await screen.findByText('Priya Sharma'));
    expect(await screen.findByText(/Registered Seeker/)).toBeInTheDocument();

    // Switch to Stage & History tab
    fireEvent.click(screen.getByRole('button', { name: 'Stage & History' }));

    // Server rejection displays alert without optimistic stage mutation
    adminPipelineAPI.transitionStage.mockRejectedValueOnce(
      Object.assign(new Error('Candidate was modified concurrently.'), { status: 409 })
    );
    fireEvent.click(screen.getByRole('button', { name: 'Update Stage' }));
    expect(await screen.findByText('Candidate was modified concurrently.')).toBeInTheDocument();
    expect(screen.queryByText('Aptitude Assessment', { selector: 'span.rounded-full' })).not.toBeInTheDocument();

    // Success updates from server response
    adminPipelineAPI.transitionStage.mockResolvedValueOnce({
      candidate: {
        ...CANDIDATE_DETAIL,
        pipeline_stage: 'aptitude',
        pipeline_stage_label: 'Aptitude Assessment',
        version: 2,
      },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Update Stage' }));
    await waitFor(() => expect(adminPipelineAPI.transitionStage).toHaveBeenCalledTimes(2));

    // Immutable stage history is visible right in Stage & History tab
    expect(await screen.findByText(/Candidate added to recruitment pipeline/)).toBeInTheDocument();
  });

  it('renders empty state when no candidates match', async () => {
    adminPipelineAPI.listCandidates.mockResolvedValueOnce({
      items: [],
      total: 0,
      page: 1,
      pages: 0,
      stage_counts: {},
    });
    render(<AdminPipelineTab adminToken="tok" />);
    expect(await screen.findByText('No candidates found')).toBeInTheDocument();
  });

  it('hides Add Candidate and stage controls for reviewer role', async () => {
    adminPipelineAPI.getMeta.mockResolvedValueOnce({
      ...META_ADMIN,
      admin_role: 'reviewer',
      permissions: { can_view: true, can_manage: false, can_transition: false, can_assign: false, can_merge: false, can_add_notes: true },
    });
    render(<AdminPipelineTab adminToken="tok" />);
    await screen.findByText('Priya Sharma');
    expect(screen.queryByRole('button', { name: /Add Candidate/i })).not.toBeInTheDocument();

    fireEvent.click(screen.getByText('Priya Sharma'));
    fireEvent.click(await screen.findByRole('button', { name: 'Stage & History' }));
    expect(await screen.findByText(/Read-only role/i)).toBeInTheDocument();
  });

  it('renders permission-denied state on HTTP 403', async () => {
    const err403 = Object.assign(new Error('Forbidden'), { status: 403 });
    adminPipelineAPI.getMeta.mockRejectedValueOnce(err403);
    adminPipelineAPI.listCandidates.mockRejectedValueOnce(err403);
    render(<AdminPipelineTab adminToken="tok" />);
    expect(await screen.findByText('Permission Denied')).toBeInTheDocument();
  });

  it('invokes onPrepareEmail without sending emails automatically', async () => {
    const onPrepareEmail = vi.fn();
    render(<AdminPipelineTab adminToken="tok" onPrepareEmail={onPrepareEmail} />);
    fireEvent.click(await screen.findByText('Priya Sharma'));
    fireEvent.click(await screen.findByRole('button', { name: /Prepare Email/i }));
    expect(onPrepareEmail).toHaveBeenCalledWith(expect.objectContaining({ id: 'cand-1', normalized_email: 'priya@example.com' }));
  });

  it('blocks unsafe javascript: URLs in resume and meeting links', async () => {
    adminPipelineAPI.getCandidate.mockResolvedValueOnce({
      ...CANDIDATE_DETAIL,
      resume_reference: { filename: 'resume.pdf', url: 'javascript:alert(1)', available: true },
      assessments: {
        aptitude: [],
        coding: [],
        ai_interview: [],
        human_interview: [
          {
            attempt_id: 'att-1',
            round_id: 'r1',
            round_number: 4,
            round_name: 'Human Panel',
            round_type: 'human_interview',
            status: 'pending',
            invitation_status: 'invited',
            human_interview_meeting_url: 'javascript:alert(2)',
          },
        ],
      },
    });
    render(<AdminPipelineTab adminToken="tok" />);
    fireEvent.click(await screen.findByText('Priya Sharma'));
    expect(await screen.findByText('resume.pdf')).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'resume.pdf' })).not.toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Assessments & Invites' }));
    expect(await screen.findByText(/Human Panel/)).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Meeting Link/i })).not.toBeInTheDocument();
  });
});
