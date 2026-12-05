import { defineConfig } from '@playwright/test'

export default defineConfig({
  testDir: './e2e',
  testMatch: 'overview-real-bundle.spec.ts',
  workers: 1,
  outputDir: './test-results/overview',
  use: {
    baseURL: 'https://overview.test',
    viewport: { width: 1920, height: 1080 },
    launchOptions: {
      executablePath: process.env.OVERVIEW_TEST_CHROME,
      ignoreDefaultArgs: ['--hide-scrollbars'],
    },
    trace: 'retain-on-failure',
  },
})
