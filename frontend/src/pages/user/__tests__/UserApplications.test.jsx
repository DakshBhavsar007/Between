import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor, within } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import UserApplications from '../UserApplications';
import { seekerAPI } from '../../../lib/api';
import toast from 'react-hot-toast';

const mockNavigate = vi.fn();

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

vi.mock('../../../components/user/site-chrome', () => ({
  Header: () => <header data-testid="site-header" />,
  Footer: () => <footer data-testid="site-footer" />,
}));

vi.mock('../../../components/user/company-logo', () => ({
  CompanyLogo: ({ name }) => <div data-testid="company-logo">{name}</div>,
}));

vi.mock('react-hot-toast', () => ({
  default: {
    error: vi.fn(),
    success: vi.fn(),
    loading: vi.fn(() => 'toast-id'),
  },
}));

vi.mock('../../../lib/api', () => ({
  API_HOST: 'http://127.0.0.1:8000',
  seekerAPI: {
    getApplications: vi.fn(),
    getApplication: vi.fn(),
    getTimeline: vi.fn(),
    launchAssessment: vi.fn(),
    acceptOffer: vi.fn(),
  },
}));

const ALL_14_STATES = [
  { key: 'application_submitted', label: 'Application Submitted', status: 'applied' },
  { key: 'under_initial_review', label: 'Under Initial Review', status: 'applied' },
  { key: 'assessment_invited', label: 'Assessment Invited', status: 'shortlisted' },
  { key: 'assessment_in_progress', label: 'Assessment In Progress', status: 'shortlisted' },
  { key: 'assessment_submitted', label: 'Assessment Submitted', status: 'shortlisted' },
  { key: 'pending_evaluation', label: 'Pending Evaluation', status: 'shortlisted' },
  { key: 'pending_recruiter_review', label: 'Pending Recruiter Review', status: 'shortlisted' },
  { key: 'result_released', label: 'Result Released', status: 'shortlisted' },
  { key: 'interview_stage', label: 'Interview Stage', status: 'shortlisted' },
  { key: 'final_decision', label: 'Final Decision', status: 'shortlisted' },
  { key: 'on_hold', label: 'On Hold', status: 'applied' },
  { key: 'offer', label: 'Offer', status: 'hired', accepted_terms: false },
  { key: 'rejected', label: 'Rejected', status: 'rejected' },
  { key: 'withdrawn', label: 'Withdrawn', status: 'applied' },
];

function makeApp(overrides = {}) {
  return {
    id: overrides.id || 'app-1',
    job_id: 'job-1',
    job_title: 'Software Engineer',
    company_name: 'Between Labs',
    company_logo_path: null,
    status: 'applied',
    candidate_status: 'application_submitted',
    candidate_status_label: 'Application Submitted',
    accepted_terms: false,
    offer_letter_url: null,
    cover_note: 'Excited to contribute.',
    applied_at: '2026-12-01T10:00:00+00:00',
    updated_at: '2026-12-02T10:00:00+00:00',
    visible_round_index: 1,
    can_launch_round: false,
    launchable_round_id: null,
    launchable_round_name: null,
    rounds: [],
    // Internal legacy fields that must NEVER be rendered
    match_score: 42,
    min_match_score: 60,
    is_below_min_score: true,
    ...overrides,
  };
}

function renderApplications(initialEntry = '/jobs/applications') {
  return render(
    <MemoryRouter initialEntries={[initialEntry]}>
      <UserApplications />
    </MemoryRouter>
  );
}

describe('UserApplications — Phase 3C.2 Candidate Recruitment Dashboard', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    seekerAPI.getTimeline.mockResolvedValue({ events: [] });
    seekerAPI.getApplication.mockImplementation(async () => null);
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('renders all 14 candidate_status_label badges and filters accurately across tabs', async () => {
    const apps = ALL_14_STATES.map((st, idx) =>
      makeApp({
        id: `app-${st.key}`,
        job_title: `Role ${idx + 1} (${st.key})`,
        company_name: `Company ${idx + 1}`,
        status: st.status,
        candidate_status: st.key,
        candidate_status_label: st.label,
        accepted_terms: st.accepted_terms ?? false,
      })
    );
    seekerAPI.getApplications.mockResolvedValue({
      applications: apps,
      server_time: '2026-12-30T00:00:00+00:00',
    });

    renderApplications();

    // All 14 badges visible under All
    for (const st of ALL_14_STATES) {
      expect(await screen.findByText(st.label)).toBeInTheDocument();
    }

    // Action Required: assessment_invited, assessment_in_progress, unaccepted offer
    fireEvent.click(screen.getByRole('button', { name: /^Action Required/i }));
    expect(screen.getByText('Assessment Invited')).toBeInTheDocument();
    expect(screen.getByText('Assessment In Progress')).toBeInTheDocument();
    expect(screen.getByText('Offer')).toBeInTheDocument();
    expect(screen.queryByText('Rejected')).not.toBeInTheDocument();
    expect(screen.queryByText('Withdrawn')).not.toBeInTheDocument();
    expect(screen.queryByText('Application Submitted')).not.toBeInTheDocument();

    // In Review: 9 review-stage states
    fireEvent.click(screen.getByRole('button', { name: /^In Review/i }));
    for (const label of [
      'Application Submitted',
      'Under Initial Review',
      'Assessment Submitted',
      'Pending Evaluation',
      'Pending Recruiter Review',
      'Result Released',
      'Interview Stage',
      'Final Decision',
      'On Hold',
    ]) {
      expect(screen.getByText(label)).toBeInTheDocument();
    }
    expect(screen.queryByText('Assessment Invited')).not.toBeInTheDocument();
    expect(screen.queryByText('Offer')).not.toBeInTheDocument();

    // Offers
    fireEvent.click(screen.getByRole('button', { name: /^Offers/i }));
    expect(screen.getByText('Offer')).toBeInTheDocument();
    expect(screen.queryByText('Rejected')).not.toBeInTheDocument();

    // Closed: rejected + withdrawn
    fireEvent.click(screen.getByRole('button', { name: /^Closed/i }));
    expect(screen.getByText('Rejected')).toBeInTheDocument();
    expect(screen.getByText('Withdrawn')).toBeInTheDocument();
    expect(screen.queryByText('Offer')).not.toBeInTheDocument();
    expect(screen.queryByText('Under Initial Review')).not.toBeInTheDocument();
  });

  it('never renders Below Threshold, Min Req, match_score, or internal notes/recommendations', async () => {
    const app = makeApp({
      id: 'app-privacy',
      candidate_status: 'pending_recruiter_review',
      candidate_status_label: 'Pending Recruiter Review',
      match_score: 42,
      min_match_score: 75,
      is_below_min_score: true,
      rounds: [
        {
          round_id: 'r-1',
          name: 'Coding Challenge',
          order: 1,
          attempt_status: 'evaluated',
          invitation_status: 'submitted',
          release_state: 'pending_review',
          result_released: false,
          score: 88,
          feedback: 'Hidden draft feedback',
          passing_score: 70,
          interview_summary: 'SECRET_INTERVIEW_SUMMARY',
          recommendation: 'SECRET_STRONG_HIRE',
          note: 'SECRET_RECRUITER_NOTE',
        },
      ],
    });
    seekerAPI.getApplications.mockResolvedValue({
      applications: [app],
      server_time: '2026-12-30T00:00:00+00:00',
    });
    seekerAPI.getApplication.mockResolvedValue(app);

    renderApplications();
    expect(await screen.findByText('Pending Recruiter Review')).toBeInTheDocument();

    fireEvent.click(screen.getByText('Software Engineer'));
    await screen.findByText('Assessments & Results');

    expect(screen.queryByText(/Below Threshold/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Min Req/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/42% Match/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/88%/)).not.toBeInTheDocument();
    expect(screen.queryByText(/70%/)).not.toBeInTheDocument();
    expect(screen.queryByText(/Hidden draft feedback/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/SECRET_INTERVIEW_SUMMARY/)).not.toBeInTheDocument();
    expect(screen.queryByText(/SECRET_STRONG_HIRE/)).not.toBeInTheDocument();
    expect(screen.queryByText(/SECRET_RECRUITER_NOTE/)).not.toBeInTheDocument();
    expect(screen.queryByText(/\bPassed\b/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/\bFailed\b/i)).not.toBeInTheDocument();
  });

  it('hides Start Assessment button when attempt_status is completed or evaluated (Gap G8)', async () => {
    const apps = [
      makeApp({
        id: 'app-completed',
        job_title: 'Completed Round Role',
        candidate_status: 'assessment_submitted',
        candidate_status_label: 'Assessment Submitted',
        can_launch_round: true,
        launchable_round_id: 'r-comp',
        visible_round_index: 1,
        rounds: [
          {
            round_id: 'r-comp',
            name: 'Aptitude',
            order: 1,
            attempt_status: 'completed',
            invitation_status: 'submitted',
            result_released: false,
          },
        ],
      }),
      makeApp({
        id: 'app-evaluated',
        job_title: 'Evaluated Round Role',
        candidate_status: 'pending_recruiter_review',
        candidate_status_label: 'Pending Recruiter Review',
        can_launch_round: true,
        launchable_round_id: 'r-eval',
        visible_round_index: 1,
        rounds: [
          {
            round_id: 'r-eval',
            name: 'Technical MCQ',
            order: 1,
            attempt_status: 'evaluated',
            invitation_status: 'submitted',
            release_state: 'pending_review',
            result_released: false,
          },
        ],
      }),
    ];

    seekerAPI.getApplications.mockResolvedValue({
      applications: apps,
      server_time: '2026-12-30T00:00:00+00:00',
    });

    renderApplications();
    expect(await screen.findByText('Completed Round Role')).toBeInTheDocument();
    expect(screen.getByText('Evaluated Round Role')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Start Assessment/i })).not.toBeInTheDocument();
  });

  it('launches assessment cleanly via seekerAPI.launchAssessment and strips is_mock_test (Gap G5)', async () => {
    const app = makeApp({
      id: 'app-launch',
      job_title: 'Backend Engineer',
      candidate_status: 'assessment_invited',
      candidate_status_label: 'Assessment Invited',
      status: 'shortlisted',
      can_launch_round: true,
      launchable_round_id: 'round-42',
      launchable_round_name: 'Coding Round',
      rounds: [
        {
          round_id: 'round-42',
          name: 'Coding Round',
          order: 1,
          attempt_status: 'pending',
          invitation_status: 'invited',
          result_released: false,
        },
      ],
    });
    seekerAPI.getApplications.mockResolvedValue({
      applications: [app],
      server_time: '2026-12-30T00:00:00+00:00',
    });
    seekerAPI.launchAssessment.mockResolvedValue({
      launch_url: '/test/entry?token=fresh-tok-123&is_mock_test=true',
      token: 'fresh-tok-123',
    });

    renderApplications();
    const startBtn = await screen.findByRole('button', { name: /Start Assessment/i });
    fireEvent.click(startBtn);

    await waitFor(() =>
      expect(seekerAPI.launchAssessment).toHaveBeenCalledWith('app-launch', 'round-42')
    );
    expect(mockNavigate).toHaveBeenCalledWith('/test/entry?token=fresh-tok-123');
    expect(mockNavigate.mock.calls[0][0]).not.toContain('is_mock_test');
  });

  it('shows toast error when assessment launch fails', async () => {
    const app = makeApp({
      id: 'app-launch-err',
      candidate_status: 'assessment_invited',
      candidate_status_label: 'Assessment Invited',
      can_launch_round: true,
      launchable_round_id: 'round-99',
      rounds: [{ round_id: 'round-99', name: 'MCQ', order: 1, attempt_status: 'pending', invitation_status: 'invited' }],
    });
    seekerAPI.getApplications.mockResolvedValue({ applications: [app], server_time: '2026-12-30T00:00:00+00:00' });
    seekerAPI.launchAssessment.mockRejectedValue(new Error('Invitation expired'));

    renderApplications();
    fireEvent.click(await screen.findByRole('button', { name: /Start Assessment/i }));

    await waitFor(() => expect(toast.error).toHaveBeenCalledWith('Invitation expired'));
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it('escapes XSS payloads in released feedback, hides unreleased scores, and displays holistic review disclaimer & timeline', async () => {
    const xssPayload = '<script>alert(1)</script><img src="x" onerror="alert(2)" /> Great problem solving!';
    const app = makeApp({
      id: 'app-xss',
      candidate_status: 'result_released',
      candidate_status_label: 'Result Released',
      rounds: [
        {
          round_id: 'r-rel',
          name: 'Round 1 MCQ',
          order: 1,
          attempt_status: 'evaluated',
          invitation_status: 'submitted',
          release_state: 'released',
          result_released: true,
          score: 91,
          feedback: xssPayload,
          released_at: '2026-12-20T12:00:00+00:00',
        },
        {
          round_id: 'r-unrel',
          name: 'Round 2 Coding',
          order: 2,
          attempt_status: 'submitted',
          invitation_status: 'expired',
          release_state: 'pending_review',
          result_released: false,
          score: 55,
          feedback: 'DO_NOT_SHOW_UNRELEASED',
        },
      ],
    });
    seekerAPI.getApplications.mockResolvedValue({ applications: [app], server_time: '2026-12-30T00:00:00+00:00' });
    seekerAPI.getApplication.mockResolvedValue(app);
    seekerAPI.getTimeline.mockResolvedValue({
      events: [
        {
          id: 'ev-2',
          title: 'Round 1 Result Released',
          description: 'Your assessment result is now available.',
          created_at: '2026-12-20T12:00:00+00:00',
        },
        {
          id: 'ev-1',
          title: 'Application Submitted',
          description: 'Received by Between Labs.',
          created_at: '2026-12-01T10:00:00+00:00',
        },
      ],
    });

    const { container } = renderApplications('/jobs/applications?app_id=app-xss');

    await waitFor(() => expect(seekerAPI.getApplication).toHaveBeenCalledWith('app-xss'));
    expect(seekerAPI.getTimeline).toHaveBeenCalledWith('app-xss');

    // XSS payload rendered strictly as escaped text
    expect(await screen.findByText(xssPayload)).toBeInTheDocument();
    expect(container.querySelectorAll('script').length).toBe(0);
    expect(container.querySelectorAll('img').length).toBe(0);

    // Released score visible, unreleased score/feedback hidden
    expect(screen.getByText('Score: 91%')).toBeInTheDocument();
    expect(screen.queryByText(/55%/)).not.toBeInTheDocument();
    expect(screen.queryByText('DO_NOT_SHOW_UNRELEASED')).not.toBeInTheDocument();

    // Invitation status, evaluation badges, and disclaimer
    expect(screen.getByText('Submitted')).toBeInTheDocument();
    expect(screen.getByText('Expired')).toBeInTheDocument();
    expect(screen.getByText('Pending Evaluation')).toBeInTheDocument();
    expect(
      screen.getByText('Assessment results are one part of a holistic human review.')
    ).toBeInTheDocument();

    // Timeline sorted chronologically (Application Submitted before Round 1 Result Released)
    const items = within(screen.getByRole('list')).getAllByRole('listitem');
    expect(items[0]).toHaveTextContent('Application Submitted');
    expect(items[1]).toHaveTextContent('Round 1 Result Released');
  });

  it('gracefully handles timeline 404 without breaking expanded card', async () => {
    const app = makeApp({ id: 'app-t404', job_title: 'Timeline Missing Role' });
    seekerAPI.getApplications.mockResolvedValue({ applications: [app], server_time: '2026-12-30T00:00:00+00:00' });
    seekerAPI.getApplication.mockResolvedValue(app);
    seekerAPI.getTimeline.mockRejectedValue(Object.assign(new Error('Not found'), { status: 404 }));

    renderApplications();
    fireEvent.click(await screen.findByText('Timeline Missing Role'));

    expect(await screen.findByText('No timeline updates yet.')).toBeInTheDocument();
    expect(screen.getByText('Excited to contribute.')).toBeInTheDocument();
  });

  it('renders error state with working retry button', async () => {
    seekerAPI.getApplications
      .mockRejectedValueOnce(new Error('Network offline'))
      .mockResolvedValueOnce({
        applications: [makeApp({ id: 'app-recovered', job_title: 'Recovered Role' })],
        server_time: '2026-12-30T00:00:00+00:00',
      });

    renderApplications();
    const alert = await screen.findByRole('alert');
    expect(alert).toHaveTextContent('Network offline');

    fireEvent.click(screen.getByRole('button', { name: /Retry/i }));
    expect(await screen.findByText('Recovered Role')).toBeInTheDocument();
  });

  it('renders empty state with link to browse jobs', async () => {
    seekerAPI.getApplications.mockResolvedValue({ applications: [], server_time: '2026-12-30T00:00:00+00:00' });

    renderApplications();
    expect(await screen.findByText('No applications yet')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: /Browse Jobs/i })).toHaveAttribute('href', '/jobs/search');
  });
});
