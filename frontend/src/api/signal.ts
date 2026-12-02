import request from './request'

export interface TradeSignal {
  id: number
  signal_date: string
  strategy_type: 'AGGRESSIVE' | 'MODERATE' | 'CONSERVATIVE'
  sector_code: string
  sector_name: string
  etf_code: string | null
  etf_name: string | null
  // HELD 为后端合成标记（持仓不变日）：无新买卖信号但维持持仓
  direction: 'BUY' | 'SELL' | 'EMPTY' | 'HELD'
  position_ratio: number
  score: number
  // 信号生成时的参考价，后端可能缺省
  current_price?: number | null
  reason: string
  rank: number | null
  total_sectors: number | null
  created_at: string | null
}

export const signalApi = {
  getTodaySignals(strategyType: string): Promise<TradeSignal[]> {
    return request.get('/signals/today', { params: { strategy_type: strategyType } })
  },

  getSignalHistory(params: { strategyType: string; startDate: string; endDate: string }): Promise<TradeSignal[]> {
    return request.get('/signals/history', {
      params: {
        strategy_type: params.strategyType,
        start_date: params.startDate,
        end_date: params.endDate,
      }
    })
  },

  getSignalCalendar(params: { strategyType: string; month: string }): Promise<TradeSignal[]> {
    // 日历数据由策略服务生成（与 /calculate 写入的 Redis 键同源），
    // 通知服务只负责推送，其同名接口不保证与策略计算同口径。
    return request.get('/strategy/signals/calendar', {
      params: {
        strategy_type: params.strategyType,
        month: params.month,
      }
    })
  },
}
