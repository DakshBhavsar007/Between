import React from 'react';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { describe, it, expect, vi, beforeEach } from 'vitest';
import AdminReviewsTab from '../AdminReviewsTab';
import { adminReviewsAPI, adminPipelineAPI } from '../../../lib/api';

vi.mock('react-hot-toast', () => ({
  toast: { success: vi.fn(), error: vi.fn() },
}));

vi.mock('../../../lib/api', () => ({
  adminReviewsAPI: {
    list: vi.fn(),
    getDetail: vi.fn(),
    getHistory: vi.fn(),
    markEvaluated: vi.fn(),
    approveRelease: vi.fn(),
    rejectRelease: vi.fn(),
    sendEmail: vi.fn(),
  },
  adminPipelineAPI: {
    addNote: vi.fn(),
  },
}));

const sampleQueue = (canRelease = true) => ({
  items: [
    {
      attempt_id: 'att-1',
      candidate_id: 'cand-1',
      candidate_name: 'Kavya Iyer',
      candidate_email: 'kavya@example.com',
      session_id: 'sess-1',
      session_name: 'Intern Drive',
      job_title: 'Full Stack Intern',
      round_id: 'r-1',
      round_number: 1,
      round_name: 'AI Interview',
      round_type: 'interview',
      attempt_status: 'evaluated',
      release_state: 'pending_release',
      queue_bucket: 'ready_for_release',
      score: 92,
      coding_verified: null,
      email_status: 'not_sent',
    },
  ],
  bucket_counts: {
    pending_evaluation: 0,
    pending_review: 0,
    ready_for_release: 1,
    released: 0,
    failed_email_delivery: 0,
  },
  sessions: [{ id: 'sess-1', name: 'Intern Drive', job_title: 'Full Stack Intern' }],
  admin_role: canRelease ? 'hiring_manager' : 'reviewer',
  permissions: {
    can_view: true,
    can_evaluate: true,
    can_release: canRelease,
    can_send_email: canRelease,
  },
});

const sampleDetail = {
  attempt_id: 'att-1',
  candidate_id: 'cand-1',
  candidate_name: 'Kavya Iyer',
  candidate_email: 'kavya@example.com',
  session_id: 'sess-1',
  job_title: 'Full Stack Intern',
  round_name: 'AI Interview',
  round_type: 'interview',
  attempt_status: 'evaluated',
  candidate_pipeline_stage: 'ai_interview',
  release_state: 'pending_release',
  score: 92,
  evaluable: true,
  evaluation_block_reason: '',
  ai_interview: {
    score: 92,
    summary: 'Internal advisory summary.',
    recommendation_advisory: 'Proceed',
  },
  release: {
    release_state: 'pending_release',
    email_status: 'not_sent',
    include_score: false,
    approved_feedback: '',
  },
};

describe('AdminReviewsTab', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('opens review drawer, shows advisory notice, and confirms approve-release without auto email', async () => {
    adminReviewsAPI.list.mockResolvedValue(sampleQueue(true));
    adminReviewsAPI.getDetail.mockResolvedValue(sampleDetail);
    adminReviewsAPI.getHistory.mockResolvedValue({ items: [] });
    adminReviewsAPI.approveRelease.mockResolvedValue({
      ...sampleDetail,
      release_state: 'released',
      release: { ...sampleDetail.release, release_state: 'released', approved_feedback: 'Great work!' },
    });

    render(<AdminReviewsTab adminToken="tok" />);

    expect(await screen.findByText('Kavya Iyer')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Review' }));

    expect(await screen.findByText(/AI Interview Evaluation/i)).toBeInTheDocument();
    const fb = screen.getByPlaceholderText(/Candidate-facing approved feedback/i);
    fireEvent.change(fb, { target: { value: 'Great work!' } });

    fireEvent.click(screen.getByRole('button', { name: /Approve Result Release/i }));
    expect(await screen.findByText('Confirm Result Release')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Confirm' }));

    await waitFor(() => {
      expect(adminReviewsAPI.approveRelease).toHaveBeenCalledWith(
        'att-1',
        expect.objectContaining({
          confirmed: true,
          approved_feedback: 'Great work!',
          include_score: false,
        }),
        'tok'
      );
    });
    expect(adminReviewsAPI.sendEmail).not.toHaveBeenCalled();
  });

  it('hides release and email buttons for reviewer role', async () => {
    adminReviewsAPI.list.mockResolvedValue(sampleQueue(false));
    adminReviewsAPI.getDetail.mockResolvedValue(sampleDetail);
    adminReviewsAPI.getHistory.mockResolvedValue({ items: [] });

    render(<AdminReviewsTab adminToken="tok-rev" />);
    expect(await screen.findByText('Kavya Iyer')).toBeInTheDocument();
    fireEvent.click(screen.getByRole('button', { name: 'Review' }));

    expect(await screen.findByText(/AI Interview Evaluation/i)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Approve Result Release/i })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Send Approved Result Email/i })).not.toBeInTheDocument();
  });

  it('shows access restricted banner on 403', async () => {
    const err = new Error('Forbidden');
    err.status = 403;
    adminReviewsAPI.list.mockRejectedValue(err);

    render(<AdminReviewsTab adminToken="tok-sup" />);
    expect(await screen.findByText('Access Restricted')).toBeInTheDocument();
  });
});
