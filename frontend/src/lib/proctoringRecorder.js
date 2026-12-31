/**
 * ProctoringRecorderController
 * ────────────────────────────
 * Pure, testable browser controller for Phase 3K continuous proctoring capture:
 * - Separate MediaRecorder instances for video-only and audio-only tracks
 * - Ordered chunk indexing with stable idempotency keys & optional SHA-256
 * - Resilient upload queue with exponential backoff retries & manual retry
 * - Track/network interruption listeners (never claims uninterrupted capture)
 * - Consent-based periodic GPS sampling (stops immediately on assessment end)
 * - Idempotent flushAndStop() releasing all camera/microphone tracks
 */

const VIDEO_MIME_CANDIDATES = [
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

const EVENT_SEVERITIES = {
  camera_disconnected: "medium",
  mic_disconnected: "medium",
  camera_recording_interrupted: "medium",
  mic_recording_interrupted: "medium",
  network_interrupted: "medium",
  chunk_upload_failed: "medium",
  location_permission_denied: "medium",
  recorder_unavailable: "medium",
  chunk_upload_retried: "low",
  location_unavailable: "low",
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
    flushTimeoutMs = 8000,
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
    this._stopping = false;
    this._stopped = false;
    this._withdrawn = false;
    this._finalizePromise = null;
    this._gpsTimer = null;
    this._locationSampleIndex = 0;
    this._eventCounter = 0;
    this._queueRunning = false;
    this._queueDrainResolvers = [];

    this._uploadQueue = [];
    this._failedChunks = [];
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
      cameraState: "idle", // idle | recording | interrupted | disconnected | unavailable | stopped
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

  async _emitEvent(eventType, details = {}, severity = null, durationMs = null) {
    const resolvedSeverity = severity || EVENT_SEVERITIES[eventType] || "info";
    const occurredAt = new Date().toISOString();
    const idempotencyKey = `evt-${this.nonce}-${++this._eventCounter}-${eventType}`;
    const lastEvent = { event_type: eventType, severity: resolvedSeverity, occurred_at: occurredAt, details };
    this._emitState({ lastEvent });

    if (typeof this.api?.recordProctoringEvent !== "function") return;
    try {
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
      await this.api.recordProctoringEvent(payload);
    } catch {
      // Telemetry event emission is best-effort and must never break capture.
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

  _attachTrackListeners(track, kind) {
    if (!track) return;
    const isVideo = kind === "video";
    const stateKey = isVideo ? "cameraState" : "micState";
    const disconnectedEvent = isVideo ? "camera_disconnected" : "mic_disconnected";
    const interruptedEvent = isVideo ? "camera_recording_interrupted" : "mic_recording_interrupted";

    const onEnded = () => {
      if (this._stopping || this._stopped) return;
      this._markInterruption(
        disconnectedEvent,
        { [stateKey]: "disconnected", lastError: `${isVideo ? "Camera" : "Microphone"} disconnected.` },
        { media_kind: kind }
      );
    };

    const onMute = () => {
      if (this._stopping || this._stopped) return;
      this._markInterruption(
        interruptedEvent,
        { [stateKey]: "interrupted" },
        { media_kind: kind, reason: "track_muted" }
      );
    };

    const onUnmute = () => {
      if (this._stopping || this._stopped) return;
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

  _attachNetworkListeners() {
    if (typeof window === "undefined" || typeof window.addEventListener !== "function") return;
    const onOffline = () => {
      if (this._stopping || this._stopped) return;
      this._markInterruption("network_interrupted", { networkOnline: false }, { reason: "browser_offline" });
    };
    const onOnline = () => {
      if (this._stopping || this._stopped) return;
      this._emitState({ networkOnline: true });
      this._emitEvent("network_recovered", { reason: "browser_online" });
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
    if (this._stopped || this._withdrawn) {
      extractTracks(videoStream).forEach((t) => t.stop?.());
      extractTracks(audioStream).forEach((t) => t.stop?.());
      extractTracks(stream).forEach((t) => t.stop?.());
      return this.getState();
    }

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
      } catch (err) {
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

    const MR = typeof MediaRecorder !== "undefined" ? MediaRecorder : null;
    const videoOnlyStream = this.consents.camera ? wrapSingleKindStream(rawVideo, "video") : null;
    const audioOnlyStream = this.consents.microphone ? wrapSingleKindStream(rawAudio, "audio") : null;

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
      if (videoOnlyStream) {
        this._startKindRecorder("video", videoOnlyStream);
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

    // Best-effort server session start notification.
    if (typeof this.api?.startProctoringSession === "function") {
      try {
        await this.api.startProctoringSession({
          video_mime_type: this.state.videoMimeType,
          audio_mime_type: this.state.audioMimeType,
          recorder_available: this.state.recorderAvailable,
          chunk_seconds: this.chunkSeconds,
          gps_interval_seconds: this.gpsIntervalSeconds,
        });
      } catch (err) {
        this._emitState({ lastError: err?.message || "Could not start proctoring session." });
      }
    }

    if (this._stopped || this._withdrawn) {
      this._stopAllTracks();
      return this.getState();
    }

    this._startGpsSampler();
    return this.getState();
  }

  _startKindRecorder(kind, stream) {
    const ms = this._streams[kind];
    ms.stream = stream;
    const isVideo = kind === "video";
    const stateKey = isVideo ? "cameraState" : "micState";
    const mimeKey = isVideo ? "videoMimeType" : "audioMimeType";

    extractTracks(stream).forEach((track) => {
      this._registerTrack(track);
      this._attachTrackListeners(track, kind);
    });

    const mimeType = pickSupportedMime(kind);
    ms.mimeType = mimeType;
    let recorder;
    try {
      recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
    } catch (err) {
      try {
        recorder = new MediaRecorder(stream);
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

    ms.recorder = recorder;
    ms.chunkStartedAtMs = Date.now();
    ms.stoppedPromise = new Promise((resolve) => {
      ms.resolveStopped = resolve;
    });

    recorder.ondataavailable = (event) => {
      const blob = event?.data;
      if (!blob || blob.size === 0 || this._withdrawn) return;
      const endedAtMs = Date.now();
      const startedAtMs = ms.chunkStartedAtMs || endedAtMs;
      ms.chunkStartedAtMs = endedAtMs;
      const chunkIndex = ms.chunkIndex++;
      const durationMs = Math.max(0, endedAtMs - startedAtMs);
      const effectiveMime = blob.type || mimeType || (isVideo ? "video/webm" : "audio/webm");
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
      });
    };

    recorder.onerror = (event) => {
      if (this._stopping || this._stopped) return;
      const message = event?.error?.message || `${isVideo ? "Video" : "Audio"} recorder error.`;
      this._markInterruption(
        isVideo ? "camera_recording_interrupted" : "mic_recording_interrupted",
        { [stateKey]: "interrupted", lastError: message },
        { media_kind: kind, reason: message }
      );
    };

    recorder.onstop = () => {
      if (ms.resolveStopped) {
        ms.resolveStopped();
        ms.resolveStopped = null;
      }
    };

    try {
      recorder.start(this.chunkSeconds * 1000);
      this._emitState({
        [stateKey]: "recording",
        [mimeKey]: recorder.mimeType || mimeType || (isVideo ? "video/webm" : "audio/webm"),
      });
    } catch (err) {
      this._markInterruption(
        "recorder_unavailable",
        {
          [stateKey]: "unavailable",
          lastError: err?.message || `Could not start ${kind} recording.`,
        },
        { media_kind: kind }
      );
      if (ms.resolveStopped) {
        ms.resolveStopped();
        ms.resolveStopped = null;
      }
    }
  }

  _enqueueChunk(item) {
    this._uploadQueue.push(item);
    const enqKey = item.mediaKind === "audio" ? "audioChunksEnqueued" : "videoChunksEnqueued";
    this._emitState({ [enqKey]: this.state[enqKey] + 1 });
    this._processQueue();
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
    if (typeof this.api?.uploadProctoringChunk !== "function") return;
    this._queueRunning = true;
    this._setPendingState();

    try {
      while (this._uploadQueue.length > 0 && !this._withdrawn) {
        const item = this._uploadQueue.shift();
        let uploaded = false;

        while (!uploaded && !this._withdrawn) {
          try {
            const fd = await this._buildChunkFormData(item);
            await this.api.uploadProctoringChunk(fd);
            uploaded = true;
            const upKey = item.mediaKind === "audio" ? "audioChunksUploaded" : "videoChunksUploaded";
            this._emitState({ [upKey]: this.state[upKey] + 1, lastError: "" });
          } catch (err) {
            const message = err?.message || "Chunk upload failed.";
            const canRetry = isRetryableError(err) && item.attempts < this.maxRetries && !this._withdrawn;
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
              this._failedChunks.push({ ...item, lastError: message });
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
      if (this._uploadQueue.length === 0) {
        const resolvers = this._queueDrainResolvers.splice(0);
        resolvers.forEach((resolve) => resolve());
      }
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
    if (!this._active || this._stopped || this._withdrawn) return;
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
    if (!this._active || this._stopping || this._stopped || this._withdrawn) return;
    if (!this._gpsEligible()) return;
    if (typeof navigator === "undefined" || !navigator.geolocation) {
      this._emitState({ gpsState: "unavailable" });
      this._emitEvent("location_unavailable", { reason: "geolocation_api_unavailable" });
      return;
    }

    navigator.geolocation.getCurrentPosition(
      async (position) => {
        if (!this._active || this._stopping || this._stopped || this._withdrawn) return;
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
          if (err?.status === 403) {
            this._stopGpsSampler();
            this._emitState({ gpsState: "denied" });
          } else {
            this._emitState({ gpsState: "error" });
          }
        }
      },
      (geoErr) => {
        if (!this._active || this._stopping || this._stopped || this._withdrawn) return;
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
    const recorder = ms.recorder;
    if (!recorder || recorder.state === "inactive") {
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

  flushAndStop(reason = "submitted") {
    if (this._finalizePromise) {
      return this._finalizePromise;
    }

    this._finalizePromise = (async () => {
      this._active = false;
      this._stopping = true;
      this._stopped = true;
      this._stopGpsSampler();
      this._detachListeners();
      this._emitState({ sessionState: "finalizing" });

      // Stop both recorders cleanly so final ondataavailable chunks are enqueued.
      await Promise.all([this._stopRecorder("video"), this._stopRecorder("audio")]);

      // Drain queued uploads before finalization (bounded timeout).
      const drained = await this._waitForQueueDrain(this.flushTimeoutMs);

      // Always release webcam & microphone hardware immediately.
      this._stopAllTracks();

      const pendingCount = this._uploadQueue.length + (this._queueRunning ? 1 : 0);
      const failedCount = this._failedChunks.length;
      const isIncomplete =
        !drained ||
        pendingCount > 0 ||
        failedCount > 0 ||
        this.state.hasInterruptions ||
        !this.state.recorderAvailable;

      const completionPayload = {
        reason,
        video_chunks_uploaded: this.state.videoChunksUploaded,
        audio_chunks_uploaded: this.state.audioChunksUploaded,
        failed_chunks_count: failedCount,
        pending_chunks_count: pendingCount,
        location_samples_count: this.state.locationSamplesUploaded,
        had_interruptions: this.state.hasInterruptions,
        recorder_unavailable: !this.state.recorderAvailable,
      };

      let ok = true;
      let error = "";
      let summary = null;
      if (typeof this.api?.completeProctoringSession === "function") {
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
        incomplete: isIncomplete,
        summary,
        error,
        ...completionPayload,
      };
    })();

    return this._finalizePromise;
  }

  stop() {
    return this.flushAndStop("unmounted");
  }

  withdraw() {
    this._withdrawn = true;
    this._active = false;
    this._stopping = true;
    this._stopped = true;
    this._stopGpsSampler();
    this._detachListeners();
    this._uploadQueue.splice(0);
    this._stopRecorder("video");
    this._stopRecorder("audio");
    this._stopAllTracks();
    this._emitState({
      sessionState: "withdrawn",
      cameraState: "stopped",
      micState: "stopped",
      gpsState: "stopped",
    });
    return this.getState();
  }
}

export default ProctoringRecorderController;
