<script setup lang="ts">
import { Bot, FileText } from '@lucide/vue'

import { NProgress, NTag, NTimeline, NTimelineItem } from 'naive-ui'

import AppButton from '@/shared/ui/AppButton.vue'
import AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'
import { statusAccent, type OverviewAccent } from '../design/theme'
import { roleVisual } from '../design/role-visual'
import type { ReportingEvent } from '../model/contracts'
import {
  displayClock,
  displayTime,
  overviewBusinessDay,
  reportTitle,
  type ActorCard,
} from '../model/display'
import OverviewIcon from './OverviewIcon.vue'

defineProps<{
  actors: ActorCard[]
  events: ReportingEvent[]
  actorCount: number
  refreshSeconds: number
  statusUnavailable: boolean
  canManage: boolean
}>()
const emit = defineEmits<{
  event: [item: ReportingEvent]
  manage: [roleId?: string]
}>()

function reportAccent(event: ReportingEvent): OverviewAccent {
  if (event.status === 'failed') return 'amber'
  if (event.source === 'product-library') return 'cyan'
  if (event.source === 'listing-tool') return 'emerald'
  return 'blue'
}

function actorDetails(actor: ActorCard, full = false): string {
  const time = (value: string) => {
    const stamp = Date.parse(value)
    return full || !Number.isFinite(stamp) || overviewBusinessDay(stamp) !== overviewBusinessDay(Date.now())
      ? displayTime(value) : displayClock(value)
  }
  const reported = actor.reportedAt ?? actor.acceptedAt
  return [
    actor.group,
    reported ? `${actor.reportedAt ? '上报' : '收到'} ${time(reported)}` : undefined,
    actor.activity,
    actor.reasonCode ? `原因 ${actor.reasonCode}` : undefined,
    actor.progress ? `${actor.progress.completed} / ${actor.progress.total}` : undefined,
    actor.progressAt ? `进度 ${time(actor.progressAt)}` : undefined,
  ].filter(Boolean).join(' · ')
}
</script>

<template>
  <aside class="overview-panel overview-ai" aria-label="AI 工作与汇报">
    <div class="overview-panel-heading">
      <div class="overview-heading-title">
        <OverviewIcon :glyph="Bot" tone="blue" />
        <h2>AI 工作与汇报</h2>
      </div>
      <div class="overview-actions">
        <span class="overview-muted">{{ actorCount }} 个已上报</span>
        <AppButton
          v-if="canManage"
          tone="text"
          size="small"
          @click="emit('manage')"
          >AI 管理</AppButton
        >
      </div>
    </div>
    <AppFadeScroll
      class="overview-role-list"
      content-class="overview-role-list__cards"
      label="AI 岗位"
    >
      <article
        v-for="actor in actors"
        :key="actor.id"
        class="overview-role"
        :data-active="actor.active"
        :data-tone="roleVisual(actor).tone"
      >
        <div class="overview-role-inner">
          <AppButton
            v-if="canManage && actor.managedRoleId"
            class="overview-role-hit"
            tone="text"
            :title="'与' + actor.name + '对话'"
            :aria-label="'与' + actor.name + '对话'"
            @click="emit('manage', actor.managedRoleId)"
          />
          <div class="overview-panel-heading">
            <div class="overview-heading-title">
              <OverviewIcon
                :glyph="roleVisual(actor).glyph"
                :tone="roleVisual(actor).tone"
                boxed
              />
              <div class="overview-heading-copy">
                <strong :title="actor.name">{{ actor.name }}</strong>
                <p :title="actorDetails(actor, true)">{{ actorDetails(actor) }}</p>
              </div>
            </div>
            <NTag
              class="overview-status"
              :data-tone="statusAccent[actor.tone]"
              size="small"
            >
              {{ actor.label }}
            </NTag>
          </div>
          <NProgress
            type="line"
            :height="3"
            :show-indicator="false"
            :percentage="
              actor.progress
                ? (100 * actor.progress.completed) / actor.progress.total
                : 0
            "
            color="var(--overview-accent)"
            rail-color="var(--border-default)"
          />
        </div>
      </article>
      <p v-if="!actors.length" class="overview-muted">当前未选择岗位卡片</p>
    </AppFadeScroll>
    <div class="overview-reports">
      <div class="overview-panel-heading">
        <div class="overview-heading-title">
          <OverviewIcon :glyph="FileText" tone="blue" />
          <h2>最新汇报</h2>
        </div>
        <span class="overview-muted">按收件时间</span>
      </div>
      <AppFadeScroll class="overview-timeline" label="汇报列表">
        <NTimeline v-if="events.length">
          <NTimelineItem
            v-for="event in events"
            :key="event.source + ':' + event.id"
            class="overview-report"
            :data-tone="reportAccent(event)"
            color="var(--overview-accent)"
          >
            <template #header>
              <time
                class="overview-mono"
                :datetime="event.acceptedAt"
                :title="displayTime(event.acceptedAt)"
              >
                {{ displayClock(event.acceptedAt) }}
              </time>
            </template>
            <AppButton tone="text" size="small" @click="emit('event', event)">
              {{ reportTitle(event) }}
            </AppButton>
          </NTimelineItem>
        </NTimeline>
        <p v-else class="overview-muted">所选时段暂无结果回传</p>
      </AppFadeScroll>
    </div>
    <footer class="overview-ai-foot overview-mono">
      <template v-if="statusUnavailable">上报暂不可读 · 每 {{ refreshSeconds }} 秒重试</template>
      <template v-else>每 {{ refreshSeconds }} 秒刷新</template>
    </footer>
  </aside>
</template>
