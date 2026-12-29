<script setup lang="ts">
import { computed, ref } from 'vue'
import { ChevronRight, Store } from '@lucide/vue'
import { NInput } from 'naive-ui'
import AppButton from '@/shared/ui/AppButton.vue'
import type { Board, TrackCard } from '../model/contracts'
import { displayCount, displayProgress, type DisplayPreference } from '../model/display'
import { visibleTracks } from '../model/live'

const props = defineProps<{ board: Board; preference: DisplayPreference; all: boolean }>()
defineEmits<{ open: []; card: [board: Board, card: TrackCard] }>()
const search = ref('')
const shops = computed(() => visibleTracks(props.board, props.preference))
const peak = computed(() => Math.max(1, ...shops.value.map((row) => row.metrics?.published ?? 0)))
const filtered = computed(() =>
  props.all
    ? shops.value.filter((shop) =>
        (shop.label + ' ' + shop.id).toLowerCase().includes(search.value.trim().toLowerCase()),
      )
    : shops.value,
)
</script>
<template>
  <section class="overview-panel live-shops" :class="{ 'is-full': all }">
    <div class="live-head">
      <h2 class="live-inline"><Store :size="19" />逐店经营 <small>今日回执</small></h2>
      <NInput v-if="all" v-model:value="search" placeholder="店名或店铺编号" clearable size="small" />
      <AppButton v-else size="small" tone="text" @click="$emit('open')"
        >查看全部 {{ shops.length }} 家 <ChevronRight :size="15"
      /></AppButton>
    </div>
    <div v-if="filtered.length" class="live-scroll">
      <table class="live-table">
        <thead>
          <tr>
            <th>店铺</th>
            <th>上架成功</th>
            <th>入仓成功</th>
            <th>草稿</th>
            <th>上架失败</th>
            <th>待核实</th>
            <th>当前进度</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          <tr v-for="shop in filtered" :key="shop.id" @click="$emit('card', board, shop)">
            <td>
              <button
                type="button"
                class="live-inline"
                :title="shop.label + ' · ' + shop.id"
                @click.stop="$emit('card', board, shop)"
              >
                <span class="live-avatar">{{ shop.label[0] }}</span
                ><b>{{ shop.label }}</b>
              </button>
            </td>
            <td>
              <div class="live-published">
                <i :style="{ width: ((shop.metrics?.published ?? 0) / peak) * 100 + '%' }" />{{
                  displayCount(shop.metrics?.published ?? null)
                }}
              </div>
            </td>
            <td>{{ displayCount(shop.metrics?.warehouse ?? null) }}</td>
            <td>{{ displayCount(shop.metrics?.draft ?? null) }}</td>
            <td :class="{ 'live-error': shop.metrics?.failed }">
              {{ displayCount(shop.metrics?.failed ?? null) }}
            </td>
            <td :class="{ 'live-warning': shop.metrics?.pending }">
              {{ displayCount(shop.metrics?.pending ?? null) }}
            </td>
            <td>{{ shop.progress ? displayProgress(shop.progress) : (shop.activity?.label ?? '—') }}</td>
            <td><ChevronRight :size="14" /></td>
          </tr>
        </tbody>
      </table>
    </div>
    <p v-else class="live-note">{{ search.trim() && all ? '没有匹配的店铺' : board.empty }}</p>
    <p v-if="all" class="live-note">
      仅列出今日有结果或近期有进度的店铺。优惠日报没有店铺编号，售后工单尚未接入。
    </p>
  </section>
</template>
