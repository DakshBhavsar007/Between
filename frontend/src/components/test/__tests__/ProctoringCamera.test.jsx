import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, act, screen, fireEvent } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { ProctoringCamera } from '../ProctoringCamera';
import { testAPI } from '../../../lib/api';

vi.mock('../../../lib/api', () => ({
  testAPI: {
    saveProctoringFlag: vi.fn().mockResolvedValue({}),
    recordProctoringEvent: vi.fn().mockResolvedValue({}),
    recordProctoringConsent: vi.fn().mockResolvedValue({ withdrawn: true }),
    initProctoringSession: vi.fn().mockResolvedValue({ storage: { configured: true } }),
    startProctoringSession: vi.fn().mockResolvedValue({}),
    uploadProctoringChunk: vi.fn().mockResolvedValue({ verified: true }),
    completeProctoringSession: vi.fn().mockResolvedValue({ session_state: 'completed' }),
  },
}));

function makeFakeStream(kind) {
  const track = {
    kind,
    readyState: 'live',
    muted: false,
    stop: vi.fn(),
    addEventListener: vi.fn(),
    removeEventListener: vi.fn(),
  };
  return {
    track,
    getTracks: () => [track],
    getVideoTracks: () => (kind === 'video' ? [track] : []),
    getAudioTracks: () => (kind === 'audio' ? [track] : []),
  };
}

describe('ProctoringCamera — consent fail-closed, honest REC & bypass elimination', () => {
  let originalMediaRecorder;

  beforeEach(() => {
    vi.clearAllMocks();
    originalMediaRecorder = globalThis.MediaRecorder;
    class FakeMediaRecorder {
      static isTypeSupported() {
        return true;
      }
      constructor(stream, opts = {}) {
        this.stream = stream;
        this.mimeType = opts.mimeType || 'video/webm';
        this.state = 'inactive';
        this.ondataavailable = null;
        this.onerror = null;
        this.onstop = null;
      }
      start() {
        this.state = 'recording';
      }
      stop() {
        this.state = 'inactive';
        this.onstop?.();
      }
    }
    globalThis.MediaRecorder = FakeMediaRecorder;
    Object.defineProperty(globalThis.navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockRejectedValue(new Error('denied')),
      },
    });
  });

  afterEach(() => {
    globalThis.MediaRecorder = originalMediaRecorder;
  });

  it('fails closed when proctoringContext is null (never requests camera or mic)', async () => {
    render(
      <MemoryRouter initialEntries={['/test/mcq?token=real-tok']}>
        <ProctoringCamera proctoringContext={null} />
      </MemoryRouter>
    );

    await act(async () => {
      await Promise.resolve();
    });

    expect(globalThis.navigator.mediaDevices.getUserMedia).not.toHaveBeenCalled();
    expect(screen.getByText(/Camera Consent Not Active/i)).toBeTruthy();
  });

  it('logs camera_blocked, mic_permission_denied, tab_switch, visibility_hidden & visibility_visible even when ?is_mock_test=true', async () => {
    const consentedCtx = {
      camera_consent_recorded: true,
      microphone_consent_recorded: true,
      location_consent_recorded: false,
      location_mode: 'off',
    };

    render(
      <MemoryRouter initialEntries={['/test/mcq?token=real-tok&is_mock_test=true']}>
        <ProctoringCamera proctoringContext={consentedCtx} />
      </MemoryRouter>
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(testAPI.saveProctoringFlag).toHaveBeenCalledWith('camera_blocked', '');
    expect(testAPI.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'camera_permission_denied' })
    );
    expect(testAPI.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'mic_permission_denied' })
    );

    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(testAPI.saveProctoringFlag).toHaveBeenCalledWith('tab_switch', '');
    expect(testAPI.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'visibility_hidden' })
    );

    Object.defineProperty(document, 'hidden', { configurable: true, value: false });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });
    expect(testAPI.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'visibility_visible' })
    );
  });

  it('never shows REC when storage is unconfigured and does not finalize session on unmount', async () => {
    const vStream = makeFakeStream('video');
    globalThis.navigator.mediaDevices.getUserMedia = vi.fn().mockResolvedValue(vStream);
    testAPI.initProctoringSession.mockResolvedValueOnce({
      storage: { configured: false, backend: 'none' },
    });

    const consentedCtx = {
      camera_consent_recorded: true,
      microphone_consent_recorded: false,
      location_consent_recorded: false,
      location_mode: 'off',
    };

    const { unmount } = render(
      <MemoryRouter initialEntries={['/test/mcq?token=real-tok']}>
        <ProctoringCamera proctoringContext={consentedCtx} />
      </MemoryRouter>
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });

    expect(screen.queryByText(/^REC$/)).toBeNull();
    expect(screen.getAllByText(/Storage Unavailable/i).length).toBeGreaterThan(0);

    unmount();
    await act(async () => {
      await Promise.resolve();
    });
    expect(testAPI.completeProctoringSession).not.toHaveBeenCalled();
  });

  it('supports accessible Withdraw Consent confirmation and stops active tracks', async () => {
    const vStream = makeFakeStream('video');
    globalThis.navigator.mediaDevices.getUserMedia = vi.fn().mockResolvedValue(vStream);
    const onConsentWithdrawn = vi.fn();

    const consentedCtx = {
      camera_consent_recorded: true,
      microphone_consent_recorded: false,
      location_consent_recorded: false,
      location_mode: 'off',
    };

    render(
      <MemoryRouter initialEntries={['/test/mcq?token=real-tok']}>
        <ProctoringCamera
          proctoringContext={consentedCtx}
          onConsentWithdrawn={onConsentWithdrawn}
        />
      </MemoryRouter>
    );

    await act(async () => {
      await Promise.resolve();
      await Promise.resolve();
      await Promise.resolve();
    });

    fireEvent.click(screen.getByRole('button', { name: /Withdraw Consent/i }));
    await act(async () => {
      fireEvent.click(screen.getByRole('button', { name: /Confirm Withdraw/i }));
      await Promise.resolve();
    });

    expect(testAPI.recordProctoringConsent).toHaveBeenCalledWith({ withdraw: true });
    expect(vStream.track.stop).toHaveBeenCalled();
    expect(onConsentWithdrawn).toHaveBeenCalled();
  });
});
