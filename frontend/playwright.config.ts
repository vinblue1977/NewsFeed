import { defineConfig, devices } from '@playwright/test';

// The browser smoke test (e2e/): the built app served by `vite preview`, in WebKit at an iPhone size. Run `npm run build` first.
const PORT = process.env.SMOKE_PORT ?? '4173';
const baseURL = `http://127.0.0.1:${PORT}`;

export default defineConfig({
  testDir: 'e2e',
  testMatch: '*.e2e.ts',  // not .test.ts or .spec.ts: Vitest would pick those up
  outputDir: 'test-results',
  fullyParallel: true,
  forbidOnly: !!process.env.CI,
  retries: 0,  // a test that needs a second go is a flaky test: fix it
  reporter: process.env.CI ? [['github'], ['line']] : 'line',
  use: {
    ...devices['iPhone 14'],
    baseURL,
    locale: 'en-US',
    timezoneId: 'UTC',
    serviceWorkers: 'block',  // requests must reach the test's fixtures
  },
  webServer: { command: `npm run -s preview -- --host 127.0.0.1 --port ${PORT} --strictPort`, url: baseURL, reuseExistingServer: false },
});
