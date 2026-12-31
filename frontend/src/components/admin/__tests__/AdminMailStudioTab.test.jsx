import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import AdminMailStudioTab, { parseRecipientsClient } from '../AdminMailStudioTab';
import { adminRecruitmentAPI } from '../../../lib/api';

vi.mock('../../../lib/api', () => ({
  adminRecruitmentAPI: {
    getTemplates: vi.fn(),
    getStorageStatus: vi.fn(),
    previewMail: vi.fn(),
    sendTestMail: vi.fn(),
    sendMail: vi.fn(),
    updateTemplate: vi.fn(),
    resetTemplate: vi.fn(),
    getHistory: vi.fn(),
  },
}));

vi.mock('react-hot-toast', () => ({
  toast: {
    success: vi.fn(),
    error: vi.fn(),
  },
}));

const MOCK_TEMPLATES = [
  {
    slug: 'aptitude',
    name: 'Aptitude / MCQ Test Invite',
    template_type: 'aptitude',
    subject_template: 'Shortlisted: Aptitude Assessment — {{role_title}} at {{company_name}}',
    body_html_template: '<p>Hi {{candidate_name}}, Stipend {{stipend}}</p>',
    body_text_template: 'Hi {{candidate_name}}',
    default_values: {
      role_title: 'Full Stack Developer Intern',
      company_name: 'Between',
      location: 'Remote',
      stipend: '₹10,000/month',
      duration_minutes: '30',
      question_count: '30',
      passing_score: '50',
      deadline: 'Within 72 hours of receiving this email',
      action_label: 'Start Aptitude Test',
      custom_message: 'Complete when ready.',
      contact_email: 'support@between.indevs.in',
    },
  },
  {
    slug: 'coding',
    name: 'Technical / Coding Test Invite',
    template_type: 'coding',
    subject_template: 'Coding — {{role_title}}',
    body_html_template: '<p>Coding round</p>',
    body_text_template: 'Coding round',
    default_values: { role_title: 'Full Stack Developer Intern', company_name: 'Between', location: 'Remote', stipend: '₹10,000/month' },
  },
  { slug: 'ai_interview', name: 'AI Interview Invite', template_type: 'ai_interview', subject_template: 'AI', body_html_template: '<p>AI</p>', body_text_template: 'AI', default_values: {} },
  { slug: 'human_interview', name: 'Human Interview Invite', template_type: 'human_interview', subject_template: 'Human', body_html_template: '<p>Human</p>', body_text_template: 'Human', default_values: {} },
  { slug: 'shortlisting', name: 'Shortlisting Notice', template_type: 'shortlisting', subject_template: 'Short', body_html_template: '<p>Short</p>', body_text_template: 'Short', default_values: {} },
  { slug: 'offer', name: 'Offer Letter / Selection', template_type: 'offer', subject_template: 'Offer', body_html_template: '<p>Offer</p>', body_text_template: 'Offer', default_values: {} },
  { slug: 'rejection', name: 'Rejection / Status Update', template_type: 'rejection', subject_template: 'Reject', body_html_template: '<p>Reject</p>', body_text_template: 'Reject', default_values: {} },
  { slug: 'custom', name: 'Custom Recruitment Email', template_type: 'custom', subject_template: 'Custom', body_html_template: '<p>Custom</p>', body_text_template: 'Custom', default_values: {} },
];

describe('AdminMailStudioTab', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    adminRecruitmentAPI.getTemplates.mockResolvedValue({ templates: MOCK_TEMPLATES });
    adminRecruitmentAPI.getStorageStatus.mockResolvedValue({
      email_provider: 'zeptomail',
      storage: { configured: false, status: 'not_configured', message: 'Missing R2 vars' },
    });
  });

  it('deduplicates and flags invalid recipients in parseRecipientsClient', () => {
    const parsed = parseRecipientsClient('Alice <Alice@Example.com>\nalice@example.com, bad, bob@example.com');
    expect(parsed.total).toBe(4);
    expect(parsed.valid).toEqual([
      { name: 'Alice', email: 'alice@example.com' },
      { name: '', email: 'bob@example.com' },
    ]);
    expect(parsed.duplicates).toEqual(['alice@example.com']);
    expect(parsed.invalid).toEqual(['bad']);
  });

  it('renders all 8 templates, Aptitude preset, and R2 not-configured badge', async () => {
    render(<AdminMailStudioTab adminToken="fake-jwt" />);
    expect(await screen.findByText('Aptitude / MCQ Test Invite')).toBeInTheDocument();
    expect(screen.getByText('Custom Recruitment Email')).toBeInTheDocument();
    expect(screen.getByText(/R2 Storage: Not Configured/)).toBeInTheDocument();
    expect(screen.getByText('required_gps')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Full Stack Developer Intern')).toBeInTheDocument();
    expect(screen.getByDisplayValue('Remote')).toBeInTheDocument();
    expect(screen.getByDisplayValue('₹10,000/month')).toBeInTheDocument();
  });

  it('renders sandboxed iframe preview and missing-variable warnings', async () => {
    adminRecruitmentAPI.previewMail.mockResolvedValue({
      subject: 'Shortlisted: Aptitude Assessment',
      html: '<html><body>Preview OK</body></html>',
      missing_variables: ['action_url'],
    });
    render(<AdminMailStudioTab adminToken="fake-jwt" />);
    const previewBtn = await screen.findByRole('button', { name: 'Preview HTML' });
    fireEvent.click(previewBtn);

    const iframe = await screen.findByTitle('Recruitment email HTML preview');
    expect(iframe).toHaveAttribute('sandbox', '');
    expect(screen.getByText(/action_url/)).toBeInTheDocument();
  });

  it('sends bulk mail with dedup and renders partial-failure summary', async () => {
    adminRecruitmentAPI.sendMail.mockResolvedValue({
      provider: 'zeptomail',
      sent_count: 1,
      failed_count: 1,
      skipped_duplicates: ['one@example.com'],
      invalid_recipients: [{ email: 'bad', reason: 'Invalid email format' }],
      partial_failure: true,
    });

    render(<AdminMailStudioTab adminToken="fake-jwt" />);
    await screen.findByText('Aptitude / MCQ Test Invite');

    // Switch to Shortlisting Notice for shared multi-recipient dispatch without unique token links
    // (aptitude template intentionally blocks bulk send without per-recipient unique links)
    const recipientsBox = screen.getByPlaceholderText(/Priya Sharma/i);
    fireEvent.change(recipientsBox, {
      target: { value: 'one@example.com\none@example.com\ntwo@example.com\nbad' },
    });

    expect(screen.getByText('Valid unique: 2')).toBeInTheDocument();
    expect(screen.getByText('Duplicates skipped: 1')).toBeInTheDocument();
    expect(screen.getByText('Invalid: 1')).toBeInTheDocument();

    // Verify assessment template without action_url is blocked
    expect(screen.getByRole('button', { name: 'Review & Send (2)' })).toBeDisabled();

    fireEvent.click(screen.getByText(/Shortlisting/i));
    fireEvent.click(screen.getByRole('button', { name: 'Review & Send (2)' }));
    // Must require explicit confirmation modal before dispatching
    expect(adminRecruitmentAPI.sendMail).not.toHaveBeenCalled();
    fireEvent.click(await screen.findByRole('button', { name: 'Confirm & Send (2)' }));
    await waitFor(() => {
      expect(adminRecruitmentAPI.sendMail).toHaveBeenCalledTimes(1);
    });
    expect(adminRecruitmentAPI.sendMail.mock.calls[0][0].confirmed).toBe(true);
    expect(await screen.findByText(/Dispatch Report \(zeptomail\)/)).toBeInTheDocument();
  });

  it('switches to History sub-tab and renders logged rows', async () => {
    adminRecruitmentAPI.getHistory.mockResolvedValue({
      items: [
        {
          id: 'log-1',
          recipient_name: 'Priya',
          recipient_email: 'priya@example.com',
          template_slug: 'aptitude',
          subject: 'Shortlisted: Aptitude',
          status: 'sent',
          provider: 'zeptomail',
          created_at: '2026-12-29T16:00:00Z',
        },
      ],
    });

    render(<AdminMailStudioTab adminToken="fake-jwt" />);
    await screen.findByText('History');
    fireEvent.click(screen.getByText('History'));

    expect(await screen.findByText('priya@example.com')).toBeInTheDocument();
    expect(screen.getByText('sent')).toBeInTheDocument();
  });
});
