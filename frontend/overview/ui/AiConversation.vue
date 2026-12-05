<script setup lang="ts">
import { useInfiniteQuery, useMutation, useQuery } from '@tanstack/vue-query'
import { NAlert, NButton, NInput } from 'naive-ui'
import { computed, nextTick, ref, watch } from 'vue'

import { ApiError } from '@/shared/api'
import AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'
import {
  aiErrorText,
  aiStates,
  getAiHistory,
  getAiMessageStatus,
  sendAiMessage,
  type AiRole,
  type AiWorkState,
} from '../model/ai-management'
import { displayClock } from '../model/display'

const props = defineProps<{ role: AiRole; available: boolean }>()
const emit = defineEmits<{ refresh: []; refreshRoles: [] }>()
const draft = ref('')
const pending = ref<{ id: string; status: AiWorkState }>()
const attempted = ref<{ text: string; id: string }>()
const historyArea = ref<InstanceType<typeof AppFadeScroll>>()
const messageWarning = ref('')
const roleKey = [props.role.id, props.role.revision] as const
const history = useInfiniteQuery({
  queryKey: ['overview-ai-history', ...roleKey],
  queryFn: ({ pageParam, signal }) =>
    getAiHistory(props.role, pageParam, signal),
  initialPageParam: undefined as number | undefined,
  getNextPageParam: (last) =>
    last.has_more ? (last.next_before ?? undefined) : undefined,
  staleTime: 0,
  refetchOnWindowFocus: false,
})
const bindingChanged = computed(
  () => history.error.value instanceof ApiError && history.error.value.status === 409,
)
const messages = computed(() => {
  const rows = new Map(
    history.data.value?.pages
      .flatMap((page) => page.messages)
      .map((message) => [message.seq, message]),
  )
  return [...rows.values()].sort((a, b) => a.seq - b.seq)
})
const messageState = useQuery({
  queryKey: computed(() => [
    'overview-ai-message',
    ...roleKey,
    pending.value?.id,
  ]),
  enabled: computed(() => !!pending.value && props.available),
  queryFn: ({ signal }) =>
    getAiMessageStatus(props.role, pending.value!.id, signal),
  refetchInterval: 3000,
})
const mutation = useMutation({
  mutationFn: (request: { text: string; id: string }) =>
    sendAiMessage(props.role, request.text, request.id),
  retry: false,
  onSuccess: (receipt) => {
    pending.value = receipt
    attempted.value = undefined
    draft.value = ''
    emit('refresh')
  },
  onError: (error) => {
    const ambiguous =
      !(error instanceof ApiError) ||
      error.status === null ||
      error.status >= 500
    messageWarning.value = aiErrorText(
      error,
      ambiguous
        ? '尚未确认送达。重试同一条消息会沿用原请求编号。'
        : '消息提交失败，请核对岗位状态。',
    )
    if (!ambiguous) attempted.value = undefined
  },
})
const status = computed(
  () =>
    pending.value &&
    (messageState.data.value?.id === pending.value.id
      ? messageState.data.value.status
      : pending.value.status),
)
const waiting = computed(() => !!pending.value || mutation.isPending.value)
function scrollToLatest() {
  const viewport = historyArea.value?.viewport
  if (viewport) viewport.scrollTop = viewport.scrollHeight
}
async function refreshHistory() {
  await history.refetch()
  await nextTick()
  scrollToLatest()
}
watch(
  () => messages.value.at(-1)?.seq,
  async () => {
    await nextTick()
    scrollToLatest()
  },
)
watch(status, (value) => {
  if (!pending.value || !value || value === 'pending' || value === 'running')
    return
  pending.value = undefined
  if (value === 'failed')
    messageWarning.value = '对话执行失败，请查看会话中是否已收到消息。'
  if (value === 'interrupted')
    messageWarning.value = '执行中断，请先在会话中核对消息。'
  void refreshHistory()
  emit('refresh')
})
function send() {
  if (waiting.value || !props.available || bindingChanged.value || !draft.value.trim())
    return
  const text = draft.value.trim()
  if (
    attempted.value &&
    attempted.value.text !== text &&
    messageWarning.value
  ) {
    messageWarning.value =
      '上一条消息的结果尚未确认。请先核对会话，或恢复上一条内容继续查询。'
    return
  }
  const request = attempted.value ?? {
    text,
    id: 'req_' + crypto.randomUUID().replaceAll('-', ''),
  }
  attempted.value = request
  messageWarning.value = ''
  mutation.mutate(request)
}
</script>

<template>
  <div class="overview-conversation">
    <div class="overview-modal__toolbar overview-conversation__toolbar">
      <NButton
        size="small"
        secondary
        :disabled="!history.hasNextPage.value"
        :loading="history.isFetchingNextPage.value"
        @click="history.fetchNextPage()"
      >
        更早记录
      </NButton>
      <NButton
        size="small"
        secondary
        :loading="history.isRefetching.value"
        @click="bindingChanged ? emit('refreshRoles') : refreshHistory()"
        >{{ bindingChanged ? '返回并刷新岗位' : '刷新对话' }}</NButton
      >
    </div>
    <NAlert
      v-if="history.isError.value"
      type="warning"
      class="overview-modal__notice"
    >
      {{ aiErrorText(history.error.value, '对话记录暂不可读') }}
    </NAlert>
    <AppFadeScroll
      ref="historyArea"
      class="overview-conversation__history"
      label="对话记录"
    >
      <ol v-if="messages.length" class="overview-conversation__list">
        <li
          v-for="message in messages"
          :key="message.seq"
          :data-author="message.role"
        >
          <div class="overview-conversation__message">
            <div class="overview-modal__row overview-conversation__byline">
              <strong>{{ message.role === 'user' ? '用户' : 'AI' }}</strong>
              <time v-if="message.time" class="overview-mono">{{
                displayClock(message.time)
              }}</time>
            </div>
            <div class="overview-conversation__text">{{ message.text }}</div>
          </div>
        </li>
      </ol>
      <p v-else-if="!history.isError.value" class="overview-modal__empty">
        {{ history.isPending.value ? '读取对话中' : '暂无对话记录' }}
      </p>
    </AppFadeScroll>
    <NAlert
      v-if="messageWarning || messageState.isError.value"
      type="warning"
      class="overview-modal__notice"
    >
      {{ messageWarning || '暂时无法确认回复，正在重新读取回执。' }}
    </NAlert>
    <form class="overview-conversation__compose" @submit.prevent="send">
      <NInput
        v-model:value="draft"
        type="textarea"
        :rows="2"
        :maxlength="12000"
        :input-props="{ 'aria-label': '给 AI 的消息' }"
        placeholder="输入消息"
        :disabled="waiting || !available || bindingChanged || !!attempted"
      />
      <NButton
        type="primary"
        size="small"
        attr-type="submit"
        :disabled="waiting || !available || bindingChanged || !draft.trim()"
        :loading="waiting"
      >
        {{ status ? aiStates[status].label : '发送' }}
      </NButton>
    </form>
  </div>
</template>
