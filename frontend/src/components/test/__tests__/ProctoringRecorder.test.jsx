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

async function flushMicrotasks(ticks = 20) {
  for (let i = 0; i < ticks; i += 1) {
    await Promise.resolve();
  }
}

describe('ProctoringRecorderController — Phase 3K & Hardening', () => {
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
        this.startArgs = null;
        this.ondataavailable = null;
        this.onerror = null;
        this.onstop = null;
        instances.push(this);
      }
      start(...args) {
        this.startArgs = args;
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
    vi.useRealTimers();
    globalThis.MediaRecorder = originalMediaRecorder;
    vi.restoreAllMocks();
  });

  it('starts separate video/audio recorders with video_active/audio_active, retries failed upload, and stops on flushAndStop', async () => {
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
      retryBaseDelayMs: 0,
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
    expect(api.startProctoringSession).toHaveBeenCalledWith(
      expect.objectContaining({ video_active: true, audio_active: true })
    );

    // Simulate camera disconnection event — halts video recorder cleanly
    vStream.track._emit('ended');
    expect(api.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'camera_disconnected' })
    );
    expect(instances[0].state).toBe('inactive');

    // Flush and stop on submission — stops both tracks & calls completeProctoringSession
    await ctrl.flushAndStop('submitted');
    expect(vStream.track.stop).toHaveBeenCalled();
    expect(aStream.track.stop).toHaveBeenCalled();
    expect(api.completeProctoringSession).toHaveBeenCalledWith(
      expect.objectContaining({
        reason: 'submitted',
        expected_video_chunks: expect.any(Number),
        expected_audio_chunks: expect.any(Number),
        had_interruptions: true,
        recorder_unavailable: false,
        failed_chunks_count: 0,
        pending_chunks_count: 0,
      })
    );
    expect(api.uploadProctoringChunk.mock.calls.length).toBeGreaterThanOrEqual(2);
    expect(api.recordProctoringEvent).toHaveBeenCalledWith(
      expect.objectContaining({ event_type: 'chunk_upload_retried' })
    );
    expect(states.length).toBeGreaterThan(0);
  });

  it('cycles standalone MediaRecorder per chunkSeconds without timeslice and keeps sequential chunkIndex', async () => {
    vi.useFakeTimers();
    const uploaded = [];
    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      uploadProctoringChunk: vi.fn().mockImplementation(async (fd) => {
        uploaded.push({
          kind: fd.get('media_kind'),
          index: Number(fd.get('chunk_index')),
        });
        return { verified: true };
      }),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({ session_state: 'completed' }),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      chunkSeconds: 5,
      locationMode: 'off',
      consents: { camera: true, microphone: false, location: false },
    });

    const vStream = makeStream('video');
    await ctrl.start({ videoStream: vStream });

    // Must start WITHOUT timeslice so each chunk is standalone self-contained WebM/MP4
    expect(instances.length).toBe(1);
    expect(instances[0].startArgs).toEqual([]);

    // Cycle 1: stop recorder #0, start fresh recorder #1
    await vi.advanceTimersByTimeAsync(5000);
    expect(instances[0].state).toBe('inactive');
    expect(instances.length).toBe(2);
    expect(instances[1].startArgs).toEqual([]);
    expect(instances[1].state).toBe('recording');

    // Cycle 2: stop recorder #1, start fresh recorder #2
    await vi.advanceTimersByTimeAsync(5000);
    expect(instances[1].state).toBe('inactive');
    expect(instances.length).toBe(3);

    // Final flush emits chunk #2
    const res = await ctrl.flushAndStop('submitted');
    expect(uploaded.map((c) => c.index)).toEqual([0, 1, 2]);
    expect(res.expected_video_chunks).toBe(3);
  });

  it('resumes sequentially from initRes.resume.next_video_chunk_index and next_audio_chunk_index', async () => {
    const uploaded = [];
    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({
        resume: { next_video_chunk_index: 5, next_audio_chunk_index: 3 },
      }),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      uploadProctoringChunk: vi.fn().mockImplementation(async (fd) => {
        uploaded.push({
          kind: fd.get('media_kind'),
          index: Number(fd.get('chunk_index')),
        });
        return { verified: true };
      }),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({}),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      locationMode: 'off',
      consents: { camera: true, microphone: true, location: false },
    });

    await ctrl.start({ videoStream: makeStream('video'), audioStream: makeStream('audio') });
    const res = await ctrl.flushAndStop('submitted');

    expect(uploaded).toEqual(
      expect.arrayContaining([
        { kind: 'video', index: 5 },
        { kind: 'audio', index: 3 },
      ])
    );
    expect(res.expected_video_chunks).toBe(6);
    expect(res.expected_audio_chunks).toBe(4);
  });

  it('guards against concurrent double start() calls (re-entrancy)', async () => {
    let resolveInit;
    const api = {
      initProctoringSession: vi.fn(
        () => new Promise((resolve) => { resolveInit = resolve; })
      ),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      locationMode: 'off',
      consents: { camera: true, microphone: true, location: false },
    });

    const p1 = ctrl.start({ videoStream: makeStream('video'), audioStream: makeStream('audio') });
    const p2 = ctrl.start({ videoStream: makeStream('video'), audioStream: makeStream('audio') });
    resolveInit({});
    await Promise.all([p1, p2]);

    expect(api.initProctoringSession).toHaveBeenCalledTimes(1);
    expect(instances.length).toBe(2); // 1 video + 1 audio only
    await ctrl.pauseForUnmount();
  });

  it('pauseForUnmount() and stop() do NOT call completeProctoringSession', async () => {
    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      uploadProctoringChunk: vi.fn().mockResolvedValue({ verified: true }),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({}),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      locationMode: 'off',
      consents: { camera: true, microphone: false, location: false },
    });
    const vStream = makeStream('video');
    await ctrl.start({ videoStream: vStream });
    await ctrl.stop();

    expect(vStream.track.stop).toHaveBeenCalled();
    expect(ctrl.getState().sessionState).toBe('paused');
    expect(api.completeProctoringSession).not.toHaveBeenCalled();
  });

  it('sets storageUnavailable=true when initRes.storage.configured is false', async () => {
    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({
        storage: { configured: false, backend: 'none' },
      }),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({}),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      locationMode: 'off',
      consents: { camera: true, microphone: false, location: false },
    });

    await ctrl.start({ videoStream: makeStream('video') });
    expect(ctrl.getState().storageUnavailable).toBe(true);
    const res = await ctrl.flushAndStop('submitted');
    expect(res.incomplete).toBe(true);
  });

  it('queues failed non-403 events, preserves lastError while failedChunks exist, and auto-retries on online & flushAndStop', async () => {
    vi.useFakeTimers({ toFake: ['setTimeout', 'clearTimeout', 'setInterval', 'clearInterval'] });
    const waitReal = async (predicate, timeoutMs = 1000) => {
      const start = Date.now();
      while (!predicate()) {
        if (Date.now() - start > timeoutMs) {
          throw new Error('waitReal timed out');
        }
        await new Promise((resolve) => setImmediate(resolve));
      }
    };
    let videoChunk0Attempts = 0;
    let eventOffline = true;
    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      uploadProctoringChunk: vi.fn().mockImplementation(async (fd) => {
        const idx = Number(fd.get('chunk_index'));
        if (idx === 0) {
          videoChunk0Attempts += 1;
          if (videoChunk0Attempts <= 1) {
            const err = new Error('offline');
            err.status = 502;
            throw err;
          }
        }
        return { verified: true };
      }),
      recordProctoringEvent: vi.fn().mockImplementation(async () => {
        if (eventOffline) {
          const err = new Error('network down');
          err.status = 503;
          throw err;
        }
        return { ok: true };
      }),
      completeProctoringSession: vi.fn().mockResolvedValue({ session_state: 'completed' }),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      chunkSeconds: 2,
      maxRetries: 0,
      retryBaseDelayMs: 0,
      locationMode: 'off',
      consents: { camera: true, microphone: false, location: false },
    });

    await ctrl.start({ videoStream: makeStream('video') });

    // Cycle chunk #0 -> fails immediately (maxRetries=0), goes into _failedChunks + queued event
    await vi.advanceTimersByTimeAsync(2000);
    await waitReal(() => ctrl.getState().failedUploads === 1 && api.recordProctoringEvent.mock.calls.length >= 1);
    expect(ctrl.getState().failedUploads).toBe(1);
    expect(ctrl.getState().lastError).toMatch(/Failed to upload video chunk #0/);
    const failedEvtCalls = api.recordProctoringEvent.mock.calls.filter(
      ([p]) => p.event_type === 'chunk_upload_failed'
    );
    expect(failedEvtCalls.length).toBe(1);
    const failedEvtIdemKey = failedEvtCalls[0][0].idempotency_key;

    // Cycle chunk #1 -> succeeds, but lastError MUST stay non-empty while chunk #0 is failed
    await vi.advanceTimersByTimeAsync(2000);
    await waitReal(() => ctrl.getState().videoChunksUploaded === 1);
    expect(ctrl.getState().videoChunksUploaded).toBe(1);
    expect(ctrl.getState().failedUploads).toBe(1);
    expect(ctrl.getState().lastError).toMatch(/Failed to upload video chunk #0/);

    // Come back online -> flushes queued events (same idempotency key) AND auto-retries failed chunk #0 once
    eventOffline = false;
    window.dispatchEvent(new Event('online'));
    await waitReal(() => videoChunk0Attempts === 2 && ctrl.getState().failedUploads === 0);

    const res = await ctrl.flushAndStop('submitted');
    expect(videoChunk0Attempts).toBe(2);
    expect(ctrl.getState().failedUploads).toBe(0);
    expect(res.video_chunks_uploaded).toBe(3); // chunks 0, 1, 2
    const retriedEvtCalls = api.recordProctoringEvent.mock.calls.filter(
      ([p]) => p.event_type === 'chunk_upload_failed' && p.idempotency_key === failedEvtIdemKey
    );
    expect(retriedEvtCalls.length).toBe(2);
  });

  it('auto-retries failed chunks once inside flushAndStop()', async () => {
    let attempts = 0;
    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      uploadProctoringChunk: vi.fn().mockImplementation(async () => {
        attempts += 1;
        if (attempts === 1) {
          const err = new Error('transient 502');
          err.status = 502;
          throw err;
        }
        return { verified: true };
      }),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({ session_state: 'completed' }),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      chunkSeconds: 10,
      maxRetries: 0,
      retryBaseDelayMs: 0,
      locationMode: 'off',
      consents: { camera: true, microphone: false, location: false },
    });

    await ctrl.start({ videoStream: makeStream('video') });
    // Trigger chunk #0 failure (maxRetries=0 -> _failedChunks)
    instances[0].stop();
    await flushMicrotasks();
    await vi.waitFor(() => {
      expect(ctrl.getState().failedUploads).toBe(1);
    });

    const res = await ctrl.flushAndStop('submitted');
    expect(attempts).toBe(2);
    expect(res.failed_chunks_count).toBe(0);
    expect(res.video_chunks_uploaded).toBe(1);
  });

  it('stops all tracks and never restarts on 403 consent_withdrawn', async () => {
    const withdrawnErr = new Error('Proctoring consent has been withdrawn for this attempt.');
    withdrawnErr.status = 403;
    withdrawnErr.data = { code: 'consent_withdrawn' };

    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      uploadProctoringChunk: vi.fn().mockRejectedValue(withdrawnErr),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
      submitProctoringLocationSample: vi.fn().mockResolvedValue({}),
      completeProctoringSession: vi.fn().mockResolvedValue({}),
    };

    const ctrl = new ProctoringRecorderController({
      api,
      chunkSeconds: 2,
      locationMode: 'required_gps',
      consents: { camera: true, microphone: true, location: true },
    });

    const vStream = makeStream('video');
    const aStream = makeStream('audio');
    await ctrl.start({ videoStream: vStream, audioStream: aStream });

    // Trigger upload of video chunk #0 which responds 403 consent_withdrawn
    instances[0].stop();
    await vi.waitFor(() => {
      expect(ctrl.getState().sessionState).toBe('withdrawn');
    });

    expect(vStream.track.stop).toHaveBeenCalled();
    expect(aStream.track.stop).toHaveBeenCalled();

    // Subsequent start() must not restart recording
    const beforeCount = instances.length;
    await ctrl.start({ videoStream: makeStream('video') });
    expect(instances.length).toBe(beforeCount);

    // flushAndStop must not call completeProctoringSession when withdrawn
    const res = await ctrl.flushAndStop('submitted');
    expect(res.withdrawn).toBe(true);
    expect(api.completeProctoringSession).not.toHaveBeenCalled();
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

  it('takes immediate GPS sample on start and emits location_permission_denied on denial', async () => {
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
      // Immediate sample triggered during start()
      expect(mockGeo.getCurrentPosition).toHaveBeenCalledTimes(1);
      expect(api.recordProctoringEvent).toHaveBeenCalledWith(
        expect.objectContaining({ event_type: 'location_permission_denied' })
      );
      await ctrl.flushAndStop('submitted');
    } finally {
      Object.defineProperty(navigator, 'geolocation', { configurable: true, value: origGeo });
    }
  });

  it('monitors navigator.permissions.query and emits camera_permission_revoked', async () => {
    const origPermissions = navigator.permissions;
    let onChangeCb = null;
    const permStatus = {
      state: 'granted',
      addEventListener: vi.fn((ev, cb) => {
        if (ev === 'change') onChangeCb = cb;
      }),
      removeEventListener: vi.fn(),
    };
    Object.defineProperty(navigator, 'permissions', {
      configurable: true,
      value: { query: vi.fn().mockResolvedValue(permStatus) },
    });

    const api = {
      initProctoringSession: vi.fn().mockResolvedValue({}),
      startProctoringSession: vi.fn().mockResolvedValue({}),
      recordProctoringEvent: vi.fn().mockResolvedValue({}),
    };

    try {
      const ctrl = new ProctoringRecorderController({
        api,
        locationMode: 'off',
        consents: { camera: true, microphone: false, location: false },
      });
      const vStream = makeStream('video');
      await ctrl.start({ videoStream: vStream });
      await Promise.resolve();

      permStatus.state = 'denied';
      onChangeCb?.();

      expect(api.recordProctoringEvent).toHaveBeenCalledWith(
        expect.objectContaining({ event_type: 'camera_permission_revoked' })
      );
      expect(vStream.track.stop).toHaveBeenCalled();
      await ctrl.pauseForUnmount();
    } finally {
      Object.defineProperty(navigator, 'permissions', { configurable: true, value: origPermissions });
    }
  });
});
