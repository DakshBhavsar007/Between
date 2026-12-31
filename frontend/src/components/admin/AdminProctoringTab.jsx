import React, { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { toast } from 'react-hot-toast';
import {
  Video,
  Mic,
  MapPin,
  Clock,
  ShieldCheck,
  ShieldAlert,
  Search,
  RefreshCw,
  AlertTriangle,
  CheckCircle2,
  HardDrive,
  ExternalLink,
  X,
  FileCheck2,
  Info,
  Volume2,
  Layers,
  WifiOff,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  ChevronUp,
  ClipboardCheck,
} from 'lucide-react';
import { API_HOST, adminProctoringAPI } from '../../lib/api';

const DEFAULT_PAGE_SIZE = 25;

const REVIEW_STATUS_OPTIONS = [
  { value: 'pending_review', label: 'Pending Review' },
  { value: 'in_review', label: 'In Review' },
  { value: 'cleared', label: 'Cleared' },
  { value: 'flagged', label: 'Flagged' },
  { value: 'needs_investigation', label: 'Needs Investigation' },
];

const RECORDING_STATUS_OPTIONS = [
  { value: 'pending', label: 'Pending' },
  { value: 'recording', label: 'Recording' },
  { value: 'uploading', label: 'Uploading' },
  { value: 'completed', label: 'Completed' },
  { value: 'incomplete', label: 'Incomplete' },
  { value: 'corrupted', label: 'Corrupted' },
  { value: 'failed', label: 'Failed' },
  { value: 'deleted', label: 'Deleted' },
];

const SESSION_STATE_OPTIONS = [
  { value: 'not_started', label: 'Not Started' },
  { value: 'active', label: 'Active' },
  { value: 'interrupted', label: 'Interrupted' },
  { value: 'finalizing', label: 'Finalizing' },
  { value: 'completed', label: 'Completed' },
  { value: 'incomplete', label: 'Incomplete' },
  { value: 'terminated', label: 'Terminated' },
  { value: 'withdrawn', label: 'Consent Withdrawn' },
];

const REVIEW_BADGE = {
  pending_review:
    'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900',
  in_review:
    'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-900',
  cleared:
    'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900',
  flagged:
    'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900',
  needs_investigation:
    'bg-purple-50 text-purple-700 border-purple-200 dark:bg-purple-950/40 dark:text-purple-300 dark:border-purple-900',
};

const REVIEW_LABEL = {
  pending_review: 'Pending Review',
  in_review: 'In Review',
  cleared: 'Cleared',
  flagged: 'Flagged',
  needs_investigation: 'Needs Investigation',
};

const RECORDING_BADGE = {
  pending:
    'bg-slate-100 text-slate-600 border-slate-200 dark:bg-zinc-800 dark:text-zinc-300 dark:border-zinc-700',
  recording:
    'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-900',
  uploading:
    'bg-indigo-50 text-indigo-700 border-indigo-200 dark:bg-indigo-950/40 dark:text-indigo-300 dark:border-indigo-900',
  completed:
    'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900',
  incomplete:
    'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900',
  corrupted:
    'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900',
  failed:
    'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900',
  deleted:
    'bg-slate-100 text-slate-500 border-slate-200 dark:bg-zinc-900 dark:text-zinc-500 dark:border-zinc-800',
};

const CHUNK_BADGE = {
  verified:
    'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900',
  uploaded:
    'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-900',
  presigned:
    'bg-slate-100 text-slate-600 border-slate-200 dark:bg-zinc-800 dark:text-zinc-300 dark:border-zinc-700',
  failed:
    'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900',
  missing:
    'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900',
};

const SEVERITY_BADGE = {
  info: 'bg-slate-100 text-slate-600 border-slate-200 dark:bg-zinc-800 dark:text-zinc-300 dark:border-zinc-700',
  low: 'bg-blue-50 text-blue-700 border-blue-200 dark:bg-blue-950/40 dark:text-blue-300 dark:border-blue-900',
  medium:
    'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900',
  high: 'bg-red-50 text-red-700 border-red-200 dark:bg-red-950/40 dark:text-red-300 dark:border-red-900',
};

const EVIDENCE_ITEMS = [
  { key: 'video', label: 'Camera / Video segments reviewed' },
  { key: 'audio', label: 'Audio segments & gaps reviewed' },
  { key: 'location', label: 'Location samples & disclaimer reviewed' },
  { key: 'timeline', label: 'Unified timeline events reviewed' },
];

function fmtDate(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleString();
  } catch {
    return String(iso);
  }
}

function fmtShortTime(iso) {
  if (!iso) return '—';
  try {
    return new Date(iso).toLocaleTimeString([], {
      hour: '2-digit',
      minute: '2-digit',
      second: '2-digit',
    });
  } catch {
    return String(iso);
  }
}

function fmtBytes(bytes) {
  const n = Number(bytes);
  if (!Number.isFinite(n) || n <= 0) return '0 B';
  if (n < 1024) return `${n} B`;
  if (n < 1024 * 1024) return `${(n / 1024).toFixed(1)} KB`;
  return `${(n / (1024 * 1024)).toFixed(2)} MB`;
}

function fmtDurationMs(ms) {
  const n = Number(ms);
  if (!Number.isFinite(n) || n <= 0) return '—';
  if (n < 1000) return `${Math.round(n)} ms`;
  const totalSec = Math.round(n / 1000);
  const mins = Math.floor(totalSec / 60);
  const secs = totalSec % 60;
  return mins > 0 ? `${mins}m ${secs}s` : `${secs}s`;
}

function fmtDurationSeconds(seconds) {
  const n = Number(seconds);
  if (!Number.isFinite(n) || n < 0) return '—';
  const totalSec = Math.round(n);
  const hrs = Math.floor(totalSec / 3600);
  const mins = Math.floor((totalSec % 3600) / 60);
  const secs = totalSec % 60;
  if (hrs > 0) return `${hrs}h ${mins}m ${secs}s`;
  if (mins > 0) return `${mins}m ${secs}s`;
  return `${secs}s`;
}

function truncateHash(hash, len = 12) {
  if (!hash || typeof hash !== 'string') return '';
  const trimmed = hash.trim();
  if (!trimmed) return '';
  return trimmed.length > len ? `${trimmed.slice(0, len)}…` : trimmed;
}

function parseTimelineMs(evt) {
  const raw = evt?.occurred_at || evt?.timestamp || evt?.created_at;
  if (!raw) return null;
  const ms = new Date(raw).getTime();
  return Number.isFinite(ms) ? ms : null;
}

function isSignedUrlExpired(rawUrl) {
  if (typeof rawUrl !== 'string' || !rawUrl) return false;
  try {
    const u = new URL(rawUrl, 'https://placeholder.local');
    const exp = Number(u.searchParams.get('exp'));
    if (!Number.isFinite(exp) || exp <= 0) return false;
    return exp * 1000 <= Date.now();
  } catch {
    return false;
  }
}

const MEDIA_ERROR_LABELS = {
  1: 'MEDIA_ERR_ABORTED (code 1): Playback aborted before completion.',
  2: 'MEDIA_ERR_NETWORK (code 2): Network error while fetching this segment.',
  3: 'MEDIA_ERR_DECODE (code 3): Browser failed to decode this media stream.',
  4: 'MEDIA_ERR_SRC_NOT_SUPPORTED (code 4): Unsupported codec, container, or inaccessible stream.',
};

function classifyPlaybackErrorFromMediaEvent(mediaError, rawUrl, evidenceObj, mediaLabel) {
  if (evidenceObj?.is_deleted) {
    return {
      kind: 'deleted',
      code: '410',
      message: `This ${mediaLabel} recording has been deleted (HTTP 410). Media is no longer available.`,
      canRefresh: false,
    };
  }
  if (evidenceObj?.retention_expired) {
    return {
      kind: 'deleted',
      code: '410',
      message: `Retention period for this ${mediaLabel} recording has expired (HTTP 410). Media is no longer available.`,
      canRefresh: false,
    };
  }
  if (isSignedUrlExpired(rawUrl)) {
    return {
      kind: 'expired',
      code: '403',
      message: `The signed playback link for this ${mediaLabel} segment has expired. Refresh the link to continue playback.`,
      canRefresh: true,
    };
  }
  const code = Number(mediaError?.code);
  if (code === 3) {
    return {
      kind: 'codec',
      code: '3',
      message: MEDIA_ERROR_LABELS[3],
      canRefresh: false,
    };
  }
  if (code === 2) {
    return {
      kind: 'network',
      code: '2',
      message: MEDIA_ERROR_LABELS[2],
      canRefresh: true,
    };
  }
  if (code === 4) {
    return {
      kind: 'codec',
      code: '4',
      message: MEDIA_ERROR_LABELS[4],
      canRefresh: true,
    };
  }
  if (code === 1) {
    return {
      kind: 'generic',
      code: '1',
      message: MEDIA_ERROR_LABELS[1],
      canRefresh: false,
    };
  }
  return {
    kind: 'generic',
    code: '',
    message: `Unable to play this ${mediaLabel} segment. The signed URL may have expired, storage may be unconfigured, or the browser cannot decode this format.`,
    canRefresh: true,
  };
}

function interleaveChunksAndGaps(chunks, gaps) {
  const presentIndices = new Set();
  const entries = chunks.map((chunk) => {
    const idx = Number(chunk?.chunk_index);
    const normIdx = Number.isFinite(idx) ? idx : 0;
    presentIndices.add(normIdx);
    return {
      kind: 'chunk',
      chunk_index: normIdx,
      chunk,
      key: `chunk-${chunk?.id ?? normIdx}`,
    };
  });

  if (Array.isArray(gaps)) {
    gaps.forEach((g, i) => {
      if (typeof g === 'number' || (typeof g === 'string' && g.trim() !== '' && Number.isFinite(Number(g)))) {
        const gIdx = Number(g);
        if (!presentIndices.has(gIdx)) {
          presentIndices.add(gIdx);
          entries.push({
            kind: 'gap',
            chunk_index: gIdx,
            end_index: gIdx,
            gap: g,
            key: `gap-${gIdx}-${i}`,
          });
        }
        return;
      }
      if (g && typeof g === 'object') {
        const startRaw = g.start_index ?? g.chunk_index ?? g.expected_index;
        const endRaw = g.end_index ?? startRaw;
        const startIdx = Number(startRaw);
        const endIdx = Number(endRaw);
        if (Number.isFinite(startIdx)) {
          const isSingle = !Number.isFinite(endIdx) || endIdx === startIdx;
          if (isSingle && presentIndices.has(startIdx)) {
            return;
          }
          entries.push({
            kind: 'gap',
            chunk_index: startIdx,
            end_index: Number.isFinite(endIdx) ? endIdx : startIdx,
            gap: g,
            key: `gap-${startIdx}-${Number.isFinite(endIdx) ? endIdx : startIdx}-${i}`,
          });
        }
      }
    });
  }

  return entries.sort((a, b) => {
    if (a.chunk_index !== b.chunk_index) return a.chunk_index - b.chunk_index;
    if (a.kind === b.kind) return 0;
    return a.kind === 'chunk' ? -1 : 1;
  });
}

function fmtMeters(m) {
  const n = Number(m);
  if (!Number.isFinite(n) || n < 0) return '—';
  if (n >= 1000) return `${(n / 1000).toFixed(2)} km`;
  return `${Math.round(n)} m`;
}

function humanizeToken(raw) {
  if (!raw) return '—';
  return String(raw)
    .replace(/[_-]+/g, ' ')
    .replace(/\b\w/g, (ch) => ch.toUpperCase());
}

function buildSafeMediaUrl(rawUrl) {
  if (typeof rawUrl !== 'string') return '';
  if (!rawUrl.startsWith('/api/v1/')) return '';
  if (rawUrl.startsWith('//') || rawUrl.includes('\\') || /[\r\n\0]/.test(rawUrl)) return '';
  return `${API_HOST}${rawUrl}`;
}

function getChunkRawUrl(chunk) {
  if (!chunk) return '';
  return chunk.playback_url || chunk.signed_url || chunk.url || '';
}

function fmtCoord(val) {
  if (val === null || val === undefined || val === '') return '—';
  const n = Number(val);
  if (!Number.isFinite(n)) return '—';
  return n.toFixed(3);
}

function buildSafeOsmUrl(lat, lng) {
  if (lat === null || lat === undefined || lat === '' || lng === null || lng === undefined || lng === '') {
    return '';
  }
  const la = Number(lat);
  const ln = Number(lng);
  if (!Number.isFinite(la) || !Number.isFinite(ln) || la < -90 || la > 90 || ln < -180 || ln > 180) {
    return '';
  }
  const fLat = la.toFixed(3);
  const fLng = ln.toFixed(3);
  return `https://www.openstreetmap.org/?mlat=${encodeURIComponent(fLat)}&mlon=${encodeURIComponent(fLng)}#map=15/${encodeURIComponent(fLat)}/${encodeURIComponent(fLng)}`;
}

function haversineMeters(lat1, lng1, lat2, lng2) {
  const a1 = Number(lat1);
  const o1 = Number(lng1);
  const a2 = Number(lat2);
  const o2 = Number(lng2);
  if (![a1, o1, a2, o2].every(Number.isFinite)) return null;
  const R = 6371000;
  const toRad = (deg) => (deg * Math.PI) / 180;
  const dLat = toRad(a2 - a1);
  const dLng = toRad(o2 - o1);
  const sinDLat = Math.sin(dLat / 2);
  const sinDLng = Math.sin(dLng / 2);
  const h = sinDLat * sinDLat + Math.cos(toRad(a1)) * Math.cos(toRad(a2)) * sinDLng * sinDLng;
  return 2 * R * Math.atan2(Math.sqrt(h), Math.sqrt(Math.max(0, 1 - h)));
}

function classifyEventCategory(evt) {
  const explicit = String(evt?.category || evt?.source || '').toLowerCase();
  const type = String(evt?.event_type || '').toLowerCase();
  const mediaKind = String(evt?.details?.media_kind || '').toLowerCase();
  if (explicit === 'audio' || mediaKind === 'audio' || type.includes('audio') || type.includes('mic')) {
    return 'audio';
  }
  if (explicit === 'video' || explicit === 'camera' || mediaKind === 'video' || type.includes('camera') || type.includes('video') || type.includes('recording')) {
    return 'camera';
  }
  if (explicit === 'location' || explicit === 'gps' || type.includes('location') || type.includes('gps') || type.includes('geo')) {
    return 'location';
  }
  if (explicit === 'consent' || type.includes('consent') || type.includes('waiver') || type.includes('accommodation')) {
    return 'consent';
  }
  return 'lifecycle';
}

function isStorageUnverified(status) {
  if (!status) return true;
  return status.configured === false || status.verified_live === false;
}

function StorageBanner({ storageStatus, compact = false }) {
  const unverified = isStorageUnverified(storageStatus);
  if (!unverified) {
    return (
      <div
        className={`rounded-xl border border-emerald-200 dark:border-emerald-900/60 bg-emerald-50/70 dark:bg-emerald-950/20 flex items-center gap-2 text-emerald-800 dark:text-emerald-300 ${
          compact ? 'px-3 py-2 text-[11px]' : 'px-4 py-2.5 text-xs'
        }`}
      >
        <HardDrive className="w-4 h-4 shrink-0" />
        <span>
          <strong>Storage configured &amp; live-verified</strong>
          {storageStatus?.backend ? ` (${storageStatus.backend})` : ''}. Signed media playback links are time-limited and scoped to authorized reviewers.
        </span>
      </div>
    );
  }
  return (
    <div
      className={`rounded-xl border border-amber-200 dark:border-amber-900/70 bg-amber-50/80 dark:bg-amber-950/30 flex items-start gap-2.5 text-amber-900 dark:text-amber-200 ${
        compact ? 'px-3 py-2 text-[11px]' : 'px-4 py-3 text-xs'
      }`}
    >
      <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5 text-amber-600 dark:text-amber-400" />
      <div className="space-y-0.5">
        <div className="font-bold">Storage not live-verified / unconfigured</div>
        <p className="opacity-90">
          {storageStatus?.message ||
            'Object storage is either unconfigured or not yet live-verified in this environment. Session metadata, timelines, and location logs remain viewable, while video/audio playback may be unavailable.'}
          {storageStatus?.backend ? ` (backend: ${storageStatus.backend})` : ''}
        </p>
      </div>
    </div>
  );
}

function ConsentStatusPill({ label, granted }) {
  return (
    <span
      className={`inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[10px] font-semibold ${
        granted
          ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900'
          : 'bg-slate-100 text-slate-600 border-slate-200 dark:bg-zinc-800 dark:text-zinc-300 dark:border-zinc-700'
      }`}
    >
      {granted ? <CheckCircle2 className="w-3 h-3" /> : <X className="w-3 h-3" />}
      {label}: {granted ? 'Granted' : 'Not granted'}
    </span>
  );
}

function ConsentSnapshotCard({ consentSnapshot }) {
  const [historyOpen, setHistoryOpen] = useState(false);
  const latest = consentSnapshot?.latest || null;
  const history = Array.isArray(consentSnapshot?.history) ? consentSnapshot.history : [];
  const historyCount = history.length;

  return (
    <div
      aria-label="Consent Snapshot"
      className="px-4 py-2.5 border-b border-slate-200 dark:border-zinc-800 bg-slate-50/60 dark:bg-[#101016]"
    >
      <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/60 px-3.5 py-2.5 space-y-2 text-[11px]">
        <div className="flex flex-wrap items-center justify-between gap-2">
          <div className="flex flex-wrap items-center gap-2">
            <span className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
              <FileCheck2 className="w-3.5 h-3.5 text-blue-500" />
              Consent Snapshot
            </span>
            {historyCount > 1 && (
              <span className="text-[10px] text-slate-500 dark:text-zinc-400">
                ({historyCount} records, showing latest)
              </span>
            )}
            {latest?.withdrawn_at && (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[10px] font-bold bg-amber-50 text-amber-800 border-amber-300 dark:bg-amber-950/50 dark:text-amber-200 dark:border-amber-800">
                <AlertTriangle className="w-3 h-3" />
                Consent Withdrawn
              </span>
            )}
            {latest?.alternative_requested && (
              <span className="inline-flex items-center gap-1 px-2 py-0.5 rounded border text-[10px] font-bold bg-amber-50 text-amber-800 border-amber-200 dark:bg-amber-950/40 dark:text-amber-200 dark:border-amber-900">
                Alternative Requested
              </span>
            )}
          </div>
          <div className="flex flex-wrap items-center gap-2">
            {latest?.accepted_at && (
              <span className="text-[10px] text-slate-500 dark:text-zinc-400">
                Accepted: {fmtDate(latest.accepted_at)}
              </span>
            )}
            {historyCount > 1 && (
              <button
                type="button"
                onClick={() => setHistoryOpen((prev) => !prev)}
                className="inline-flex items-center gap-1 px-2 py-0.5 rounded border border-slate-200 dark:border-zinc-700 bg-slate-50 dark:bg-zinc-800 text-[10px] font-semibold text-slate-700 dark:text-zinc-200 hover:bg-slate-100 dark:hover:bg-zinc-700 transition"
              >
                {historyOpen ? <ChevronUp className="w-3 h-3" /> : <ChevronDown className="w-3 h-3" />}
                {historyOpen ? 'Hide consent history' : `Show consent history (${historyCount})`}
              </button>
            )}
          </div>
        </div>

        {!latest ? (
          <p className="text-slate-500 dark:text-zinc-400">No consent record recorded yet</p>
        ) : (
          <div className="space-y-1.5">
            <div className="flex flex-wrap items-center gap-1.5">
              <span className="px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300 text-[10px] font-medium">
                Policy: <span className="font-mono font-semibold">{latest.policy_version || '—'}</span>
              </span>
              <span className="px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300 text-[10px] font-medium">
                Location Mode: <span className="font-semibold">{humanizeToken(latest.location_mode)}</span>
              </span>
              <ConsentStatusPill label="Camera" granted={Boolean(latest.consent_camera)} />
              <ConsentStatusPill label="Microphone" granted={Boolean(latest.consent_microphone)} />
              <ConsentStatusPill label="Location" granted={Boolean(latest.consent_location)} />
              {typeof latest.consent_recording === 'boolean' && (
                <ConsentStatusPill label="Recording" granted={latest.consent_recording} />
              )}
              <span className="px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300 text-[10px] font-medium">
                Alternative requested: <span className="font-semibold">{latest.alternative_requested ? 'Yes' : 'No'}</span>
              </span>
            </div>

            {(latest.withdrawn_at || latest.accommodation_note) && (
              <div className="flex flex-col gap-1 text-[10px] text-slate-600 dark:text-zinc-300 pt-0.5">
                {latest.withdrawn_at && (
                  <span className="text-amber-800 dark:text-amber-200 font-semibold">
                    Withdrawn: {fmtDate(latest.withdrawn_at)}
                  </span>
                )}
                {latest.accommodation_note && (
                  <div className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700 bg-slate-50 dark:bg-zinc-950/50 text-slate-700 dark:text-zinc-200 max-h-20 overflow-y-auto whitespace-pre-wrap">
                    <strong className="text-slate-500 dark:text-zinc-400">Accommodation note:</strong>{' '}
                    {latest.accommodation_note}
                  </div>
                )}
              </div>
            )}

            {historyOpen && historyCount > 1 && (
              <div className="pt-2 mt-2 border-t border-slate-200 dark:border-zinc-800 space-y-1.5 max-h-40 overflow-y-auto">
                <div className="text-[10px] font-bold uppercase tracking-wider text-slate-400">
                  Prior Consent History ({historyCount})
                </div>
                {history.map((entry, idx) => (
                  <div
                    key={entry?.id || `consent-hist-${idx}`}
                    className="p-2 rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-slate-50/70 dark:bg-zinc-950/40 text-[10px] space-y-1"
                  >
                    <div className="flex flex-wrap items-center justify-between gap-2">
                      <span className="font-mono font-semibold text-slate-800 dark:text-zinc-200">
                        {entry?.policy_version || '—'} · {humanizeToken(entry?.location_mode)}
                      </span>
                      <span className="text-slate-500 dark:text-zinc-400">
                        Accepted: {fmtDate(entry?.accepted_at)}
                        {entry?.withdrawn_at ? ` · Withdrawn: ${fmtDate(entry.withdrawn_at)}` : ''}
                      </span>
                    </div>
                    <div className="flex flex-wrap gap-1.5 text-slate-600 dark:text-zinc-300">
                      <span>Cam: {entry?.consent_camera ? 'Yes' : 'No'}</span>
                      <span>Mic: {entry?.consent_microphone ? 'Yes' : 'No'}</span>
                      <span>Loc: {entry?.consent_location ? 'Yes' : 'No'}</span>
                      {typeof entry?.consent_recording === 'boolean' && (
                        <span>Rec: {entry.consent_recording ? 'Yes' : 'No'}</span>
                      )}
                      {entry?.alternative_requested && (
                        <span className="text-amber-700 dark:text-amber-300 font-semibold">
                          Alternative Requested
                        </span>
                      )}
                    </div>
                    {entry?.accommodation_note && (
                      <div className="text-slate-600 dark:text-zinc-300 whitespace-pre-wrap">
                        Note: {entry.accommodation_note}
                      </div>
                    )}
                  </div>
                ))}
              </div>
            )}
          </div>
        )}
      </div>
    </div>
  );
}

function SessionMetadataCard({ detail }) {
  const attempt = detail?.attempt || {};
  const rec = detail?.recording || detail || {};
  const invitationStatus = detail?.invitation_status || attempt?.invitation_status || '';
  const isDeleted = Boolean(rec.is_deleted);
  const isExpired = Boolean(rec.retention_expired);

  return (
    <div
      aria-label="Session Metadata"
      className="px-4 py-2 border-b border-slate-200 dark:border-zinc-800 bg-slate-50/40 dark:bg-[#0f0f15] space-y-2 text-[11px]"
    >
      {(isDeleted || isExpired) && (
        <div
          role="alert"
          className="rounded-lg border border-red-200 dark:border-red-900/70 bg-red-50 dark:bg-red-950/40 px-3 py-2 text-[11px] text-red-800 dark:text-red-200 flex items-center gap-2 font-semibold"
        >
          <AlertTriangle className="w-4 h-4 shrink-0" />
          <span>
            {isDeleted
              ? 'Recording deleted — media segments and location samples are no longer available.'
              : 'Retention period expired — media segments and location samples are no longer available.'}
          </span>
        </div>
      )}
      <div className="grid grid-cols-2 sm:grid-cols-3 lg:grid-cols-6 gap-2 text-[10px]">
        <div className="px-2.5 py-1.5 rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-white dark:bg-zinc-900/50">
          <div className="text-slate-400 uppercase font-bold">Invitation</div>
          <div className="font-semibold text-slate-800 dark:text-zinc-200 mt-0.5">
            {invitationStatus ? humanizeToken(invitationStatus) : '—'}
          </div>
        </div>
        <div className="px-2.5 py-1.5 rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-white dark:bg-zinc-900/50">
          <div className="text-slate-400 uppercase font-bold">Attempt</div>
          <div className="font-semibold text-slate-800 dark:text-zinc-200 mt-0.5">
            {attempt.status ? humanizeToken(attempt.status) : '—'}
          </div>
        </div>
        <div className="px-2.5 py-1.5 rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-white dark:bg-zinc-900/50">
          <div className="text-slate-400 uppercase font-bold">Started</div>
          <div className="font-semibold text-slate-800 dark:text-zinc-200 mt-0.5 truncate" title={fmtDate(attempt.started_at)}>
            {attempt.started_at ? fmtDate(attempt.started_at) : '—'}
          </div>
        </div>
        <div className="px-2.5 py-1.5 rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-white dark:bg-zinc-900/50">
          <div className="text-slate-400 uppercase font-bold">Submitted</div>
          <div className="font-semibold text-slate-800 dark:text-zinc-200 mt-0.5 truncate" title={fmtDate(attempt.submitted_at)}>
            {attempt.submitted_at ? fmtDate(attempt.submitted_at) : '—'}
          </div>
        </div>
        <div className="px-2.5 py-1.5 rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-white dark:bg-zinc-900/50">
          <div className="text-slate-400 uppercase font-bold">Duration</div>
          <div className="font-semibold text-slate-800 dark:text-zinc-200 mt-0.5">
            {attempt.total_time_seconds !== null && attempt.total_time_seconds !== undefined
              ? fmtDurationSeconds(attempt.total_time_seconds)
              : '—'}
          </div>
        </div>
        <div className="px-2.5 py-1.5 rounded-lg border border-slate-200/80 dark:border-zinc-800 bg-white dark:bg-zinc-900/50">
          <div className="text-slate-400 uppercase font-bold">Retention Expires</div>
          <div className="font-semibold text-slate-800 dark:text-zinc-200 mt-0.5 truncate" title={fmtDate(rec.retention_expires_at)}>
            {rec.retention_expires_at ? fmtDate(rec.retention_expires_at) : '—'}
          </div>
        </div>
      </div>
      {rec.sha256_manifest && (
        <div className="text-[10px] text-slate-500 dark:text-zinc-400 font-mono" title={rec.sha256_manifest}>
          Manifest SHA-256: {truncateHash(rec.sha256_manifest, 16)}
        </div>
      )}
    </div>
  );
}

function AssessmentSummaryCard({ summary, candidateId, onOpenReviews }) {
  if (!summary) return null;
  const hasScore = summary.score !== null && summary.score !== undefined;
  return (
    <div
      aria-label="Assessment Results Summary"
      className="rounded-xl border border-dashed border-indigo-300 dark:border-indigo-800 bg-indigo-50/40 dark:bg-indigo-950/20 p-3.5 space-y-2.5 text-[11px]"
    >
      <div className="flex flex-wrap items-center justify-between gap-2">
        <div className="flex flex-wrap items-center gap-2">
          <span className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
            <ClipboardCheck className="w-4 h-4 text-indigo-500" />
            Assessment Results
          </span>
          <span className="px-2 py-0.5 rounded-full border border-indigo-200 dark:border-indigo-800 bg-indigo-100/80 dark:bg-indigo-950/60 text-indigo-800 dark:text-indigo-200 text-[10px] font-bold">
            Separate from Proctoring Review
          </span>
        </div>
        {onOpenReviews && candidateId && (
          <button
            type="button"
            onClick={() => onOpenReviews(candidateId)}
            className="px-2.5 py-1 rounded-lg bg-indigo-600 hover:bg-indigo-500 text-white text-[11px] font-semibold inline-flex items-center gap-1 transition"
          >
            Open in Assessment Reviews <ExternalLink className="w-3 h-3" />
          </button>
        )}
      </div>

      <div className="flex flex-wrap items-center gap-2 text-[11px]">
        <span className="px-2 py-0.5 rounded bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-700 dark:text-zinc-300">
          Round Type: <strong className="uppercase">{summary.round_type || '—'}</strong>
        </span>
        <span className="px-2 py-0.5 rounded bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-700 dark:text-zinc-300">
          Completion: <strong>{humanizeToken(summary.completion_state || '—')}</strong>
        </span>
        <span className="px-2 py-0.5 rounded bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-700 dark:text-zinc-300">
          Release State: <strong>{humanizeToken(summary.release_state || '—')}</strong>
        </span>
        <span
          className={`px-2 py-0.5 rounded border text-[10px] font-bold ${
            summary.result_released
              ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900'
              : 'bg-slate-100 text-slate-600 border-slate-200 dark:bg-zinc-800 dark:text-zinc-300 dark:border-zinc-700'
          }`}
        >
          {summary.result_released ? 'Released to Candidate' : 'Not Released'}
        </span>
        <span className="px-2 py-0.5 rounded bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-700 dark:text-zinc-300">
          Score:{' '}
          <strong>
            {hasScore ? `${summary.score}%` : 'Pending / Unverified'}
          </strong>
          {summary.passing_score !== null && summary.passing_score !== undefined
            ? ` (pass: ${summary.passing_score}%)`
            : ''}
        </span>
        {typeof summary.coding_verified === 'boolean' && (
          <span
            className={`px-2 py-0.5 rounded border text-[10px] font-semibold ${
              summary.coding_verified
                ? 'bg-emerald-50 text-emerald-700 border-emerald-200 dark:bg-emerald-950/40 dark:text-emerald-300 dark:border-emerald-900'
                : 'bg-amber-50 text-amber-700 border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900'
            }`}
          >
            {summary.coding_verified ? 'Coding Verified' : 'Coding Unverified'}
          </span>
        )}
      </div>
    </div>
  );
}

function GapList({ gaps, kindLabel }) {
  if (!Array.isArray(gaps) || gaps.length === 0) {
    return (
      <p className="text-[11px] text-slate-500 dark:text-zinc-400">
        No missing {kindLabel} segment gaps detected.
      </p>
    );
  }
  return (
    <ul className="space-y-1.5">
      {gaps.map((g, idx) => {
        if (typeof g === 'number' || typeof g === 'string') {
          return (
            <li
              key={`gap-${idx}`}
              className="px-3 py-2 rounded-lg border border-amber-200 dark:border-amber-900/60 bg-amber-50/60 dark:bg-amber-950/20 text-[11px] text-amber-800 dark:text-amber-200"
            >
              Missing segment #{g}
            </li>
          );
        }
        const label =
          g.start_index !== undefined && g.end_index !== undefined && g.start_index !== g.end_index
            ? `Segments #${g.start_index}–#${g.end_index}`
            : g.chunk_index !== undefined
              ? `Segment #${g.chunk_index}`
              : g.expected_index !== undefined
                ? `Segment #${g.expected_index}`
                : `Gap #${idx + 1}`;
        return (
          <li
            key={`gap-${idx}-${g.chunk_index ?? g.start_index ?? idx}`}
            className="px-3 py-2 rounded-lg border border-amber-200 dark:border-amber-900/60 bg-amber-50/60 dark:bg-amber-950/20 text-[11px] text-amber-800 dark:text-amber-200 flex flex-wrap items-center justify-between gap-2"
          >
            <span className="font-semibold">{label}</span>
            <span className="opacity-90">
              {g.started_at || g.ended_at
                ? `${fmtShortTime(g.started_at)} → ${fmtShortTime(g.ended_at)}`
                : g.duration_ms
                  ? fmtDurationMs(g.duration_ms)
                  : g.reason || g.message || 'Not uploaded / missing'}
            </span>
          </li>
        );
      })}
    </ul>
  );
}

function LocationSvgPlot({ samples, selectedIndex, onSelect, initialPoint }) {
  const layout = useMemo(() => {
    const valid = [];
    samples.forEach((s, idx) => {
      const lat = Number(s?.latitude);
      const lng = Number(s?.longitude);
      if (Number.isFinite(lat) && Number.isFinite(lng) && lat >= -90 && lat <= 90 && lng >= -180 && lng <= 180) {
        const acc = Number(s?.accuracy_m);
        valid.push({
          ...s,
          _idx: idx,
          _lat: lat,
          _lng: lng,
          _acc: Number.isFinite(acc) && acc >= 0 ? acc : 0,
        });
      }
    });
    if (valid.length === 0) return null;

    const width = 620;
    const height = 290;
    const padX = 48;
    const padY = 36;
    const innerW = width - padX * 2;
    const innerH = height - padY * 2;

    let minLat = Math.min(...valid.map((p) => p._lat));
    let maxLat = Math.max(...valid.map((p) => p._lat));
    let minLng = Math.min(...valid.map((p) => p._lng));
    let maxLng = Math.max(...valid.map((p) => p._lng));

    const spanLatRaw = maxLat - minLat;
    const spanLngRaw = maxLng - minLng;
    const minSpan = 0.0005; // ~55m viewport minimum so single/identical points stay centered
    const midLat = (minLat + maxLat) / 2;
    const midLng = (minLng + maxLng) / 2;
    const spanLat = Math.max(spanLatRaw * 1.25, minSpan);
    const cosLat = Math.max(0.2, Math.cos((midLat * Math.PI) / 180));
    const spanLng = Math.max(spanLngRaw * 1.25, minSpan / cosLat);

    minLat = midLat - spanLat / 2;
    maxLat = midLat + spanLat / 2;
    minLng = midLng - spanLng / 2;
    maxLng = midLng + spanLng / 2;

    const metersW = haversineMeters(midLat, minLng, midLat, maxLng) || 1;
    const metersH = haversineMeters(minLat, midLng, maxLat, midLng) || 1;
    const pxPerMeter = Math.min(innerW / metersW, innerH / metersH);

    const project = (lat, lng) => ({
      x: padX + ((lng - minLng) / (maxLng - minLng)) * innerW,
      y: padY + ((maxLat - lat) / (maxLat - minLat)) * innerH,
    });

    const points = valid.map((p, seq) => {
      const { x, y } = project(p._lat, p._lng);
      const ringRadius = p._acc > 0 ? Math.min(68, Math.max(9, p._acc * pxPerMeter)) : 0;
      return { ...p, seq, x, y, ringRadius };
    });

    const polyline = points.map((p) => `${p.x.toFixed(1)},${p.y.toFixed(1)}`).join(' ');
    return { width, height, padX, padY, innerW, innerH, minLat, maxLat, minLng, maxLng, metersW, metersH, points, polyline };
  }, [samples]);

  if (!layout) {
    return (
      <div className="h-56 rounded-xl border border-dashed border-slate-300 dark:border-zinc-700 flex items-center justify-center text-xs text-slate-500 dark:text-zinc-400">
        No valid GPS coordinates recorded for plotting.
      </div>
    );
  }

  const { width, height, padX, padY, innerW, innerH, minLat, maxLat, minLng, maxLng, metersW, metersH, points, polyline } = layout;
  const selected = points.find((p) => p._idx === selectedIndex) || points[0];

  return (
    <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-950/70 p-3 space-y-2">
      <div className="flex flex-wrap items-center justify-between gap-2 text-[11px] text-slate-500 dark:text-zinc-400">
        <span className="font-semibold text-slate-700 dark:text-zinc-200">
          Interactive Coordinate Plot ({points.length} {points.length === 1 ? 'sample' : 'samples'})
        </span>
        <span className="font-mono">
          Viewport ≈ {fmtMeters(metersW)} × {fmtMeters(metersH)}
        </span>
      </div>

      <svg
        viewBox={`0 0 ${width} ${height}`}
        className="w-full h-auto rounded-lg bg-white dark:bg-[#0d0d12] border border-slate-200 dark:border-zinc-800"
        role="img"
        aria-label="Interactive GPS coordinate plot showing chronological location samples and accuracy rings"
      >
        {/* Grid lines */}
        {[0, 0.25, 0.5, 0.75, 1].map((t) => {
          const x = padX + innerW * t;
          const y = padY + innerH * t;
          return (
            <g key={`grid-${t}`}>
              <line
                x1={x}
                y1={padY}
                x2={x}
                y2={padY + innerH}
                className="stroke-slate-200/80 dark:stroke-zinc-800"
                strokeDasharray="3 4"
                strokeWidth="1"
              />
              <line
                x1={padX}
                y1={y}
                x2={padX + innerW}
                y2={y}
                className="stroke-slate-200/80 dark:stroke-zinc-800"
                strokeDasharray="3 4"
                strokeWidth="1"
              />
            </g>
          );
        })}

        {/* Axis bounds labels */}
        <text x={padX} y={18} className="fill-slate-400 dark:fill-zinc-500 text-[9px] font-mono">
          N {maxLat.toFixed(3)}°
        </text>
        <text x={padX} y={height - 10} className="fill-slate-400 dark:fill-zinc-500 text-[9px] font-mono">
          S {minLat.toFixed(3)}° · W {minLng.toFixed(3)}°
        </text>
        <text x={width - padX} y={height - 10} textAnchor="end" className="fill-slate-400 dark:fill-zinc-500 text-[9px] font-mono">
          E {maxLng.toFixed(3)}°
        </text>

        {/* Path connecting chronological samples */}
        {points.length > 1 && (
          <polyline
            fill="none"
            points={polyline}
            className="stroke-blue-500/70 dark:stroke-blue-400/70"
            strokeWidth="2"
            strokeDasharray="5 3"
          />
        )}

        {/* Selected crosshair */}
        {selected && (
          <g>
            <line
              x1={selected.x}
              y1={padY}
              x2={selected.x}
              y2={padY + innerH}
              className="stroke-indigo-400/40"
              strokeWidth="1"
            />
            <line
              x1={padX}
              y1={selected.y}
              x2={padX + innerW}
              y2={selected.y}
              className="stroke-indigo-400/40"
              strokeWidth="1"
            />
          </g>
        )}

        {/* Accuracy rings */}
        {points.map((p) => {
          if (p.ringRadius <= 0) return null;
          const isSelected = p._idx === selectedIndex;
          return (
            <circle
              key={`ring-${p._idx}`}
              cx={p.x}
              cy={p.y}
              r={p.ringRadius}
              fill={isSelected ? 'rgba(59, 130, 246, 0.16)' : 'rgba(100, 116, 139, 0.08)'}
              stroke={isSelected ? 'rgba(59, 130, 246, 0.65)' : 'rgba(100, 116, 139, 0.3)'}
              strokeWidth={isSelected ? 1.5 : 1}
              strokeDasharray="3 2"
            />
          );
        })}

        {/* Numbered sample pins */}
        {points.map((p) => {
          const isFirst = p.seq === 0;
          const isLast = p.seq === points.length - 1;
          const isSelected = p._idx === selectedIndex;
          const fill = isFirst ? '#10b981' : isLast ? '#2563eb' : '#475569';
          return (
            <g
              key={`pin-${p._idx}`}
              role="button"
              tabIndex={0}
              aria-label={`Select location sample ${p.seq + 1}, latitude ${p._lat.toFixed(3)}, longitude ${p._lng.toFixed(3)} (rounded to ~111m)`}
              onClick={() => onSelect(p._idx)}
              onKeyDown={(e) => {
                if (e.key === 'Enter' || e.key === ' ') {
                  e.preventDefault();
                  onSelect(p._idx);
                }
              }}
              className="cursor-pointer outline-none"
            >
              {isSelected && (
                <circle
                  cx={p.x}
                  cy={p.y}
                  r="14"
                  fill="none"
                  stroke="#3b82f6"
                  strokeWidth="2"
                  opacity="0.9"
                />
              )}
              <circle
                cx={p.x}
                cy={p.y}
                r="9.5"
                fill={fill}
                stroke="#ffffff"
                strokeWidth="1.5"
              />
              <text
                x={p.x}
                y={p.y + 3.2}
                textAnchor="middle"
                fill="#ffffff"
                fontSize="9"
                fontWeight="700"
              >
                {p.seq + 1}
              </text>
            </g>
          );
        })}
      </svg>

      {/* Legend */}
      <div className="flex flex-wrap items-center gap-4 text-[10px] text-slate-500 dark:text-zinc-400">
        <span className="flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded-full bg-emerald-500 inline-block" /> Initial sample
        </span>
        <span className="flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded-full bg-blue-600 inline-block" /> Latest sample
        </span>
        <span className="flex items-center gap-1.5">
          <span className="w-2.5 h-2.5 rounded-full border border-dashed border-slate-500 inline-block" /> Reported accuracy radius (clamped)
        </span>
        {initialPoint && fmtCoord(initialPoint.latitude) !== '—' && fmtCoord(initialPoint.longitude) !== '—' && (
          <span
            className="ml-auto font-mono"
            title="Coordinates are rounded to 3 decimal places (~111m precision) by the server."
          >
            Anchor: {fmtCoord(initialPoint.latitude)}, {fmtCoord(initialPoint.longitude)} (rounded to ~111m)
          </span>
        )}
      </div>
    </div>
  );
}

export default function AdminProctoringTab({
  adminToken,
  initialAttemptId = '',
  initialSearch = '',
  onOpenReviews = null,
}) {
  const [sessions, setSessions] = useState([]);
  const [total, setTotal] = useState(0);
  const [page, setPage] = useState(1);
  const [pageSize, setPageSize] = useState(DEFAULT_PAGE_SIZE);
  const [storageStatus, setStorageStatus] = useState(null);
  const [adminRole, setAdminRole] = useState('');
  const [permissions, setPermissions] = useState({});
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState('');
  const [permissionDenied, setPermissionDenied] = useState(false);

  const [search, setSearch] = useState(initialSearch || '');
  const [prevInitialSearch, setPrevInitialSearch] = useState(initialSearch);
  if (initialSearch !== prevInitialSearch) {
    setPrevInitialSearch(initialSearch);
    setSearch(initialSearch || '');
    setPage(1);
  }
  const [reviewStatusFilter, setReviewStatusFilter] = useState('');
  const [recordingStatusFilter, setRecordingStatusFilter] = useState('');
  const [sessionStateFilter, setSessionStateFilter] = useState('');

  // Detail drawer state
  const [selectedAttemptId, setSelectedAttemptId] = useState(null);
  const [activePanelTab, setActivePanelTab] = useState('camera');
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState('');
  const [detail, setDetail] = useState(null);
  const [videoEvidence, setVideoEvidence] = useState(null);
  const [audioEvidence, setAudioEvidence] = useState(null);
  const [locationEvidence, setLocationEvidence] = useState(null);
  const [timelineEvents, setTimelineEvents] = useState([]);

  // Media player selection & error tracking
  const [selectedVideoChunkId, setSelectedVideoChunkId] = useState(null);
  const [videoPlaybackError, setVideoPlaybackError] = useState(null);
  const [videoAutoAdvance, setVideoAutoAdvance] = useState(false);
  const [refreshingVideoLink, setRefreshingVideoLink] = useState(false);
  const [selectedAudioChunkId, setSelectedAudioChunkId] = useState(null);
  const [audioPlaybackError, setAudioPlaybackError] = useState(null);
  const [audioAutoAdvance, setAudioAutoAdvance] = useState(false);
  const [refreshingAudioLink, setRefreshingAudioLink] = useState(false);

  // Location plot selection
  const [selectedSampleIdx, setSelectedSampleIdx] = useState(0);

  // Timeline filter & acknowledgement state
  const [timelineFilter, setTimelineFilter] = useState('all');
  const [ackTargetId, setAckTargetId] = useState(null);
  const [ackNote, setAckNote] = useState('');
  const [ackBusyId, setAckBusyId] = useState(null);

  // Human review form state
  const [reviewStatusDraft, setReviewStatusDraft] = useState('in_review');
  const [reviewNotesDraft, setReviewNotesDraft] = useState('');
  const [evidenceChecked, setEvidenceChecked] = useState({
    video: false,
    audio: false,
    location: false,
    timeline: false,
  });
  const [submittingReview, setSubmittingReview] = useState(false);

  const listReqIdRef = useRef(0);
  const detailReqIdRef = useRef(0);
  const mediaProbeReqIdRef = useRef({ video: 0, audio: 0 });
  const [prevInitialAttemptId, setPrevInitialAttemptId] = useState('');

  const clearSensitiveState = useCallback(() => {
    detailReqIdRef.current += 1;
    mediaProbeReqIdRef.current.video += 1;
    mediaProbeReqIdRef.current.audio += 1;
    setSessions([]);
    setTotal(0);
    setStorageStatus(null);
    setAdminRole('');
    setPermissions({});
    setSelectedAttemptId(null);
    setDetail(null);
    setDetailError('');
    setVideoEvidence(null);
    setAudioEvidence(null);
    setLocationEvidence(null);
    setTimelineEvents([]);
    setVideoPlaybackError(null);
    setVideoAutoAdvance(false);
    setAudioPlaybackError(null);
    setAudioAutoAdvance(false);
    setAckTargetId(null);
    setAckNote('');
  }, []);

  const querySessions = useCallback(
    () =>
      adminProctoringAPI.listSessions(
        {
          q: search.trim(),
          review_status: reviewStatusFilter,
          recording_status: recordingStatusFilter,
          session_state: sessionStateFilter,
          page,
          page_size: DEFAULT_PAGE_SIZE,
        },
        adminToken
      ),
    [search, reviewStatusFilter, recordingStatusFilter, sessionStateFilter, page, adminToken]
  );

  const applySessionsResponse = useCallback((data) => {
    setError('');
    setPermissionDenied(false);
    setSessions(data?.items || []);
    setTotal(Number(data?.total) || 0);
    if (data?.page_size) setPageSize(Number(data.page_size));
    setStorageStatus(data?.storage_status || null);
    setAdminRole(data?.admin_role || '');
    setPermissions(data?.permissions || {});
  }, []);

  const handleSessionsFailure = useCallback(
    (err) => {
      if (err.status === 401 || err.status === 403) {
        setPermissionDenied(true);
        clearSensitiveState();
      } else {
        setError(err.message || 'Failed to load proctoring sessions.');
      }
    },
    [clearSensitiveState]
  );

  const loadSessions = useCallback(() => {
    const reqId = ++listReqIdRef.current;
    setLoading(true);
    setError('');
    setPermissionDenied(false);
    return querySessions()
      .then((data) => {
        if (reqId === listReqIdRef.current) applySessionsResponse(data);
      })
      .catch((err) => {
        if (reqId === listReqIdRef.current) handleSessionsFailure(err);
      })
      .finally(() => {
        if (reqId === listReqIdRef.current) setLoading(false);
      });
  }, [querySessions, applySessionsResponse, handleSessionsFailure]);

  useEffect(() => {
    const reqId = ++listReqIdRef.current;
    querySessions()
      .then((data) => {
        if (reqId === listReqIdRef.current) applySessionsResponse(data);
      })
      .catch((err) => {
        if (reqId === listReqIdRef.current) handleSessionsFailure(err);
      })
      .finally(() => {
        if (reqId === listReqIdRef.current) setLoading(false);
      });
    return () => {
      listReqIdRef.current += 1;
    };
  }, [querySessions, applySessionsResponse, handleSessionsFailure]);

  const applySessionBundle = useCallback(
    (results, keepTab) => {
      const [detRes, vidRes, audRes, locRes, tlRes] = results;

      const authFailure = results.find(
        (r) => r.status === 'rejected' && (r.reason?.status === 401 || r.reason?.status === 403)
      );
      if (authFailure) {
        setPermissionDenied(true);
        clearSensitiveState();
        return;
      }

      if (detRes.status === 'fulfilled') {
        const det = detRes.value;
        setDetail(det);
        setDetailError('');
        if (det?.storage_status) setStorageStatus(det.storage_status);
        if (det?.permissions) setPermissions((prev) => ({ ...prev, ...det.permissions }));
        const rec = det?.recording || det || {};
        setReviewStatusDraft(rec.review_status || 'pending_review');
        setReviewNotesDraft('');
        setEvidenceChecked({
          video: false,
          audio: false,
          location: false,
          timeline: false,
        });
      } else {
        setDetail(null);
        setDetailError(detRes.reason?.message || 'Failed to load session detail.');
      }

      if (vidRes.status === 'fulfilled') {
        const v = vidRes.value;
        setVideoEvidence(v);
        if (v?.storage_status) setStorageStatus(v.storage_status);
        const sorted = [...(v?.chunks || [])].sort(
          (a, b) => (Number(a.chunk_index) || 0) - (Number(b.chunk_index) || 0)
        );
        const firstPlayable = sorted.find((c) => buildSafeMediaUrl(getChunkRawUrl(c))) || sorted[0];
        setSelectedVideoChunkId((prev) =>
          keepTab && prev && sorted.some((c) => (c.id ?? c.chunk_index) === prev)
            ? prev
            : firstPlayable
              ? firstPlayable.id ?? firstPlayable.chunk_index
              : null
        );
      } else {
        setVideoEvidence({ chunks: [], gaps: [], failed_count: 0, error: vidRes.reason?.message || 'Failed to load video evidence.' });
      }

      if (audRes.status === 'fulfilled') {
        const a = audRes.value;
        setAudioEvidence(a);
        const sorted = [...(a?.chunks || [])].sort(
          (x, y) => (Number(x.chunk_index) || 0) - (Number(y.chunk_index) || 0)
        );
        const firstPlayable = sorted.find((c) => buildSafeMediaUrl(getChunkRawUrl(c))) || sorted[0];
        setSelectedAudioChunkId((prev) =>
          keepTab && prev && sorted.some((c) => (c.id ?? c.chunk_index) === prev)
            ? prev
            : firstPlayable
              ? firstPlayable.id ?? firstPlayable.chunk_index
              : null
        );
      } else {
        setAudioEvidence({ chunks: [], gaps: [], failed_count: 0, error: audRes.reason?.message || 'Failed to load audio evidence.' });
      }

      if (locRes.status === 'fulfilled') {
        setLocationEvidence(locRes.value);
        setSelectedSampleIdx((prev) => {
          const count = locRes.value?.samples?.length || 0;
          return keepTab && prev < count ? prev : 0;
        });
      } else {
        setLocationEvidence({
          samples: [],
          missing_or_unavailable_events: [],
          error: locRes.reason?.message || 'Failed to load location evidence.',
        });
      }

      if (tlRes.status === 'fulfilled') {
        setTimelineEvents(tlRes.value?.entries || tlRes.value?.events || []);
      } else {
        setTimelineEvents([]);
      }
    },
    [clearSensitiveState]
  );

  const openSession = useCallback(
    async (attemptId, keepTab = false) => {
      if (!attemptId) return;
      const reqId = ++detailReqIdRef.current;
      mediaProbeReqIdRef.current.video += 1;
      mediaProbeReqIdRef.current.audio += 1;
      setSelectedAttemptId(attemptId);
      if (!keepTab) setActivePanelTab('camera');
      setDetailLoading(true);
      setDetailError('');
      setVideoPlaybackError(null);
      setVideoAutoAdvance(false);
      setAudioPlaybackError(null);
      setAudioAutoAdvance(false);
      setAckTargetId(null);
      setAckNote('');

      try {
        const results = await Promise.allSettled([
          adminProctoringAPI.getSessionDetail(attemptId, adminToken),
          adminProctoringAPI.getVideoEvidence(attemptId, adminToken),
          adminProctoringAPI.getAudioEvidence(attemptId, adminToken),
          adminProctoringAPI.getLocationEvidence(attemptId, adminToken),
          adminProctoringAPI.getTimeline(attemptId, adminToken),
        ]);
        if (reqId === detailReqIdRef.current) {
          applySessionBundle(results, keepTab);
        }
      } finally {
        if (reqId === detailReqIdRef.current) {
          setDetailLoading(false);
        }
      }
    },
    [adminToken, applySessionBundle]
  );

  const loadTrackEvidence = useCallback(
    async (attemptId, kind) => {
      if (!attemptId) return;
      const isVideo = kind === 'video';
      const reqId = detailReqIdRef.current;
      if (isVideo) {
        setRefreshingVideoLink(true);
        setVideoPlaybackError(null);
      } else {
        setRefreshingAudioLink(true);
        setAudioPlaybackError(null);
      }
      mediaProbeReqIdRef.current[kind] += 1;

      try {
        const data = isVideo
          ? await adminProctoringAPI.getVideoEvidence(attemptId, adminToken)
          : await adminProctoringAPI.getAudioEvidence(attemptId, adminToken);
        if (reqId !== detailReqIdRef.current) return;
        const sorted = [...(data?.chunks || [])].sort(
          (a, b) => (Number(a.chunk_index) || 0) - (Number(b.chunk_index) || 0)
        );
        const firstPlayable = sorted.find((c) => buildSafeMediaUrl(getChunkRawUrl(c))) || sorted[0];
        if (isVideo) {
          setVideoEvidence(data);
          if (data?.storage_status) setStorageStatus(data.storage_status);
          setSelectedVideoChunkId((prev) =>
            prev && sorted.some((c) => (c.id ?? c.chunk_index) === prev)
              ? prev
              : firstPlayable
                ? firstPlayable.id ?? firstPlayable.chunk_index
                : null
          );
          setVideoAutoAdvance(false);
        } else {
          setAudioEvidence(data);
          setSelectedAudioChunkId((prev) =>
            prev && sorted.some((c) => (c.id ?? c.chunk_index) === prev)
              ? prev
              : firstPlayable
                ? firstPlayable.id ?? firstPlayable.chunk_index
                : null
          );
          setAudioAutoAdvance(false);
        }
      } catch (err) {
        if (reqId !== detailReqIdRef.current) return;
        if (err?.status === 401 || err?.status === 403) {
          setPermissionDenied(true);
          clearSensitiveState();
        } else {
          toast.error(err?.message || `Failed to refresh ${kind} playback link.`);
        }
      } finally {
        if (isVideo) setRefreshingVideoLink(false);
        else setRefreshingAudioLink(false);
      }
    },
    [adminToken, clearSensitiveState]
  );

  if (initialAttemptId && initialAttemptId !== prevInitialAttemptId) {
    setPrevInitialAttemptId(initialAttemptId);
    setSelectedAttemptId(initialAttemptId);
    setActivePanelTab('camera');
    setDetailLoading(true);
    setDetailError('');
    setVideoPlaybackError(null);
    setVideoAutoAdvance(false);
    setAudioPlaybackError(null);
    setAudioAutoAdvance(false);
    setAckTargetId(null);
    setAckNote('');
  }

  useEffect(() => {
    if (!initialAttemptId) return;
    const reqId = ++detailReqIdRef.current;
    Promise.allSettled([
      adminProctoringAPI.getSessionDetail(initialAttemptId, adminToken),
      adminProctoringAPI.getVideoEvidence(initialAttemptId, adminToken),
      adminProctoringAPI.getAudioEvidence(initialAttemptId, adminToken),
      adminProctoringAPI.getLocationEvidence(initialAttemptId, adminToken),
      adminProctoringAPI.getTimeline(initialAttemptId, adminToken),
    ])
      .then((results) => {
        if (reqId === detailReqIdRef.current) applySessionBundle(results, false);
      })
      .finally(() => {
        if (reqId === detailReqIdRef.current) setDetailLoading(false);
      });
    return () => {
      detailReqIdRef.current += 1;
    };
  }, [initialAttemptId, adminToken, applySessionBundle]);

  const videoChunks = useMemo(() => {
    return [...(videoEvidence?.chunks || [])].sort(
      (a, b) => (Number(a.chunk_index) || 0) - (Number(b.chunk_index) || 0)
    );
  }, [videoEvidence]);

  const audioChunks = useMemo(() => {
    return [...(audioEvidence?.chunks || [])].sort(
      (a, b) => (Number(a.chunk_index) || 0) - (Number(b.chunk_index) || 0)
    );
  }, [audioEvidence]);

  const selectedVideoChunk = useMemo(
    () => videoChunks.find((c) => (c.id ?? c.chunk_index) === selectedVideoChunkId) || null,
    [videoChunks, selectedVideoChunkId]
  );
  const selectedAudioChunk = useMemo(
    () => audioChunks.find((c) => (c.id ?? c.chunk_index) === selectedAudioChunkId) || null,
    [audioChunks, selectedAudioChunkId]
  );

  const selectedVideoUrl = buildSafeMediaUrl(getChunkRawUrl(selectedVideoChunk));
  const selectedAudioUrl = buildSafeMediaUrl(getChunkRawUrl(selectedAudioChunk));

  const failedVideoChunks = useMemo(
    () => videoChunks.filter((c) => c.upload_status === 'failed' || c.upload_status === 'missing'),
    [videoChunks]
  );
  const failedAudioChunks = useMemo(
    () => audioChunks.filter((c) => c.upload_status === 'failed' || c.upload_status === 'missing'),
    [audioChunks]
  );
  const videoFailedCount =
    Number(videoEvidence?.gap_summary?.failed_count ?? videoEvidence?.failed_count ?? 0) || 0;
  const audioFailedCount =
    Number(audioEvidence?.gap_summary?.failed_count ?? audioEvidence?.failed_count ?? 0) || 0;

  const videoGaps = useMemo(
    () => videoEvidence?.gap_summary?.missing_indices ?? videoEvidence?.gap_summary?.gaps ?? videoEvidence?.gaps ?? [],
    [videoEvidence]
  );
  const audioGaps = useMemo(
    () => audioEvidence?.gap_summary?.missing_indices ?? audioEvidence?.gap_summary?.gaps ?? audioEvidence?.gaps ?? [],
    [audioEvidence]
  );

  const videoTimelineItems = useMemo(
    () => interleaveChunksAndGaps(videoChunks, videoGaps),
    [videoChunks, videoGaps]
  );
  const audioTimelineItems = useMemo(
    () => interleaveChunksAndGaps(audioChunks, audioGaps),
    [audioChunks, audioGaps]
  );

  const selectedVideoIndex = useMemo(
    () => videoChunks.findIndex((c) => (c.id ?? c.chunk_index) === selectedVideoChunkId),
    [videoChunks, selectedVideoChunkId]
  );
  const selectedAudioIndex = useMemo(
    () => audioChunks.findIndex((c) => (c.id ?? c.chunk_index) === selectedAudioChunkId),
    [audioChunks, selectedAudioChunkId]
  );

  const stepTrackSegment = useCallback(
    (kind, delta, autoPlayNext = false) => {
      const chunks = kind === 'video' ? videoChunks : audioChunks;
      const currentIdx = kind === 'video' ? selectedVideoIndex : selectedAudioIndex;
      if (chunks.length === 0) return;
      let nextIdx = currentIdx + delta;
      if (autoPlayNext) {
        while (nextIdx >= 0 && nextIdx < chunks.length) {
          if (buildSafeMediaUrl(getChunkRawUrl(chunks[nextIdx]))) break;
          nextIdx += delta;
        }
      }
      if (nextIdx < 0 || nextIdx >= chunks.length) {
        if (kind === 'video') setVideoAutoAdvance(false);
        else setAudioAutoAdvance(false);
        return;
      }
      const nextChunk = chunks[nextIdx];
      const nextId = nextChunk.id ?? nextChunk.chunk_index;
      mediaProbeReqIdRef.current[kind] += 1;
      if (kind === 'video') {
        setSelectedVideoChunkId(nextId);
        setVideoPlaybackError(null);
        setVideoAutoAdvance(autoPlayNext);
      } else {
        setSelectedAudioChunkId(nextId);
        setAudioPlaybackError(null);
        setAudioAutoAdvance(autoPlayNext);
      }
    },
    [videoChunks, audioChunks, selectedVideoIndex, selectedAudioIndex]
  );

  const handleMediaError = useCallback(
    (kind, mediaEvent, rawUrl, safeUrl, evidenceObj) => {
      const mediaError = mediaEvent?.currentTarget?.error || null;
      const initial = classifyPlaybackErrorFromMediaEvent(mediaError, rawUrl, evidenceObj, kind);
      const setErr = kind === 'video' ? setVideoPlaybackError : setAudioPlaybackError;
      const probeId = ++mediaProbeReqIdRef.current[kind];
      setErr(initial);
      if (kind === 'video') setVideoAutoAdvance(false);
      else setAudioAutoAdvance(false);

      if (initial.kind === 'deleted' || initial.kind === 'expired' || !safeUrl || typeof fetch !== 'function') {
        return;
      }

      fetch(safeUrl, { method: 'GET', headers: { Range: 'bytes=0-0' } })
        .then(async (res) => {
          if (probeId !== mediaProbeReqIdRef.current[kind]) return;
          if (res.status === 410) {
            let msg = `This ${kind} segment has been deleted or its retention period expired (HTTP 410).`;
            try {
              const payload = await res.json();
              if (payload?.error) msg = `${payload.error} (HTTP 410)`;
            } catch {
              // ignore non-JSON body
            }
            setErr({ kind: 'deleted', code: '410', message: msg, canRefresh: false });
          } else if (res.status === 422) {
            let code = 'chunk_corrupted';
            try {
              const payload = await res.json();
              if (payload?.data?.code) code = payload.data.code;
            } catch {
              // ignore non-JSON body
            }
            setErr({
              kind: 'corrupted',
              code: '422',
              message: `Integrity check failed (HTTP 422 · ${code}). This ${kind} segment failed SHA-256 verification and cannot be played.`,
              canRefresh: false,
            });
          } else if (res.status === 403) {
            setErr({
              kind: 'expired',
              code: '403',
              message: `The signed playback link for this ${kind} segment has expired or been rejected (HTTP 403). Refresh the link to try again.`,
              canRefresh: true,
            });
          }
        })
        .catch(() => {
          // Keep MediaError classification if network probe is unavailable.
        });
    },
    []
  );

  const sortedTimeline = useMemo(() => {
    return [...timelineEvents].sort((a, b) => {
      const ta = parseTimelineMs(a);
      const tb = parseTimelineMs(b);
      if (ta === null && tb === null) {
        return String(a?.id || '').localeCompare(String(b?.id || ''));
      }
      if (ta === null) return 1;
      if (tb === null) return -1;
      if (ta !== tb) return ta - tb;
      return String(a?.id || '').localeCompare(String(b?.id || ''));
    });
  }, [timelineEvents]);

  const audioEvents = useMemo(() => {
    const dedicated = Array.isArray(audioEvidence?.audio_events) ? audioEvidence.audio_events : [];
    const seen = new Set(dedicated.map((e) => e.id));
    const merged = [...dedicated];
    sortedTimeline.forEach((e) => {
      if (classifyEventCategory(e) === 'audio' && (!e.id || !seen.has(e.id))) {
        merged.push(e);
      }
    });
    return merged;
  }, [audioEvidence, sortedTimeline]);

  const locationPermissionEvents = useMemo(
    () => locationEvidence?.missing_or_unavailable_events ?? locationEvidence?.permission_events ?? [],
    [locationEvidence]
  );
  const locationGaps = useMemo(
    () => (Array.isArray(locationEvidence?.gaps) ? locationEvidence.gaps : []),
    [locationEvidence]
  );

  const filteredTimeline = useMemo(() => {
    if (timelineFilter === 'all') return sortedTimeline;
    if (timelineFilter === 'unacked') {
      return sortedTimeline.filter((e) => e?.source === 'proctoring_event' && e?.id && !e.acknowledged_at && !e.acknowledged_by);
    }
    return sortedTimeline.filter((e) => classifyEventCategory(e) === timelineFilter);
  }, [sortedTimeline, timelineFilter]);

  const locationSamples = locationEvidence?.samples || [];
  const selectedSample = locationSamples[selectedSampleIdx] || locationSamples[0] || null;
  const initialLoc = locationEvidence?.initial_summary || locationEvidence?.initial || (locationSamples[0] || null);
  const latestLoc = locationEvidence?.latest_summary || locationEvidence?.latest || (locationSamples.length > 0 ? locationSamples[locationSamples.length - 1] : null);

  const handleAcknowledgeEvent = async (evt) => {
    if (!evt?.id || evt.source !== 'proctoring_event') return;
    setAckBusyId(evt.id);
    try {
      await adminProctoringAPI.acknowledgeEvent(
        evt.id,
        { review_note: ackNote.trim() },
        adminToken
      );
      toast.success('Event marked as reviewed.');
      setAckTargetId(null);
      setAckNote('');
      const tl = await adminProctoringAPI.getTimeline(selectedAttemptId, adminToken);
      setTimelineEvents(tl?.entries || tl?.events || []);
    } catch (err) {
      if (err.status === 401 || err.status === 403) {
        setPermissionDenied(true);
        clearSensitiveState();
      } else {
        toast.error(err.message || 'Failed to mark event reviewed');
      }
    } finally {
      setAckBusyId(null);
    }
  };

  const handleSubmitReview = async (e) => {
    e.preventDefault();
    if (!selectedAttemptId) return;
    setSubmittingReview(true);
    try {
      await adminProctoringAPI.submitReview(
        selectedAttemptId,
        {
          review_status: reviewStatusDraft,
          internal_notes: reviewNotesDraft.trim(),
          evidence_checked: evidenceChecked,
        },
        adminToken
      );
      toast.success('Proctoring review saved.');
      setReviewNotesDraft('');
      await Promise.all([openSession(selectedAttemptId, true), loadSessions()]);
    } catch (err) {
      if (err.status === 401 || err.status === 403) {
        setPermissionDenied(true);
        clearSensitiveState();
      } else {
        toast.error(err.message || 'Failed to submit proctoring review');
      }
    } finally {
      setSubmittingReview(false);
    }
  };

  const closeDrawer = () => {
    detailReqIdRef.current += 1;
    mediaProbeReqIdRef.current.video += 1;
    mediaProbeReqIdRef.current.audio += 1;
    setSelectedAttemptId(null);
    setDetail(null);
    setVideoEvidence(null);
    setAudioEvidence(null);
    setLocationEvidence(null);
    setTimelineEvents([]);
    setVideoPlaybackError(null);
    setVideoAutoAdvance(false);
    setAudioPlaybackError(null);
    setAudioAutoAdvance(false);
  };

  if (permissionDenied) {
    return (
      <div className="p-8 rounded-xl border border-red-200 dark:border-red-900 bg-red-50/70 dark:bg-red-950/30 text-center space-y-2">
        <ShieldAlert className="w-8 h-8 text-red-500 mx-auto" />
        <h3 className="text-sm font-bold text-red-700 dark:text-red-300">Access Restricted</h3>
        <p className="text-xs text-red-600 dark:text-red-400">
          Your role does not have permission to view proctoring recordings, location logs, or submit evidence reviews.
        </p>
      </div>
    );
  }

  const totalPages = Math.max(1, Math.ceil(total / pageSize));
  const detailRec = detail?.recording || detail || {};
  const detailCandidateId = detail?.candidate?.id || detail?.candidate_id || '';
  const detailCandidateName = detail?.candidate_name || detail?.candidate?.name || 'Candidate';
  const detailCandidateEmail = detail?.candidate_email || detail?.candidate?.email || '';
  const detailRoundName = detail?.round_name || detail?.round?.name || 'Assessment Round';
  const detailJobTitle = detail?.job_title || detail?.session?.job_title || '';
  const reviewHistory = detail?.reviews || detail?.review_history || [];
  const canReview = permissions?.can_review === true;

  return (
    <div className="space-y-5">
      {/* Header & Human-Only Notice */}
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-3">
        <div>
          <h2 className="text-base font-bold text-slate-900 dark:text-white flex items-center gap-2">
            <ShieldCheck className="w-5 h-5 text-blue-500" />
            Proctoring Evidence Review
          </h2>
          <p className="text-xs text-slate-500 dark:text-zinc-400 mt-0.5">
            Proctoring review never automatically rejects, disqualifies, or hires a candidate.
            {adminRole ? ` Signed in as ${adminRole}.` : ''}
          </p>
        </div>
        <button
          type="button"
          onClick={() => loadSessions()}
          className="self-start sm:self-auto px-3 py-1.5 rounded-lg text-xs font-semibold bg-slate-100 hover:bg-slate-200 dark:bg-zinc-900 dark:hover:bg-zinc-800 text-slate-700 dark:text-zinc-200 border border-slate-200 dark:border-zinc-700 flex items-center gap-1.5 transition"
        >
          <RefreshCw className={`w-3.5 h-3.5 ${loading ? 'animate-spin' : ''}`} />
          Refresh Sessions
        </button>
      </div>

      {/* Honest Storage Status Banner */}
      <StorageBanner storageStatus={storageStatus} />

      {/* Filters */}
      <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-4 gap-3">
        <div className="relative">
          <Search className="w-4 h-4 text-slate-400 absolute left-3 top-2.5" />
          <input
            type="text"
            value={search}
            onChange={(e) => {
              setSearch(e.target.value);
              setPage(1);
            }}
            placeholder="Search candidate, email, job, or round..."
            className="w-full pl-9 pr-3 py-2 text-xs rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-900 dark:text-zinc-100"
          />
        </div>
        <select
          aria-label="Filter by review status"
          value={reviewStatusFilter}
          onChange={(e) => {
            setReviewStatusFilter(e.target.value);
            setPage(1);
          }}
          className="px-3 py-2 text-xs rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Review Statuses</option>
          {REVIEW_STATUS_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
        <select
          aria-label="Filter by recording status"
          value={recordingStatusFilter}
          onChange={(e) => {
            setRecordingStatusFilter(e.target.value);
            setPage(1);
          }}
          className="px-3 py-2 text-xs rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Recording Statuses</option>
          {RECORDING_STATUS_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
        <select
          aria-label="Filter by session state"
          value={sessionStateFilter}
          onChange={(e) => {
            setSessionStateFilter(e.target.value);
            setPage(1);
          }}
          className="px-3 py-2 text-xs rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-800 text-slate-900 dark:text-zinc-100"
        >
          <option value="">All Session States</option>
          {SESSION_STATE_OPTIONS.map((opt) => (
            <option key={opt.value} value={opt.value}>
              {opt.label}
            </option>
          ))}
        </select>
      </div>

      {/* Sessions Table */}
      {loading ? (
        <div className="py-14 text-center text-xs text-slate-500 dark:text-zinc-400">
          Loading proctoring sessions...
        </div>
      ) : error ? (
        <div className="p-4 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-xs text-red-700 dark:text-red-300">
          {error}
        </div>
      ) : sessions.length === 0 ? (
        <div className="py-12 text-center rounded-xl border border-dashed border-slate-300 dark:border-zinc-800 text-xs text-slate-500 dark:text-zinc-400">
          No proctoring sessions match these filters.
        </div>
      ) : (
        <div className="overflow-x-auto border border-slate-200 dark:border-zinc-800 rounded-xl">
          <table className="w-full text-left border-collapse text-xs">
            <thead className="bg-slate-50 dark:bg-zinc-900/80 text-slate-500 dark:text-zinc-400 uppercase tracking-wider text-[10px]">
              <tr>
                <th className="py-3 px-4">Candidate</th>
                <th className="py-3 px-4">Assessment Round</th>
                <th className="py-3 px-4">Recording / State</th>
                <th className="py-3 px-4">Evidence Summary</th>
                <th className="py-3 px-4">Review Status</th>
                <th className="py-3 px-4">Last Activity</th>
                <th className="py-3 px-4 text-right">Action</th>
              </tr>
            </thead>
            <tbody className="divide-y divide-slate-200 dark:divide-zinc-800">
              {sessions.map((item) => {
                const attemptId = item.attempt_id || item.id;
                const videoCount = Number(item.video_chunks_uploaded ?? item.video_chunks_count ?? 0);
                const audioCount = Number(item.audio_chunks_uploaded ?? item.audio_chunks_count ?? 0);
                const gpsCount = Number(item.location_samples_count ?? 0);
                const gapCount = Number(item.gap_count ?? 0);
                const failCount = Number(item.failed_chunks_count ?? 0);
                return (
                  <tr key={attemptId} className="hover:bg-slate-50/70 dark:hover:bg-zinc-900/40">
                    <td className="py-3 px-4">
                      <div className="font-semibold text-slate-900 dark:text-white">
                        {item.candidate?.name || item.candidate_name || 'Candidate'}
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-zinc-400">
                        {item.candidate?.email || item.candidate_email || '—'}
                      </div>
                    </td>
                    <td className="py-3 px-4">
                      <div className="font-medium text-slate-800 dark:text-zinc-200">
                        {item.round?.name || item.round_name || 'Round'}
                      </div>
                      <div className="text-[11px] text-slate-500 dark:text-zinc-400">
                        {item.session?.job_title || item.job_title || item.session?.name || item.session_name || '—'}
                      </div>
                    </td>
                    <td className="py-3 px-4 space-y-1">
                      <div>
                        <span
                          className={`inline-flex px-2 py-0.5 rounded border text-[10px] font-semibold ${
                            RECORDING_BADGE[item.recording_status] || RECORDING_BADGE.pending
                          }`}
                        >
                          {humanizeToken(item.recording_status || 'pending')}
                        </span>
                      </div>
                      {item.session_state && (
                        <div className="text-[10px] text-slate-500 dark:text-zinc-400">
                          State: {humanizeToken(item.session_state)}
                        </div>
                      )}
                    </td>
                    <td className="py-3 px-4">
                      <div className="flex flex-wrap items-center gap-1.5 text-[10px] font-semibold">
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300">
                          <Video className="w-3 h-3" /> {videoCount}
                        </span>
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300">
                          <Mic className="w-3 h-3" /> {audioCount}
                        </span>
                        <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-slate-700 dark:text-zinc-300">
                          <MapPin className="w-3 h-3" /> {gpsCount}
                        </span>
                        {(gapCount > 0 || failCount > 0) && (
                          <span className="inline-flex items-center gap-1 px-1.5 py-0.5 rounded bg-amber-50 text-amber-700 border border-amber-200 dark:bg-amber-950/40 dark:text-amber-300 dark:border-amber-900">
                            <AlertTriangle className="w-3 h-3" />
                            {gapCount > 0 ? `${gapCount} gap${gapCount > 1 ? 's' : ''}` : ''}
                            {gapCount > 0 && failCount > 0 ? ' · ' : ''}
                            {failCount > 0 ? `${failCount} fail` : ''}
                          </span>
                        )}
                      </div>
                    </td>
                    <td className="py-3 px-4">
                      <span
                        className={`inline-flex px-2 py-0.5 rounded border text-[10px] font-semibold ${
                          REVIEW_BADGE[item.review_status] || REVIEW_BADGE.pending_review
                        }`}
                      >
                        {REVIEW_LABEL[item.review_status] || humanizeToken(item.review_status || 'pending_review')}
                      </span>
                    </td>
                    <td className="py-3 px-4 text-[11px] text-slate-500 dark:text-zinc-400">
                      {fmtDate(item.last_heartbeat_at || item.recording_ended_at || item.updated_at || item.recording_started_at || item.created_at)}
                    </td>
                    <td className="py-3 px-4 text-right">
                      <button
                        type="button"
                        onClick={() => openSession(attemptId, false)}
                        className="px-3 py-1 rounded-lg bg-slate-900 dark:bg-zinc-100 text-white dark:text-zinc-900 font-semibold text-xs hover:opacity-90 transition"
                      >
                        Inspect
                      </button>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>
      )}

      {/* Pagination */}
      {total > pageSize && (
        <div className="flex items-center justify-between text-xs text-slate-500 dark:text-zinc-400">
          <span>
            Page {page} of {totalPages} ({total} total)
          </span>
          <div className="flex gap-2">
            <button
              type="button"
              disabled={page <= 1}
              onClick={() => setPage((p) => Math.max(1, p - 1))}
              className="px-3 py-1 rounded-lg border border-slate-200 dark:border-zinc-700 disabled:opacity-40 flex items-center gap-1"
            >
              <ChevronLeft className="w-3.5 h-3.5" /> Prev
            </button>
            <button
              type="button"
              disabled={page >= totalPages}
              onClick={() => setPage((p) => Math.min(totalPages, p + 1))}
              className="px-3 py-1 rounded-lg border border-slate-200 dark:border-zinc-700 disabled:opacity-40 flex items-center gap-1"
            >
              Next <ChevronRight className="w-3.5 h-3.5" />
            </button>
          </div>
        </div>
      )}

      {/* Detail Slide-Over Drawer (z-[70] so it layers cleanly even over CandidateDetailDrawer modal) */}
      {selectedAttemptId && (
        <div className="fixed inset-0 z-[70] bg-black/65 backdrop-blur-sm flex justify-end">
          <div className="w-full max-w-4xl h-full bg-white dark:bg-[#0d0d11] border-l border-slate-200 dark:border-zinc-800 shadow-2xl flex flex-col overflow-hidden">
            {/* Drawer Header */}
            <div className="p-4 border-b border-slate-200 dark:border-zinc-800 flex items-start justify-between gap-3 bg-slate-50/70 dark:bg-[#121217]">
              <div className="min-w-0">
                <div className="flex flex-wrap items-center gap-2">
                  <h3 className="text-sm font-bold text-slate-900 dark:text-white truncate">
                    {detail ? `${detailCandidateName} — ${detailRoundName}` : 'Loading Proctoring Evidence...'}
                  </h3>
                  {detail && (
                    <span
                      className={`px-2 py-0.5 rounded border text-[10px] font-bold ${
                        REVIEW_BADGE[detailRec.review_status] || REVIEW_BADGE.pending_review
                      }`}
                    >
                      {REVIEW_LABEL[detailRec.review_status] || humanizeToken(detailRec.review_status || 'pending_review')}
                    </span>
                  )}
                </div>
                {detail && (
                  <p className="text-[11px] text-slate-500 dark:text-zinc-400 mt-0.5 truncate">
                    {detailCandidateEmail ? `${detailCandidateEmail} · ` : ''}
                    {detailJobTitle ? `${detailJobTitle} · ` : ''}
                    Recording: {humanizeToken(detailRec.recording_status || 'pending')}
                    {detailRec.session_state ? ` · State: ${humanizeToken(detailRec.session_state)}` : ''}
                    <span className="font-mono ml-2 text-[10px] opacity-75">{selectedAttemptId}</span>
                  </p>
                )}
              </div>
              <div className="flex items-center gap-2 shrink-0">
                <button
                  type="button"
                  onClick={() => openSession(selectedAttemptId, true)}
                  className="p-1.5 rounded-lg border border-slate-200 dark:border-zinc-700 text-slate-500 hover:text-slate-900 dark:hover:text-white"
                  title="Refresh evidence"
                >
                  <RefreshCw className={`w-4 h-4 ${detailLoading ? 'animate-spin' : ''}`} />
                </button>
                <button
                  type="button"
                  onClick={closeDrawer}
                  aria-label="Close proctoring drawer"
                  className="p-1.5 rounded-lg hover:bg-slate-100 dark:hover:bg-zinc-800 text-slate-500"
                >
                  <X className="w-4 h-4" />
                </button>
              </div>
            </div>

            {/* Policy reminder strip */}
            <div className="px-4 py-2 border-b border-slate-200 dark:border-zinc-800 bg-blue-50/50 dark:bg-blue-950/20 text-[11px] text-blue-800 dark:text-blue-200 flex items-center gap-2">
              <Info className="w-3.5 h-3.5 shrink-0" />
              <span>
                Proctoring review is strictly separate from assessment score review and never automatically rejects, disqualifies, or hires a candidate. All decisions require human judgment.
              </span>
            </div>

            {/* Section 10A Session & Retention Metadata */}
            {detail && <SessionMetadataCard detail={detail} />}

            {/* Consent Snapshot Overview */}
            {(detail || !detailLoading) && (
              <ConsentSnapshotCard
                key={selectedAttemptId || 'none'}
                consentSnapshot={detail?.consent_snapshot}
              />
            )}

            {/* 5 Sub-Tabs */}
            <div className="px-4 py-2 border-b border-slate-200 dark:border-zinc-800 flex flex-wrap gap-1.5 bg-white dark:bg-[#121217]">
              {[
                { id: 'camera', label: 'A. Camera Review', icon: <Video className="w-3.5 h-3.5" />, badge: videoChunks.length },
                { id: 'audio', label: 'B. Audio Review', icon: <Mic className="w-3.5 h-3.5" />, badge: audioChunks.length },
                { id: 'location', label: 'C. Location Review', icon: <MapPin className="w-3.5 h-3.5" />, badge: locationSamples.length },
                { id: 'timeline', label: 'D. Unified Timeline', icon: <Clock className="w-3.5 h-3.5" />, badge: sortedTimeline.length },
                { id: 'review', label: 'E. Human Review Decision', icon: <FileCheck2 className="w-3.5 h-3.5" />, badge: reviewHistory.length },
              ].map(({ id, label, icon, badge }) => (
                <button
                  key={id}
                  type="button"
                  onClick={() => setActivePanelTab(id)}
                  className={`px-3 py-1.5 rounded-lg text-xs font-semibold flex items-center gap-1.5 transition ${
                    activePanelTab === id
                      ? 'bg-slate-900 text-white dark:bg-zinc-100 dark:text-zinc-950 shadow-sm'
                      : 'text-slate-600 dark:text-zinc-400 hover:bg-slate-100 dark:hover:bg-zinc-800'
                  }`}
                >
                  {icon}
                  <span>{label}</span>
                  <span
                    className={`px-1.5 py-0.2 rounded-full text-[10px] font-bold ${
                      activePanelTab === id
                        ? 'bg-white/20 text-white dark:bg-zinc-900/15 dark:text-zinc-900'
                        : 'bg-slate-100 dark:bg-zinc-800 text-slate-500 dark:text-zinc-400'
                    }`}
                  >
                    {badge}
                  </span>
                </button>
              ))}
            </div>

            {/* Panel Body */}
            <div className="flex-1 overflow-y-auto p-5 space-y-5 text-xs">
              {detailLoading && !detail ? (
                <div className="py-20 text-center text-slate-500 dark:text-zinc-400">
                  Loading proctoring evidence...
                </div>
              ) : (
                <>
                  {detailError && (
                    <div className="p-3 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300">
                      {detailError}
                    </div>
                  )}

                  {/* Section 10F Assessment Results (strictly separate from Proctoring Review) */}
                  {detail?.assessment_summary && (
                    <AssessmentSummaryCard
                      summary={detail.assessment_summary}
                      candidateId={detailCandidateId}
                      onOpenReviews={onOpenReviews}
                    />
                  )}

                  {/* A. Camera Review */}
                  {activePanelTab === 'camera' && (
                    <div className="space-y-4">
                      <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900/50 px-3.5 py-2.5 text-[11px] text-slate-600 dark:text-zinc-300 flex items-start gap-2">
                        <Info className="w-4 h-4 shrink-0 mt-0.5 text-slate-400" />
                        <span>
                          <strong>Capture reliability notice:</strong> Browser camera capture is not guaranteed to be uninterrupted. Network instability, device sleep, hardware disconnects, or revoked permissions can produce missing segments without indicating misconduct.
                        </span>
                      </div>

                      {isStorageUnverified(videoEvidence?.storage_status || storageStatus) && (
                        <StorageBanner storageStatus={videoEvidence?.storage_status || storageStatus} compact />
                      )}

                      {videoEvidence?.error && (
                        <div className="p-3 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300 text-[11px]">
                          {videoEvidence.error}
                        </div>
                      )}

                      {/* Video Player */}
                      <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-950 overflow-hidden">
                        {selectedVideoChunk && selectedVideoUrl ? (
                          <div className="space-y-2 p-2">
                            <video
                              key={selectedVideoUrl}
                              controls
                              autoPlay={videoAutoAdvance}
                              preload="metadata"
                              playsInline
                              src={selectedVideoUrl}
                              onLoadedData={() => setVideoPlaybackError(null)}
                              onEnded={() => stepTrackSegment('video', 1, true)}
                              onError={(e) =>
                                handleMediaError(
                                  'video',
                                  e,
                                  getChunkRawUrl(selectedVideoChunk),
                                  selectedVideoUrl,
                                  videoEvidence
                                )
                              }
                              className="w-full max-h-[380px] rounded-lg bg-black"
                            />
                            <div className="px-2 pb-1 flex flex-wrap items-center justify-between gap-2 text-[11px] text-zinc-300">
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-semibold">
                                  Segment #{selectedVideoChunk.chunk_index} ({fmtShortTime(selectedVideoChunk.started_at)} → {fmtShortTime(selectedVideoChunk.ended_at)})
                                </span>
                                {videoChunks.length > 0 && selectedVideoIndex >= 0 && (
                                  <span className="px-1.5 py-0.5 rounded bg-zinc-800 text-zinc-200 text-[10px] font-semibold">
                                    Segment {selectedVideoIndex + 1} of {videoChunks.length}
                                  </span>
                                )}
                              </div>
                              <div className="flex flex-wrap items-center gap-2">
                                <span className="font-mono text-zinc-400">
                                  {fmtBytes(selectedVideoChunk.size_bytes)} · {fmtDurationMs(selectedVideoChunk.duration_ms)}
                                  {selectedVideoChunk.mime_type ? ` · ${selectedVideoChunk.mime_type}` : ''}
                                  {selectedVideoChunk.sha256_checksum ? (
                                    <span title={selectedVideoChunk.sha256_checksum}>
                                      {` · SHA-256: ${truncateHash(selectedVideoChunk.sha256_checksum)}`}
                                    </span>
                                  ) : null}
                                </span>
                                <div className="flex items-center gap-1">
                                  <button
                                    type="button"
                                    disabled={selectedVideoIndex <= 0}
                                    onClick={() => stepTrackSegment('video', -1, false)}
                                    className="px-2 py-0.5 rounded bg-zinc-800 hover:bg-zinc-700 disabled:opacity-40 text-zinc-100 text-[10px] font-semibold inline-flex items-center gap-0.5"
                                  >
                                    <ChevronLeft className="w-3 h-3" /> Prev Segment
                                  </button>
                                  <button
                                    type="button"
                                    disabled={selectedVideoIndex < 0 || selectedVideoIndex >= videoChunks.length - 1}
                                    onClick={() => stepTrackSegment('video', 1, false)}
                                    className="px-2 py-0.5 rounded bg-zinc-800 hover:bg-zinc-700 disabled:opacity-40 text-zinc-100 text-[10px] font-semibold inline-flex items-center gap-0.5"
                                  >
                                    Next Segment <ChevronRight className="w-3 h-3" />
                                  </button>
                                </div>
                              </div>
                            </div>
                          </div>
                        ) : (
                          <div className="h-52 flex flex-col items-center justify-center gap-2 text-zinc-400 px-6 text-center">
                            <WifiOff className="w-7 h-7 opacity-60" />
                            <p className="text-xs font-medium">
                              {selectedVideoChunk
                                ? 'No valid signed playback URL is available for this video segment.'
                                : 'No camera segments uploaded for this session.'}
                            </p>
                          </div>
                        )}
                      </div>

                      {videoPlaybackError && (
                        <div className="p-3 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                          <div className="flex items-start gap-2">
                            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                            <span>{videoPlaybackError.message}</span>
                          </div>
                          {videoPlaybackError.canRefresh && (
                            <button
                              type="button"
                              disabled={refreshingVideoLink}
                              onClick={() => loadTrackEvidence(selectedAttemptId, 'video')}
                              className="px-2.5 py-1 rounded-lg bg-red-600 hover:bg-red-500 disabled:opacity-40 text-white font-semibold text-[11px] inline-flex items-center gap-1 shrink-0"
                            >
                              <RefreshCw className={`w-3 h-3 ${refreshingVideoLink ? 'animate-spin' : ''}`} />
                              Refresh Playback Link
                            </button>
                          )}
                        </div>
                      )}

                      {/* Segment Selector (interleaved chronologically with missing-chunk gaps) */}
                      <div className="space-y-2">
                        <h4 className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                          <Layers className="w-4 h-4 text-blue-500" />
                          Ordered Camera Segments ({videoChunks.length})
                        </h4>
                        {videoTimelineItems.length === 0 ? (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">No camera chunks recorded.</p>
                        ) : (
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            {videoTimelineItems.map((entry) => {
                              if (entry.kind === 'gap') {
                                const gapLabel =
                                  entry.end_index > entry.chunk_index
                                    ? `MISSING GAP: indices ${entry.chunk_index}–${entry.end_index}`
                                    : `MISSING GAP: index ${entry.chunk_index}`;
                                return (
                                  <div
                                    key={entry.key}
                                    data-testid={`video-gap-${entry.chunk_index}`}
                                    className="p-3 rounded-xl border border-dashed border-amber-300 dark:border-amber-800 bg-amber-50/70 dark:bg-amber-950/25 text-amber-800 dark:text-amber-200 space-y-1"
                                  >
                                    <div className="flex items-center justify-between gap-2">
                                      <span className="font-bold flex items-center gap-1">
                                        <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                                        {gapLabel}
                                      </span>
                                      <span className="px-1.5 py-0.5 rounded border border-amber-300 dark:border-amber-800 text-[10px] font-semibold">
                                        Missing
                                      </span>
                                    </div>
                                    <p className="text-[10px] opacity-90">
                                      {entry.gap?.reason || entry.gap?.message || 'Segment was not uploaded or verified.'}
                                    </p>
                                  </div>
                                );
                              }
                              const chunk = entry.chunk;
                              const cid = chunk.id ?? chunk.chunk_index;
                              const active = cid === selectedVideoChunkId;
                              const safeUrl = buildSafeMediaUrl(getChunkRawUrl(chunk));
                              return (
                                <button
                                  key={entry.key}
                                  type="button"
                                  onClick={() => {
                                    mediaProbeReqIdRef.current.video += 1;
                                    setSelectedVideoChunkId(cid);
                                    setVideoPlaybackError(null);
                                    setVideoAutoAdvance(false);
                                  }}
                                  className={`text-left p-3 rounded-xl border transition space-y-1 ${
                                    active
                                      ? 'border-blue-500 bg-blue-50/70 dark:bg-blue-950/30'
                                      : 'border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40 hover:border-slate-300 dark:hover:border-zinc-700'
                                  }`}
                                >
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="font-bold text-slate-900 dark:text-white">
                                      Segment #{chunk.chunk_index}
                                    </span>
                                    <span
                                      className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold ${
                                        CHUNK_BADGE[chunk.upload_status] || CHUNK_BADGE.presigned
                                      }`}
                                    >
                                      {humanizeToken(chunk.upload_status || 'presigned')}
                                    </span>
                                  </div>
                                  <div className="text-[11px] text-slate-500 dark:text-zinc-400">
                                    {fmtShortTime(chunk.started_at)} → {fmtShortTime(chunk.ended_at)}
                                  </div>
                                  <div className="flex items-center justify-between text-[10px] text-slate-500 dark:text-zinc-400 font-mono">
                                    <span>{fmtBytes(chunk.size_bytes)} · {fmtDurationMs(chunk.duration_ms)}</span>
                                    <span>{safeUrl ? 'Playable URL' : 'No URL'}</span>
                                  </div>
                                  {(chunk.mime_type || chunk.sha256_checksum) && (
                                    <div className="text-[10px] text-slate-400 dark:text-zinc-500 font-mono truncate" title={chunk.sha256_checksum || ''}>
                                      {chunk.mime_type || ''}
                                      {chunk.mime_type && chunk.sha256_checksum ? ' · ' : ''}
                                      {chunk.sha256_checksum ? truncateHash(chunk.sha256_checksum) : ''}
                                    </div>
                                  )}
                                  {chunk.error_message && (
                                    <p className="text-[10px] text-red-600 dark:text-red-400 truncate" title={chunk.error_message}>
                                      {chunk.error_message}
                                    </p>
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>

                      {/* Missing Segment Gaps */}
                      <div className="space-y-2 border-t border-slate-200 dark:border-zinc-800 pt-4">
                        <h4 className="font-bold text-slate-900 dark:text-white">
                          Missing Segment Gaps ({videoGaps.length})
                        </h4>
                        <GapList gaps={videoGaps} kindLabel="video" />
                      </div>

                      {/* Upload Failures */}
                      <div className="space-y-2 border-t border-slate-200 dark:border-zinc-800 pt-4">
                        <h4 className="font-bold text-slate-900 dark:text-white">
                          Upload Failures ({Math.max(videoFailedCount, failedVideoChunks.length)})
                        </h4>
                        {failedVideoChunks.length === 0 && videoFailedCount === 0 ? (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">No failed camera uploads recorded.</p>
                        ) : (
                          <ul className="space-y-1.5">
                            {failedVideoChunks.map((c) => (
                              <li
                                key={`vf-${c.id ?? c.chunk_index}`}
                                className="px-3 py-2 rounded-lg border border-red-200 dark:border-red-900/60 bg-red-50/60 dark:bg-red-950/20 text-[11px] text-red-800 dark:text-red-200 flex flex-wrap justify-between gap-2"
                              >
                                <span className="font-semibold">
                                  Segment #{c.chunk_index} ({humanizeToken(c.upload_status)}) · Retries: {c.retry_count || 0}
                                </span>
                                <span>{c.error_message || 'Upload failed'}</span>
                              </li>
                            ))}
                            {failedVideoChunks.length === 0 && videoFailedCount > 0 && (
                              <li className="px-3 py-2 rounded-lg border border-red-200 dark:border-red-900/60 bg-red-50/60 dark:bg-red-950/20 text-[11px] text-red-800 dark:text-red-200">
                                {videoFailedCount} failed upload(s) reported by server.
                              </li>
                            )}
                          </ul>
                        )}
                      </div>
                    </div>
                  )}

                  {/* B. Audio Review */}
                  {activePanelTab === 'audio' && (
                    <div className="space-y-4">
                      <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900/50 px-3.5 py-2.5 text-[11px] text-slate-600 dark:text-zinc-300 flex items-start gap-2">
                        <Info className="w-4 h-4 shrink-0 mt-0.5 text-slate-400" />
                        <span>
                          <strong>No automated voice or cheating detection:</strong> No automated voice, speech, background-noise, or cheating detection is performed on audio recordings. Review is strictly human-led.
                        </span>
                      </div>

                      {isStorageUnverified(audioEvidence?.storage_status || storageStatus) && (
                        <StorageBanner storageStatus={audioEvidence?.storage_status || storageStatus} compact />
                      )}

                      {audioEvidence?.error && (
                        <div className="p-3 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300 text-[11px]">
                          {audioEvidence.error}
                        </div>
                      )}

                      {/* Audio Player */}
                      <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900/70 p-4 space-y-2.5">
                        <div className="flex flex-wrap items-center justify-between gap-2">
                          <div className="flex flex-wrap items-center gap-2">
                            <span className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                              <Volume2 className="w-4 h-4 text-blue-500" />
                              {selectedAudioChunk ? `Audio Segment #${selectedAudioChunk.chunk_index}` : 'Audio Playback'}
                            </span>
                            {audioChunks.length > 0 && selectedAudioIndex >= 0 && (
                              <span className="px-1.5 py-0.5 rounded bg-slate-200 dark:bg-zinc-800 text-slate-700 dark:text-zinc-200 text-[10px] font-semibold">
                                Segment {selectedAudioIndex + 1} of {audioChunks.length}
                              </span>
                            )}
                          </div>
                          {selectedAudioChunk && (
                            <span className="font-mono text-[10px] text-slate-500 dark:text-zinc-400">
                              {fmtBytes(selectedAudioChunk.size_bytes)} · {fmtDurationMs(selectedAudioChunk.duration_ms)}
                              {selectedAudioChunk.mime_type ? ` · ${selectedAudioChunk.mime_type}` : ''}
                              {selectedAudioChunk.sha256_checksum ? (
                                <span title={selectedAudioChunk.sha256_checksum}>
                                  {` · SHA-256: ${truncateHash(selectedAudioChunk.sha256_checksum)}`}
                                </span>
                              ) : null}
                            </span>
                          )}
                        </div>
                        {selectedAudioChunk && selectedAudioUrl ? (
                          <div className="space-y-2">
                            <audio
                              key={selectedAudioUrl}
                              controls
                              autoPlay={audioAutoAdvance}
                              preload="metadata"
                              src={selectedAudioUrl}
                              onLoadedData={() => setAudioPlaybackError(null)}
                              onEnded={() => stepTrackSegment('audio', 1, true)}
                              onError={(e) =>
                                handleMediaError(
                                  'audio',
                                  e,
                                  getChunkRawUrl(selectedAudioChunk),
                                  selectedAudioUrl,
                                  audioEvidence
                                )
                              }
                              className="w-full"
                            />
                            <div className="flex items-center justify-end gap-1.5">
                              <button
                                type="button"
                                disabled={selectedAudioIndex <= 0}
                                onClick={() => stepTrackSegment('audio', -1, false)}
                                className="px-2 py-1 rounded border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-800 disabled:opacity-40 text-[10px] font-semibold inline-flex items-center gap-0.5"
                              >
                                <ChevronLeft className="w-3 h-3" /> Prev Segment
                              </button>
                              <button
                                type="button"
                                disabled={selectedAudioIndex < 0 || selectedAudioIndex >= audioChunks.length - 1}
                                onClick={() => stepTrackSegment('audio', 1, false)}
                                className="px-2 py-1 rounded border border-slate-200 dark:border-zinc-700 bg-white dark:bg-zinc-800 disabled:opacity-40 text-[10px] font-semibold inline-flex items-center gap-0.5"
                              >
                                Next Segment <ChevronRight className="w-3 h-3" />
                              </button>
                            </div>
                          </div>
                        ) : (
                          <div className="py-5 text-center text-[11px] text-slate-500 dark:text-zinc-400">
                            {selectedAudioChunk
                              ? 'No valid signed playback URL is available for this audio segment.'
                              : 'No audio segments uploaded for this session.'}
                          </div>
                        )}
                      </div>

                      {audioPlaybackError && (
                        <div className="p-3 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300 flex flex-wrap items-center justify-between gap-2 text-[11px]">
                          <div className="flex items-start gap-2">
                            <AlertTriangle className="w-4 h-4 shrink-0 mt-0.5" />
                            <span>{audioPlaybackError.message}</span>
                          </div>
                          {audioPlaybackError.canRefresh && (
                            <button
                              type="button"
                              disabled={refreshingAudioLink}
                              onClick={() => loadTrackEvidence(selectedAttemptId, 'audio')}
                              className="px-2.5 py-1 rounded-lg bg-red-600 hover:bg-red-500 disabled:opacity-40 text-white font-semibold text-[11px] inline-flex items-center gap-1 shrink-0"
                            >
                              <RefreshCw className={`w-3 h-3 ${refreshingAudioLink ? 'animate-spin' : ''}`} />
                              Refresh Playback Link
                            </button>
                          )}
                        </div>
                      )}

                      {/* Audio Segment Selector (interleaved chronologically with missing-chunk gaps) */}
                      <div className="space-y-2">
                        <h4 className="font-bold text-slate-900 dark:text-white">
                          Ordered Audio Segments ({audioChunks.length})
                        </h4>
                        {audioTimelineItems.length === 0 ? (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">No audio chunks recorded.</p>
                        ) : (
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            {audioTimelineItems.map((entry) => {
                              if (entry.kind === 'gap') {
                                const gapLabel =
                                  entry.end_index > entry.chunk_index
                                    ? `MISSING GAP: indices ${entry.chunk_index}–${entry.end_index}`
                                    : `MISSING GAP: index ${entry.chunk_index}`;
                                return (
                                  <div
                                    key={entry.key}
                                    data-testid={`audio-gap-${entry.chunk_index}`}
                                    className="p-3 rounded-xl border border-dashed border-amber-300 dark:border-amber-800 bg-amber-50/70 dark:bg-amber-950/25 text-amber-800 dark:text-amber-200 space-y-1"
                                  >
                                    <div className="flex items-center justify-between gap-2">
                                      <span className="font-bold flex items-center gap-1">
                                        <AlertTriangle className="w-3.5 h-3.5 shrink-0" />
                                        {gapLabel}
                                      </span>
                                      <span className="px-1.5 py-0.5 rounded border border-amber-300 dark:border-amber-800 text-[10px] font-semibold">
                                        Missing
                                      </span>
                                    </div>
                                    <p className="text-[10px] opacity-90">
                                      {entry.gap?.reason || entry.gap?.message || 'Segment was not uploaded or verified.'}
                                    </p>
                                  </div>
                                );
                              }
                              const chunk = entry.chunk;
                              const cid = chunk.id ?? chunk.chunk_index;
                              const active = cid === selectedAudioChunkId;
                              const safeUrl = buildSafeMediaUrl(getChunkRawUrl(chunk));
                              return (
                                <button
                                  key={entry.key}
                                  type="button"
                                  onClick={() => {
                                    mediaProbeReqIdRef.current.audio += 1;
                                    setSelectedAudioChunkId(cid);
                                    setAudioPlaybackError(null);
                                    setAudioAutoAdvance(false);
                                  }}
                                  className={`text-left p-3 rounded-xl border transition space-y-1 ${
                                    active
                                      ? 'border-blue-500 bg-blue-50/70 dark:bg-blue-950/30'
                                      : 'border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40 hover:border-slate-300 dark:hover:border-zinc-700'
                                  }`}
                                >
                                  <div className="flex items-center justify-between gap-2">
                                    <span className="font-bold text-slate-900 dark:text-white">
                                      Audio #{chunk.chunk_index}
                                    </span>
                                    <span
                                      className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold ${
                                        CHUNK_BADGE[chunk.upload_status] || CHUNK_BADGE.presigned
                                      }`}
                                    >
                                      {humanizeToken(chunk.upload_status || 'presigned')}
                                    </span>
                                  </div>
                                  <div className="text-[11px] text-slate-500 dark:text-zinc-400">
                                    {fmtShortTime(chunk.started_at)} → {fmtShortTime(chunk.ended_at)}
                                  </div>
                                  <div className="flex items-center justify-between text-[10px] text-slate-500 dark:text-zinc-400 font-mono">
                                    <span>{fmtBytes(chunk.size_bytes)} · {fmtDurationMs(chunk.duration_ms)}</span>
                                    <span>{safeUrl ? 'Playable URL' : 'No URL'}</span>
                                  </div>
                                  {(chunk.mime_type || chunk.sha256_checksum) && (
                                    <div className="text-[10px] text-slate-400 dark:text-zinc-500 font-mono truncate" title={chunk.sha256_checksum || ''}>
                                      {chunk.mime_type || ''}
                                      {chunk.mime_type && chunk.sha256_checksum ? ' · ' : ''}
                                      {chunk.sha256_checksum ? truncateHash(chunk.sha256_checksum) : ''}
                                    </div>
                                  )}
                                </button>
                              );
                            })}
                          </div>
                        )}
                      </div>

                      {/* Missing Audio Gaps */}
                      <div className="space-y-2 border-t border-slate-200 dark:border-zinc-800 pt-4">
                        <h4 className="font-bold text-slate-900 dark:text-white">
                          Missing Segments / Gaps ({audioGaps.length})
                        </h4>
                        <GapList gaps={audioGaps} kindLabel="audio" />
                      </div>

                      {/* Failed Audio Chunks */}
                      <div className="space-y-2 border-t border-slate-200 dark:border-zinc-800 pt-4">
                        <h4 className="font-bold text-slate-900 dark:text-white">
                          Failed Audio Chunks ({Math.max(audioFailedCount, failedAudioChunks.length)})
                        </h4>
                        {failedAudioChunks.length === 0 && audioFailedCount === 0 ? (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">No failed audio chunks recorded.</p>
                        ) : (
                          <ul className="space-y-1.5">
                            {failedAudioChunks.map((c) => (
                              <li
                                key={`af-${c.id ?? c.chunk_index}`}
                                className="px-3 py-2 rounded-lg border border-red-200 dark:border-red-900/60 bg-red-50/60 dark:bg-red-950/20 text-[11px] text-red-800 dark:text-red-200 flex flex-wrap justify-between gap-2"
                              >
                                <span className="font-semibold">
                                  Audio #{c.chunk_index} ({humanizeToken(c.upload_status)}) · Retries: {c.retry_count || 0}
                                </span>
                                <span>{c.error_message || 'Upload failed'}</span>
                              </li>
                            ))}
                            {failedAudioChunks.length === 0 && audioFailedCount > 0 && (
                              <li className="px-3 py-2 rounded-lg border border-red-200 dark:border-red-900/60 bg-red-50/60 dark:bg-red-950/20 text-[11px] text-red-800 dark:text-red-200">
                                {audioFailedCount} failed audio upload(s) reported by server.
                              </li>
                            )}
                          </ul>
                        )}
                      </div>

                      {/* Audio Permission / Disconnection Events */}
                      <div className="space-y-2 border-t border-slate-200 dark:border-zinc-800 pt-4">
                        <h4 className="font-bold text-slate-900 dark:text-white">
                          Audio Permission &amp; Disconnection Events ({audioEvents.length})
                        </h4>
                        {audioEvents.length === 0 ? (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                            No audio permission or disconnection events recorded.
                          </p>
                        ) : (
                          <ul className="space-y-1.5">
                            {audioEvents.map((evt, i) => (
                              <li
                                key={evt.id || `ae-${i}`}
                                className="p-2.5 rounded-lg border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/50 text-[11px] space-y-0.5"
                              >
                                <div className="flex justify-between gap-2">
                                  <span className="font-semibold text-slate-800 dark:text-zinc-200">
                                    {humanizeToken(evt.event_type)}
                                  </span>
                                  <span className="text-slate-400">{fmtDate(evt.occurred_at || evt.timestamp)}</span>
                                </div>
                                {evt.details && Object.keys(evt.details).length > 0 && (
                                  <p className="text-slate-500 dark:text-zinc-400 font-mono text-[10px]">
                                    {JSON.stringify(evt.details)}
                                  </p>
                                )}
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    </div>
                  )}

                  {/* C. Location Review */}
                  {activePanelTab === 'location' && (
                    <div className="space-y-4">
                      <div className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-slate-50 dark:bg-zinc-900/50 px-3.5 py-2.5 text-[11px] text-slate-600 dark:text-zinc-300 flex items-start gap-2">
                        <Info className="w-4 h-4 shrink-0 mt-0.5 text-slate-400" />
                        <span>
                          <strong>Location disclaimer:</strong>{' '}
                          {locationEvidence?.disclaimer
                            ? `${locationEvidence.disclaimer} `
                            : ''}
                          Browser GPS is not guaranteed uninterrupted or exact (indoors, Wi-Fi triangulation, and VPNs affect accuracy) and is NOT proof of identity or cheating.
                        </span>
                      </div>

                      {locationEvidence?.error && (
                        <div className="p-3 rounded-xl border border-red-200 dark:border-red-900 bg-red-50 dark:bg-red-950/30 text-red-700 dark:text-red-300 text-[11px]">
                          {locationEvidence.error}
                        </div>
                      )}

                      {/* Summary Cards */}
                      <div className="grid grid-cols-2 sm:grid-cols-4 gap-3">
                        <div className="p-3 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40">
                          <div className="text-[10px] text-slate-400 uppercase font-bold">Mode</div>
                          <div className="font-semibold text-slate-900 dark:text-white mt-0.5">
                            {humanizeToken(locationEvidence?.location_mode || detailRec.location_mode || '—')}
                          </div>
                        </div>
                        <div className="p-3 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40">
                          <div className="text-[10px] text-slate-400 uppercase font-bold">Samples</div>
                          <div className="font-semibold text-slate-900 dark:text-white mt-0.5">
                            {locationSamples.length}
                          </div>
                        </div>
                        <div className="p-3 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40">
                          <div className="text-[10px] text-slate-400 uppercase font-bold">Reported Drift</div>
                          <div className="font-semibold text-slate-900 dark:text-white mt-0.5">
                            {fmtMeters(locationEvidence?.location_drift_m ?? detailRec.location_drift_m)}
                          </div>
                        </div>
                        <div className="p-3 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40">
                          <div className="text-[10px] text-slate-400 uppercase font-bold">Latest Accuracy</div>
                          <div className="font-semibold text-slate-900 dark:text-white mt-0.5">
                            {latestLoc?.accuracy_m !== undefined ? fmtMeters(latestLoc.accuracy_m) : '—'}
                          </div>
                        </div>
                      </div>

                      {/* Zero-dependency interactive SVG Coordinate Plot */}
                      <LocationSvgPlot
                        samples={locationSamples}
                        selectedIndex={selectedSampleIdx}
                        onSelect={setSelectedSampleIdx}
                        initialPoint={initialLoc}
                      />

                      {/* Selected Sample Detail */}
                      {selectedSample && (
                        <div className="p-3.5 rounded-xl border border-blue-200 dark:border-blue-900/60 bg-blue-50/50 dark:bg-blue-950/20 flex flex-wrap items-center justify-between gap-3 text-[11px]">
                          <div className="space-y-1">
                            <div className="font-bold text-slate-900 dark:text-white">
                              Selected Sample #{selectedSampleIdx + 1} · {fmtDate(selectedSample.captured_at)}
                            </div>
                            <div
                              className="font-mono text-slate-700 dark:text-zinc-300"
                              title="Coordinates are rounded to 3 decimal places (~111m precision) by the server."
                            >
                              Lat {fmtCoord(selectedSample.latitude)}, Lng {fmtCoord(selectedSample.longitude)}{' '}
                              <span className="font-sans text-[10px] text-slate-500 dark:text-zinc-400">
                                (rounded to ~111m)
                              </span>{' '}
                              · Accuracy {fmtMeters(selectedSample.accuracy_m)} · Drift{' '}
                              {fmtMeters(
                                selectedSample.drift_m ??
                                  (initialLoc
                                    ? haversineMeters(
                                        initialLoc.latitude,
                                        initialLoc.longitude,
                                        selectedSample.latitude,
                                        selectedSample.longitude
                                      )
                                    : null)
                              )}
                            </div>
                          </div>
                          {buildSafeOsmUrl(selectedSample.latitude, selectedSample.longitude) && (
                            <a
                              href={buildSafeOsmUrl(selectedSample.latitude, selectedSample.longitude)}
                              target="_blank"
                              rel="noopener noreferrer"
                              className="px-3 py-1.5 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-700 text-blue-600 dark:text-blue-400 font-semibold inline-flex items-center gap-1.5 hover:underline"
                            >
                              Open in OpenStreetMap <ExternalLink className="w-3.5 h-3.5" />
                            </a>
                          )}
                        </div>
                      )}

                      {/* Full Sample Table */}
                      <div className="space-y-2">
                        <h4 className="font-bold text-slate-900 dark:text-white">
                          Location Samples ({locationSamples.length})
                        </h4>
                        {locationSamples.length === 0 ? (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                            No periodic GPS samples recorded for this attempt.
                          </p>
                        ) : (
                          <div className="overflow-x-auto border border-slate-200 dark:border-zinc-800 rounded-xl">
                            <table className="w-full text-left border-collapse text-[11px]">
                              <thead className="bg-slate-50 dark:bg-zinc-900/80 text-slate-500 dark:text-zinc-400 uppercase text-[10px]">
                                <tr>
                                  <th className="py-2 px-3">#</th>
                                  <th className="py-2 px-3">Timestamp</th>
                                  <th
                                    className="py-2 px-3"
                                    title="Coordinates are rounded to 3 decimal places (~111m precision) by the server."
                                  >
                                    Coordinates <span className="normal-case font-normal opacity-80">(rounded to ~111m)</span>
                                  </th>
                                  <th className="py-2 px-3">Accuracy</th>
                                  <th className="py-2 px-3">Drift from Initial</th>
                                  <th className="py-2 px-3">Map</th>
                                </tr>
                              </thead>
                              <tbody className="divide-y divide-slate-200 dark:divide-zinc-800">
                                {locationSamples.map((s, idx) => {
                                  const osmUrl = buildSafeOsmUrl(s.latitude, s.longitude);
                                  const drift =
                                    s.drift_m ??
                                    (initialLoc
                                      ? haversineMeters(initialLoc.latitude, initialLoc.longitude, s.latitude, s.longitude)
                                      : null);
                                  const selected = idx === selectedSampleIdx;
                                  return (
                                    <tr
                                      key={s.id || `loc-${idx}`}
                                      onClick={() => setSelectedSampleIdx(idx)}
                                      className={`cursor-pointer ${
                                        selected
                                          ? 'bg-blue-50/70 dark:bg-blue-950/30'
                                          : 'hover:bg-slate-50 dark:hover:bg-zinc-900/40'
                                      }`}
                                    >
                                      <td className="py-2 px-3 font-bold">{idx + 1}</td>
                                      <td className="py-2 px-3">{fmtDate(s.captured_at)}</td>
                                      <td
                                        className="py-2 px-3 font-mono"
                                        title="Coordinates are rounded to 3 decimal places (~111m precision) by the server."
                                      >
                                        {fmtCoord(s.latitude)}, {fmtCoord(s.longitude)}
                                      </td>
                                      <td className="py-2 px-3">{fmtMeters(s.accuracy_m)}</td>
                                      <td className="py-2 px-3">{fmtMeters(drift)}</td>
                                      <td className="py-2 px-3">
                                        {osmUrl ? (
                                          <a
                                            href={osmUrl}
                                            target="_blank"
                                            rel="noopener noreferrer"
                                            onClick={(e) => e.stopPropagation()}
                                            className="text-blue-600 dark:text-blue-400 hover:underline inline-flex items-center gap-1"
                                          >
                                            OSM <ExternalLink className="w-3 h-3" />
                                          </a>
                                        ) : (
                                          '—'
                                        )}
                                      </td>
                                    </tr>
                                  );
                                })}
                              </tbody>
                            </table>
                          </div>
                        )}
                      </div>

                      {/* Location Sampling Gaps */}
                      {locationGaps.length > 0 && (
                        <div className="space-y-2 border-t border-slate-200 dark:border-zinc-800 pt-4">
                          <h4 className="font-bold text-slate-900 dark:text-white">
                            Location Sampling Gaps ({locationGaps.length})
                            <span className="ml-2 text-[10px] font-normal text-slate-500 dark:text-zinc-400">
                              Expected interval: {locationEvidence?.gps_interval_seconds ?? locationEvidence?.gps_sampling_interval_seconds ?? 60}s
                            </span>
                          </h4>
                          <ul className="space-y-1.5">
                            {locationGaps.map((g, i) => (
                              <li
                                key={`loc-gap-${i}`}
                                className="px-3 py-2 rounded-lg border border-amber-200 dark:border-amber-900/60 bg-amber-50/60 dark:bg-amber-950/20 text-[11px] text-amber-800 dark:text-amber-200 flex flex-wrap items-center justify-between gap-2"
                              >
                                <span className="font-semibold">
                                  {fmtShortTime(g.from_at)} → {fmtShortTime(g.to_at)}
                                </span>
                                <span>
                                  {g.gap_seconds}s gap (~{g.expected_samples_missed ?? 1} missed sample{Number(g.expected_samples_missed ?? 1) === 1 ? '' : 's'})
                                </span>
                              </li>
                            ))}
                          </ul>
                        </div>
                      )}

                      {/* Permission / Unavailable Events */}
                      <div className="space-y-2 border-t border-slate-200 dark:border-zinc-800 pt-4">
                        <h4 className="font-bold text-slate-900 dark:text-white">
                          Permission &amp; Unavailable Events ({locationPermissionEvents.length})
                        </h4>
                        {locationPermissionEvents.length === 0 ? (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                            No location permission or unavailable events recorded.
                          </p>
                        ) : (
                          <ul className="space-y-1.5">
                            {locationPermissionEvents.map((evt, i) => (
                              <li
                                key={evt.id || `lpe-${i}`}
                                className="p-2.5 rounded-lg border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/50 text-[11px] space-y-0.5"
                              >
                                <div className="flex justify-between gap-2">
                                  <span className="font-semibold text-slate-800 dark:text-zinc-200">
                                    {humanizeToken(evt.event_type || evt.status || 'location_event')}
                                  </span>
                                  <span className="text-slate-400">{fmtDate(evt.occurred_at || evt.timestamp)}</span>
                                </div>
                                {evt.details && Object.keys(evt.details).length > 0 && (
                                  <p className="text-slate-500 dark:text-zinc-400 font-mono text-[10px]">
                                    {JSON.stringify(evt.details)}
                                  </p>
                                )}
                              </li>
                            ))}
                          </ul>
                        )}
                      </div>
                    </div>
                  )}

                  {/* D. Unified Timeline */}
                  {activePanelTab === 'timeline' && (
                    <div className="space-y-4">
                      <div className="flex flex-wrap gap-1.5">
                        {[
                          ['all', 'All'],
                          ['unacked', 'Unreviewed'],
                          ['camera', 'Camera'],
                          ['audio', 'Audio'],
                          ['location', 'Location'],
                          ['consent', 'Consent'],
                          ['lifecycle', 'Assessment'],
                        ].map(([id, label]) => (
                          <button
                            key={id}
                            type="button"
                            onClick={() => setTimelineFilter(id)}
                            className={`px-2.5 py-1 rounded-lg text-[11px] font-semibold border transition ${
                              timelineFilter === id
                                ? 'bg-blue-600 text-white border-blue-600'
                                : 'bg-white dark:bg-zinc-900 text-slate-600 dark:text-zinc-300 border-slate-200 dark:border-zinc-800'
                            }`}
                          >
                            {label}
                          </button>
                        ))}
                      </div>

                      {filteredTimeline.length === 0 ? (
                        <div className="py-10 text-center rounded-xl border border-dashed border-slate-300 dark:border-zinc-800 text-xs text-slate-500 dark:text-zinc-400">
                          No timeline events match this filter.
                        </div>
                      ) : (
                        <ol className="space-y-2.5 border-l-2 border-slate-200 dark:border-zinc-800 pl-4">
                          {filteredTimeline.map((evt, idx) => {
                            const category = classifyEventCategory(evt);
                            const sev = String(evt.severity || 'info').toLowerCase();
                            const acked = Boolean(evt.acknowledged_at || evt.acknowledged_by);
                            const canAck = evt.source === 'proctoring_event' && Boolean(evt.id) && canReview;
                            const isAckOpen = ackTargetId === evt.id;

                            return (
                              <li
                                key={evt.id || `tl-${idx}`}
                                className="rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40 p-3 space-y-2"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    <span className="px-2 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-[10px] font-bold uppercase text-slate-600 dark:text-zinc-300">
                                      {category}
                                    </span>
                                    <span className="font-bold text-slate-900 dark:text-white">
                                      {evt.summary || humanizeToken(evt.event_type || evt.title || 'Event')}
                                    </span>
                                    <span
                                      className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold uppercase ${
                                        SEVERITY_BADGE[sev] || SEVERITY_BADGE.info
                                      }`}
                                    >
                                      {sev}
                                    </span>
                                  </div>
                                  <span className="text-[11px] text-slate-400 flex items-center gap-1">
                                    <Clock className="w-3 h-3" />
                                    {fmtDate(evt.occurred_at || evt.timestamp || evt.created_at)}
                                    {evt.duration_ms ? ` · ${fmtDurationMs(evt.duration_ms)}` : ''}
                                  </span>
                                </div>

                                {evt.details && typeof evt.details === 'object' && Object.keys(evt.details).length > 0 && (
                                  <div className="text-[11px] text-slate-600 dark:text-zinc-300 bg-slate-50 dark:bg-zinc-950/60 rounded-lg px-2.5 py-1.5 font-mono break-all">
                                    {JSON.stringify(evt.details)}
                                  </div>
                                )}

                                <div className="flex flex-wrap items-center justify-between gap-2 pt-1">
                                  {acked ? (
                                    <div className="flex flex-wrap items-center gap-1.5 text-[11px] text-emerald-700 dark:text-emerald-300">
                                      <CheckCircle2 className="w-3.5 h-3.5" />
                                      <span>
                                        Reviewed by <strong>{evt.acknowledged_by || 'reviewer'}</strong>
                                        {evt.acknowledged_at ? ` · ${fmtDate(evt.acknowledged_at)}` : ''}
                                        {evt.review_note ? ` — "${evt.review_note}"` : ''}
                                      </span>
                                    </div>
                                  ) : canAck ? (
                                    isAckOpen ? (
                                      <div className="w-full flex flex-col sm:flex-row gap-2">
                                        <input
                                          type="text"
                                          value={ackNote}
                                          onChange={(e) => setAckNote(e.target.value)}
                                          placeholder="Optional internal review note..."
                                          className="flex-1 px-2.5 py-1.5 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-700 text-[11px]"
                                        />
                                        <div className="flex gap-1.5">
                                          <button
                                            type="button"
                                            disabled={ackBusyId === evt.id}
                                            onClick={() => handleAcknowledgeEvent(evt)}
                                            className="px-3 py-1.5 rounded-lg bg-emerald-600 hover:bg-emerald-500 text-white font-semibold text-[11px] disabled:opacity-40"
                                          >
                                            {ackBusyId === evt.id ? 'Saving...' : 'Save'}
                                          </button>
                                          <button
                                            type="button"
                                            onClick={() => {
                                              setAckTargetId(null);
                                              setAckNote('');
                                            }}
                                            className="px-2.5 py-1.5 rounded-lg border border-slate-200 dark:border-zinc-700 text-[11px]"
                                          >
                                            Cancel
                                          </button>
                                        </div>
                                      </div>
                                    ) : (
                                      <button
                                        type="button"
                                        onClick={() => {
                                          setAckTargetId(evt.id);
                                          setAckNote('');
                                        }}
                                        className="px-2.5 py-1 rounded-lg bg-slate-100 hover:bg-slate-200 dark:bg-zinc-800 dark:hover:bg-zinc-700 text-slate-700 dark:text-zinc-200 text-[11px] font-semibold flex items-center gap-1"
                                      >
                                        <CheckCircle2 className="w-3.5 h-3.5" /> Mark Reviewed
                                      </button>
                                    )
                                  ) : (
                                    <span className="text-[10px] text-slate-400">Lifecycle record</span>
                                  )}
                                </div>
                              </li>
                            );
                          })}
                        </ol>
                      )}
                    </div>
                  )}

                  {/* E. Human Review Decision */}
                  {activePanelTab === 'review' && (
                    <div className="space-y-5">
                      <div className="rounded-xl border border-amber-200 dark:border-amber-900/60 bg-amber-50/70 dark:bg-amber-950/30 p-3.5 text-xs text-amber-900 dark:text-amber-200 flex items-start gap-2">
                        <ShieldCheck className="w-4 h-4 shrink-0 mt-0.5 text-amber-600 dark:text-amber-400" />
                        <span>
                          <strong>Proctoring review never automatically rejects, disqualifies, or hires a candidate.</strong>{' '}
                          Recording a review status creates an append-only internal audit record and does not modify pipeline stage or notify the candidate.
                        </span>
                      </div>

                      <form
                        onSubmit={handleSubmitReview}
                        className="p-4 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40 space-y-4"
                      >
                        <h4 className="font-bold text-slate-900 dark:text-white">Record Human Review Decision</h4>

                        {!canReview && (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                            Read-only role: you do not have permission to submit proctoring review decisions.
                          </p>
                        )}

                        <div className="space-y-1.5">
                          <label htmlFor="proctoring-review-status" className="font-semibold text-slate-700 dark:text-zinc-300 block">
                            Review Status
                          </label>
                          <select
                            id="proctoring-review-status"
                            disabled={!canReview}
                            value={reviewStatusDraft}
                            onChange={(e) => setReviewStatusDraft(e.target.value)}
                            className="w-full sm:w-72 px-3 py-2 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-700 text-xs disabled:opacity-50"
                          >
                            {REVIEW_STATUS_OPTIONS.map((opt) => (
                              <option key={opt.value} value={opt.value}>
                                {opt.label}
                              </option>
                            ))}
                          </select>
                        </div>

                        <div className="space-y-2">
                          <div className="font-semibold text-slate-700 dark:text-zinc-300">Evidence Checked</div>
                          <div className="grid grid-cols-1 sm:grid-cols-2 gap-2">
                            {EVIDENCE_ITEMS.map((item) => (
                              <label
                                key={item.key}
                                className="flex items-center gap-2 p-2.5 rounded-lg border border-slate-200 dark:border-zinc-800 bg-slate-50/70 dark:bg-zinc-950/40 cursor-pointer text-[11px]"
                              >
                                <input
                                  type="checkbox"
                                  disabled={!canReview}
                                  checked={Boolean(evidenceChecked[item.key])}
                                  onChange={(e) =>
                                    setEvidenceChecked((prev) => ({
                                      ...prev,
                                      [item.key]: e.target.checked,
                                    }))
                                  }
                                />
                                <span>{item.label}</span>
                              </label>
                            ))}
                          </div>
                        </div>

                        <div className="space-y-1.5">
                          <label htmlFor="proctoring-internal-notes" className="font-semibold text-slate-700 dark:text-zinc-300 block">
                            Internal Reviewer Notes{' '}
                            <span className="font-normal text-amber-700 dark:text-amber-300">
                              (Internal only — never shown to candidates)
                            </span>
                          </label>
                          <textarea
                            id="proctoring-internal-notes"
                            rows={4}
                            disabled={!canReview}
                            value={reviewNotesDraft}
                            onChange={(e) => setReviewNotesDraft(e.target.value)}
                            placeholder="Document factual observations, gaps noted, follow-up context, or rationale..."
                            className="w-full px-3 py-2 rounded-lg bg-white dark:bg-zinc-900 border border-slate-200 dark:border-zinc-700 text-xs disabled:opacity-50"
                          />
                        </div>

                        <div className="flex justify-end">
                          <button
                            type="submit"
                            disabled={!canReview || submittingReview}
                            className="px-4 py-2 rounded-lg bg-blue-600 hover:bg-blue-500 disabled:opacity-40 text-white font-bold text-xs transition"
                          >
                            {submittingReview ? 'Submitting...' : 'Submit Review'}
                          </button>
                        </div>
                      </form>

                      {/* Chronological Review History */}
                      <div className="space-y-2 border-t border-slate-200 dark:border-zinc-800 pt-4">
                        <h4 className="font-bold text-slate-900 dark:text-white flex items-center gap-1.5">
                          <Clock className="w-4 h-4 text-blue-500" />
                          Review History ({reviewHistory.length})
                        </h4>
                        {reviewHistory.length === 0 ? (
                          <p className="text-[11px] text-slate-500 dark:text-zinc-400">
                            No human proctoring reviews submitted yet.
                          </p>
                        ) : (
                          <ol className="space-y-2">
                            {reviewHistory.map((rev, idx) => (
                              <li
                                key={rev.id || `rev-${idx}`}
                                className="p-3 rounded-xl border border-slate-200 dark:border-zinc-800 bg-white dark:bg-zinc-900/40 space-y-1.5 text-[11px]"
                              >
                                <div className="flex flex-wrap items-center justify-between gap-2">
                                  <div className="flex flex-wrap items-center gap-1.5">
                                    <span className="font-bold text-slate-900 dark:text-white">
                                      {rev.reviewer_email || 'Reviewer'}
                                    </span>
                                    <span className="px-1.5 py-0.5 rounded bg-slate-100 dark:bg-zinc-800 text-[10px] text-slate-600 dark:text-zinc-300">
                                      {rev.reviewer_role || 'reviewer'}
                                    </span>
                                  </div>
                                  <span className="text-slate-400">{fmtDate(rev.created_at)}</span>
                                </div>
                                <div className="flex flex-wrap items-center gap-1.5">
                                  {rev.previous_status && (
                                    <>
                                      <span
                                        className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold ${
                                          REVIEW_BADGE[rev.previous_status] || REVIEW_BADGE.pending_review
                                        }`}
                                      >
                                        {REVIEW_LABEL[rev.previous_status] || humanizeToken(rev.previous_status)}
                                      </span>
                                      <span className="text-slate-400">→</span>
                                    </>
                                  )}
                                  <span
                                    className={`px-1.5 py-0.5 rounded border text-[10px] font-semibold ${
                                      REVIEW_BADGE[rev.review_status] || REVIEW_BADGE.pending_review
                                    }`}
                                  >
                                    {REVIEW_LABEL[rev.review_status] || humanizeToken(rev.review_status)}
                                  </span>
                                </div>
                                {rev.evidence_checked && typeof rev.evidence_checked === 'object' && (
                                  <div className="flex flex-wrap gap-1">
                                    {Object.entries(rev.evidence_checked)
                                      .filter(([, v]) => Boolean(v))
                                      .map(([k]) => (
                                        <span
                                          key={k}
                                          className="px-1.5 py-0.5 rounded bg-emerald-50 dark:bg-emerald-950/30 border border-emerald-200 dark:border-emerald-900 text-emerald-700 dark:text-emerald-300 text-[10px]"
                                        >
                                          ✓ {humanizeToken(k)}
                                        </span>
                                      ))}
                                  </div>
                                )}
                                {rev.internal_notes && (
                                  <p className="text-slate-700 dark:text-zinc-300 whitespace-pre-wrap pt-1 border-t border-slate-100 dark:border-zinc-800">
                                    {rev.internal_notes}
                                  </p>
                                )}
                              </li>
                            ))}
                          </ol>
                        )}
                      </div>
                    </div>
                  )}
                </>
              )}
            </div>
          </div>
        </div>
      )}
    </div>
  );
}
