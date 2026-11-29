import { expect, test } from '@playwright/test'

test.skip(process.env.PLAYWRIGHT_API_MODE === 'real', 'Mock mode coverage')

test('shows a searchable device tree and keeps management actions available', async ({ page }) => {
  await page.goto('/#/devices')
  await expect(page.getByRole('columnheader', { name:'设备 / 软件 / 账号' })).toBeVisible()
  const device = page.getByRole('row').filter({ hasText:'杭州-运营机-01' })
  await expect(device).toBeVisible()
  await expect(page.getByText('守护未接入').first()).toBeVisible()
  await device.getByRole('button', { name:'管理' }).click()
  const drawer = page.getByRole('dialog').filter({ hasText:'杭州-运营机-01' })
  await expect(drawer.getByText('执行能力')).toBeVisible()
  await drawer.getByRole('button', { name:'编辑' }).click()
  const edit = page.getByRole('dialog').filter({ hasText:'编辑设备基础记录' })
  await edit.getByPlaceholder('请输入设备名称').fill('测试设备改名')
  await edit.getByRole('button', { name:'保存' }).click()
  await expect(page.getByRole('row').filter({ hasText:'测试设备改名' })).toBeVisible()
  const updatedDrawer = page.getByRole('dialog').filter({ hasText:'测试设备改名' })
  await updatedDrawer.getByRole('button', { name:'停用设备' }).click()
  await expect(updatedDrawer.getByText('已停用', { exact:true })).toBeVisible()
  await updatedDrawer.getByRole('button', { name:'启用设备' }).click()
  await expect(updatedDrawer.getByText('已启用', { exact:true })).toBeVisible()
  await updatedDrawer.getByRole('button', { name:'关闭' }).click()
  await expect(updatedDrawer).toBeHidden()
  const search = page.getByPlaceholder('搜索设备、软件或账号')
  await search.fill('测试设备改名')
  await expect(page.getByText('共 1 条', { exact:true })).toBeVisible()
  await search.fill('不存在的设备')
  await expect(page.getByText('暂无设备', { exact:true })).toBeVisible()
})

test('keeps the table viewport and pagination fixed while filtering', async ({ page }) => {
  await page.setViewportSize({ width:1440, height:900 })
  await page.goto('/#/devices')
  await expect(page.getByText('杭州-运营机-01')).toBeVisible()
  const section = page.locator('.management-list-section')
  const pagination = section.locator('.pagination-bar')
  const measure = async () => {
    const box = await pagination.boundingBox()
    if (!box) throw new Error('pagination not visible')
    return Math.round(box.y)
  }
  const before = await measure()
  await page.getByPlaceholder('搜索设备、软件或账号').fill('不存在的设备')
  await expect(page.getByText('暂无设备', { exact:true })).toBeVisible()
  expect(await measure()).toBe(before)
})

test('configures and tests a system webhook without revealing its URL', async ({
  page,
}) => {
  await page.goto('/#/devices')
  await page.getByText('系统设置', { exact: true }).click()
  await expect(page).toHaveURL(/#\/settings\/notifications$/)
  await expect(page.getByRole('heading', { name: '通知配置' })).toBeVisible()

  await page.getByRole('button', { name: '新增通道' }).click()
  await page.getByPlaceholder('例如：运营告警群').fill('设备告警群')
  await page
    .getByPlaceholder('请输入群机器人 Webhook URL')
    .fill('https://example.test/webhook/super-secret')
  await page.getByRole('button', { name: '保存配置' }).click()
  await expect(page.getByText('通知配置已保存').last()).toBeVisible()
  await expect(page.getByText('Webhook 已配置')).toBeVisible()
  await expect(page.getByText('super-secret')).toHaveCount(0)

  await page.getByRole('button', { name: '保存配置' }).click()
  await expect(page.getByText('通知配置已保存').last()).toBeVisible()
  await page.getByRole('button', { name: '发送测试通知' }).click()
  await expect(page.getByText('测试通知已发送')).toBeVisible()

  for (const theme of ['午夜青', '石墨浅色']) {
    await page.getByRole('button', { name: '切换主题' }).click()
    await page.locator('.n-dropdown').getByText(theme, { exact: true }).click()
    await expect(page.getByRole('heading', { name: '通知配置' })).toBeVisible()
  }
})

for (const viewport of [
  { width: 1920, height: 1080 },
  { width: 1440, height: 900 },
  { width: 1366, height: 768 },
]) {
  test(`keeps Device Center inside ${viewport.width}×${viewport.height} in Light and Dark`, async ({
    page,
  }) => {
    await page.setViewportSize(viewport)
    await page.goto('/#/devices')
    await expect(page.getByRole('region', { name: '筛选条件' })).toBeVisible()
    await expect(page.getByText('杭州-运营机-01')).toBeVisible()

    for (const theme of ['石墨浅色', '午夜青']) {
      await page.getByRole('button', { name: '切换主题' }).click()
      await page.locator('.n-dropdown').getByText(theme, { exact: true }).click()
      const overflow = await page.evaluate(() => ({
        document:
          document.documentElement.scrollWidth >
          document.documentElement.clientWidth,
        body: document.body.scrollWidth > document.body.clientWidth,
      }))
      expect(overflow).toEqual({ document: false, body: false })
    }
  })
}
