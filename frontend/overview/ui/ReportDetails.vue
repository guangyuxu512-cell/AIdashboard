<script setup lang="ts">
import { useInfiniteQuery } from '@tanstack/vue-query'
import { NDrawer, NDrawerContent } from 'naive-ui'
import { computed } from 'vue'

import AppButton from '@/shared/ui/AppButton.vue'
import { getErrorMessage } from '@/shared/api'
import { readEventDetails, type DetailFilter } from '../model/api'
import type { ReportingEvent } from '../model/contracts'
import { displayTime, reportTitle } from '../model/display'

const show = defineModel<boolean>('show', { required: true })
const props = defineProps<{
  title: string
  note?: string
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
