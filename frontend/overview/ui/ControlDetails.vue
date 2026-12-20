<script setup lang="ts">
import { ChevronDown, ChevronRight, Monitor } from '@lucide/vue'
import { NAlert, NButton, NIcon, NInput, NSwitch } from 'naive-ui'
import { computed, ref, watch } from 'vue'

import { filterOverviewTree } from '@/entities/device/model/device-overview-tree'
import { useAuthStore } from '@/stores/auth'
import SoftwareManagement from '@/features/device-management/ui/SoftwareManagement.vue'
import StatusTag from '@/shared/components/StatusTag.vue'
import AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'
import type { ControlHealth } from '../model/use-control-health'

import { filterHealth, presentHealth } from '../model/control-details'
import { displayTime } from '../model/display'
import ControlHealthList from './ControlHealthList.vue'
import OverviewModal from './OverviewModal.vue'

const auth = useAuthStore()
const software = ref<{ id: string; name: string } | null>(null)
const show = defineModel<boolean>('show', { required: true })
const props = defineProps<{
  health: ControlHealth
  anomaliesOnly: boolean
  scale: number
  now: number
  activeDevice?: string
}>()
const summary = computed(() => props.health.summary)
const keyword = ref('')
const onlyAbnormal = ref(false)
const collapsed = ref<string[]>([])
const visible = computed(() =>
  filterHealth(
    keyword.value
      ? presentHealth(filterOverviewTree(props.health.tree, keyword.value), props.now)
      : props.health.panels,
    onlyAbnormal.value,
  ),
)
watch([show, () => props.activeDevice], ([open, deviceId]) => {
  if (!open) { software.value = null; return }
  onlyAbnormal.value = props.anomaliesOnly
  if (props.anomaliesOnly) collapsed.value = []
  keyword.value = deviceId
    ? (props.health.guards.find((guard) => guard.device_id === deviceId)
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
        v-if="!health.failed && !health.loading"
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
        <NButton size="small" secondary :loading="health.refreshing" @click="health.refresh"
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
    <NAlert v-if="health.failed" type="warning" class="overview-modal__notice"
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
            <NButton v-if="row.deviceId && auth.isSuperAccount" size="tiny" secondary
              @click="software = { id: row.deviceId, name: row.name }">管理软件</NButton>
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
        {{ health.refreshing ? '读取状态中' : '暂无符合条件的设备' }}
      </p>
    </AppFadeScroll>
  </OverviewModal>
  <SoftwareManagement v-if="auth.isSuperAccount && show" v-model="software" />
</template>
