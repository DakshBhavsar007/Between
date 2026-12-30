import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, act } from '@testing-library/react';
import { MemoryRouter } from 'react-router-dom';
import { ProctoringCamera } from '../ProctoringCamera';
import { testAPI } from '../../../lib/api';

vi.mock('../../../lib/api', () => ({
  testAPI: {
    saveProctoringFlag: vi.fn().mockResolvedValue({}),
  },
}));

describe('ProctoringCamera — mock URL bypass eliminated', () => {
  beforeEach(() => {
    vi.clearAllMocks();
    Object.defineProperty(globalThis.navigator, 'mediaDevices', {
      configurable: true,
      value: {
        getUserMedia: vi.fn().mockRejectedValue(new Error('denied')),
      },
    });
  });

  it('logs camera_blocked and tab_switch even when ?is_mock_test=true is appended to URL', async () => {
    render(
      <MemoryRouter initialEntries={['/test/mcq?token=real-tok&is_mock_test=true']}>
        <ProctoringCamera />
      </MemoryRouter>
    );

    await act(async () => {
      await Promise.resolve();
    });

    expect(testAPI.saveProctoringFlag).toHaveBeenCalledWith('camera_blocked', '');

    Object.defineProperty(document, 'hidden', { configurable: true, value: true });
    act(() => {
      document.dispatchEvent(new Event('visibilitychange'));
    });

    expect(testAPI.saveProctoringFlag).toHaveBeenCalledWith('tab_switch', '');
  });
});
