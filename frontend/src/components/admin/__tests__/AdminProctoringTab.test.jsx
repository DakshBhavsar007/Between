import { fireEvent, render, screen, waitFor } from '@testing-library/react';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import AdminProctoringTab from '../AdminProctoringTab';
import { adminProctoringAPI } from '../../../lib/api';

vi.mock('react-hot-toast', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}));

vi.mock('../../../lib/api', () => ({
  API_HOST: 'https://api.test.local',
  adminProctoringAPI: {
    listSessions: vi.fn(),
    getSessionDetail: vi.fn(),
    getVideoEvidence: vi.fn(),
    getAudioEvidence: vi.fn(),
    getLocationEvidence: vi.fn(),
    getTimeline: vi.fn(),
    submitReview: vi.fn(),
    acknowledgeEvent: vi.fn(),
  },
}));

const MOCK_SESSION = {
  attempt_id: 'att-1',
  candidate: { id: 'cand-1', name: 'Alice Candidate', email: 'alice@example.test' },
  session: { id: 'sess-1', name: 'Hiring Drive', job_title: 'Full Stack Intern' },
  round: { id: 'rnd-1', name: 'Aptitude Test', round_type: 'mcq' },
  recording_status: 'incomplete',
  session_state: 'incomplete',
  review_status: 'pending_review',
  video_chunks_uploaded: 1,
  audio_chunks_uploaded: 1,
  gap_count: 1,
  failed_chunks_count: 0,
  location_samples_count: 1,
  storage_status: { backend: 'r2', configured: false, verified_live: false, detail: 'R2 not configured' },
};

describe('AdminProctoringTab — Phase 3K', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    adminProctoringAPI.listSessions.mockResolvedValue({
      items: [MOCK_SESSION],
      total: 1,
      page: 1,
      page_size: 25,
      storage_status: MOCK_SESSION.storage_status,
      admin_role: 'hiring_manager',
      permissions: { can_review: true },
    });
    adminProctoringAPI.getSessionDetail.mockResolvedValue({
      ...MOCK_SESSION,
      consents: [
        {
          id: 'con-1',
          policy_version: '2026-12-v1',
          consent_camera: true,
          consent_microphone: true,
          consent_location: true,
          accepted_at: '2026-12-30T10:00:00Z',
        },
      ],
      reviews: [],
      storage_status: MOCK_SESSION.storage_status,
    });
    adminProctoringAPI.getVideoEvidence.mockResolvedValue({
      chunks: [
        {
          id: 'vid-0',
          chunk_index: 0,
          mime_type: 'video/webm',
          size_bytes: 2048,
          upload_status: 'verified',
          playback_url: '/api/v1/admin/recruitment/proctoring/evidence/vid-0?exp=9999999999&sig=abc',
        },
      ],
      gap_summary: { gaps: [1], failed_count: 0 },
      storage_status: MOCK_SESSION.storage_status,
    });
    adminProctoringAPI.getAudioEvidence.mockResolvedValue({
      chunks: [
        {
          id: 'aud-0',
          chunk_index: 0,
          mime_type: 'audio/ogg',
          size_bytes: 1024,
          upload_status: 'verified',
          playback_url: '/api/v1/admin/recruitment/proctoring/evidence/aud-0?exp=9999999999&sig=def',
        },
      ],
      gap_summary: { gaps: [], failed_count: 0 },
      audio_events: [],
      storage_status: MOCK_SESSION.storage_status,
    });
    adminProctoringAPI.getLocationEvidence.mockResolvedValue({
      samples: [
        {
          id: 'loc-1',
          latitude: 23.023,
          longitude: 72.571,
          accuracy_m: 38,
          captured_at: '2026-12-30T10:01:00Z',
          source: 'initial_verification',
        },
      ],
      location_drift_m: 0,
      location_mode: 'required_gps',
      missing_or_unavailable_events: [],
      disclaimer: 'Browser GPS availability and accuracy are not guaranteed.',
    });
    adminProctoringAPI.getTimeline.mockResolvedValue({
      entries: [
        {
          id: 'evt-1',
          source: 'proctoring_event',
          event_type: 'camera_disconnected',
          severity: 'medium',
          timestamp: '2026-12-30T10:02:00Z',
          summary: 'Camera disconnected',
          details: {},
          acknowledged_by: '',
        },
      ],
    });
    adminProctoringAPI.submitReview.mockResolvedValue({ review_status: 'flagged' });
    adminProctoringAPI.acknowledgeEvent.mockResolvedValue({ acknowledged_by: 'hm@between.test' });
  });

  it('shows honest storage banner, opens evidence drawer across video/audio/location/timeline/review tabs', async () => {
    render(<AdminProctoringTab adminToken="adm-tok" />);
    expect(await screen.findByText('Alice Candidate')).toBeInTheDocument();
    expect(screen.getAllByText(/not live-verified|not configured/i).length).toBeGreaterThanOrEqual(1);

    fireEvent.click(screen.getByRole('button', { name: 'Inspect' }));
    await waitFor(() => expect(adminProctoringAPI.getVideoEvidence).toHaveBeenCalledWith('att-1', 'adm-tok'));

    // Camera video player uses API_HOST-prefixed relative signed URL
    const videoEl = document.querySelector('video');
    expect(videoEl).toBeTruthy();
    expect(videoEl.getAttribute('src')).toContain('https://api.test.local/api/v1/admin/recruitment/proctoring/evidence/vid-0');

    // Audio tab
    fireEvent.click(screen.getByRole('button', { name: /Audio/i }));
    await waitFor(() => expect(document.querySelector('audio')).toBeTruthy());

    // Location tab with SVG coordinate plot + safe OpenStreetMap link
    fireEvent.click(screen.getByRole('button', { name: /Location/i }));
    expect((await screen.findAllByText(/23\.023/)).length).toBeGreaterThanOrEqual(1);
    const osmLink = screen.getByRole('link', { name: /Open in OpenStreetMap/i });
    expect(osmLink.getAttribute('href')).toContain('https://www.openstreetmap.org/?mlat=23.023000&mlon=72.571000');
    expect(osmLink.getAttribute('rel')).toContain('noopener');

    // Timeline tab + acknowledge event (opens inline note input + Save button)
    fireEvent.click(screen.getByRole('button', { name: /Timeline/i }));
    fireEvent.click(await screen.findByRole('button', { name: /Mark Reviewed/i }));
    fireEvent.change(screen.getByPlaceholderText(/Optional internal review note/i), {
      target: { value: 'Reviewed clip' },
    });
    fireEvent.click(screen.getByRole('button', { name: 'Save' }));
    await waitFor(() =>
      expect(adminProctoringAPI.acknowledgeEvent).toHaveBeenCalledWith(
        'evt-1',
        { review_note: 'Reviewed clip' },
        'adm-tok'
      )
    );

    // Human review tab + no auto-rejection notice + submit review
    fireEvent.click(screen.getByRole('button', { name: /Human Review Decision/i }));
    expect((await screen.findAllByText(/never automatically rejects/i)).length).toBeGreaterThanOrEqual(1);
    const notesBoxes = screen.getAllByRole('textbox');
    fireEvent.change(notesBoxes[notesBoxes.length - 1], { target: { value: 'Manual review note' } });
    fireEvent.click(screen.getByRole('button', { name: /Save Review|Submit Review/i }));
    await waitFor(() => expect(adminProctoringAPI.submitReview).toHaveBeenCalledTimes(1));
  });

  it('renders clean unauthorized state on 403 without leaking session data', async () => {
    const err = new Error('Forbidden');
    err.status = 403;
    adminProctoringAPI.listSessions.mockRejectedValueOnce(err);

    render(<AdminProctoringTab adminToken="bad-tok" />);
    expect((await screen.findAllByText(/access restricted|unauthorized|permission|forbidden/i)).length).toBeGreaterThanOrEqual(1);
    expect(screen.queryByText('Alice Candidate')).not.toBeInTheDocument();
  });
});
