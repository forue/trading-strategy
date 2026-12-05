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
          <el-icon :size="16"><Fold v-if="!sidebarCollapsed" /><Expand v-else /></el-icon>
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
                <el-icon :size="18"><Sunny v-if="theme.mode === 'dark'" /><Moon v-else /></el-icon>
              </button>

              <el-badge :is-dot="signalStore.currentSignals.length > 0">
                <button class="context-icon" title="交易信号" aria-label="交易信号" @click="viewSignals">
                  <el-icon :size="18"><Bell /></el-icon>
                </button>
              </el-badge>

              <button class="context-icon" title="AI 投研助手" aria-label="AI 投研助手" @click="toggleAiSidebar">
                <el-icon :size="18"><ChatDotRound /></el-icon>
              </button>

              <el-dropdown @command="handleCommand" trigger="click">
                <button class="user-btn" title="用户菜单" aria-label="用户菜单">
                  <el-icon :size="16"><User /></el-icon>
                  <span class="user-name">{{ userStore.userInfo?.username || '用户' }}</span>
                  <el-icon :size="12"><ArrowDown /></el-icon>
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
          <el-icon><ArrowDown /></el-icon>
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
        <el-icon><component :is="tab.icon" /></el-icon>
        <span>{{ tab.short }}</span>
      </router-link>
    </nav>

    <!-- AI 浮层：桌面 640px / 移动全屏（宽度不可压缩，避免图表显示不完整） -->
    <div class="ai-sidebar" :class="{ open: aiSidebarOpen }">
      <div class="ai-sidebar-header">
        <span>AI 投研助手</span>
        <button class="btn-ghost" aria-label="关闭 AI 助手" @click="aiSidebarOpen = false">
          <el-icon :size="16"><Close /></el-icon>
        </button>
      </div>
      <div class="ai-sidebar-content">
        <ChatAssistant />
      </div>
    </div>
    <div class="ai-sidebar-mask" :class="{ visible: aiSidebarOpen }" @click="aiSidebarOpen = false" />

    <!-- 回测任务悬浮卡：挂在布局层，切页面不销毁，进度与结果持续可见 -->
    <ReplayTaskCard />
  </div>
</template>

<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted } from 'vue'
import { useRoute, useRouter } from 'vue-router'
import {
  ChatDotRound, Close, Sunny, Moon, Bell, SwitchButton, Fold, Expand, User, ArrowDown,
} from '@element-plus/icons-vue'
import { useUserStore } from '@/stores/user'
import { useSignalStore } from '@/stores/signal'
import { useThemeStore } from '@/stores/theme'
import { useStrategyStore, STRATEGY_OPTIONS } from '@/stores/strategy'
import { usePermissionStore } from '@/stores/permission'
import ChatAssistant from '@/components/ChatAssistant.vue'
import ReplayTaskCard from '@/components/ReplayTaskCard.vue'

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
interface BottomTab { path: string; short: string; icon: string; paths: string[] }
interface ResolvedTab extends BottomTab { to: string; items: NavItem[]; active: boolean }

const MOBILE_TABS: BottomTab[] = [
  { path: '/', short: '工作台', icon: 'DataBoard', paths: ['/'] },
  { path: '/strategy', short: '策略', icon: 'Setting', paths: ['/strategy', '/strategy-workshop'] },
  { path: '/signals', short: '信号', icon: 'Bell', paths: ['/signals'] },
  {
    path: '/review',
    short: '分析',
    icon: 'DataAnalysis',
    paths: ['/review', '/factor-analysis', '/factor-ranking', '/data-replay', '/stock-sense'],
  },
  { path: '/fund', short: '资金', icon: 'Wallet', paths: ['/fund'] },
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
  signalStore.disconnectWebSocket()
})
</script>

<style lang="scss" scoped>
/* 顶部区在滚动容器内：移动端随内容滚出视野，桌面 sticky 常驻。
   不再改变 .page-content 几何，避免轻微溢出的页面滚动位置被反复钳制 */
.mobile-top-bar {
  position: sticky;
  top: 0;
  z-index: 5;
  background: var(--bg-primary);
}
.mobile-top-bar-handle { display: none; }

@media (max-width: 768px) {
  .mobile-top-bar { position: static; }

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
  width: 130px;
  margin-right: 4px;
}

.user-btn {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 5px 10px 5px 8px;
  border-radius: var(--radius-sm);
  border: 1px solid var(--border-primary);
  background: var(--bg-tertiary);
  color: var(--text-primary);
  cursor: pointer;
  transition: background-color var(--dur-fast) var(--ease), border-color var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
  font-size: 13px;
  font-family: var(--font-sans);

  &:hover {
    background: var(--bg-hover);
    border-color: var(--accent-primary);
    color: var(--accent-primary);
  }

  .user-name {
    max-width: 100px;
    overflow: hidden;
    text-overflow: ellipsis;
    white-space: nowrap;
  }
}

/* 同组页面子导航：桌面由侧栏承担，移动端与底部标签组成两层导航 */
.mobile-sub-nav { display: none; }

@media (max-width: 768px) {
  .user-btn .user-name { display: none; }
  .mobile-top-bar-handle { display: flex; }

  .mobile-sub-nav {
    display: flex;
    flex-shrink: 0;
    gap: 8px;
    padding: 8px 10px;
    overflow-x: auto;
    scrollbar-width: none;
    border-bottom: 1px solid var(--border-primary);
    background: var(--bg-surface);

    &::-webkit-scrollbar { display: none; }

    .mobile-sub-tab {
      flex: 0 0 auto;
      min-height: 32px;
      padding: 0 12px;
      border: 1px solid var(--border-primary);
      border-radius: 16px;
      color: var(--text-secondary);
      font-size: 12px;
      line-height: 30px;
      text-decoration: none;
      white-space: nowrap;
      transition: color var(--dur-fast) var(--ease), border-color var(--dur-fast) var(--ease);

      &.is-active {
        border-color: var(--accent-primary);
        color: var(--accent-primary);
        font-weight: 600;
      }

      &:focus-visible { border-color: var(--accent-primary); }
    }
  }
}

@media (max-width: 480px) {
  .context-strategy-select { width: 110px; }

  .mobile-sub-nav {
    padding: 6px 10px;

    .mobile-sub-tab {
      min-height: var(--m-tap);
      font-size: var(--m-fs-body);
      line-height: calc(var(--m-tap) - 2px);
    }
  }
}
</style>
