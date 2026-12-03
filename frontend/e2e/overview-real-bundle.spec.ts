import { expect, test, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { extname, join } from 'node:path'

import type { OverviewReport } from '../overview/model/contracts'

const built = join(process.cwd(), 'overview', 'dist')
const mime: Record<string, string> = {
  '.html': 'text/html',
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.png': 'image/png',
}
const stamp = '2026-12-04T00:05:00+08:00'
const operationsGroups = [
  { id: '1', name: '待采集', productCount: 2, snapshotId: 'ops-1' },
  { id: '2', name: '找货源', productCount: 9, snapshotId: 'ops-1' },
  { id: '3', name: '待人工', productCount: 1, snapshotId: 'ops-1' },
  { id: '4', name: '已淘汰', productCount: 0, snapshotId: 'ops-1' },
]

async function stubBuiltSite(
  page: Page,
  options: { login?: boolean; actor?: 'working' | 'completed' } = {},
) {
  let signedIn = !options.login
  await page.route('https://overview.test/**', async (route) => {
    const url = new URL(route.request().url()),
      path = url.pathname
    const json = (value: unknown, status = 200) =>
      route.fulfill({ status, json: value })
    if (path === '/api/v1/auth/me' && !signedIn) {
      return json(
        { code: 'HUMAN_AUTHENTICATION_REQUIRED', message: '请先登录' },
        401,
      )
    }
    if (path === '/api/v1/auth/login') signedIn = true
    if (path === '/api/v1/auth/me' || path === '/api/v1/auth/login') {
      return json({ user_id: 'overview-user', display_name: '测试账号' })
    }
    if (path === '/api/v1/access/me/teams') return json([])
    if (path === '/api/v1/access-management/me/module-access') {
      return json({
        module_codes: [],
        is_super_account: true,
        is_access_administrator: true,
      })
    }
    if (path === '/api/v1/reporting/overview') {
      const report: OverviewReport = {
        generatedAt: stamp,
        startDate:
          url.searchParams.get('period') === 'today'
            ? '2026-12-04'
            : '2026-11-28',
        endDate: '2026-12-04',
        operations: {
          candidates: url.searchParams.get('period') === 'today' ? 5 : 51,
          collected: 3,
          sourced: 1,
          transferred: 1,
        },
        library: { completed: 8, failed: 2 },
        listing: null,
        listingShops: [],
        groups: [
          {
            source: 'operations-center',
            collection: 'candidate-groups',
            snapshotId: 'ops-1',
            observedAt: stamp,
            completedAt: stamp,
            groupCount: 4,
            productCount: 12,
          },
        ],
        recent: [
          {
            id: 'e-1',
            source: 'operations-center',
            action: 'product.transferred',
            status: 'completed',
            acceptedAt: stamp,
            productId: 'p-1',
            shopId: null,
            groupId: '2',
            productLibraryId: 'lib-1',
            platformProductId: null,
            platformShopId: null,
            reasonCode: null,
          },
        ],
      }
      return json(report)
    }
    if (path === '/api/v1/reporting/groups')
      return json({ items: operationsGroups, total: 4 })
    if (path === '/api/v1/reporting/actors') {
      const status = options.actor ?? 'working'
      return json({
        items: [
          {
            acceptedAt: stamp,
            leaseState: 'active',
            event: {
              source: 'operations-center',
              actor: { id: 'test-ai', name: '选品 AI' },
              group: { id: '2', name: '找货源' },
              status,
              detail: { completedCount: 3, totalCount: 5 },
            },
          },
        ],
        total: 1,
      })
    }
    if (path === '/api/v1/reporting/group-actors')
      return json({ items: [], total: 0 })
    if (path === '/api/v1/devices/watchdog-overview') {
      return json([
        {
          device_enabled: true,
          device_id: 'device-1',
          device_name: '测试设备',
          connection_status: 'online',
          items: [],
        },
      ])
    }
    if (path === '/api/v1/reporting/events')
      return json({ items: [], total: 0, nextCursor: null })
    if (path === '/' || path === '/overview/') {
      return route.fulfill({
        status: 200,
        body: await readFile(join(built, 'index.html')),
        contentType: mime['.html'],
      })
    }
    if (/^\/assets\/[A-Za-z0-9_.-]+$/.test(path)) {
      return route.fulfill({
        status: 200,
        body: await readFile(join(built, path)),
        contentType: mime[extname(path)],
      })
    }
    return route.fulfill({ status: 404, body: 'not found' })
  })
}

test('four aligned card tracks fill wide viewports, with a reachable mobile layout', async ({
  page,
}) => {
  await stubBuiltSite(page)
  await page.goto('/')
  await expect(page.getByRole('heading', { name: 'MirgeAgent' })).toBeVisible()
  await expect(page.getByText('找货源', { exact: true }).first()).toBeVisible()
  for (const [width, height] of [
    [2560, 1440],
    [1920, 1080],
    [1366, 768],
  ]) {
    await page.setViewportSize({ width, height })
    const bounds = await page.locator('[data-board]').evaluateAll((regions) =>
      regions.map((element) => {
        const panel = element.getBoundingClientRect()
        const track = element
          .querySelector('.overview-track__viewport')!
          .getBoundingClientRect()
        return {
          height: panel.height,
          top: track.top - panel.top,
          track: track.height,
          bottom: panel.bottom,
        }
      }),
    )
    expect(bounds).toHaveLength(4)
    expect(
      Math.max(...bounds.map((region) => region.height)) -
        Math.min(...bounds.map((region) => region.height)),
    ).toBeLessThan(2)
    expect(
      Math.max(...bounds.map((region) => region.top)) -
        Math.min(...bounds.map((region) => region.top)),
    ).toBeLessThan(2)
    expect(bounds.every((region) => region.bottom <= height)).toBe(true)
    expect(
      await page
        .locator('.overview-shell')
        .evaluate((el) => el.scrollHeight <= el.clientHeight + 1),
    ).toBe(true)
  }
  await expect(
    page.locator('[data-board=afterSales] .overview-track-card--empty'),
  ).toHaveCount(3)
  await expect(
    page.locator('[data-board=listing] .overview-track-card--empty'),
  ).toHaveCount(3)
  await page.setViewportSize({ width: 390, height: 844 })
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true)
  await expect(page.getByRole('heading', { name: '售后中心' })).toBeAttached()
  expect(
    await page
      .locator('.overview-grid')
      .evaluate((el) => el.scrollHeight > el.clientHeight),
  ).toBe(true)
})

test('date changes, real reported motion, card visibility, pinning, and reload', async ({
  page,
}) => {
  await stubBuiltSite(page)
  await page.goto('/overview/')
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('5')
  await page.getByRole('button', { name: '近7天', exact: true }).click()
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('51')
  const work = page.locator('.overview-role[data-active=true]')
  await expect(work).toHaveCount(1)
  await expect(work).toHaveCSS('animation-name', 'overview-flow')
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await expect(work).toHaveCSS('animation-name', 'none')
  await page.getByRole('button', { name: '卡片设置', exact: true }).click()
  await page.getByRole('checkbox', { name: '货源就绪', exact: true }).uncheck()
  await page
    .getByRole('button', { name: '上移 转入商品库', exact: true })
    .click()
  await page
    .getByRole('button', { name: '上移 转入商品库', exact: true })
    .click()
  await page.getByRole('checkbox', { name: '置顶卡片', exact: true }).check()
  await page.getByRole('button', { name: '完成', exact: true }).click()
  const board = page.locator('[data-board=operations]')
  await expect(board.locator('[data-metric=sourced]')).toHaveCount(0)
  await expect(board.locator('[data-metric]').nth(1)).toHaveAttribute(
    'data-metric',
    'transferred',
  )
  await expect(board.locator('.overview-track-card--pinned')).toContainText(
    '待采集',
  )
  await board.getByRole('button', { name: '当前候选分组下一组' }).click()
  await expect(board.locator('.overview-track-card--pinned')).toContainText(
    '待采集',
  )
  await page.reload()
  await expect(board.locator('[data-metric=sourced]')).toHaveCount(0)
  await expect(board.locator('.overview-track-card--pinned')).toContainText(
    '待采集',
  )
})

test('the apex reuses the existing login and completed actors stay still', async ({
  page,
}) => {
  await stubBuiltSite(page, { login: true, actor: 'completed' })
  await page.goto('/')
  await page.getByRole('textbox', { name: '内部登录账号' }).fill('fixture')
  await page.getByLabel('密码', { exact: true }).fill('fixture-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'MirgeAgent' })).toBeVisible()
  await expect(page.getByText('已完成', { exact: true })).toBeVisible()
  await expect(page.locator('.overview-role[data-active=true]')).toHaveCount(0)
  await page.getByRole('button', { name: '全屏', exact: true }).click()
  await expect(
    page.getByRole('button', { name: '退出全屏', exact: true }),
  ).toBeVisible()
  await page.getByRole('button', { name: '退出全屏', exact: true }).click()
  await expect(
    page.getByRole('button', { name: '全屏', exact: true }),
  ).toBeVisible()
})
