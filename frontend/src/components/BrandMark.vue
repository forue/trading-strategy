<template>
  <svg class="rs-mark" :width="size" :height="size" viewBox="0 0 64 64" role="img" aria-label="轮动策略">
    <defs>
      <linearGradient :id="gradientId" x1="0" y1="0" x2="1" y2="1">
        <stop offset="0" stop-color="var(--accent-primary-soft)" />
        <stop offset="1" stop-color="var(--accent-primary)" />
      </linearGradient>
    </defs>
    <rect x="2" y="2" width="60" height="60" rx="19" :fill="`url(#${gradientId})`" />
    <g fill="none" stroke="#fff" stroke-width="4.5" stroke-linecap="round" stroke-linejoin="round">
      <path d="M19 43V23h8a5.5 5.5 0 0 1 0 11h-8" />
      <path d="m29 34 7 9" />
      <path d="M45 22.5c-4.5-2.2-10 0.2-10 4.5s5.5 5.5 9 6.5 4.5 3.5 3 6.5-6.8 4.5-11 2" />
    </g>
  </svg>
</template>

<script setup lang="ts">
withDefaults(defineProps<{ size?: number | string }>(), { size: 32 })

const gradientId = `rs-mark-${Math.random().toString(36).slice(2, 9)}`
</script>

<style scoped>
.rs-mark {
  display: block;
  flex-shrink: 0;
}
</style>
