<script setup lang="ts">
import { ChevronRight, Monitor } from '@lucide/vue'
import { NButton, NTag } from 'naive-ui'

import type { WatchdogOverviewDto } from '@/entities/device/api/contracts'
import StatusTag from '@/shared/components/StatusTag.vue'
import { displayClock, displayTime } from '../model/display'
import OverviewIcon from './OverviewIcon.vue'

defineProps<{
  devices: WatchdogOverviewDto[]
  online: number
  incidents: number
  loading: boolean
  failed: boolean
}>()
const emit = defineEmits<{ issues: [] }>()
const hubLink = 'https://center.mysiyuai.top/#/devices'
const labels = {
  online: '在线',
  offline: '离线',
  not_configured: '待接入',
} as const
</script>

<template>
  <section class="overview-control-bar" aria-label="中控设备状态">
    <div class="overview-hub-count">
      <NTag
        class="overview-status overview-hub-badge"
        data-tone="emerald"
        size="small"
        round
      >
        <OverviewIcon :glyph="Monitor" tone="emerald" /> 中控
      </NTag>
      <strong class="overview-mono">
        <template v-if="!loading && !failed"
          >{{ online }} <span>/</span> {{ devices.length }}</template
        >
        <template v-else>—</template>
      </strong>
      <span class="overview-muted">{{ failed ? '暂不可读' : '设备在线' }}</span>
    </div>
    <div class="overview-devices">
      <a
        v-for="device in devices"
        :key="device.device_id"
        class="overview-device overview-mono"
        :href="hubLink"
        target="_blank"
        rel="noopener noreferrer"
        :title="
          device.last_seen_at
            ? '最近心跳 ' + displayTime(device.last_seen_at)
            : labels[device.connection_status]
        "
      >
        <StatusTag
          :label="labels[device.connection_status]"
          appearance="dot"
          :tone="
            device.connection_status === 'online'
              ? 'success'
              : device.connection_status === 'offline'
                ? 'warning'
                : 'neutral'
          "
        />
        <strong>{{ device.device_name }}</strong>
        <span
          >·
          {{
            device.connection_status === 'online' && device.last_seen_at
              ? displayClock(device.last_seen_at)
              : labels[device.connection_status]
          }}</span
        >
      </a>
      <NTag
        class="overview-status overview-recovery overview-mono"
        data-tone="cyan"
        size="small"
        round
        title="守护状态接口暂无恢复次数"
        >自动恢复&nbsp; —</NTag
      >
    </div>
    <div class="overview-hub-links">
      <NButton
        v-if="!loading && !failed"
        class="overview-hub-issue"
        :data-tone="incidents ? 'amber' : 'emerald'"
        size="tiny"
        round
        secondary
        @click="emit('issues')"
      >
        <StatusTag
          :label="incidents ? '有异常' : '正常'"
          appearance="dot"
          :tone="incidents ? 'warning' : 'success'"
        />
        {{ incidents }} 项异常
      </NButton>
      <a
        :href="hubLink"
        target="_blank"
        rel="noopener noreferrer"
        class="overview-hub-link"
      >
        中控明细 <OverviewIcon :glyph="ChevronRight" tone="neutral" />
      </a>
    </div>
  </section>
</template>
