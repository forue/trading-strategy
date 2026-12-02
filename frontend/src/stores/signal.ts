import { defineStore } from 'pinia'
import { ref } from 'vue'
import { signalApi } from '@/api/signal'
import type { TradeSignal } from '@/api/signal'

export const useSignalStore = defineStore('signal', () => {
  const currentSignals = ref<TradeSignal[]>([])
  const signalHistory = ref<TradeSignal[]>([])
  const wsConnection = ref<WebSocket | null>(null)
  const isConnected = ref(false)
  let reconnectTimer: ReturnType<typeof setTimeout> | null = null
  // 通知去重：短时间内批量推送只弹一次
  let notifyDebounce: ReturnType<typeof setTimeout> | null = null
  let pendingNotifySignals: TradeSignal[] = []

  async function fetchTodaySignals(strategyType: string) {
    const res = await signalApi.getTodaySignals(strategyType)
    currentSignals.value = res
  }

  async function fetchSignalHistory(params: { strategyType: string; startDate: string; endDate: string }) {
    const res = await signalApi.getSignalHistory(params)
    signalHistory.value = res
  }

  function showNotification(signals: TradeSignal[]) {
    if (signals.length === 0) return
    const audio = new Audio('/notification.mp3')
    audio.play().catch(() => {})
    if (Notification.permission !== 'granted') return
    if (signals.length === 1) {
      const s = signals[0]
      new Notification('轮动信号推送', {
        body: `${s.sector_name} ${s.direction === 'BUY' ? '买入' : '卖出'} 仓位${((s.position_ratio || 0) * 100).toFixed(1)}%`,
      })
    } else {
      const buys = signals.filter(s => s.direction === 'BUY').map(s => s.sector_name)
      const sells = signals.filter(s => s.direction === 'SELL').map(s => s.sector_name)
      const parts: string[] = []
      if (buys.length) parts.push(`买入: ${buys.join('、')}`)
      if (sells.length) parts.push(`卖出: ${sells.join('、')}`)
      new Notification('轮动信号推送', { body: parts.join(' | ') })
    }
  }

  function handleIncomingSignals(signals: TradeSignal[]) {
    // 不修改入参：reverse() 是原地操作，会颠倒通知展示顺序（M7）
    currentSignals.value = [[...signals].reverse(), ...currentSignals.value].flat()
    // 去抖合并：500ms 内的多批推送合并为一条通知
    pendingNotifySignals.push(...signals)
    if (notifyDebounce) clearTimeout(notifyDebounce)
    notifyDebounce = setTimeout(() => {
      showNotification([...pendingNotifySignals])
      pendingNotifySignals = []
      notifyDebounce = null
    }, 500)
  }

  // H9/H10：token 不进 URL（会进访问日志），连接后首帧发送认证；
  // 显式状态机避免 CONNECTING 期间重复建连，generation 防止登出后旧连接重连。
  let wsGeneration = 0
  let reconnectDelay = 5000  // 指数退避：隧道断连时避免频繁重连加剧失败

  function connectWebSocket() {
    const ws = wsConnection.value
    if (ws && (ws.readyState === WebSocket.OPEN || ws.readyState === WebSocket.CONNECTING)) return
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null }

    const token = localStorage.getItem('token')
    if (!token) return

    const generation = ++wsGeneration
    const wsUrl = `${window.location.protocol === 'https:' ? 'wss:' : 'ws:'}//${window.location.host}/ws/signals`
    const socket = new WebSocket(wsUrl)

    socket.onopen = () => {
      // 首帧认证：token 走消息体而非 URL
      socket.send(JSON.stringify({ type: 'auth', token }))
    }

    socket.onmessage = (event) => {
      try {
        const msg = JSON.parse(event.data)
        if (msg.type === 'authenticated') {
          isConnected.value = true
          reconnectDelay = 5000  // 连接成功后重置退避
          console.log('WebSocket connected')
          return
        }
        // 服务端心跳：回 pong 保持 Cloudflare/手机网络下的长连接活跃
        if (msg.type === 'ping') {
          if (socket.readyState === WebSocket.OPEN) socket.send(JSON.stringify({ type: 'pong' }))
          return
        }
        if (msg.type === 'pong' || msg.type === 'subscribed' || msg.type === 'unsubscribed') return
        // 批量格式: { type: "signals", signals: [...], strategy_type: "..." }
        if (msg.type === 'signals' && Array.isArray(msg.signals)) {
          handleIncomingSignals(msg.signals as TradeSignal[])
        } else {
          // 兼容旧格式：单条信号
          handleIncomingSignals([msg as TradeSignal])
        }
      } catch { /* ignore non-JSON messages */ }
    }

    socket.onclose = () => {
      isConnected.value = false
      if (wsConnection.value === socket) wsConnection.value = null
      // 只有当前 generation 才重连：登出后旧连接关闭不会触发重连
      if (generation === wsGeneration && localStorage.getItem('token')) {
        reconnectTimer = setTimeout(() => connectWebSocket(), reconnectDelay)
        reconnectDelay = Math.min(reconnectDelay * 2, 30000)
      }
    }

    socket.onerror = () => socket.close()

    wsConnection.value = socket
  }

  function disconnectWebSocket() {
    wsGeneration++  // 使在途连接的 onclose 不再重连
    if (reconnectTimer) { clearTimeout(reconnectTimer); reconnectTimer = null }
    if (notifyDebounce) { clearTimeout(notifyDebounce); notifyDebounce = null }
    // 断连后清空待通知队列，避免重连后弹出过期信号（M7）
    pendingNotifySignals = []
    if (wsConnection.value) {
      const socket = wsConnection.value
      wsConnection.value = null
      socket.close()
    }
    isConnected.value = false
  }

  function clearSignals() {
    currentSignals.value = []
  }

  return {
    currentSignals, signalHistory, isConnected,
    fetchTodaySignals, fetchSignalHistory, connectWebSocket, disconnectWebSocket, clearSignals,
  }
})
