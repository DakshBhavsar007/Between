import fs from 'node:fs';
import path from 'node:path';
import { describe, it, expect, vi, beforeEach, afterEach } from 'vitest';
import { render, screen, cleanup } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { AppShell } from '../../../App';

vi.mock('../../user/UserApplications', () => ({
  default: () => <div data-testid="user-applications-page">UserApplications</div>,
}));

vi.mock('../../LoginPage', () => ({
  default: () => <div data-testid="login-page">LoginPage</div>,
}));

vi.mock('../MyApplicationsPage', () => {
  throw new Error('MyApplicationsPage must not be imported or rendered by App.jsx');
});

describe('App.jsx seeker applications route', () => {
  const originalScrollTo = window.scrollTo;
  const originalDocScrollTo = document.documentElement.scrollTo;
  const originalBodyScrollTo = document.body.scrollTo;

  beforeEach(() => {
    localStorage.clear();
    window.scrollTo = vi.fn();
    document.documentElement.scrollTo = vi.fn();
    document.body.scrollTo = vi.fn();
  });

  afterEach(() => {
    cleanup();
    localStorage.clear();
    window.scrollTo = originalScrollTo;
    document.documentElement.scrollTo = originalDocScrollTo;
    document.body.scrollTo = originalBodyScrollTo;
  });

  it('does not import or reference MyApplicationsPage in App.jsx', () => {
    const appPath = path.resolve(process.cwd(), 'src/App.jsx');
    const source = fs.readFileSync(appPath, 'utf8');

    expect(source).not.toContain('MyApplicationsPage');
    expect(source).toContain(
      '<Route path="/jobs/applications" element={<SeekerProtectedRoute><UserApplications /></SeekerProtectedRoute>} />'
    );
  });

  it('redirects unauthenticated visitors from /jobs/applications to /jobs/login', async () => {
    render(
      <AppShell
        routerComponent={MemoryRouter}
        routerProps={{ initialEntries: ['/jobs/applications'] }}
      />
    );

    expect(await screen.findByTestId('login-page')).toBeInTheDocument();
    expect(screen.queryByTestId('user-applications-page')).not.toBeInTheDocument();
  });

  it('renders UserApplications on /jobs/applications for authenticated seekers', async () => {
    localStorage.setItem('vish_seeker_token', 'test-seeker-token');

    render(
      <AppShell
        routerComponent={MemoryRouter}
        routerProps={{ initialEntries: ['/jobs/applications'] }}
      />
    );

    expect(await screen.findByTestId('user-applications-page')).toBeInTheDocument();
  });
});
