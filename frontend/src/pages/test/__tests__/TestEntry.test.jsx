import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, fireEvent, waitFor } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import TestEntry from '../TestEntry';
import { testAPI } from '../../../lib/api';

const mockNavigate = vi.fn();

vi.mock('react-router-dom', async () => {
  const actual = await vi.importActual('react-router-dom');
  return {
    ...actual,
    useNavigate: () => mockNavigate,
  };
});

vi.mock('../../../lib/api', () => ({
  testAPI: {
    validateToken: vi.fn(),
    recordProctoringConsent: vi.fn(),
    submitProctoringLocation: vi.fn(),
  },
}));

function renderEntry(search = '?token=abc-token') {
  return render(
    <MemoryRouter initialEntries={[`/test/entry${search}`]}>
      <TestEntry />
    </MemoryRouter>
  );
}

const BASE_VALIDATE_RES = {
  valid: true,
  is_mock_test: false,
  round_type: 'mcq',
  round_name: 'Aptitude',
  round_number: 1,
  time_limit_minutes: 30,
  candidate_name: 'Priya Sharma',
  job_title: 'Full Stack Developer Intern',
  company_name: 'Between',
  location_mode: 'required_gps',
  location_purpose: 'Required for remote eligibility and integrity verification.',
  location_alternative: 'Contact support@between.indevs.in for accommodations.',
  retention_days: 30,
  coordinate_rounding_decimals: 3,
  location_waived: false,
  media_consent_recorded: false,
  location_consent_recorded: false,
  location_verified: false,
  location_summary: null,
  missing_requirements: ['media_consent', 'location_consent', 'location_verification'],
  prerequisites_satisfied: false,
};

describe('TestEntry — Backend-Enforced Consent, GPS & Mock-Bypass Immunity', () => {
  let getUserMediaMock;
  let getCurrentPositionMock;

  beforeEach(() => {
    vi.clearAllMocks();
    getUserMediaMock = vi.fn().mockResolvedValue({
      getTracks: () => [{ stop: vi.fn() }],
    });
    getCurrentPositionMock = vi.fn();

    Object.defineProperty(globalThis.navigator, 'mediaDevices', {
      configurable: true,
      value: { getUserMedia: getUserMediaMock },
    });
    Object.defineProperty(globalThis.navigator, 'geolocation', {
      configurable: true,
      value: { getCurrentPosition: getCurrentPositionMock },
    });

    testAPI.validateToken.mockResolvedValue({ ...BASE_VALIDATE_RES });
    testAPI.recordProctoringConsent.mockImplementation(async (payload) => {
      if (payload.consent_camera) {
        return { ...BASE_VALIDATE_RES, media_consent_recorded: true };
      }
      return {
        ...BASE_VALIDATE_RES,
        media_consent_recorded: true,
        location_consent_recorded: true,
      };
    });
    testAPI.submitProctoringLocation.mockResolvedValue({
      ...BASE_VALIDATE_RES,
      media_consent_recorded: true,
      location_consent_recorded: true,
      location_verified: true,
      location_summary: { accuracy_m: 38.0, captured_at: '2026-12-29T16:00:00+00:00' },
      missing_requirements: [],
      prerequisites_satisfied: true,
    });
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it('ignores ?is_mock_test=true URL param and still enforces required GPS', async () => {
    renderEntry('?token=abc-token&is_mock_test=true');
    expect(await screen.findByText(/Location Verification \(Required\)/)).toBeInTheDocument();
    expect(screen.getByText(/111m latitude-grid resolution/)).toBeInTheDocument();
    expect(screen.getByText(/not guaranteed to be precise GPS/i)).toBeInTheDocument();
    expect(screen.getAllByText(/30-day/i).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText(/retention policy/i).length).toBeGreaterThanOrEqual(2);
    expect(screen.getAllByText(/once the cleanup job runs/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText(/not proof of identity/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getAllByText(/never treated as automatic evidence of cheating/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByRole('button', { name: /Start Round 1/ })).toBeDisabled();
  });

  it('records consent server-side BEFORE calling geolocation with maximumAge: 0', async () => {
    const callOrder = [];
    testAPI.recordProctoringConsent.mockImplementation(async () => {
      callOrder.push('consent_api');
      return { ...BASE_VALIDATE_RES, location_consent_recorded: true };
    });
    getCurrentPositionMock.mockImplementation((okCb, _errCb, options) => {
      callOrder.push(`geolocation:maxAge=${options.maximumAge}`);
      okCb({
        coords: { latitude: 23.0225, longitude: 72.5714, accuracy: 38.4 },
        timestamp: Date.now(),
      });
    });

    renderEntry();
    await screen.findByText(/Location Verification \(Required\)/);

    const locationConsentBox = screen.getByRole('checkbox', {
      name: /Consent to periodic GPS location collection/i,
    });
    fireEvent.click(locationConsentBox);
    fireEvent.click(screen.getByRole('button', { name: 'Allow Location Access' }));

    await waitFor(() => expect(testAPI.submitProctoringLocation).toHaveBeenCalledTimes(1));
    expect(callOrder).toEqual(['consent_api', 'geolocation:maxAge=0']);
  });

  it('rejects stale timestamps and missing/zero accuracy without displaying ±0m', async () => {
    getCurrentPositionMock.mockImplementationOnce((okCb) => {
      okCb({
        coords: { latitude: 23.0225, longitude: 72.5714, accuracy: 0 },
        timestamp: Date.now(),
      });
    });

    renderEntry();
    await screen.findByText(/Location Verification \(Required\)/);
    fireEvent.click(
      screen.getByRole('checkbox', { name: /Consent to periodic GPS location collection/i })
    );
    fireEvent.click(screen.getByRole('button', { name: 'Allow Location Access' }));

    const alert1 = await screen.findByRole('alert');
    expect(alert1.textContent).toMatch(/valid location accuracy/i);
    expect(screen.queryByText(/±0m/)).not.toBeInTheDocument();
    expect(testAPI.submitProctoringLocation).not.toHaveBeenCalled();

    // Stale reading rejected
    getCurrentPositionMock.mockImplementationOnce((okCb) => {
      okCb({
        coords: { latitude: 23.0225, longitude: 72.5714, accuracy: 35 },
        timestamp: Date.now() - 240_000,
      });
    });
    fireEvent.click(screen.getByRole('button', { name: 'Retry Location Access' }));
    const alert2 = await screen.findByRole('alert');
    expect(alert2.textContent).toMatch(/stale location reading/i);
    expect(testAPI.submitProctoringLocation).not.toHaveBeenCalled();
  });

  it('blocks entry when location permission is denied and shows retry guidance', async () => {
    getCurrentPositionMock.mockImplementation((_ok, errCb) => {
      errCb({ code: 1, message: 'User denied' });
    });

    renderEntry();
    await screen.findByText(/Location Verification \(Required\)/);

    const cameraBox = screen.getByRole('checkbox', {
      name: /Consent to continuous camera video recording/i,
    });
    const micBox = screen.getByRole('checkbox', {
      name: /Consent to continuous microphone audio recording/i,
    });
    const locBox = screen.getByRole('checkbox', {
      name: /Consent to periodic GPS location collection/i,
    });
    fireEvent.click(cameraBox);
    // Separate consent required: button stays disabled until BOTH camera and microphone are accepted
    expect(screen.getByRole('button', { name: 'Allow Camera & Microphone' })).toBeDisabled();
    fireEvent.click(micBox);
    fireEvent.click(screen.getByRole('button', { name: 'Allow Camera & Microphone' }));
    await waitFor(() => expect(getUserMediaMock).toHaveBeenCalledTimes(1));

    fireEvent.click(locBox);
    fireEvent.click(screen.getByRole('button', { name: 'Allow Location Access' }));

    const alert = await screen.findByRole('alert');
    expect(alert.textContent).toMatch(/permission was denied/i);
    expect(screen.getByRole('button', { name: /Start Round 1/ })).toBeDisabled();
    expect(mockNavigate).not.toHaveBeenCalled();
  });

  it('hydrates verified consent/location after refresh and navigates only once server prerequisites pass', async () => {
    testAPI.validateToken.mockResolvedValue({
      ...BASE_VALIDATE_RES,
      camera_consent_recorded: true,
      microphone_consent_recorded: true,
      media_consent_recorded: true,
      location_consent_recorded: true,
      location_verified: true,
      location_summary: { accuracy_m: 38.0, captured_at: '2026-12-29T16:00:00+00:00' },
      missing_requirements: [],
      prerequisites_satisfied: true,
    });

    renderEntry();
    expect(await screen.findByText(/reported accuracy ±38m/)).toBeInTheDocument();

    // Media live check still required before launching session
    fireEvent.click(screen.getByRole('button', { name: 'Allow Camera & Microphone' }));
    await waitFor(() => expect(getUserMediaMock).toHaveBeenCalledTimes(1));

    const startBtn = screen.getByRole('button', { name: /Start Round 1/ });
    expect(startBtn).toBeEnabled();
    fireEvent.click(startBtn);
    expect(mockNavigate).toHaveBeenCalledWith('/test/mcq?token=abc-token');
  });

  it('skips GPS section only when server explicitly returns location_mode off', async () => {
    testAPI.validateToken.mockResolvedValue({
      ...BASE_VALIDATE_RES,
      location_mode: 'off',
      missing_requirements: ['media_consent'],
      prerequisites_satisfied: false,
    });
    testAPI.recordProctoringConsent.mockResolvedValue({
      ...BASE_VALIDATE_RES,
      location_mode: 'off',
      media_consent_recorded: true,
      missing_requirements: [],
      prerequisites_satisfied: true,
    });

    renderEntry();
    await screen.findByText(/Camera & Microphone Check/);
    expect(screen.queryByText(/Location Verification/)).not.toBeInTheDocument();

    fireEvent.click(
      screen.getByRole('checkbox', { name: /Consent to continuous camera video recording/i })
    );
    fireEvent.click(
      screen.getByRole('checkbox', { name: /Consent to continuous microphone audio recording/i })
    );
    fireEvent.click(screen.getByRole('button', { name: 'Allow Camera & Microphone' }));
    await waitFor(() => expect(getUserMediaMock).toHaveBeenCalledTimes(1));
    expect(screen.getByRole('button', { name: /Start Round 1/ })).toBeEnabled();
  });
});
