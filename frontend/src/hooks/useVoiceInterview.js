import { useState, useRef, useCallback, useEffect } from "react";
import { testAPI } from "../lib/api";

const VOICE_MIME_CANDIDATES = [
  "audio/webm;codecs=opus",
  "audio/webm",
  "audio/mp4",
];

function pickVoiceMimeType() {
  const MR = typeof MediaRecorder !== "undefined" ? MediaRecorder : null;
  if (!MR) return "";
  if (typeof MR.isTypeSupported !== "function") {
    return VOICE_MIME_CANDIDATES[0];
  }
  for (const mime of VOICE_MIME_CANDIDATES) {
    try {
      if (MR.isTypeSupported(mime)) return mime;
    } catch {
      // ignore unsupported probe errors
    }
  }
  return "";
}

export function useVoiceInterview({ token, onTranscriptReady, micConsented = false }) {
  const [phase, setPhase] = useState("idle");
  // "idle" | "ai_speaking" | "recording" | "transcribing" | "complete"
  const [liveTranscript, setLiveTranscript] = useState("");

  const mediaRecorderRef = useRef(null);
  const chunksRef = useRef([]);
  const audioStreamRef = useRef(null);
  const silenceIntervalRef = useRef(null);
  const hasSubmittedRef = useRef(false);
  const abortedRef = useRef(false);
  const silenceContextRef = useRef(null);
  const recognitionRef = useRef(null);
  const liveTranscriptRef = useRef("");

  const cleanupCaptureResources = useCallback(() => {
    if (recognitionRef.current) {
      try { recognitionRef.current.stop(); } catch { /* ignore */ }
      recognitionRef.current = null;
    }
    if (silenceIntervalRef.current) {
      clearInterval(silenceIntervalRef.current);
      silenceIntervalRef.current = null;
    }
    if (silenceContextRef.current) {
      silenceContextRef.current.close().catch(() => {});
      silenceContextRef.current = null;
    }
    if (audioStreamRef.current) {
      audioStreamRef.current.getTracks().forEach((track) => track.stop());
      audioStreamRef.current = null;
    }
  }, []);

  const stopAll = useCallback(() => {
    abortedRef.current = true;
    hasSubmittedRef.current = true;
    if (typeof window !== "undefined" && "speechSynthesis" in window) {
      try { window.speechSynthesis.cancel(); } catch { /* ignore */ }
    }
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      try { mediaRecorderRef.current.stop(); } catch { /* ignore */ }
    }
    mediaRecorderRef.current = null;
    cleanupCaptureResources();
    setPhase("idle");
  }, [cleanupCaptureResources]);

  useEffect(() => {
    return () => {
      stopAll();
    };
  }, [stopAll]);

  // Speak text with natural speech settings
  const speakText = useCallback((text, onDone) => {
    if (typeof window === "undefined" || !("speechSynthesis" in window)) {
      setPhase("idle");
      onDone?.();
      return;
    }

    setPhase("ai_speaking");
    window.speechSynthesis.cancel();

    const utterance = new SpeechSynthesisUtterance(text);
    utterance.rate = 0.90; // Natural, conversational speed
    utterance.pitch = 1.0;

    // Attempt to use a natural English voice if available
    const voices = window.speechSynthesis.getVoices();
    const preferredVoice = voices.find(
      (v) => v.name.includes("Google") && v.lang.startsWith("en")
    ) || voices.find(
      (v) => v.lang.startsWith("en")
    ) || voices[0];

    if (preferredVoice) {
      utterance.voice = preferredVoice;
    }

    utterance.onend = () => {
      setPhase("idle");
      onDone?.();
    };

    utterance.onerror = () => {
      setPhase("idle");
      onDone?.();
    };

    window.speechSynthesis.speak(utterance);
  }, []);

  // Start recording microphone (gated strictly on micConsented)
  const startRecording = useCallback(async () => {
    if (!micConsented) {
      console.warn("Voice interview recording skipped: microphone consent not granted.");
      setPhase("idle");
      return;
    }

    try {
      liveTranscriptRef.current = "";
      hasSubmittedRef.current = false;
      abortedRef.current = false;
      setLiveTranscript("");

      // High sensitivity audio constraints with noise suppression & gain control
      const stream = await navigator.mediaDevices.getUserMedia({
        audio: {
          echoCancellation: true,
          noiseSuppression: true,
          autoGainControl: true,
          channelCount: 1,
          sampleRate: 48000,
        },
      });

      if (abortedRef.current) {
        stream.getTracks().forEach((track) => track.stop());
        return;
      }

      audioStreamRef.current = stream;

      const mimeType = pickVoiceMimeType();
      let recorder;
      try {
        recorder = mimeType ? new MediaRecorder(stream, { mimeType }) : new MediaRecorder(stream);
      } catch {
        recorder = new MediaRecorder(stream);
      }
      const effectiveMime = recorder.mimeType || mimeType || "audio/webm";
      chunksRef.current = [];

      recorder.ondataavailable = (e) => {
        if (e.data && e.data.size > 0) {
          chunksRef.current.push(e.data);
        }
      };

      // Live Web Speech Recognition — PREVIEW ONLY (does NOT trigger answer submission)
      const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
      if (SpeechRecognition) {
        try {
          const rec = new SpeechRecognition();
          rec.continuous = true;
          rec.interimResults = true;
          rec.lang = "en-US";
          rec.onresult = (event) => {
            let finalStr = "";
            for (let i = event.resultIndex; i < event.results.length; ++i) {
              finalStr += event.results[i][0].transcript;
            }
            if (finalStr.trim()) {
              liveTranscriptRef.current = finalStr.trim();
              setLiveTranscript(finalStr.trim());
            }
          };
          rec.onerror = (e) => console.warn("Live WebSpeech warning:", e.error);
          rec.start();
          recognitionRef.current = rec;
        } catch (recErr) {
          console.warn("SpeechRecognition init skipped:", recErr);
        }
      }

      recorder.onstop = async () => {
        cleanupCaptureResources();

        // Guard: skip submission if stopped by stopAll() or already submitted
        if (abortedRef.current || hasSubmittedRef.current) {
          setPhase("idle");
          return;
        }
        hasSubmittedRef.current = true;

        setPhase("transcribing");
        const blobMime = chunksRef.current[0]?.type || effectiveMime;
        const blob = new Blob(chunksRef.current, { type: blobMime });

        try {
          const res = await testAPI.transcribeAudio(blob);
          if (abortedRef.current) return;
          if (res && res.text && res.text.trim().length > 2) {
            onTranscriptReady?.(res.text.trim());
          } else if (liveTranscriptRef.current) {
            onTranscriptReady?.(liveTranscriptRef.current);
          } else {
            onTranscriptReady?.("[Microphone captured audio. Proceeding to evaluation.]");
          }
        } catch (err) {
          if (abortedRef.current) return;
          console.error("Audio transcription fallback to live text", err);
          if (liveTranscriptRef.current) {
            onTranscriptReady?.(liveTranscriptRef.current);
          } else {
            onTranscriptReady?.("[Transcription Error: Please speak clearly into the microphone.]");
          }
        } finally {
          if (!abortedRef.current) setPhase("idle");
        }
      };

      mediaRecorderRef.current = recorder;
      recorder.start();
      setPhase("recording");

      // Setup Voice Activity Detection (VAD) with generous silence tolerance
      try {
        const AudioCtx = window.AudioContext || window.webkitAudioContext;
        const audioCtx = new AudioCtx();
        silenceContextRef.current = audioCtx;

        const analyser = audioCtx.createAnalyser();
        const source = audioCtx.createMediaStreamSource(stream);
        source.connect(analyser);
        analyser.fftSize = 256;

        const bufferLength = analyser.frequencyBinCount;
        const dataArray = new Uint8Array(bufferLength);

        let silenceStart = null;
        let hasSpoken = false;
        const startTimer = Date.now();

        silenceIntervalRef.current = setInterval(() => {
          if (recorder.state !== "recording") return;
          analyser.getByteFrequencyData(dataArray);

          const sum = dataArray.reduce((a, b) => a + b, 0);
          const avg = sum / bufferLength;

          if (avg > 10) {
            hasSpoken = true;
          }

          if (hasSpoken) {
            // Allow 6.0 seconds of silence before auto-stopping so thinking pauses are preserved
            if (avg < 5) {
              if (silenceStart === null) {
                silenceStart = Date.now();
              } else if (Date.now() - silenceStart > 6000) {
                console.log("Generous Silence Auto-Stop triggered (6s).");
                recorder.stop();
                stream.getTracks().forEach((track) => track.stop());
              }
            } else {
              silenceStart = null;
            }
          } else if (Date.now() - startTimer > 35000) {
            // Safety grace period: 35 seconds if user hasn't started speaking yet
            console.log("Silence Auto-Stop: 35s Grace period expired.");
            recorder.stop();
            stream.getTracks().forEach((track) => track.stop());
          }
        }, 100);
      } catch (vadErr) {
        console.warn("VAD setup skipped/failed:", vadErr);
      }
    } catch (err) {
      console.error("Failed to start voice capture", err);
      alert("Microphone permission denied or not found. Please enable microphone permissions in your browser.");
      setPhase("idle");
    }
  }, [micConsented, onTranscriptReady, cleanupCaptureResources]);

  // Stop recording (keeps transcription pipeline active)
  const stopRecording = useCallback(() => {
    if (mediaRecorderRef.current && mediaRecorderRef.current.state !== "inactive") {
      mediaRecorderRef.current.stop();
      cleanupCaptureResources();
      setPhase("transcribing");
    } else {
      cleanupCaptureResources();
    }
  }, [cleanupCaptureResources]);

  return {
    phase,
    liveTranscript,
    startRecording,
    stopRecording,
    stopAll,
    speakText,
    isAiSpeaking: phase === "ai_speaking",
    isRecording: phase === "recording",
    isTranscribing: phase === "transcribing",
  };
}
