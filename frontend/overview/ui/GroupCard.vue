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
    :class="{ 'overview-track-card--pinned': pinned, 'overview-track-card--ledger': card.ledger }"
    :data-active="!!card.activity?.active"
    :data-tone="card.activity ? statusAccent[card.activity.tone] : 'neutral'"
  >
    <AppButton
      class="overview-track-card__body"
      tone="text"
      :title="card.sourcing ? card.label + ' · ' + card.sourcing.title : card.label"
      @click="emit('detail', card)"
    >
      <span class="overview-card-copy" :class="{ 'overview-card-copy--shop': card.metrics || card.sourcing }">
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
          <span v-else-if="card.ledger?.window" class="overview-muted">{{ card.ledger.window }}号</span>
        </span>
        <template v-if="card.ledger?.available">
          <span class="overview-card-copy__metrics">
            <span>待办 <b>{{ displayCount(card.ledger.pending) }}</b></span>
            <span>执行中 <b>{{ displayCount(card.ledger.running) }}</b></span>
          </span>
          <span class="overview-card-copy__metrics">
            <span :class="{ 'overview-ledger-attention': card.ledger.retry }">待重试 {{ displayCount(card.ledger.retry) }}</span>
            <span :class="{ 'overview-ledger-attention': card.ledger.review }">待核查 {{ displayCount(card.ledger.review) }}</span>
          </span>
        </template>
        <span v-else-if="card.ledger" class="overview-card-copy__metrics">账本暂未更新</span>
        <span v-if="card.sourcing" class="overview-card-copy__metrics overview-card-copy__today">
          {{ card.sourcing.line }}
        </span>
        <span v-if="card.metrics" class="overview-card-copy__metrics overview-card-copy__today">
          <span>{{ card.detail }}</span>
          <span v-if="card.progress">当前 <b>{{ displayProgress(card.progress) }}</b></span>
        </span>
        <span class="overview-card-copy__metrics">
          <template v-if="card.ledger?.available && card.productCount !== undefined">
            <span>商品 <b>{{ displayCount(card.productCount) }}</b></span>
            <span>今日完成 <b>{{ displayCount(card.ledger.completed) }}</b></span>
          </template>
          <template v-else-if="card.productCount !== undefined">
            当前商品 <b>{{ displayCount(card.productCount) }}</b>
          </template>
          <template v-else-if="card.metrics">
            <span v-if="card.metrics.published">上架 <b>{{ displayCount(card.metrics.published) }}</b></span>
            <span v-if="card.metrics.warehouse">入仓 <b>{{ displayCount(card.metrics.warehouse) }}</b></span>
            <template v-if="!card.metrics.published && !card.metrics.warehouse">
              <span v-if="card.metrics.draft">草稿 <b>{{ displayCount(card.metrics.draft) }}</b></span>
              <span v-if="card.metrics.pending">待确认 <b>{{ displayCount(card.metrics.pending) }}</b></span>
            </template>
            <span>失败 <b>{{ displayCount(card.metrics.failed) }}</b></span>
          </template>
          <template v-else>{{ card.detail }}</template>
        </span>
      </span>
    </AppButton>
  </div>
</template>
