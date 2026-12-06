<template>
  <div class="app-container">
    <!-- 侧栏：默认展开显示当前账号可访问的全部页面，可折叠为 60px 图标轨 -->
    <aside class="sidebar" :class="{ collapsed: sidebarCollapsed }" aria-label="主导航">
      <div class="side-logo">
        <BrandMark class="logo-mark" :size="28" title="点击展开 / 收起导航" @click="sidebarCollapsed = !sidebarCollapsed" />
        <span class="logo-text">轮动策略</span>
        <button
          class="collapse-btn"
          :title="sidebarCollapsed ? '展开导航' : '收起导航'"
          :aria-label="sidebarCollapsed ? '展开导航' : '收起导航'"
          @click="sidebarCollapsed = !sidebarCollapsed"
        >
          <AppIcon :name="sidebarCollapsed ? 'panel-right' : 'panel-left'" :size="18" />
        </button>
      </div>

      <nav class="side-nav">
        <template v-for="group in navGroups" :key="group.label">
          <div class="side-group-label">{{ group.label }}</div>
          <router-link
            v-for="item in group.items"
            :key="item.path"
            :to="item.path"
            class="side-item"
            :class="{ 'is-active': currentRoute === item.path }"
            :title="item.label"
          >
            <el-icon><component :is="item.icon" /></el-icon>
            <span>{{ item.label }}</span>
          </router-link>
        </template>
      </nav>

    </aside>

    <div class="main-content">
      <main ref="pageContentRef" class="page-content">
        <!-- 顶部快捷区放在滚动容器内：移动端随滚动自然收起，桌面 sticky 常驻 -->
        <div ref="topBarRef" class="mobile-top-bar">
          <header class="page-context">
            <div class="context-left">
              <h1>{{ currentPageTitle }}</h1>
              <p class="context-sub">全局策略视图 · 所有页面按所选策略刷新</p>
            </div>
            <div class="context-actions">
              <!-- 不用 el-tooltip 包裹 select：浮层会遮挡下拉列表。副标题已说明用途，
                   这里用原生 title 提供悬停提示，不产生额外浮层 -->
              <div class="context-tools">
                <el-select
                  v-model="strategyStore.currentStrategy"
                  size="small"
                  class="context-strategy-select"
                  title="全局策略：切换后各页面按所选策略刷新"
                >
                  <el-option v-for="o in STRATEGY_OPTIONS" :key="o.value" :label="o.label" :value="o.value" />
                </el-select>

                <button
                  class="context-icon"
                  :title="theme.mode === 'light' ? '切换深色模式' : '切换浅色模式'"
                  :aria-label="theme.mode === 'light' ? '切换深色模式' : '切换浅色模式'"
                  @click="theme.toggle()"
                >
                  <AppIcon :name="theme.mode === 'dark' ? 'sun' : 'moon'" :size="20" />
                </button>

                <div class="context-icon-wrap">
                  <button class="context-icon" title="交易信号" aria-label="交易信号" @click="viewSignals">
                    <AppIcon name="bell" :size="20" />
                  </button>
                  <span v-if="signalStore.currentSignals.length > 0" class="context-dot" aria-hidden="true" />
                </div>

                <button class="context-icon" title="AI 投研助手" aria-label="AI 投研助手" @click="toggleAiSidebar">
                  <AppIcon name="chat" :size="20" />
                </button>
              </div>

              <el-dropdown class="context-user" @command="handleCommand" trigger="click">
                <button class="user-btn" title="用户菜单" aria-label="用户菜单">
                  <AppIcon name="user" :size="18" />
                  <span class="user-name">{{ userStore.userInfo?.username || '用户' }}</span>
                </button>
                <template #dropdown>
                  <el-dropdown-menu>
                    <el-dropdown-item v-for="item in accountMenuItems" :key="item.path" :command="item.path">
                      <el-icon><component :is="item.icon" /></el-icon>
                      <span>{{ item.label }}</span>
                    </el-dropdown-item>
                    <el-dropdown-item command="logout" divided>
                      <el-icon><SwitchButton /></el-icon>
                      <span>退出登录</span>
                    </el-dropdown-item>
                  </el-dropdown-menu>
                </template>
              </el-dropdown>
            </div>
          </header>

        <!-- 移动端：当前标签下的同组页面，与底部标签构成两层导航 -->
        <nav v-if="mobileSubNav.length > 1" class="mobile-sub-nav" aria-label="同组功能">
          <router-link
            v-for="item in mobileSubNav"
            :key="item.path"
            :to="item.path"
            class="mobile-sub-tab"
            :class="{ 'is-active': currentRoute === item.path }"
          >
            {{ item.short }}
          </router-link>
        </nav>
        </div>

        <button
          class="mobile-top-bar-handle"
          :class="{ visible: topBarCollapsed && isCompact }"
          type="button"
          aria-label="展开顶部快捷菜单"
          @click="expandTopBar"
        >
          <AppIcon name="chevron-down" :size="18" />
        </button>

        <router-view />
      </main>
    </div>

    <!-- 移动端：56px 底部标签栏，按业务域聚合，同组页面由上方子导航切换 -->
    <nav class="bottom-tabs" aria-label="移动端导航">
      <router-link
        v-for="tab in bottomItems"
        :key="tab.path"
        :to="tab.to"
        class="bottom-tab"
        :class="{ 'is-active': tab.active }"
      >
        <AppIcon :name="tab.appIcon" :size="22" />
        <span>{{ tab.short }}</span>
      </router-link>
    </nav>

    <!-- AI 浮层：桌面 640px / 移动全屏；顶部栏与关闭交互由 ChatAssistant 自管 -->
    <div class="ai-sidebar" :class="{ open: aiSidebarOpen }">
      <ChatAssistant @close="aiSidebarOpen = false" />
    </div>
    <div class="ai-sidebar-mask" :class="{ visible: aiSidebarOpen }" @click="aiSidebarOpen = false" />

    <!-- 回测任务悬浮卡：挂在布局层，切页面不销毁，进度与结果持续可见 -->
    <ReplayTaskCard />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import { SwitchButton } from '@element-plus/icons-vue'
import { useUserStore } from '@/stores/user'
import { useSignalStore } from '@/stores/signal'
import { useThemeStore } from '@/stores/theme'
import { useStrategyStore, STRATEGY_OPTIONS } from '@/stores/strategy'
import { usePermissionStore } from '@/stores/permission'
import ChatAssistant from '@/components/ChatAssistant.vue'
import ReplayTaskCard from '@/components/ReplayTaskCard.vue'
import AppIcon from '@/components/AppIcon.vue'

const route = useRoute()
const router = useRouter()
const userStore = useUserStore()
const signalStore = useSignalStore()
const theme = useThemeStore()
const strategyStore = useStrategyStore()
const permission = usePermissionStore()

const currentRoute = computed(() => route.path)
const currentPageTitle = computed(() => (route.meta.title as string) || '仪表盘')

const sidebarCollapsed = ref(false)
const aiSidebarOpen = ref(false)
const topBarRef = ref<HTMLElement | null>(null)
const pageContentRef = ref<HTMLElement | null>(null)
const isCompact = ref(false)
const topBarCollapsed = ref(false)

const updateCompact = () => {
  isCompact.value = window.matchMedia('(max-width: 768px)').matches
}

// 顶部区在滚动容器内随内容滚出视野，这里只控制箭头显隐，不改滚动容器几何
const onPageScroll = () => {
  const hiddenAt = topBarRef.value?.offsetHeight ?? 24
  topBarCollapsed.value = isCompact.value && (pageContentRef.value?.scrollTop ?? 0) >= hiddenAt
}

const expandTopBar = () => {
  pageContentRef.value?.scrollTo({ top: 0, behavior: 'smooth' })
}

watch(() => route.path, () => {
  topBarCollapsed.value = false
  if (pageContentRef.value) pageContentRef.value.scrollTop = 0
})

interface NavItem { path: string; label: string; short: string; icon: string }
type AppIconName = 'grid' | 'sliders' | 'bell' | 'chart' | 'wallet'

// 全量导航（含后台管理 3 项），按业务域分组；实际渲染时按账号权限过滤
const NAV_GROUPS: { label: string; items: NavItem[] }[] = [
  {
    label: '工作台',
    items: [
      { path: '/', label: '仪表盘', short: '仪表盘', icon: 'DataBoard' },
    ],
  },
  {
    label: '策略与交易',
    items: [
      { path: '/strategy', label: '策略管理', short: '策略', icon: 'Setting' },
      { path: '/strategy-workshop', label: '策略工坊', short: '工坊', icon: 'MagicStick' },
      { path: '/signals', label: '交易信号', short: '信号', icon: 'Bell' },
      { path: '/fund', label: '资金管理', short: '资金', icon: 'Wallet' },
    ],
  },
  {
    label: '复盘与分析',
    items: [
      { path: '/review', label: '策略复盘', short: '复盘', icon: 'DataAnalysis' },
      { path: '/factor-analysis', label: '因子分析', short: '因子', icon: 'Histogram' },
      { path: '/factor-ranking', label: '板块因子排名', short: '排名', icon: 'Histogram' },
      { path: '/data-replay', label: '数据回放', short: '回放', icon: 'VideoPlay' },
      { path: '/stock-sense', label: '盘感训练', short: '盘感', icon: 'TrendCharts' },
    ],
  },
  {
    label: '系统',
    items: [
      { path: '/monitor', label: '系统监控', short: '监控', icon: 'Monitor' },
      { path: '/settings', label: '系统设置', short: '设置', icon: 'Tools' },
    ],
  },
  {
    label: '后台管理',
    items: [
      { path: '/admin/users', label: '账号管理', short: '账号', icon: 'User' },
      { path: '/admin/permissions', label: '页面权限', short: '权限', icon: 'Lock' },
      { path: '/admin/features', label: '高级功能', short: '配额', icon: 'Operation' },
    ],
  },
]

// 无权限的分组与条目直接不渲染；普通账号看不到「后台管理」整组
const navGroups = computed(() =>
  NAV_GROUPS
    .map(group => ({ ...group, items: group.items.filter(item => permission.can(item.path)) }))
    .filter(group => group.items.length > 0)
)

const allNavItems = computed<NavItem[]>(() => navGroups.value.flatMap(group => group.items))

// 底部标签按业务域聚合；系统/账号类功能收进右上角账号下拉；AI 只用顶部全局图标
interface BottomTab { path: string; short: string; icon: string; appIcon: AppIconName; paths: string[] }
interface ResolvedTab extends BottomTab { to: string; items: NavItem[]; active: boolean }

const MOBILE_TABS: BottomTab[] = [
  { path: '/', short: '工作台', icon: 'DataBoard', appIcon: 'grid', paths: ['/'] },
  { path: '/strategy', short: '策略', icon: 'Setting', appIcon: 'sliders', paths: ['/strategy', '/strategy-workshop'] },
  { path: '/signals', short: '信号', icon: 'Bell', appIcon: 'bell', paths: ['/signals'] },
  {
    path: '/review',
    short: '分析',
    icon: 'DataAnalysis',
    appIcon: 'chart',
    paths: ['/review', '/factor-analysis', '/factor-ranking', '/data-replay', '/stock-sense'],
  },
  { path: '/fund', short: '资金', icon: 'Wallet', appIcon: 'wallet', paths: ['/fund'] },
]
const ACCOUNT_MENU_PATHS = [
  '/monitor', '/settings', '/admin/users', '/admin/permissions', '/admin/features',
]

const bottomItems = computed<ResolvedTab[]>(() =>
  MOBILE_TABS
    .map(tab => {
      const items = tab.paths
        .map(path => allNavItems.value.find(item => item.path === path))
        .filter((item): item is NavItem => !!item)
      return {
        ...tab,
        to: items[0]?.path || tab.path,
        items,
        active: items.some(item => item.path === currentRoute.value),
      }
    })
    .filter(tab => tab.items.length > 0)
)
const mobileSubNav = computed<NavItem[]>(() =>
  bottomItems.value.find(tab => tab.active)?.items ?? []
)
const accountMenuItems = computed<NavItem[]>(() =>
  allNavItems.value.filter(item => ACCOUNT_MENU_PATHS.includes(item.path))
)

function toggleAiSidebar() {
  aiSidebarOpen.value = !aiSidebarOpen.value
}

// 浮层打开时锁定页面滚动，避免移动端背景横向滑动导致对话看起来"跑出屏幕"
watch(aiSidebarOpen, (open) => {
  document.body.style.overflow = open ? 'hidden' : ''
})

function viewSignals() {
  signalStore.clearSignals()
  router.push('/signals')
}

function handleCommand(command: string) {
  if (command === 'logout') {
    userStore.logout()
    signalStore.disconnectWebSocket()
    router.push('/login')
  } else {
    router.push(command)
  }
}

onMounted(() => {
  updateCompact()
  window.addEventListener('resize', updateCompact)
  pageContentRef.value?.addEventListener('scroll', onPageScroll, { passive: true })
  signalStore.connectWebSocket()
  if ('Notification' in window && Notification.permission === 'default') {
    Notification.requestPermission()
  }
})

onUnmounted(() => {
  window.removeEventListener('resize', updateCompact)
  pageContentRef.value?.removeEventListener('scroll', onPageScroll)
  document.body.style.overflow = ''
  signalStore.disconnectWebSocket()
})
</script>

<style lang="scss" scoped>
/* 顶部区在滚动容器内：移动端随内容滚出视野，桌面 sticky 常驻。
   不再改变 .page-content 几何，避免轻微溢出的页面滚动位置被反复钳制。
   padding-top 放在这里而不是 .page-content：sticky 元素只能贴在滚动容器的
   content box 顶部，若页面留 padding-top，滚动内容会从顶部栏上方透出形成镂空。 */
.mobile-top-bar {
  position: sticky;
  top: 0;
  z-index: 5;
  padding-top: 24px;
  background: var(--bg-primary);
}
.mobile-top-bar-handle { display: none; }

@media (max-width: 768px) {
  /* 移动端随内容滚出视野：position 与桌面 sticky 成对定义在组件内，
     不能交给全局样式（scoped 的 .mobile-top-bar 优先级更高会压过全局规则） */
  .mobile-top-bar {
    position: static;
    padding-top: 8px;
    padding-bottom: 8px;
  }

  /* 贴右侧边缘，避免盖住页面中间内容 */
  .mobile-top-bar-handle {
    position: fixed;
    top: 8px;
    right: 2px;
    z-index: 6;
    display: flex;
    align-items: center;
    justify-content: center;
    width: 28px;
    min-height: 44px;
    border: 1px solid var(--border-primary);
    border-right: 0;
    border-radius: 14px 0 0 14px;
    background: var(--bg-surface);
    color: var(--accent-primary);
    cursor: pointer;
    opacity: 0;
    transform: translateX(8px);
    pointer-events: none;
    transition: transform var(--dur-base) var(--ease), opacity var(--dur-base) var(--ease);

    &.visible {
      opacity: 1;
      transform: translateX(0);
      pointer-events: auto;
    }
  }
}

.context-strategy-select {
  width: fit-content;
  min-width: 88px;
  flex: 0 0 auto;
  margin-right: 8px;

  :deep(.el-select__wrapper) {
    min-height: 30px;
    width: auto;
    border-radius: 999px;
    background: transparent;
    box-shadow: none !important;
    border: 1px solid var(--border-primary);
    padding: 0 14px;
    justify-content: center;
    gap: 0;
    transition: border-color var(--dur-fast) var(--ease);

    &:hover, &.is-focused { border-color: var(--accent-primary); box-shadow: none !important; }
  }
  :deep(.el-select__selection) { margin-inline: auto; }
  :deep(.el-select__selected-item) { font-size: 13px; font-weight: 500; color: var(--text-primary); white-space: nowrap; text-align: center !important; }
  :deep(.el-select__selected-item .el-select__placeholder),
  :deep(.el-select__selected-item span) { width: 100%; text-align: center !important; }
  :deep(.el-select__caret) { display: none; }
}

.user-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  height: 30px;
  max-width: 114px; /* 三个图标宽（34×3 + 6×2），移动端仍能显示用户名 */
  margin-left: 6px;
  padding: 0 12px;
  border: 1px solid var(--border-primary);
  border-radius: 999px;
  background: transparent;
  color: var(--text-primary);
  cursor: pointer;
  transition: border-color var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
  font-size: 12px;
  font-family: var(--font-sans);

  &:hover { border-color: var(--accent-primary); color: var(--accent-primary); }

  .user-name {
    min-width: 0;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}

/* 同组页面子导航：桌面由侧栏承担，移动端与底部标签组成两层导航。
   与 .mobile-top-bar 同理：默认 display:none 与移动端 display:flex 必须成对写在
   scoped 内，迁到全局会被这里的 (0,2,0) 规则压过导致子标签整体消失。 */
.mobile-sub-nav { display: none; }

@media (max-width: 768px) {
  .mobile-top-bar-handle { display: flex; }

  .mobile-sub-nav {
    display: flex;
    flex-shrink: 0;
    gap: 20px;
    padding: 0 16px;
    overflow-x: auto;
    scrollbar-width: none;
    &::-webkit-scrollbar { display: none; }

    .mobile-sub-tab {
      flex: 0 0 auto;
      padding: 4px 0;
      font-size: 13px;
      line-height: 1.4;
      color: var(--text-tertiary);
      text-decoration: none;
      white-space: nowrap;
      transition: color var(--dur-fast) var(--ease);

      &.is-active { color: var(--accent-primary); font-weight: 600; }
      &:focus-visible { color: var(--accent-primary); }
    }
  }
}

@media (max-width: 480px) {
  .context-strategy-select :deep(.el-select__wrapper) { padding: 0 12px; min-width: 88px; }
  .user-btn { max-width: 114px; padding: 0 10px; }
}
</style>
