import { readFile } from 'node:fs/promises'
import { resolve, sep } from 'node:path'
import { expect, test } from '@playwright/test'

test('the Real bundle keeps execution navigation and removes retired pages', async ({
  page,
}) => {
  const dist = resolve(process.env.EXECUTION_TEST_DIST ?? 'dist')
  let holdBindings = false
  let bindingsRequested = false
  let releaseBindings: () => void = () => {}
  const bindingGate = new Promise<void>((resolveGate) => { releaseBindings = resolveGate })
  await page.route('**/*', async (route) => {
    const url = new URL(route.request().url())
    if (url.origin !== 'https://execution-navigation.test') {
      await route.abort()
      return
    }
    if (url.pathname.startsWith('/api/')) {
      if (url.pathname === '/api/v1/devices/sourcing-bindings' && holdBindings) {
        bindingsRequested = true
        await bindingGate
      }
      const data: Record<string, unknown> = {
        '/api/v1/auth/me': {
          user_id: '00000000-0000-4000-8000-000000000001',
          display_name: '测试管理员',
        },
        '/api/v1/access/me/teams': [
          {
            membership_id: null,
            team_id: '00000000-0000-4000-8000-000000000021',
            team_name: '测试团队',
            team_enabled: true,
            role_code: 'super_account',
            data_scope: 'all',
            membership_enabled: true,
          },
        ],
        '/api/v1/access-management/me/module-access': {
          module_codes: [
            'device',
            'task',
            'schedule',
            'shop',
            'asset',
            'settings',
          ],
          is_super_account: true,
          is_access_administrator: true,
        },
        '/api/v1/devices': { items: [], total: 0, page: 1, page_size: 20 },
        '/api/v1/devices/00000000-0000-4000-8000-000000000091': {
          device_id:'00000000-0000-4000-8000-000000000091', display_name:'设备一', enabled:true,
          location:null, note:null, deleted_at:null, worker_runtime:null,
          created_at:'2026-11-29T00:00:00Z', updated_at:'2026-11-29T00:00:00Z',
        },
        '/api/v1/devices/00000000-0000-4000-8000-000000000091/worker-credential': {
          device_id:'00000000-0000-4000-8000-000000000091', status:'issued', issued_at:null,
        },
        '/api/v1/devices/00000000-0000-4000-8000-000000000091/software': {
          policy: { revision: 1, listing: 'managed', auto_update: true, restart: false, guard_update: false },
          latest: { 'listing-tool': '0.3.63', 'siyu-watchdog': '0.1.8' },
          observed_at: new Date().toISOString(),
          observed: { revision: 1, guard: '0.1.8', guard_state: 'current', listing: '0.3.62',
            listing_running: true, listing_state: 'busy' },
        },
        '/api/v1/devices/00000000-0000-4000-8000-000000000091/local-shops': {
          device_id:'00000000-0000-4000-8000-000000000091', available:true, last_discovered_at:null, shops:[],
        },
        '/api/v1/devices/watchdog-overview': [{
          device_id: '00000000-0000-4000-8000-000000000091', device_name: '设备一',
          device_enabled: true, connection_status: 'online', version: '0.1.2', last_seen_at: new Date().toISOString(),
          items: [
            { id: 'rpa', name: '店群执行端', kind: 'rpa', state: 'running' },
            { id: 'listing', name: '上架软件', kind: 'task_app', state: 'uncertain', process_state: 'busy' },
          ],
        }, {
          device_id: '00000000-0000-4000-8000-000000000092', device_name: 'SY0005',
          device_enabled:true, connection_status:'online', version:'0.1.3', last_seen_at:new Date().toISOString(),
          items:[{ id:'source', name:'1688 采集', kind:'sourcing', state:'network_error' }],
        }],
        '/api/v1/devices/local-shop-overview': [{
          device_id: '00000000-0000-4000-8000-000000000091', device_name: '设备一',
          device_enabled: true, available: true, last_discovered_at: '2026-11-23T05:00:00Z',
          worker_runtime: { connection_status: 'online' }, shops: Array.from({ length: 5 }, (_, index) => ({
            local_shop_id: `local-${index + 1}`, platform_shop_id: `123${index + 1}`, shop_name: `示例店铺${index + 1}`, platform: 'douyin',
            session_status: 'valid', status_observed_at: '2026-11-23T05:00:00Z',
            compass_session_status: 'unknown', compass_status_observed_at: null,
          })),
        }, {
          device_id:'00000000-0000-4000-8000-000000000092', device_name:'SY0005', device_enabled:true,
          available:false, last_discovered_at:null, worker_runtime:null, shops:[],
        }],
        '/api/v1/devices/sourcing-account-overview': { items:[{
          reporterId:'reporter', installationId:'00000000-0000-4000-8000-000000000093', deviceName:'PC-SY',
          appVersion:'0.1.11', lastSeenAt:Date.now() / 1000, online:true,
          accounts:[{ accountId:'account', name:'1688 测试账号', sessionStatus:'valid', sessionCheckedAt:Math.floor(Date.now() / 1000), workStatus:'idle' }],
        }] },
        '/api/v1/devices/sourcing-bindings': [{ installation_id:'00000000-0000-4000-8000-000000000093',
          device_id:'00000000-0000-4000-8000-000000000092', host_name:'PC-SY' }],
      }
      await route.fulfill({ json: data[url.pathname] ?? [] })
      return
    }
    const file = resolve(
      dist,
      `.${decodeURIComponent(url.pathname === '/' ? '/index.html' : url.pathname)}`,
    )
    if (!file.startsWith(`${dist}${sep}`))
      throw new Error('Invalid static asset path')
    const extension = file.split('.').at(-1) ?? ''
    const contentType =
      (
        {
          html: 'text/html',
          js: 'text/javascript',
          css: 'text/css',
          svg: 'image/svg+xml',
          png: 'image/png',
          woff2: 'font/woff2',
        } as Record<string, string>
      )[extension] ?? 'application/octet-stream'
    await route.fulfill({ contentType, body: await readFile(file) })
  })

  for (const oldPath of [
    '/ai-workbench/assets',
    '/settings/ai-models',
    '/products',
    '/product-selection',
    '/product-data',
    '/schedules',
  ]) {
    await page.goto(`/#${oldPath}`)
    await expect(page).toHaveURL(/#\/devices$/)
    const nav = page.getByRole('navigation', { name: '主导航', exact: true })
    await expect(nav).toBeVisible()
    await expect(nav.getByText('AI 工作台', { exact: true })).toHaveCount(0)
    await expect(nav.getByText('AI 素材', { exact: true })).toHaveCount(0)
    await expect(nav.getByText('商品库', { exact: true })).toHaveCount(0)
    await expect(nav.getByText('选品库', { exact: true })).toHaveCount(0)
    await expect(nav.getByText('商品数据', { exact: true })).toHaveCount(0)
    await expect(nav.getByText('自动化中心', { exact: true })).toBeVisible()
  }

  holdBindings = true
  await page.goto('/#/worker-shops')
  await page.reload()
  await expect(page).toHaveURL(/#\/devices$/)
  await expect(page.getByText('共 2 条', { exact: true })).toBeVisible()
  await expect.poll(() => bindingsRequested).toBe(true)
  await expect(page.getByText('待关联', { exact:true })).toHaveCount(0)
  await expect(page.getByText('PC-SY', { exact:true })).toHaveCount(0)
  releaseBindings()
  const body = page.locator('.n-data-table-base-table-body')
  const firstRow = page.getByRole('row', { name: /示例店铺1/ })
  const lastRow = page.getByRole('row', { name: /示例店铺5/ })
  await expect(page.getByRole('row', { name: /设备一/ })).toBeVisible()
  await expect(firstRow).toContainText('有效')
  await expect(firstRow).toContainText('未确认')
  await expect(page.getByText('罗盘', { exact: true }).first()).toBeVisible()
  await expect(page.getByRole('row', { name: /1688 采集/ })).toContainText('连接异常')
  await expect(page.getByRole('row', { name: /上架软件/ })).toContainText('工作中')
  await expect(page.getByRole('row', { name: /上架软件/ })).toContainText('结果待核查')
  await expect(page.getByRole('row', { name: /1688 测试账号/ })).toContainText('有效')
  const device = page.getByRole('row', { name: /设备一/ })
  await device.locator('.n-data-table-expand-trigger').click()
  await expect(firstRow).toHaveCount(0)
  await device.locator('.n-data-table-expand-trigger').click()
  await expect(firstRow).toBeVisible()
  await device.getByRole('button', { name:'管理软件', exact:true }).click()
  const softwareDrawer = page.getByRole('dialog').filter({ hasText:'管理软件 · 设备一' })
  await expect(softwareDrawer.getByText('运行版本 0.3.62 · 发布版本 0.3.63')).toBeVisible()
  await expect(softwareDrawer.getByText('等待任务结束')).toBeVisible()
  await expect(softwareDrawer.getByRole('switch')).toHaveCount(3)
  await page.keyboard.press('Escape')
  await expect(softwareDrawer).toBeHidden()
  await device.getByRole('button', { name:'管理', exact:true }).click()
  const deviceDrawer = page.getByRole('dialog').filter({ hasText:'设备一' })
  await expect(deviceDrawer.getByText('本机店铺与会话')).toBeVisible()
  await expect(deviceDrawer.getByRole('button', { name:'编辑' })).toBeVisible()
  await deviceDrawer.getByRole('button', { name:'关闭' }).click()
  await expect(deviceDrawer).toBeHidden()
  for (const size of [{ width: 1440, height: 1000 }, { width: 1366, height: 768 }]) {
    await page.setViewportSize(size)
    await expect.poll(async () => {
      const bodyBox = await body.boundingBox()
      const firstBox = await firstRow.boundingBox()
      const lastBox = await lastRow.boundingBox()
      return Boolean(bodyBox && firstBox && lastBox && bodyBox.height > 0 && lastBox.y >= firstBox.y)
    }).toBe(true)
  }
  const search = page.getByPlaceholder('搜索设备、软件或账号')
  await search.fill('示例店铺3')
  await expect(page.getByText('共 1 条', { exact: true })).toBeVisible()
  await expect(page.getByRole('row', { name: /示例店铺3/ })).toHaveCount(1)
  await search.clear()
  await expect(page.getByText('共 2 条', { exact: true })).toBeVisible()
  await expect(page.getByRole('row', { name: /店群执行端/ })).toContainText('运行中')
  const nav = page.getByRole('navigation', { name:'主导航', exact:true })
  await nav.getByRole('menuitem', { name:'自动化中心' }).click()
  await expect(nav.getByText('任务状态', { exact:true })).toHaveCount(0)
  await page.goto('/#/tasks')
  await expect(page).toHaveURL(/#\/tasks$/)
  await expect(page.getByText('定时计划', { exact:true })).toHaveCount(0)

})
