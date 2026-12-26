<script setup lang="ts">
import { useInfiniteQuery } from '@tanstack/vue-query'
import { NDrawer, NDrawerContent, NInput, NSelect, NSpace } from 'naive-ui'
import { computed, ref } from 'vue'

import { getErrorMessage } from '@/shared/api'
import AppButton from '@/shared/ui/AppButton.vue'
import { displayCount, displayTime } from '../model/display'
import {
  areas,
  categories,
  eventLabel,
  levels,
  options,
  readLogs,
  reasonLabel,
  sources,
  steps,
  type LogFilters,
  type ServerLog,
} from '../model/server-logs'

const show = defineModel<boolean>('show', { required: true })
const source = ref<string | null>(null)
const category = ref<string | null>(null)
const level = ref<string | null>(null)
const days = ref(1)
const searchBy = ref<'ledgerTaskId' | 'requestId' | 'taskId'>('ledgerTaskId')
const input = ref('')
const applied = ref<LogFilters>({})
const invalid = ref(false)
const refreshKey = ref(0)
const filter = computed(() => ({
  ...applied.value,
  source: source.value,
  category: category.value,
  level: level.value,
}))
const query = useInfiniteQuery({
  queryKey: computed(
    () =>
      ['overview-logs', filter.value, days.value, refreshKey.value] as const,
  ),
  queryFn: ({ queryKey: [, filters, range], pageParam, signal }) => {
    const start =
      range === 1
        ? undefined
        : new Date(Date.now() - range * 86400000).toISOString()
    return readLogs({ ...filters, start, ...pageParam }, signal)
  },
  retry: false,
  gcTime: 0,
  refetchOnWindowFocus: false,
  initialPageParam: {} as LogFilters,
  getNextPageParam: ({ nextCursor, start, end }): LogFilters | undefined =>
    nextCursor ? { cursor: nextCursor, start, end } : undefined,
})
const first = computed(() => query.data.value?.pages[0])
const rows = computed(
  () => query.data.value?.pages.flatMap((page) => page.items) ?? [],
)
const total = computed(
  () => first.value?.summary.reduce((n, r) => n + r.records, 0) ?? 0,
)
const incidents = computed(
  () =>
    first.value?.summary.reduce(
      (n, r) => (r.level === 'info' ? n : n + r.occurrences),
      0,
    ) ?? 0,
)

function clearSearch() {
  input.value = ''
  applied.value = {}
  invalid.value = false
}
function apply() {
  const value = input.value.trim()
  const id =
    searchBy.value === 'taskId' && /^[a-f0-9]{32}$/i.test(value)
      ? value.replace(/^(.{8})(.{4})(.{4})(.{4})(.{12})$/, '$1-$2-$3-$4-$5')
      : value
  invalid.value =
    !!id && !/^[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id)
  if (!invalid.value) {
    applied.value = id ? { [searchBy.value]: id } : {}
    refreshKey.value += 1
  }
}
function eventTitle(row: ServerLog) {
  if (row.step === 'manager') return eventLabel(row.eventType)
  const prefix = row.step ? steps[row.step] + ' · ' : ''
  if (row.eventType === 'execution.ack' && row.source !== 'guest-1688') {
    return prefix + (row.step === 'submit' ? '平台已受理' : '回执已接收')
  }
  return prefix + eventLabel(row.eventType)
}

function fields(row: ServerLog) {
  return [
    ['设备', row.deviceId],
    ['事件编号', row.eventId],
    ['退出码', row.exitCode != null && row.exitCode >= 0 ? String(row.exitCode) : null],
    ['终止信号', row.exitCode != null && row.exitCode < 0 ? String(-row.exitCode) : null],
    ['窗口', row.windowId],
    ['模块', row.area && areas[row.area]],
    ['操作人或授权编号', row.actorId],
    ['对象编号', row.objectId],
    ['变更件数', row.affectedCount?.toString()],
    ['原分组', row.previousGroupId],
    ['目标分组', row.groupId],
    ['店铺', row.shopId],
    ['账本任务', row.ledgerTaskId],
    ['原任务', row.taskId],
    ['游客批次', row.batchId],
    ['本次执行', row.attemptId],
    ['执行次数', row.attempt?.toString()],
    ['请求编号', row.requestId],
    ['版本', row.softwareVersion],
  ].filter(([, value]) => !!value)
}
</script>

<template>
  <NDrawer v-model:show="show" width="min(100vw, 560px)" placement="right">
    <NDrawerContent title="系统日志" closable>
      <NSpace vertical>
        <NSpace item-style="flex: 1; min-width: 120px">
          <NSelect
            v-model:value="source"
            clearable
            placeholder="全部系统"
            :options="options(sources)"
          />
          <NSelect
            v-model:value="category"
            clearable
            placeholder="全部类型"
            :options="options(categories)"
          />
          <NSelect
            v-model:value="level"
            clearable
            placeholder="全部级别"
            :options="options(levels)"
          />
        </NSpace>
        <NSpace item-style="flex: 1; min-width: 120px">
          <NSelect
            v-model:value="days"
            :options="[
              { label: '最近 24 小时', value: 1 },
              { label: '最近 7 天', value: 7 },
              { label: '最近 30 天', value: 30 },
              { label: '最近 90 天', value: 90 },
            ]"
          />
          <NSelect
            v-model:value="searchBy"
            :options="[
              { label: '账本任务编号', value: 'ledgerTaskId' },
              { label: '原任务编号', value: 'taskId' },
              { label: '请求编号', value: 'requestId' },
            ]"
            @update:value="clearSearch"
          />
        </NSpace>
        <NInput
          v-model:value="input"
          placeholder="可输入完整编号，按回车查询"
          clearable
          @keyup.enter="apply"
          @clear="clearSearch"
        />
        <small v-if="invalid" role="alert">请输入完整的 UUID 编号</small>
        <NSpace align="center" justify="space-between">
          <small v-if="first"
            >共 {{ displayCount(total) }} 条 · 警告和错误
            {{ displayCount(incidents) }} 次</small
          >
          <AppButton
            size="small"
            :loading="query.isFetching.value"
            @click="apply"
            >查询 / 刷新</AppButton
          >
        </NSpace>
        <small
          v-if="
            first?.storageBytes && first.storageBytes >= first.budgetBytes * 0.8
          "
          role="alert"
        >
          日志占用达到预算的 80%，请检查近期异常量和到期清理
        </small>
      </NSpace>
      <p v-if="query.isPending.value">正在读取日志</p>
      <p v-else-if="query.isError.value" role="alert">
        {{ getErrorMessage(query.error.value) }}
      </p>
      <p v-else-if="!rows.length">当前条件下暂无日志</p>
      <section
        v-for="{ event: row, acceptedAt } in rows"
        :key="row.source + row.eventId"
        class="overview-event-detail"
      >
        <strong
          >{{ sources[row.source] }} · {{ eventTitle(row) }}</strong
        >
        <span v-if="row.operation"> · {{ eventLabel(row.operation) }}</span>
        <small
          >{{ displayTime(row.occurredAt) }} · {{ categories[row.category] }} ·
          {{ levels[row.level] }}
          <template v-if="row.count > 1">
            · {{ displayCount(row.count) }} 次</template
          >
          <template v-if="row.reason">
            · {{ reasonLabel(row.reason) }}</template
          >
        </small>
        <small v-if="row.httpStatus"
          >{{ row.method }} {{ row.httpStatus }} ·
          {{ row.durationMs }} ms</small
        >
        <dl>
          <template v-for="[label, value] in fields(row)" :key="label">
            <dt>{{ label }}</dt>
            <dd>{{ value }}</dd>
          </template>
          <dt>收到时间</dt>
          <dd>{{ displayTime(acceptedAt) }}</dd>
        </dl>
      </section>
      <AppButton
        v-if="query.hasNextPage.value"
        :loading="query.isFetchingNextPage.value"
        @click="query.fetchNextPage()"
        >加载更多</AppButton
      >
    </NDrawerContent>
  </NDrawer>
</template>
