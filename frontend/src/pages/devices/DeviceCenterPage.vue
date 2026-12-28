<script setup lang="ts">
import { useQuery } from '@tanstack/vue-query'
import dayjs from 'dayjs'
import { NAlert, NSpace, type DataTableColumns, type DataTableRowKey, useMessage } from 'naive-ui'
import { computed, h, ref, watch } from 'vue'

import { deviceOverviewDataSource, workerShopSessionStatusMeta, type SourcingAgentPresenceDto } from '@/entities/device'
import { useDeviceManagement } from '@/features/device-management'
import DataTable from '@/shared/components/DataTable.vue'
import FilterBar from '@/shared/components/FilterBar.vue'
import ManagementListSection from '@/shared/components/ManagementListSection.vue'
import PaginationBar from '@/shared/components/PaginationBar.vue'
import StatusTag from '@/shared/components/StatusTag.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import AppDialog from '@/shared/ui/AppDialog.vue'
import AppInput from '@/shared/ui/AppInput.vue'
import AppSelect from '@/shared/ui/AppSelect.vue'
import { useAuthStore } from '@/stores/auth'
import SoftwareManagement from '@/features/device-management/ui/SoftwareManagement.vue'
import DeviceManagementOverlays from './DeviceManagementOverlays.vue'
import { buildOverviewTree, expandableOverviewKeys, filterOverviewTree, type OverviewRow } from '@/entities/device/model/device-overview-tree'
import { overviewStatuses, sourcingSession } from '@/entities/device/model/device-overview-state'

const software = ref<{ id: string; name: string } | null>(null)
const auth = useAuthStore()
const message = useMessage()
const management = useDeviceManagement()
const includeArchived = ref(false)
const keyword = ref(''), page = ref(1), pageSize = ref(20)
const shopQuery = useQuery({
  queryKey: computed(() => ['devices', 'shop-overview', auth.currentUser?.userId, auth.activeTeamId]),
  queryFn: () => deviceOverviewDataSource.getShopOverview(), refetchInterval: 60_000,
})
const guardQuery = useQuery({
  queryKey: computed(() => ['devices', 'watchdog-overview', auth.currentUser?.userId, auth.activeTeamId]),
  queryFn: () => deviceOverviewDataSource.getWatchdogOverview(), refetchInterval: 30_000,
})
const sourcingEnabled = computed(() => auth.isSuperAccount)
const sourcingQuery = useQuery({
  queryKey: computed(() => ['devices', 'sourcing-account-overview', auth.currentUser?.userId]),
  queryFn: () => deviceOverviewDataSource.getSourcingOverview(), refetchInterval: 15_000, enabled: sourcingEnabled,
})
const bindingsQuery = useQuery({
  queryKey: computed(() => ['devices', 'sourcing-bindings', auth.currentUser?.userId]),
  queryFn: () => deviceOverviewDataSource.getSourcingBindings(), enabled: sourcingEnabled,
})
const rows = computed(() => buildOverviewTree(
  shopQuery.data.value ?? [], guardQuery.data.value ?? [],
  auth.isSuperAccount && bindingsQuery.data.value !== undefined ? (sourcingQuery.data.value ?? []) : [],
  auth.isSuperAccount ? (bindingsQuery.data.value ?? []) : [],
  { guard: !!guardQuery.error.value, sourcing: !!sourcingQuery.error.value, includeArchived: includeArchived.value },
))
const filtered = computed(() => filterOverviewTree(rows.value, keyword.value))
const visible = computed(() => filtered.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value))
watch([keyword, pageSize, includeArchived, () => auth.activeTeamId], () => { page.value = 1 })
watch(filtered, (items) => { page.value = Math.min(page.value, Math.max(1, Math.ceil(items.length / pageSize.value))) })
const expanded = ref<DataTableRowKey[]>([])
const knownKeys = new Set<string>()
watch(rows, (next) => {
  for (const key of expandableOverviewKeys(next)) if (!knownKeys.has(key)) {
    knownKeys.add(key)
    expanded.value = [...expanded.value, key]
  }
}, { immediate: true })
watch(() => auth.activeTeamId, () => { knownKeys.clear(); expanded.value = expandableOverviewKeys(rows.value) })
const displayedExpanded = computed(() => keyword.value.trim() ? expandableOverviewKeys(visible.value) : expanded.value)
function updateExpanded(keys: DataTableRowKey[]) { if (!keyword.value.trim()) expanded.value = keys }

const linkAgent = ref<SourcingAgentPresenceDto | null>(null), selectedDevice = ref<string | null>(null), saving = ref(false)
const deviceOptions = computed(() => (shopQuery.data.value ?? []).map((device) => ({ label: device.device_name, value: device.device_id })))
function openLink(agent: SourcingAgentPresenceDto) {
  linkAgent.value = agent
  selectedDevice.value = bindingsQuery.data.value?.find((binding) => binding.installation_id === agent.installationId)?.device_id ?? null
}
async function saveLink() {
  if (!linkAgent.value || !selectedDevice.value) return
  saving.value = true
  try {
    await deviceOverviewDataSource.bindSourcingInstallation(linkAgent.value.installationId, selectedDevice.value, linkAgent.value.deviceName)
    await bindingsQuery.refetch()
    linkAgent.value = null
    message.success('设备已关联')
  } catch { message.error('关联失败，请重试') }
  finally { saving.value = false }
}
const formatTime = (value?: string | number | null) => {
  const date = typeof value === 'number' ? dayjs.unix(value) : dayjs(value ?? '')
  return date.isValid() ? date.format('YYYY-MM-DD HH:mm:ss') : '—'
}
const columns: DataTableColumns<OverviewRow> = [
  { title:'设备 / 软件 / 账号', key:'name', tree: true, minWidth:250, render:(row) => row.name },
  { title:'类型', key:'kind', width:135, render:(row) => ({ device:'设备', group:'', guard:'思余管家', software:'软件', shop:'抖店', sourcing:'1688 账号', listing_window:'聚水潭窗口', unlinked:'1688 程序' })[row.kind] },
  { title:'状态', key:'status', width:140, render:(row) => {
    if (row.kind === 'device' && row.device?.device_enabled === false)
      return h(StatusTag, { label:'已停用', tone:'neutral' })
    const statuses = overviewStatuses(row)
    return statuses.length ? h(NSpace, { size:'small', wrap:true }, { default:() => statuses.map((status) => h(StatusTag, status)) }) : '—'
  } },
  { title:'抖店 / 1688 会话', key:'session', width:150, render:(row) => row.shop
    ? h(StatusTag, workerShopSessionStatusMeta(row.shop.session_status, row.shop.status_observed_at))
    : sourcingSession(row) ? h(StatusTag, sourcingSession(row)!) : '—' },
  { title:'罗盘', key:'compass', width:150, render:(row) => row.shop
    ? h(StatusTag, workerShopSessionStatusMeta(row.shop.compass_session_status ?? 'unknown', row.shop.compass_status_observed_at, row.shop.compass_session_verified)) : '—' },
  { title:'验证 / 上报时间', key:'time', minWidth:190, render:(row) => row.shop
    ? `${formatTime(row.shop.status_observed_at)} / ${formatTime(row.shop.compass_status_observed_at)}`
    : row.account ? formatTime(row.account.sessionCheckedAt) : row.agent ? formatTime(row.agent.lastSeenAt) : formatTime(row.guard?.last_seen_at) },
  { title:'版本', key:'version', width:120, render:(row) => row.kind === 'guard' ? row.guard?.version || '—' : row.agent?.appVersion || '—' },
  { title:'操作', key:'action', width:170, render:(row) => row.kind === 'device' && row.device
    ? h(NSpace, {}, { default: () => [
      h(AppButton, { tone:'link', size:'small', onClick:() => management.openDetailById(row.device!.device_id) }, { default:() => '管理' }),
      auth.isSuperAccount && h(AppButton, { tone:'link', size:'small', onClick:() => {
        software.value = { id: row.device!.device_id, name: row.name }
      } }, { default:() => '管理软件' }),
    ] })
    : row.agent && auth.isSuperAccount && ((row.kind === 'unlinked' && !row.ambiguous) || row.kind === 'sourcing')
      ? h(AppButton, { tone:'link', size:'small', onClick:() => openLink(row.agent!) },
          { default:() => row.kind === 'unlinked' ? '关联设备' : '更改设备' }) : '—' },
]
async function refresh() {
  const requests: Promise<unknown>[] = [shopQuery.refetch(), guardQuery.refetch()]
  if (auth.isSuperAccount) requests.push(sourcingQuery.refetch(), bindingsQuery.refetch())
  await Promise.all(requests)
}
</script>

<template>
  <div class="page-container device-overview-page">
    <FilterBar>
      <AppInput v-model="keyword" width="md" clearable placeholder="搜索设备、软件或账号" />
      <template #actions>
        <AppButton @click="includeArchived = !includeArchived">{{ includeArchived ? '隐藏已停用' : '显示已停用' }}</AppButton>
        <AppButton :loading="shopQuery.isFetching.value || guardQuery.isFetching.value" @click="refresh">刷新</AppButton>
        <AppButton v-if="auth.isSuperAccount" tone="primary" @click="management.openCreate">+ 添加设备</AppButton>
      </template>
    </FilterBar>
    <NAlert v-if="guardQuery.error.value || (auth.isSuperAccount && (sourcingQuery.error.value || bindingsQuery.error.value))" type="warning" :show-icon="false">
      部分状态加载失败，请刷新。
    </NAlert>
    <ManagementListSection>
      <DataTable :columns="columns" :data="visible" :loading="shopQuery.isLoading.value" :error="shopQuery.error.value ? '加载失败' : null"
        :row-key="(row) => (row as OverviewRow).key" :expanded-row-keys="displayedExpanded" :scroll-x="1200"
        show-header-when-empty empty-description="暂无设备" viewport="fill" @update:expanded-row-keys="updateExpanded" @retry="refresh" />
      <PaginationBar v-model:page="page" v-model:page-size="pageSize" :item-count="filtered.length" />
    </ManagementListSection>
    <SoftwareManagement v-if="auth.isSuperAccount" v-model="software" />
    <DeviceManagementOverlays :management="management" />
    <AppDialog :show="!!linkAgent" title="关联设备" size="sm" :loading="saving" :positive-disabled="!selectedDevice"
      @update:show="(value) => { if (!value) linkAgent = null }" @confirm="saveLink">
      <AppSelect v-model="selectedDevice" :options="deviceOptions" placeholder="选择这台电脑" />
    </AppDialog>
  </div>
</template>

<style scoped>
.device-overview-page { display:flex; height:100%; min-height:0; flex-direction:column; gap:var(--space-4); }
</style>
