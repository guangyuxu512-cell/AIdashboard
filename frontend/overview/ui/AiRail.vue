<script setup lang="ts">
import { NProgress, NTimeline, NTimelineItem } from 'naive-ui'
import StatusTag from '@/shared/components/StatusTag.vue'
import AppButton from '@/shared/ui/AppButton.vue'

import { displayTime, reportTitle, type ActorCard } from '../model/display'
import type { ReportingEvent } from '../model/contracts'

defineProps<{
  actors: ActorCard[]
  events: ReportingEvent[]
  actorCount: number
}>()
const emit = defineEmits<{ event: [item: ReportingEvent] }>()
</script>

<template>
  <aside class="overview-panel overview-ai" aria-label="AI 工作与汇报">
    <div class="overview-panel-heading">
      <h2>AI 工作与汇报</h2>
      <span class="overview-muted">{{ actorCount }} 个已上报</span>
    </div>
    <div class="overview-role-list" aria-label="AI 岗位">
      <article
        v-for="actor in actors"
        :key="actor.id"
        class="overview-role"
        :data-active="actor.active"
      >
        <div class="overview-role-inner">
          <div class="overview-panel-heading">
            <div class="overview-heading-copy">
              <strong :title="actor.name">{{ actor.name }}</strong>
              <p :title="actor.group ?? undefined">
                {{ actor.group ? actor.group + ' · ' : '' }}最后上报
                {{ displayTime(actor.acceptedAt) }}
              </p>
            </div>
            <StatusTag :label="actor.label" :tone="actor.tone" />
          </div>
          <NProgress
            v-if="actor.progress"
            type="line"
            :percentage="
              (100 * actor.progress.completed) / actor.progress.total
            "
            :height="4"
            :show-indicator="false"
          />
          <small v-if="actor.progress"
            >{{ actor.progress.completed }} / {{ actor.progress.total }}</small
          >
        </div>
      </article>
      <p v-if="!actors.length" class="overview-muted">当前未选择岗位卡片</p>
    </div>
    <div class="overview-reports">
      <div class="overview-panel-heading">
        <h2>最新汇报</h2>
        <span class="overview-muted">按收件时间</span>
      </div>
      <div class="overview-timeline">
        <NTimeline v-if="events.length">
          <NTimelineItem
            v-for="event in events"
            :key="event.source + ':' + event.id"
            :type="event.status === 'failed' ? 'warning' : 'info'"
            :time="displayTime(event.acceptedAt)"
          >
            <AppButton tone="text" size="small" @click="emit('event', event)">{{
              reportTitle(event)
            }}</AppButton>
          </NTimelineItem>
        </NTimeline>
        <p v-else class="overview-muted">所选时段暂无结果回传</p>
      </div>
    </div>
  </aside>
</template>
