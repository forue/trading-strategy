<template>
  <div class="dashboard">
    <div class="dashboard-grid">
      <!-- Heatmap -->
      <div class="page-card heatmap-card">
        <div class="card-header">
          <span class="card-title">板块资金流向热力图</span>
          <el-radio-group v-model="heatmapPeriod" size="small">
            <el-radio-button value="5d">5日</el-radio-button>
            <el-radio-button value="10d">10日</el-radio-button>
            <el-radio-button value="20d">20日</el-radio-button>
          </el-radio-group>
        </div>
        <div v-if="strategySwitching || heatmapLoading" class="chart-skeleton heatmap-skeleton-block"></div>
        <v-chart v-else :option="heatmapOption" class="heatmap-chart" autoresize />
      </div>

      <!-- Calendar：首页中心点，点击日期就地联动信号卡与 AI 分析卡 -->
      <div class="page-card calendar-card">
        <div class="card-header calendar-header">
          <span class="card-title">策略信号日历</span>
          <span v-if="isWeekView" class="calendar-month-label">{{ calendarWeekMonthLabel }}</span>
          <span v-if="selectedDate" class="calendar-selected-hint">已选 {{ selectedDate }}，信号与 AI 分析已联动</span>
          <div class="calendar-controls">
            <el-button v-if="bp.isMobile.value" class="calendar-view-toggle" size="small" :title="isWeekView ? '展开月视图' : '收起为周视图'" @click="toggleCalendarView">
              <el-icon><ArrowDown v-if="isWeekView" /><ArrowUp v-else /></el-icon>
            </el-button>
            <el-date-picker v-if="!bp.isMobile.value" v-model="calendarMonth" type="month" placeholder="选择月份" size="small" value-format="YYYY-MM" class="calendar-picker" :editable="false" />
            <el-button v-if="!calendarHasToday" class="calendar-today-btn" size="small" title="回到今天" @click="goToday">今</el-button>
          </div>
        </div>
        <div v-if="strategySwitching" class="chart-skeleton calendar-skeleton-block" :class="{ 'calendar-week-mode': isWeekView }"></div>
        <div v-else class="calendar-chart-wrap" :class="{ 'calendar-week-mode': isWeekView, dragging: calendarDragging }"
          @touchstart.passive="onCalendarTouchStart" @touchmove.passive="onCalendarTouchMove" @touchend.passive="onCalendarTouchEnd">
          <div class="calendar-chart-inner" :style="{ transform: `translateX(${calendarDragX}px)` }">
            <v-chart :option="calendarOption" class="calendar-chart" autoresize @click="handleCalendarClick" />
          </div>
          <div v-if="bp.isMobile.value" class="calendar-swipe-hint">{{ isWeekView ? '左右滑动切换周' : '左右滑动切换月' }}</div>
        </div>
      </div>

      <!-- Today's Signals / 选中日期信号（点击日历就地联动） -->
      <div class="page-card signals-card">
        <div class="card-header">
          <span class="card-title">{{ signalCardTitle }}</span>
          <el-button v-if="selectedDate" size="small" link type="primary" @click="goToday">返回今日</el-button>
        </div>
        <!-- 日历状态提示（空仓/清仓/建仓/持仓稳定）就地显示 -->
        <div v-if="selectedDate" class="signal-status-hint">
          <el-alert
            :type="selectedDateIsEmpty ? 'info' : selectedDateIsClear ? 'warning' : 'success'"
            :closable="false"
            show-icon
            :title="selectedDateStatusTitle"
            :description="selectedDateStatusDesc"
          />
        </div>
        <div v-if="strategySwitching" class="signal-list">
          <el-skeleton :rows="bp.isMobile.value ? 1 : 3" animated />
        </div>
        <div v-else class="signal-list">
          <div v-for="signal in displaySignals" :key="signal.id || signal.sector_code" class="signal-item">
            <div class="signal-top">
              <span class="sector-name">{{ signal.sector_name }}</span>
              <span class="signal-direction" :class="signal.direction === 'BUY' ? 'signal-buy' : 'signal-sell'">
                {{ signal.direction === 'BUY' ? '买入' : '卖出' }}
              </span>
            </div>
            <div class="signal-meta">
              <router-link
                v-if="signal.etf_code"
                :to="{ path: '/data-replay', query: { mode: 'bySector', sector: signal.sector_code, date: signalDateOf(signal) } }"
                class="meta-tag meta-tag-link"
                :title="`查看 ${signal.etf_name || signal.etf_code} 的 K 线回放`"
              >{{ signal.etf_code }} {{ signal.etf_name }}</router-link>
              <span>评分 {{ signal.score?.toFixed(2) }}</span>
              <span>仓位 {{ ((signal.position_ratio || 0) * 100).toFixed(1) }}%</span>
              <span v-if="selectedDate" class="date-tag">{{ selectedDate }}</span>
            </div>
          </div>
          <div v-if="displaySignals.length === 0" class="signal-empty">
            <template v-if="bp.isMobile.value">
              <el-icon :size="16"><Bell /></el-icon>
              <span>{{ selectedDate ? '该日无持仓信号' : '今日暂无信号' }}</span>
              <span v-if="!selectedDate" class="empty-hint">市场可能转弱，详见 AI 分析</span>
            </template>
            <template v-else>
              <el-icon :size="36" color="var(--text-tertiary)"><Bell /></el-icon>
              <p>{{ selectedDate ? '该日无持仓信号' : '今日暂无信号' }}</p>
            </template>
          </div>
        </div>
      </div>
    </div>

    <!-- AI Panels：signalDate 与历史分析快照由日历选择驱动 -->
    <div class="dashboard-grid" style="margin-top: 0">
      <AiAnalysisPanel
        :strategy-type="currentStrategy"
        :signal-date="selectedDate || undefined"
        :analyses-override="selectedDate ? selectedAnalysis : undefined"
        :external-loading="strategySwitching || (selectedDate ? analysisLoading : false)"
      />
      <RiskAlertPanel ref="riskPanel" />
    </div>
  </div>
</template>

<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted, watch } from 'vue'
import { ElMessage } from 'element-plus'
import { ArrowDown, ArrowUp } from '@element-plus/icons-vue'

import VChart from 'vue-echarts'
import { use } from 'echarts/core'
import { HeatmapChart, ScatterChart } from 'echarts/charts'
import { GridComponent, TooltipComponent, VisualMapComponent, CalendarComponent, LegendComponent } from 'echarts/components'
import { CanvasRenderer } from 'echarts/renderers'
import dayjs from 'dayjs'
import { signalApi } from '@/api/signal'
import { settingsApi } from '@/api/settings'
import { aiApi } from '@/api/ai'
import AiAnalysisPanel from '@/components/AiAnalysisPanel.vue'
import RiskAlertPanel from '@/components/RiskAlertPanel.vue'
import { useThemeStore } from '@/stores/theme'
import { useStrategyStore } from '@/stores/strategy'
import { useBreakpoint } from '@/composables/useBreakpoint'
import { useTradeCalendar } from '@/composables/useTradeCalendar'
import { CAL_DATE_FONT, calendarItemStyle, calendarLabelBase, calendarSurfaceColor, calendarCellPalette } from '@/utils/calendarStyle'
import { storeToRefs } from 'pinia'
import type { TradeSignal } from '@/api/signal'

const bp = useBreakpoint()
const { ensureTradeDates, isTradeDay } = useTradeCalendar()

use([HeatmapChart, ScatterChart, GridComponent, TooltipComponent, VisualMapComponent, CalendarComponent, LegendComponent, CanvasRenderer])

const themeStore = useThemeStore()

// 全局策略：与头部选择器、其他页面共用同一状态
const strategyStore = useStrategyStore()
const { currentStrategy } = storeToRefs(strategyStore)

const heatmapPeriod = ref('5d')
const calendarMonth = ref(dayjs().format('YYYY-MM'))
// 日历视图：移动端默认周视图，可手动展开到月视图；桌面端固定月视图
const calendarViewMode = ref<'week' | 'month'>('week')
const isWeekView = computed(() => bp.isMobile.value && calendarViewMode.value === 'week')
// 周视图锚点：当前展示周内的任意一天；翻周时按 7 天平移
const calendarWeekAnchor = ref(dayjs().format('YYYY-MM-DD'))

/** 当前日历显示范围：移动端周视图 7 格（周日~周六），月视图固定 6 周 42 格 */
const calendarRangeInfo = computed(() => {
  if (isWeekView.value) {
    const anchor = dayjs(calendarWeekAnchor.value)
    const start = anchor.subtract(anchor.day(), 'day')
    const end = start.add(6, 'day')
    return {
      start, end, days: 7,
      months: [...new Set([start.format('YYYY-MM'), end.format('YYYY-MM')])],
    }
  }
  const firstOfMonth = dayjs(calendarMonth.value + '-01')
  const start = firstOfMonth.subtract(firstOfMonth.day(), 'day')
  const end = start.add(41, 'day')
  return {
    start, end, days: 42,
    months: [...new Set([start.format('YYYY-MM'), end.format('YYYY-MM'), calendarMonth.value])],
  }
})

const calendarHasToday = computed(() => {
  const today = dayjs().format('YYYY-MM-DD')
  return today >= calendarRangeInfo.value.start.format('YYYY-MM-DD')
    && today <= calendarRangeInfo.value.end.format('YYYY-MM-DD')
})
// 周视图跨月周以锚点所在月为准显示"YYYY年M月"
const calendarWeekMonthLabel = computed(() => dayjs(calendarWeekAnchor.value).format('YYYY年M月'))

const todaySignals = ref<TradeSignal[]>([])

const heatmapRawData = ref<any[]>([])
const sectorNames = ref<string[]>([])

const heatmapOption = computed(() => {
  const sectors = sectorNames.value.length > 0 ? sectorNames.value : [
    '银行', '非银金融', '食品饮料', '医药生物', '电子', '计算机',
    '传媒', '通信', '电气设备', '化工', '有色金属', '采掘',
  ]
  const heatmapSectorCount = bp.isMobile.value ? 8 : bp.isTablet.value ? 10 : 12
  const displaySectors = sectors.slice(0, heatmapSectorCount)

  // Detect theme for text colors
  const isDark = themeStore.mode === 'dark'
  const textColor = isDark ? '#9da1b0' : '#5a5f6e'
  const axisLabelColor = isDark ? '#646878' : '#9499a6'

  return {
    tooltip: {
      // 手机端没有 hover：改点击触发，并用 confine 把提示框限制在图内，避免盖住标题或溢出屏幕
      position: 'top',
      confine: true,
      triggerOn: bp.isMobile.value ? 'click' : 'mousemove|click',
      enterable: false,
      textStyle: { fontSize: bp.isMobile.value ? 11 : 12 },
      extraCssText: 'max-width:220px;white-space:normal;line-height:1.5;',
      formatter: (p: any) => {
        const sector = displaySectors[p.value[0]]
        const metrics = ['资金强度', '资金斜率', '相对强弱']
        return `${sector} - ${metrics[p.value[1]]}: ${p.value[2]?.toFixed(2)}`
      },
    },
    // 手机端纵向空间紧张：压缩标题/色阶占位，把高度留给格子本身
    // left 从 62 收到 26：纵轴 4 字标签改成竖排后横向只占一个字的宽度
    grid: bp.isMobile.value
      ? { top: 26, bottom: 40, left: 26, right: 8 }
      : { top: 40, bottom: 48, left: 80, right: 20 },
    // 两个 xAxis：第 1/3/5 列标签在图表下方，第 2/4/6 列标签在图表上方，均水平不旋转
    xAxis: [
      {
        type: 'category',
        data: displaySectors,
        position: 'bottom',
        axisLabel: {
          rotate: 0,
          fontSize: bp.isMobile.value ? 9 : 11,
          color: axisLabelColor,
          interval: 0,
          formatter: (value: string, index: number) => {
            if (index % 2 !== 0) return ''
            return bp.isMobile.value && value.length > 4 ? value.slice(0, 4) + '…' : value
          },
        },
      },
      {
        type: 'category',
        data: displaySectors,
        position: 'top',
        axisLabel: {
          rotate: 0,
          fontSize: bp.isMobile.value ? 9 : 11,
          color: axisLabelColor,
          interval: 0,
          formatter: (value: string, index: number) => {
            if (index % 2 === 0) return ''
            return bp.isMobile.value && value.length > 4 ? value.slice(0, 4) + '…' : value
          },
        },
      },
    ],
    yAxis: {
      type: 'category',
      data: ['资金强度', '资金斜率', '相对强弱'],
      // 手机端隐藏轴名：轴名会占用本就紧张的横向空间并压到格子上
      name: bp.isMobile.value ? '' : '热度排行指标',
      nameLocation: 'end',
      nameGap: 20,
      nameTextStyle: { fontSize: 12, fontWeight: 'bold', color: textColor },
      axisLabel: {
        fontSize: bp.isMobile.value ? 9 : 11,
        color: axisLabelColor,
        // 手机端 4 字标签横排要吃 50 多像素，格子上方本来就窄：改竖排，一字一行
        formatter: (v: string) => (bp.isMobile.value ? v.split('').join('\n') : v),
        lineHeight: bp.isMobile.value ? 10 : 14,
        margin: bp.isMobile.value ? 4 : 8,
      },
    },
    visualMap: {
      min: -3, max: 3, calculable: !bp.isMobile.value, orient: 'horizontal', left: 'center', bottom: 0,
      itemWidth: bp.isMobile.value ? 8 : 20,
      itemHeight: bp.isMobile.value ? 100 : 140,
      // 平滑发散色阶：蓝(流出/弱) → 中性灰(0) → 红(流入/强)，避免突兀的棕黄过渡
      inRange: {
        color: isDark
          ? ['#2E5A8C', '#3D72A6', '#5A90BC', '#7CABC9', '#4A5560', '#A86B61', '#AE5846', '#B64635', '#B03E2E']
          : ['#537DB4', '#7FA3CC', '#ACC5DF', '#D7E3EE', '#EDEFF1', '#F3D5CB', '#EDB29E', '#E28A6E', '#D86247'],
      },
      text: ['强', '弱'],
      textStyle: { color: textColor, fontSize: bp.isMobile.value ? 9 : 12 },
    },
    series: [{
      type: 'heatmap',
      data: buildHeatmapData(displaySectors),
      label: {
        show: true,
        fontFamily: CAL_DATE_FONT,
        fontWeight: 700,
        fontSize: bp.isMobile.value ? 10 : 12,
        // 深色模式强制白字并加轻微阴影：否则 ECharts 按底色自动切黑字，浅蓝格上会参差
        ...(isDark ? { color: '#FFFFFF', textShadowColor: 'rgba(0,0,0,0.55)', textShadowBlur: 3 } : {}),
        formatter: (p: any) => p.value[2]?.toFixed(1),
      },
      emphasis: { itemStyle: { shadowBlur: 10, shadowColor: 'rgba(0,0,0,0.3)' } },
    }],
  }
})

function buildHeatmapData(sectors: string[]): any[] {
  if (heatmapRawData.value.length > 0) {
    const sectorMap = new Map<string, any>()
    for (const item of heatmapRawData.value) sectorMap.set(item.sector_name, item)
    const rawStrength: number[] = [], rawSlope: number[] = []
    sectors.forEach(name => {
      const item = sectorMap.get(name)
      if (item) {
        rawStrength.push(item.main_net_inflow / 1e8)
        rawSlope.push(item.index_change_pct)
      }
    })
    const normalize = (val: number, arr: number[]): number => {
      if (arr.length === 0) return 0
      const maxAbs = Math.max(...arr.map(Math.abs), 0.01)
      return +(val / maxAbs * 3).toFixed(2)
    }
    const avgChange = rawSlope.length > 0 ? rawSlope.reduce((a, b) => a + b, 0) / rawSlope.length : 0
    const data: any[] = []
    sectors.forEach((name, xi) => {
      const item = sectorMap.get(name)
      if (item) {
        data.push([xi, 0, normalize(item.main_net_inflow / 1e8, rawStrength)])
        data.push([xi, 1, normalize(item.index_change_pct, rawSlope)])
        data.push([xi, 2, normalize(item.index_change_pct - avgChange, rawSlope)])
      } else {
        data.push([xi, 0, 0], [xi, 1, 0], [xi, 2, 0])
      }
    })
    return data
  }
  return []
}

const heatmapLoading = ref(false)
async function loadHeatmapData() {
  const seq = ++dashboardRequestSeq
  heatmapLoading.value = true
  try {
    // 一次请求拿回区间聚合结果：原来按交易日逐日串行拉取，20 日要发 15 个请求
    const data = await settingsApi.getReplayHeatmap(parseInt(heatmapPeriod.value))
    if (seq !== dashboardRequestSeq || dashboardDisposed) return
    const sectors = data?.sectors || []
    heatmapRawData.value = sectors
    sectorNames.value = sectors.map(s => s.sector_name)
  } catch {
    if (seq !== dashboardRequestSeq || dashboardDisposed) return
    heatmapRawData.value = []; sectorNames.value = []
    ElMessage.warning('热力图数据加载失败')
  }
  finally { if (seq === dashboardRequestSeq) heatmapLoading.value = false }
}

watch(heatmapPeriod, () => loadHeatmapData())

const calendarRealData = ref<any[]>([])
// 上个月数据仅用于月初判定"前一个交易日"，不参与本月渲染
const calendarPrevMonthData = ref<any[]>([])

// 空仓标记：后端 /signals/calendar 对"已计算但空仓"的日期输出
// direction=EMPTY / is_empty_position=true 的标记记录
function isEmptyPositionSignal(sig: any): boolean {
  return sig?.is_empty_position === true || sig?.direction === 'EMPTY'
}

// 持仓不变标记：后端 /signals/calendar 对"已计算、无新信号但维持持仓"的日期输出
// direction=HELD / is_held_position=true，用于判定"稳"
function isHeldPositionSignal(sig: any): boolean {
  return sig?.is_held_position === true || sig?.direction === 'HELD'
}

// 清仓信号：卖出且理由含"清仓"（如"市场不景气，空仓清仓"）
function isClearSignal(sig: any): boolean {
  return sig?.direction === 'SELL' && String(sig?.reason || '').includes('清仓')
}

type CalendarDayStatus = 'empty' | 'clear' | 'build' | 'rebalance' | 'stable'

const CALENDAR_STATUS_LABEL: Record<CalendarDayStatus, string> = {
  empty: '空仓', clear: '清仓', build: '建仓', rebalance: '调仓', stable: '持仓稳定',
}

/** HTML 转义：tooltip 插值必须过此函数，防止后端文本携带 HTML/脚本（H8） */
function esc(value: unknown): string {
  return String(value ?? '')
    .replace(/&/g, '&amp;')
    .replace(/</g, '&lt;')
    .replace(/>/g, '&gt;')
    .replace(/"/g, '&quot;')
    .replace(/'/g, '&#39;')
}

const CALENDAR_STATUS_BADGE: Record<CalendarDayStatus, string> = {
  empty: '空', clear: '清', build: '建', rebalance: '调', stable: '稳',
}

/** 按日期索引所有信号（含上月），供状态判定查询前一个交易日 */
const calendarRecordsByDate = computed<Record<string, any[]>>(() => {
  const map: Record<string, any[]> = {}
  for (const sig of [...calendarRealData.value, ...calendarPrevMonthData.value]) {
    const d = sig.signal_date || sig.created_at?.substring(0, 10)
    if (!d) continue
    if (!map[d]) map[d] = []
    map[d].push(sig)
  }
  return map
})

/**
 * 取 date 的上一个有信号的交易日：跳过周末/节假日，也跳过没有任何信号或状态记录的交易日。
 *
 * 日历中间的空白格表示"未计算/数据缺失"，不是空仓。若把它当作空仓参与对比，
 * 会把"有仓 → 清仓"误判成"空 → 建"，还会让流转链在两个有信号日之间断掉，
 * 出现连续两个"建"。因此必须向前找到最近一个真正有记录的交易日。
 */
function previousRecordedDay(date: string, allRecords: Record<string, any[]>): string {
  let d = dayjs(date).subtract(1, 'day')
  for (let i = 0; i < 30; i++) {
    const ds = d.format('YYYY-MM-DD')
    if (isTradeDay(ds) && (allRecords[ds]?.length ?? 0) > 0) return ds
    d = d.subtract(1, 'day')
  }
  return ''
}

/**
 * 当日执行信号后的有效持仓指纹：板块 + 仓位（顺序无关）。
 * - 有 BUY/SELL 信号：持仓为买入的板块与仓位（SELL 表示卖出/清仓，执行后不再持有）
 * - HELD 标记（无新信号但维持持仓）：继承上一个交易日的有效持仓
 * - EMPTY 标记或无记录：空仓，返回空串
 */
function effectivePosition(date: string, allRecords: Record<string, any[]>, depth = 0): string {
  if (depth > 15) return ''
  const records = allRecords[date] || []
  const trades = records.filter(sig =>
    !isEmptyPositionSignal(sig) && !isHeldPositionSignal(sig) && sig.direction !== 'HELD'
  )
  if (trades.length > 0) {
    return trades
      .filter(sig => sig.direction === 'BUY')
      .map(sig => `${sig.sector_code}|${Number(sig.position_ratio || 0).toFixed(4)}`)
      .sort()
      .join(';')
  }
  if (records.some(isHeldPositionSignal)) {
    return effectivePosition(previousRecordedDay(date, allRecords), allRecords, depth + 1)
  }
  return ''
}

/**
 * 五状态判定：与"最近一个有记录的交易日"比较执行信号后的有效持仓。
 *
 * 关键：日历中的空白格是"未计算/数据缺失"，不是空仓，必须跳过（previousRecordedDay），
 * 否则流转链断裂，会出现"有仓→清仓"被判成"空→空"，以及连续两个"建"。
 *
 * 判定顺序：
 * 1. 当天生成清仓卖出信号 → 清（无论是否还有买入，清仓是明确的离场动作）
 * 2. 两天均空仓 → 空
 * 3. 前一天空仓、今天有持仓 → 建
 * 4. 前一天有持仓、今天空仓 → 清
 * 5. 持仓（板块+仓位）一致 → 稳
 * 6. 其余 → 调
 */
function classifyCalendarDay(date: string, allRecords: Record<string, any[]>): CalendarDayStatus {
  const prevDate = previousRecordedDay(date, allRecords)
  const prevPos = effectivePosition(prevDate, allRecords)
  const todayPos = effectivePosition(date, allRecords)
  const todaySignals = (allRecords[date] || []).filter(sig =>
    !isEmptyPositionSignal(sig) && !isHeldPositionSignal(sig) && sig.direction !== 'HELD'
  )

  // 清仓信号优先：全为 SELL 且理由含"清仓"时，effectivePosition 因无 BUY 会返回空，
  // 若放到"两天均空仓"之后判断就会被误判成"空"。
  if (todaySignals.length > 0 && todaySignals.every(isClearSignal)) return 'clear'
  if (!prevPos && !todayPos) return 'empty'
  if (!prevPos) return 'build'
  if (!todayPos) return 'clear'
  return prevPos === todayPos ? 'stable' : 'rebalance'
}

const calendarOption = computed(() => {
  const allRecords = calendarRecordsByDate.value
  const { start: rangeStart, end: rangeEnd, days: cellCount } = calendarRangeInfo.value
  const rangeStartStr = rangeStart.format('YYYY-MM-DD')
  const rangeEndStr = rangeEnd.format('YYYY-MM-DD')
  const inRange = (date: string) => date >= rangeStartStr && date <= rangeEndStr
  const dateSignalsMap: Record<string, any[]> = {}
  const emptyDateMap: Record<string, string> = {}
  for (const [date, records] of Object.entries(allRecords)) {
    for (const sig of records) {
      // EMPTY / HELD 都是状态标记，不是真实交易信号，不进入明细列表
      if (isHeldPositionSignal(sig) || sig.direction === 'HELD') continue
      if (isEmptyPositionSignal(sig)) {
        if (inRange(date)) emptyDateMap[date] = String(sig.reason || '当日空仓，无持仓信号')
        continue
      }
      if (!dateSignalsMap[date]) dateSignalsMap[date] = []
      dateSignalsMap[date].push(sig)
    }
  }
  const statusByDate: Record<string, CalendarDayStatus> = {}
  for (const date of Object.keys(allRecords)) {
    if (!inRange(date)) continue
    if (!isTradeDay(date)) continue
    statusByDate[date] = classifyCalendarDay(date, allRecords)
  }
  const calData = Object.entries(dateSignalsMap).map(([date, signals]) => [date, signals.length])
  // 周日为一周起点；周视图 7 格，月视图固定 6 周 42 格
  const calRange: [string, string] = [rangeStartStr, rangeEndStr]
  const filledData: any[] = []
  const emptyDates: string[] = []
  const clearDates: string[] = []
  const buildDates: string[] = []
  const stableDates: string[] = []
  const outsideDates: string[] = []
  const closedDates: string[] = []
  const futureDates: string[] = []
  const todayStr = dayjs().format('YYYY-MM-DD')
  for (let i = 0; i < cellCount; i++) {
    const d = rangeStart.add(i, 'day').format('YYYY-MM-DD')
    // 月视图把非本月格子标灰；周视图整周都在范围内，无 outside
    if (!isWeekView.value && !d.startsWith(calendarMonth.value)) { outsideDates.push(d); continue }
    const status = statusByDate[d]
    if (status === 'empty') { emptyDates.push(d); continue }
    if (status === 'clear') { clearDates.push(d); continue }
    if (status === 'build') { buildDates.push(d); continue }
    if (status === 'stable') { stableDates.push(d); continue }
    // 未来日期：休市日照常显示「休」角标（用休市灰格），交易日置灰无角标，两者都不可点
    if (d > todayStr) {
      if (!isTradeDay(d)) closedDates.push(d)
      else futureDates.push(d)
      continue
    }
    const existing = calData.find(item => item[0] === d)
    if (existing) filledData.push(existing)
    // 真实交易日历判定：休市日单独渲染，避免与「交易日无信号」混成一片灰格
    else if (!isTradeDay(d)) closedDates.push(d)
    // 已过去的交易日也要有格子，否则月中会出现一块空白（如 30 号）
    else filledData.push([d, 0])
  }
  const cellRich: Record<string, string> = {
    休: 'rest', 空: 'empty', 清: 'clear', 建: 'build', 调: 'rebalance', 稳: 'stable',
  }
  const cellLabel = (badge?: string) => (p: any) => {
    const date = Array.isArray(p.data) ? p.data[0] : p.data?.value?.[0]
    const day = date ? String(Number(String(date).slice(-2))) : ''
    if (!badge) return day
    return `${day}\n{${cellRich[badge] || 'rebalance'}|${badge}}`
  }
  const signalLabel = (p: any) => {
    const date = Array.isArray(p.data) ? p.data[0] : p.data?.value?.[0]
    const status = statusByDate[date]
    return status ? cellLabel(CALENDAR_STATUS_BADGE[status])(p) : cellLabel()(p)
  }
  const isDark = themeStore.mode === 'dark'
  const mobile = bp.isMobile.value
  const cellStyle = calendarItemStyle(isDark, mobile)
  // 三档底色与文字色走共用 palette，和盈亏日历保持同一套观感
  const palette = calendarCellPalette(isDark)
  const calTextColor = palette.axisText
  const calEmptyColor = palette.neutral
  const calClosedColor = palette.closed
  const calOutsideColor = palette.outside
  // 五种业务状态：空=蓝、调=绿（visualMap）、清=橙红、建=紫、稳=青
  const calEmptyPositionColor = isDark ? '#2b4a7d' : '#a0cfff'
  const calClearColor = isDark ? '#7a3324' : '#f4a99a'
  const calBuildColor = isDark ? '#4c3d7a' : '#c4b5fd'
  const calStableColor = isDark ? '#164e63' : '#a5f3fc'
  const labelBase = calendarLabelBase(isDark, mobile, {
    rest: { color: palette.closedSub },
    empty: { color: isDark ? '#dbeafe' : '#1d4ed8' },
    rebalance: { color: isDark ? '#bbf7d0' : '#166534' },
    clear: { color: isDark ? '#fee2e2' : '#9a3412' },
    build: { color: isDark ? '#ede9fe' : '#5b21b6' },
    stable: { color: isDark ? '#cffafe' : '#155e75' },
  })
  return {
    tooltip: {
      // 移动端点击格子就地联动信号卡与 AI 面板，不再弹 tooltip；桌面端保留
      show: !bp.isMobile.value,
      confine: true,
      triggerOn: 'mousemove|click',
      enterable: false,
      textStyle: { fontSize: bp.isMobile.value ? 11 : 12 },
      extraCssText: 'max-width:240px;white-space:normal;line-height:1.5;',
      formatter: (p: any) => {
        const date = esc(p.data[0])
        if (!inRange(String(p.data[0]))) return `${date}<br/>${isWeekView.value ? '非本周' : '非本月'}`
        if (closedDates.includes(p.data[0])) return `${date}<br/>休市`
        if (String(p.data[0]) > dayjs().format('YYYY-MM-DD')) return `${date}<br/>未来交易日`
        const count = p.data[1]
        const status = statusByDate[p.data[0]]
        if (status === 'empty') {
          return `${date}: 空仓<br/>${esc(emptyDateMap[p.data[0]] || '当日未生成持仓信号')}`
        }
        if (status) {
          // 前一天有信号、今天空仓也算"清"：此时无当日信号可列，说明是自然空仓
          if (!dateSignalsMap[p.data[0]]) {
            return `${date}: 清仓<br/>前一交易日有持仓，当日无新信号（持仓已离场）`
          }
          const signals = dateSignalsMap[p.data[0]]
          const details = signals.slice(0, 5).map((s: any) =>
            `<br/>${esc(s.sector_name)} - ${isClearSignal(s) ? '清仓' : s.direction === 'BUY' ? '买入' : '卖出'}`
          ).join('')
          const more = signals.length > 5 ? `<br/>...还有${signals.length - 5}个信号` : ''
          return `${date}: ${CALENDAR_STATUS_LABEL[status]} · ${count}个信号${details}${more}`
        }
        return `${date}: ${count}个信号`
      },
    },
    // 周视图只有一行，色阶占空间且无意义；月视图保留色阶
    visualMap: {
      show: !isWeekView.value,
      // 仅作用于真实的信号数量系列，空仓标记系列不参与着色
      seriesIndex: 0,
      min: 0, max: 10, orient: 'horizontal', left: 'center', bottom: 0,
      itemWidth: bp.isMobile.value ? 8 : 20,
      itemHeight: bp.isMobile.value ? 80 : 140,
      inRange: { color: [calEmptyColor, '#9be9a8', '#40c463', '#30a14e', '#216e39'] },
      textStyle: { color: calTextColor, fontSize: bp.isMobile.value ? 9 : 12 },
    },
    calendar: {
      // 周视图单行格子居中，月视图顶部留星期标签
      top: isWeekView.value ? 24 : 30, left: 12, right: 12, range: calRange,
      // vertical = 七天横向排成 7 列、周向下排；horizontal 是 6 列周视图，格子会被拉宽
      orient: 'vertical',
      // 周视图格子更大更好点；月视图按屏宽固定行高
      cellSize: ['auto', isWeekView.value ? 52 : mobile ? 36 : bp.isTablet.value ? 34 : 44],
      // 底层格子必须与卡片同色：否则圆角缺口会露出中性色，在格子交叉处形成杂色斑点
      itemStyle: { ...cellStyle, color: calendarSurfaceColor(isDark) },
      splitLine: { show: false },
      yearLabel: { show: false },
      dayLabel: {
        firstDay: 0, nameMap: ['日', '一', '二', '三', '四', '五', '六'],
        color: calTextColor, margin: mobile ? 8 : 10, fontSize: mobile ? 10 : 12,
      },
      monthLabel: { show: false },
    },
    series: [
      {
        // 调仓日 / 交易日无信号：颜色由 visualMap 决定，日期下方标「调」
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: filledData,
        // 每个系列都必须显式带 itemStyle，否则会走 ECharts 默认样式，圆角和间隙与其他系列不一致
        itemStyle: { ...cellStyle },
        emphasis: { disabled: true },
        label: { ...labelBase, color: palette.neutralDate, formatter: signalLabel },
      },
      {
        // 空仓日：固定蓝色，区别于"未计算/无数据"的灰色底
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: emptyDates.map(d => [d, 0]),
        itemStyle: { ...cellStyle, color: calEmptyPositionColor },
        emphasis: { disabled: true },
        label: { ...labelBase, color: isDark ? '#dbeafe' : '#1d4ed8', formatter: cellLabel('空') },
      },
      {
        // 清仓日：全部持仓卖出离场，橙红色区别于普通调仓
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: clearDates.map(d => [d, 0]),
        itemStyle: { ...cellStyle, color: calClearColor },
        emphasis: { disabled: true },
        label: { ...labelBase, color: isDark ? '#fee2e2' : '#9a3412', formatter: cellLabel('清') },
      },
      {
        // 建仓日：前一天空仓、当天有信号，紫色
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: buildDates.map(d => [d, 0]),
        itemStyle: { ...cellStyle, color: calBuildColor },
        emphasis: { disabled: true },
        label: { ...labelBase, color: isDark ? '#ede9fe' : '#5b21b6', formatter: cellLabel('建') },
      },
      {
        // 持仓稳定：与上一交易日信号（板块/方向/仓位）完全一致，青色
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: stableDates.map(d => [d, 0]),
        itemStyle: { ...cellStyle, color: calStableColor },
        emphasis: { disabled: true },
        label: { ...labelBase, color: isDark ? '#cffafe' : '#155e75', formatter: cellLabel('稳') },
      },
      {
        // 休市日：真实交易日历判定，非交易日标「休」
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: closedDates.map(d => [d, 0]),
        itemStyle: { ...cellStyle, color: calClosedColor },
        emphasis: { disabled: true },
        label: { ...labelBase, color: palette.closedDate, formatter: cellLabel('休') },
      },
      {
        // 非本月：单独一个系列，visualMap 的 seriesIndex 只作用于 0，这里不会被染色
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: outsideDates.map(d => [d, 0]),
        itemStyle: { ...cellStyle, color: calOutsideColor },
        emphasis: { disabled: true },
        label: { ...labelBase, color: palette.outsideDate, formatter: cellLabel() },
      },
      {
        // 未来交易日：与「非本月」同款最淡灰，但无角标，视觉上明确不可点
        type: 'heatmap',
        coordinateSystem: 'calendar',
        data: futureDates.map(d => [d, 0]),
        itemStyle: { ...cellStyle, color: calOutsideColor },
        emphasis: { disabled: true },
        label: { ...labelBase, color: palette.outsideDate, formatter: cellLabel() },
      },
    ],
  }
})

const selectedDate = ref('')
const selectedDateSignals = ref<any[]>([])
const selectedDateEmptyReason = ref('')
const selectedAnalysis = ref<any[]>([])
const analysisLoading = ref(false)
// 切换策略时四个区块同时进入骨架态，避免旧数据错位闪烁
const strategySwitching = ref(false)

// 日历选中后，信号卡就地显示该日数据；未选中时显示今日信号
const displaySignals = computed<TradeSignal[]>(() =>
  selectedDate.value ? selectedDateSignals.value : todaySignals.value
)
const signalCardTitle = computed(() =>
  selectedDate.value ? `${selectedDate.value} 策略信号` : '今日策略信号'
)
function clearSelectedDate() {
  selectedDate.value = ''
  selectedDateSignals.value = []
  selectedAnalysis.value = []
}

/** 回到今天：清除非当日信号并把日历视图复位到今天所在周/月 */
function goToday() {
  clearSelectedDate()
  const today = dayjs()
  if (isWeekView.value) calendarWeekAnchor.value = today.format('YYYY-MM-DD')
  else calendarMonth.value = today.format('YYYY-MM')
}

/** 移动端周/月视图切换：周视图锚点保留选中日期，月视图切到锚点所在月 */
function toggleCalendarView() {
  calendarViewMode.value = calendarViewMode.value === 'week' ? 'month' : 'week'
  if (calendarViewMode.value === 'month') {
    calendarMonth.value = dayjs(calendarWeekAnchor.value).format('YYYY-MM')
  } else {
    calendarWeekAnchor.value = selectedDate.value || dayjs().format('YYYY-MM-DD')
  }
}

/** 横向滑动翻页：touchmove 实时跟手，touchend 达阈值则翻页并回弹 */
const calendarDragX = ref(0)
const calendarDragging = ref(false)
let calendarTouchStartX = 0
let calendarTouchStartY = 0

function onCalendarTouchStart(e: TouchEvent) {
  calendarTouchStartX = e.touches[0]?.clientX ?? 0
  calendarTouchStartY = e.touches[0]?.clientY ?? 0
  calendarDragging.value = false
}
function onCalendarTouchMove(e: TouchEvent) {
  if (!bp.isMobile.value) return
  const dx = (e.touches[0]?.clientX ?? 0) - calendarTouchStartX
  const dy = (e.touches[0]?.clientY ?? 0) - calendarTouchStartY
  // 纵向滚动优先：一旦纵向位移更大就不接管，避免干扰页面滚动
  if (Math.abs(dy) > Math.abs(dx)) return
  calendarDragging.value = true
  // 跟手位移带阻尼，最多偏移卡片宽度的 40%
  const maxDrag = 150
  calendarDragX.value = Math.max(-maxDrag, Math.min(maxDrag, dx))
}
function onCalendarTouchEnd(e: TouchEvent) {
  if (!bp.isMobile.value) return
  const dx = (e.changedTouches[0]?.clientX ?? 0) - calendarTouchStartX
  const dy = (e.changedTouches[0]?.clientY ?? 0) - calendarTouchStartY
  // 松手即回弹；达到阈值才翻页
  calendarDragX.value = 0
  calendarDragging.value = false
  if (Math.abs(dx) < 40 || Math.abs(dx) < Math.abs(dy) * 1.2) return
  const delta = dx < 0 ? 1 : -1
  if (isWeekView.value) {
    calendarWeekAnchor.value = dayjs(calendarWeekAnchor.value).add(delta * 7, 'day').format('YYYY-MM-DD')
  } else {
    calendarMonth.value = dayjs(calendarMonth.value + '-01').add(delta, 'month').format('YYYY-MM')
  }
}
// 历史信号（日历联动）可能没有 signal_date，用当前选中日期兜底
function signalDateOf(signal: any): string {
  return signal?.signal_date || selectedDate.value || dayjs().format('YYYY-MM-DD')
}

// 日历 badge 与信号卡状态提示共用同一套状态判定，避免两处口径不一致
const selectedDateStatus = computed<CalendarDayStatus>(() =>
  selectedDate.value ? classifyCalendarDay(selectedDate.value, calendarRecordsByDate.value) : 'empty'
)
const selectedDateIsEmpty = computed(() => selectedDateStatus.value === 'empty')
const selectedDateIsClear = computed(() => selectedDateStatus.value === 'clear')
const selectedDateIsBuild = computed(() => selectedDateStatus.value === 'build')
const selectedDateIsStable = computed(() => selectedDateStatus.value === 'stable')
const selectedDateClearReason = computed(() => {
  const first = selectedDateSignals.value.find(isClearSignal)
  return String(first?.reason || '').replace(/^[^:]*:\s*/, '')
})
const selectedDateStatusTitle = computed(() => {
  switch (selectedDateStatus.value) {
    case 'empty': return '该交易日空仓'
    case 'clear': return '已清仓'
    case 'build': return '已建仓'
    case 'rebalance': return '持仓调整'
    case 'stable': return '持仓稳定'
    default: return ''
  }
})
const selectedDateStatusDesc = computed(() => {
  switch (selectedDateStatus.value) {
    case 'empty': return selectedDateEmptyReason.value || '当日未生成任何持仓信号（可能为市场转弱触发空仓，或信号已重新计算）。'
    case 'clear': return selectedDateSignals.value.length === 0
      ? '前一交易日有持仓，当日无新信号，持仓已离场'
      : `当日信号为清仓卖出，持仓已全部离场（${selectedDateClearReason.value}）`
    case 'build': return `前一交易日空仓，当日新增持仓（${selectedDateSignals.value[0]?.reason || ''}）`
    case 'rebalance': return '与上一交易日相比，持仓板块、方向或仓位发生调整'
    case 'stable': return '与上一交易日的板块、方向与仓位完全一致，未发生调仓'
    default: return ''
  }
})
async function handleCalendarClick(params: any) {
  if (params.data) {
    const date = params.data[0]
    // 月视图非本月格子只作边界提示；周视图整周都在范围内
    const { start, end } = calendarRangeInfo.value
    const dateStr = String(date)
    if (dateStr < start.format('YYYY-MM-DD') || dateStr > end.format('YYYY-MM-DD')) return
    // 未来交易日、休市日均不可点击（休市日可能带"休"角标，点开也是空信号）
    if (dateStr > dayjs().format('YYYY-MM-DD')) return
    if (!isTradeDay(dateStr)) return
    selectedDate.value = date
    const dayRecords = calendarRealData.value.filter((sig: any) => {
      const d = sig.signal_date || sig.created_at?.substring(0, 10)
      return d === date
    })
    // 空仓 / 持仓不变标记单独提取，避免作为一条"信号"出现在明细表中
    const emptyMarker = dayRecords.find(isEmptyPositionSignal)
    selectedDateEmptyReason.value = emptyMarker
      ? String(emptyMarker.reason || '当日空仓，无持仓信号')
      : ''
    selectedDateSignals.value = dayRecords.filter((sig: any) =>
      !isEmptyPositionSignal(sig) && !isHeldPositionSignal(sig) && sig.direction !== 'HELD'
    )
    // 获取AI分析
    analysisLoading.value = true
    selectedAnalysis.value = []
    try {
      const res = await aiApi.getAnalysisHistory(currentStrategy.value, date, date)
      if (res?.history?.length > 0) {
        selectedAnalysis.value = res.history[0].analyses || []
      }
    } catch { /* ignore */ }
    analysisLoading.value = false
    // 不弹框：数据已写入 selectedDateSignals / selectedAnalysis，
    // 信号卡与 AI 分析卡通过 computed / props 就地联动展示。
  }
}

// M27：页面级请求序号，所有异步加载共用；切页/切策略后旧响应一律丢弃
let dashboardRequestSeq = 0
let dashboardDisposed = false

onMounted(async () => {
  const seq = ++dashboardRequestSeq
  try {
    const signals = await signalApi.getTodaySignals(currentStrategy.value)
    if (seq !== dashboardRequestSeq || dashboardDisposed) return
    todaySignals.value = signals
  } catch { /* empty */ }
  loadHeatmapData()
  loadCalendarData()
})

onUnmounted(() => { dashboardDisposed = true })

// 切换策略/月份时，先发出的请求可能后返回并覆盖新视图的数据，
// 用序号保证只有最后一次请求的结果能写入。
let calendarRequestSeq = 0

async function loadCalendarData() {
  ensureTradeDates()
  const seq = ++calendarRequestSeq
  // 月视图只取当月 + 前月（前月仅用于前一交易日状态对比）；
  // 周视图按当前周的日期范围取所有涉及月份（跨月周可能取到两个月）。
  const months = isWeekView.value
    ? calendarRangeInfo.value.months
    : [calendarMonth.value]
  const prevMonth = dayjs(months[0] + '-01').subtract(1, 'month').format('YYYY-MM')
  const loadMonths = [...new Set([...months, prevMonth])]
  try {
    const results = await Promise.all(
      loadMonths.map(month => signalApi.getSignalCalendar({ strategyType: currentStrategy.value, month }))
    )
    if (seq !== calendarRequestSeq) return
    const byMonth: Record<string, any[]> = {}
    loadMonths.forEach((month, i) => {
      byMonth[month] = Array.isArray(results[i]) ? results[i] : []
    })
    // 空数组表示当前策略/月份没有信号，必须清空旧数据：
    // 否则上一次加载的空仓标记会永久停留在日历上，无法区分是否已刷新。
    calendarRealData.value = months.flatMap(month => byMonth[month] || [])
    calendarPrevMonthData.value = byMonth[prevMonth] || []
  } catch {
    if (seq !== calendarRequestSeq) return
    calendarRealData.value = []
    calendarPrevMonthData.value = []
  }
}

watch(currentStrategy, async () => {
  // 四个区块同时进入骨架态：热力图、信号卡、日历、AI 面板
  // 切换策略时清除旧选中日期，避免历史日期数据挂到新策略上造成错位
  strategySwitching.value = true
  clearSelectedDate()
  // loadHeatmapData 内部递增 dashboardRequestSeq：先等它启动并拿到最新序号
  const heatmapPromise = loadHeatmapData()
  const seq = dashboardRequestSeq
  loadCalendarData()
  try {
    const signals = await signalApi.getTodaySignals(currentStrategy.value)
    if (seq === dashboardRequestSeq && !dashboardDisposed) todaySignals.value = signals
  } catch { /* empty */ }
  await heatmapPromise
  if (seq === dashboardRequestSeq) strategySwitching.value = false
})
// 周视图翻周/切视图时，只要需要加载的月份集合变化就重新取数
watch(
  () => (isWeekView.value ? calendarRangeInfo.value.months.join(',') : calendarMonth.value),
  () => loadCalendarData()
)
</script>

<style lang="scss" scoped>
.dashboard-grid {
  display: grid;
  grid-template-columns: 1.4fr 1fr;
  gap: 32px;
  margin-bottom: 48px;

  /* 桌面：热力图 + 信号卡并排第一行，日历整行第二行 */
  .heatmap-card { grid-column: 1; grid-row: 1; }
  .signals-card { grid-column: 2; grid-row: 1; }
  .calendar-card { grid-column: 1 / -1; grid-row: 2; }
}

.heatmap-card, .signals-card, .calendar-card { margin-bottom: 0; }

.calendar-header {
  flex-wrap: wrap; gap: 8px;
  .calendar-month-label {
    font-size: 13px; font-weight: 600; color: var(--text-secondary);
  }
}
.calendar-controls {
  margin-left: auto; display: flex; align-items: center; gap: 8px;
  .calendar-view-toggle { padding: 4px 8px; }
  .calendar-today-btn { padding: 4px 10px; font-weight: 600; }
}
.calendar-picker {
  max-width: 100%;
}
.calendar-chart-wrap {
  position: relative;
  overflow: hidden;
}
/* 跟手：拖动时禁用过渡实时跟随手指，松手后回弹带过渡 */
.calendar-chart-inner {
  transition: transform 0.25s var(--ease);
  will-change: transform;
}
.calendar-chart-wrap.dragging .calendar-chart-inner { transition: none; }
.calendar-chart {
  height: var(--chart-h-lg); width: 100%;
}
/* 周视图单行格子，容器与骨架都收矮，避免大片留白 */
.calendar-chart-wrap.calendar-week-mode .calendar-chart { height: 120px; }
.calendar-skeleton-block.calendar-week-mode { height: 120px; }
.calendar-swipe-hint {
  position: absolute; right: 12px; bottom: 2px;
  font-size: 11px; color: var(--text-tertiary);
  pointer-events: none;
}

.signal-list {
  max-height: 340px;
  overflow-y: auto;
}

.signal-item {
  padding: 12px 0;
  border-bottom: 1px solid var(--border-subtle);

  &:last-child { border-bottom: none; padding-bottom: 0; }
  &:first-child { padding-top: 0; }

  .signal-top {
    display: flex;
    justify-content: space-between;
    align-items: center;

    .sector-name {
      font-weight: 600;
      font-size: 14px;
      color: var(--text-primary);
    }

    .signal-direction {
      font-size: 12px;
      padding: 2px 10px;
      border-radius: 12px;
    }
  }

  .signal-meta {
    margin-top: 6px;
    display: flex;
    gap: 14px;
    font-size: 12px;
    color: var(--text-tertiary);
    align-items: center;

    .meta-tag {
      color: var(--accent-primary-text);
      font-weight: 500;
    }

    .meta-tag-link {
      display: inline-flex;
      align-items: center;
      gap: 3px;
      text-decoration: none;
      cursor: pointer;
      padding: 1px 6px;
      border-radius: 4px;
      background: var(--accent-primary-light);
      transition: background var(--dur-fast) var(--ease), color var(--dur-fast) var(--ease);

      /* 跳转指示图标：默认半透明，hover 时完全显现，避免下划线这种干扰视觉的提示 */
      &::after {
        content: '↗';
        font-size: 11px;
        line-height: 1;
        opacity: 0.55;
      }

      &:hover {
        color: var(--accent-primary-hover);
        background: var(--accent-primary-light);
        &::after { opacity: 1; }
      }

      &:focus-visible { outline: 2px solid var(--accent-primary); outline-offset: 2px; }
    }
  }
}

.signal-empty {
  display: flex;
  flex-direction: column;
  align-items: center;
  justify-content: center;
  padding: 40px 0;
  gap: 8px;

  p {
    margin: 0;
    color: var(--text-tertiary);
    font-size: 13px;
  }

  .empty-hint {
    color: var(--text-tertiary);
    font-size: var(--m-fs-tiny);
  }
}

.signal-status-hint {
  margin-bottom: 8px;
}

.calendar-selected-hint {
  /* 辅助提示文字：桌面走 S 档 11px，移动走 --m-fs-tiny；链接色用 --accent-primary-text */
  font-size: 11px;
  color: var(--accent-primary-text);
}

.date-tag {
  color: var(--text-secondary);
  font-family: var(--font-mono);
}

/* 骨架屏统一视觉：颜色引用 EP 的 --el-skeleton-color/--el-skeleton-to-color，
   动画用 EP 的 el-skeleton-loading 关键帧，与 el-skeleton 组件完全一致。
   图表骨架用普通 div 而非 el-skeleton-item，避免 EP 内部行盒造成 5~16px 高度偏差。 */
.signal-list :deep(.el-skeleton) {
  padding: 0;
  min-height: 320px;
}

.chart-skeleton {
  display: block;
  width: 100%;
  border-radius: 4px;
  /* 直接用 EP skeleton 的底层变量（--el-skeleton-color 定义在 .el-skeleton 上，普通 div 取不到） */
  background: linear-gradient(
    90deg,
    var(--el-fill-color) 25%,
    var(--el-fill-color-darker) 37%,
    var(--el-fill-color) 63%
  );
  background-size: 400% 100%;
  animation: el-skeleton-loading 1.4s ease infinite;
}
.heatmap-skeleton-block { height: var(--chart-h-lg); }
.calendar-skeleton-block { height: var(--chart-h-lg); }
@media (max-width: 768px) {
  .heatmap-skeleton-block { height: var(--chart-h-md); }
  .calendar-skeleton-block { height: var(--chart-h-md); }
}
@media (max-width: 480px) {
  .calendar-skeleton-block { height: 280px; }
  /* 移动端信号卡是紧凑空状态条（约 114px），骨架不能用桌面 320px */
  .signal-list :deep(.el-skeleton) { min-height: 58px; }
}

@media (max-width: 1024px) {
  .dashboard-grid {
    grid-template-columns: 1fr;
    /* 单列时按 DOM 顺序：热力图 → 日历 → 信号卡，点击日历联动不会推动日历本身造成抖动 */
    .heatmap-card, .signals-card, .calendar-card { grid-column: auto; grid-row: auto; }
  }
}

.heatmap-chart {
  height: var(--chart-h-lg);
  width: 100%;
}

@media (max-width: 768px) {
  .heatmap-chart { height: var(--chart-h-md); }
  .signal-list { max-height: 240px; }
  /* 34px 格子 × 6 行 = 204 + top 18 + 星期头 18 + 色阶 20 ≈ 260 */
  .calendar-chart { height: var(--chart-h-md); }
}

/* 手机端 36px 格子 × 6 行 = 216 + top 18 + 星期头 18 + 色阶 8 ≈ 260，留 20px 余量 */
@media (max-width: 480px) {
  .calendar-chart { height: 280px; }
}

/* 手机端：热力图沿用 ≤768 的 260px，信号列表改为不限高，卡片间距压缩到 8px */
@media (max-width: 480px) {
  .dashboard-grid { gap: 8px; margin-bottom: 8px; }
  .signal-list { max-height: none; }

  .signal-item {
    padding: 8px 0;

    .signal-top .sector-name { font-size: 12px; }
    .signal-top .signal-direction { font-size: 10px; padding: 1px 7px; }
    .signal-meta {
      margin-top: 4px;
      gap: 8px;
      font-size: 10px;
      flex-wrap: wrap;
    }
  }

  /* 移动端无信号：横向紧凑条，不再用大图标 + 空白占满整卡 */
  .signal-empty {
    flex-direction: row;
    justify-content: flex-start;
    flex-wrap: wrap;
    gap: 6px;
    padding: 10px 0;
    font-size: 12px;
    color: var(--text-secondary);
    line-height: 1.4;

    .el-icon { flex-shrink: 0; }
    .empty-hint { flex-basis: 100%; padding-left: 22px; }
    p { font-size: 12px; }
  }

  .signal-status-hint :deep(.el-alert__description) { font-size: var(--m-fs-tiny); }
  .calendar-selected-hint { flex-basis: 100%; font-size: var(--m-fs-tiny); }
  .signal-empty { font-size: var(--m-fs-body); }
  .signal-empty p { font-size: var(--m-fs-body); }
}

/* 周视图规则置于所有媒体查询之后，避免被 ≤768/≤480 的月视图高度覆盖 */
.calendar-chart-wrap.calendar-week-mode .calendar-chart,
.calendar-skeleton-block.calendar-week-mode { height: 120px; }
</style>
