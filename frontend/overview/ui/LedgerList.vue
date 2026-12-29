<script setup lang="ts">
import { useInfiniteQuery } from '@tanstack/vue-query'
import { NInput, NTag } from 'naive-ui'
import { computed, ref } from 'vue'
import AppButton from '@/shared/ui/AppButton.vue'
import { readLedger } from '../model/api'
import { displayClock, overviewBusinessDay, isLedgerTaskId } from '../model/display'

const props = defineProps<{ task?: string; promotions?: boolean; logsEnabled?: boolean }>()
defineEmits<{ logs: [id: string] }>()
const stateNames = {
  pending: '未开始',
  running: '执行中',
  retry: '重试中',
  review: '待核实',
  completed: '已结案',
  failed: '失败',
}
const value = ref(props.task ?? '')
const query = ref(value.value)
const invalid = ref(false)
function search(id: string) {
  invalid.value = !!id && !isLedgerTaskId(id)
  if (!invalid.value) value.value = query.value = id
}
const ledger = useInfiniteQuery({
  queryKey: computed(
    () => ['overview-ledger', query.value, props.promotions ? 'promotion' : undefined] as const,
  ),
  initialPageParam: undefined as string | undefined,
  queryFn: ({ queryKey, pageParam, signal }) =>
    readLedger(queryKey[1] || undefined, pageParam, signal, queryKey[2]),
  getNextPageParam: (page) => page.ledger?.nextCursor ?? undefined,
  refetchOnWindowFocus: false,
})
const pages = computed(() => ledger.data.value?.pages ?? [])
const rows = computed(() => {
  const entries = new Map<string, NonNullable<(typeof pages.value)[number]['ledger']>['items'][number]>()
  for (const page of pages.value)
    for (const row of page.ledger?.items ?? [])
      if (!entries.has(row.ledgerTaskId)) entries.set(row.ledgerTaskId, row)
  return [...entries.values()]
})
const partial = computed(
  () => ledger.isError.value || pages.value.some((page) => page.coverage === 'partial' || !page.ledger),
)
const stamp = (v: number) => overviewBusinessDay(v * 1000) + ' ' + displayClock(v * 1000)
</script>
<template>
  <section class="overview-panel live-box">
    <div class="live-head">
      <h2>{{ promotions ? '优惠任务 · 全部状态' : '任务账本' }}</h2>
      <form class="live-inline" @submit.prevent="search(value.trim())">
        <NInput
          v-model:value="value"
          placeholder="账本任务编号"
          clearable
          size="small"
          :status="invalid ? 'error' : undefined"
          @clear="search('')"
        />
        <AppButton size="small" attr-type="submit">查询</AppButton>
        <AppButton size="small" :loading="ledger.isFetching.value" @click="ledger.refetch()">刷新</AppButton>
      </form>
    </div>
    <p v-if="invalid" class="live-note">请输入完整的账本任务编号。</p>
    <p v-if="partial" class="live-note">部分账本未能读取，请检查巡检读取权限或稍后刷新。</p>
    <p v-else-if="!rows.length" class="live-note">
      {{ ledger.isFetching.value ? '正在读取账本' : '没有匹配的任务' }}
    </p>
    <div v-if="rows.length" class="live-scroll">
      <table class="live-table">
        <thead>
          <tr>
            <th>任务类型 / 编号</th>
            <th>对象 / 店铺</th>
            <th>状态</th>
            <th>步骤</th>
            <th>结果 / 原因</th>
            <th>最后更新</th>
            <th v-if="logsEnabled">追溯</th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="row in rows" :key="row.ledgerTaskId">
            <td>
              <strong>{{ row.kind }}</strong
              ><br /><AppButton size="small" tone="text" @click="search(row.ledgerTaskId)">{{
                row.ledgerTaskId
              }}</AppButton>
            </td>
            <td>
              {{ row.objectId }}<br /><small>{{ row.shopId || row.objectType }}</small>
            </td>
            <td>
              <NTag
                size="small"
                :type="row.state === 'failed' ? 'error' : row.state === 'review' ? 'warning' : 'default'"
                >{{ stateNames[row.state] }}</NTag
              >
            </td>
            <td>{{ row.step }}</td>
            <td>{{ row.outcome || '—' }} {{ row.reason }}</td>
            <td>{{ stamp(row.closedAt ?? row.lastProgressAt ?? row.createdAt) }}</td>
            <td v-if="logsEnabled">
              <AppButton size="small" tone="link" @click="$emit('logs', row.ledgerTaskId)">查日志</AppButton>
            </td>
          </tr>
        </tbody>
      </table>
    </div>
    <template v-if="query">
      <p v-for="(event, i) in rows[0]?.history" :key="i" class="live-note">
        {{ event.at ? stamp(event.at) : '—' }} · {{ event.step }} · {{ event.state }} {{ event.reason }}
      </p>
      <AppButton tone="link" size="small" @click="search('')">返回任务列表</AppButton>
    </template>
    <AppButton
      v-if="ledger.hasNextPage.value"
      size="small"
      :loading="ledger.isFetching.value"
      @click="ledger.fetchNextPage()"
      >下一页</AppButton
    >
  </section>
</template>
