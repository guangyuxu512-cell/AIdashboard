<script setup lang="ts">
import { Bot, FileText, Hexagon, Layers, Link, Tag, Upload } from '@lucide/vue'
import { useResizeObserver, useScroll } from '@vueuse/core'
import { NProgress, NTag, NTimeline, NTimelineItem } from 'naive-ui'
import { ref, watch } from 'vue'

import AppButton from '@/shared/ui/AppButton.vue'
import { statusAccent, type OverviewAccent } from '../design/theme'
import type { ReportingEvent } from '../model/contracts'
import {
  displayClock,
  displayTime,
  reportTitle,
  type ActorCard,
} from '../model/display'
import OverviewIcon from './OverviewIcon.vue'

const props = defineProps<{
  actors: ActorCard[]
  events: ReportingEvent[]
  actorCount: number
  refreshSeconds: number
}>()
const emit = defineEmits<{ event: [item: ReportingEvent] }>()
const roleViewport = ref<HTMLElement | null>(null)
const { arrivedState, measure } = useScroll(roleViewport, {
  offset: { top: 2, bottom: 2 },
})
useResizeObserver(roleViewport, () => measure())
watch(() => props.actors.length, measure, { flush: 'post' })

function roleVisual(actor: ActorCard) {
  if (/codex/i.test(actor.name))
    return { glyph: Layers, tone: 'amber' } as const
  if (actor.name.includes('货源')) return { glyph: Link, tone: 'cyan' } as const
  if (actor.name.includes('上架') || actor.source === 'listing-tool')
    return { glyph: Upload, tone: 'emerald' } as const
  if (actor.name.includes('商品') || actor.source === 'product-library')
    return { glyph: Hexagon, tone: 'cyan' } as const
  return { glyph: Tag, tone: 'blue' } as const
}

function reportAccent(event: ReportingEvent): OverviewAccent {
  if (event.status === 'failed') return 'amber'
  if (event.source === 'product-library') return 'cyan'
  if (event.source === 'listing-tool') return 'emerald'
  return 'blue'
}
</script>

<template>
  <aside class="overview-panel overview-ai" aria-label="AI 工作与汇报">
    <div class="overview-panel-heading">
      <div class="overview-heading-title">
        <OverviewIcon :glyph="Bot" tone="blue" />
        <h2>AI 工作与汇报</h2>
      </div>
      <span class="overview-muted">{{ actorCount }} 个已上报</span>
    </div>
    <div
      ref="roleViewport"
      class="overview-role-list"
      role="region"
      aria-label="AI 岗位"
      :data-fade-top="!arrivedState.top"
      :data-fade-bottom="!arrivedState.bottom"
      :tabindex="!arrivedState.top || !arrivedState.bottom ? 0 : undefined"
    >
      <article
        v-for="actor in actors"
        :key="actor.id"
        class="overview-role"
        :data-active="actor.active"
        :data-tone="roleVisual(actor).tone"
      >
        <div class="overview-role-inner">
          <div class="overview-panel-heading">
            <div class="overview-heading-title">
              <OverviewIcon
                :glyph="roleVisual(actor).glyph"
                :tone="roleVisual(actor).tone"
                boxed
              />
              <div class="overview-heading-copy">
                <strong :title="actor.name">{{ actor.name }}</strong>
                <p :title="actor.group ?? undefined">
                  <template v-if="actor.group">{{ actor.group }}</template>
                  <template v-else-if="actor.acceptedAt"
                    >上报 {{ displayTime(actor.acceptedAt) }}</template
                  >
                  <template v-if="actor.progress">
                    <template v-if="actor.group || actor.acceptedAt">
                      ·
                    </template>
                    {{ actor.progress.completed }} / {{ actor.progress.total }}
                  </template>
                </p>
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
    </div>
    <div class="overview-reports">
      <div class="overview-panel-heading">
        <div class="overview-heading-title">
          <OverviewIcon :glyph="FileText" tone="blue" />
          <h2>最新汇报</h2>
        </div>
        <span class="overview-muted">按收件时间</span>
      </div>
      <div class="overview-timeline">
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
      </div>
    </div>
    <footer class="overview-ai-foot overview-mono">
      每 {{ refreshSeconds }} 秒刷新
    </footer>
  </aside>
</template>
