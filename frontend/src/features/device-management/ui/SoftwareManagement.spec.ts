import { flushPromises, mount } from '@vue/test-utils'
import { NSelect, NSwitch } from 'naive-ui'
import { afterEach, expect, it, vi } from 'vitest'
import { deviceApi, type DeviceSoftware } from '@/entities/device'
import SoftwareManagement from './SoftwareManagement.vue'

vi.mock('@/stores/auth', () => ({ useAuthStore: () => ({ activeTeamId: 'team', currentUser: { userId: 'admin' } }) }))
vi.mock('@/entities/device', () => ({ deviceApi: { readSoftware: vi.fn(), saveSoftware: vi.fn() } }))

const snapshot: DeviceSoftware = {
  policy: { revision: 1, listing: 'managed', restart: true, auto_update: true, guard_update: true },
  latest: { 'listing-tool': '0.3.63', 'siyu-watchdog': '0.1.8' },
  observed: { revision: 1, guard: '0.1.8', guard_state: 'current', listing: '0.3.62',
    listing_running: true, listing_state: 'busy' },
  observed_at: new Date().toISOString(),
}
function open() {
  return mount(SoftwareManagement, {
    props: { modelValue: { id: 'one', name: '设备一' } },
    global: { stubs: {
      Drawer: { template: '<div><slot /></div>' },
      DrawerContent: { template: '<div><slot /><slot name="footer" /></div>' },
    } },
  })
}
afterEach(() => vi.resetAllMocks())
it('manages the extension separately, never offering to restart a shared browser', async () => {
  const row = { ...snapshot,
    policy: { ...snapshot.policy, clients: { 'douyin-collector': { mode: 'managed' as const, auto_update: true, restart: false } } },
    latest: { ...snapshot.latest, 'douyin-collector': '0.4.7' },
    observed: { ...snapshot.observed!, clients: {
      'douyin-collector': { version: '0.4.6', running: true, state: 'pending_exit' },
    } },
    observed_at: new Date().toISOString() }
  vi.mocked(deviceApi.readSoftware).mockResolvedValue(row)
  const view = open()
  try {
    await flushPromises()
    const section = view.findAll('section').find(item => item.text().includes('抖音采集插件'))!
    expect(section.text()).toContain('运行版本 0.4.6 · 发布版本 0.4.7')
    expect(section.text()).toContain('等待比特窗口正常重开')
    expect(section.text()).not.toContain('异常退出后自动重启')
    expect(section.findAllComponents(NSwitch)).toHaveLength(1)
  } finally { view.unmount() }
})
it('shows live vs released versions and reads saved policy back without claiming installation', async () => {
  const policy = { ...snapshot.policy, revision: 2, listing: 'off' as const, restart: false, auto_update: false }
  vi.mocked(deviceApi.readSoftware).mockImplementationOnce(async () => {
    await new Promise(resolve => setTimeout(resolve, 5))
    return { ...snapshot, observed_at: new Date().toISOString() }
  }).mockResolvedValueOnce({ ...snapshot, policy })
  vi.mocked(deviceApi.saveSoftware).mockResolvedValueOnce(policy)
  const view = open()
  try {
    await vi.waitFor(() => expect(view.text()).toContain('运行版本 0.3.62 · 发布版本 0.3.63'))
    expect(view.text()).toContain('等待任务结束')
    expect(view.findAllComponents(NSwitch)).toHaveLength(3)
    view.getComponent(NSelect).vm.$emit('update:value', 'off')
    await flushPromises()
    expect(view.findAllComponents(NSwitch)).toHaveLength(1)
    await view.findAll('button').find(button => button.text() === '保存')!.trigger('click')
    await flushPromises()
    expect(deviceApi.saveSoftware).toHaveBeenCalledWith('one', { ...policy, revision: 1 })
    expect(deviceApi.readSoftware).toHaveBeenCalledTimes(2)
    expect(view.text()).toContain('等待设备确认')
    expect(view.text()).not.toContain('0.3.62')
  } finally { view.unmount() }
})
it('never renders the previous computer when its response arrives late', async () => {
  let delayed!: (data: DeviceSoftware) => void
  vi.mocked(deviceApi.readSoftware).mockReturnValueOnce(new Promise(resolve => { delayed = resolve }))
    .mockResolvedValueOnce({ ...snapshot, observed: null, observed_at: null })
  const view = open()
  try {
    await view.setProps({ modelValue: { id: 'two', name: '设备二' } })
    await flushPromises()
    delayed(snapshot)
    await flushPromises()
    expect(view.text()).not.toContain('0.3.62')
    expect(view.text()).toContain('等待设备确认')
    expect(deviceApi.saveSoftware).not.toHaveBeenCalled()
  } finally { view.unmount() }
})

it('keeps per-client choices independent, including on older guards, and checks nested read-back', async () => {
  const prior = { ...snapshot.policy, clients: { sourcing: { mode: 'managed' as const, auto_update: true, restart: false } } }
  const initial = { ...snapshot, policy: prior, observed_at: new Date().toISOString() }
  const desired = { ...prior, clients: { ...prior.clients, workstation: { mode: 'managed' as const, auto_update: true, restart: false } } }
  vi.mocked(deviceApi.readSoftware).mockResolvedValueOnce(initial)
    .mockResolvedValueOnce({ ...initial, policy: { ...prior, revision: 2 } })
  vi.mocked(deviceApi.saveSoftware).mockResolvedValueOnce({ ...desired, revision: 2 })
  const view = open()
  try {
    await flushPromises()
    expect(view.text()).toContain('需先更新思余管家')
    expect(view.findAllComponents(NSelect)).toHaveLength(3)
    view.findAllComponents(NSelect)[2]!.vm.$emit('update:value', 'managed')
    await flushPromises()
    view.findAllComponents(NSwitch)[4]!.vm.$emit('update:value', true)
    await flushPromises()
    await view.findAll('button').find(button => button.text() === '保存')!.trigger('click')
    await flushPromises()
    expect(deviceApi.saveSoftware).toHaveBeenCalledWith('one', desired)
    expect(view.text()).toContain('保存结果未确认')
    expect(prior.clients).not.toHaveProperty('workstation')
  } finally { view.unmount() }
})

it('shows each live client independently of its neighbour and advertised package', async () => {
  vi.mocked(deviceApi.readSoftware).mockResolvedValueOnce({
    ...snapshot, observed_at: new Date().toISOString(),
    policy: { ...snapshot.policy, clients: {} },
    latest: { ...snapshot.latest, sourcing: '0.1.54', workstation: '0.6.0-dev.123' },
    observed: { ...snapshot.observed!, guard: '0.1.9', clients: {
      sourcing: { version: '0.1.53', running: true, state: 'busy' },
      workstation: { version: '0.6.0-dev.123', running: true, state: 'current' },
    } },
  })
  const view = open()
  try {
    await flushPromises()
    const rows = view.findAll('section')
    expect(rows[1]!.text()).toContain('运行版本 0.1.53 · 发布版本 0.1.54')
    expect(rows[1]!.text()).toContain('等待任务结束')
    expect(rows[2]!.text()).toContain('运行版本 0.6.0-dev.123 · 发布版本 0.6.0-dev.123')
    expect(rows[2]!.text()).toContain('已是最新')
  } finally { view.unmount() }
})
