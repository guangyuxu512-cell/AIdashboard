import { expect, test, type Page } from '@playwright/test'
import { readFile } from 'node:fs/promises'
import { extname, join } from 'node:path'

import type { ActorReport, ListingProgressSnapshot, OverviewReport, SystemActivitySnapshot } from '../overview/model/contracts'
import type { DisplayPreference, PreferenceArea } from '../overview/model/display'

const built = process.env.OVERVIEW_TEST_DIST ?? join(process.cwd(), 'overview', 'dist')
const mime: Record<string, string> = {
  '.html': 'text/html',
  '.js': 'text/javascript',
  '.css': 'text/css',
  '.png': 'image/png',
  '.woff2': 'font/woff2',
}
const stamp = '2026-12-04T00:05:00+08:00'
const overviewPath = '/api/v1/reporting/overview'
type PreferenceStore = { version: number; preferences: Record<PreferenceArea, DisplayPreference> | null }
const isOverviewSummary = (url: URL) =>
  url.pathname === overviewPath && !['listing-progress', 'listing-results', 'system-activity', 'flow'].includes(url.searchParams.get('view') ?? '')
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
    overview?: (report: OverviewReport) => OverviewReport
    listingProgress?: () => ListingProgressSnapshot
    listingResults?: (params: URLSearchParams) => unknown
    systemActivity?: () => SystemActivitySnapshot
    actors?: () => ActorReport[]
    groupActors?: () => ActorReport[]
    preferences?: PreferenceStore
    preferencesUnavailable?: () => boolean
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
  const preferences = options.preferences ?? { version: 0, preferences: null }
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
    if (path === '/api/v1/users/me/overview-preferences') {
      if (options.preferencesUnavailable?.())
        return json({ code: 'TEMPORARILY_UNAVAILABLE', message: '暂不可用' }, 503)
      if (route.request().method() === 'PUT') {
        const command = route.request().postDataJSON()
        if (command.expectedVersion !== preferences.version)
          return json({ code: 'OVERVIEW_PREFERENCE_CONFLICT', message: '配置已变化' }, 409)
        preferences.preferences = command.preferences
        preferences.version++
      }
      return json(preferences)
    }
    if (path === '/api/v1/access-management/me/module-access') {
      return json({
        module_codes: [],
        is_super_account: true,
        is_access_administrator: true,
      })
    }
    if (path === overviewPath) {
      if (url.searchParams.get('view') === 'listing-results') {
        return json(options.listingResults?.(url.searchParams) ?? { items: [], nextCursor: null })
      }
      if (url.searchParams.get('view') === 'system-activity') {
        return json(options.systemActivity?.() ?? { generatedAt: stamp, items: [] })
      }
      if (url.searchParams.get('view') === 'listing-progress' && options.listingProgress) {
        return json(options.listingProgress())
      }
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
      const result = options.overview?.(report) ?? report
      if (url.searchParams.get('view') === 'flow')
        return json({generatedAt:result.generatedAt,items:[],...options.systemActivity?.(),groups:result.groups})
      return json(result)
    }
    if (path === '/api/v1/reporting/groups') {
      const { rows } = operationSnapshot()
      return json({ items: rows, total: rows.length })
    }
    if (path === '/api/v1/reporting/actors') {
      const reports = options.actors?.()
      if (reports) return json({ items: reports, total: reports.length })
      const status = options.actor ?? 'working'
      return json({
        items: Array.from({ length: options.actorCount ?? 1 }, (_, i) => ({
          acceptedAt: stamp,
          leaseState: 'active',
          event: {
            eventType: 'actor.status',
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
    if (path === '/api/v1/reporting/group-actors') {
      const items = options.groupActors?.() ?? []
      return json({ items, total: items.length })
    }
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
    if (path === '/api/v1/ai-management/roles') return json({ connected: false, roles: [] })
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
  await page.goto('/#/?view=groups')
  await expect(page).toHaveTitle('思余经营汇总')
  await expect(page.getByRole('heading', { name: /经营总览/ })).toBeVisible()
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
}, testInfo) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  const fixture = { actorCount: 1, reportCount: 16 }
  await stubBuiltSite(page, fixture)
  await page.goto('/#/?view=groups')
  const roles = page.getByRole('region', { name: 'AI 岗位' })
  const cards = roles.locator('.overview-role')
  const reports = page.locator('.overview-reports')
  const timeline = reports.locator('.overview-timeline')
  await expect(cards).toHaveCount(1)
  await expect(roles).toHaveCSS('height', '364px')
  await expect(roles).toHaveCSS('scrollbar-width', 'none')
  await expect(timeline).toHaveCSS('scrollbar-width', 'none')
  await expect(roles).toHaveAttribute('data-fade-end', 'false')
  const reportTop = await reports.evaluate(
    (el) => el.getBoundingClientRect().top,
  )
  fixture.actorCount = 9
  await page.reload()
  await expect(cards).toHaveCount(9)
  await expect(roles).toHaveAttribute('data-fade-end', 'true')
  const visibleFifth = await cards.nth(4).evaluate((card) => {
    const bounds = card.getBoundingClientRect()
    const area = card.closest('.overview-role-list')!.getBoundingClientRect()
    return (area.bottom - bounds.top) / bounds.height
  })
  expect(visibleFifth).toBeCloseTo(0.5, 2)
  await page.locator('.overview-ai').screenshot({
    path: testInfo.outputPath('ai-rail-four-and-a-half.png'),
    animations: 'disabled',
  })
  expect(await reports.evaluate((el) => el.getBoundingClientRect().top)).toBe(
    reportTop,
  )

  await roles.hover()
  await page.mouse.wheel(0, 150)
  await expect(roles).toHaveAttribute('data-fade-start', 'true')
  const offset = await roles.evaluate((el) => el.scrollTop)
  expect(offset).toBeGreaterThan(0)
  expect(await timeline.evaluate((el) => el.scrollTop)).toBe(0)
  await timeline.evaluate((el) => {
    el.scrollTop = 160
  })
  expect(await timeline.evaluate((el) => el.scrollTop)).toBeGreaterThan(0)
  await expect(timeline).toHaveAttribute('data-fade-start', 'true')
  await expect(timeline).toHaveAttribute('data-fade-end', 'true')
  await expect(timeline).toHaveCSS('mask-image', /linear-gradient/)
  expect(await roles.evaluate((el) => el.scrollTop)).toBe(offset)
  expect(await reports.evaluate((el) => el.getBoundingClientRect().top)).toBe(
    reportTop,
  )
})

test('date changes, real reported motion, card visibility, pinning, and reload', async ({
  page,
}) => {
  await stubBuiltSite(page)
  await page.goto('/overview/#/?view=groups')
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
  await expect(
    board.locator('.overview-track__viewport .overview-track-card').first(),
  ).toContainText(operationsGroups[1].name)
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

test('legacy pins migrate once and follow the same account on another browser', async ({ browser }) => {
  const cloud: PreferenceStore = { version: 0, preferences: null }
  const firstContext = await browser.newContext({ baseURL: 'https://overview.test' })
  const secondContext = await browser.newContext({ baseURL: 'https://overview.test' })
  const first = await firstContext.newPage()
  const second = await secondContext.newPage()
  await first.addInitScript(() => {
    const area = () => ({ order: [], hidden: [], trackHidden: [], pinned: [] as string[] })
    const operations = area()
    operations.pinned.push('1')
    localStorage.setItem('mirgeagent.cards.v1.overview-user', JSON.stringify({
      operations, library: area(), afterSales: area(), listing: { ...area(), hidden: ['draft'] }, actors: area(),
    }))
  })
  await stubBuiltSite(first, { preferences: cloud })
  await stubBuiltSite(second, { preferences: cloud })
  await second.goto('/overview/#/?view=groups')
  await second.getByRole('button', { name: '卡片设置', exact: true }).click()
  await expect(second.getByRole('checkbox', { name: '置顶卡片', exact: true })).toBeEnabled()
  expect(cloud.version).toBe(0)
  await second.getByRole('button', { name: '完成', exact: true }).click()
  await first.goto('/overview/#/?view=groups')
  await expect.poll(() => cloud.version).toBe(1)
  await second.reload()
  await expect(second.locator('[data-board=operations] .overview-track-card--pinned')).toContainText('待采集')
  await second.getByRole('button', { name: '卡片设置', exact: true }).click()
  await second.getByRole('checkbox', { name: '置顶卡片', exact: true }).uncheck()
  await expect.poll(() => cloud.version).toBe(2)
  await first.reload()
  await expect(first.locator('[data-board=operations] .overview-track-card--pinned')).toHaveCount(0)
  await firstContext.close()
  await secondContext.close()
})

test('unavailable or conflicting settings never appear saved', async ({ page }) => {
  const cloud: PreferenceStore = { version: 0, preferences: null }
  let offline = true
  await stubBuiltSite(page, { preferences: cloud, preferencesUnavailable: () => offline })
  await page.goto('/overview/#/?view=groups')
  await page.getByRole('button', { name: '卡片设置', exact: true }).click()
  await expect(page.getByText('看板设置暂未同步', { exact: false })).toBeVisible()
  const pin = page.getByRole('checkbox', { name: '置顶卡片', exact: true })
  await expect(pin).toBeDisabled()
  offline = false
  await page.getByRole('button', { name: '重试同步', exact: true }).click()
  await expect(pin).toBeEnabled()
  await pin.check()
  await expect.poll(() => cloud.version).toBe(1)
  cloud.preferences!.operations.pinned = ['2']
  cloud.version++
  await pin.click()
  await expect(page.getByText('其他电脑修改了看板设置，正在同步，请重新操作')).toBeVisible()
  await expect.poll(() => cloud.preferences!.operations.pinned).toEqual(['2'])
  await expect(page.locator('[data-board=operations] .overview-track-card--pinned')).toContainText('找货源')
})

test('the original-sized tiles scroll continuously with fading edges, wheel, and mouse drag', async ({
  page,
}, testInfo) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  await stubBuiltSite(page)
  await page.goto('/#/?view=groups')
  const board = page.locator('[data-board=operations]')
  const viewport = board.locator('.overview-track__viewport')
  const cards = viewport.locator('.overview-track-card')
  const previous = board.getByRole('button', { name: '当前候选分组向左滚动' })
  const next = board.getByRole('button', { name: '当前候选分组向右滚动' })
  await expect(cards).toHaveCount(operationsGroups.length)
  await expect(viewport).toHaveAttribute('data-fade-start', 'false')
  await expect(viewport).toHaveAttribute('data-fade-end', 'true')
  await expect(viewport).toHaveCSS('mask-image', /linear-gradient/)
  await expect(viewport).toHaveCSS('scrollbar-width', 'none')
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
  await expect(viewport).toHaveAttribute('data-fade-start', 'true')
  await expect(viewport).toHaveAttribute('data-fade-end', 'true')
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
  await expect(viewport).toHaveAttribute('data-fade-end', 'false')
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
    await page.goto('/#/?view=groups')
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
    // The next poll retries while the previously rendered snapshot stays visible.
    const secondError = waitForGroups(503)
    await page.clock.runFor(31_000)
    await secondError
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

async function hideOverviewTab(page: Page) {
  await page.evaluate(() => {
    Object.defineProperties(document, {
      visibilityState: { configurable: true, value: 'hidden' },
      hidden: { configurable: true, value: true },
    })
    document.dispatchEvent(new Event('visibilitychange', { bubbles: true }))
  })
}

test.describe('live overview in a hidden tab', () => {
  test.use({ timezoneId: 'America/Los_Angeles' })

  for (const [range, label, initial, next] of [
    ['today', '今日', '5', '0'],
    ['week', '近7天', '51', '48'],
  ] as const) {
    test(range + ' refreshes at Beijing midnight without replacing the overview', async ({ page }) => {
      await page.clock.install({ time: new Date('2026-12-04T15:59:35Z') })
      await page.clock.pauseAt(new Date('2026-12-04T15:59:40Z'))
      let newDay = false
      let unavailable = true
      let allowRead!: () => void
      const waitToRead = new Promise<void>((resolve) => { allowRead = resolve })
      await stubBuiltSite(page, {
        overview: (report) => newDay ? {
          ...report,
          generatedAt: '2026-12-05T00:00:00+08:00',
          startDate: range === 'today' ? '2026-12-05' : '2026-11-29',
          endDate: '2026-12-05',
          operations: { ...report.operations, candidates: Number(next) },
        } : report,
      })
      await page.route(isOverviewSummary, async (route) => {
        if (newDay) {
          await waitToRead
          if (unavailable) return route.fulfill({ status: 503, json: { message: 'retry' } })
        }
        return route.fallback()
      })

      try {
        await page.goto('/#/?view=groups')
        const count = page.locator('[data-metric=candidates] strong')
        const selected = page.getByRole('button', { name: label, exact: true })
        if (range !== 'today') await selected.click()
        await expect(count).toHaveText(initial)
        const track = page.locator('[data-board=operations] .overview-track__viewport')
        await expect(track.locator('.overview-track-card')).toHaveCount(operationsGroups.length)
        await track.evaluate((node) => { node.scrollLeft = 180 })
        const initialOffset = await track.evaluate((node) => node.scrollLeft)
        expect(initialOffset).toBeGreaterThan(0)
        const originalTrack = await track.elementHandle()

        await hideOverviewTab(page)
        if (range === 'week') {
          await page.evaluate(() => window.dispatchEvent(new Event('offline')))
        }
        newDay = true
        const rolloverRead = page.waitForRequest((request) => {
          const url = new URL(request.url())
          return isOverviewSummary(url) && url.searchParams.get('period') === range
        })
        // The rollover must fetch before the first 30-second interval.
        await page.clock.runFor(21_000)
        await rolloverRead
        await expect(count).toHaveText(initial)
        await expect(page.locator('.overview-initial')).toHaveCount(0)

        const failed = page.waitForResponse((response) =>
          response.status() === 503 && isOverviewSummary(new URL(response.url())),
        )
        allowRead()
        await failed
        await expect(count).toHaveText(initial)
        await expect(page.locator('.overview-initial')).toHaveCount(0)

        unavailable = false
        if (range === 'today') {
          await page.clock.runFor(31_000)
        } else {
          await page.evaluate(() => window.dispatchEvent(new Event('online')))
        }
        await expect(count).toHaveText(next)
        await expect(page.locator('.overview-brand .overview-status')).toContainText('12/05')
        await expect(selected).toHaveAttribute('aria-pressed', 'true')
        expect(await originalTrack?.evaluate((node) => node.isConnected)).toBe(true)
        expect(await track.evaluate((node) => node.scrollLeft)).toBe(initialOffset)
      } finally {
        allowRead()
      }
    })
  }

  test('background polls apply group completion and stop expired motion locally', async ({ page }) => {
    await page.clock.install({ time: new Date('2026-12-04T15:59:55Z') })
    await page.clock.pauseAt(new Date('2026-12-04T16:00:00Z'))
    await page.emulateMedia({ reducedMotion: 'no-preference' })
    const working = (id: string, leaseUntil: string): ActorReport => ({
      acceptedAt: '2026-12-05T00:00:00+08:00',
      leaseState: 'active' as const,
      event: {
        eventType: 'group.status',
        source: 'operations-center',
        actor: { id: 'worker', name: '测试岗位' },
        group: { id, name: null },
        status: 'working',
        detail: { leaseUntil, stateSequence: 1 },
      },
    })
    const supplier = {
      ...working('2', '2026-12-05T00:10:00+08:00'),
      acceptedAt: '2026-12-04T23:59:58+08:00',
    }
    const expiring = working('3', '2026-12-05T00:00:45+08:00')
    const secondActorFinished = {
      ...supplier,
      acceptedAt: '2026-12-04T23:59:59+08:00',
      event: {
        ...supplier.event,
        actor: { id: 'second-worker', name: 'Second AI' },
        status: 'completed',
      },
    }
    let reports = [secondActorFinished, expiring, supplier]
    let actorStatus: ActorReport = {
      ...supplier,
      acceptedAt: '2026-12-04T23:59:57+08:00',
      event: { ...supplier.event, eventType: 'actor.status' },
    }
    await stubBuiltSite(page, {
      actors: () => [actorStatus],
      groupActors: () => reports,
    })
    await page.goto('/#/?view=groups')
    const operations = page.locator('[data-board=operations] .overview-track-card')
    const names = operations.locator('.overview-card-copy__heading strong')
    await expect(names).toHaveText(
      [1, 2, 0, 3, 4, 5, 6].map((index) => operationsGroups[index].name),
    )
    const supplierCard = operations.filter({ hasText: '找货源' })
    const manualCard = operations.filter({ hasText: '待人工' })
    await expect(supplierCard).toHaveAttribute('data-active', 'true')
    await expect(supplierCard).toHaveCSS('animation-name', 'overview-flow')
    await expect(manualCard).toHaveCSS('animation-name', 'overview-flow')
    await expect(supplierCard).toContainText('处理中')

    await hideOverviewTab(page)
    actorStatus = { ...actorStatus, acceptedAt: '2026-12-05T00:00:30+08:00' }
    reports = [
      expiring,
      secondActorFinished,
      {
        ...supplier,
        acceptedAt: '2026-12-05T00:00:29+08:00',
        event: {
          ...supplier.event,
          status: 'completed',
          detail: { ...supplier.event.detail, stateSequence: 2 },
        },
      },
      {
        ...supplier,
        acceptedAt: '2026-12-05T00:00:30+08:00',
        event: { ...supplier.event, source: 'product-library' },
      },
    ]
    const reads = [
      overviewPath,
      '/api/v1/reporting/actors',
      '/api/v1/reporting/group-actors',
      '/api/v1/devices/watchdog-overview',
    ].map((path) => page.waitForResponse((response) => {
      const url = new URL(response.url())
      return response.ok() && (path === overviewPath ? isOverviewSummary(url) : url.pathname === path)
    }))
    await page.clock.runFor(31_000)
    await Promise.all(reads)
    await expect(supplierCard).toHaveAttribute('data-active', 'false')
    await expect(supplierCard).toHaveCSS('animation-name', 'none')
    await expect(supplierCard).toContainText('已完成')
    await expect(manualCard).toHaveAttribute('data-active', 'true')
    await expect(names).toHaveText(
      [2, 0, 1, 3, 4, 5, 6].map((index) => operationsGroups[index].name),
    )

    // No new report is needed to stop a lease that expires between polls.
    await page.clock.runFor(15_000)
    await expect(manualCard).toHaveAttribute('data-active', 'false')
    await expect(manualCard).toHaveCSS('animation-name', 'none')
    await expect(names).toHaveText(operationsGroups.map((group) => group.name))
    await expect(manualCard).toContainText('待确认')
  })
})

test('the apex reuses the existing login and completed actors stay still', async ({
  page,
}) => {
  await page.clock.setFixedTime(new Date(stamp))
  await stubBuiltSite(page, { login: true, actor: 'completed' })
  await page.goto('/')
  await page.getByRole('textbox', { name: '内部登录账号' }).fill('fixture')
  await page.getByLabel('密码', { exact: true }).fill('fixture-password')
  await page.getByRole('button', { name: '登录', exact: true }).click()
  await expect(page.getByRole('heading', { name: '思余经营汇总' })).toBeVisible()
  await page.getByRole('button', { name: '7 个分组' }).click()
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

test('AI group reports stay honest through partial completion, timeout, and final completion', async ({ page }) => {
  const start = Date.parse('2026-12-06T00:05:00Z')
  await page.clock.install({ time: new Date(start) })
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  const makeReport = (group: string, status: string, occurred: number): ActorReport => ({
    acceptedAt: new Date(occurred).toISOString(), leaseState: 'active',
    event: {
      eventType: 'group.status', source: 'operations-center', occurredAt: new Date(occurred).toISOString(),
      actor: { id: 'synthetic-ai', name: '测试 AI' }, group: { id: group, name: '测试组 ' + group }, status,
      detail: { leaseUntil: new Date(occurred + 300_000).toISOString() },
    },
  })
  let reports = [makeReport('1', 'working', start - 1000), makeReport('2', 'completed', start)]
  await stubBuiltSite(page, { actors: () => [], groupActors: () => reports })
  await page.goto('/#/?view=groups')
  const card = page.getByLabel('AI 岗位').locator('.overview-role').filter({ hasText: '测试 AI' })
  await expect(card).toHaveAttribute('data-active', 'true')
  await expect(card).toContainText('测试组 1')
  await expect(card).toContainText('上报')

  // Nothing reports for three minutes: the old five-minute lease cannot keep
  // an uncertain task looking actively processed.
  await page.clock.runFor(181_000)
  await expect(card).toHaveAttribute('data-active', 'false')
  await expect(card).toContainText('待确认')

  reports = [makeReport('1', 'completed', start + 181_000), reports[1]]
  await page.clock.runFor(31_000)
  await expect(card).toHaveAttribute('data-active', 'false')
  await expect(card).toContainText('已完成')
})

const releaseMeta = 'meta[name="mirageagent-release-assets"]'

function manifestAssets(html: string): string[] {
  const content = html.match(/<meta name="mirageagent-release-assets" content="([^"]+)"/)?.[1]
  if (!content) throw new Error('The production overview must declare its release assets')
  return content.split(' ')
}

async function stubOverviewReleases(page: Page, entryPath = '/') {
  await stubBuiltSite(page)
  const original = await readFile(join(built, 'index.html'), 'utf8')
  const nextBuild = process.env.OVERVIEW_TEST_NEXT_DIST
  const addedStylesheet = '/assets/overview-release-TeSt2026.css'
  const next = nextBuild
    ? await readFile(join(nextBuild, 'index.html'), 'utf8')
    : original
      .replace(/(<meta name="mirageagent-release-assets" content="[^"]+)"/,
        '$1 ' + addedStylesheet + '"')
      .replace('</head>', '<link rel="stylesheet" href="' + addedStylesheet + '"></head>')
  const originalAssets = manifestAssets(original)
  const nextAssets = manifestAssets(next).filter((path) => !originalAssets.includes(path))
  const changedAsset = nextAssets.find((path) => path.endsWith('.css')) ?? nextAssets[0]
  if (!changedAsset) throw new Error('The two production overview outputs must differ')

  const state = {
    offer: 'original' as 'original' | 'next' | 'error' | 'invalid',
    navigation: 'original' as 'original' | 'next',
    assets: 'ready' as 'ready' | 'missing' | 'not-css',
    loads: 0,
    probes: 0,
  }
  await page.route((url) => url.pathname === entryPath, async (route) => {
    if (route.request().isNavigationRequest()) {
      state.loads++
      return route.fulfill({
        body: state.navigation === 'next' ? next : original,
        contentType: 'text/html',
      })
    }
    state.probes++
    if (state.offer === 'error') return route.fulfill({ status: 503 })
    return route.fulfill({
      body: state.offer === 'invalid'
        ? '<title>Other application</title>'
        : state.offer === 'next' ? next : original,
      contentType: 'text/html',
    })
  })
  await page.route((url) => nextAssets.includes(url.pathname), async (route) => {
    const path = new URL(route.request().url()).pathname
    if (path === changedAsset && state.assets === 'missing') {
      return route.fulfill({ status: 404 })
    }
    if (path === changedAsset && state.assets === 'not-css') {
      return route.fulfill({ contentType: 'text/html', body: '<p>Fallback</p>' })
    }
    return route.fulfill({
      body: nextBuild ? await readFile(join(nextBuild, path)) : ':root{--edition-test:next}',
      contentType: mime[extname(path)],
    })
  })

  async function pollEntry() {
    const checked = page.waitForResponse((response) =>
      new URL(response.url()).pathname === entryPath && !response.request().isNavigationRequest(),
    )
    await page.clock.fastForward(61_000)
    const response = await checked
    if (response.ok()) await response.finished()
  }
  return { state, pollEntry, changedAsset }
}

test('a hidden overview switches releases once and keeps its selected range and saved preferences', async ({ page }) => {
  await page.clock.install()
  const { state, pollEntry, changedAsset } = await stubOverviewReleases(page)
  await page.goto('/#/?view=groups')
  const week = page.getByRole('button', { name: '近7天', exact: true })
  const theme = page.getByRole('button', { name: '松烟墨绿', exact: true })
  await week.click()
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('51')
  await theme.click()
  await page.getByRole('button', { name: '卡片设置', exact: true }).click()
  await page.getByRole('checkbox', { name: '货源就绪', exact: true }).uncheck()

  state.offer = state.navigation = 'next'
  await page.clock.fastForward(61_000)
  expect(state.probes).toBe(0)
  expect(state.loads).toBe(1)
  await page.getByRole('button', { name: '完成', exact: true }).click()
  await hideOverviewTab(page)

  const ordinaryDataRead = page.waitForResponse((response) =>
    response.ok() && isOverviewSummary(new URL(response.url())),
  )
  await pollEntry()
  await ordinaryDataRead
  expect(state.loads).toBe(1)
  await pollEntry()

  await expect(page.locator(releaseMeta)).toHaveAttribute('content', new RegExp(changedAsset.replaceAll('.', '\\.')))
  await expect(week).toHaveAttribute('aria-pressed', 'true')
  await expect(theme).toHaveAttribute('aria-pressed', 'true')
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('51')
  await expect(page.locator('[data-metric=sourced]')).toHaveCount(0)
  expect(state.loads).toBe(2)

  state.offer = 'original'
  await pollEntry()
  await pollEntry()
  state.offer = 'next'
  await pollEntry()
  expect(state.loads).toBe(2)
})

test('bad entries and missing assets preserve the overview, and a cached old navigation recovers after cooldown', async ({ page }) => {
  await page.clock.install()
  const { state, pollEntry, changedAsset } = await stubOverviewReleases(page, '/overview/')
  await page.goto('/overview/#/?view=groups')
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('5')
  const assetResponse = (status: number) => page.waitForResponse((response) => {
    return response.status() === status
      && response.request().method() === 'HEAD'
      && new URL(response.url()).pathname === changedAsset
  })

  state.offer = 'error'
  await pollEntry()
  state.offer = 'invalid'
  await pollEntry()
  state.offer = 'next'
  state.assets = 'missing'
  await pollEntry()
  const missing = assetResponse(404)
  await pollEntry()
  await missing
  expect(state.loads).toBe(1)

  state.assets = 'not-css'
  const fallback = assetResponse(200)
  await pollEntry()
  await fallback
  expect(state.loads).toBe(1)
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('5')

  state.assets = 'ready'
  const oldNavigation = page.waitForEvent('framenavigated', { predicate: (frame) => frame === page.mainFrame() })
  await pollEntry()
  await oldNavigation
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('5')
  expect(state.loads).toBe(2)

  state.navigation = 'next'
  await pollEntry()
  await pollEntry()
  expect(state.loads).toBe(2)
  await pollEntry()
  await expect(page.locator(releaseMeta)).toHaveAttribute('content', new RegExp(changedAsset.replaceAll('.', '\\.')))
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('5')
  expect(state.loads).toBe(3)

  // A sustained complete rollback is still eligible once its pair cools down.
  state.offer = state.navigation = 'original'
  await pollEntry()
  await pollEntry()
  expect(state.loads).toBe(3)
  await pollEntry()
  await expect(page.locator(releaseMeta)).not.toHaveAttribute('content', new RegExp(changedAsset.replaceAll('.', '\\.')))
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('5')
  expect(state.loads).toBe(4)
})

test('a refused session guard prevents automatic navigation', async ({ page }) => {
  await page.clock.install()
  const { state, pollEntry, changedAsset } = await stubOverviewReleases(page)
  await page.goto('/#/?view=groups')
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('5')
  await page.evaluate(() => {
    const store = Storage.prototype.setItem
    const testWindow = window as Window & { releaseGuardBlocks: number }
    testWindow.releaseGuardBlocks = 0
    Storage.prototype.setItem = function (key, value) {
      if (key === 'mirageagent.release-attempts.v1') {
        testWindow.releaseGuardBlocks++
        throw new DOMException('Storage blocked')
      }
      return store.call(this, key, value)
    }
  })

  state.offer = state.navigation = 'next'
  await pollEntry()
  const checkedAsset = page.waitForResponse((response) =>
    response.ok() && response.request().method() === 'HEAD' && new URL(response.url()).pathname === changedAsset,
  )
  await pollEntry()
  await checkedAsset
  await expect.poll(() => page.evaluate(() => (window as Window & { releaseGuardBlocks: number }).releaseGuardBlocks)).toBe(1)
  await pollEntry()
  expect(state.loads).toBe(1)
  await expect(page.locator('[data-metric=candidates] strong')).toHaveText('5')
})

test('all four reference palettes reach the dashboard and teleported dialogs', async ({ page }) => {
  await stubBuiltSite(page)
  await page.goto('/#/?view=groups')
  const shell = page.locator('.overview-shell')
  const themes = [
    { label: '炭黑哑光', canvas: '11, 11, 13', panel: '19, 19, 22', primary: '78, 127, 232', success: '35, 165, 107', successBg: '19, 40, 32' },
    { label: '极简纸白', canvas: '243, 244, 246', panel: '255, 255, 255', primary: '47, 100, 216', success: '27, 138, 90', successBg: '234, 247, 241' },
    { label: '松烟墨绿', canvas: '11, 16, 14', panel: '18, 25, 22', primary: '35, 165, 107', success: '35, 165, 107', successBg: '20, 43, 34' },
    { label: '黑金陶土', canvas: '16, 14, 12', panel: '24, 20, 17', primary: '220, 139, 44', success: '35, 165, 107', successBg: '22, 41, 34' },
  ]
  for (const theme of themes) {
    await page.getByRole('button', { name: theme.label, exact: true }).click()
    await expect(shell).toHaveCSS('background-color', 'rgb(' + theme.canvas + ')')
    await expect(shell.locator('.overview-business').first()).toHaveCSS('background-color', 'rgb(' + theme.panel + ')')
    await page.getByRole('button', { name: 'AI 管理', exact: true }).click()
    const modal = page.locator('.overview-modal--fixed')
    await modal.getByRole('textbox', { name: '搜索 AI 岗位' }).focus()
    await expect(modal).toHaveCSS('background-color', 'rgb(' + theme.panel + ')')
    await expect(modal.getByRole('button', { name: 'AI 调度', exact: true })).toHaveCSS('background-color', 'rgb(' + theme.primary + ')')
    const enabled = modal.locator('.overview-modal__actions .n-tag')
    await expect(enabled).toHaveCSS('color', 'rgb(' + theme.success + ')')
    await expect(enabled).toHaveCSS('background-color', 'rgb(' + theme.successBg + ')')
    await page.keyboard.press('Escape')
    await expect(modal).toBeHidden()
  }
})

test('same sourcing card displays both stages without adding a visitor card', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  await page.clock.setFixedTime(new Date(stamp))
  await stubBuiltSite(page)
  const now = Date.parse(stamp) / 1000
  await page.route('**/api/v1/devices/sourcing-account-overview', route => route.fulfill({
    json: { items: [], progress: { observedAt: now, guestState: 'running', groups: {
      2: {
        guestSearch: { total:100, done:60, failed:0, until:now+45 },
        loginDetail: { total:40, done:20, failed:0, running:0, until:null, reason:'quota', waitUntil:now+60 },
      },
    } } },
  }))
  await page.goto('/#/?view=groups')
  const cards = page.locator('[data-board=operations] .overview-track-card')
  await expect(cards).toHaveCount(operationsGroups.length)
  const source = cards.filter({ hasText:'找货源' })
  await expect(source).toHaveCount(1)
  await expect(source).toHaveAttribute('data-active', 'true')
  await expect(source).toContainText('当前商品 9')
  const line = source.getByText('图搜 60/100 · 补价 20/40')
  await expect(line).toBeVisible()
  expect(await line.evaluate(el => el.scrollWidth <= el.clientWidth)).toBe(true)
  await expect(source.getByRole('button')).toHaveAttribute('title', /游客图搜.*登录补价.*等额度/)
  await source.screenshot({ path:testInfo.outputPath('sourcing.png') })
})

test('sourcing ledger stays in the same group with live counts, reasons and an independent clock', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  await page.clock.install({ time: new Date(stamp) })
  await stubBuiltSite(page)
  const now = Date.parse(stamp) / 1000
  await page.route('**/api/v1/devices/sourcing-account-overview', route => route.fulfill({
    json: { items: [], progress: { observedAt: now, guestState: 'running', groups: {
      2: {
        guestSearch: { total: 100, done: 60, failed: 0, until: now + 45 },
        ledger: { available: true, window: 13, checkedAt: now, lastProgressAt: now - 80,
          pending: 4, running: 2, retry: 1, review: 2, completed: 38, rejected: 2,
          baseline: 9, enteredToday: 38, retried: 1, steps: { search: 6, judgment: 3 },
          reasons: { verify: 1, collection_failed: 2 } },
      },
    } } },
  }))
  await page.goto('/#/?view=groups')
  const cards = page.locator('[data-board=operations] .overview-track-card')
  await expect(cards).toHaveCount(operationsGroups.length)
  const source = cards.filter({ hasText: '待重试' })
  await expect(source).toHaveCount(1)
  for (const label of ['待办 4', '执行中 2', '待核查 2', '今日完成 38', '游客图搜 60/100', '商品 9'])
    await expect(source).toContainText(label)
  await expect(source).toHaveAttribute('data-active', 'true')
  await source.screenshot({ path: testInfo.outputPath('ledger.png') })
  expect(await source.evaluate(el => {
    const rect = el.getBoundingClientRect()
    return [...el.querySelectorAll('.overview-card-copy__metrics')].every(line =>
      line.scrollWidth <= line.clientWidth && line.getBoundingClientRect().bottom <= rect.bottom)
  })).toBe(true)
  await source.getByRole('button').click()
  await expect(page.getByText('13 号 · 找货源任务账本')).toBeVisible()
  await expect(page.getByText(/最近进展/)).toBeVisible()
  await expect(page.getByText(/账号需验证 1 · 采集未成功 2/)).toBeVisible()
  await page.locator('.n-drawer-content').screenshot({ animations: 'disabled', path: testInfo.outputPath('ledger-detail.png') })
})

test('device details preserve the reference modal proportions and read real status contracts', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  await page.clock.setFixedTime(new Date(stamp))
  await stubBuiltSite(page)
  let reads = 0
  let guardConnected = true
  const longShopName = '陶瓷家居收纳厨房用品官方旗舰店（跨区测试）'
  await page.route('**/api/v1/devices/watchdog-overview', (route) => route.fulfill({
    json: [{
      device_enabled: true, device_id: 'd-1', device_name: '自动化2号',
      connection_status: guardConnected ? 'online' : 'offline', version: '0.1.3', last_seen_at: stamp,
      items: [
        { id: 'worker', name: '工作站', kind: 'rpa', state: 'running' },
        { id: 'bit', name: '比特浏览器', kind: 'bit', state: 'offline' },
        { id: 'listing', name: '上架软件', kind: 'task_app', state: 'uncertain', process_state: 'busy' },
        { id: 'listing-window-a', name: '测试上架窗口 A', kind: 'listing_window', state: 'valid', observed_at: stamp },
        { id: 'listing-window-b', name: '测试上架窗口 B', kind: 'listing_window', state: 'needs_verification', observed_at: stamp },
      ],
    }],
  }))
  await page.route('**/api/v1/devices/local-shop-overview', (route) => {
    reads++
    return route.fulfill({ json: [{
      device_id: 'd-1', device_enabled: true, device_name: '自动化2号', shops: [{
        local_shop_id: 'shop-1', platform_shop_id: 'P-1', shop_name: '水物语',
        platform: 'douyin', session_status: 'unknown', status_observed_at: stamp,
        compass_session_status: 'valid', compass_status_observed_at: stamp,
      }, {
        local_shop_id: 'shop-2', platform_shop_id: 'P-2', shop_name: longShopName,
        platform: 'douyin', session_status: 'valid', status_observed_at: stamp,
        compass_session_status: 'valid', compass_status_observed_at: stamp,
      }, {
        local_shop_id: 'shop-3', platform_shop_id: 'P-3', shop_name: '短',
        platform: 'douyin', session_status: 'unknown', status_observed_at: null,
        compass_session_status: 'unknown', compass_status_observed_at: null,
      }],
    }] })
  })
  await page.route('**/api/v1/devices/sourcing-account-overview', (route) => route.fulfill({
    json: { items: [{
      reporterId: 'agent', installationId: 'install', deviceName: 'host-2',
      appVersion: '1.0', lastSeenAt: Date.parse(stamp) / 1000, online: true,
      accounts: [{
        accountId: 'a-1', name: '1688 测试账号', sessionStatus: 'valid',
        sessionCheckedAt: Date.parse(stamp) / 1000, workStatus: 'idle',
      }],
    }] },
  }))
  await page.route('**/api/v1/devices/sourcing-bindings', (route) => route.fulfill({
    json: [{ installation_id: 'install', device_id: 'd-1', host_name: 'host-2' }],
  }))
  await page.goto('/#/?view=groups')
  const issues = page.locator('.overview-control-bar .overview-hub-issue')
  await expect(issues).toHaveText(/5 项异常/)
  expect(reads).toBe(1)
  await issues.click()
  const dialog = page.locator('.overview-modal')
  await expect(dialog.getByText('5 项异常', { exact: true })).toBeVisible()
  await expect(dialog.getByRole('switch', { name: '仅看异常' })).toBeChecked()
  await expect(dialog.getByText('测试上架窗口 B')).toBeVisible()
  await expect(dialog.getByText('测试上架窗口 A')).toHaveCount(0)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  await page.getByRole('button', { name: '中控明细' }).click()
  await expect(dialog.getByRole('switch', { name: '仅看异常' })).not.toBeChecked()
  expect(reads).toBe(1)
  await expect(dialog).toBeVisible()
  await expect(dialog.getByText('会话 待复验')).toBeVisible()
  await expect(dialog.getByText('罗盘 有效').first()).toBeVisible()
  await expect(dialog.getByText('1688 测试账号')).toBeVisible()
  await expect(dialog.getByText('上架软件')).toBeVisible()
  const listingLine = dialog.locator('.overview-health-line').filter({ hasText: '上架软件' })
  await expect(listingLine).toHaveAttribute('data-abnormal', 'true')
  await expect(listingLine.getByText('工作中', { exact: true })).toBeVisible()
  await expect(listingLine.getByText('结果待核查', { exact: true })).toBeVisible()
  guardConnected = false
  await dialog.getByRole('button', { name: '刷新', exact: true }).click()
  await expect(listingLine.getByText('未确认', { exact: true })).toBeVisible()
  await expect(listingLine.getByText('上次待核查', { exact: true })).toBeVisible()
  await expect(listingLine.getByText('工作中', { exact: true })).toHaveCount(0)
  guardConnected = true
  await dialog.getByRole('button', { name: '刷新', exact: true }).click()
  await expect(listingLine.getByText('工作中', { exact: true })).toBeVisible()
  await expect(dialog.getByText('测试上架窗口 A')).toBeVisible()
  await expect(dialog.getByText('测试上架窗口 B')).toBeVisible()
  await expect(dialog.getByText('会话 需验证')).toBeVisible()
  const accountList = dialog.locator('.overview-health-list--accounts')
  const shopLabels = accountList.getByText('抖店', { exact: true }).locator('..')
  await expect(shopLabels).toHaveCount(3)
  const expectFixedPlatformColumn = async () => {
    const positions = await shopLabels.evaluateAll((labels) => labels.map((label) => label.getBoundingClientRect().left))
    for (const left of positions) expect(left).toBeCloseTo(positions[0], 2)
  }
  await expectFixedPlatformColumn()
  const longNameCell = accountList.getByText(longShopName, { exact: true })
  await expect(longNameCell).toHaveAttribute('title', longShopName)
  await expect(longNameCell).toHaveCSS('text-overflow', 'ellipsis')
  expect(await longNameCell.evaluate((cell) => cell.scrollWidth > cell.clientWidth)).toBe(true)
  await expect(shopLabels.first()).toHaveCSS('color', 'rgb(78, 127, 232)')
  await expect(shopLabels.first()).toHaveCSS('background-color', 'rgb(22, 32, 53)')
  await expect(shopLabels.first().locator('.n-tag__border')).toHaveCSS('border-color', 'rgb(37, 54, 89)')
  const valid = accountList.getByText('会话 有效', { exact: true }).first().locator('..')
  await expect(valid).toHaveCSS('background-color', 'rgb(19, 40, 32)')
  await expect(dialog.locator('.overview-health-device')).toHaveCount(1)
  await expect.poll(async () => (await dialog.boundingBox())?.width).toBeCloseTo(1080, 0)
  await expect.poll(async () => (await dialog.boundingBox())?.height).toBeCloseTo(840, 0)
  const expanded = await dialog.boundingBox()
  const collapse = dialog.getByRole('button', { name: '自动化2号', exact: true })
  await collapse.click()
  await expect(accountList).toHaveCount(0)
  expect(await dialog.boundingBox()).toEqual(expanded)
  await dialog.getByRole('textbox', { name: '搜索设备、软件或账号' }).fill('无匹配设备')
  await expect(dialog.getByText('暂无符合条件的设备')).toBeVisible()
  expect(await dialog.boundingBox()).toEqual(expanded)
  await dialog.getByRole('textbox', { name: '搜索设备、软件或账号' }).clear()
  await collapse.click()
  await expect(accountList).toBeVisible()
  const oldLayout = await page.locator('.overview-control-bar').boundingBox()
  await dialog.screenshot({ path: testInfo.outputPath('control-details.png') })
  await dialog.getByRole('switch', { name: '仅看异常' }).click()
  await expect(dialog.getByText('水物语')).toBeVisible()
  await expect(dialog.getByText('比特浏览器')).toBeVisible()
  await expect(dialog.getByText('上架软件')).toBeVisible()
  await expect(dialog.getByText('结果待核查')).toBeVisible()
  await expect(dialog.getByText('工作站')).toHaveCount(0)
  await expect(dialog.getByText('1688 测试账号')).toHaveCount(0)
  await expect(dialog.getByText('测试上架窗口 A')).toHaveCount(0)
  await expect(dialog.getByText('测试上架窗口 B')).toBeVisible()
  await dialog.getByRole('textbox', { name: '搜索设备、软件或账号' }).fill('比特')
  await expect(dialog.getByText('水物语')).toHaveCount(0)
  const before = reads
  await dialog.getByRole('button', { name: '刷新', exact: true }).click()
  await expect.poll(() => reads).toBeGreaterThan(before)
  expect(await page.locator('.overview-control-bar').boundingBox()).toEqual(oldLayout)
  await page.setViewportSize({ width: 1404, height: 790 })
  await expect.poll(async () => (await dialog.boundingBox())?.width).toBeCloseTo(864, 0)
  await page.setViewportSize({ width: 375, height: 740 })
  await expect.poll(async () => (await dialog.boundingBox())?.width ?? Infinity).toBeLessThanOrEqual(361)
  await dialog.getByRole('switch', { name: '仅看异常' }).click()
  await dialog.getByRole('textbox', { name: '搜索设备、软件或账号' }).clear()
  await expect(shopLabels).toHaveCount(3)
  await expectFixedPlatformColumn()
  await expect(accountList.locator('.overview-health-line').first()).toHaveCSS('grid-template-columns', /^(\d+(\.\d+)?)px$/)
  expect(await accountList.evaluate((el) => el.scrollWidth <= el.clientWidth)).toBe(true)
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
})

test('old completed reports do not remain on AI cards and actual self-reported work still moves', async ({ page }) => {
  const role = {
    id: 'ai-' + '1'.repeat(32), revision: 'b'.repeat(64), window: 17,
    name: '运营中心选品', accountName: '', remark: '', systems: '', description: '', enabled: true,
    work: null,
  }
  let status = 'working'
  let connected = true
  await page.clock.setFixedTime(new Date(stamp))
  await stubBuiltSite(page, { actors: () => [
    { acceptedAt: '2026-12-02T00:00:00Z', leaseState: 'expired', event: {
      eventType: 'actor.status', source: 'operations-center', occurredAt: '2026-12-02T00:00:00Z',
      actor: { id: 'legacy', name: '旧选品 AI' }, group: { id: '1', name: '旧组' }, status: 'completed', detail: {},
    } },
    { acceptedAt: stamp, leaseState: 'active', event: {
      eventType: 'actor.status', source: 'operations-center', occurredAt: stamp,
      actor: { id: role.id, name: '上报名' }, group: { id: '2', name: '找货源' }, status, detail: {},
    } },
  ] })
  await page.route('**/api/v1/ai-management/roles', (route) =>
    route.fulfill({ json: { connected, roles: connected ? [role] : [] } }),
  )
  await page.goto('/#/?view=groups')
  const rail = page.getByLabel('AI 岗位')
  await expect(rail.locator('.overview-role')).toHaveCount(1)
  await expect(rail).toContainText('运营中心选品')
  await expect(rail).not.toContainText('旧选品 AI')
  await expect(rail.locator('.overview-role')).toHaveAttribute('data-active', 'true')
  status = 'completed'
  await page.reload()
  await expect(rail).toContainText('运营中心选品')
  await expect(rail.locator('.overview-role')).toHaveCount(1)
  await expect(rail.locator('.overview-role')).toHaveAttribute('data-active', 'false')
  await expect(rail).toContainText('已完成')
  status = 'working'
  connected = false
  await page.reload()
  // The four empty placeholders render before the actor response on a cold reload.
  await expect(rail).toContainText('上报名')
  await expect(rail.locator('.overview-role')).toHaveCount(1)
  await expect(rail.locator('.overview-role')).toHaveAttribute('data-active', 'true')
  await expect(rail).not.toContainText('旧选品 AI')
})

test('registered AI roles keep distinct identities, they open the actual conversation and stop motion at completion', async ({ page }, testInfo) => {
  const base = '/api/v1/ai-management/roles'
  const role = {
    id: 'ai-' + '1'.repeat(32), revision: 'b'.repeat(64), window: 7,
    name: '选品 AI', accountName: '选品账户', remark: '', systems: '运营中心',
    description: '创建选品策略', enabled: true as boolean,
    work: { state: 'running', updatedAt: Date.parse(stamp) / 1000 },
  }
  let responseState = 'running'
  let actualRev = role.revision
  let messageSent = false
  let historyConflict = true
  let directoryReads = 0
  let submissions = 0
  await page.clock.setFixedTime(new Date(stamp))
  await stubBuiltSite(page, { actors: () => [{
    acceptedAt: stamp, leaseState: 'active',
    event: {
      eventType: 'actor.status', source: 'operations-center',
      actor: { id: role.id, name: '原上报名称' },
      group: { id: '2', name: '找货源' }, status: 'completed', detail: {},
    },
  }] })
  await page.route('**/api/v1/ai-management/roles**', async (route) => {
    const url = new URL(route.request().url())
    if (url.pathname === base) {
      directoryReads++
      return route.fulfill({ json: { connected: true, roles: [
        { ...role, revision: actualRev, work: { ...role.work, state: responseState } },
        { ...role, id: 'ai-' + '2'.repeat(32), name: '未启用岗位', description: '尚未配置', window: 8, work: null, enabled: false },
      ] } })
    }
    if (url.pathname === base + '/7/history') {
      expect(url.searchParams.get('revision')).toBe(role.revision)
      if (historyConflict) return route.fulfill({ status: 409, json: { detail: 'account_changed' } })
      return route.fulfill({ json: {
        messages: [{ seq: 1, role: 'assistant', text: '上一条真实记录', time: Date.parse(stamp) },
          ...(messageSent && responseState === 'completed' ? [{ seq: 2, role: 'assistant', text: '已收到测试消息' }] : [])],
        has_more: false, next_before: null,
      } })
    }
    if (url.pathname === base + '/7/messages') {
      expect(route.request().method()).toBe('POST')
      const payload = route.request().postDataJSON()
      expect(payload).toMatchObject({ revision: role.revision, message: '测试对话' })
      expect(payload.request_id).toMatch(/^req_[a-f0-9]{32}$/)
      submissions++
      messageSent = true
      return route.fulfill({ status: 202, json: { id: 'wf_' + 'a'.repeat(32), status: 'running' } })
    }
    return route.fulfill({ json: { id: 'wf_' + 'a'.repeat(32), status: responseState } })
  })
  await page.goto('/#/?view=groups')
  const rail = page.getByLabel('AI 岗位')
  await expect(rail.locator('.overview-role')).toHaveCount(1)
  await expect(rail.getByText('原上报名称')).toHaveCount(0)
  // A running dispatch does not by itself prove the AI has sent a heartbeat.
  await expect(rail.locator('.overview-role')).toHaveAttribute('data-active', 'false')
  await expect(rail).toContainText('等待上报')
  await page.getByRole('button', { name: 'AI 管理', exact: true }).click()
  const dialog = page.locator('.overview-modal')
  await expect(dialog.getByText('创建选品策略')).toBeVisible()
  await expect(dialog.getByText('未启用岗位')).toBeVisible()
  await expect(dialog.getByText('#7', { exact: true })).toHaveCount(0)
  await expect(dialog.getByText('#8', { exact: true })).toHaveCount(0)
  await dialog.getByText('选品 AI', { exact: true }).hover()
  await expect(page.getByText('选品 AI · 比特窗口 #7', { exact: true })).toBeVisible()
  await dialog.getByRole('button', { name: 'AI 调度', exact: true }).hover()
  await expect(page.getByText('选品 AI · 比特窗口 #7', { exact: true })).toBeHidden()
  await expect(dialog).not.toContainText(/muse/i)
  await dialog.screenshot({ path: testInfo.outputPath('ai-management.png') })
  await dialog.getByRole('button', { name: 'AI 账号' }).click()
  await expect(dialog.getByText(role.id)).toBeVisible()
  await expect(dialog.getByText('#7', { exact: true })).toHaveCount(0)
  await dialog.getByRole('button', { name: '比特窗口', exact: true }).click()
  const roleRow = dialog.locator('.overview-roster').filter({ hasText: '选品 AI' })
  await expect(roleRow.getByText('#7', { exact: true })).toBeVisible()
  await expect(dialog.locator('.overview-roster').filter({ hasText: '未启用岗位' }).getByText('#8', { exact: true })).toBeVisible()
  await page.keyboard.press('Escape')
  await rail.getByRole('button', { name: '与选品 AI对话' }).click()
  await expect(dialog.getByText('岗位绑定已变更，请返回并刷新')).toBeVisible()
  await expect(dialog.getByRole('textbox', { name: '给 AI 的消息' })).toBeDisabled()
  await expect(dialog.locator('.n-alert').filter({ hasText: '岗位绑定已变更，请返回并刷新' })).toHaveCSS('background-color', 'rgb(42, 30, 17)')
  const priorReads = directoryReads
  historyConflict = false
  await dialog.getByRole('button', { name: '返回并刷新岗位' }).click()
  await expect.poll(() => directoryReads).toBeGreaterThan(priorReads)
  expect(submissions).toBe(0)
  const selectedRow = dialog.locator('.overview-roster').filter({ hasText: '选品 AI' })
  await selectedRow.getByRole('button', { name: '对话', exact: true }).click()
  await expect(dialog.getByText('上一条真实记录')).toBeVisible()
  await dialog.getByRole('textbox', { name: '给 AI 的消息' }).fill('测试对话')
  await dialog.getByRole('button', { name: '发送', exact: true }).click()
  await expect.poll(() => submissions).toBe(1)
  responseState = 'completed'
  await expect(dialog.getByText('已收到测试消息')).toBeVisible({ timeout: 8000 })
  await expect(rail.locator('.overview-role')).toHaveAttribute('data-active', 'false')
  await dialog.getByRole('button', { name: '返回岗位' }).click()
  actualRev = 'c'.repeat(64)
  await dialog.getByRole('button', { name: '刷新', exact: true }).click()
  await expect(dialog.getByText('已完成')).toBeVisible()
})

test('AI management keeps its size and fades through long and empty lists', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1755, height: 906 })
  await stubBuiltSite(page)
  const roles = Array.from({ length: 23 }, (_, index) => ({
    id: 'ai-' + String(index + 1).padStart(32, '0'),
    revision: 'b'.repeat(64), window: index + 1,
    name: '测试岗位 ' + (index + 1), accountName: '', remark: '', systems: '运营中心',
    description: '测试职责', enabled: index < 6, work: null,
  }))
  await page.route('**/api/v1/ai-management/roles', (route) =>
    route.fulfill({ json: { connected: true, roles } }),
  )
  await page.goto('/#/?view=groups')
  await page.getByRole('button', { name: 'AI 管理', exact: true }).click()
  const dialog = page.locator('.overview-modal--fixed')
  const list = dialog.getByRole('region', { name: 'AI 账号列表' })
  const search = dialog.getByRole('textbox', { name: '搜索 AI 岗位' })
  await expect.poll(async () => (await dialog.boundingBox())?.height).toBeCloseTo(840, 0)
  const original = await dialog.boundingBox()
  await expect(list.locator('.overview-roster')).toHaveCount(23)
  await expect(list).toHaveCSS('scrollbar-width', 'none')
  await expect(list).toHaveAttribute('data-fade-start', 'false')
  await expect(list).toHaveAttribute('data-fade-end', 'true')
  expect(await list.evaluate((el) => el.offsetWidth - el.clientWidth)).toBe(0)
  await dialog.screenshot({ path: testInfo.outputPath('ai-management-full.png') })
  const toolbarTop = await search.evaluate((el) => el.getBoundingClientRect().top)
  await list.hover()
  await page.mouse.wheel(0, 230)
  await expect(list).toHaveAttribute('data-fade-start', 'true')
  await expect(list).toHaveAttribute('data-fade-end', 'true')
  expect(await search.evaluate((el) => el.getBoundingClientRect().top)).toBe(toolbarTop)
  await list.press('End')
  await expect(list).toHaveAttribute('data-fade-end', 'false')
  await expect(list.getByText('测试岗位 23', { exact: true })).toBeInViewport()
  await search.fill('没有这个岗位')
  await expect(list.getByText('暂无符合条件的岗位')).toBeVisible()
  await expect(list).toHaveCSS('mask-image', 'none')
  await expect(list).not.toHaveAttribute('tabindex')
  expect(await dialog.boundingBox()).toEqual(original)
  await dialog.screenshot({ path: testInfo.outputPath('ai-management-empty.png') })

  await dialog.getByRole('button', { name: '连接设置' }).click()
  await expect(dialog.getByText('比特同步和连接设置在桌面端管理')).toBeVisible()
  expect(await dialog.boundingBox()).toEqual(original)
  await dialog.getByRole('button', { name: '比特窗口' }).click()
  await search.clear()
  await expect(list.locator('.overview-roster')).toHaveCount(23)
  await expect(list).toHaveAttribute('data-fade-start', 'false')
  expect(await dialog.boundingBox()).toEqual(original)
  await page.setViewportSize({ width: 390, height: 690 })
  const phone = await dialog.boundingBox()
  expect(phone).not.toBeNull()
  expect(phone!.x).toBeGreaterThanOrEqual(0)
  expect(phone!.y).toBeGreaterThanOrEqual(0)
  expect(phone!.x + phone!.width).toBeLessThanOrEqual(390)
  expect(phone!.y + phone!.height).toBeLessThanOrEqual(690)
  await search.fill('没有这个岗位')
  await expect(list.getByText('暂无符合条件的岗位')).toBeVisible()
  expect(await dialog.boundingBox()).toEqual(phone)
})

test('system selection and listing share active motion and stop when evidence expires', async ({ page }) => {
  const start = Date.parse('2026-12-04T16:00:00Z')
  await page.clock.install({ time: new Date(start) })
  await page.emulateMedia({ reducedMotion: 'no-preference' })
  const count = (working: number) => ({ working, waiting: 0, unknown: 0, paused: 0 })
  const system: SystemActivitySnapshot = { generatedAt: new Date(start).toISOString(), items: [{
    source: 'operations-center', groupId: '2', counts: { selection: count(1) },
    observedAt: new Date(start).toISOString(), idle: false,
    workingUntil: new Date(start + 45_000).toISOString(), waitingUntil: null,
  }] }
  await stubBuiltSite(page, { actors: () => [], groupActors: () => [], systemActivity: () => system })
  await page.goto('/#/?view=groups')
  const board = page.locator('[data-board=operations]')
  const cards = board.locator('.overview-track-card')
  const active = cards.filter({ hasText: '找货源' })
  await expect(cards.first()).toContainText('找货源')
  await expect(active).toHaveAttribute('data-active', 'true')
  await expect(active).toHaveCSS('animation-name', 'overview-flow')
  await expect(board.locator('.overview-panel-heading > .overview-status')).toContainText('选品中')
  await page.clock.fastForward(46_000)
  await expect(active).toHaveAttribute('data-active', 'false')
  await expect(active).toHaveCSS('animation-name', 'none')
  await expect(active).toContainText('待确认')
  await expect(board.locator('.overview-panel-heading > .overview-status')).toContainText('待确认')
})

test('listing uses real shop names and the shared active-first flow without double-counting progress', async ({ page }) => {
  const running = {
    status: 'working' as const,
    completedCount: 7,
    totalCount: 12,
    taskCount: 2,
    leaseUntil: '2026-12-04T00:06:00+08:00',
  }
  const counts = { published: 2, warehouse: 3, draft: 4, pending: 5, failed: 6 }
  let progress: typeof running | null = running
  const waiting = { ...running, status: 'waiting' as const, completedCount: 0, taskCount: 1 }
  await page.clock.install({ time: new Date(stamp) })
  await stubBuiltSite(page, { overview: (report) => ({
    ...report,
    listing: counts,
    listingShops: [
      {
        id: 'jst:20', name: '厨房百货', published: 0, warehouse: 0, draft: 0, pending: 0, failed: 0,
        progress: waiting,
      },
      { id: 'jst:20997548', name: '水物语', ...counts, progress },
      { id: 'jst:30', published: 0, warehouse: 0, draft: 0, pending: 0, failed: 0 },
    ],
  }) })
  await page.goto('/#/?view=groups')
  const board = page.locator('[data-board=listing]')
  const track = board.getByLabel('店铺上架结果', { exact: true })
  const cards = track.locator('.overview-track-card')
  const water = cards.filter({ hasText: '水物语' })
  const kitchen = cards.filter({ hasText: '厨房百货' })
  await expect(board.getByRole('heading', { name: /店铺上架结果.*3 家/ })).toBeVisible()
  await expect(cards.first()).toContainText('水物语')
  await expect(water).toHaveAttribute('data-active', 'true')
  await expect(water).toHaveCSS('animation-name', 'overview-flow')
  await expect(water).toContainText('当前 7/12')
  await expect(water).toContainText('今日处理 20')
  await expect(water).toContainText('上架 2')
  await expect(water).toContainText('入仓 3')
  await expect(kitchen).toContainText('等待')
  await expect(kitchen).toHaveAttribute('data-active', 'false')
  await expect(board.locator('[data-metric=published] strong')).toHaveText('2')
  await expect(track.getByText('店铺名称待同步')).toBeVisible()
  await expect(track).not.toContainText('20997548')

  await page.clock.fastForward(65_000)
  await expect(water).toHaveAttribute('data-active', 'false')
  await expect(water).toHaveCSS('animation-name', 'none')
  await expect(water).toContainText('待确认')
  await expect(water).not.toContainText('7/12')
  await expect(kitchen).toContainText('待确认')

  progress = null
  await page.clock.fastForward(31_000)
  await expect(cards.first()).toContainText('厨房百货')
  await expect(water).not.toContainText('7/12')
  await water.getByRole('button').click()
  const detail = page.locator('.n-drawer-content')
  await expect(detail).toContainText('上架 · 水物语')
  await expect(detail).toContainText('已上架 2 · 已入仓 3 · 草稿 4 · 待确认 5 · 失败 6')
})

test('listing shop totals and their details stay on Beijing today when the top period changes', async ({ page }, testInfo) => {
  const counts = { published: 0, warehouse: 560, failed: 105, pending: 0, draft: 0 }
  const shop = { id: 'jst:11', name: '模拟甲店', ...counts, warehouse: 278, failed: 52 }
  const other = { id: 'jst:12', name: '模拟乙店', ...counts, warehouse: 282, failed: 53 }
  const seen: URLSearchParams[] = []
  await stubBuiltSite(page, {
    overview: (report) => ({
      ...report,
      listing: report.startDate === report.endDate ? counts : { ...counts, failed: 150 },
      listingShops: [shop, other],
    }),
    listingResults: (params) => {
      seen.push(params)
      return { items: [{
        id: 'x', source: 'listing-tool', action: 'listing.warehouse_failed', status: 'failed',
        acceptedAt: stamp, productId: 'item-a', shopId: shop.id,
      }], nextCursor: null }
    },
  })
  await page.goto('/#/?view=groups')
  const board = page.locator('[data-board=listing]')
  const card = board.locator('.overview-track-card').filter({ hasText: shop.name })
  const second = board.locator('.overview-track-card').filter({ hasText: other.name })
  await expect(card).toContainText('今日处理 330')
  await expect(card).toContainText('入仓 278')
  await expect(card).toContainText('失败 52')
  await expect(second).toContainText('今日处理 335')
  await expect(second).toContainText('入仓 282')
  await expect(second).toContainText('失败 53')
  await expect(card).not.toContainText(/暂停|最近|当前|上架/)
  await expect(board).not.toContainText('款商品')
  await expect(card).toHaveAttribute('data-active', 'false')
  await expect(board.locator('[data-metric=warehouse] strong')).toHaveText('560')
  await expect(board.locator('[data-metric=warehouse] small')).toHaveText('仓库回执')
  await expect(board.locator('[data-metric=failed] strong')).toHaveText('105')
  await page.evaluate(() => document.fonts.ready)
  expect(await board.locator('.overview-card-copy__metrics').evaluateAll(rows =>
    rows.every(row => row.scrollWidth <= row.clientWidth + 1),
  )).toBe(true)
  await board.screenshot({ path: testInfo.outputPath('today-shops.png') })
  await board.locator('[data-metric=failed]').click()
  const drawer = page.locator('.n-drawer-content')
  await expect(drawer).toContainText('105 条逐店结果')
  await expect(drawer).toContainText('item-a')
  expect(seen.at(-1)?.get('result')).toBe('failed')
  expect(seen.at(-1)?.get('end')).toBe(stamp)
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await page.getByRole('button', { name: '近7天', exact: true }).click()
  await expect(board.locator('[data-metric=failed] strong')).toHaveText('150')
  await expect(card).toContainText('今日处理 330')
  await board.locator('[data-metric=failed]').click()
  await expect(drawer).toContainText('item-a')
  expect(seen.at(-1)?.get('start')).toBe('2026-11-28T00:00:00+08:00')
  await page.keyboard.press('Escape')
  await expect(drawer).toBeHidden()
  await card.getByRole('button').click()
  await expect(drawer).toContainText('今日处理 330 · 已上架 0 · 已入仓 278')
  await expect(drawer).toContainText('item-a')
  expect(seen.at(-1)?.get('start')).toBe('2026-12-04T00:00:00+08:00')
  expect(seen.at(-1)?.get('shopId')).toBe(shop.id)
  expect(seen.at(-1)?.has('result')).toBe(false)
})

test('the listing refreshes progress in the background faster than the business totals', async ({ page }) => {
  const at = (seconds: number) => new Date(Date.parse(stamp) + seconds * 1000).toISOString()
  const progress = {
    status: 'working' as const, completedCount: 2, totalCount: 8, taskCount: 1, leaseUntil: at(65),
  }
  const counts = { published: 2, warehouse: 0, draft: 0, pending: 0, failed: 0 }
  const oldShop = { ...counts, id: 'jst:20', name: '厨房百货' }
  const newShop = { id: 'jst:10', name: '水物语', progress }
  let overviewReads = 0
  let progressReads = 0
  let snapshot: ListingProgressSnapshot = { generatedAt: at(0), shops: [] }

  await page.clock.install({ time: new Date(stamp) })
  await page.clock.pauseAt(new Date(at(1)))
  await stubBuiltSite(page, {
    overview: (report) => {
      overviewReads += 1
      return {
        ...report,
        generatedAt: at(overviewReads === 1 ? 0 : 30),
        listing: counts,
        listingShops: overviewReads === 1 ? [oldShop] : [oldShop, { ...counts, ...newShop, progress: null }],
      }
    },
    listingProgress: () => {
      progressReads += 1
      return snapshot
    },
  })
  await page.goto('/#/?view=groups')
  const board = page.locator('[data-board=listing]')
  const cards = board.locator('.overview-track-card')
  const water = cards.filter({ hasText: '水物语' })
  await expect(cards).toHaveCount(1)
  await expect.poll(() => progressReads).toBe(1)
  await hideOverviewTab(page)
  await page.clock.runFor(9_000)
  expect(progressReads).toBe(1)

  snapshot = { generatedAt: at(10), shops: [newShop] }
  await page.clock.runFor(1_000)
  await expect(cards.first()).toContainText('水物语')
  await expect(water).toContainText('2/8')
  await expect(water).toHaveAttribute('data-active', 'true')

  snapshot = { generatedAt: at(15), shops: [{ ...newShop, name: '', progress: { ...progress, completedCount: 5 } }] }
  await page.clock.runFor(4_000)
  expect(progressReads).toBe(2)
  await page.clock.runFor(1_000)
  await expect(water).toContainText('5/8')
  await expect(board.locator('[data-metric=published] strong')).toHaveText('2')
  expect(overviewReads).toBe(1)

  snapshot = { generatedAt: at(10), shops: [newShop] }
  await page.clock.runFor(5_000)
  await expect.poll(() => progressReads).toBe(4)
  await expect(water).toContainText('5/8')

  snapshot = { generatedAt: at(25), shops: [{ ...newShop, progress: null }] }
  await page.clock.runFor(5_000)
  await expect(water).toHaveAttribute('data-active', 'false')
  await expect(water).not.toContainText('5/8')
  await expect(cards.first()).toContainText('厨房百货')

  await page.clock.runFor(5_000)
  await expect.poll(() => overviewReads).toBe(2)
  expect(progressReads).toBe(5)
  await page.clock.runFor(5_000)
  await expect.poll(() => progressReads).toBe(6)
})

test('server log drawer is opt-in, filters by ledger ID and keeps cursor bounds', async ({ page }) => {
  await stubBuiltSite(page, { overview: (report) => ({ ...report, logsEnabled: true }) })
  const requests: URL[] = []
  const id = '29b37be3-156a-479c-9104-92b271cf1274'
  const day = '2026-12-03T00:00:00Z'
  await page.route((url) => url.pathname === '/api/v1/reporting/logs', async (route) => {
    const url = new URL(route.request().url())
    requests.push(url)
    const second = Boolean(url.searchParams.get('cursor'))
    const source = second ? 'product-library' : 'operations-center'
    await route.fulfill({ json: {
      items: [{ event: { eventId: id, occurredAt: stamp, source, ledgerTaskId: id,
        category: 'operation', level: 'info', eventType: second ? 'ledger.mirror' : 'candidate.move',
        count: 1 }, acceptedAt: stamp }],
      summary: [{ source, category: 'operation', level: 'info', records: 2, occurrences: 2 }],
      nextCursor: second ? null : 'next-page', start: day, end: stamp, storageBytes: 1024, budgetBytes: 3000000000,
    } })
  })
  await page.goto('/#/?view=groups')
  await page.getByRole('button', { name: '系统日志' }).click()
  await expect(page.getByText('运营中心 · 候选移组')).toBeVisible()
  await page.getByRole('button', { name: '加载更多' }).click()
  await expect(page.getByText('商品库 · 上架回执对账')).toBeVisible()
  expect(requests[1].searchParams.get('start')).toBe(day)
  expect(requests[1].searchParams.get('end')).toBe(stamp)
  const input = page.getByPlaceholder('可输入完整编号，按回车查询')
  await input.fill('invalid')
  await input.press('Enter')
  await expect(page.getByText('请输入完整的 UUID 编号')).toBeVisible()
  expect(requests).toHaveLength(2)
  await input.fill(id)
  await input.press('Enter')
  await expect.poll(() => requests.at(-1)?.searchParams.get('ledgerTaskId')).toBe(id)
  await page.setViewportSize({ width: 390, height: 844 })
  await expect(page.getByText('运营中心 · 候选移组')).toBeVisible()
  if (process.env.SERVER_LOG_PREVIEW) await page.screenshot({ path: process.env.SERVER_LOG_PREVIEW })
})

test('execution logs show separate steps and accept the original 32-character listing task', async ({ page }) => {
  await stubBuiltSite(page, { overview: (report) => ({ ...report, logsEnabled: true }) })
  const taskId = 'b8087854-1670-4b3f-8957-0bf09982032c'
  const when = new Date().toISOString()
  const events = [
    ['listing-tool', 'image', 'failed'], ['workstation', 'marketing', 'pending'],
    ['sourcing-1688', 'shipping', 'ok'], ['guest-1688', 'receipt', 'ack'],
  ].map(([source, step, outcome], i) => ({
    source, step, eventType: 'execution.' + outcome, category: 'runtime', level: i < 2 ? 'warning' : 'info',
    eventId: 'aeaf9348-8aba-49f0-8a79-49b21d73b01' + i, occurredAt: when, count: 1, taskId: i ? null : taskId,
  }))
  await page.route('**/api/v1/reporting/logs?*', async (route) => {
    const query = new URL(route.request().url()).searchParams
    const rows = events.filter(x => !query.get('taskId') || query.get('taskId') === x.taskId)
    if (query.get('executors') !== 'true') return route.abort()
    return route.fulfill({ json: {
      start: when, end: when, storageBytes: null, budgetBytes: 3000000000, nextCursor: null,
      items: rows.map(event => ({ event, acceptedAt: when })),
      summary: rows.map(({ source, category, level }) => ({ source, category, level, records: 1, occurrences: 1 })),
    } })
  })
  await page.goto('/#/?view=groups')
  await page.getByRole('button', { name: '系统日志' }).click()
  for (const text of ['聚水潭上架 · 转存图片', '工作站 · 优惠', '1688 采集 · 运费', '游客图搜 · 回执']) {
    await expect(page.getByText(text)).toBeVisible()
  }
  await page.getByText('账本任务编号', { exact: true }).first().click()
  await page.getByText('原任务编号', { exact: true }).last().click()
  const input = page.getByPlaceholder('可输入完整编号，按回车查询')
  await input.fill(taskId.replaceAll('-', ''))
  await input.press('Enter')
  await expect(page.getByText('工作站 · 优惠')).toHaveCount(0)
  await expect(page.getByText('聚水潭上架 · 转存图片')).toBeVisible()
})


test('live overview links current AI, snapshots and receipts without writing business state', async ({
  page,
}, testInfo) => {
  const writes: string[] = []
  let groupsRead = 0,
    fullRead = 0,
    changed = false
  page.on('request', (req) => {
    if (req.method() !== 'GET') writes.push(req.method())
    const url = new URL(req.url())
    if (url.pathname === '/api/v1/reporting/groups') groupsRead++
    if (isOverviewSummary(url)) fullRead++
  })
  await page.setViewportSize({ width: 1610, height: 962 })
  await page.clock.install({ time: new Date(stamp) })
  await page.clock.pauseAt(new Date(Date.parse(stamp) + 2000))
  const shops = ['甲店', '乙店', '丙店', '丁店', '戊店'].map((name, index) => ({
    id: 'jst:' + index,
    name,
    published: 12 - index,
    warehouse: index,
    draft: 0,
    failed: 0,
    pending: index === 2 ? 1 : 0,
  }))
  await stubBuiltSite(page, {
    operationSnapshot: () => ({
      observedAt: changed ? '2026-12-04T00:05:10+08:00' : stamp,
      snapshotId: changed ? 'ops-2' : 'ops-1',
      rows: operationsGroups.map((row) =>
        changed
          ? {
              ...row,
              snapshotId: 'ops-2',
              productCount: row.id === '2' ? 8 : row.productCount,
              name: row.id === '2' ? '新组名' : row.name,
            }
          : row,
      ),
    }),
    listingProgress: () => ({ generatedAt: stamp, shops: [] }),
    overview: (report) => ({
      ...report,
      logsEnabled: true,
      listingShops: shops,
      listing: { published: 50, warehouse: 10, draft: 0, pending: 1, failed: 0 },
      verifiedPromotions: 7,
      buckets: { published: [4, 6, 5, 12, 0, 16, 7], warehouse: [1, 3, 1, 1, 2, 1, 1] },
    }),
    actors: () => [
      {
        acceptedAt: stamp,
        leaseState: 'active',
        event: {
          source: 'operations-center',
          eventType: 'actor.status',
          status: 'working',
          actor: { id: 'new-ai', name: '新岗位' },
          group: { id: '2', name: '旧组名' },
          detail: { completedCount: changed ? 5 : 3, totalCount: 8 },
        },
      },
    ],
  })
  await page.goto('/')
  const group = page.locator('.live-group').filter({ hasText: '新岗位' })
  const actor = page.locator('.live-actor').filter({ hasText: '新岗位' })
  await expect(group).toContainText('找货源')
  await expect(actor).toContainText('找货源')
  await expect(actor).toContainText('3 / 8')
  await actor.hover()
  await expect(group).toHaveAttribute('data-focus', 'true')
  await expect(page.locator('.live-kpi').nth(2)).toContainText('7')
  await expect(page.locator('.live-belt .app-fade-scroll')).toHaveAttribute('data-fade-end', 'true')
  await page.clock.runFor(5100)
  expect(groupsRead).toBe(1)
  changed = true
  await page.clock.runFor(5100)
  await expect(group).toContainText('新组名')
  await expect(group.locator('em')).toHaveText('-1')
  await expect(actor).toContainText('新组名')
  await expect(actor).toContainText('5 / 8')
  expect(fullRead).toBe(1)
  expect(groupsRead).toBe(2)
  await page.mouse.move(1, 1)
  for (const width of [1610, 1024, 375]) {
    await page.setViewportSize({ width, height: 962 })
    await page.clock.runFor(100)
    expect(
      await page.locator('.is-live').evaluate((el) => el.scrollWidth - el.clientWidth),
    ).toBeLessThanOrEqual(2)
    await page.screenshot({ path: testInfo.outputPath('live-' + width + '.png') })
  }
  await page.getByRole('button', { name: '店铺明细' }).click()
  await page.getByPlaceholder('店名或店铺编号').fill('丙店')
  await expect(page.locator('.live-shops tbody tr')).toHaveCount(1)
  expect(writes).toEqual([])
})

test('the ledger loads on demand and passes only an explicit task ID to logs', async ({ page }) => {
  const id = '29b37be3-156a-479c-9104-92b271cf1274'
  await stubBuiltSite(page, {
    overview: (r) => ({ ...r, logsEnabled: true }),
    listingProgress: () => ({ generatedAt: stamp, shops: [] }),
  })
  const queries: URL[] = []
  await page.route('**/reporting/inspection?**', (route) => {
    const url = new URL(route.request().url())
    queries.push(url)
    return route.fulfill({
      json: {
        coverage: 'complete',
        ledger: {
          asOf: 1790000000,
          items: [
            {
              ledgerTaskId: id,
              source: 'operations-center',
              kind: '自定义任务',
              state: 'review',
              step: '核对回执',
              objectId: 'p1',
              objectType: 'product',
              createdAt: 1790000000,
            },
          ],
        },
      },
    })
  })
  const logs: URL[] = []
  await page.route('**/reporting/logs?**', (route) => {
    logs.push(new URL(route.request().url()))
    return route.fulfill({
      json: {
        items: [],
        summary: [],
        nextCursor: null,
        start: stamp,
        end: stamp,
        storageBytes: 1,
        budgetBytes: 2,
      },
    })
  })
  await page.goto('/')
  await expect(page.locator('.live-home')).toBeVisible()
  expect(queries).toHaveLength(0)
  await page.getByRole('navigation').getByText('任务账本').click()
  await expect(page.getByText('自定义任务')).toBeVisible()
  expect(queries[0].searchParams.get('view')).toBe('ledger')
  expect(logs).toHaveLength(0)
  await page.getByText(id).click()
  await expect.poll(() => queries[1]?.searchParams.get('ledgerTaskId')).toBe(id)
  await page.getByText('查日志').click()
  await expect.poll(() => logs[0]?.searchParams.get('ledgerTaskId')).toBe(id)
})

test('live groups keep different systems separate through disconnect, late response and lease expiry', async ({
  page,
}, testInfo) => {
  const epoch = Date.parse(stamp)
  await page.clock.install({ time: new Date(stamp) })
  await page.clock.pauseAt(new Date(epoch + 2000))
  await page.setViewportSize({ width: 1610, height: 962 })
  const library = {
    source: 'product-library',
    collection: 'product-groups',
    snapshotId: 'library-5',
    observedAt: stamp,
    completedAt: stamp,
    groupCount: 2,
    productCount: 45,
  }
  const stores = ['青瓷', '绿洲', '晨星', '拾光', '蓝海'].map((name, i) => ({
    name,
    id: 'jst:' + i,
    published: 25 - i * 4,
    warehouse: 8 - i,
    draft: 0,
    pending: i === 0 ? 2 : 0,
    failed: 0,
  }))
  const actors: ActorReport[] = [
    ['operations-center', '2', '采购 AI', '找货源'],
    ['product-library', '2', '属性 AI', '上架准备'],
    ['product-library', '2', '改图 AI', '上架准备'],
  ].map(([source, id, name, group], i) => ({
    acceptedAt: stamp,
    leaseState: 'active',
    event: {
      eventType: 'group.status',
      source,
      occurredAt: stamp,
      actor: { id: 'a' + i, name },
      group: { id, name: group },
      status: 'working',
      detail: {
        completedCount: 19 - i * 4,
        totalCount: 24,
        leaseUntil: new Date(epoch + 30000).toISOString(),
      },
    },
  }))
  await stubBuiltSite(page, {
    actors: () => [],
    groupActors: () => actors,
    listingProgress: () => ({ generatedAt: stamp, shops: [] }),
    overview: (report) => ({
      ...report,
      logsEnabled: true,
      groups: [...report.groups, library],
      listingShops: stores,
      listing: { published: 85, warehouse: 30, draft: 0, failed: 0, pending: 2 },
      verifiedPromotions: 12,
      buckets: { published: [5, 8, 0, 17, 10, 6, 8, 12, 19], warehouse: [4, 1, 6, 0, 1, 5, 5, 0, 8] },
    }),
    systemActivity: () => ({
      generatedAt: stamp,
      items: [
        {
          source: 'operations-center',
          groupId: '1',
          observedAt: stamp,
          idle: false,
          waitingUntil: null,
          workingUntil: new Date(epoch + 30000).toISOString(),
          counts: { collection: { working: 2, waiting: 0, unknown: 0, paused: 0 } },
        },
      ],
    }),
  })
  await page.route('**/api/v1/reporting/groups?**', (route) =>
    new URL(route.request().url()).searchParams.get('source') === 'product-library'
      ? route.fulfill({
          json: {
            items: [
              { id: '2', name: '上架准备', productCount: 30, snapshotId: 'library-5' },
              { id: '4', name: '收纳用品', productCount: 15, snapshotId: 'library-5' },
            ],
            total: 2,
          },
        })
      : route.fallback(),
  )
  await page.route('**/api/v1/devices/watchdog-overview', (route) =>
    route.fulfill({
      json: [
        {
          device_enabled: true,
          device_id: 'test-mac',
          device_name: '测试 Mac',
          connection_status: 'online',
          last_seen_at: stamp,
          items: [{ id: 'worker', name: '工作站', kind: 'rpa', state: 'running' }],
        },
      ],
    }),
  )
  await page.route('**/api/v1/devices/local-shop-overview', (route) =>
    route.fulfill({
      json: [
        {
          device_id: 'test-mac',
          device_enabled: true,
          device_name: '测试 Mac',
          shops: stores.map((shop) => ({
            local_shop_id: shop.id,
            platform_shop_id: 'test-' + shop.id,
            shop_name: shop.name,
            platform: 'douyin',
            session_status: 'valid',
            status_observed_at: stamp,
            compass_session_status: 'valid',
            compass_status_observed_at: stamp,
          })),
        },
      ],
    }),
  )
  await page.route('**/api/v1/devices/sourcing-account-overview', (route) =>
    route.fulfill({ json: { items: [] } }),
  )
  await page.route('**/api/v1/devices/sourcing-bindings', (route) => route.fulfill({ json: [] }))
  await page.goto('/')
  const group = page.locator('.live-group').filter({ hasText: '上架准备' })
  await expect(group).toContainText('属性 AI、改图 AI')
  await expect(group).not.toContainText('采购 AI')
  await expect(page.locator('.live-actor').filter({ hasText: '采集中' })).toContainText('进行中 2')
  await expect(page.locator('.live-actor')).toHaveCount(4)
  await page.clock.runFor(500)
  await page.screenshot({ path: testInfo.outputPath('linked-board.png') })
  await page.route('**/reporting/overview?view=flow', (route) =>
    route.fulfill({
      json: {
        generatedAt: new Date(epoch - 5000).toISOString(),
        items: [],
        groups: [],
      },
    }),
  )
  await page.clock.runFor(5500)
  await expect(group).toBeVisible()
  await expect(page.locator('.live-actor').filter({ hasText: '采集中' })).toHaveCount(1)
  await page.route('**/reporting/group-actors?**', (route) => route.fulfill({ status: 503, json: {} }))
  await page.clock.runFor(5500)
  await expect(page.getByText('AI 上报未更新')).toBeVisible()
  await page.clock.runFor(21000)
  await expect(group).toHaveAttribute('data-active', 'false')
  await expect(page.locator('.live-actor').filter({ hasText: '采集中' })).toHaveCount(0)
  await expect(page.locator('.live-actor').filter({ hasText: '待确认' })).toHaveCount(3)
})
