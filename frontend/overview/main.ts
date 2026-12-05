import { QueryClient, VueQueryPlugin } from '@tanstack/vue-query'
import { createPinia } from 'pinia'
import { createApp } from 'vue'
import { createRouter, createWebHashHistory } from 'vue-router'

import { configureHumanRequestContext } from '@/shared/api'
import { configureAuthEffects, useAuthStore } from '@/stores/auth'
import '@/shared/styles/theme.css'

import OverviewApp from './OverviewApp.vue'
import './design/layout.css'
import './design/modals.css'

const app = createApp(OverviewApp)
const pinia = createPinia()
const client = new QueryClient({
  defaultOptions: {
    queries: {
      refetchIntervalInBackground: true,
      // Delayed retries and offline suspension wait for visibility. Let the next poll try again.
      networkMode: 'always',
      retry: false,
      refetchOnReconnect: true,
    },
  },
})
app.use(pinia)
const auth = useAuthStore(pinia)
const base = window.location.pathname.startsWith('/overview/')
  ? '/overview/'
  : '/'
const router = createRouter({
  history: createWebHashHistory(base),
  routes: [
    {
      path: '/',
      name: 'overview',
      component: () => import('./OverviewPage.vue'),
    },
    {
      path: '/login',
      name: 'login',
      component: () => import('@/pages/auth/LoginPage.vue'),
    },
    { path: '/:pathMatch(.*)*', redirect: '/' },
  ],
})

configureAuthEffects({ onAuthCleared: () => client.clear() })
configureHumanRequestContext({
  getActiveTeamId: () => auth.activeTeamId,
  onSessionInvalid: () => {
    auth.expireSession()
    if (router.currentRoute.value.name !== 'login') {
      void router.replace({ name: 'login', query: { redirect: '/' } })
    }
  },
})
router.beforeEach(async (to) => {
  await auth.initialize()
  const ready = auth.isAuthenticated && !auth.requiresTeamSelection
  if (to.name === 'login') return ready ? { name: 'overview' } : true
  return ready ? true : { name: 'login', query: { redirect: '/' } }
})
app.use(router)
app.use(VueQueryPlugin, { queryClient: client })
app.mount('#app')
