<script setup lang="ts">
import {
  ChevronLeft,
  ChevronRight,
  Layers,
  PackageCheck,
  ScanLine,
  Search,
  Ticket,
  Upload,
  Warehouse,
  Headphones,
} from '@lucide/vue'
import { NButton } from 'naive-ui'
import { computed } from 'vue'
import AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'
import { useTrack } from '../model/use-track'
import type { Board, BoardMetric, OverviewReport } from '../model/contracts'
import { displayCount } from '../model/display'
import { trend } from '../model/live'
import type { Preferences } from '../model/preferences'

const props = defineProps<{
  boards: Board[]
  report: OverviewReport
  label: string
  preferences: Preferences
}>()
const emit = defineEmits<{ metric: [Board, BoardMetric]; ledger: []; after: [] }>()
const {
  track,
  canLeft,
  canRight,
  step,
  horizontalWheel,
  dragging,
  startDrag,
  moveDrag,
  endDrag,
  stopDraggedClick,
} = useTrack((): number => track.value?.viewport?.querySelector<HTMLElement>('.live-kpi')?.offsetWidth ?? 0)
const definitions = [
  ['listing', 'published', '上架成功', Upload, 'green'],
  ['listing', 'warehouse', '入仓成功', Warehouse, 'blue'],
  ['promotion', 'verified', '优惠已核实', Ticket, 'violet'],
  ['afterSales', 'finished', '售后结案', Headphones, 'cyan'],
  ['operations', 'candidates', '选品入池', Layers, 'blue'],
  ['operations', 'collected', '采集完成', ScanLine, 'cyan'],
  ['operations', 'sourced', '货源就绪', Search, 'green'],
  ['operations', 'transferred', '转入商品库', PackageCheck, 'violet'],
] as const
const cards = computed(() =>
  definitions.flatMap(([area, id, label, icon, color]) => {
    const board = props.boards.find((b) => b.id === area)
    const metric = board?.metrics.find((m) => m.id === id)
    if (board && props.preferences[board.id].hidden.includes(id)) return []
    const verified = area === 'promotion'
    const value = verified ? (props.report.verifiedPromotions ?? null) : (metric?.value ?? null)
    const bins = props.report.buckets?.[id]
    const path = value !== null ? trend(bins) : ''
    const note =
      area === 'afterSales'
        ? '售后工单未接入'
        : verified
          ? value === null
            ? '暂未收到核实结果'
            : '账本日报 · 已核实'
          : value === null
            ? '等待结果回传'
            : metric?.detail
    return [
      {
        id,
        label,
        value,
        note,
        icon,
        color,
        path,
        open: () => {
          if (verified) emit('ledger')
          else if (area === 'afterSales') emit('after')
          else if (board && metric) emit('metric', board, metric)
        },
      },
    ]
  }),
)
</script>

<template>
  <section class="live-belt">
    <AppFadeScroll
      ref="track"
      axis="horizontal"
      label="经营指标"
      content-class="live-kpis"
      :class="{ 'is-dragging': dragging }"
      @wheel="horizontalWheel"
      @pointerdown="startDrag"
      @pointermove="moveDrag"
      @pointerup="endDrag"
      @pointercancel="endDrag"
      @lostpointercapture="endDrag"
      @pointerleave="!dragging && endDrag()"
      @click.capture="stopDraggedClick"
      @keydown.left.self.prevent="step(-1)"
      @keydown.right.self.prevent="step(1)"
    >
      <button
        v-for="card in cards"
        :key="card.id"
        type="button"
        class="live-kpi overview-panel"
        :data-hue="card.color"
        @click="card.open"
      >
        <span class="live-inline"><component :is="card.icon" :size="18" />{{ label }}{{ card.label }}</span>
        <strong>{{ displayCount(card.value) }}</strong>
        <small>{{ card.note }}</small>
        <svg
          v-if="card.path"
          class="live-trend"
          viewBox="0 0 180 68"
          preserveAspectRatio="none"
          role="img"
          :aria-label="card.label + '累计趋势'"
        >
          <defs>
            <linearGradient :id="'fill-' + card.id" x2="0" y2="1">
              <stop stop-color="currentColor" stop-opacity=".32" />
              <stop offset="1" stop-color="currentColor" stop-opacity="0" />
            </linearGradient>
          </defs>
          <path :d="card.path + ' L180 68 L0 68Z'" :fill="'url(#fill-' + card.id + ')'" />
          <path
            :d="card.path"
            stroke="currentColor"
            stroke-width="1.8"
            fill="none"
            vector-effect="non-scaling-stroke"
          />
        </svg>
      </button>
    </AppFadeScroll>
    <NButton v-if="canLeft" class="live-prev" circle size="small" aria-label="上一组指标" @click="step(-1)"
      ><ChevronLeft :size="16"
    /></NButton>
    <NButton v-if="canRight" class="live-next" circle size="small" aria-label="下一组指标" @click="step(1)"
      ><ChevronRight :size="16"
    /></NButton>
  </section>
</template>
