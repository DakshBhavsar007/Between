import { describe, it, expect, vi, beforeEach } from 'vitest';
import { render, fireEvent } from '@testing-library/react';
import DragDropAvatarUploader from '../DragDropAvatarUploader';
import { toast } from 'react-hot-toast';

vi.mock('react-hot-toast', () => ({
  toast: {
    error: vi.fn(),
  },
}));

describe('DragDropAvatarUploader — branding image alignment (2 MB, PNG/JPG/JPEG/WEBP)', () => {
  beforeEach(() => {
    vi.clearAllMocks();
  });

  it('displays 2 MB limit copy and restricts file input accept attribute', () => {
    const { getByText, container } = render(
      <DragDropAvatarUploader currentAvatar={null} fullName="Alex" onUpload={vi.fn()} uploading={false} />
    );

    expect(getByText(/Max 2 MB \(PNG, JPG, JPEG, WEBP\)\./)).toBeTruthy();
    const inputs = container.querySelectorAll('input[type="file"]');
    expect(inputs.length).toBeGreaterThan(0);
    inputs.forEach((input) => {
      expect(input.getAttribute('accept')).toBe('image/png, image/jpeg, image/webp');
    });
  });

  it('rejects files over 2 MB with consistent error copy', () => {
    const onUpload = vi.fn();
    const { container } = render(
      <DragDropAvatarUploader currentAvatar={null} fullName="Alex" onUpload={onUpload} uploading={false} />
    );

    const bigFile = new File(['x'], 'big.png', { type: 'image/png' });
    Object.defineProperty(bigFile, 'size', { value: 2 * 1024 * 1024 + 1 });

    const input = container.querySelector('input[type="file"]');
    fireEvent.change(input, { target: { files: [bigFile] } });

    expect(toast.error).toHaveBeenCalledWith('File size must be under 2 MB');
    expect(onUpload).not.toHaveBeenCalled();
  });

  it('rejects SVG uploads and accepts valid PNG under 2 MB', () => {
    const onUpload = vi.fn();
    const { container } = render(
      <DragDropAvatarUploader currentAvatar={null} fullName="Alex" onUpload={onUpload} uploading={false} />
    );

    const input = container.querySelector('input[type="file"]');

    const svgFile = new File(['<svg></svg>'], 'logo.svg', { type: 'image/svg+xml' });
    fireEvent.change(input, { target: { files: [svgFile] } });
    expect(toast.error).toHaveBeenCalledWith('Please upload a PNG, JPG, JPEG, or WEBP image');
    expect(onUpload).not.toHaveBeenCalled();

    vi.clearAllMocks();
    const okFile = new File(['png'], 'avatar.png', { type: 'image/png' });
    fireEvent.change(input, { target: { files: [okFile] } });
    expect(toast.error).not.toHaveBeenCalled();
    expect(onUpload).toHaveBeenCalledWith(okFile);
  });
});
