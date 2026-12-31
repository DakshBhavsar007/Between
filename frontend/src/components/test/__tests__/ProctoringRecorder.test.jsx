import { describe, expect, it, vi, beforeEach, afterEach } from 'vitest';
import { ProctoringRecorderController } from '../../../lib/proctoringRecorder';

function makeTrack(kind) {
  const listeners = {};
  return {
    kind,
    readyState: 'live',
    muted: false,
    stop: vi.fn(function stop() {
      this.readyState = 'ended';
    }),
    addEventListener: vi.fn((ev, cb) => {
      listeners[ev] = cb;
    }),
    removeEventListener: vi.fn((ev) => {
      delete listeners[ev];
    }),
    _emit: (ev) => listeners[ev]?.(),
  };
}

function makeStream(kind) {
  const track = makeTrack(kind);
  return {
    track,
    getTracks: () => [track],
    getVideoTracks: () => (kind === 'video' ? [track] : []),
    getAudioTracks: () => (kind === 'audio' ? [track] : []),
  };
}

describe('ProctoringRecorderController — Phase 3K', () => {
  let instances;
  let originalMediaRecorder;

  beforeEach(() => {
    instances = [];
    originalMediaRecorder = globalThis.MediaRecorder;
    class FakeMediaRecorder {
      static isTypeSupported(mime) {
        return mime.startsWith('video/webm') || mime.startsWith('audio/webm');
      }
      constructor(stream, opts = {}) {
        this.stream = stream;
        this.mimeType = opts.mimeType || 'video/webm';
        this.state = 'inactive';
        this.ondataavailable = null;
        this.onerror = null;
        this.onstop = null;
        instances.push(this);
      }
      start() {
        this.state = 'recording';
      }
      stop() {
        if (this.state === 'inactive') return;
        this.state = 'inactive';
        const isAudio = this.stream.getAudioTracks().length > 0 && this.stream.getVideoTracks().length === 0;
        const mime = isAudio ? 'audio/webm' : 'video/webm';
        this.ondataavailable?.({ data: new Blob([new Uint8Array([0x1a, 0x45, 0xdf, 0xa3, 1, 2])], { type: mime }) });
        this.onstop?.();
      }
    }
    globalThis.MediaRecorder = FakeMediaRecorder;
  });

  afterEach(() => {
    globalThis.MediaRecorder = originalMediaRecorder;
    vi.restoreAllMocks();
  });

  it('starts separate video/audio recorders, retries failed upload, and stops on flushAndStop', async () => {
    let uploadAttempts = 0;
    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      uploadProctoringChunk: vi.fn().mockImplementation(async () => {
        uploadAttempts += 1;
        if (uploadAttempts === 1) {
          const err = new Error('temporary network failure');
          err.status = 502;
          throw err;
        }
        return { verified: true };
      }),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      submitProctoringLocationSample: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({ session_state: 'completed' }),
    };

    const states = [];
    const ctrl = new ProctoringRecorderController({
      api,
      chunkSeconds: 1,
      gpsIntervalSeconds: 60,
      maxRetries: 2,
      locationMode: 'off',
      consents: { camera: true, microphone: true, location: false },
      onStateChange: (s) => states.push(s),
    });

    const vStream = makeStream('video');
    const aStream = makeStream('audio');
    await ctrl.start({ videoStream: vStream, audioStream: aStream });

    expect(instances.length).toBe(2);
    expect(ctrl.getState().cameraState).toBe('recording');
    expect(ctrl.getState().micState).toBe('recording');

    // Simulate camera disconnection event
    vStream.track._emit('ended');
    expect(api.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'camera_disconnected' })
    );

    // Flush and stop on submission — stops both tracks & calls completeProctoringSession
    await ctrl.flushAndStop('submitted');
    expect(vStream.track.stop).toHaveBeenCalled();
    expect(aStream.track.stop).toHaveBeenCalled();
    expect(api.completeProctoringSession).toHaveBeenCalledTimes(1);
    expect(api.uploadProctoringChunk.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(api.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'chunk_upload_retried' })
    );
    expect(states.length).toBeGreaterThan(0);
  });

  it('handles MediaRecorder unavailable gracefully and records recorder_unavailable event', async () => {
    delete globalThis.MediaRecorder;
    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({ session_state: 'incomplete' }),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      locationMode: 'off',
      consents: { camera: true, microphone: true, location: false },
    });

    await ctrl.start({ videoStream: makeStream('video'), audioStream: makeStream('audio') });
    expect(ctrl.getState().recorderAvailable).toBe(false);
    expect(api.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'recorder_unavailable' })
    );
    await ctrl.flushAndStop('submitted');
    expect(api.completeProctoringSession).toHaveBeenCalledTimes(1);
  });

  it('records location_permission_denied event on periodic GPS failure without throwing', async () => {
    const mockGeo = {
      getCurrentPosition: vi.fn((_ok, errCb) => errCb({ code: 1, message: 'denied' })),
    };
    const origGeo = navigator.geolocation;
    Object.defineProperty(navigator, 'geolocation', { configurable: true, value: mockGeo });

    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      submitProctoringLocationSample: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({}),
    };

    try {
      const ctrl = new ProctoringRecorderController({
        api,
        locationMode: 'required_gps',
        gpsIntervalSeconds: 60,
        consents: { camera: false, microphone: false, location: true },
      });
      await ctrl.start({});
      ctrl.captureLocationSample();
      expect(mockGeo.getCurrentPosition).toHaveBeenCalled();
      expect(api.recordProctoringEvent).toHaveBeenCalledWith(
        expect.objectContaining({ event_type: 'location_permission_denied' })
      );
      await ctrl.flushAndStop('submitted');
    } finally {
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: origGeo });
    }
  });
});
