import { defineStore } from 'pinia'
import { ref } from 'vue'
import { accessApi } from '@/api/admin'

/**
 * 当前账号的页面权限（来源：GET /auth/permissions/me）。
 *
 * 安全原则：fail-closed。权限服务不可用时只放行 PUBLIC_PATHS 白名单，
 * 其余一律拒绝（H1/M4 修复）。同时后台自动重试，恢复后解除降级。
 */
const PUBLIC_PATHS = ['/', '/login']

export const usePermissionStore = defineStore('permission', () => {
  const role = ref<string>('')
  const isAdmin = ref(false)
  const allowedPaths = ref<string[]>([])
  const loaded = ref(false)
  const degraded = ref(false)

  let pending: Promise<void> | null = null
  let retryTimer: ReturnType<typeof setInterval> | null = null

  async function fetchMine(): Promise<void> {
    if (pending) return pending
    pending = (async () => {
      try {
        const res = await accessApi.getMyPermissions()
        role.value = res.role
        isAdmin.value = res.isAdmin
        allowedPaths.value = res.allowedPaths || []
        degraded.value = false
        stopRetry()
      } catch {
        role.value = 'USER'
        isAdmin.value = false
        allowedPaths.value = []
        degraded.value = true
        startRetry()
      } finally {
        loaded.value = true
        pending = null
      }
    })()
    return pending
  }

  function startRetry() {
    if (retryTimer) return
    retryTimer = setInterval(() => {
      if (!degraded.value) {
        stopRetry()
        return
      }
      void fetchMine()
    }, 15000)
  }

  function stopRetry() {
    if (retryTimer) {
      clearInterval(retryTimer)
      retryTimer = null
    }
  }

  function can(path: string): boolean {
    if (degraded.value) return PUBLIC_PATHS.includes(path)
    return allowedPaths.value.includes(path)
  }

  /** 无权访问时的落点：第一个被授权的页面 */
  function firstAllowed(): string {
    if (degraded.value) return '/'
    return allowedPaths.value[0] || '/'
  }

  /** 重新拉取（账号被改角色后由页面主动触发） */
  async function refresh(): Promise<void> {
    loaded.value = false
    await fetchMine()
  }

  function reset() {
    role.value = ''
    isAdmin.value = false
    allowedPaths.value = []
    loaded.value = false
    degraded.value = false
    pending = null
    stopRetry()
  }

  return { role, isAdmin, allowedPaths, loaded, degraded, fetchMine, can, firstAllowed, refresh, reset }
})
