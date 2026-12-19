import fs from 'node:fs';
import { defineConfig, devices } from '@playwright/test';

const systemChrome = 'C:\\Program Files\\Google\\Chrome\\Application\\chrome.exe';
const useChromeChannel = !process.env.CI && fs.existsSync(systemChrome) && !process.env.TRULIN_PW_USE_BUNDLED;

/**
 * Local reproducible Playwright configuration for Trulin.
 * Runs against locally served Vite preview build and an explicitly isolated
 * backend API (no production/dev DBs, no paid BrowserStack spend).
 */
export default defineConfig({
  testDir: './e2e',
  timeout: 90_000,
  expect: { timeout: 15_000 },
  fullyParallel: false,
  workers: 1,
  retries: 0,
  reporter: [['list']],
  use: {
    baseURL: process.env.TRULIN_E2E_FRONTEND_URL || 'http://127.0.0.1:4173',
    trace: 'retain-on-failure',
    screenshot: 'only-on-failure',
  },
  projects: [
    {
      name: 'chromium',
      use: {
        ...devices['Desktop Chrome'],
        ...(useChromeChannel ? { channel: 'chrome' } : {}),
      },
    },
    ...(process.env.TRULIN_PW_ALL_BROWSERS === '1'
      ? [
          { name: 'firefox', use: { ...devices['Desktop Firefox'] } },
          { name: 'webkit', use: { ...devices['Desktop Safari'] } },
        ]
      : []),
  ],
});
