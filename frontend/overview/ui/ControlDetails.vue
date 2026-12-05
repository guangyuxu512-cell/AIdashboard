<script setup lang="ts">
import { ChevronDown, ChevronRight, Monitor } from '@lucide/vue'
import { useQuery } from '@tanstack/vue-query'
import { NAlert, NButton, NIcon, NInput, NSwitch } from 'naive-ui'
import { computed, ref, watch } from 'vue'

import { deviceOverviewDataSource } from '@/entities/device'
import type {
  DeviceShopOverviewDto,
  WatchdogOverviewDto,
} from '@/entities/device/api/contracts'
import {
  buildOverviewTree,
  filterOverviewTree,
} from '@/entities/device/model/device-overview-tree'
import StatusTag from '@/shared/components/StatusTag.vue'
import AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'
import { useAuthStore } from '@/stores/auth'

import { filterHealth, presentHealth } from '../model/control-details'
import { displayTime } from '../model/display'
import ControlHealthList from './ControlHealthList.vue'
import OverviewModal from './OverviewModal.vue'

const show = defineModel<boolean>('show', { required: true })
const props = defineProps<{
  guards: WatchdogOverviewDto[]
  guardFailed: boolean
  guardLoading: boolean
  scale: number
  now: number
  activeDevice?: string
  refreshGuards: () => Promise<unknown>
}>()
const auth = useAuthStore()
const keyword = ref('')
const onlyAbnormal = ref(false)
const collapsed = ref<string[]>([])
const scope = computed(
  () => [auth.currentUser?.userId, auth.activeTeamId] as const,
)
const shops = useQuery({
  queryKey: computed(() => ['overview-device-shops', ...scope.value]),
  queryFn: deviceOverviewDataSource.getShopOverview,
  enabled: show,
  refetchInterval: 30_000,
})
const canReadSourcing = computed(() => show.value && auth.isSuperAccount)
const sourcing = useQuery({
  queryKey: computed(() => ['overview-device-sourcing', scope.value[0]]),
  queryFn: deviceOverviewDataSource.getSourcingOverview,
  enabled: canReadSourcing,
  refetchInterval: 30_000,
})
const bindings = useQuery({
  queryKey: computed(() => ['overview-device-bindings', scope.value[0]]),
  queryFn: deviceOverviewDataSource.getSourcingBindings,
  enabled: canReadSourcing,
  refetchInterval: 30_000,
})
const failed = computed(
  () =>
    props.guardFailed ||
    shops.isError.value ||
    (auth.isSuperAccount && (sourcing.isError.value || bindings.isError.value)),
)
const refreshing = computed(
  () =>
    props.guardLoading ||
    shops.isFetching.value ||
    (auth.isSuperAccount &&
      (sourcing.isFetching.value || bindings.isFetching.value)),
)
const tree = computed(() => {
  const devices = new Map<string, DeviceShopOverviewDto>()
  for (const device of shops.data.value ?? [])
    if (device.device_enabled) devices.set(device.device_id, device)
  for (const guard of props.guards)
    if (guard.device_enabled && !devices.has(guard.device_id))
      devices.set(guard.device_id, {
        device_id: guard.device_id,
        device_name: guard.device_name,
        device_enabled: true,
        worker_runtime: null,
        available: false,
        last_discovered_at: null,
        shops: [],
      })
  return buildOverviewTree(
    [...devices.values()],
    props.guards,
    auth.isSuperAccount && bindings.data.value
      ? (sourcing.data.value ?? [])
      : [],
    auth.isSuperAccount && !bindings.isError.value
      ? (bindings.data.value ?? [])
      : [],
    { guard: props.guardFailed, sourcing: sourcing.isError.value },
  )
})
const summary = computed(() => {
  const all = presentHealth(tree.value, props.now)
  const devices = all.filter((row) => row.deviceId)
  const software = all.flatMap((row) => row.software)
  const accounts = all.flatMap((row) => row.accounts)
  const count = (rows: typeof software) =>
    rows.filter(
      (item) =>
        item.statuses.length &&
        item.statuses.every((status) => status.tone === 'success'),
    ).length +
    ' / ' +
    rows.length
  return {
    online:
      devices.filter((row) => !row.abnormal).length + ' / ' + devices.length,
    software: count(software),
    accounts: count(accounts),
    anomalies: all.reduce(
      (n, row) =>
        n +
        Number(row.abnormal) +
        [...row.software, ...row.accounts].filter((line) => line.abnormal)
          .length,
      0,
    ),
  }
})
const visible = computed(() =>
  filterHealth(
    presentHealth(filterOverviewTree(tree.value, keyword.value), props.now),
    onlyAbnormal.value,
  ),
)
watch([show, () => props.activeDevice], ([open, deviceId]) => {
  if (!open) return
  onlyAbnormal.value = false
  keyword.value = deviceId
    ? (props.guards.find((guard) => guard.device_id === deviceId)
        ?.device_name ?? '')
    : ''
})
function isOpen(key: string) {
  return !collapsed.value.includes(key)
}
function toggle(key: string) {
  collapsed.value = isOpen(key)
    ? [...collapsed.value, key]
    : collapsed.value.filter((value) => value !== key)
}
async function refresh() {
  await Promise.all([
    props.refreshGuards(),
    shops.refetch(),
    ...(auth.isSuperAccount ? [sourcing.refetch(), bindings.refetch()] : []),
  ])
}
</script>

<template>
  <OverviewModal
    v-model:show="show"
    title="中控明细"
    :glyph="Monitor"
    tone="emerald"
    :scale="scale"
    fixed-height
  >
    <template #actions>
      <StatusTag :label="summary.online + ' 设备守护在线'" tone="success" />
      <StatusTag :label="'软件进程 ' + summary.software" tone="info" />
      <StatusTag :label="'平台会话 ' + summary.accounts" tone="info" />
      <StatusTag
        v-if="!failed"
        :label="summary.anomalies ? summary.anomalies + ' 项异常' : '运行正常'"
        :tone="summary.anomalies ? 'warning' : 'success'"
      />
    </template>
    <div class="overview-modal__toolbar">
      <div class="overview-modal__inline">
        <NInput
          v-model:value="keyword"
          class="overview-modal__search"
          clearable
          size="small"
          placeholder="搜索设备、软件或账号"
          :input-props="{ 'aria-label': '搜索设备、软件或账号' }"
        />
        <label class="overview-modal__filter">
          <NSwitch
            v-model:value="onlyAbnormal"
            size="small"
            aria-label="仅看异常"
          />
          <span>仅看异常</span>
        </label>
      </div>
      <div class="overview-modal__inline">
        <NButton size="small" secondary :loading="refreshing" @click="refresh"
          >刷新</NButton
        >
        <NButton
          tag="a"
          href="https://center.mysiyuai.top/#/devices"
          target="_blank"
          rel="noopener noreferrer"
          size="small"
          type="primary"
          >设备管理</NButton
        >
      </div>
    </div>
    <NAlert v-if="failed" type="warning" class="overview-modal__notice"
      >部分状态暂不可读，请刷新查看最新数据</NAlert
    >
    <AppFadeScroll
      class="overview-modal__viewport"
      content-class="overview-modal__stack overview-health-stack"
      label="设备状态列表"
    >
      <article
        v-for="row in visible"
        :key="row.key"
        class="overview-health-device"
        :data-abnormal="row.abnormal"
      >
        <header class="overview-modal__row overview-health-device__header">
          <div class="overview-modal__inline">
            <NButton
              square
              size="tiny"
              secondary
              :aria-expanded="isOpen(row.key)"
              :aria-label="row.name"
              @click="toggle(row.key)"
            >
              <NIcon
                :component="isOpen(row.key) ? ChevronDown : ChevronRight"
              />
            </NButton>
            <strong class="overview-health-device__title">{{
              row.name
            }}</strong>
            <StatusTag v-bind="row.state" />
            <StatusTag
              v-if="row.deviceId"
              :label="row.software.length + ' 项软件'"
            />
            <StatusTag :label="row.accounts.length + ' 个账号'" />
          </div>
          <time
            v-if="row.time"
            class="overview-muted overview-mono"
            :datetime="row.time"
            >心跳 {{ displayTime(row.time) }}</time
          >
        </header>
        <div
          v-if="isOpen(row.key)"
          class="overview-health-device__body"
          :data-linked="!!row.deviceId"
        >
          <ControlHealthList
            v-if="row.deviceId"
            :items="row.software"
            title="守护与自动化软件"
            count-label="项进程"
            empty="暂无匹配软件"
          />
          <ControlHealthList
            :items="row.accounts"
            title="店铺与平台会话"
            count-label="个账号"
            empty="暂无匹配账号"
            accounts
          />
        </div>
      </article>
      <p v-if="!visible.length" class="overview-modal__empty">
        {{ refreshing ? '读取状态中' : '暂无符合条件的设备' }}
      </p>
    </AppFadeScroll>
  </OverviewModal>
</template>
