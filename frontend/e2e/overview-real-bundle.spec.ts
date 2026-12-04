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
  '.woff2': 'font/woff2',
}
const stamp = '2026-12-04T00:05:00+08:00'
const operationsGroups = [
  { id: '1', name: '待采集', productCount: 2, snapshotId: 'ops-1' },
  { id: '2', name: '找货源', productCount: 9, snapshotId: 'ops-1' },
  { id: '3', name: '待人工', productCount: 1, snapshotId: 'ops-1' },
  { id: '4', name: '已淘汰', productCount: 0, snapshotId: 'ops-1' },
  { id: '5', name: '家居收纳', productCount: 4, snapshotId: 'ops-1' },
  { id: '6', name: '厨房百货', productCount: 2, snapshotId: 'ops-1' },
  { id: '7', name: '返工复核', productCount: 1, snapshotId: 'ops-1' },
]

async function stubBuiltSite(
  page: Page,
  options: {
    login?: boolean
    actor?: 'working' | 'completed'
    actorCount?: number
    reportCount?: number
    operationSnapshot?: () => {
      snapshotId: string
      observedAt: string
      rows: typeof operationsGroups
    }
  } = {},
) {
  const operationSnapshot = () =>
    options.operationSnapshot?.() ?? {
      snapshotId: 'ops-1',
      observedAt: stamp,
      rows: operationsGroups,
    }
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
      const groups = operationSnapshot()
      const report: OverviewReport = {
        generatedAt: groups.observedAt,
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
            snapshotId: groups.snapshotId,
            observedAt: groups.observedAt,
            completedAt: groups.observedAt,
            groupCount: groups.rows.length,
            productCount: groups.rows.reduce(
              (sum, group) => sum + group.productCount,
              0,
            ),
          },
        ],
        recent: Array.from({ length: options.reportCount ?? 1 }, (_, i) => ({
          id: 'e-' + i,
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
        })),
      }
      return json(report)
    }
    if (path === '/api/v1/reporting/groups') {
      const { rows } = operationSnapshot()
      return json({ items: rows, total: rows.length })
    }
    if (path === '/api/v1/reporting/actors') {
      const status = options.actor ?? 'working'
      return json({
        items: Array.from({ length: options.actorCount ?? 1 }, (_, i) => ({
          acceptedAt: stamp,
          leaseState: 'active',
          event: {
            source: 'operations-center',
            actor: { id: 'test-ai-' + i, name: i ? '岗位 AI ' + i : '选品 AI' },
            group: i ? null : { id: '2', name: '找货源' },
            status,
            detail: { completedCount: 3, totalCount: 5 },
          },
        })),
        total: options.actorCount ?? 1,
      })
    }
    if (path === '/api/v1/reporting/group-actors')
      return json({ items: [], total: 0 })
    if (path === '/api/v1/devices/watchdog-overview') {
      return json([
        {
          device_enabled: true,
          device_id: 'device-1',
          device_name: '自动化2号',
          connection_status: 'online',
          last_seen_at: stamp,
          items: [],
        },
        {
          device_enabled: true,
          device_id: 'device-2',
          device_name: 'SY0005',
          connection_status: 'online',
          last_seen_at: stamp,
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
  await expect(page).toHaveTitle('MirageAgent')
  await expect(page.getByRole('heading', { name: 'MirageAgent' })).toBeVisible()
  await expect(page.getByText('找货源', { exact: true }).first()).toBeVisible()
  for (const [width, height] of [
    [3840, 2160],
    [2560, 1440],
    [1920, 1080],
    [1366, 768],
  ]) {
    await page.setViewportSize({ width, height })
    const scale = Math.min(width / 1755, height / 906)
    await expect
      .poll(async () => {
        const rendered = await page
          .locator('.overview-shell')
          .evaluate((el) => getComputedStyle(el).zoom)
        return Math.abs(Number(rendered) - scale)
      })
      .toBeLessThan(0.0001)
    const proportion = await page.locator('.overview-shell').evaluate((el) => {
      const shell = el.getBoundingClientRect()
      const icon = el
        .querySelector('.overview-icon--boxed')!
        .getBoundingClientRect()
      const deviceBar = el
        .querySelector('.overview-control-bar')!
        .getBoundingClientRect()
      const tile = el
        .querySelector('.overview-track-card')!
        .getBoundingClientRect()
      return {
        width: shell.width,
        height: shell.height,
        icon: icon.width,
        bar: deviceBar.height,
        tile: tile.width,
      }
    })
    expect(Math.abs(proportion.width - width)).toBeLessThan(2)
    expect(Math.abs(proportion.height - height)).toBeLessThan(2)
    expect(Math.abs(proportion.icon - 32 * scale)).toBeLessThan(1)
    expect(Math.abs(proportion.bar - 62 * scale)).toBeLessThan(1)
    expect(Math.abs(proportion.tile - 186 * scale)).toBeLessThan(1)
    const bounds = await page.locator('[data-board]').evaluateAll((regions) =>
      regions.map((element) => {
        const panel = element.getBoundingClientRect()
        const header = element
          .querySelector('.overview-panel-heading')!
          .getBoundingClientRect()
        const metrics = element
          .querySelector('.overview-metric-grid')!
          .getBoundingClientRect()
        const footer = element
          .querySelector('.overview-track')!
          .getBoundingClientRect()
        const track = element
          .querySelector('.overview-track__viewport')!
          .getBoundingClientRect()
        return {
          height: panel.height,
          top: track.top - panel.top,
          track: track.height,
          bottom: panel.bottom,
          beforeMetrics: metrics.top - header.bottom,
          afterMetrics: footer.top - metrics.bottom,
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
    for (const region of bounds) {
      expect(region.beforeMetrics / scale).toBeLessThanOrEqual(15)
      expect(region.afterMetrics / scale).toBeLessThanOrEqual(15)
      expect(region.track / scale).toBeGreaterThanOrEqual(79)
    }
    expect(
      await page
        .locator('.overview-shell')
        .evaluate((el) => el.scrollHeight <= el.clientHeight + 1),
    ).toBe(true)
  }
  await page.setViewportSize({ width: 1755, height: 906 })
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

test('the AI and report sections keep their positions and scroll independently', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  const fixture = { actorCount: 1, reportCount: 16 }
  await stubBuiltSite(page, fixture)
  await page.goto('/')
  const roles = page.getByRole('region', { name: 'AI 岗位' })
  const cards = roles.locator('.overview-role')
  const reports = page.locator('.overview-reports')
  const timeline = reports.locator('.overview-timeline')
  await expect(cards).toHaveCount(1)
  await expect(roles).toHaveCSS('height', '318px')
  await expect(roles).toHaveAttribute('data-fade-bottom', 'false')
  const reportTop = await reports.evaluate(
    (el) => el.getBoundingClientRect().top,
  )
  fixture.actorCount = 9
  await page.reload()
  await expect(cards).toHaveCount(9)
  await expect(roles).toHaveAttribute('data-fade-bottom', 'true')
  expect(await reports.evaluate((el) => el.getBoundingClientRect().top)).toBe(
    reportTop,
  )

  await roles.hover()
  await page.mouse.wheel(0, 150)
  await expect(roles).toHaveAttribute('data-fade-top', 'true')
  const offset = await roles.evaluate((el) => el.scrollTop)
  expect(offset).toBeGreaterThan(0)
  expect(await timeline.evaluate((el) => el.scrollTop)).toBe(0)
  await timeline.evaluate((el) => {
    el.scrollTop = 160
  })
  expect(await timeline.evaluate((el) => el.scrollTop)).toBeGreaterThan(0)
  expect(await roles.evaluate((el) => el.scrollTop)).toBe(offset)
  expect(await reports.evaluate((el) => el.getBoundingClientRect().top)).toBe(
    reportTop,
  )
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
  const pin = board.locator('.overview-track-card--pinned')
  const left = await pin.evaluate((el) => el.getBoundingClientRect().left)
  await board.getByRole('button', { name: '当前候选分组向右滚动' }).click()
  await expect
    .poll(() =>
      board
        .locator('.overview-track__viewport')
        .evaluate((el) => el.scrollLeft),
    )
    .toBeGreaterThan(0)
  expect(await pin.evaluate((el) => el.getBoundingClientRect().left)).toBe(left)
  await expect(board.locator('.overview-track-card--pinned')).toContainText(
    '待采集',
  )
  await page.reload()
  await expect(board.locator('[data-metric=sourced]')).toHaveCount(0)
  await expect(board.locator('.overview-track-card--pinned')).toContainText(
    '待采集',
  )
})

test('the original-sized tiles scroll continuously with fading edges, wheel, and mouse drag', async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  await stubBuiltSite(page)
  await page.goto('/')
  const board = page.locator('[data-board=operations]')
  const viewport = board.locator('.overview-track__viewport')
  const cards = viewport.locator('.overview-track-card')
  const previous = board.getByRole('button', { name: '当前候选分组向左滚动' })
  const next = board.getByRole('button', { name: '当前候选分组向右滚动' })
  await expect(cards).toHaveCount(operationsGroups.length)
  await expect(viewport).toHaveAttribute('data-fade-left', 'false')
  await expect(viewport).toHaveAttribute('data-fade-right', 'true')
  await expect(viewport).toHaveCSS('mask-image', /linear-gradient/)
  await expect(cards.first()).toHaveCSS('width', '186px')
  await expect(board.locator('.overview-icon--boxed')).toHaveCSS(
    'width',
    '32px',
  )
  await expect(board.locator('h2')).toHaveCSS('font-size', '17px')
  await expect(board.locator('[data-metric=candidates] strong')).toHaveCSS(
    'font-size',
    '30px',
  )
  await expect(page.locator('.overview-device')).toHaveCount(2)
  await expect(page.locator('.overview-hub-count > strong')).toHaveText('2 / 2')
  await expect(page.locator('.overview-control-bar')).toHaveCSS(
    'height',
    '62px',
  )

  await page.evaluate(() => document.fonts.ready.then(() => true))
  await page.screenshot({
    path: testInfo.outputPath('mirgeagent-reference-size.png'),
    animations: 'disabled',
  })

  const offset = () => viewport.evaluate((el) => el.scrollLeft)
  await expect(previous).toBeDisabled()
  await next.click()
  await expect.poll(offset).toBeGreaterThan(160)
  await expect(viewport).toHaveAttribute('data-fade-left', 'true')
  await expect(viewport).toHaveAttribute('data-fade-right', 'true')
  await expect(cards).toHaveCount(operationsGroups.length)

  const area = await viewport.boundingBox()
  if (!area) throw new Error('Missing group track bounds')
  await expect.poll(offset).toBe(210)
  await page.mouse.move(area.x + 145, area.y + area.height / 2)
  await page.mouse.wheel(0, 51)
  await expect.poll(offset).toBeGreaterThan(220)

  const beforeDrag = await offset()
  await page.mouse.down()
  await page.mouse.move(area.x + 55, area.y + area.height / 2, { steps: 6 })
  await page.mouse.up()
  await expect.poll(offset).toBeGreaterThan(beforeDrag + 60)
  await expect(page.getByRole('dialog')).toHaveCount(0)

  await viewport.evaluate((el) => {
    el.scrollLeft = el.scrollWidth
  })
  await expect(next).toBeDisabled()
  await expect(viewport).toHaveAttribute('data-fade-right', 'false')
})

test('background group refresh preserves cards and scroll through delayed and failed reads', async ({
  page,
}) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  await page.clock.install()
  let snapshot = { snapshotId: 'ops-1', observedAt: stamp, rows: operationsGroups }
  let ready = false
  let allowRead!: () => void
  const waitToRead = new Promise<void>((resolve) => { allowRead = resolve })
  const groupsPath = '/api/v1/reporting/groups'

  await stubBuiltSite(page, { operationSnapshot: () => snapshot })
  await page.route((url) => url.pathname === groupsPath, async (route) => {
    if (snapshot.snapshotId === 'ops-2') {
      await waitToRead
      if (!ready) return route.fulfill({ status: 503, json: { message: 'retry' } })
    }
    return route.fallback()
  })

  try {
    await page.goto('/')
    const board = page.locator('[data-board=operations]')
    const viewport = board.locator('.overview-track__viewport')
    const cards = viewport.locator('.overview-track-card')
    const supplier = cards.filter({ hasText: '找货源' })
    const stampBadge = board.locator('.overview-panel-heading .overview-status')
    await expect(cards).toHaveCount(operationsGroups.length)
    await expect(supplier).toContainText('当前商品 9')
    const scrollLeft = () => viewport.evaluate((node) => node.scrollLeft)
    await viewport.evaluate((node) => { node.scrollLeft = 180 })
    const previousOffset = await scrollLeft()
    expect(previousOffset).toBeGreaterThan(0)

    snapshot = {
      snapshotId: 'ops-2',
      observedAt: '2026-12-04T00:06:00+08:00',
      rows: operationsGroups.map((row) => ({
        ...row,
        snapshotId: 'ops-2',
        productCount: row.id === '2' ? 10 : row.productCount,
      })),
    }
    const pending = page.waitForRequest((request) =>
      new URL(request.url()).pathname === groupsPath,
    )
    await page.clock.fastForward(31_000)
    await pending
    await expect(page.locator('.overview-brand .overview-status')).toContainText('00:06')
    await expect(cards).toHaveCount(operationsGroups.length)
    await expect(supplier).toContainText('当前商品 9')
    await expect(stampBadge).toContainText('00:05')
    expect(await scrollLeft()).toBe(previousOffset)

    const waitForGroups = (status: number) => page.waitForResponse((response) =>
      response.status() === status && new URL(response.url()).pathname === groupsPath,
    )
    const firstError = waitForGroups(503)
    allowRead()
    await firstError
    // Let the timed retry finish while the previously rendered snapshot stays visible.
    const secondError = waitForGroups(503)
    await page.clock.runFor(2_000)
    await secondError
    await page.clock.runFor(200)
    await expect(cards).toHaveCount(operationsGroups.length)
    await expect(supplier).toContainText('当前商品 9')
    await expect(stampBadge).toContainText('00:05')
    expect(await scrollLeft()).toBe(previousOffset)

    ready = true
    const recovered = waitForGroups(200)
    await page.clock.fastForward(31_000)
    await recovered
    await expect(supplier).toContainText('当前商品 10')
    await expect(stampBadge).toContainText('00:06')
    expect(await scrollLeft()).toBe(previousOffset)
  } finally {
    ready = true
    allowRead()
  }
})

test('the apex reuses the existing login and completed actors stay still', async ({
  page,
}) => {
  await stubBuiltSite(page, { login: true, actor: 'completed' })
  await page.goto('/')
  await page.getByRole('textbox', { name: '内部登录账号' }).fill('fixture')
  await page.getByLabel('密码', { exact: true }).fill('fixture-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: 'MirageAgent' })).toBeVisible()
  await expect(
    page.getByLabel('AI 岗位').getByText('已完成', { exact: true }),
  ).toBeVisible()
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
