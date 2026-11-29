<script setup lang="ts">
import { NTab } from 'naive-ui'
import { useRoute, useRouter } from 'vue-router'
import AppTabs from '@/shared/ui/AppTabs.vue'
import { useAuthStore } from '@/stores/auth'

const route = useRoute()
const router = useRouter()
const auth = useAuthStore()
</script>

<template>
  <AppTabs :model-value="route.path" @update:model-value="(path) => router.push(String(path))">
    <NTab v-if="auth.allowedModuleCodes.has('task')" name="/tasks">任务</NTab>
    <NTab v-if="auth.allowedModuleCodes.has('schedule')" name="/schedules">定时计划</NTab>
  </AppTabs>
</template>
