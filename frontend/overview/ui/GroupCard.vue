<script setup lang="ts">
import { Pin } from '@lucide/vue'
import { NIcon, NTag } from 'naive-ui'

import AppButton from '@/shared/ui/AppButton.vue'
import { statusAccent } from '../design/theme'
import type { TrackCard } from '../model/contracts'
import { displayCount, displayProgress } from '../model/display'

defineProps<{ card: TrackCard; pinned?: boolean }>()
const emit = defineEmits<{ detail: [card: TrackCard] }>()
</script>

<template>
  <div
    class="overview-track-card"
    :class="{ 'overview-track-card--pinned': pinned }"
    :data-active="!!card.activity?.active"
    :data-tone="card.activity ? statusAccent[card.activity.tone] : 'neutral'"
  >
    <AppButton
      class="overview-track-card__body"
      tone="text"
      :title="card.label"
      @click="emit('detail', card)"
    >
      <span class="overview-card-copy">
        <span class="overview-card-copy__heading">
          <NIcon
            v-if="pinned"
            :component="Pin"
            class="overview-pin-icon"
            aria-label="已置顶"
          />
          <strong>{{ card.label }}</strong>
          <NTag
            v-if="card.activity"
            class="overview-status overview-group-status"
            :data-tone="statusAccent[card.activity.tone]"
            size="small"
            :bordered="true"
          >
            {{ card.activity.label }}
          </NTag>
        </span>
        <span class="overview-card-copy__metrics">
          <template v-if="card.productCount !== undefined">
            当前商品 <b>{{ displayCount(card.productCount) }}</b>
          </template>
          <template v-else-if="card.metrics">
            <span v-if="!card.metrics.published && card.metrics.warehouse">
              已入仓 <b>{{ displayCount(card.metrics.warehouse) }}</b>
            </span>
            <span v-else>已上架 <b>{{ displayCount(card.metrics.published) }}</b></span>
            <span v-if="card.progress">
              进度 <b>{{ displayProgress(card.progress) }}</b>
            </span>
            <span v-else-if="card.lastBatch">
              最近 <b>{{ displayProgress(card.lastBatch) }}</b>
            </span>
            <span v-else>
              待确认 <b>{{ displayCount(card.metrics.pending) }}</b>
            </span>
          </template>
          <template v-else>{{ card.detail }}</template>
        </span>
      </span>
    </AppButton>
  </div>
</template>
