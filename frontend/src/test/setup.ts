import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach, beforeEach } from 'vitest';
import { installMatchMedia } from './matchMedia';

beforeEach(() => {
  installMatchMedia(false);
});

afterEach(() => {
  cleanup();
  try {
    window.localStorage.clear();
  } catch {
    /* storage unavailable */
  }
  document.documentElement.removeAttribute('data-theme');
  document.cookie = 'lo_csrf=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
});
