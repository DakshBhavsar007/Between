import { describe, it, expect, beforeEach, afterEach, vi } from 'vitest';
import {
  PRODUCTION_BACKEND_ORIGINS,
  resolveBackendOrigin,
  fetchWithBackendFailover,
  resetBackendOrigin,
} from '../backendResolver';

describe('backendResolver — 3-backend health race & failover', () => {
  const origFetch = globalThis.fetch;

  beforeEach(() => {
    resetBackendOrigin();
    vi.stubEnv('VITE_BACKEND_URLS', PRODUCTION_BACKEND_ORIGINS.join(','));
    vi.stubEnv('VITE_API_URL', '');
  });

  afterEach(() => {
    globalThis.fetch = origFetch;
    vi.unstubAllEnvs();
    resetBackendOrigin();
  });

  it('probes all 3 origins via /health and selects the first healthy responder', async () => {
    const calledUrls = [];
    globalThis.fetch = vi.fn((url) => {
      calledUrls.push(String(url));
      if (String(url).includes('apibackup1.between.indevs.in/health')) {
        return Promise.resolve({ ok: true, status: 200 });
      }
      if (String(url).includes('/health')) {
        return Promise.resolve({ ok: false, status: 503 });
      }
      return Promise.resolve({ ok: true, status: 200 });
    });

    const winner = await resolveBackendOrigin({ force: true });
    expect(winner).toBe('https://apibackup1.between.indevs.in');
    expect(calledUrls).toContain('https://api.between.indevs.in/health');
    expect(calledUrls).toContain('https://apibackup.between.indevs.in/health');
    expect(calledUrls).toContain('https://apibackup1.between.indevs.in/health');

    // Subsequent call reuses winner without re-probing /health
    globalThis.fetch.mockClear();
    await fetchWithBackendFailover('/api/v1/health');
    expect(globalThis.fetch).toHaveBeenCalledTimes(1);
    expect(globalThis.fetch.mock.calls[0][0]).toBe('https://apibackup1.between.indevs.in/api/v1/health');
  });

  it('re-races and fails over when the cached origin hits a network error', async () => {
    let activeHealthy = 'https://apibackup.between.indevs.in';
    globalThis.fetch = vi.fn((url) => {
      const u = String(url);
      if (u.endsWith('/health')) {
        return Promise.resolve({ ok: u.startsWith(activeHealthy), status: u.startsWith(activeHealthy) ? 200 : 503 });
      }
      if (u.startsWith('https://apibackup.between.indevs.in/')) {
        activeHealthy = 'https://api.between.indevs.in';
        return Promise.reject(new TypeError('Failed to fetch'));
      }
      return Promise.resolve({ ok: true, status: 200 });
    });

    const res = await fetchWithBackendFailover('/api/v1/test/ping');
    expect(res.ok).toBe(true);
    expect(globalThis.fetch.mock.calls.some((c) => String(c[0]) === 'https://api.between.indevs.in/api/v1/test/ping')).toBe(true);
  });
});
