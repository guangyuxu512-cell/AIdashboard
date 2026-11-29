import { shallowMount } from '@vue/test-utils'
import { reactive, ref } from 'vue'
import { beforeEach, expect, it, vi } from 'vitest'

import DataTable from '@/shared/components/DataTable.vue'
import WatchdogStatusSection from './WatchdogStatusSection.vue'

const mocks = vi.hoisted(() => ({
  auth: null as unknown as { currentUser: { userId: string }; activeTeamId: string | null },
  query: null as unknown,
  options: null as unknown as { queryKey: { value: unknown } },
}))
vi.mock('@/stores/auth', () => ({ useAuthStore: () => mocks.auth }))
vi.mock('@tanstack/vue-query', () => ({
  useQuery: (options: unknown) => { mocks.options = options as typeof mocks.options; return mocks.query },
}))

beforeEach(() => {
  mocks.auth = reactive({ currentUser: { userId: 'u1' }, activeTeamId: 'team-a' })
  mocks.query = { data: ref([
    { device_id:'a', device_name:'设备一', connection_status:'online', version:'0.1.2', last_seen_at:'2026-11-29T00:00:00Z',
      items:[{ id:'rpa', name:'店群', kind:'rpa', state:'network_error' }] },
    { device_id:'b', device_name:'设备二', connection_status:'offline', version:'0.1.2', last_seen_at:'2026-11-28T00:00:00Z',
      items:[{ id:'bit', name:'比特', kind:'bit', state:'running' }] },
  ]), isFetching:ref(false), isLoading:ref(false), error:ref(null), refetch:vi.fn() }
})

it('separates software and guard status and does not show stale software as running', () => {
  const wrapper = shallowMount(WatchdogStatusSection, { global:{ renderStubDefaultSlot:true } })
  const table = wrapper.findComponent(DataTable)
  const rows = table.props('data') as Array<{ key:string }>
  const columns = table.props('columns') as unknown as Array<{
    key:string; render:(row: { key:string }) => { props: { label:string } } | string
  }>
  expect(rows.map((row) => row.key)).toEqual(['a:rpa', 'b:bit'])
  expect((columns.find((column) => column.key === 'state')!.render(rows[0]) as { props: { label:string } }).props.label).toBe('连接异常')
  expect(columns.find((column) => column.key === 'state')!.render(rows[1])).toBe('—')
  expect((columns.find((column) => column.key === 'guard')!.render(rows[1]) as { props: { label:string } }).props.label).toBe('未连接')
  expect(mocks.options.queryKey.value).toEqual(['devices', 'watchdog-overview', 'u1', 'team-a'])
})
