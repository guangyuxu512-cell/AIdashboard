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
