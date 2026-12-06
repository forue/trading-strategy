<template>
  <div class="chat-assistant">
    <!-- 顶部栏：标题 + 历史 / 新对话图标，移动端用返回箭头 -->
    <div class="assistant-header">
      <div class="header-title">
        <button v-if="isMobile" class="header-icon back-icon" aria-label="返回" @click="emit('close')">
          <svg class="hdr-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="m12 19-7-7 7-7" />
            <path d="M19 12H5" />
          </svg>
        </button>
        <span class="header-title-text">{{ currentConvTitle }}</span>
      </div>
      <div class="header-actions">
        <el-popover
          v-model:visible="historyPopoverVisible"
          placement="bottom-end"
          :width="280"
          trigger="click"
          popper-class="history-popover"
        >
          <template #reference>
            <button class="header-icon" title="历史对话" aria-label="历史对话">
              <svg class="hdr-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z" />
                <path d="M12 8v4l2.5 1.5" />
              </svg>
            </button>
          </template>
          <div class="history-list">
            <div class="history-title">历史对话</div>
            <div v-if="!conversations.length" class="history-empty">暂无历史对话</div>
            <button
              v-for="c in conversations"
              :key="c.id"
              class="history-item"
              :class="{ active: c.id === currentConvId }"
              @click="onPickConversation(c.id)"
            >
              <span class="history-item-title">{{ c.title }}</span>
              <span class="history-item-count">{{ c.message_count }}条</span>
            </button>
            <div v-if="conversations.length" class="history-footer">
              <button :disabled="!currentConvId" @click="onConvActionFromHistory('share')">分享图片</button>
              <button :disabled="!currentConvId" @click="onConvActionFromHistory('export_md')">导出 MD</button>
              <button :disabled="!currentConvId" @click="onConvActionFromHistory('delete')">删除</button>
            </div>
          </div>
        </el-popover>
        <button class="header-icon" title="新对话" aria-label="新对话" @click="newConversation">
          <svg class="hdr-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
            <path d="M21 11.5a8.38 8.38 0 0 1-.9 3.8 8.5 8.5 0 0 1-7.6 4.7 8.38 8.38 0 0 1-3.8-.9L3 21l1.9-5.7a8.38 8.38 0 0 1-.9-3.8 8.5 8.5 0 0 1 4.7-7.6 8.38 8.38 0 0 1 3.8-.9h.5a8.48 8.48 0 0 1 8 8v.5z" />
            <path d="M12 8v6M9 11h6" />
          </svg>
        </button>
      </div>
    </div>

    <!-- 历史加载骨架：与图表骨架同色系，不用遮罩转圈 -->
    <div v-if="historyLoading" class="chat-messages messages-skeleton">
      <div class="skeleton-row user"><div class="skeleton-bubble"></div></div>
      <div class="skeleton-row assistant">
        <div class="skeleton-line"></div>
        <div class="skeleton-line"></div>
        <div class="skeleton-line short"></div>
      </div>
      <div class="skeleton-row user"><div class="skeleton-bubble short"></div></div>
    </div>
    <!-- 消息列表 -->
    <div v-show="!historyLoading" class="chat-messages" ref="messagesRef">
      <div v-if="currentMessages.length === 0" class="welcome">
        <div class="welcome-icon"><BrandMark :size="48" /></div>
        <div class="welcome-text">AI 投研助手</div>
        <div class="welcome-hint">分析板块 · 解读信号 · 风险预警</div>
        <div class="quick-questions">
          <button v-for="q in quickQuestions" :key="q.text" class="quick-q-card" @click="handleQuickQuestion(q)" :disabled="sending">
            <span class="quick-q-icon">{{ q.icon }}</span>
            <span class="quick-q-text">{{ q.text }}</span>
          </button>
        </div>
      </div>

      <div v-for="(msg, idx) in currentMessages" :key="idx" class="message" :class="msg.role">
        <div class="content" :class="msg.role">
          <div v-if="msg.role === 'user'" class="text user-text">{{ msg.content }}</div>
          <template v-else>
            <!-- 工具调用记录：同一对话框内用时间线串联 -->
            <div v-if="msg.toolCalls && msg.toolCalls.length" class="tool-call-block">
              <button class="tool-call-summary" @click="toggleToolCalls(idx)">
                <el-icon class="tool-fold-icon" :class="{ expanded: expandedToolCalls.has(idx) }"><CaretRight /></el-icon>
                <span>工具调用 · {{ msg.toolCalls.length }} 次</span>
                <span class="tool-fold-hint">{{ expandedToolCalls.has(idx) ? '收起' : '展开' }}</span>
              </button>
              <div v-if="expandedToolCalls.has(idx)" class="tool-call-timeline">
                <div v-for="(tc, idx) in msg.toolCalls" :key="'htc-'+idx" class="tool-call-step">
                  <span class="timeline-dot"></span>
                  <div class="tool-call-body">
                    <div class="tool-call-header">
                      <span class="tool-seq">{{ idx + 1 }}</span>
                      <span class="tool-name">{{ tc.name }}</span>
                      <span class="tool-status">{{ tc.result ? '完成' : '进行中' }}</span>
                    </div>
                    <div v-if="tc.result" class="tool-call-result">
                      <pre>{{ formatToolResult(tc.result) }}</pre>
                    </div>
                  </div>
                </div>
              </div>
            </div>
            <!-- Thinking -->
            <div v-if="msg.thinking" class="thinking-block">
              <div class="thinking-header" @click="toggleThinking(idx)">
                <el-icon><CaretRight /></el-icon>
                <span>思考过程</span>
              </div>
              <div v-if="expandedThinking.has(idx)" class="thinking-content">
                {{ msg.thinking }}
              </div>
            </div>
            <div class="text md-body" v-html="renderMarkdown(msg.content)"></div>
          </template>
          <div v-if="msg.role === 'assistant' && msg.model" class="meta">
            {{ msg.model }} | {{ msg.tokens_used }} tokens
          </div>
        </div>
      </div>

      <!-- 流式输出 -->
      <div v-if="streamingActive" class="message assistant">
        <div class="content">
          <!-- 工具调用状态：与历史消息共用同一时间线形态 -->
          <div v-if="streamingToolCalls.length" class="tool-call-block">
            <button class="tool-call-summary" @click="streamingToolsExpanded = !streamingToolsExpanded">
              <el-icon class="tool-fold-icon" :class="{ expanded: streamingToolsExpanded }"><CaretRight /></el-icon>
              <span>工具调用 · {{ streamingToolCalls.length }} 次</span>
              <span class="tool-fold-hint">{{ streamingToolsExpanded ? '收起' : '展开' }}</span>
            </button>
            <div v-if="streamingToolsExpanded" class="tool-call-timeline">
              <div v-for="(tc, idx) in streamingToolCalls" :key="'tc-'+idx" class="tool-call-step">
                <span class="timeline-dot"></span>
                <div class="tool-call-body">
                  <div class="tool-call-header">
                    <span class="tool-seq">{{ idx + 1 }}</span>
                    <span class="tool-name">{{ tc.name }}</span>
                    <span class="tool-status" :class="{ pending: !tc.result }">{{ tc.result ? '完成' : '进行中' }}</span>
                  </div>
                  <div v-if="tc.result" class="tool-call-result">
                    <pre>{{ formatToolResult(tc.result) }}</pre>
                  </div>
                  <div v-else class="tool-call-loading">获取数据中...</div>
                </div>
              </div>
            </div>
          </div>

          <!-- Thinking -->
          <div v-if="streamingThinking" class="thinking-block expanded">
            <div class="thinking-header">
              <span class="thinking-spinner">⏳</span>
              <span>思考中...</span>
            </div>
            <div class="thinking-content">{{ streamingThinking }}</div>
          </div>

          <!-- 回复内容 -->
          <div v-if="streamingContent" class="text md-body" v-html="renderMarkdown(streamingContent)"></div>

          <!-- 加载中 -->
          <div v-if="!streamingContent && !streamingThinking && !streamingToolCalls.length" class="typing">
            <span></span><span></span><span></span>
          </div>
        </div>
      </div>
    </div>

    <!-- 快捷功能 -->
    <div class="quick-actions">
      <el-tag v-for="action in quickActions" :key="action.text" size="small" class="action-tag" @click="handleQuickQuestion(action)" :class="{ disabled: sending }">
        {{ action.icon }} {{ action.text }}
      </el-tag>
    </div>

    <!-- 输入框：底部并列模型下拉与发送图标 -->
    <div class="chat-input">
      <el-input
        v-model="inputText"
        type="textarea"
        :rows="2"
        :placeholder="sending ? 'AI 正在回复中...' : '输入问题... (Enter 发送, Shift+Enter 换行)'"
        :disabled="sending"
        @keydown="handleKeydown"
      />
      <div class="input-actions">
        <el-popover
          placement="top-start"
          :width="260"
          trigger="click"
          popper-class="model-popover"
          :disabled="sending"
        >
          <template #reference>
            <button class="model-trigger" :disabled="sending" title="切换模型">
              <span class="model-trigger-name">{{ currentModelLabel }}</span>
              <el-icon><ArrowDown /></el-icon>
            </button>
          </template>
          <div class="model-groups">
            <div v-for="p in availableProviders" :key="p.id" class="model-group">
              <div class="model-group-title">{{ p.name }}</div>
              <button
                v-for="m in p.models"
                :key="m.value"
                class="model-option"
                :class="{ active: p.id === chatProvider && m.value === chatModel }"
                @click="onModelPick(p.id, m.value)"
              >
                <span class="model-option-label">{{ m.label }}</span>
                <span v-if="m.desc" class="model-option-desc">{{ m.desc }}</span>
              </button>
            </div>
            <div v-if="!availableProviders.length" class="model-empty">暂无可用模型</div>
          </div>
        </el-popover>
        <el-button v-if="sending" class="send-btn stop-btn" :icon="VideoPause" circle title="停止生成" @click="abortRequest" />
        <el-button v-else class="send-btn" :icon="Promotion" type="primary" circle title="发送" :disabled="!inputText.trim()" @click="handleSend" />
      </div>
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, nextTick, reactive, watch } from 'vue'
import { ArrowDown, Promotion, CaretRight, VideoPause } from '@element-plus/icons-vue'
import { ElMessage, ElMessageBox } from 'element-plus'
import MarkdownIt from 'markdown-it'
import { aiApi } from '@/api/ai'
import { useAiStore, AI_CHAT_STATE_KEY } from '@/stores/ai'
import { useBreakpoint } from '@/composables/useBreakpoint'
import type { Conversation, ChatMessage, ProviderConfig, ToolCall } from '@/api/ai'

const md = new MarkdownIt({ html: false, linkify: true, breaks: true })
const aiStore = useAiStore()
const { isMobile } = useBreakpoint()
const emit = defineEmits<{ close: [] }>()
const historyPopoverVisible = ref(false)

function downloadBlob(blob: Blob, filename: string) {
  const url = URL.createObjectURL(blob)
  const a = document.createElement('a')
  a.href = url
  a.download = filename
  a.style.display = 'none'
  document.body.appendChild(a)
  a.click()
  a.remove()
  // 移动端立即 revoke 会取消下载，延迟释放
  window.setTimeout(() => URL.revokeObjectURL(url), 30000)
}

interface QuickAction { icon: string; text: string; command: string }

const quickQuestions: QuickAction[] = [
  { icon: '📊', text: '今日市场分析', command: 'market_analysis' },
  { icon: '📈', text: '今日交易信号', command: 'today_signals' },
  { icon: '⚠️', text: '风险检查', command: 'risk_check' },
  { icon: '🔄', text: '板块轮动分析', command: 'sector_rotation' },
]

const quickActions: QuickAction[] = [
  { icon: '🏦', text: '银行板块分析', command: 'analyze_sector:银行' },
  { icon: '💊', text: '医药板块分析', command: 'analyze_sector:医药' },
  { icon: '💻', text: '科技板块分析', command: 'analyze_sector:科技' },
  { icon: '⚡', text: '新能源分析', command: 'analyze_sector:新能源' },
]

const availableProviders = computed(() => aiStore.providers)
const conversations = ref<Conversation[]>([])
const currentConvId = ref('')
// 顶栏优先显示当前对话标题，新对话尚未落库时回退为固定文案
const currentConvTitle = computed(() =>
  conversations.value.find(c => c.id === currentConvId.value)?.title || 'AI 投研助手'
)
const currentMessages = ref<ChatMessage[]>([])
const inputText = ref('')
const sending = ref(false)
const historyLoading = ref(false)
const messagesRef = ref<HTMLElement>()

// 从 store 恢复，或默认选第一个可用提供商
const chatProvider = ref('')
const chatModel = ref('')

// 初始化提供商和模型
function initProviderModel() {
  const providers = availableProviders.value
  if (!providers.length) return

  // 尝试恢复上次选择
  const savedProvider = aiStore.lastProvider
  const savedModel = aiStore.lastModel

  const matchedProvider = providers.find(p => p.id === savedProvider)
  if (matchedProvider) {
    chatProvider.value = matchedProvider.id
    const matchedModel = matchedProvider.models.find(m => m.value === savedModel)
    chatModel.value = matchedModel ? matchedModel.value : (matchedProvider.models[0]?.value || '')
  } else {
    // 默认选第一个可用提供商
    const first = providers[0]
    chatProvider.value = first.id
    chatModel.value = first.models[0]?.value || ''
  }
}

// 流式输出状态
const streamingActive = ref(false)
const streamingContent = ref('')
const streamingThinking = ref('')
const streamingToolCalls = ref<ToolCall[]>([])

// 请求中断控制器
let abortController: AbortController | null = null

// Thinking 展开状态
const expandedThinking = reactive(new Set<number>())

// 工具调用展开状态（默认折叠，按消息索引）
const expandedToolCalls = reactive(new Set<number>())
const streamingToolsExpanded = ref(false)

function toggleToolCalls(idx: number) {
  if (expandedToolCalls.has(idx)) expandedToolCalls.delete(idx)
  else expandedToolCalls.add(idx)
}

// 下拉只回显模型名，供应商信息仅在分组弹层里展示
const currentModelLabel = computed(() => {
  for (const p of availableProviders.value) {
    const m = p.models.find(m => m.value === chatModel.value)
    if (m) return m.label
  }
  return chatModel.value || '选择模型'
})

// 监听提供商和模型变化，自动保存
watch(chatProvider, (val) => {
  aiStore.setProvider(val, chatModel.value)
})
watch(chatModel, (val) => {
  aiStore.setProvider(chatProvider.value, val)
})

// 持久化会话状态到 sessionStorage：只存对话 id，消息一律从后端按当前账号拉取。
// 缓存消息会让换账号后的新用户直接看到上一个账号的对话内容。
const STATE_KEY = AI_CHAT_STATE_KEY

function saveState() {
  try {
    if (!currentConvId.value) {
      sessionStorage.removeItem(STATE_KEY)
      return
    }
    sessionStorage.setItem(STATE_KEY, JSON.stringify({ convId: currentConvId.value }))
  } catch {}
}

function restoreState() {
  try {
    const raw = sessionStorage.getItem(STATE_KEY)
    if (raw) {
      const state = JSON.parse(raw)
      if (state.convId) currentConvId.value = state.convId
    }
  } catch {}
}

watch(currentConvId, saveState)

onMounted(async () => {
  restoreState()
  await aiStore.loadProviders()
  initProviderModel()
  await loadConversations()
  if (currentConvId.value && currentMessages.value.length === 0) {
    await switchConversation(currentConvId.value)
  }
  await scrollToBottom()
})

function onModelPick(providerId: string, model: string) {
  chatProvider.value = providerId
  chatModel.value = model
  aiStore.setProvider(providerId, model)
}

function onPickConversation(convId: string) {
  historyPopoverVisible.value = false
  switchConversation(convId)
}

function onConvActionFromHistory(command: string) {
  historyPopoverVisible.value = false
  handleConvAction(command)
}

async function loadConversations() {
  try {
    conversations.value = await aiApi.listConversations()
    if (conversations.value.length > 0 && !currentConvId.value) {
      switchConversation(conversations.value[0].id)
    }
  } catch {
    conversations.value = []
  }
}

async function switchConversation(convId: string) {
  if (!convId || sending.value) return
  currentConvId.value = convId
  historyLoading.value = true
  try {
    const conv = await aiApi.getConversation(convId)
    currentMessages.value = conv.messages || []
    if (conv.provider) chatProvider.value = conv.provider
    if (conv.model) chatModel.value = conv.model
    await scrollToBottom()
  } catch {
    // 对话不属于当前账号（换账号后页面上还留着上一个账号的 id）或已删除
    currentMessages.value = []
    currentConvId.value = ''
    sessionStorage.removeItem(STATE_KEY)
  } finally {
    historyLoading.value = false
  }
}

function newConversation() {
  if (sending.value) return
  currentConvId.value = ''
  currentMessages.value = []
  sessionStorage.removeItem(STATE_KEY)
}

function handleKeydown(e: Event | KeyboardEvent) {
  if (!(e instanceof KeyboardEvent)) return
  if (e.key === 'Enter' && !e.shiftKey) {
    e.preventDefault()
    handleSend()
  }
}

async function handleQuickQuestion(action: QuickAction) {
  if (sending.value) return
  let message = ''
  switch (action.command) {
    case 'market_analysis': message = '帮我分析一下今天的市场整体情况'; break
    case 'today_signals': message = '查询今天的交易信号，分析各个策略的信号情况'; break
    case 'risk_check': message = '帮我检查一下当前投资组合的风险状况'; break
    case 'sector_rotation': message = '分析一下最近的板块轮动趋势'; break
    default:
      if (action.command.startsWith('analyze_sector:')) {
        message = `帮我详细分析一下${action.command.split(':')[1]}板块的近期走势、资金流向、估值情况`
      }
  }
  if (message) { inputText.value = message; await handleSend() }
}

async function handleSend() {
  const text = inputText.value.trim()
  if (!text || sending.value) return

  currentMessages.value.push({
    role: 'user', content: text, model: '', tokens_used: 0, timestamp: new Date().toISOString(),
  })
  inputText.value = ''
  sending.value = true
  streamingActive.value = true
  streamingContent.value = ''
  streamingThinking.value = ''
  streamingToolCalls.value = []
  let streamingTokens = 0

  // 创建中断控制器
  abortController = new AbortController()

  await scrollToBottom()

  try {
    const response = await fetch('/api/ai/chat/stream', {
      method: 'POST',
      headers: {
        'Content-Type': 'application/json',
        'Authorization': `Bearer ${localStorage.getItem('token') || ''}`,
      },
      body: JSON.stringify({
        message: text,
        conversation_id: currentConvId.value,
        provider: chatProvider.value,
        model: chatModel.value,
      }),
      signal: abortController.signal,
    })

    if (!response.ok) {
      const errText = await response.text()
      throw new Error(`HTTP ${response.status}: ${errText}`)
    }

    const reader = response.body?.getReader()
    if (!reader) throw new Error('无法读取响应流')

    const decoder = new TextDecoder()
    let buffer = ''
    let convId = currentConvId.value
    let gotDone = false

    while (!gotDone) {
      const { done, value } = await reader.read()
      if (done) break

      buffer += decoder.decode(value, { stream: true })
      const lines = buffer.split('\n')
      buffer = lines.pop() || ''

      for (const line of lines) {
        if (!line.startsWith('data: ')) continue
        try {
          const data = JSON.parse(line.slice(6))
          if (data.type === 'conversation_id') {
            convId = data.data
            currentConvId.value = convId
          } else if (data.type === 'thinking') {
            streamingThinking.value += data.data
          } else if (data.type === 'content') {
            streamingContent.value += data.data
          } else if (data.type === 'tool_call') {
            streamingToolCalls.value.push({ name: data.data.name, arguments: data.data.arguments })
          } else if (data.type === 'tool_result') {
            // 按名称匹配到对应的 tool_call（优先匹配无 result 的）
            const match = streamingToolCalls.value.find(t => t.name === data.data.name && !t.result)
            if (match) match.result = data.data.result
            else {
              // 同名工具多次调用，追加一条
              streamingToolCalls.value.push({ name: data.data.name, result: data.data.result })
            }
          } else if (data.type === 'error') {
            throw new Error(data.data)
          } else if (data.type === 'done') {
            gotDone = true
            streamingTokens = data.tokens_used || 0
          }
          await scrollToBottom()
        } catch (e: any) {
          if (e.message && !e.message.includes('JSON')) throw e
        }
      }
    }

    if (streamingContent.value) {
      currentMessages.value.push({
        role: 'assistant',
        content: streamingContent.value,
        thinking: streamingThinking.value,
        toolCalls: streamingToolCalls.value.length > 0 ? [...streamingToolCalls.value] : undefined,
        model: chatModel.value,
        tokens_used: streamingTokens,
        timestamp: new Date().toISOString(),
      })
    }

    await loadConversations()

  } catch (e: any) {
    if (e.name === 'AbortError') {
      // 用户中断
      if (streamingContent.value) {
        currentMessages.value.push({
          role: 'assistant',
          content: streamingContent.value + '\n\n*(已中断)*',
          thinking: streamingThinking.value,
          toolCalls: streamingToolCalls.value.length > 0 ? [...streamingToolCalls.value] : undefined,
          model: chatModel.value,
          tokens_used: 0,
          timestamp: new Date().toISOString(),
        })
      }
    } else {
      currentMessages.value.push({
        role: 'assistant',
        content: `处理失败: ${e?.message || '未知错误'}`,
        model: '', tokens_used: 0, timestamp: new Date().toISOString(),
      })
    }
  } finally {
    sending.value = false
    streamingActive.value = false
    streamingContent.value = ''
    streamingThinking.value = ''
    streamingToolCalls.value = []
    abortController = null
    await scrollToBottom()
  }
}

function abortRequest() {
  if (abortController) {
    abortController.abort()
    ElMessage.info('已中断请求')
  }
}

function toggleThinking(idx: number) {
  if (expandedThinking.has(idx)) {
    expandedThinking.delete(idx)
  } else {
    expandedThinking.add(idx)
  }
}

async function handleConvAction(command: string) {
  if (!currentConvId.value) { ElMessage.warning('请先选择或创建一个对话'); return }
  switch (command) {
    case 'share': await shareAsImage(); break
    case 'export_md': await exportChat(); break
    case 'delete': await deleteChat(); break
  }
}

async function shareAsImage() {
  const el = messagesRef.value
  if (!el) return
  type Saved = { el: HTMLElement; style: string }
  const saved: Saved[] = []
  const save = (e: HTMLElement) => saved.push({ el: e, style: e.style.cssText })
  let header: HTMLDivElement | null = null
  let spacer: HTMLDivElement | null = null
  let footer: HTMLDivElement | null = null

  try {
    const { default: html2canvas } = await import('html2canvas')

    // 查找背景色
    let bgTarget: HTMLElement | null = el
    let bgColor = 'transparent'
    while (bgTarget) {
      const bg = getComputedStyle(bgTarget).backgroundColor
      if (bg && bg !== 'rgba(0, 0, 0, 0)' && bg !== 'transparent') { bgColor = bg; break }
      bgTarget = bgTarget.parentElement
    }
    if (bgColor === 'transparent') bgColor = '#ffffff'

    const rgb = bgColor.match(/rgba?\((\d+),\s*(\d+),\s*(\d+)/)
    const isDark = rgb ? (parseInt(rgb[1]) + parseInt(rgb[2]) + parseInt(rgb[3])) / 3 < 128 : false
    const fb = isDark ? 'rgb(45,45,45)' : '#fafafa'
    const fBorder = isDark ? 'rgb(60,60,60)' : '#e8e8e8'
    const fText = isDark ? 'rgb(160,160,160)' : '#999'
    const fStrong = isDark ? 'rgb(180,180,180)' : '#888'
    const fHint = isDark ? 'rgb(120,120,120)' : '#bbb'

    let flexParent: HTMLElement | null = el
    while (flexParent && !flexParent.classList.contains('chat-assistant')) {
      flexParent = flexParent.parentElement
    }

    // 消息内部的滚动区（思考过程 / 工具结果 / 代码块）也要展开，否则截图里被截断
    const scrollers = Array.from(el.querySelectorAll<HTMLElement>('*')).filter(e => {
      const s = getComputedStyle(e)
      return /(auto|scroll)/.test(s.overflowY) || /(auto|scroll)/.test(s.overflowX)
    })

    save(el)
    scrollers.forEach(save)
    if (flexParent) {
      save(flexParent)
      for (const child of Array.from(flexParent.children)) {
        if (child !== el) save(child as HTMLElement)
      }
    }

    // 1) 解除 flex 与内部滚动约束
    if (flexParent) {
      flexParent.style.cssText += 'display:block !important;height:auto !important;min-height:0 !important;'
      for (const child of Array.from(flexParent.children)) {
        if (child !== el) (child as HTMLElement).style.cssText += 'display:none !important;'
      }
    }
    el.scrollTop = 0
    el.style.cssText += 'flex:none !important;overflow:visible !important;height:auto !important;padding:0 16px !important;'
    scrollers.forEach(e => { e.style.cssText += 'overflow:visible !important;max-height:none !important;' })

    // 2) 注入 header / spacer / footer
    header = document.createElement('div')
    header.style.cssText = 'display:flex;align-items:center;gap:12px;margin:0 -16px;padding:20px 24px 16px;border-bottom:1px solid rgba(255,255,255,0.1);background:linear-gradient(135deg,#1a1a2e 0%,#16213e 50%,#0f3460 100%);'
    header.innerHTML = `
      <img src="/brand/rs-mark.svg" width="36" height="36" alt="轮动策略" style="flex-shrink:0;" />
      <div>
        <div style="font-size:16px;font-weight:700;color:#fff;letter-spacing:0.5px;">轮动策略</div>
        <div style="font-size:11px;color:rgba(255,255,255,0.55);margin-top:2px;">A股板块轮动量化分析平台</div>
      </div>`

    spacer = document.createElement('div')
    spacer.style.height = '16px'

    footer = document.createElement('div')
    footer.style.cssText = `margin:0 -16px;padding:14px 24px 16px;border-top:1px solid ${fBorder};background:${fb};font-size:11px;color:${fText};line-height:1.6;`
    footer.innerHTML = `
      <div style="color:${fHint};font-size:10px;margin-bottom:4px;">&#9888; 风险提示</div>
      <div>以上内容由 AI 模型生成，仅供参考，<strong style="color:${fStrong};">不构成任何投资建议</strong>。投资有风险，入市需谨慎。历史数据和回测结果不代表未来收益，请结合自身风险承受能力独立判断。</div>`

    el.prepend(header)
    header.after(spacer)
    el.appendChild(footer)

    // 3) 等图片和字体就绪，避免移动端截出空白 logo
    await Promise.all([
      ...(document.fonts ? [document.fonts.ready] : []),
      ...Array.from(el.querySelectorAll('img')).map(img =>
        img.complete ? Promise.resolve() : new Promise<void>(r => { img.onload = () => r(); img.onerror = () => r() })
      ),
    ])

    // 4) 截取；移动端降低 scale 以免超出 canvas 面积上限
    const canvas = await html2canvas(el, {
      scale: isMobile.value ? 1.5 : 2,
      useCORS: true,
      backgroundColor: bgColor,
    })
    const blob = await new Promise<Blob | null>(r => canvas.toBlob(r, 'image/png'))
    if (!blob) throw new Error('浏览器未能生成图片')

    // 5) 移动端直接下载：剪贴板 API 在 HTTP/移动浏览器不可用，且异步后已丢失用户手势
    if (!isMobile.value && navigator.clipboard?.write && typeof ClipboardItem !== 'undefined') {
      try {
        await navigator.clipboard.write([new ClipboardItem({ 'image/png': blob })])
        ElMessage.success('已复制到剪贴板')
        return
      } catch { /* 退回下载 */ }
    }
    downloadBlob(blob, `chat_${currentConvId.value.slice(-8)}.png`)
    ElMessage.success('图片已下载')
  } catch (e) {
    ElMessage.error(`生成图片失败：${(e as Error)?.message || '未知错误'}`)
  } finally {
    header?.remove()
    spacer?.remove()
    footer?.remove()
    for (const s of saved) s.el.style.cssText = s.style
  }
}

async function exportChat() {
  try {
    const content = await aiApi.exportConversation(currentConvId.value, 'markdown')
    if (typeof content !== 'string') throw new Error('导出内容格式异常')
    const conv = conversations.value.find(c => c.id === currentConvId.value)
    downloadBlob(new Blob([content], { type: 'text/markdown;charset=utf-8' }), `${conv?.title || '对话'}.md`)
    ElMessage.success('导出成功')
  } catch (e) {
    ElMessage.error(`导出失败：${(e as Error)?.message || '未知错误'}`)
  }
}

async function deleteChat() {
  try {
    await ElMessageBox.confirm('确定删除此对话？', '提示', { type: 'warning' })
    await aiApi.deleteConversation(currentConvId.value)
    ElMessage.success('对话已删除')
    currentConvId.value = ''
    currentMessages.value = []
    sessionStorage.removeItem(STATE_KEY)
    await loadConversations()
  } catch {}
}

function renderMarkdown(text: string): string {
  return md.render(text)
}

function formatToolResult(result: string): string {
  try {
    const obj = JSON.parse(result)
    return JSON.stringify(obj, null, 2)
  } catch {
    return result
  }
}

async function scrollToBottom() {
  await nextTick()
  if (messagesRef.value) {
    messagesRef.value.scrollTop = messagesRef.value.scrollHeight
  }
}
</script>

<style lang="scss" scoped>
.chat-assistant {
  /* 白底容器，消息正文无背景；用户提问用主题色气泡，其余靠留白分层 */
  display: flex; flex-direction: column; height: 100%; background: var(--bg-surface);

  /* 顶部栏：标题与图标同行，去掉分割线靠留白分层 */
  .assistant-header {
    display: flex; align-items: center; justify-content: space-between;
    padding: 16px 16px 12px;
    flex-shrink: 0;

    .header-title {
      display: flex; align-items: center; gap: 6px;
      flex: 1; min-width: 0;
      font-size: 15px; font-weight: 600; color: var(--text-primary);
      .header-title-text { overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
    }
    .header-actions { display: flex; align-items: center; gap: 4px; }
    .header-icon {
      display: inline-flex; align-items: center; justify-content: center;
      width: 36px; height: 36px; padding: 0;
      border: none; border-radius: 10px;
      background: transparent; color: var(--text-secondary);
      cursor: pointer;
      transition: background var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);
      .hdr-icon { display: block; width: 20px; height: 20px; }
      &:hover { background: var(--bg-secondary); color: var(--accent-primary-text); }
      &:disabled { opacity: .5; cursor: not-allowed; }
    }
    .back-icon { margin-right: 2px; }
  }

  /* 历史加载骨架：复用 EP 底层骨架变量，避免普通 div 取不到 .el-skeleton 上的颜色 */
  .messages-skeleton {
    flex: 1; overflow: hidden; padding: 16px;
    display: flex; flex-direction: column; gap: 16px;
    .skeleton-row { display: flex; flex-direction: column; gap: 8px; }
    .skeleton-bubble, .skeleton-line {
      border-radius: 6px;
      background: linear-gradient(
        90deg,
        var(--el-fill-color) 25%,
        var(--el-fill-color-darker) 37%,
        var(--el-fill-color) 63%
      );
      background-size: 400% 100%;
      animation: el-skeleton-loading 1.4s ease infinite;
    }
    .skeleton-bubble { width: 42%; height: 40px; border-radius: 14px; }
    .skeleton-line { width: 100%; height: 14px; }
    .skeleton-line.short { width: 62%; }
    .skeleton-bubble.short { width: 28%; }
  }

  .chat-messages {
    flex: 1; overflow-y: auto; padding: 16px;

    /* 雪球风格欢迎页：大标题 + 灰色提示 + 浅灰圆角问题卡片（无边框） */
    .welcome {
      text-align: left; padding: 24px 4px;
      .welcome-icon { display: none; }
      .welcome-text {
        font-size: 22px; font-weight: 700; color: var(--accent-primary-text);
        margin-bottom: 6px;
      }
      .welcome-hint {
        font-size: var(--m-fs-sub); color: var(--text-tertiary);
        margin-bottom: 18px; line-height: 1.5;
      }
      .quick-questions {
        display: flex; flex-direction: column; gap: 10px;
        .quick-q-card {
          display: flex; align-items: center; width: 100%;
          min-height: 44px; padding: 12px 14px;
          text-align: left; white-space: normal; line-height: 1.5;
          background: var(--bg-secondary);
          border: none; border-radius: 12px;
          color: var(--text-primary);
          font-size: var(--m-fs-body);
          font-family: inherit;
          cursor: pointer;
          .quick-q-icon { flex-shrink: 0; margin-right: 10px; }
          .quick-q-text { flex: 1; text-align: left; }
          &:hover { background: var(--accent-primary-light); color: var(--accent-primary-text); }
          &:disabled { opacity: .6; cursor: not-allowed; }
        }
      }
    }

    .message {
      display: flex; margin-bottom: 16px;
      &.assistant { width: 100%; }
      &.user { justify-content: flex-end; }
      .content {
        display: flex; flex-direction: column; min-width: 0;
        &.user { max-width: 80%; align-items: flex-end; }
        &.assistant { width: 100%; max-width: 100%; align-items: stretch; gap: 6px; }
        .user-text {
          padding: 11px 15px;
          background: var(--accent-primary); color: var(--text-inverse);
          border-radius: 16px 16px 4px 16px;
          font-size: 14px; line-height: 1.6; white-space: pre-wrap;
        }
        .md-body {
          padding: 0; background: transparent;
          font-size: 14px; line-height: 1.7; word-break: break-word; max-width: 100%;
          color: var(--text-primary);
          :deep(p) { margin: 0 0 8px 0; &:last-child { margin-bottom: 0; } }
          :deep(h1), :deep(h2), :deep(h3) { margin: 12px 0 6px 0; font-weight: 600; }
          :deep(code) { background: var(--bg-elevated); padding: 1px 4px; border-radius: 3px; font-size: 13px; }
          :deep(pre) { background: #1e1e1e; color: #d4d4d4; padding: 10px 14px; border-radius: 6px; overflow-x: auto; margin: 8px 0; code { background: none; padding: 0; color: inherit; } }
          :deep(table) {
            border-collapse: collapse; margin: 8px 0; font-size: 13px;
            display: block; overflow-x: auto; max-width: 100%;
            th, td {
              border: 1px solid var(--border-primary); padding: 6px 10px;
              text-align: left; white-space: nowrap;
            }
            th {
              background: var(--bg-elevated); font-weight: 600;
              border-bottom: 2px solid var(--border-primary);
            }
            tr:hover td { background: var(--bg-secondary); }
          }
          :deep(a) { color: var(--accent-primary); }
        }
        .meta { font-size: 11px; color: var(--text-tertiary); margin-top: 4px; }
      }
    }

    .thinking-block {
      margin-bottom: 8px; border-radius: 10px; overflow: hidden;
      background: transparent;
      .thinking-header {
        display: flex; align-items: center; gap: 6px;
        padding: 8px 0; cursor: pointer;
        font-size: 12px; color: var(--text-tertiary);
        &:hover { color: var(--text-secondary); }
      }
      .thinking-content {
        padding: 8px 0 10px; font-size: 12px; color: var(--text-secondary);
        line-height: 1.6; white-space: pre-wrap; max-height: 200px; overflow-y: auto;
      }
      &.expanded .thinking-header { color: var(--text-secondary); }
    }

    .tool-call-block {
      margin-bottom: 8px; padding: 10px 0;
      border-radius: 10px; background: transparent;

      .tool-call-summary {
        display: flex; align-items: center; gap: 6px;
        width: 100%; padding: 0;
        border: none; background: transparent;
        font-size: var(--m-fs-tiny, 11px); font-weight: 600; font-family: inherit;
        color: var(--text-tertiary); cursor: pointer;
        .tool-fold-icon {
          transition: transform var(--dur-fast) var(--ease);
          &.expanded { transform: rotate(90deg); }
        }
        .tool-fold-hint { margin-left: auto; font-weight: 400; }
      }
      .tool-call-timeline {
        margin-top: 8px;
        position: relative; padding-left: 16px;
        &::before {
          content: ''; position: absolute; left: 3px; top: 8px; bottom: 8px;
          width: 1px; background: var(--border-primary);
        }
      }
      .tool-call-step {
        position: relative; padding-bottom: 10px;
        &:last-child { padding-bottom: 0; }
        .timeline-dot {
          position: absolute; left: -16px; top: 9px;
          width: 7px; height: 7px; border-radius: 50%;
          background: var(--accent-primary);
          box-shadow: 0 0 0 2px var(--bg-surface);
        }
      }
      .tool-call-header {
        display: flex; align-items: center; gap: 8px;
        font-size: 12px; color: var(--text-secondary);
        .tool-seq {
          flex-shrink: 0; min-width: 16px; height: 16px;
          display: inline-flex; align-items: center; justify-content: center;
          border-radius: 50%; background: var(--accent-primary-light);
          color: var(--accent-primary-text); font-size: 10px;
        }
        .tool-name { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
        .tool-status {
          flex-shrink: 0; font-size: 11px; color: var(--text-tertiary);
          &.pending { color: var(--accent-primary-text); }
        }
      }
      .tool-call-loading {
        padding: 6px 0 2px; font-size: 12px; color: var(--text-tertiary); font-style: italic;
      }
      .tool-call-result {
        padding: 6px 0 0;
        pre { margin: 0; font-size: 11px; color: var(--text-tertiary); white-space: pre-wrap; word-break: break-all; max-height: 150px; overflow-y: auto; }
      }
    }

    .thinking-spinner { animation: spin 1s linear infinite; }
    @keyframes spin { from { transform: rotate(0deg); } to { transform: rotate(360deg); } }

    .typing {
      display: flex; gap: 4px; padding: 12px 0; background: transparent; border-radius: 14px;
      span { width: 6px; height: 6px; background: var(--text-tertiary); border-radius: 50%; animation: typing 1.4s infinite;
        &:nth-child(2) { animation-delay: 0.2s; }
        &:nth-child(3) { animation-delay: 0.4s; }
      }
    }
  }

  .quick-actions {
    display: flex; gap: 8px; padding: 6px 12px 4px;
    overflow-x: auto;
    scrollbar-width: none;
    -ms-overflow-style: none;
    &::-webkit-scrollbar { display: none; }
    .action-tag {
      cursor: pointer; white-space: nowrap;
      height: auto; padding: 7px 12px;
      color: var(--text-secondary);
      background: var(--bg-secondary);
      border: none;
      border-radius: 10px;
      &:hover { background: var(--accent-primary-light); color: var(--accent-primary-text); }
      &.disabled { opacity: 0.5; pointer-events: none; }
    }
  }

  /* 输入框整块作为浅灰卡片，模型下拉与发送图标并列在卡片底部 */
  .chat-input {
    margin: 0 12px 14px;
    padding: 10px 10px 8px;
    display: flex; flex-direction: column; gap: 6px;
    background: var(--bg-secondary);
    border-radius: 14px;

    :deep(.el-textarea__inner) {
      resize: none;
      border: none; box-shadow: none;
      background: transparent;
      padding: 0;
    }
    .input-actions {
      display: flex; align-items: center; justify-content: space-between; gap: 8px;
    }
    .model-trigger {
      display: inline-flex; align-items: center; gap: 4px;
      max-width: calc(100% - 40px);
      height: 28px; padding: 0 10px;
      border: none; border-radius: 8px;
      background: var(--bg-surface); color: var(--text-secondary);
      font-size: var(--m-fs-tiny, 11px); font-family: inherit; cursor: pointer;
      transition: color var(--dur-fast) var(--ease);
      .model-trigger-name {
        min-width: 0; overflow: hidden; text-overflow: ellipsis; white-space: nowrap;
      }
      &:hover { color: var(--accent-primary-text); }
      &:disabled { opacity: .5; cursor: not-allowed; }
    }
    .send-btn {
      width: 32px; height: 32px; margin: 0; flex-shrink: 0;
      background: var(--accent-primary); border-color: var(--accent-primary); color: #fff;
      &:hover, &:focus { background: var(--accent-primary-hover); border-color: var(--accent-primary-hover); }
      &.is-disabled { background: var(--bg-hover); border-color: transparent; color: var(--text-tertiary); }
      &.stop-btn { background: var(--bg-hover); border-color: transparent; color: var(--text-secondary); }
    }
  }
}

@media (max-width: 480px) {
  .content { max-width: 90% !important; }
  .content.assistant { width: 100%; max-width: 100% !important; }
}

@keyframes typing {
  0%, 60%, 100% { transform: translateY(0); }
  30% { transform: translateY(-4px); }
}
</style>

<!-- 弹层挂在 body 下，scoped 样式不生效；用专属类名限定作用域 -->
<style lang="scss">
.model-popover,
.history-popover {
  &.el-popper {
    padding: 8px;
    background: var(--bg-surface);
    border: 1px solid var(--border-primary);
    border-radius: 12px;
    box-shadow: var(--shadow-modal);
  }
  .el-popper__arrow::before {
    background: var(--bg-surface) !important;
    border-color: var(--border-primary) !important;
  }

  .model-group + .model-group { margin-top: 6px; }
  .model-group-title,
  .history-title {
    padding: 6px 8px 4px;
    font-size: var(--m-fs-tiny, 11px); font-weight: 600;
    color: var(--text-tertiary);
  }
  .model-option,
  .history-item {
    display: flex; align-items: center; justify-content: space-between; gap: 8px;
    width: 100%; padding: 8px 10px;
    border: none; border-radius: 8px;
    background: transparent; color: var(--text-primary);
    font-size: var(--m-fs-body); font-family: inherit; text-align: left;
    cursor: pointer;
    &:hover { background: var(--bg-secondary); }
    &.active { background: var(--accent-primary-light); color: var(--accent-primary-text); }
  }
  .model-option-label,
  .history-item-title { flex: 1; overflow: hidden; text-overflow: ellipsis; white-space: nowrap; }
  .model-option-desc,
  .history-item-count { flex-shrink: 0; font-size: var(--m-fs-tiny, 11px); color: var(--text-tertiary); }
  .model-empty,
  .history-empty {
    padding: 14px 8px; text-align: center;
    font-size: var(--m-fs-tiny, 11px); color: var(--text-tertiary);
  }
  .history-footer {
    display: flex; gap: 4px; margin-top: 8px;
    button {
      flex: 1; padding: 6px 4px;
      border: none; border-radius: 8px;
      background: var(--bg-secondary); color: var(--text-secondary);
      font-size: var(--m-fs-tiny, 11px); font-family: inherit; cursor: pointer;
      &:hover { color: var(--accent-primary-text); }
      &:disabled { opacity: .5; cursor: not-allowed; }
    }
  }
}
</style>
