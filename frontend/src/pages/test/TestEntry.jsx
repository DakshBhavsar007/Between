import { useEffect, useState } from "react";
import { useNavigate, useSearchParams } from "react-router-dom";
import { testAPI } from "../../lib/api";

const DEFAULT_LOCATION_PURPOSE =
  "Minimum rounded location coordinates are verified before and periodically during the assessment for recruitment eligibility and integrity review by authorized admins. Location verification is not proof of identity and is never automatic evidence of cheating.";
const DEFAULT_LOCATION_ALTERNATIVE =
  "If your device cannot share location or you need an accessibility accommodation, contact support@between.indevs.in before starting the assessment.";
const MAX_ACCEPTABLE_ACCURACY_M = 5000;
const MAX_LOCATION_AGE_MS = 120000;
const MAX_FUTURE_SKEW_MS = 30000;

function formatGeoError(err) {
  if (!err) {
    return "Location could not be obtained. Please enable location services and retry.";
  }
  if (err.code === 1) {
    return "Location permission was denied. Click the lock/site-info icon in your browser address bar, allow Location for this site, and click Retry Location Access.";
  }
  if (err.code === 2) {
    return "Location information is currently unavailable. Check that your device location/Wi-Fi services are turned on and click Retry Location Access.";
  }
  if (err.code === 3) {
    return "Location request timed out. Move to an area with better signal or Wi-Fi and click Retry Location Access.";
  }
  return "Location could not be obtained. Please enable location services and retry.";
}

function validateBrowserCoords(position) {
  const coords = position?.coords;
  if (!coords) {
    return "Browser returned an empty location reading. Please retry.";
  }
  const { latitude, longitude, accuracy } = coords;
  if (
    typeof latitude !== "number" ||
    !Number.isFinite(latitude) ||
    typeof longitude !== "number" ||
    !Number.isFinite(longitude)
  ) {
    return "Browser returned invalid coordinates. Please retry.";
  }
  if (latitude < -90 || latitude > 90 || longitude < -180 || longitude > 180) {
    return "Coordinates are out of valid bounds. Please retry.";
  }
  if (latitude === 0 && longitude === 0) {
    return "Browser returned unusable coordinates (0, 0). Please retry.";
  }
  if (typeof accuracy !== "number" || !Number.isFinite(accuracy) || accuracy <= 0) {
    return "Browser did not report a valid location accuracy value. Please retry.";
  }
  if (accuracy > MAX_ACCEPTABLE_ACCURACY_M) {
    return `Reported location accuracy (±${Math.round(accuracy)}m) is too coarse (maximum allowed ±${MAX_ACCEPTABLE_ACCURACY_M}m). Enable Wi-Fi/location services and retry.`;
  }

  const ts = position?.timestamp;
  if (typeof ts !== "number" || !Number.isFinite(ts) || ts <= 0) {
    return "Browser did not provide a valid location timestamp. Please retry.";
  }
  const ageMs = Date.now() - ts;
  if (ageMs > MAX_LOCATION_AGE_MS) {
    return "Browser returned a stale location reading. Please retry to capture a fresh reading.";
  }
  if (ageMs < -MAX_FUTURE_SKEW_MS) {
    return "Location timestamp appears to be in the future. Check your device clock and retry.";
  }
  return null;
}

export default function TestEntry() {
  const navigate = useNavigate();
  const [searchParams] = useSearchParams();
  const token = searchParams.get("token") || "";

  const [loading, setLoading] = useState(true);
  const [error, setError] = useState("");
  const [data, setData] = useState(null);

  // Three separate explicit consent checkboxes (hydrated from server when returning/refreshing)
  const [cameraConsent, setCameraConsent] = useState(false);
  const [micConsent, setMicConsent] = useState(false);
  const [locationConsent, setLocationConsent] = useState(false);

  const [cameraConsentSaved, setCameraConsentSaved] = useState(false);
  const [micConsentSaved, setMicConsentSaved] = useState(false);
  const [locationConsentSaved, setLocationConsentSaved] = useState(false);

  // Separate Camera/Microphone permission state
  const [cameraGranted, setCameraGranted] = useState(false);
  const [micGranted, setMicGranted] = useState(false);
  const [mediaBusy, setMediaBusy] = useState(false);
  const [mediaError, setMediaError] = useState("");

  // Separate Location permission state
  const [locationStatus, setLocationStatus] = useState("idle"); // idle | saving_consent | requesting | granted | error
  const [locationError, setLocationError] = useState("");
  const [locationSummary, setLocationSummary] = useState(null);

  // Consent withdrawal state
  const [withdrawBusy, setWithdrawBusy] = useState(false);
  const [withdrawMessage, setWithdrawMessage] = useState("");

  const hydrateFromServer = (res) => {
    setData(res);
    const camSaved = Boolean(res?.camera_consent_recorded ?? res?.consent_camera);
    const micSaved = Boolean(res?.microphone_consent_recorded ?? res?.consent_microphone);
    const locSaved = Boolean(res?.location_consent_recorded ?? res?.consent_location);

    setCameraConsent(camSaved);
    setCameraConsentSaved(camSaved);
    setMicConsent(micSaved);
    setMicConsentSaved(micSaved);
    setLocationConsent(locSaved);
    setLocationConsentSaved(locSaved);

    if (res?.location_verified && res?.location_summary) {
      setLocationSummary(res.location_summary);
      setLocationStatus("granted");
    } else if (!res?.location_verified) {
      setLocationSummary(null);
      setLocationStatus("idle");
    }
  };

  useEffect(() => {
    if (!token) {
      setError("Missing test access token. Please verify the URL provided.");
      setLoading(false);
      return;
    }

    // Never trust URL ?is_mock_test=true; all /api/v1/test/* tokens are server-validated recruitment attempts.
    testAPI
      .validateToken(token)
      .then((res) => {
        hydrateFromServer(res);
        setLoading(false);
      })
      .catch((err) => {
        setError(err.message || "Failed to validate test access link.");
        setLoading(false);
      });
  }, [token]);

  const locationMode = data?.location_mode || "required_gps";
  const locationWaived = Boolean(data?.location_waived);
  const requireCamera = data?.require_camera !== false;
  const requireMic = data?.require_microphone !== false;
  const requiresGps = locationMode === "required_gps" && !locationWaived;
  const showsGpsCheck =
    (locationMode === "required_gps" || locationMode === "optional_gps") && !locationWaived;
  const locationPurpose = data?.location_purpose || DEFAULT_LOCATION_PURPOSE;
  const locationAlternative = data?.location_alternative || DEFAULT_LOCATION_ALTERNATIVE;
  const retentionDays = data?.retention_days ?? 30;
  const roundingDecimals = data?.coordinate_rounding_decimals ?? 3;
  const gpsIntervalSeconds = data?.gps_interval_seconds ?? 60;

  const hasAnySavedConsent = cameraConsentSaved || micConsentSaved || locationConsentSaved;

  const requestMediaPermissions = async () => {
    setMediaError("");
    setWithdrawMessage("");
    if ((requireCamera && !cameraConsent) || (requireMic && !micConsent)) {
      setMediaError(
        "Please accept both the continuous camera video recording consent and the continuous microphone audio recording consent before granting device permissions."
      );
      return;
    }
    if (!cameraConsent && !micConsent) {
      setMediaError("Please select at least one camera or microphone consent option first.");
      return;
    }

    setMediaBusy(true);
    try {
      // Persist explicit consent server-side BEFORE calling getUserMedia.
      const needsConsentSave =
        (cameraConsent && !cameraConsentSaved) || (micConsent && !micConsentSaved);
      if (needsConsentSave) {
        const updated = await testAPI.recordProctoringConsent({
          consent_camera: cameraConsent,
          consent_microphone: micConsent,
          consent_recording: cameraConsent || micConsent,
        });
        if (cameraConsent) setCameraConsentSaved(true);
        if (micConsent) setMicConsentSaved(true);
        setData((prev) => ({ ...(prev || {}), ...updated }));
      }

      const stream = await navigator.mediaDevices.getUserMedia({
        video: Boolean(cameraConsent),
        audio: Boolean(micConsent),
      });
      stream.getTracks().forEach((track) => track.stop());
      setCameraGranted(Boolean(cameraConsent));
      setMicGranted(Boolean(micConsent));
    } catch (err) {
      console.error("Camera/microphone check failed", err);
      setCameraGranted(false);
      setMicGranted(false);
      setMediaError(
        err?.message && !String(err.message).includes("Permission")
          ? err.message
          : "Camera and microphone access is required. If permission is denied or revoked, recording is interrupted and logged for human review. Allow both permissions in your browser site settings and try again."
      );
    } finally {
      setMediaBusy(false);
    }
  };

  const requestLocationPermission = async () => {
    setLocationError("");
    setWithdrawMessage("");
    if (!locationConsent) {
      setLocationError(
        "Please review and accept the periodic GPS location collection consent notice before sharing your location."
      );
      return;
    }

    // 1. Record explicit location consent server-side BEFORE invoking browser geolocation.
    if (!locationConsentSaved) {
      setLocationStatus("saving_consent");
      try {
        const updated = await testAPI.recordProctoringConsent({
          consent_location: true,
        });
        setLocationConsentSaved(true);
        setData((prev) => ({ ...(prev || {}), ...updated }));
      } catch (err) {
        setLocationStatus("error");
        setLocationError(
          err?.message || "Could not record location consent on server. Please retry."
        );
        return;
      }
    }

    if (typeof navigator === "undefined" || !navigator.geolocation) {
      setLocationStatus("error");
      setLocationSummary(null);
      setLocationError(
        "Geolocation is not supported or is unavailable in this browser. Switch to a modern browser with location services enabled and retry."
      );
      return;
    }

    // 2. Request a fresh reading (maximumAge: 0 — stale cached positions rejected).
    setLocationStatus("requesting");
    navigator.geolocation.getCurrentPosition(
      async (position) => {
        const validationMsg = validateBrowserCoords(position);
        if (validationMsg) {
          setLocationSummary(null);
          setLocationStatus("error");
          setLocationError(validationMsg);
          return;
        }
        try {
          const updated = await testAPI.submitProctoringLocation({
            latitude: position.coords.latitude,
            longitude: position.coords.longitude,
            accuracy: position.coords.accuracy,
            captured_at: position.timestamp,
          });
          setData((prev) => ({ ...(prev || {}), ...updated }));
          if (updated?.location_verified && updated?.location_summary) {
            setLocationSummary(updated.location_summary);
            setLocationStatus("granted");
            setLocationError("");
          } else {
            setLocationSummary(null);
            setLocationStatus("error");
            setLocationError("Location verification was not accepted by the server. Please retry.");
          }
        } catch (err) {
          setLocationSummary(null);
          setLocationStatus("error");
          setLocationError(err?.message || "Server rejected the location reading. Please retry.");
        }
      },
      (geoErr) => {
        setLocationSummary(null);
        setLocationStatus("error");
        setLocationError(formatGeoError(geoErr));
      },
      {
        enableHighAccuracy: false,
        timeout: 15000,
        maximumAge: 0,
      }
    );
  };

  const handleWithdrawConsent = async () => {
    setWithdrawBusy(true);
    setWithdrawMessage("");
    setMediaError("");
    setLocationError("");
    try {
      const updated = await testAPI.recordProctoringConsent({ withdraw: true });
      setCameraConsent(false);
      setMicConsent(false);
      setLocationConsent(false);
      setCameraConsentSaved(false);
      setMicConsentSaved(false);
      setLocationConsentSaved(false);
      setCameraGranted(false);
      setMicGranted(false);
      setLocationStatus("idle");
      setLocationSummary(null);
      setData((prev) => ({
        ...(prev || {}),
        ...(updated || {}),
        media_consent_recorded: false,
        camera_consent_recorded: false,
        microphone_consent_recorded: false,
        location_consent_recorded: false,
        location_verified: false,
        prerequisites_satisfied: false,
      }));
      setWithdrawMessage(
        "Consent withdrawn. Camera, microphone, and location collection will not run unless you grant consent again."
      );
    } catch (err) {
      setMediaError(err?.message || "Failed to withdraw consent. Please retry.");
    } finally {
      setWithdrawBusy(false);
    }
  };

  const cameraReady = !requireCamera || (cameraConsent && cameraConsentSaved && cameraGranted);
  const micReady = !requireMic || (micConsent && micConsentSaved && micGranted);
  const mediaReady = cameraReady && micReady;
  const serverPrereqsOk = Boolean(data?.prerequisites_satisfied);
  const locationReady = !requiresGps || (locationConsentSaved && locationStatus === "granted");
  const canStart = mediaReady && locationReady && serverPrereqsOk;

  const handleStart = () => {
    if (!mediaReady) {
      setMediaError(
        "Camera and microphone recording consents and live device permissions are required to start this assessment."
      );
      return;
    }
    if (requiresGps && (!locationConsentSaved || locationStatus !== "granted")) {
      setLocationError(
        "Location verification is required for this round. Accept the notice and grant location access to continue."
      );
      return;
    }
    if (!serverPrereqsOk) {
      setLocationError("Server verification prerequisites are not yet complete. Please retry.");
      return;
    }
    navigate(`/test/${data.round_type}?token=${encodeURIComponent(token)}`);
  };

  if (loading) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-gray-50 p-5">
        <div className="flex flex-col items-center gap-3">
          <div className="h-10 w-10 animate-spin rounded-full border-4 border-blue-600 border-t-transparent" />
          <span className="text-sm text-gray-500 font-medium">Validating secure test link...</span>
        </div>
      </div>
    );
  }

  if (error) {
    return (
      <div className="flex min-h-screen items-center justify-center bg-gray-50 p-5">
        <div className="w-full max-w-md rounded-2xl border border-red-100 bg-white p-8 text-center shadow-lg">
          <svg className="mx-auto h-12 w-12 text-red-500" fill="none" viewBox="0 0 24 24" stroke="currentColor">
            <path strokeLinecap="round" strokeLinejoin="round" strokeWidth={2} d="M12 9v2m0 4h.01m-6.938 4h13.856c1.54 0 2.502-1.667 1.732-3L13.732 4c-.77-1.333-2.694-1.333-3.464 0L3.34 16c-.77 1.333.192 3 1.732 3z" />
          </svg>
          <h2 className="mt-4 font-semibold text-lg text-gray-900">Verification Error</h2>
          <p className="mt-2 text-sm text-gray-600">{error}</p>
        </div>
      </div>
    );
  }

  const reportedAccuracy =
    typeof locationSummary?.accuracy_m === "number" && locationSummary.accuracy_m > 0
      ? Math.round(locationSummary.accuracy_m)
      : null;

  return (
    <div className="flex min-h-screen items-center justify-center bg-gray-50 p-5 font-sans">
      <div className="w-full max-w-2xl rounded-2xl border border-gray-200 bg-white p-8 shadow-xl">
        <div className="text-center">
          <div className="w-12 h-12 mx-auto rounded-2xl bg-gray-900 p-2 flex items-center justify-center shadow-md">
            <svg viewBox="0 0 100 100" className="w-full h-full" fill="none" xmlns="http://www.w3.org/2000/svg">
              <defs>
                <linearGradient id="logo-grad-testentry" x1="0%" y1="100%" x2="100%" y2="0%">
                  <stop offset="0%" stopColor="#38bdf8" />
                  <stop offset="100%" stopColor="#2563eb" />
                </linearGradient>
              </defs>
              <line x1="32" y1="68" x2="68" y2="32" stroke="url(#logo-grad-testentry)" strokeWidth="14" strokeLinecap="round" />
              <circle cx="32" cy="68" r="16" fill="#38bdf8" />
              <circle cx="68" cy="32" r="24" fill="#2563eb" />
            </svg>
          </div>
          <h1 className="mt-4 text-2xl font-bold tracking-tight text-gray-900">Between Assessment Portal</h1>
          <p className="mt-1 text-sm text-gray-500">Secure proctored testing environment</p>
        </div>

        <div className="mt-8 rounded-xl border border-gray-100 bg-gray-50/50 p-5">
          <div className="grid grid-cols-2 gap-4 text-sm">
            <div>
              <span className="block text-xs font-semibold text-gray-400 uppercase">Candidate Name</span>
              <span className="mt-0.5 block font-medium text-gray-800">{data.candidate_name}</span>
            </div>
            <div>
              <span className="block text-xs font-semibold text-gray-400 uppercase">Company</span>
              <span className="mt-0.5 block font-medium text-gray-800">{data.company_name}</span>
            </div>
            <div className="col-span-2 border-t border-gray-100 pt-3">
              <span className="block text-xs font-semibold text-gray-400 uppercase">Job Profile</span>
              <span className="mt-0.5 block font-semibold text-blue-600">{data.job_title}</span>
            </div>
          </div>
        </div>

        {/* Continuous Recording & Privacy Disclosure */}
        <div className="mt-6">
          <h3 className="font-semibold text-gray-900 text-sm">Proctoring Disclosure &amp; Important Instructions</h3>
          <ul className="mt-2.5 space-y-2 text-xs text-gray-600 list-disc pl-5 leading-relaxed">
            <li>
              <strong>Continuous webcam video &amp; microphone audio recording:</strong> When
              consented, your camera video and microphone audio are recorded continuously as
              separate streams during the assessment and uploaded in chunks to secure private
              storage for authorized recruiter/admin review.
            </li>
            <li>
              <strong>Periodic GPS collection:</strong> During the assessment (when enabled and
              consented), approximate location is checked periodically (every ~{gpsIntervalSeconds}s).
            </li>
            <li>
              <strong>Stops automatically when finished:</strong> All video recording, audio
              recording, and GPS sampling stop immediately when you submit, time expires, the
              session is terminated, or you leave the assessment. Nothing is recorded afterward.
            </li>
            <li>
              <strong>Access &amp; retention:</strong> Recordings, location coordinates, and consent
              metadata are restricted to authorized reviewers/admins and subject to a{" "}
              <strong>{retentionDays}-day</strong> retention policy (scheduled for removal or
              anonymization once the cleanup job runs; assessment scores remain separate).
            </li>
            <li>
              <strong>Denied or revoked permissions:</strong> If camera, microphone, or required
              location permission is denied or revoked, entry may be blocked or the interruption is
              logged honestly for human review. Browser limitations (such as missing{" "}
              <code>MediaRecorder</code> support, network drops, or coarse Wi-Fi location estimates)
              may cause incomplete capture. Review signals and location checks are{" "}
              <strong>not proof of identity</strong> and are{" "}
              <strong>never treated as automatic evidence of cheating</strong>.
            </li>
          </ul>
        </div>

        {/* Separate Section 1: Camera & Microphone Consents (A & B) & Device Check */}
        <div className="mt-6 rounded-xl border border-blue-100 bg-blue-50/30 p-5 space-y-3">
          <h3 className="text-xs font-bold text-blue-800 uppercase tracking-wider">
            1. Camera &amp; Microphone Check
          </h3>

          <label
            htmlFor="consent-camera"
            className="flex items-start gap-2.5 text-xs text-gray-700 cursor-pointer"
          >
            <input
              id="consent-camera"
              type="checkbox"
              aria-label="Consent to continuous camera video recording"
              checked={cameraConsent}
              disabled={cameraConsentSaved}
              onChange={(e) => setCameraConsent(e.target.checked)}
              className="mt-0.5 h-4 w-4 rounded border-gray-300 text-blue-600"
            />
            <span>
              <strong>A. Camera (continuous video recording):</strong> I consent to continuous
              webcam video recording stored privately for authorized reviewers/admins during this
              assessment only, subject to a {retentionDays}-day retention policy. Recording stops
              when the assessment ends or is terminated.
            </span>
          </label>

          <label
            htmlFor="consent-microphone"
            className="flex items-start gap-2.5 text-xs text-gray-700 cursor-pointer"
          >
            <input
              id="consent-microphone"
              type="checkbox"
              aria-label="Consent to continuous microphone audio recording"
              checked={micConsent}
              disabled={micConsentSaved}
              onChange={(e) => setMicConsent(e.target.checked)}
              className="mt-0.5 h-4 w-4 rounded border-gray-300 text-blue-600"
            />
            <span>
              <strong>B. Microphone (continuous audio recording):</strong> I consent to continuous
              microphone audio recording stored privately for authorized reviewers/admins during
              this assessment only, subject to a {retentionDays}-day retention policy. Recording
              stops when the assessment ends or is terminated.
            </span>
          </label>

          <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
            <div className="flex gap-4">
              <div className="flex items-center gap-1.5 text-xs font-medium">
                <span className={`h-2 w-2 rounded-full ${cameraGranted ? "bg-green-500" : "bg-gray-300"}`} />
                Camera
              </div>
              <div className="flex items-center gap-1.5 text-xs font-medium">
                <span className={`h-2 w-2 rounded-full ${micGranted ? "bg-green-500" : "bg-gray-300"}`} />
                Microphone
              </div>
            </div>

            {!mediaReady && (
              <button
                type="button"
                onClick={requestMediaPermissions}
                disabled={
                  (requireCamera && !cameraConsent) ||
                  (requireMic && !micConsent) ||
                  mediaBusy
                }
                className="rounded-lg bg-blue-600 px-4 py-2 text-xs font-semibold text-white hover:bg-blue-700 shadow-sm disabled:opacity-40"
              >
                {mediaBusy ? "Saving..." : "Allow Camera & Microphone"}
              </button>
            )}
          </div>

          {mediaError && (
            <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
              {mediaError}
            </div>
          )}
        </div>

        {/* Separate Section 2: Periodic GPS Location Verification Consent (C) & Permission */}
        {showsGpsCheck && (
          <div className="mt-4 rounded-xl border border-indigo-100 bg-indigo-50/30 p-5 space-y-3">
            <div className="flex items-center justify-between gap-2">
              <h3 className="text-xs font-bold text-indigo-900 uppercase tracking-wider">
                2. Location Verification {requiresGps ? "(Required)" : "(Optional)"}
              </h3>
              <span
                className={`rounded-full px-2.5 py-0.5 text-[10px] font-bold uppercase ${
                  locationStatus === "granted"
                    ? "bg-green-100 text-green-700"
                    : requiresGps
                    ? "bg-amber-100 text-amber-800"
                    : "bg-gray-100 text-gray-600"
                }`}
              >
                {locationStatus === "granted"
                  ? "Verified"
                  : locationStatus === "requesting" || locationStatus === "saving_consent"
                  ? "Checking..."
                  : requiresGps
                  ? "Required"
                  : "Optional"}
              </span>
            </div>

            <p className="text-xs text-gray-700 leading-relaxed">
              <strong>Why location is requested:</strong> {locationPurpose} Coordinates are rounded to{" "}
              <strong>{roundingDecimals} decimal places</strong> (approximately a{" "}
              <strong>111m latitude-grid resolution</strong>). Browser location may use Wi-Fi or
              network estimates and is <strong>not guaranteed to be precise GPS</strong>. Under our{" "}
              <strong>{retentionDays}-day retention policy</strong>, location coordinates are cleared
              and consent metadata is anonymized once the cleanup job runs (assessment scores remain
              separate). Access is restricted to authorized admins/reviewers, is{" "}
              <strong>not proof of identity</strong>, and is{" "}
              <strong>never treated as automatic evidence of cheating</strong>.
            </p>
            <p className="text-[11px] text-gray-500">{locationAlternative}</p>

            <label
              htmlFor="consent-location"
              className="flex items-start gap-2.5 text-xs text-gray-700 cursor-pointer"
            >
              <input
                id="consent-location"
                type="checkbox"
                aria-label="Consent to periodic GPS location collection"
                checked={locationConsent}
                disabled={locationConsentSaved}
                onChange={(e) => setLocationConsent(e.target.checked)}
                className="mt-0.5 h-4 w-4 rounded border-gray-300 text-indigo-600"
              />
              <span>
                <strong>C. Periodic GPS location collection:</strong> I understand why location is
                collected, its rounding and browser accuracy limitations, and consent to an initial
                location check plus periodic location sampling during this assessment (stopping when
                the assessment ends or is terminated).
              </span>
            </label>

            <div className="flex flex-wrap items-center justify-between gap-3 pt-1">
              <div className="flex items-center gap-1.5 text-xs font-medium">
                <span
                  className={`h-2 w-2 rounded-full ${
                    locationStatus === "granted"
                      ? "bg-green-500"
                      : locationStatus === "error"
                      ? "bg-red-500"
                      : "bg-gray-300"
                  }`}
                />
                {locationStatus === "granted" && reportedAccuracy !== null
                  ? `Location verified (reported accuracy ±${reportedAccuracy}m)`
                  : locationStatus === "granted"
                  ? "Location verified"
                  : locationStatus === "saving_consent"
                  ? "Recording consent..."
                  : locationStatus === "requesting"
                  ? "Requesting fresh browser location..."
                  : "Location not verified yet"}
              </div>

              {locationStatus !== "granted" && (
                <button
                  type="button"
                  onClick={requestLocationPermission}
                  disabled={
                    !locationConsent ||
                    locationStatus === "requesting" ||
                    locationStatus === "saving_consent"
                  }
                  className="rounded-lg bg-indigo-600 px-4 py-2 text-xs font-semibold text-white hover:bg-indigo-700 shadow-sm disabled:opacity-40"
                >
                  {locationStatus === "error" ? "Retry Location Access" : "Allow Location Access"}
                </button>
              )}
            </div>

            {locationError && (
              <div role="alert" className="rounded-lg border border-red-200 bg-red-50 px-3 py-2 text-xs text-red-700">
                {locationError}
              </div>
            )}
          </div>
        )}

        {locationWaived && (
          <div className="mt-4 rounded-xl border border-emerald-200 bg-emerald-50 p-4 text-xs text-emerald-800">
            An authorized accommodation waiving location verification is active for this round.
          </div>
        )}

        {locationMode === "coarse_ip" && !locationWaived && (
          <div className="mt-4 rounded-xl border border-gray-200 bg-gray-50 p-4 text-xs text-gray-600">
            This round uses approximate IP region verification only. Browser geolocation is not
            requested. Location metadata is never proof of identity or automatic evidence of cheating.
          </div>
        )}

        {hasAnySavedConsent && (
          <div className="mt-4 flex flex-wrap items-center justify-between gap-2 rounded-xl border border-gray-200 bg-gray-50 px-4 py-3">
            <span className="text-[11px] text-gray-600">
              Changed your mind? You can withdraw saved proctoring consents before starting.
            </span>
            <button
              type="button"
              onClick={handleWithdrawConsent}
              disabled={withdrawBusy}
              className="rounded-lg border border-red-200 bg-white px-3 py-1.5 text-[11px] font-semibold text-red-700 hover:bg-red-50 disabled:opacity-50"
            >
              {withdrawBusy ? "Withdrawing..." : "Withdraw Consent"}
            </button>
          </div>
        )}

        {withdrawMessage && (
          <div role="status" className="mt-3 rounded-lg border border-amber-200 bg-amber-50 px-3 py-2 text-xs text-amber-800">
            {withdrawMessage}
          </div>
        )}

        <div className="mt-8 flex gap-3">
          <button
            type="button"
            onClick={handleStart}
            disabled={!canStart}
            className="flex-1 rounded-xl bg-blue-600 py-3 text-sm font-semibold text-white shadow-md hover:bg-blue-700 transition disabled:opacity-40"
          >
            Start Round {data.round_number} · {data.round_name} →
          </button>
        </div>
      </div>
    </div>
  );
}
