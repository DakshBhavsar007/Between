import { useEffect, useRef, useState } from "react";
import { testAPI } from "../../lib/api";
import { ProctoringRecorderController } from "../../lib/proctoringRecorder";

function badgeTone(state) {
  if (state === "recording" || state === "active") return "bg-emerald-100 text-emerald-700";
  if (state === "interrupted" || state === "error") return "bg-amber-100 text-amber-700";
  if (state === "disconnected" || state === "blocked" || state === "denied" || state === "unavailable") {
    return "bg-red-100 text-red-700";
  }
  return "bg-gray-100 text-gray-500";
}

function shortStateLabel(prefix, state, extra = "") {
  const map = {
    recording: "Rec",
    active: extra ? `On (${extra})` : "On",
    interrupted: "Int.",
    disconnected: "Disc.",
    blocked: "Blocked",
    denied: "Denied",
    unavailable: "Unavail",
    error: "Err",
    stopped: "Stopped",
    idle: "Idle",
    off: "Off",
  };
  return `${prefix}: ${map[state] || state}`;
}

export function ProctoringCamera({ recorderRef = null, proctoringContext = null }) {
  const videoRef = useRef(null);
  const canvasRef = useRef(null);
  const containerRef = useRef(null);
  const controllerRef = useRef(null);
  const statusRef = useRef("loading");
  const [pos, setPos] = useState(() => ({ x: Math.max(12, window.innerWidth - 280), y: 88 }));
  const [dragging, setDragging] = useState(false);
  const dragOffset = useRef({ x: 0, y: 0 });
  const [minimized, setMinimized] = useState(false);
  const [status, setStatus] = useState("loading");
  const [streamReady, setStreamReady] = useState(false);
  const [micPermissionBlocked, setMicPermissionBlocked] = useState(false);
  const [recState, setRecState] = useState(null);

  const hasContext = Boolean(proctoringContext);
  const cameraConsented = hasContext
    ? Boolean(proctoringContext.camera_consent_recorded ?? proctoringContext.consent_camera)
    : false;
  const micConsented = hasContext
    ? Boolean(proctoringContext.microphone_consent_recorded ?? proctoringContext.consent_microphone)
    : false;
  const locationConsented = hasContext
    ? Boolean(proctoringContext.location_consent_recorded ?? proctoringContext.consent_location)
    : false;
  const locationMode = proctoringContext?.location_mode || "required_gps";
  const chunkSeconds = Number(proctoringContext?.chunk_seconds) || 30;
  const gpsIntervalSeconds = Number(proctoringContext?.gps_interval_seconds) || 60;
  const shouldRecord = hasContext && (cameraConsented || micConsented || locationConsented);

  useEffect(() => {
    statusRef.current = status;
  }, [status]);

  // Camera/microphone setup & continuous recording controller lifecycle
  useEffect(() => {
    let cancelled = false;
    let videoStream = null;
    let audioStream = null;
    let controller = null;
    let handle = null;

    const shouldRequestVideo = !hasContext || cameraConsented;

    (async () => {
      // Acquire video stream immediately (keeps bare <ProctoringCamera /> tests synchronous on first reject).
      if (shouldRequestVideo) {
        try {
          videoStream = await navigator.mediaDevices.getUserMedia({
            video: { width: 320, height: 240, facingMode: "user" },
            audio: false,
          });
          if (cancelled) {
            videoStream.getTracks?.().forEach((t) => t.stop());
            return;
          }
          if (videoRef.current) {
            videoRef.current.srcObject = videoStream;
            await videoRef.current.play?.();
            if (!cancelled) setStreamReady(true);
          }
        } catch (err) {
          if (cancelled) return;
          console.error("Camera access failed", err);
          setStatus("blocked");
          // Log block violation once (never bypass via client URL params)
          try {
            testAPI.saveProctoringFlag("camera_blocked", "");
          } catch (e) {
            console.error(e);
          }
          try {
            Promise.resolve(
              testAPI.recordProctoringEvent?.({
                event_type: "camera_permission_denied",
                severity: "medium",
                occurred_at: new Date().toISOString(),
                details: { reason: err?.name || "camera_access_failed" },
              })
            ).catch(() => {});
          } catch {
            // optional event endpoint
          }
        }
      } else if (!cancelled) {
        setStatus("off");
      }

      if (cancelled) {
        videoStream?.getTracks?.().forEach((t) => t.stop());
        return;
      }

      // Acquire separate audio stream when microphone consent is active.
      if (shouldRecord && micConsented) {
        try {
          audioStream = await navigator.mediaDevices.getUserMedia({
            video: false,
            audio: true,
          });
          if (cancelled) {
            audioStream.getTracks?.().forEach((t) => t.stop());
            return;
          }
          setMicPermissionBlocked(false);
        } catch (err) {
          if (cancelled) return;
          console.error("Microphone access failed", err);
          setMicPermissionBlocked(true);
          try {
            Promise.resolve(
              testAPI.recordProctoringEvent?.({
                event_type: "mic_disconnected",
                severity: "medium",
                occurred_at: new Date().toISOString(),
                details: { reason: err?.name || "microphone_access_failed" },
              })
            ).catch(() => {});
          } catch {
            // optional event endpoint
          }
        }
      }

      if (cancelled) {
        videoStream?.getTracks?.().forEach((t) => t.stop());
        audioStream?.getTracks?.().forEach((t) => t.stop());
        return;
      }

      // Start continuous separate-track recorder only when server-validated context consents are present.
      if (shouldRecord) {
        controller = new ProctoringRecorderController({
          api: testAPI,
          chunkSeconds,
          gpsIntervalSeconds,
          locationMode,
          consents: {
            camera: cameraConsented,
            microphone: micConsented,
            location: locationConsented,
          },
          onStateChange: (next) => {
            if (!cancelled) setRecState(next);
          },
        });
        controllerRef.current = controller;
        handle = {
          flushAndStop: (reason = "submitted") => controller.flushAndStop(reason),
          retryFailedChunks: () => controller.retryFailedChunks(),
          getState: () => controller.getState(),
        };
        if (recorderRef) {
          recorderRef.current = handle;
        }
        setRecState(controller.getState());
        await controller.start({ videoStream, audioStream });
      }
    })();

    return () => {
      cancelled = true;
      if (recorderRef && handle && recorderRef.current === handle) {
        recorderRef.current = null;
      }
      if (controller) {
        controller.stop().catch(() => {});
        if (controllerRef.current === controller) {
          controllerRef.current = null;
        }
      }
      videoStream?.getTracks?.().forEach((t) => t.stop());
      audioStream?.getTracks?.().forEach((t) => t.stop());
    };
  }, [
    hasContext,
    shouldRecord,
    cameraConsented,
    micConsented,
    locationConsented,
    locationMode,
    chunkSeconds,
    gpsIntervalSeconds,
    recorderRef,
  ]);

  // Proctoring: Tab switch visibility check
  useEffect(() => {
    const handleVisibility = () => {
      if (document.hidden) {
        try {
          testAPI.saveProctoringFlag("tab_switch", "");
        } catch (e) {
          console.error(e);
        }
        try {
          Promise.resolve(
            testAPI.recordProctoringEvent?.({
              event_type: "tab_switch",
              severity: "low",
              occurred_at: new Date().toISOString(),
              details: { source: "visibilitychange" },
            })
          ).catch(() => {});
        } catch {
          // optional event endpoint
        }
      }
    };
    document.addEventListener("visibilitychange", handleVisibility);
    return () => {
      document.removeEventListener("visibilitychange", handleVisibility);
    };
  }, []);

  // Human / face detection (FaceDetector when available, motion / presence fallback)
  useEffect(() => {
    if (!streamReady) return;
    const video = videoRef.current;
    const canvas = canvasRef.current;
    if (!video || !canvas) return;
    const ctx = canvas.getContext("2d", { willReadFrequently: true });
    if (!ctx) return;
    const FD = typeof window !== "undefined" ? window.FaceDetector : undefined;
    const detector = FD ? new FD({ fastMode: true }) : null;
    let prev = null;
    let cancelled = false;
    let missingStreak = 0;

    const tick = async () => {
      if (cancelled || video.readyState < 2) {
        if (!cancelled) requestAnimationFrame(tick);
        return;
      }
      try {
        let isDetected = false;
        if (detector) {
          const faces = await detector.detect(video);
          isDetected = faces.length > 0;
          setStatus(isDetected ? "detected" : "missing");
        } else {
          canvas.width = 64;
          canvas.height = 48;
          ctx.drawImage(video, 0, 0, 64, 48);
          const cur = ctx.getImageData(0, 0, 64, 48);
          if (prev) {
            let diff = 0;
            for (let i = 0; i < cur.data.length; i += 16) {
              diff += Math.abs(cur.data[i] - prev.data[i]);
            }
            let bright = 0;
            for (let i = 0; i < cur.data.length; i += 16) bright += cur.data[i];
            const avgBright = bright / (cur.data.length / 16);
            isDetected = avgBright > 25 && diff > 50;
            setStatus(isDetected ? "detected" : "missing");
          }
          prev = cur;
        }

        if (!isDetected && statusRef.current !== "blocked") {
          missingStreak++;
          if (missingStreak === 5) {
            const fullCanvas = document.createElement("canvas");
            fullCanvas.width = video.videoWidth;
            fullCanvas.height = video.videoHeight;
            fullCanvas.getContext("2d")?.drawImage(video, 0, 0);
            const screenshot = fullCanvas.toDataURL("image/jpeg", 0.5);

            testAPI.saveProctoringFlag("no_face", screenshot).catch(console.error);
          }
        } else {
          missingStreak = 0;
        }
      } catch {
        // ignore frame errors
      }
      setTimeout(() => {
        if (!cancelled) requestAnimationFrame(tick);
      }, 800);
    };
    tick();
    return () => {
      cancelled = true;
    };
  }, [streamReady]);

  // Drag handlers
  useEffect(() => {
    if (!dragging) return;
    const onMove = (e) => {
      const w = containerRef.current?.offsetWidth ?? 260;
      const h = containerRef.current?.offsetHeight ?? 200;
      const x = Math.min(Math.max(0, e.clientX - dragOffset.current.x), window.innerWidth - w);
      const y = Math.min(Math.max(0, e.clientY - dragOffset.current.y), window.innerHeight - h);
      setPos({ x, y });
    };
    const onUp = () => setDragging(false);
    window.addEventListener("mousemove", onMove);
    window.addEventListener("mouseup", onUp);
    return () => {
      window.removeEventListener("mousemove", onMove);
      window.removeEventListener("mouseup", onUp);
    };
  }, [dragging]);

  const startDrag = (e) => {
    const rect = containerRef.current.getBoundingClientRect();
    dragOffset.current = { x: e.clientX - rect.left, y: e.clientY - rect.top };
    setDragging(true);
  };

  const statusMeta = {
    loading: { label: "Initializing", dot: "bg-gray-400" },
    detected: { label: "Human detected", dot: "bg-green-500" },
    missing: { label: "No face in frame", dot: "bg-amber-500" },
    error: { label: "Camera error", dot: "bg-red-500" },
    blocked: { label: "Camera blocked", dot: "bg-red-500" },
    off: { label: "Camera off", dot: "bg-gray-400" },
  }[status] || { label: "Initializing", dot: "bg-gray-400" };

  const effectiveCamState =
    status === "blocked" ? "blocked" : recState ? recState.cameraState : status === "off" ? "off" : "idle";
  const effectiveMicState = micPermissionBlocked
    ? "blocked"
    : recState
    ? recState.micState
    : micConsented
    ? "idle"
    : "off";
  const effectiveGpsState = recState ? recState.gpsState : locationConsented ? "idle" : "off";
  const isActivelyRecording =
    status !== "blocked" &&
    (recState ? recState.cameraState === "recording" || recState.micState === "recording" : streamReady);
  const recorderUnavailable = Boolean(recState && !recState.recorderAvailable && shouldRecord);
  const pendingUploads = recState?.pendingUploads ?? 0;
  const failedUploads = recState?.failedUploads ?? 0;

  return (
    <div
      ref={containerRef}
      className="fixed z-50 select-none"
      style={{
        left: pos.x,
        top: pos.y,
        width: minimized ? 210 : 272,
        boxShadow: "0 10px 25px -5px rgba(0, 0, 0, 0.1), 0 8px 10px -6px rgba(0, 0, 0, 0.1)",
        transition: dragging ? "none" : "width 180ms ease",
      }}
    >
      <div className="overflow-hidden rounded-2xl border border-gray-200 bg-white">
        <div
          onMouseDown={startDrag}
          className="flex cursor-grab items-center justify-between gap-2 border-b border-gray-200 bg-white px-3 py-2 active:cursor-grabbing"
        >
          <div className="flex items-center gap-2 min-w-0">
            <span className={`h-2 w-2 shrink-0 rounded-full ${statusMeta.dot} ${status === "detected" ? "animate-pulse" : ""}`} />
            <span className="text-[11px] font-medium text-gray-800">Proctor</span>
            <span className="truncate text-[11px] text-gray-500">· {statusMeta.label}</span>
          </div>
          <button
            type="button"
            onClick={() => setMinimized((m) => !m)}
            className="grid h-6 w-6 shrink-0 place-items-center rounded-full text-gray-400 hover:bg-gray-100"
            aria-label={minimized ? "Expand camera" : "Minimize camera"}
          >
            <svg width="14" height="14" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2">
              {minimized ? <path d="M5 12h14" /> : <path d="M6 9l6 6 6-6" />}
            </svg>
          </button>
        </div>

        {!minimized && (
          <div className="relative aspect-[4/3] bg-black">
            {status !== "blocked" && status !== "off" ? (
              <video
                ref={videoRef}
                className="h-full w-full scale-x-[-1] object-cover"
                muted
                playsInline
              />
            ) : (
              <div className="flex h-full w-full flex-col items-center justify-center p-3 text-center bg-gray-900 text-white">
                <svg width="24" height="24" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2" className="text-red-500 mb-2">
                  <path d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
                </svg>
                <div className="text-[11px] font-medium">
                  {status === "off" ? "Camera Consent Not Active" : "Camera Access Blocked"}
                </div>
                <div className="text-[9px] text-gray-400 mt-1">
                  {status === "off"
                    ? "Video recording is disabled for this session."
                    : "Please enable webcam to continue the assessment."}
                </div>
              </div>
            )}
            <canvas ref={canvasRef} className="hidden" />
            <div className="pointer-events-none absolute inset-3">
              {["tl", "tr", "bl", "br"].map((c) => (
                <span
                  key={c}
                  className={`absolute h-4 w-4 border-blue-500 ${
                    c === "tl"
                      ? "left-0 top-0 border-l-2 border-t-2"
                      : c === "tr"
                      ? "right-0 top-0 border-r-2 border-t-2"
                      : c === "bl"
                      ? "bottom-0 left-0 border-b-2 border-l-2"
                      : "bottom-0 right-0 border-b-2 border-r-2"
                  }`}
                />
              ))}
            </div>
            {isActivelyRecording && (
              <div className="absolute bottom-2 left-2 flex items-center gap-1.5 rounded-full bg-black/60 px-2 py-0.5 text-[10px] font-medium text-white backdrop-blur">
                <span className="h-1.5 w-1.5 animate-pulse rounded-full bg-red-500" /> REC
              </div>
            )}
            {status !== "blocked" && recState?.hasInterruptions && (
              <div className="absolute bottom-2 right-2 rounded-full bg-amber-500/90 px-2 py-0.5 text-[9px] font-semibold text-white">
                Interrupted
              </div>
            )}
          </div>
        )}

        {/* Honest Live Recording & Upload Status Badges */}
        {hasContext && (
          <div className="border-t border-gray-100 bg-gray-50/80 px-2.5 py-2 space-y-1.5">
            <div className="flex flex-wrap gap-1">
              <span className={`rounded-full px-1.5 py-0.5 text-[9px] font-semibold ${badgeTone(effectiveCamState)}`}>
                {shortStateLabel("Cam", effectiveCamState)}
              </span>
              <span className={`rounded-full px-1.5 py-0.5 text-[9px] font-semibold ${badgeTone(effectiveMicState)}`}>
                {shortStateLabel("Mic", effectiveMicState)}
              </span>
              <span className={`rounded-full px-1.5 py-0.5 text-[9px] font-semibold ${badgeTone(effectiveGpsState)}`}>
                {shortStateLabel("GPS", effectiveGpsState, recState?.locationSamplesUploaded || "")}
              </span>
            </div>

            {recorderUnavailable && (
              <div role="status" className="rounded bg-amber-50 border border-amber-200 px-2 py-1 text-[9px] text-amber-800 font-medium">
                MediaRecorder unavailable in this browser — continuous media capture is limited.
              </div>
            )}

            {pendingUploads > 0 && (
              <div className="text-[9px] text-gray-600 font-medium">
                Pending uploads: {pendingUploads}
              </div>
            )}

            {failedUploads > 0 && (
              <div className="flex items-center justify-between gap-2 rounded bg-red-50 border border-red-200 px-2 py-1">
                <span className="text-[9px] text-red-700 font-semibold">
                  {failedUploads} upload{failedUploads > 1 ? "s" : ""} failed
                </span>
                <button
                  type="button"
                  onClick={() => controllerRef.current?.retryFailedChunks()}
                  className="rounded bg-red-600 px-2 py-0.5 text-[9px] font-bold text-white hover:bg-red-700"
                >
                  Retry
                </button>
              </div>
            )}

            {recState && !recState.networkOnline && (
              <div className="text-[9px] text-amber-700 font-semibold">
                Offline — chunks queued for retry
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}
