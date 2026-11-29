<script setup lang="ts">
import { useQuery } from '@tanstack/vue-query'
import dayjs from 'dayjs'
import type { DataTableColumns } from 'naive-ui'
import { computed, h, ref, watch } from 'vue'

import { deviceApi, type WatchdogItemDto, type WatchdogOverviewDto } from '@/entities/device'
import DataTable from '@/shared/components/DataTable.vue'
import FilterBar from '@/shared/components/FilterBar.vue'
import ManagementListSection from '@/shared/components/ManagementListSection.vue'
import PaginationBar from '@/shared/components/PaginationBar.vue'
import StatusTag from '@/shared/components/StatusTag.vue'
import AppButton from '@/shared/ui/AppButton.vue'
import AppInput from '@/shared/ui/AppInput.vue'
import { useAuthStore } from '@/stores/auth'

type Row = { key: string; device: WatchdogOverviewDto; item: WatchdogItemDto | null }
const auth = useAuthStore()
const keyword = ref(''), page = ref(1), pageSize = ref(20)
const query = useQuery({
  queryKey: computed(() => ['devices', 'watchdog-overview', auth.currentUser?.userId, auth.activeTeamId]),
  queryFn: () => deviceApi.getWatchdogOverview(), refetchInterval: 30_000,
})
const rows = computed<Row[]>(() => (query.data.value ?? []).flatMap<Row>((device) => device.items.length
  ? device.items.map((item) => ({ key: `${device.device_id}:${item.id}`, device, item }))
  : [{ key: `${device.device_id}:empty`, device, item: null }]))
const filtered = computed(() => {
  const text = keyword.value.trim().toLowerCase()
  return text ? rows.value.filter((row) => [row.device.device_name, row.item?.name]
    .some((value) => value?.toLowerCase().includes(text))) : rows.value
})
watch([keyword, pageSize, () => auth.activeTeamId], () => { page.value = 1 })
watch(filtered, (items) => { page.value = Math.min(page.value, Math.max(1, Math.ceil(items.length / pageSize.value))) })
const visible = computed(() => filtered.value.slice((page.value - 1) * pageSize.value, page.value * pageSize.value))
const kinds: Record<WatchdogItemDto['kind'], string> = {
  process:'程序', task_app:'任务程序', rpa:'店群执行端', worker:'执行端', sourcing:'1688 采集',
  bit:'比特浏览器', service:'Windows 服务', plugin:'采集插件',
}
const states: Record<WatchdogItemDto['state'], { label: string; tone: 'success' | 'warning' | 'error' | 'neutral' }> = {
  running:{ label:'运行中', tone:'success' }, busy:{ label:'工作中', tone:'success' },
  offline:{ label:'未运行', tone:'error' }, network_error:{ label:'连接异常', tone:'warning' },
  starting:{ label:'恢复中', tone:'warning' }, disabled:{ label:'未启用', tone:'neutral' },
  uncertain:{ label:'待核查', tone:'warning' }, error:{ label:'异常', tone:'error' },
  paused:{ label:'已暂停', tone:'neutral' }, unconfigured:{ label:'未配置', tone:'neutral' },
}
const columns: DataTableColumns<Row> = [
  { title:'设备', key:'device', minWidth:150, render:(row) => row.device.device_name },
  { title:'软件', key:'name', minWidth:170, render:(row) => row.item?.name || '—' },
  { title:'类型', key:'kind', width:150, render:(row) => row.item ? kinds[row.item.kind] : '—' },
  { title:'守护状态', key:'guard', width:130, render:(row) => h(StatusTag, {
    label:row.device.connection_status === 'online' ? '在线' : row.device.connection_status === 'offline' ? '未连接' : '未接入',
    tone:row.device.connection_status === 'online' ? 'success' : 'neutral',
  }) },
  { title:'软件状态', key:'state', width:130, render:(row) => row.item && row.device.connection_status === 'online'
    ? h(StatusTag, states[row.item.state]) : '—' },
  { title:'最近上报', key:'seen', minWidth:170, render:(row) => row.device.last_seen_at && dayjs(row.device.last_seen_at).isValid()
    ? dayjs(row.device.last_seen_at).format('YYYY-MM-DD HH:mm:ss') : '—' },
  { title:'守护版本', key:'version', width:120, render:(row) => row.device.version || '—' },
]
</script>

<template>
  <div class="watchdog-status-section">
    <FilterBar>
      <AppInput v-model="keyword" width="md" clearable placeholder="搜索设备或软件" />
      <template #actions><AppButton :loading="query.isFetching.value" @click="query.refetch()">刷新</AppButton></template>
    </FilterBar>
    <ManagementListSection>
      <DataTable :columns="columns" :data="visible" :loading="query.isLoading.value" :error="query.error.value ? '加载失败' : null"
        :row-key="(row) => (row as Row).key" :scroll-x="1000" show-header-when-empty empty-description="暂无设备"
        viewport="fill" @retry="query.refetch()" />
      <PaginationBar v-model:page="page" v-model:page-size="pageSize" :item-count="filtered.length" />
    </ManagementListSection>
  </div>
</template>

<style scoped>
.watchdog-status-section { display:flex; min-height:0; flex:1; flex-direction:column; gap:var(--space-4); }
</style>
