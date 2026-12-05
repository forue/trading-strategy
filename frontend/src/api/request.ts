import axios from 'axios'
import { ElMessage } from 'element-plus'
import router from '@/router'

const request = axios.create({
  baseURL: '/api',
  timeout: 300000,  // 5分钟超时用于自动寻优
})

// 手机端经公网/Cloudflare 隧道访问时，瞬时网络抖动会导致请求在到达服务端前失败
// （error.response 为空）。对幂等的 GET 做有限重试，避免把抖动误报成"服务未响应"。
const NETWORK_RETRIES = 2
const RETRY_BASE_MS = 600
const isRetryableGet = (config: any) => {
  if (config?.headers?.['X-No-Retry']) return false
  const method = (config?.method || 'get').toLowerCase()
  // GET 天然幂等；带幂等键的 POST（如盘感训练 step）也可安全重试
  return method === 'get' || (method === 'post' && !!config?.headers?.['X-Idempotent-Retry'])
}

// 在响应拦截器中重试：需拿到 request 实例本身，故把重试逻辑放在拦截器内（下方 error 分支）

// 请求拦截器 - 自动携带Token
request.interceptors.request.use(
  (config) => {
    const token = localStorage.getItem('token')
    if (token) {
      config.headers.Authorization = `Bearer ${token}`
    }
    return config
  },
  (error) => Promise.reject(error)
)

// 响应拦截器 - 统一错误处理
request.interceptors.response.use(
  (response) => {
    // 必须在解包前判断：纯文本响应没有 code/data 字段，先解包会直接判为失败
    // 需要读取 data 之外的元信息（如 position_status）时，请求可声明 X-Raw-Response
    if ((response.config as any)?.['X-Raw-Response']) {
      return response.data
    }
    const { code, message, data } = response.data
    if (code === 200 || code === 0) {
      return data
    }
    if (!response.config?.headers?.['X-Silent']) {
      ElMessage.error(message || '请求失败')
    }
    return Promise.reject(new Error(message))
  },
  async (error) => {
    const config: any = error.config
    const silent = config?.headers?.['X-Silent']

    // 用户主动取消（AbortController）不提示、不重试
    if (error.code === 'ERR_CANCELED' || error.name === 'CanceledError') {
      return Promise.reject(error)
    }

    // 瞬时网络失败（无 HTTP 响应）：GET 幂等请求有限重试
    if (!error.response && isRetryableGet(config)) {
      config.__retryCount = config.__retryCount || 0
      if (config.__retryCount < NETWORK_RETRIES) {
        config.__retryCount += 1
        await new Promise((r) => setTimeout(r, RETRY_BASE_MS * config.__retryCount))
        return request(config)
      }
    }

    // 只有认证服务自身的 401/403（登录态失效）才清 token 并跳登录页。
    // 其它服务的 401 属于权限不足或端点鉴权方式不匹配，清 token 会把用户误踢出去。
    const url = error.config?.url || ''
    const isAuthEndpoint = url.startsWith('/auth/') || url.startsWith('/admin/')
    if ((error.response?.status === 401 || error.response?.status === 403) && isAuthEndpoint) {
      localStorage.removeItem('token')
      router.push('/login')
      ElMessage.error('登录已过期，请重新登录')
    } else if (!silent) {
      // 区分「服务端错误」与「真正的网络失败」：
      // Spring 默认 500 响应体只有 {timestamp,status,error,path}，没有 message，
      // FastAPI 的 HTTPException 则把说明放在 detail；
      // 若直接兜底成「网络错误」会把后端异常误报成网络问题。
      const data = error.response?.data
      const rawMsg = data?.message || data?.error || data?.detail
      const serverMsg = typeof rawMsg === 'string' ? rawMsg : undefined
      if (serverMsg) {
        ElMessage.error(serverMsg)
      } else if (error.response) {
        ElMessage.error(`请求失败(${error.response.status})：${error.response.statusText || '服务端异常'}`)
      } else {
        ElMessage.error('网络错误：服务未响应，请检查网络或服务状态')
      }
    }
    return Promise.reject(error)
  }
)

export default request
