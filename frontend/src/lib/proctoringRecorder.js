/**
 * ProctoringRecorderController
 * ────────────────────────────
 * Pure, testable browser controller for Phase 3K continuous proctoring capture:
 * - Separate MediaRecorder instances for video-only and audio-only tracks
 * - Standalone self-contained media chunk per interval (cycles MediaRecorder
 *   per chunkSeconds so every chunk contains a full EBML/ftyp header)
 * - Resume-aware sequential chunk indexing & stable idempotency keys + SHA-256
 * - Resilient upload queue with exponential backoff, offline event queue,
 *   auto-retry on reconnect/flush, and manual retry
 * - Immediate stop on 403 consent_withdrawn, permission revocation, and track end
 * - Consent-based immediate + periodic GPS sampling (stops on assessment end)
 * - Separate pauseForUnmount() (never finalizes server session) vs flushAndStop()
 */

const VIDEO_MIME_CANDIDATES = [
  "video/webm;codecs=vp8,opus",
  "video/webm;codecs=vp9,opus",
  "video/webm;codecs=vp8",
  "video/webm",
  "video/mp4",
];

const AUDIO_MIME_CANDIDATES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/ogg;codecs=opus",
  "audio/mp4",
];

const GPS_ENABLED_MODES = new Set(["required_gps", "optional_gps"]);
const NON_RETRYABLE_STATUSES = new Set([400, 401, 403, 404, 409, 413, 415, 422]);
const MAX_PENDING_EVENTS = 200;

const EVENT_SEVERITIES = {
  camera_disconnected: "medium",
  camera_permission_denied: "medium",
  camera_permission_revoked: "medium",
  mic_disconnected: "medium",
  mic_permission_denied: "medium",
  mic_permission_revoked: "medium",
  camera_recording_interrupted: "medium",
  mic_recording_interrupted: "medium",
  network_interrupted: "medium",
  chunk_upload_failed: "medium",
  location_permission_denied: "medium",
  location_permission_revoked: "medium",
  recorder_unavailable: "medium",
  chunk_upload_retried: "low",
  location_unavailable: "low",
  visibility_hidden: "low",
  visibility_visible: "info",
  network_recovered: "info",
  recording_resumed: "info",
  session_finalized: "info",
  consent_withdrawn: "info",
};

function generateNonce() {
  try {
    if (typeof globalThis !== "undefined" && globalThis.crypto?.randomUUID) {
      return globalThis.crypto.randomUUID().replace(/-/g, "").slice(0, 12);
    }
  } catch {
    // fallback below
  }
  return `${Date.now().toString(36)}${Math.random().toString(36).slice(2, 8)}`;
}

function extensionForMime(mimeType) {
  const lower = String(mimeType || "").toLowerCase();
  if (lower.includes("mp4")) return "mp4";
  if (lower.includes("ogg")) return "ogg";
  return "webm";
}

function delay(ms) {
  return new Promise((resolve) => setTimeout(resolve, Math.max(0, ms)));
}

function isRetryableError(err) {
  if (!err) return true;
  if (typeof err.status === "number" && NON_RETRYABLE_STATUSES.has(err.status)) {
    return false;
  }
  return true;
}

function isConsentWithdrawnError(err) {
  if (!err || err.status !== 403) return false;
  const code = String(err?.data?.code || err?.code || "").toLowerCase();
  const msg = String(err?.message || "").toLowerCase();
  return code === "consent_withdrawn" || msg.includes("consent has been withdrawn");
}

export function pickSupportedMime(kind) {
  const MR = typeof MediaRecorder !== "undefined" ? MediaRecorder : null;
  if (!MR) return "";
  const candidates = kind === "audio" ? AUDIO_MIME_CANDIDATES : VIDEO_MIME_CANDIDATES;
  if (typeof MR.isTypeSupported !== "function") {
    return candidates[0];
  }
  for (const mime of candidates) {
    try {
      if (MR.isTypeSupported(mime)) return mime;
    } catch {
      // ignore unsupported probe errors
    }
  }
  return "";
}

export async function computeSha256Hex(blob) {
  try {
    const cryptoObj = typeof globalThis !== "undefined" ? globalThis.crypto : undefined;
    if (!cryptoObj?.subtle?.digest || !blob || typeof blob.arrayBuffer !== "function") {
      return "";
    }
    const buf = await blob.arrayBuffer();
    const digest = await cryptoObj.subtle.digest("SHA-256", buf);
    return Array.from(new Uint8Array(digest))
      .map((byte) => byte.toString(16).padStart(2, "0"))
      .join("");
  } catch {
    return "";
  }
}

function wrapSingleKindStream(stream, kind) {
  if (!stream) return null;
  const getter = kind === "audio" ? stream.getAudioTracks : stream.getVideoTracks;
  const tracks = typeof getter === "function" ? getter.call(stream) : [];
  if (!tracks || tracks.length === 0) return null;
  if (typeof MediaStream !== "undefined") {
    try {
      return new MediaStream(tracks);
    } catch {
      return stream;
    }
  }
  return stream;
}

function extractTracks(stream) {
  if (!stream) return [];
  if (typeof stream.getTracks === "function") return stream.getTracks() || [];
  const video = typeof stream.getVideoTracks === "function" ? stream.getVideoTracks() || [] : [];
  const audio = typeof stream.getAudioTracks === "function" ? stream.getAudioTracks() || [] : [];
  return [...video, ...audio];
}

function hasLiveTrack(stream) {
  const tracks = extractTracks(stream);
  if (tracks.length === 0) return false;
  return tracks.some((t) => !t?.readyState || t.readyState === "live");
}

export class ProctoringRecorderController {
  constructor({
    api,
    chunkSeconds = 30,
    gpsIntervalSeconds = 60,
    onStateChange,
    maxRetries = 3,
    locationMode = "required_gps",
    consents = {},
    retryBaseDelayMs = 800,
    maxAcceptableAccuracyM = 5000,
    maxLocationAgeMs = 120000,
    maxFutureSkewMs = 30000,
    stopTimeoutMs = 2000,
    flushTimeoutMs = 45000,
  } = {}) {
    this.api = api || {};
    this.chunkSeconds = Math.max(1, Number(chunkSeconds) || 30);
    this.gpsIntervalSeconds = Math.max(5, Number(gpsIntervalSeconds) || 60);
    this.onStateChange = typeof onStateChange === "function" ? onStateChange : null;
    this.maxRetries = Math.max(0, Number.isFinite(Number(maxRetries)) ? Number(maxRetries) : 3);
    this.locationMode = String(locationMode || "required_gps").toLowerCase();
    this.consents = {
      camera: Boolean(consents.camera),
      microphone: Boolean(consents.microphone),
      location: Boolean(consents.location),
    };
    this.retryBaseDelayMs = Math.max(0, Number(retryBaseDelayMs) || 0);
    this.maxAcceptableAccuracyM = maxAcceptableAccuracyM;
    this.maxLocationAgeMs = maxLocationAgeMs;
    this.maxFutureSkewMs = maxFutureSkewMs;
    this.stopTimeoutMs = stopTimeoutMs;
    this.flushTimeoutMs = flushTimeoutMs;

    this.nonce = generateNonce();
    this._active = false;
    this._starting = false;
    this._paused = false;
    this._stopping = false;
    this._stopped = false;
    this._flushing = false;
    this._withdrawn = false;
    this._finalizePromise = null;
    this._gpsTimer = null;
    this._locationSampleIndex = 0;
    this._eventCounter = 0;
    this._queueRunning = false;
    this._flushingEvents = false;
    this._queueDrainResolvers = [];

    this._uploadQueue = [];
    this._failedChunks = [];
    this._pendingEvents = [];
    this._trackedTracks = new Set();
    this._cleanupFns = [];

    this._streams = {
      video: this._createMediaState("video"),
      audio: this._createMediaState("audio"),
    };

    const isOnline =
      typeof navigator !== "undefined" && typeof navigator.onLine === "boolean"
        ? navigator.onLine
        : true;

    this.state = {
      sessionState: "not_started",
      recorderAvailable: typeof MediaRecorder !== "undefined",
      storageUnavailable: false,
      storageBackend: "",
      cameraState: "idle", // idle | recording | interrupted | disconnected | denied | unavailable | stopped
      micState: "idle",
      gpsState: this._gpsEligible() ? "idle" : "off", // off | idle | active | denied | unavailable | error | stopped
      videoMimeType: "",
      audioMimeType: "",
      videoChunksEnqueued: 0,
      videoChunksUploaded: 0,
      audioChunksEnqueued: 0,
      audioChunksUploaded: 0,
      pendingUploads: 0,
      failedUploads: 0,
      retryCount: 0,
      interruptionCount: 0,
      hasInterruptions: false,
      locationSamplesUploaded: 0,
      lastLocationAt: null,
      networkOnline: isOnline,
      lastError: "",
      lastEvent: null,
    };
  }

  _createMediaState(kind) {
    return {
      kind,
      stream: null,
      recorder: null,
      mimeType: "",
      chunkIndex: 0,
      chunkStartedAtMs: null,
      cycleTimer: null,
      ended: false,
      cancelCycle: null,
      stoppedPromise: null,
      resolveStopped: null,
    };
  }

  _gpsEligible() {
    return Boolean(this.consents.location) && GPS_ENABLED_MODES.has(this.locationMode);
  }

  _emitState(patch = {}) {
    this.state = {
      ...this.state,
      ...patch,
      pendingUploads: this._uploadQueue.length + (this._queueRunning ? 1 : 0),
      failedUploads: this._failedChunks.length,
    };
    if (this.onStateChange) {
      try {
        this.onStateChange({ ...this.state });
      } catch {
        // never let UI callback crash recorder
      }
    }
  }

  getState() {
    return {
      ...this.state,
      pendingUploads: this._uploadQueue.length + (this._queueRunning ? 1 : 0),
      failedUploads: this._failedChunks.length,
    };
  }

  _setPendingState() {
    this._emitState({});
  }

  _resolveDrainWaiters() {
    if (this._uploadQueue.length === 0 || this._withdrawn || (this._stopped && !this._flushing)) {
      const resolvers = this._queueDrainResolvers.splice(0);
      resolvers.forEach((resolve) => resolve());
    }
  }

  _handleRemoteConsentWithdrawn() {
    if (this._withdrawn) return;
    this._localStopForWithdrawal();
  }

  _localStopForWithdrawal() {
    this._withdrawn = true;
    this._active = false;
    this._paused = false;
    this._stopping = true;
    this._stopped = true;
    this._flushing = false;
    this._stopGpsSampler();
    this._clearCycleTimer("video");
    this._clearCycleTimer("audio");
    this._detachListeners();
    this._uploadQueue.splice(0);
    this._pendingEvents.splice(0);
    this._streams.video.ended = true;
    this._streams.audio.ended = true;
    this._stopRecorder("video");
    this._stopRecorder("audio");
    this._stopAllTracks();
    this._resolveDrainWaiters();
    this._emitState({
      sessionState: "withdrawn",
      cameraState: "stopped",
      micState: "stopped",
      gpsState: "stopped",
      lastError: "Consent has been withdrawn. Recording stopped.",
    });
  }

  async _emitEvent(eventType, details = {}, severity = null, durationMs = null) {
    if (this._withdrawn) return;
    const resolvedSeverity = severity || EVENT_SEVERITIES[eventType] || "info";
    const occurredAt = new Date().toISOString();
    const idempotencyKey = `evt-${this.nonce}-${++this._eventCounter}-${eventType}`;
    const lastEvent = { event_type: eventType, severity: resolvedSeverity, occurred_at: occurredAt, details };
    this._emitState({ lastEvent });

    if (typeof this.api?.recordProctoringEvent !== "function") return;
    const payload = {
      event_type: eventType,
      severity: resolvedSeverity,
      occurred_at: occurredAt,
      details,
      idempotency_key: idempotencyKey,
    };
    if (typeof durationMs === "number" && Number.isFinite(durationMs)) {
      payload.duration_ms = Math.max(0, Math.round(durationMs));
    }
    try {
      await this.api.recordProctoringEvent(payload);
    } catch (err) {
      if (isConsentWithdrawnError(err)) {
        this._handleRemoteConsentWithdrawn();
        return;
      }
      if (err?.status !== 403 && this._pendingEvents.length < MAX_PENDING_EVENTS) {
        this._pendingEvents.push(payload);
      }
    }
  }

  async _flushPendingEvents() {
    if (
      this._flushingEvents ||
      this._withdrawn ||
      this._pendingEvents.length === 0 ||
      typeof this.api?.recordProctoringEvent !== "function"
    ) {
      return;
    }
    this._flushingEvents = true;
    try {
      while (this._pendingEvents.length > 0 && !this._withdrawn) {
        const payload = this._pendingEvents[0];
        try {
          await this.api.recordProctoringEvent(payload);
          this._pendingEvents.shift();
        } catch (err) {
          if (isConsentWithdrawnError(err)) {
            this._handleRemoteConsentWithdrawn();
            return;
          }
          if (err?.status === 403) {
            // Do not endlessly retry non-withdrawal 403 responses.
            this._pendingEvents.shift();
            continue;
          }
          // Network or server error — leave queued for the next flush.
          break;
        }
      }
    } finally {
      this._flushingEvents = false;
    }
  }

  _markInterruption(eventType, statePatch = {}, details = {}) {
    this._emitState({
      hasInterruptions: true,
      interruptionCount: this.state.interruptionCount + 1,
      ...statePatch,
    });
    this._emitEvent(eventType, details);
  }

  _registerTrack(track) {
    if (track) this._trackedTracks.add(track);
  }

  _clearCycleTimer(kind) {
    const ms = this._streams[kind];
    if (ms && ms.cycleTimer !== null) {
      clearTimeout(ms.cycleTimer);
      ms.cycleTimer = null;
    }
  }

  _haltKindRecorder(kind) {
    const ms = this._streams[kind];
    if (!ms) return;
    ms.ended = true;
    this._clearCycleTimer(kind);
    if (typeof ms.cancelCycle === "function") {
      ms.cancelCycle();
    }
    const recorder = ms.recorder;
    if (recorder && recorder.state !== "inactive") {
      try {
        recorder.stop();
      } catch {
        if (ms.resolveStopped) {
          ms.resolveStopped();
          ms.resolveStopped = null;
        }
      }
    }
  }

  _attachTrackListeners(track, kind) {
    if (!track) return;
    const isVideo = kind === "video";
    const stateKey = isVideo ? "cameraState" : "micState";
    const disconnectedEvent = isVideo ? "camera_disconnected" : "mic_disconnected";
    const interruptedEvent = isVideo ? "camera_recording_interrupted" : "mic_recording_interrupted";

    const onEnded = () => {
      if (this._stopping || this._stopped || this._paused || this._withdrawn) return;
      this._haltKindRecorder(kind);
      this._markInterruption(
        disconnectedEvent,
        { [stateKey]: "disconnected", lastError: `${isVideo ? "Camera" : "Microphone"} disconnected.` },
        { media_kind: kind }
      );
    };

    const onMute = () => {
      if (this._stopping || this._stopped || this._paused || this._withdrawn) return;
      this._markInterruption(
        interruptedEvent,
        { [stateKey]: "interrupted" },
        { media_kind: kind, reason: "track_muted" }
      );
    };

    const onUnmute = () => {
      if (this._stopping || this._stopped || this._paused || this._withdrawn) return;
      const ms = this._streams[kind];
      if (ms.recorder && ms.recorder.state === "recording") {
        this._emitState({ [stateKey]: "recording" });
        this._emitEvent("recording_resumed", { media_kind: kind, reason: "track_unmuted" });
      }
    };

    if (typeof track.addEventListener === "function") {
      track.addEventListener("ended", onEnded);
      track.addEventListener("mute", onMute);
      track.addEventListener("unmute", onUnmute);
      this._cleanupFns.push(() => {
        track.removeEventListener?.("ended", onEnded);
        track.removeEventListener?.("mute", onMute);
        track.removeEventListener?.("unmute", onUnmute);
      });
    } else {
      const prevEnded = track.onended;
      const prevMute = track.onmute;
      const prevUnmute = track.onunmute;
      track.onended = onEnded;
      track.onmute = onMute;
      track.onunmute = onUnmute;
      this._cleanupFns.push(() => {
        if (track.onended === onEnded) track.onended = prevEnded ?? null;
        if (track.onmute === onMute) track.onmute = prevMute ?? null;
        if (track.onunmute === onUnmute) track.onunmute = prevUnmute ?? null;
      });
    }
  }

  _attachPermissionListeners() {
    if (typeof navigator === "undefined" || typeof navigator.permissions?.query !== "function") {
      return;
    }
    const specs = [];
    if (this.consents.camera) {
      specs.push({
        name: "camera",
        eventType: "camera_permission_revoked",
        stateKey: "cameraState",
        mediaKind: "video",
        message: "Camera permission was revoked.",
      });
    }
    if (this.consents.microphone) {
      specs.push({
        name: "microphone",
        eventType: "mic_permission_revoked",
        stateKey: "micState",
        mediaKind: "audio",
        message: "Microphone permission was revoked.",
      });
    }
    if (this._gpsEligible()) {
      specs.push({
        name: "geolocation",
        eventType: "location_permission_revoked",
        stateKey: "gpsState",
        mediaKind: null,
        message: "Location permission was revoked.",
      });
    }

    for (const spec of specs) {
      try {
        Promise.resolve(navigator.permissions.query({ name: spec.name }))
          .then((permStatus) => {
            if (!permStatus || this._stopped || this._withdrawn) return;
            const onChange = () => {
              if (!this._active || this._stopping || this._stopped || this._paused || this._withdrawn) {
                return;
              }
              if (permStatus.state === "denied") {
                if (spec.mediaKind) {
                  this._haltKindRecorder(spec.mediaKind);
                  extractTracks(this._streams[spec.mediaKind]?.stream).forEach((t) => t.stop?.());
                } else {
                  this._stopGpsSampler();
                }
                this._markInterruption(
                  spec.eventType,
                  { [spec.stateKey]: "denied", lastError: spec.message },
                  { permission: spec.name, state: permStatus.state }
                );
              }
            };

            if (typeof permStatus.addEventListener === "function") {
              permStatus.addEventListener("change", onChange);
              this._cleanupFns.push(() => {
                permStatus.removeEventListener?.("change", onChange);
              });
            } else {
              const prev = permStatus.onchange;
              permStatus.onchange = onChange;
              this._cleanupFns.push(() => {
                if (permStatus.onchange === onChange) permStatus.onchange = prev ?? null;
              });
            }
          })
          .catch(() => {
            // Permission query descriptor unsupported in this browser.
          });
      } catch {
        // Ignore synchronous permissions.query errors.
      }
    }
  }

  _attachNetworkListeners() {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onOffline = () => {
      if (this._stopping || this._stopped || this._paused || this._withdrawn) return;
      this._markInterruption("network_interrupted", { networkOnline: false }, { reason: "browser_offline" });
    };
    const onOnline = () => {
      if (this._stopping || this._stopped || this._paused || this._withdrawn) return;
      this._emitState({ networkOnline: true });
      this._emitEvent("network_recovered", { reason: "browser_online" });
      this._flushPendingEvents();
      this._requeueFailedChunksOnce("_onlineRetried");
      this._processQueue();
    };
    window.addEventListener("offline", onOffline);
    window.addEventListener("online", onOnline);
    this._cleanupFns.push(() => {
      window.removeEventListener("offline", onOffline);
      window.removeEventListener("online", onOnline);
    });
  }

  _detachListeners() {
    while (this._cleanupFns.length > 0) {
      const fn = this._cleanupFns.pop();
      try {
        fn();
      } catch {
        // ignore listener cleanup errors
      }
    }
  }

  _stopAllTracks() {
    this._trackedTracks.forEach((track) => {
      try {
        if (typeof track.stop === "function") track.stop();
      } catch {
        // ignore track stop errors
      }
    });
  }

  async start({ videoStream = null, audioStream = null, stream = null } = {}) {
    if (this._active || this._starting) {
      return this.getState();
    }
    if (this._stopped || this._withdrawn) {
      extractTracks(videoStream).forEach((t) => t.stop?.());
      extractTracks(audioStream).forEach((t) => t.stop?.());
      extractTracks(stream).forEach((t) => t.stop?.());
      return this.getState();
    }

    this._starting = true;
    try {
      const rawVideo = videoStream || stream;
      const rawAudio = audioStream || stream;
      extractTracks(rawVideo).forEach((t) => this._registerTrack(t));
      extractTracks(rawAudio).forEach((t) => this._registerTrack(t));

      // Best-effort session initialization before creating recorders.
      if (typeof this.api?.initProctoringSession === "function") {
        try {
          const initRes = await this.api.initProctoringSession({
            consents: { ...this.consents },
            location_mode: this.locationMode,
          });
          const nextChunkSec = Number(initRes?.policy?.chunk_seconds ?? initRes?.chunk_seconds);
          if (nextChunkSec > 0) {
            this.chunkSeconds = Math.max(1, nextChunkSec);
          }
          const nextGpsSec = Number(
            initRes?.policy?.gps_sampling_interval_seconds ??
              initRes?.gps_sampling_interval_seconds ??
              initRes?.gps_interval_seconds
          );
          if (nextGpsSec > 0) {
            this.gpsIntervalSeconds = Math.max(5, nextGpsSec);
          }

          // Tab-refresh resume: continue sequentially instead of colliding on chunk_index=0.
          const nextVideoIdx = Number(initRes?.resume?.next_video_chunk_index);
          if (Number.isInteger(nextVideoIdx) && nextVideoIdx >= 0) {
            this._streams.video.chunkIndex = nextVideoIdx;
          }
          const nextAudioIdx = Number(initRes?.resume?.next_audio_chunk_index);
          if (Number.isInteger(nextAudioIdx) && nextAudioIdx >= 0) {
            this._streams.audio.chunkIndex = nextAudioIdx;
          }

          // Honest storage status: never claim healthy REC when storage isn't configured.
          if (initRes?.storage?.configured === false) {
            this._emitState({
              storageUnavailable: true,
              storageBackend: String(initRes.storage.backend || initRes.storage.storage_backend || "none"),
              lastError: "Proctoring media storage is not configured on the server.",
            });
          } else if (initRes?.storage?.configured === true) {
            this._emitState({
              storageUnavailable: false,
              storageBackend: String(initRes.storage.backend || initRes.storage.storage_backend || ""),
            });
          }
        } catch (err) {
          if (isConsentWithdrawnError(err)) {
            this._handleRemoteConsentWithdrawn();
            return this.getState();
          }
          this._emitState({ lastError: err?.message || "Could not initialize proctoring session." });
        }
      }

      // Re-check after async boundary (handles StrictMode unmount cleanly).
      if (this._stopped || this._withdrawn) {
        this._stopAllTracks();
        return this.getState();
      }

      this._active = true;
      this._attachNetworkListeners();
      this._attachPermissionListeners();

      const MR = typeof MediaRecorder !== "undefined" ? MediaRecorder : null;
      const videoOnlyStream = this.consents.camera ? wrapSingleKindStream(rawVideo, "video") : null;
      const audioOnlyStream = this.consents.microphone ? wrapSingleKindStream(rawAudio, "audio") : null;

      // Mux video + audio tracks together inside the video recorder when both consents
      // are granted so Admin Camera Review plays synced video + audio in one player,
      // while keeping the separate audio-only recorder as an independent track/backup.
      let muxedVideoStream = videoOnlyStream;
      if (videoOnlyStream && audioOnlyStream && this.consents.camera && this.consents.microphone) {
        const vTracks = typeof videoOnlyStream.getVideoTracks === "function" ? videoOnlyStream.getVideoTracks() : [];
        const aTracks = typeof audioOnlyStream.getAudioTracks === "function" ? audioOnlyStream.getAudioTracks() : [];
        if (vTracks.length > 0 && aTracks.length > 0 && typeof MediaStream !== "undefined") {
          try {
            muxedVideoStream = new MediaStream([...vTracks, ...aTracks]);
          } catch {
            muxedVideoStream = videoOnlyStream;
          }
        }
      }

      if (!MR) {
        this._emitState({
          recorderAvailable: false,
          sessionState: "interrupted",
          cameraState: this.consents.camera ? "unavailable" : "idle",
          micState: this.consents.microphone ? "unavailable" : "idle",
          hasInterruptions: true,
          lastError: "MediaRecorder API is unavailable in this browser. Continuous recording cannot run.",
        });
        await this._emitEvent("recorder_unavailable", { reason: "MediaRecorder undefined" });
      } else {
        if (muxedVideoStream) {
          this._startKindRecorder("video", muxedVideoStream);
        } else if (this.consents.camera) {
          this._emitState({ cameraState: "unavailable" });
        }

        if (audioOnlyStream) {
          this._startKindRecorder("audio", audioOnlyStream);
        } else if (this.consents.microphone) {
          this._emitState({ micState: "unavailable" });
        }

        const recordingActive =
          this.state.cameraState === "recording" || this.state.micState === "recording";
        this._emitState({
          recorderAvailable: true,
          sessionState: recordingActive ? "active" : "interrupted",
        });
      }

      if (this._stopped || this._withdrawn) {
        this._stopAllTracks();
        return this.getState();
      }

      // Best-effort server session start notification with honest track activity.
      if (typeof this.api?.startProctoringSession === "function") {
        try {
          await this.api.startProctoringSession({
            video_mime_type: this.state.videoMimeType,
            audio_mime_type: this.state.audioMimeType,
            recorder_available: this.state.recorderAvailable,
            video_active: this.state.cameraState === "recording",
            audio_active: this.state.micState === "recording",
            chunk_seconds: this.chunkSeconds,
            gps_interval_seconds: this.gpsIntervalSeconds,
          });
        } catch (err) {
          if (isConsentWithdrawnError(err)) {
            this._handleRemoteConsentWithdrawn();
            return this.getState();
          }
          this._emitState({ lastError: err?.message || "Could not start proctoring session." });
        }
      }

      if (this._stopped || this._withdrawn) {
        this._stopAllTracks();
        return this.getState();
      }

      this._startGpsSampler();
      return this.getState();
    } finally {
      this._starting = false;
    }
  }

  _startKindRecorder(kind, stream) {
    const ms = this._streams[kind];
    // Prevent duplicate recorders for the same kind.
    this._clearCycleTimer(kind);
    if (typeof ms.cancelCycle === "function") {
      ms.cancelCycle();
    }
    if (ms.recorder && ms.recorder.state !== "inactive") {
      try {
        ms.recorder.stop();
      } catch {
        // ignore stop error on superseded recorder
      }
    }

    ms.stream = stream;
    ms.ended = false;
    ms.mimeType = pickSupportedMime(kind);

    extractTracks(stream).forEach((track) => {
      this._registerTrack(track);
      this._attachTrackListeners(track, kind);
    });

    this._launchRecorderCycle(kind);
  }

  _launchRecorderCycle(kind) {
    const ms = this._streams[kind];
    if (
      !ms ||
      !ms.stream ||
      ms.ended ||
      !this._active ||
      this._paused ||
      this._stopping ||
      this._stopped ||
      this._withdrawn
    ) {
      return;
    }

    const isVideo = kind === "video";
    const stateKey = isVideo ? "cameraState" : "micState";
    const mimeKey = isVideo ? "videoMimeType" : "audioMimeType";

    if (!hasLiveTrack(ms.stream)) {
      ms.ended = true;
      this._emitState({ [stateKey]: "disconnected" });
      return;
    }

    const mimeType = ms.mimeType || pickSupportedMime(kind);
    ms.mimeType = mimeType;

    let recorder;
    try {
      recorder = mimeType ? new MediaRecorder(ms.stream, { mimeType }) : new MediaRecorder(ms.stream);
    } catch (err) {
      try {
        recorder = new MediaRecorder(ms.stream);
      } catch (fallbackErr) {
        this._markInterruption(
          "recorder_unavailable",
          {
            [stateKey]: "unavailable",
            lastError: fallbackErr?.message || err?.message || `Failed to start ${kind} recorder.`,
          },
          { media_kind: kind, mime_type: mimeType }
        );
        return;
      }
    }

    const startedAtMs = Date.now();
    const recorderChunks = [];
    let wantsNextCycle = false;
    let resolveThisStop = null;

    const stoppedPromise = new Promise((resolve) => {
      resolveThisStop = resolve;
    });

    ms.recorder = recorder;
    ms.chunkStartedAtMs = startedAtMs;
    ms.stoppedPromise = stoppedPromise;
    ms.resolveStopped = resolveThisStop;
    ms.cancelCycle = () => {
      wantsNextCycle = false;
    };

    recorder.ondataavailable = (event) => {
      const blob = event?.data;
      if (!blob || blob.size === 0 || this._withdrawn) return;
      recorderChunks.push(blob);
    };

    recorder.onerror = (event) => {
      if (this._stopping || this._stopped || this._paused || this._withdrawn) return;
      const message = event?.error?.message || `${isVideo ? "Video" : "Audio"} recorder error.`;
      wantsNextCycle = false;
      this._clearCycleTimer(kind);
      this._markInterruption(
        isVideo ? "camera_recording_interrupted" : "mic_recording_interrupted",
        { [stateKey]: "interrupted", lastError: message },
        { media_kind: kind, reason: message }
      );
    };

    recorder.onstop = () => {
      if (ms.recorder === recorder) {
        this._clearCycleTimer(kind);
      }

      if (recorderChunks.length > 0 && !this._withdrawn) {
        const endedAtMs = Date.now();
        const effectiveMime =
          recorderChunks[0]?.type || recorder.mimeType || mimeType || (isVideo ? "video/webm" : "audio/webm");
        const blob =
          recorderChunks.length === 1
            ? recorderChunks[0]
            : new Blob(recorderChunks, { type: effectiveMime });

        if (blob.size > 0) {
          const chunkIndex = ms.chunkIndex++;
          const durationMs = Math.max(0, endedAtMs - startedAtMs);
          const idempotencyKey = `${kind}-${chunkIndex}-${this.nonce}`;

          this._enqueueChunk({
            mediaKind: kind,
            chunkIndex,
            blob,
            mimeType: effectiveMime,
            startedAt: new Date(startedAtMs).toISOString(),
            endedAt: new Date(endedAtMs).toISOString(),
            durationMs,
            idempotencyKey,
            attempts: 0,
            retryable: true,
          });
        }
      }

      if (ms.recorder === recorder) {
        ms.recorder = null;
        ms.cancelCycle = null;
      }

      if (resolveThisStop) {
        const fn = resolveThisStop;
        resolveThisStop = null;
        if (ms.resolveStopped === fn) {
          ms.resolveStopped = null;
        }
        fn();
      }

      if (
        wantsNextCycle &&
        this._active &&
        !this._paused &&
        !this._stopping &&
        !this._stopped &&
        !this._withdrawn &&
        !ms.ended &&
        hasLiveTrack(ms.stream)
      ) {
        this._launchRecorderCycle(kind);
      }
    };

    try {
      // Start WITHOUT timeslice so every stopped recorder emits a standalone,
      // self-contained media container with full EBML/ftyp headers.
      recorder.start();
      this._emitState({
        [stateKey]: "recording",
        [mimeKey]: recorder.mimeType || mimeType || (isVideo ? "video/webm" : "audio/webm"),
      });

      ms.cycleTimer = setTimeout(() => {
        ms.cycleTimer = null;
        if (
          !this._active ||
          this._paused ||
          this._stopping ||
          this._stopped ||
          this._withdrawn ||
          ms.ended
        ) {
          return;
        }
        if (recorder.state === "inactive") return;
        wantsNextCycle = true;
        try {
          recorder.stop();
        } catch {
          wantsNextCycle = false;
          if (resolveThisStop) {
            const fn = resolveThisStop;
            resolveThisStop = null;
            if (ms.resolveStopped === fn) {
              ms.resolveStopped = null;
            }
            fn();
          }
        }
      }, this.chunkSeconds * 1000);
    } catch (err) {
      this._clearCycleTimer(kind);
      this._markInterruption(
        "recorder_unavailable",
        {
          [stateKey]: "unavailable",
          lastError: err?.message || `Could not start ${kind} recording.`,
        },
        { media_kind: kind }
      );
      if (resolveThisStop) {
        const fn = resolveThisStop;
        resolveThisStop = null;
        if (ms.resolveStopped === fn) {
          ms.resolveStopped = null;
        }
        fn();
      }
    }
  }

  _enqueueChunk(item) {
    this._uploadQueue.push(item);
    const enqKey = item.mediaKind === "audio" ? "audioChunksEnqueued" : "videoChunksEnqueued";
    this._emitState({ [enqKey]: this.state[enqKey] + 1 });
    if (!this._paused && (!this._stopped || this._flushing)) {
      this._processQueue();
    }
  }

  _requeueFailedChunksOnce(flagName) {
    if (this._withdrawn || this._failedChunks.length === 0) return false;
    const eligible = [];
    const remaining = [];
    for (const item of this._failedChunks) {
      if (!item[flagName] && item.retryable !== false) {
        eligible.push({ ...item, attempts: 0, [flagName]: true });
      } else {
        remaining.push(item);
      }
    }
    this._failedChunks = remaining;
    if (eligible.length === 0) return false;
    this._uploadQueue.push(...eligible);
    this._setPendingState();
    return true;
  }

  async _buildChunkFormData(item) {
    const fd = new FormData();
    const ext = extensionForMime(item.mimeType);
    fd.append("file", item.blob, `${item.mediaKind}_${item.chunkIndex}.${ext}`);
    fd.append("media_kind", item.mediaKind);
    fd.append("chunk_index", String(item.chunkIndex));
    fd.append("started_at", item.startedAt);
    fd.append("ended_at", item.endedAt);
    fd.append("duration_ms", String(item.durationMs));
    fd.append("idempotency_key", item.idempotencyKey);
    fd.append("mime_type", item.mimeType);
    fd.append("retry_count", String(item.attempts));
    const checksum = item.checksum !== undefined ? item.checksum : await computeSha256Hex(item.blob);
    item.checksum = checksum;
    if (checksum) {
      fd.append("sha256_checksum", checksum);
    }
    return fd;
  }

  async _processQueue() {
    if (this._queueRunning || this._withdrawn) return;
    if (this._stopped && !this._flushing) return;
    if (typeof this.api?.uploadProctoringChunk !== "function") return;
    this._queueRunning = true;
    this._setPendingState();

    try {
      while (
        this._uploadQueue.length > 0 &&
        !this._withdrawn &&
        (!this._stopped || this._flushing)
      ) {
        const item = this._uploadQueue.shift();
        let uploaded = false;

        while (!uploaded && !this._withdrawn && (!this._stopped || this._flushing)) {
          try {
            const fd = await this._buildChunkFormData(item);
            await this.api.uploadProctoringChunk(fd);
            uploaded = true;
            const upKey = item.mediaKind === "audio" ? "audioChunksUploaded" : "videoChunksUploaded";
            // Do NOT clear lastError while failed chunks remain unresolved.
            const nextError = this._failedChunks.length > 0 ? this.state.lastError : "";
            this._emitState({ [upKey]: this.state[upKey] + 1, lastError: nextError });
          } catch (err) {
            if (isConsentWithdrawnError(err)) {
              this._handleRemoteConsentWithdrawn();
              return;
            }
            const message = err?.message || "Chunk upload failed.";
            const retryable = isRetryableError(err);
            const canRetry =
              retryable &&
              item.attempts < this.maxRetries &&
              !this._withdrawn &&
              (!this._stopped || this._flushing);

            if (canRetry) {
              item.attempts += 1;
              this._emitState({
                retryCount: this.state.retryCount + 1,
                lastError: `Retrying ${item.mediaKind} chunk #${item.chunkIndex} (${item.attempts}/${this.maxRetries})...`,
              });
              await this._emitEvent("chunk_upload_retried", {
                media_kind: item.mediaKind,
                chunk_index: item.chunkIndex,
                attempt: item.attempts,
                error: message,
              });
              const backoffMs = this.retryBaseDelayMs * 2 ** (item.attempts - 1);
              if (backoffMs > 0) await delay(backoffMs);
            } else {
              this._failedChunks.push({ ...item, retryable, lastError: message });
              this._markInterruption(
                "chunk_upload_failed",
                { lastError: `Failed to upload ${item.mediaKind} chunk #${item.chunkIndex}: ${message}` },
                {
                  media_kind: item.mediaKind,
                  chunk_index: item.chunkIndex,
                  attempts: item.attempts,
                  error: message,
                }
              );
              break;
            }
          }
        }
      }
    } finally {
      this._queueRunning = false;
      this._setPendingState();
      this._resolveDrainWaiters();
    }
  }

  retryFailedChunks() {
    if (this._withdrawn || this._failedChunks.length === 0) return;
    const toRetry = this._failedChunks.splice(0).map((item) => ({ ...item, attempts: 0 }));
    this._uploadQueue.push(...toRetry);
    this._emitState({ lastError: "" });
    return this._processQueue();
  }

  _waitForQueueDrain(timeoutMs) {
    if (!this._queueRunning && this._uploadQueue.length === 0) {
      return Promise.resolve(true);
    }
    if (typeof this.api?.uploadProctoringChunk !== "function") {
      return Promise.resolve(false);
    }
    return new Promise((resolve) => {
      let done = false;
      const finish = (ok) => {
        if (done) return;
        done = true;
        clearTimeout(timer);
        resolve(ok);
      };
      const timer = setTimeout(() => finish(false), Math.max(0, timeoutMs));
      this._queueDrainResolvers.push(() => finish(true));
      this._processQueue();
    });
  }

  _startGpsSampler() {
    this._stopGpsSampler();
    if (!this._active || this._stopped || this._paused || this._withdrawn) return;
    if (!this._gpsEligible()) {
      this._emitState({ gpsState: "off" });
      return;
    }
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      this._emitState({ gpsState: "unavailable" });
      this._emitEvent("location_unavailable", { reason: "geolocation_api_unavailable" });
      return;
    }
    this._emitState({ gpsState: "active" });
    // Take the first periodic GPS sample right after session start.
    this.captureLocationSample();
    if (!this._active || this._stopped || this._paused || this._withdrawn) return;
    this._gpsTimer = setInterval(() => {
      this.captureLocationSample();
    }, this.gpsIntervalSeconds * 1000);
  }

  _stopGpsSampler() {
    if (this._gpsTimer !== null) {
      clearInterval(this._gpsTimer);
      this._gpsTimer = null;
    }
  }

  captureLocationSample() {
    if (!this._active || this._stopping || this._stopped || this._paused || this._withdrawn) return;
    if (!this._gpsEligible()) return;
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      this._emitState({ gpsState: "unavailable" });
      this._emitEvent("location_unavailable", { reason: "geolocation_api_unavailable" });
      return;
    }

    navigator.geolocation.getCurrentPosition(
      async (position) => {
        if (!this._active || this._stopping || this._stopped || this._paused || this._withdrawn) return;
        const coords = position?.coords;
        const ts = position?.timestamp;
        const validCoords =
          coords &&
          typeof coords.latitude === "number" &&
          Number.isFinite(coords.latitude) &&
          typeof coords.longitude === "number" &&
          Number.isFinite(coords.longitude) &&
          coords.latitude >= -90 &&
          coords.latitude <= 90 &&
          coords.longitude >= -180 &&
          coords.longitude <= 180 &&
          !(coords.latitude === 0 && coords.longitude === 0) &&
          typeof coords.accuracy === "number" &&
          Number.isFinite(coords.accuracy) &&
          coords.accuracy > 0 &&
          coords.accuracy <= this.maxAcceptableAccuracyM;

        const ageMs = typeof ts === "number" && Number.isFinite(ts) && ts > 0 ? Date.now() - ts : Infinity;
        const validTime = ageMs <= this.maxLocationAgeMs && ageMs >= -this.maxFutureSkewMs;

        if (!validCoords || !validTime) {
          this._emitState({ gpsState: "error" });
          await this._emitEvent("location_unavailable", {
            reason: validCoords ? "stale_or_invalid_timestamp" : "invalid_or_coarse_coordinates",
          });
          return;
        }

        if (typeof this.api?.submitProctoringLocationSample !== "function") return;
        const sampleIndex = ++this._locationSampleIndex;
        const capturedAt = new Date(ts).toISOString();
        try {
          await this.api.submitProctoringLocationSample({
            latitude: coords.latitude,
            longitude: coords.longitude,
            accuracy: coords.accuracy,
            captured_at: capturedAt,
            source: "browser_geolocation",
            idempotency_key: `loc-${this.nonce}-${sampleIndex}`,
          });
          if (!this._stopped && !this._withdrawn) {
            this._emitState({
              gpsState: "active",
              locationSamplesUploaded: this.state.locationSamplesUploaded + 1,
              lastLocationAt: capturedAt,
            });
          }
        } catch (err) {
          if (isConsentWithdrawnError(err)) {
            this._handleRemoteConsentWithdrawn();
            return;
          }
          if (err?.status === 403) {
            this._stopGpsSampler();
            this._emitState({ gpsState: "denied" });
          } else {
            this._emitState({ gpsState: "error" });
            await this._emitEvent("location_unavailable", {
              reason: "sample_upload_failed",
              status: err?.status ?? null,
            });
          }
        }
      },
      (geoErr) => {
        if (!this._active || this._stopping || this._stopped || this._paused || this._withdrawn) return;
        if (geoErr?.code === 1) {
          this._stopGpsSampler();
          this._markInterruption(
            "location_permission_denied",
            { gpsState: "denied", lastError: "Location permission was denied or revoked." },
            { code: geoErr.code }
          );
        } else {
          this._emitState({ gpsState: "unavailable" });
          this._emitEvent("location_unavailable", { code: geoErr?.code ?? null });
        }
      },
      {
        enableHighAccuracy: false,
        timeout: 15000,
        maximumAge: 0,
      }
    );
  }

  _stopRecorder(kind) {
    const ms = this._streams[kind];
    this._clearCycleTimer(kind);
    if (typeof ms.cancelCycle === "function") {
      ms.cancelCycle();
    }
    const recorder = ms.recorder;
    if (!recorder || recorder.state === "inactive") {
      if (ms.resolveStopped && ms.stoppedPromise) {
        return Promise.race([ms.stoppedPromise, delay(this.stopTimeoutMs)]);
      }
      return Promise.resolve();
    }
    const stoppedWait = ms.stoppedPromise || Promise.resolve();
    try {
      recorder.stop();
    } catch {
      if (ms.resolveStopped) {
        ms.resolveStopped();
        ms.resolveStopped = null;
      }
    }
    return Promise.race([stoppedWait, delay(this.stopTimeoutMs)]);
  }

  /**
   * Pause and release local timers, recorders, tracks, and listeners on React unmount
   * (safe for React StrictMode double-mount). NEVER calls completeProctoringSession.
   */
  pauseForUnmount() {
    this._active = false;
    this._paused = true;
    this._stopping = true;
    this._stopped = true;
    this._flushing = false;
    this._stopGpsSampler();
    this._clearCycleTimer("video");
    this._clearCycleTimer("audio");
    this._detachListeners();
    this._streams.video.ended = true;
    this._streams.audio.ended = true;
    this._stopRecorder("video");
    this._stopRecorder("audio");
    this._stopAllTracks();
    this._resolveDrainWaiters();
    this._emitState({
      sessionState: this._withdrawn ? "withdrawn" : "paused",
      cameraState: "stopped",
      micState: "stopped",
      gpsState: this._gpsEligible() ? "stopped" : "off",
    });
    return Promise.resolve(this.getState());
  }

  /**
   * Retry failed chunks once and drain pending chunk/event queues without stopping
   * capture or finalizing the server session.
   */
  async flushOnly() {
    if (this._withdrawn) {
      return {
        ok: false,
        withdrawn: true,
        pendingCount: 0,
        failedCount: this._failedChunks.length,
      };
    }
    this._requeueFailedChunksOnce("_flushOnlyRetried");
    const drained = await this._waitForQueueDrain(this.flushTimeoutMs);
    await this._flushPendingEvents();
    const pendingCount = this._uploadQueue.length + (this._queueRunning ? 1 : 0);
    const failedCount = this._failedChunks.length;
    return {
      ok: drained && pendingCount === 0 && failedCount === 0 && !this._withdrawn,
      withdrawn: this._withdrawn,
      pendingCount,
      failedCount,
    };
  }

  flushAndStop(reason = "submitted") {
    if (this._finalizePromise) {
      return this._finalizePromise;
    }

    this._finalizePromise = (async () => {
      this._active = false;
      this._paused = false;
      this._stopping = true;
      this._stopped = true;
      this._flushing = true;
      this._stopGpsSampler();
      this._clearCycleTimer("video");
      this._clearCycleTimer("audio");
      this._detachListeners();
      this._streams.video.ended = true;
      this._streams.audio.ended = true;
      this._emitState({ sessionState: "finalizing" });

      // Stop both recorders cleanly so final standalone chunks are enqueued.
      await Promise.all([this._stopRecorder("video"), this._stopRecorder("audio")]);

      // Automatically retry retryable failed chunks once during final flush.
      this._requeueFailedChunksOnce("_flushRetried");

      // Drain queued uploads before finalization (bounded timeout).
      const drained = await this._waitForQueueDrain(this.flushTimeoutMs);
      this._flushing = false;

      // Flush offline-queued telemetry events before completing the session.
      await this._flushPendingEvents();

      // Always release webcam & microphone hardware immediately.
      this._stopAllTracks();

      const pendingCount = this._uploadQueue.length + (this._queueRunning ? 1 : 0);
      const failedCount = this._failedChunks.length;
      const isIncomplete =
        this._withdrawn ||
        !drained ||
        pendingCount > 0 ||
        failedCount > 0 ||
        this.state.hasInterruptions ||
        this.state.storageUnavailable ||
        !this.state.recorderAvailable;

      const completionPayload = {
        reason,
        expected_video_chunks: this._streams.video.chunkIndex,
        expected_audio_chunks: this._streams.audio.chunkIndex,
        video_chunks_uploaded: this.state.videoChunksUploaded,
        audio_chunks_uploaded: this.state.audioChunksUploaded,
        failed_chunks_count: failedCount,
        pending_chunks_count: pendingCount,
        location_samples_count: this.state.locationSamplesUploaded,
        had_interruptions: this.state.hasInterruptions,
        recorder_unavailable: !this.state.recorderAvailable,
      };

      let ok = !this._withdrawn;
      let error = this._withdrawn ? "Consent has been withdrawn." : "";
      let summary = null;
      if (!this._withdrawn && typeof this.api?.completeProctoringSession === "function") {
        try {
          summary = await this.api.completeProctoringSession(completionPayload);
        } catch (err) {
          ok = false;
          error = err?.message || "Failed to finalize proctoring session.";
        }
      }

      this._emitState({
        sessionState: this._withdrawn ? "withdrawn" : isIncomplete ? "incomplete" : "completed",
        cameraState: "stopped",
        micState: "stopped",
        gpsState: this._gpsEligible() ? "stopped" : "off",
        lastError: error || this.state.lastError,
      });

      return {
        ok,
        withdrawn: this._withdrawn,
        incomplete: isIncomplete,
        summary,
        error,
        ...completionPayload,
      };
    })();

    return this._finalizePromise;
  }

  stop() {
    return this.pauseForUnmount();
  }

  async withdraw() {
    this._localStopForWithdrawal();
    let serverError = "";
    if (typeof this.api?.recordProctoringConsent === "function") {
      try {
        await this.api.recordProctoringConsent({ withdraw: true });
      } catch (err) {
        serverError = err?.message || "Failed to persist consent withdrawal.";
        this._emitState({ lastError: serverError });
      }
    }
    return {
      ...this.getState(),
      serverError,
    };
  }
}

export default ProctoringRecorderController;
