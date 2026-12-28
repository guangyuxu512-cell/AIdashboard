<script setup lang="ts">
import { computed, ref, watch } from 'vue'
import { NAlert, NButton, NDrawer, NDrawerContent, NSelect, NSwitch, NText } from 'naive-ui'
import { deviceApi, type DeviceSoftware, type ManagedClient, type SoftwarePolicy, type SoftwareSelection } from '@/entities/device'
import { useAuthStore } from '@/stores/auth'
import { acknowledged, clients, samePolicy, selection, softwareState } from '../model/software-policy'

const device = defineModel<{ id: string; name: string } | null>({ required: true })
const auth = useAuthStore()
const snapshot = ref<DeviceSoftware>()
const form = ref<SoftwarePolicy>()
const error = ref('')
const saved = ref(false)
const saving = ref(false)
const now = ref(Date.now())
const actual = computed(() => snapshot.value && acknowledged(snapshot.value, now.value))
const available = computed(() => clients.filter(({ id }) =>
  id !== 'douyin-collector' || (snapshot.value && id in snapshot.value.latest)))
const modes = [
  { label: '沿用本机设置', value: 'local' },
  { label: '安装并管理', value: 'managed' },
  { label: '取消管理，保留程序和数据', value: 'off' },
]
let ticket = 0
function selectMode(mode: SoftwarePolicy['listing']) {
  if (!form.value) return
  form.value.listing = mode
  if (mode !== 'managed') form.value.auto_update = form.value.restart = false
}

function setClient(id: ManagedClient, patch: Partial<SoftwareSelection>) {
  if (!form.value) return
  const item = { ...selection(form.value, id), ...patch }
  if (item.mode !== 'managed') item.auto_update = item.restart = false
  form.value.clients = { ...form.value.clients, [id]: item }
}

async function refresh(reset: boolean) {
  const id = device.value?.id
  if (!id || saving.value) return
  const request = ++ticket
  try {
    const data = await deviceApi.readSoftware(id)
    if (request !== ticket) return
    const clean = !form.value || !snapshot.value || samePolicy(form.value, snapshot.value.policy)
    now.value = Date.now()
    snapshot.value = data
    if (clean || reset) form.value = { ...data.policy }
    if (reset) error.value = ''
  } catch {
    if (request === ticket) error.value = '暂时无法读取软件配置，请刷新。'
  }
}

watch(device, (value, _, onCleanup) => {
  ++ticket
  form.value = snapshot.value = undefined
  error.value = ''
  saved.value = saving.value = false
  if (!value) return
  void refresh(true)
  const timer = setInterval(() => { now.value = Date.now(); void refresh(false) }, 15000)
  onCleanup(() => clearInterval(timer))
}, { immediate: true })
watch(() => [auth.activeTeamId, auth.currentUser?.userId], () => { device.value = null })

async function save() {
  if (!device.value || !form.value || saving.value) return
  const id = device.value.id
  const request = ++ticket
  saving.value = true
  error.value = ''
  saved.value = false
  const sent = { ...form.value }
  try {
    const result = await deviceApi.saveSoftware(id, sent)
    const data = await deviceApi.readSoftware(id)
    if (request !== ticket) return
    if (!samePolicy({ ...sent, revision: sent.revision + 1 }, result) || !samePolicy(result, data.policy))
      throw new Error('policy changed')
    now.value = Date.now()
    snapshot.value = data
    form.value = { ...data.policy }
    saved.value = true
  } catch {
    if (request === ticket) error.value = '保存结果未确认，刷新后再核对。'
  } finally {
    if (request === ticket) saving.value = false
  }
}
</script>

<template>
  <NDrawer :show="!!device" :width="460" :mask-closable="!saving" @update:show="v => { if (!v) device = null }">
    <NDrawerContent :title="'管理软件 · ' + device?.name" closable>
      <NAlert v-if="error" type="error">{{ error }}</NAlert>
      <template v-if="form && snapshot">
        <NText depth="3">{{ actual ? '设备已回报' : '等待设备确认，之前的状态不代表当前版本' }}</NText>
        <section>
          <strong>聚水潭上架</strong>
          <NText depth="3">运行版本 {{ actual?.listing || (actual?.listing_running === false ? '未运行' : '—') }} · 发布版本 {{ snapshot.latest['listing-tool'] || '—' }}</NText>
          <NText>{{ softwareState(actual?.listing_state) }}</NText>
          <NSelect aria-label="聚水潭上架管理方式" :value="form.listing" :options="modes" :disabled="saving" @update:value="selectMode" />
          <template v-if="form.listing === 'managed'">
            <label>空闲时自动更新 <NSwitch v-model:value="form.auto_update" :disabled="saving" /></label>
            <label>异常退出后自动重启 <NSwitch v-model:value="form.restart" :disabled="saving" /></label>
            <NText depth="3">仅安装已批准的签名版本。有任务或结果待核查时暂停更新。</NText>
          </template>
        </section>
        <template v-if="snapshot.policy.clients">
          <section v-for="{ id, name } in available" :key="id">
            <strong>{{ name }}</strong>
            <NText depth="3">运行版本 {{ actual?.clients?.[id]?.version || (actual?.clients?.[id]?.running === false ? '未运行' : '—') }} · 发布版本 {{ snapshot.latest[id] || '—' }}</NText>
            <NText>{{ id === 'douyin-collector' && !snapshot.policy.clients[id] ? '沿用本机' :
              actual && !actual.clients?.[id] ? '需先更新思余管家' : softwareState(actual?.clients?.[id]?.state, id) }}</NText>
            <NSelect :aria-label="name + '管理方式'" :value="selection(form, id).mode" :options="modes"
              :disabled="saving" @update:value="mode => setClient(id, { mode })" />
            <template v-if="selection(form, id).mode === 'managed'">
              <label>空闲时自动更新 <NSwitch :value="selection(form, id).auto_update" :disabled="saving"
                @update:value="value => setClient(id, { auto_update: value })" /></label>
              <NText v-if="id === 'douyin-collector'" depth="3">首次需在比特加载本地插件。共用插件的窗口全部空闲才更新，窗口重启沿用本机设置。</NText>
              <label v-else>异常退出后自动重启 <NSwitch :value="selection(form, id).restart" :disabled="saving"
                @update:value="value => setClient(id, { restart: value })" /></label>
            </template>
          </section>
        </template>
        <section>
          <strong>思余管家</strong>
          <NText depth="3">运行版本 {{ actual?.guard || '—' }} · 发布版本 {{ snapshot.latest['siyu-watchdog'] || '—' }}</NText>
          <NText>{{ softwareState(actual?.guard_state) }}</NText>
          <label>自动更新 <NSwitch v-model:value="form.guard_update" :disabled="saving" /></label>
        </section>
        <NText v-if="saved && !error && samePolicy(form, snapshot.policy)" type="success">设置已保存{{ actual ? '' : '，等待设备确认' }}</NText>
      </template>
      <template #footer>
        <NButton :disabled="saving" @click="refresh(true)">刷新</NButton>
        <NButton type="primary" :loading="saving" :disabled="!form || !snapshot || samePolicy(form, snapshot.policy)" @click="save">保存</NButton>
      </template>
    </NDrawerContent>
  </NDrawer>
</template>

<style scoped>
section { display: grid; gap: 10px; padding: 20px 0; border-bottom: 1px solid currentColor; border-color: rgba(128,128,128,.23); }
label { display: flex; align-items: center; justify-content: space-between; }
strong { font-size: 16px; }
.n-button + .n-button { margin-left: 10px; }
</style>
