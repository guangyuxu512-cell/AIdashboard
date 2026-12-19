<script setup lang="ts">
import { useInfiniteQuery } from '@tanstack/vue-query'
import { NDrawer, NDrawerContent } from 'naive-ui'
import { computed } from 'vue'

import AppButton from '@/shared/ui/AppButton.vue'
import { getErrorMessage } from '@/shared/api'
import type { TaskLedgerDto } from '@/entities/device/api/contracts'
import { readEventDetails, type DetailFilter } from '../model/api'
import type { ReportingEvent } from '../model/contracts'
import { displayCount, displayTime, reportTitle } from '../model/display'
import { ledgerBreakdown } from '../model/sourcing-progress'

const show = defineModel<boolean>('show', { required: true })
const props = defineProps<{
  title: string
  note?: string
  ledgerGroupId?: string
  ledger?: TaskLedgerDto
  event?: ReportingEvent
  filter?: DetailFilter
  link?: { label: string; href: string }
}>()
const query = useInfiniteQuery({
  enabled: computed(() => show.value && !!props.filter),
  queryKey: computed(() => ['overview-event-details', props.filter] as const),
  initialPageParam: undefined as string | undefined,
  queryFn: ({ signal, pageParam }) =>
    readEventDetails({ ...props.filter!, cursor: pageParam }, signal),
  getNextPageParam: (page) => page.nextCursor ?? undefined,
})
const rows = computed(() =>
  props.event
    ? [props.event]
    : (query.data.value?.pages.flatMap((page) => page.items) ?? []),
)
const traceFields = (row: ReportingEvent) =>
  [
    ['商品 ID', row.productId],
    ['商品库 ID', row.productLibraryId],
    ['店铺', row.shopId],
    ['平台店铺 ID', row.platformShopId],
    ['平台商品 ID', row.platformProductId],
    ['原因', row.reasonCode],
  ].filter(([, value]) => value)
</script>

<template>
  <NDrawer v-model:show="show" width="min(100vw, 480px)" placement="right">
    <NDrawerContent :title="title" closable>
      <p v-if="note">{{ note }}</p>
      <section v-if="ledgerGroupId" class="overview-event-detail">
        <strong>{{ ledger?.window ? ledger.window + ' 号 · ' : '' }}找货源任务账本</strong>
        <template v-if="ledger?.available">
          <small>{{ ledger.lastProgressAt
            ? '最近进展 ' + displayTime(new Date(ledger.lastProgressAt * 1000).toISOString())
            : '接入后暂无新进展' }}</small>
          <dl>
            <dt>今日入组</dt><dd>{{ displayCount(ledger.enteredToday) }}</dd>
            <dt>今日完成</dt><dd>{{ displayCount(ledger.completed) }}（含淘汰 {{ displayCount(ledger.rejected) }}）</dd>
            <dt>当前状态</dt><dd>待办 {{ displayCount(ledger.pending) }} · 执行中 {{ displayCount(ledger.running) }}</dd>
            <dt>需要关注</dt><dd>待重试 {{ displayCount(ledger.retry) }} · 待核查 {{ displayCount(ledger.review) }}</dd>
            <dt v-if="ledger.retried">发生过重试</dt><dd v-if="ledger.retried">{{ displayCount(ledger.retried) }}</dd>
            <dt>所在步骤</dt><dd>{{ ledgerBreakdown(ledger.steps) || '暂无未完成任务' }}</dd>
            <template v-if="Object.keys(ledger.reasons).length">
              <dt>原因</dt><dd>{{ ledgerBreakdown(ledger.reasons) }}</dd>
            </template>
          </dl>
          <small>按北京时间统计，每次入组记一笔。接入前的商品不计入今日入组。下方是原始业务记录。</small>
        </template>
        <small v-else>暂时无法确认任务进展</small>
      </section>
      <p v-if="link">
        <a :href="link.href" target="_blank" rel="noopener noreferrer">{{
          link.label
        }}</a>
      </p>
      <p v-if="filter && query.isPending.value">读取记录中</p>
      <p v-else-if="filter && query.isError.value" role="alert">
        {{ getErrorMessage(query.error.value) }}
      </p>
      <p v-else-if="filter && !rows.length">所选时段暂无对应记录</p>
      <section
        v-for="row in rows"
        :key="row.source + ':' + row.id"
        class="overview-event-detail"
      >
        <strong>{{ reportTitle(row) }}</strong
        ><small>{{ displayTime(row.acceptedAt) }}</small>
        <dl>
          <template v-for="[label, value] in traceFields(row)" :key="label"
            ><dt>{{ label }}</dt>
            <dd>{{ value }}</dd></template
          >
        </dl>
      </section>
      <AppButton
        v-if="filter && query.hasNextPage.value"
        :loading="query.isFetchingNextPage.value"
        @click="query.fetchNextPage()"
        >加载更多</AppButton
      >
    </NDrawerContent>
  </NDrawer>
</template>
