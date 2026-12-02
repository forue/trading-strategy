"""默认参数常量：策略出厂配置与系统设置默认值。

从 main.py 抽出，main 中保留同名 re-export 以兼容既有引用。
"""
from .models import StrategyType, StrategyConfig, StrategyParams

# 默认策略配置 - 均衡参数
DEFAULT_CONFIGS = {
    StrategyType.AGGRESSIVE: StrategyConfig(
        id=1, strategy_type=StrategyType.AGGRESSIVE, name="激进轮动策略",
        params=StrategyParams(top_n=2, max_position=1.0, hold_days=10, capital_pct=0.7, stop_loss=0.08, commission_rate=0.0003, stamp_tax_rate=0.001, slippage_rate=0.001, min_score_threshold=1.5, score_gap_threshold=2.0, relative_score_gap_ratio=0.12, cooldown_days=6, keep_overlap=True, allow_empty=True, min_score_keep=2.5, market_bear_threshold=0.40, favorable_confirm_days=1,
            stop_loss_mode="trend_break", trend_confirm=True, trend_ma_days=60, ma_stop_loss=0.08),
    ),
    StrategyType.MODERATE: StrategyConfig(
        id=2, strategy_type=StrategyType.MODERATE, name="稳健轮动策略",
        params=StrategyParams(top_n=3, max_position=0.5, hold_days=5, capital_pct=0.6, stop_loss=0.10, commission_rate=0.0003, stamp_tax_rate=0.001, slippage_rate=0.001, min_score_threshold=2.0, score_gap_threshold=1.0, cooldown_days=2, keep_overlap=True, allow_empty=True, min_score_keep=3.0,
            stop_loss_mode="trend_break", trend_confirm=True, trend_ma_days=60, ma_stop_loss=0.08),
    ),
    StrategyType.CONSERVATIVE: StrategyConfig(
        id=3, strategy_type=StrategyType.CONSERVATIVE, name="保守轮动策略",
        params=StrategyParams(top_n=3, max_position=0.3, hold_days=10, capital_pct=0.6, stop_loss=0.08, valuation_pct_max=50, commission_rate=0.0003, stamp_tax_rate=0.001, slippage_rate=0.001, min_score_threshold=2.0, score_gap_threshold=1.0, cooldown_days=3, keep_overlap=True, allow_empty=True, min_score_keep=3.0,
            stop_loss_mode="trend_break", trend_confirm=True, trend_ma_days=60, ma_stop_loss=0.05),
    ),
}

# 出厂默认配置快照：供"恢复默认"使用，避免运行期配置被 Redis/接口修改后原始值丢失
DEFAULT_CONFIG_TEMPLATES = {
    st: cfg.model_copy(deep=True) for st, cfg in DEFAULT_CONFIGS.items()
}


def _default_configs() -> dict[StrategyType, StrategyConfig]:
    """返回一份全新的出厂配置（深拷贝，可安全修改）"""
    return {st: cfg.model_copy(deep=True) for st, cfg in DEFAULT_CONFIG_TEMPLATES.items()}


# 个人偏好（按用户保存）：实时推送开关与订阅的策略档位
USER_SETTINGS_KEYS = {"ws_push_enabled", "ws_push_strategy_types"}
# 系统级参数（全局一份，仅管理员可改）：数据源、缓存天数、调度时间
SYSTEM_SETTINGS_KEYS = {
    "data_source",
    "data_source_config",
    "cache_ttl_days",
    "scheduler_enabled",
    "scheduler_times",
}
ALLOWED_SETTINGS_KEYS = USER_SETTINGS_KEYS | SYSTEM_SETTINGS_KEYS

SETTINGS_DEFAULTS = {
    "ws_push_enabled": True,
    "ws_push_strategy_types": ["AGGRESSIVE", "MODERATE", "CONSERVATIVE"],
    "data_source": "akshare_ths",
    "data_source_config": {
        "name": "AkShare (同花顺)",
        "is_mock": False,
        "description": "AkShare同花顺数据源，提供真实K线和行业汇总数据",
    },
    "cache_ttl_days": 7,
    "scheduler_enabled": True,
    "scheduler_times": {
        "collect": "15:30",
        "calculate": "15:35",
        "north_bound": "16:00",
    },
}
