<script setup lang="ts">
import { Bot } from '@lucide/vue'
import { useClipboard } from '@vueuse/core'
import { NAlert, NButton, NButtonGroup, NInput, NTooltip, useMessage } from 'naive-ui'
import { computed, ref, watch } from 'vue'

import StatusTag from '@/shared/components/StatusTag.vue'
import AppFadeScroll from '@/shared/ui/AppFadeScroll.vue'

import { roleVisual } from '../design/role-visual'
import {
  aiStates,
  roleName,
  type AiDirectory,
  type AiRole,
} from '../model/ai-management'
import AiConversation from './AiConversation.vue'
import OverviewIcon from './OverviewIcon.vue'
import OverviewModal from './OverviewModal.vue'

const show = defineModel<boolean>('show', { required: true })
const props = defineProps<{
  directory?: AiDirectory
  scale: number
  failed: boolean
  fetching: boolean
  selectedId?: string
}>()
const emit = defineEmits<{ refresh: [] }>()
const tabs = [
  { id: 'dispatch', label: 'AI 调度' },
  { id: 'accounts', label: 'AI 账号' },
  { id: 'windows', label: '比特窗口' },
  { id: 'connection', label: '连接设置' },
] as const
const tab = ref<(typeof tabs)[number]['id']>('dispatch')
const filters = [
  { id: 'all', label: '全部' },
  { id: 'enabled', label: '已启用' },
  { id: 'disabled', label: '未启用' },
] as const
const filter = ref<(typeof filters)[number]['id']>('all')
const keyword = ref('')
const selected = ref<AiRole>()
const roles = computed(() => props.directory?.roles ?? [])
const ready = computed(() => !!props.directory?.connected && !props.failed)
const connected = computed(() =>
  props.failed
    ? '服务暂不可读'
    : props.directory?.connected
      ? '后端已连接'
      : '待接入',
)
const enabled = computed(() => roles.value.filter((role) => role.enabled))
const filterSize = {
  all: () => roles.value.length,
  enabled: () => enabled.value.length,
  disabled: () => roles.value.length - enabled.value.length,
}
const visible = computed(() => {
  const text = keyword.value.trim().toLocaleLowerCase()
  return roles.value.filter((role) => {
    return (
      (tab.value !== 'dispatch' ||
        filter.value === 'all' ||
        role.enabled === (filter.value === 'enabled')) &&
      (!text ||
        [
          roleName(role),
          role.accountName,
          role.remark,
          role.systems,
          role.description,
          String(role.window),
        ].some((value) => value.toLocaleLowerCase().includes(text)))
    )
  })
})
const changed = computed(
  () =>
    !!selected.value &&
    ready.value &&
    !roles.value.some(
      (role) =>
        role.id === selected.value?.id &&
        role.revision === selected.value?.revision &&
        role.enabled,
    ),
)
const { copy, isSupported } = useClipboard()
const notifications = useMessage()
async function copyId(role: AiRole) {
  try {
    await copy(role.id)
    notifications.success('已复制上报编号')
  } catch {
    notifications.warning('复制失败，可选中编号复制')
  }
}
watch([show, () => props.selectedId], ([open, id]) => {
  if (!open) {
    selected.value = undefined
    return
  }
  tab.value = 'dispatch'
  selected.value = ready.value
    ? enabled.value.find((role) => role.id === id)
    : undefined
})
function refreshRoles() {
  selected.value = undefined
  emit('refresh')
}
function choose(next: typeof tab.value) {
  selected.value = undefined
  tab.value = next
}
</script>

<template>
  <OverviewModal
    v-model:show="show"
    title="AI 管理"
    :glyph="Bot"
    tone="blue"
    :scale="scale"
    fixed-height
  >
    <template #description>
      <span class="overview-modal__inline">
        <StatusTag
          :label="connected"
          :tone="ready ? 'success' : 'warning'"
          appearance="dot"
        />
        {{ connected }}
      </span>
    </template>
    <template #actions>
      <StatusTag
        :label="'已启用 ' + enabled.length + ' / ' + roles.length"
        tone="success"
      />
      <NButtonGroup size="small" aria-label="AI 管理分类">
        <NButton
          v-for="item in tabs"
          :key="item.id"
          :type="tab === item.id ? 'primary' : 'default'"
          :secondary="tab !== item.id"
          :aria-pressed="tab === item.id"
          @click="choose(item.id)"
          >{{ item.label }}</NButton
        >
      </NButtonGroup>
    </template>

    <template v-if="selected">
      <div class="overview-modal__toolbar">
        <div class="overview-modal__inline">
          <NButton size="small" secondary @click="selected = undefined"
            >返回岗位</NButton
          >
          <strong>{{ roleName(selected) }}</strong>
        </div>
      </div>
      <NAlert v-if="changed" type="warning"
        >岗位绑定已变更，请返回列表重新选择</NAlert
      >
      <AiConversation
        v-else
        :key="selected.id + ':' + selected.revision"
        :role="selected"
        :available="ready"
        @refresh="emit('refresh')"
        @refresh-roles="refreshRoles"
      />
    </template>

    <template v-else-if="tab === 'connection'">
      <div class="overview-modal__toolbar">
        <StatusTag :label="connected" :tone="ready ? 'success' : 'warning'" />
        <NButton
          size="small"
          secondary
          :loading="fetching"
          @click="emit('refresh')"
          >刷新</NButton
        >
      </div>
      <p class="overview-modal__empty">比特同步和连接设置在桌面端管理</p>
    </template>

    <template v-else>
      <div class="overview-modal__toolbar">
        <div class="overview-modal__inline">
          <NInput
            v-model:value="keyword"
            size="small"
            class="overview-modal__search"
            placeholder="搜索账号、岗位名称或职责"
            :input-props="{ 'aria-label': '搜索 AI 岗位' }"
            clearable
          />
          <NButtonGroup
            v-if="tab === 'dispatch'"
            size="small"
            aria-label="岗位筛选"
          >
            <NButton
              v-for="item in filters"
              :key="item.id"
              :type="filter === item.id ? 'primary' : 'default'"
              :secondary="filter !== item.id"
              :aria-pressed="filter === item.id"
              @click="filter = item.id"
            >
              {{ item.label }} ({{ filterSize[item.id]() }})
            </NButton>
          </NButtonGroup>
        </div>
        <NButton
          size="small"
          secondary
          :loading="fetching"
          @click="emit('refresh')"
          >刷新</NButton
        >
      </div>
      <NAlert v-if="failed" type="warning" class="overview-modal__notice"
        >AI 服务暂不可读{{ roles.length ? '，显示上次读取的岗位' : '' }}</NAlert
      >
      <AppFadeScroll
        :key="tab"
        class="overview-modal__viewport"
        content-class="overview-modal__stack"
        label="AI 账号列表"
      >
        <article
          v-for="role in visible"
          :key="role.id"
          class="overview-modal__tile overview-roster"
          :data-tab="tab"
        >
          <div class="overview-modal__inline">
            <OverviewIcon v-bind="roleVisual({ name: roleName(role) })" boxed />
            <div class="overview-roster__copy">
              <NTooltip :disabled="tab === 'windows'" trigger="hover">
                <template #trigger>
                  <strong
                    :title="tab === 'windows' ? roleName(role) : undefined"
                    :class="{ 'overview-roster__window-hint': tab !== 'windows' }"
                  >{{ roleName(role) }}</strong>
                </template>
                {{ roleName(role) }} · 比特窗口 #{{ role.window }}
              </NTooltip>
              <p
                v-if="role.accountName && role.accountName !== roleName(role)"
                class="overview-muted"
                :title="role.accountName"
              >
                {{ role.accountName }}
              </p>
            </div>
          </div>
          <div v-if="tab === 'dispatch'" class="overview-roster__copy">
            <span class="overview-muted">归属系统</span>
            <span :title="role.systems">{{ role.systems || '—' }}</span>
          </div>
          <div v-if="tab === 'dispatch'" class="overview-roster__copy">
            <span class="overview-muted">职责</span>
            <span :title="role.description">{{ role.description || '—' }}</span>
          </div>
          <div v-else-if="tab === 'accounts'" class="overview-roster__copy">
            <span class="overview-muted">上报编号</span>
            <span class="overview-mono overview-roster__id" :title="role.id">{{
              role.id
            }}</span>
          </div>
          <div v-else class="overview-roster__copy">
            <span class="overview-muted">窗口</span>
            <span class="overview-mono">#{{ role.window }}</span>
          </div>
          <div class="overview-modal__inline overview-roster__end">
            <StatusTag
              v-if="ready && role.enabled && role.work"
              v-bind="aiStates[role.work.state]"
            />
            <StatusTag
              v-else
              :label="role.enabled ? '已启用' : '未启用'"
              :tone="role.enabled ? 'success' : 'neutral'"
            />
            <NButton
              v-if="tab === 'accounts' && isSupported"
              size="tiny"
              secondary
              @click="copyId(role)"
              >复制</NButton
            >
            <NButton
              v-if="tab === 'dispatch'"
              size="tiny"
              secondary
              :disabled="!ready || !role.enabled"
              @click="selected = role"
              >对话</NButton
            >
          </div>
        </article>
        <p v-if="!visible.length" class="overview-modal__empty">
          {{ fetching ? '读取岗位中' : '暂无符合条件的岗位' }}
        </p>
      </AppFadeScroll>
    </template>
  </OverviewModal>
</template>
