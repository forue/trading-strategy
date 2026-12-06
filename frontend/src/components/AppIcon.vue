<template>
  <svg
    class="app-icon"
    :width="size"
    :height="size"
    viewBox="0 0 24 24"
    fill="none"
    :stroke="color"
    stroke-width="1.7"
    stroke-linecap="round"
    stroke-linejoin="round"
    aria-hidden="true"
    focusable="false"
  >
    <!-- 主题：太阳 -->
    <template v-if="name === 'sun'">
      <circle cx="12" cy="12" r="4.2" />
      <path d="M12 2.2v2.2M12 19.6v2.2M4.6 4.6l1.6 1.6M17.8 17.8l1.6 1.6M2.2 12h2.2M19.6 12h2.2M4.6 19.4l1.6-1.6M17.8 6.2l1.6-1.6" />
    </template>
    <!-- 主题：月亮 + 星点 -->
    <template v-else-if="name === 'moon'">
      <path d="M20.2 14.6A8.2 8.2 0 0 1 9.4 3.8a8.4 8.4 0 1 0 10.8 10.8Z" />
      <path d="M17.5 3v2.4M16.3 4.2h2.4" />
    </template>
    <!-- 交易信号：铃铛 -->
    <template v-else-if="name === 'bell'">
      <path d="M18.2 9a6.2 6.2 0 0 0-12.4 0c0 5.6-1.8 7.2-1.8 7.2h16s-1.8-1.6-1.8-7.2Z" />
      <path d="M10 19.2a2.2 2.2 0 0 0 4.4 0" />
      <path d="M12 3.2v1.4" />
    </template>
    <!-- AI 助手：对话气泡 -->
    <template v-else-if="name === 'chat'">
      <path d="M20.5 11.6c0 4.1-3.8 7.4-8.5 7.4-1.1 0-2.1-.2-3.1-.5L4 20.2l1.5-3.7a7 7 0 0 1-2-4.9c0-4.1 3.8-7.4 8.5-7.4s8.5 3.3 8.5 7.4Z" />
      <circle cx="8.8" cy="11.6" r="1" fill="currentColor" stroke="none" />
      <circle cx="12" cy="11.6" r="1" fill="currentColor" stroke="none" />
      <circle cx="15.2" cy="11.6" r="1" fill="currentColor" stroke="none" />
    </template>
    <!-- 用户 -->
    <template v-else-if="name === 'user'">
      <circle cx="12" cy="8" r="3.6" />
      <path d="M5.2 20a6.8 6.8 0 0 1 13.6 0" />
    </template>
    <!-- 下拉箭头 -->
    <template v-else-if="name === 'chevron-down'">
      <path d="m7 10 5 5 5-5" />
    </template>
    <!-- 侧栏收起 -->
    <template v-else-if="name === 'panel-left'">
      <rect x="3" y="4.5" width="18" height="15" rx="3.5" />
      <path d="M9.5 4.5v15" />
      <path d="m15 9-2.5 3L15 15" />
    </template>
    <!-- 侧栏展开 -->
    <template v-else-if="name === 'panel-right'">
      <rect x="3" y="4.5" width="18" height="15" rx="3.5" />
      <path d="M14.5 4.5v15" />
      <path d="m9 9 2.5 3L9 15" />
    </template>
    <!-- 底部标签：工作台 -->
    <template v-else-if="name === 'grid'">
      <rect x="3.5" y="3.5" width="7" height="7" rx="2.2" />
      <rect x="13.5" y="3.5" width="7" height="7" rx="2.2" />
      <rect x="3.5" y="13.5" width="7" height="7" rx="2.2" />
      <rect x="13.5" y="13.5" width="7" height="7" rx="2.2" />
    </template>
    <!-- 底部标签：策略（滑块） -->
    <template v-else-if="name === 'sliders'">
      <path d="M4 7.5h16M4 16.5h16" />
      <circle cx="9" cy="7.5" r="2.6" fill="var(--bg-surface)" />
      <circle cx="15.5" cy="16.5" r="2.6" fill="var(--bg-surface)" />
    </template>
    <!-- 底部标签：分析（柱状） -->
    <template v-else-if="name === 'chart'">
      <path d="M4 20.5h16" />
      <rect x="5.5" y="12" width="3.4" height="6.5" rx="1.7" />
      <rect x="10.3" y="8" width="3.4" height="10.5" rx="1.7" />
      <rect x="15.1" y="4.5" width="3.4" height="14" rx="1.7" />
    </template>
    <!-- 底部标签：资金（钱包） -->
    <template v-else-if="name === 'wallet'">
      <path d="M4 8a2.8 2.8 0 0 1 2.8-2.8h10.4A2.8 2.8 0 0 1 20 8v9a2.8 2.8 0 0 1-2.8 2.8H6.8A2.8 2.8 0 0 1 4 17Z" />
      <path d="M4 10h16" />
      <circle cx="16" cy="14.5" r="1.1" fill="currentColor" stroke="none" />
    </template>
  </svg>
</template>

<script setup lang="ts">
withDefaults(defineProps<{
  name: 'sun' | 'moon' | 'bell' | 'chat' | 'user' | 'chevron-down' | 'panel-left' | 'panel-right' | 'grid' | 'sliders' | 'chart' | 'wallet'
  size?: number | string
  color?: string
}>(), {
  size: 20,
  color: 'currentColor',
})
</script>

<style scoped>
.app-icon {
  display: block;
  flex-shrink: 0;
}
</style>
