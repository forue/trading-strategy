-- =============================================
-- A股轮动策略交易系统 - 数据库初始化脚本
-- =============================================

-- 用户表
CREATE TABLE IF NOT EXISTS users (
    id BIGSERIAL PRIMARY KEY,
    username VARCHAR(50) NOT NULL UNIQUE,
    password VARCHAR(255) NOT NULL,
    email VARCHAR(100),
    phone VARCHAR(20),
    role VARCHAR(20) NOT NULL DEFAULT 'USER',
    status VARCHAR(20) NOT NULL DEFAULT 'ACTIVE',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 页面访问权限表：角色 → 前端路由。缺行视为未授权，服务启动时按 RouteCatalog 补默认值
CREATE TABLE IF NOT EXISTS route_permissions (
    id BIGSERIAL PRIMARY KEY,
    role VARCHAR(20) NOT NULL,
    route_path VARCHAR(100) NOT NULL,
    allowed BOOLEAN NOT NULL DEFAULT FALSE,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_route_permission UNIQUE (role, route_path)
);

-- 高级功能配额表：角色 × 功能 → 每日次数上限（0 = 不限次，enabled = false 表示不开放）
CREATE TABLE IF NOT EXISTS feature_quotas (
    id BIGSERIAL PRIMARY KEY,
    feature_key VARCHAR(64) NOT NULL,
    role VARCHAR(20) NOT NULL,
    daily_limit INT NOT NULL DEFAULT 0,
    enabled BOOLEAN NOT NULL DEFAULT TRUE,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_feature_quota UNIQUE (feature_key, role)
);

-- 策略配置表
CREATE TABLE IF NOT EXISTS strategy_configs (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    strategy_type VARCHAR(20) NOT NULL,  -- AGGRESSIVE / MODERATE / CONSERVATIVE
    name VARCHAR(100) NOT NULL,
    params JSONB NOT NULL DEFAULT '{}',
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 交易信号表：按账号隔离，同一账号同一天同板块同方向只留一条
CREATE TABLE IF NOT EXISTS trade_signals (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE CASCADE,  -- 归属账号，历史数据归管理员
    signal_date DATE NOT NULL,
    strategy_type VARCHAR(20) NOT NULL,
    sector_code VARCHAR(20) NOT NULL,
    sector_name VARCHAR(50) NOT NULL,
    etf_code VARCHAR(20),  -- 推荐 ETF 代码，信号详情与前端展示依赖此列
    etf_name VARCHAR(50),  -- 推荐 ETF 名称
    direction VARCHAR(10) NOT NULL,  -- BUY / SELL
    position_ratio DECIMAL(5,4) NOT NULL,  -- 建议仓位比例
    score DECIMAL(10,4),  -- 评分
    reason TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_trade_signals_user
        UNIQUE(user_id, signal_date, strategy_type, sector_code, direction)
);

-- 日级信号状态：空仓(EMPTY)/持仓不变(HOLD)日没有板块级信号行，
-- 必须单独持久化，否则 Redis 缓存过期后日历无法还原历史标记
CREATE TABLE IF NOT EXISTS signal_daily_status (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id) ON DELETE CASCADE,
    signal_date DATE NOT NULL,
    strategy_type VARCHAR(20) NOT NULL,
    position_status VARCHAR(10) NOT NULL,  -- EMPTY / HOLD
    market_regime VARCHAR(20),
    empty_reason TEXT,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_signal_daily_status UNIQUE(user_id, signal_date, strategy_type)
);
CREATE INDEX IF NOT EXISTS idx_signal_daily_status_query
    ON signal_daily_status (user_id, strategy_type, signal_date);

-- 信号收益评估表：信号后 N 个交易日的真实收益，用于复盘统计准确率/胜率
-- 由 strategy 服务在行情到位后回填，见 services/strategy/app/signal_tracker.py
CREATE TABLE IF NOT EXISTS signal_outcomes (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL DEFAULT 1 REFERENCES users(id) ON DELETE CASCADE,  -- 归属账号
    signal_date DATE NOT NULL,
    strategy_type VARCHAR(20) NOT NULL,
    sector_code VARCHAR(20) NOT NULL,
    direction VARCHAR(10) NOT NULL,
    horizon_days INT NOT NULL,  -- 评估窗口（交易日个数，取 1/3/5/10）
    end_date DATE NOT NULL,
    base_close DECIMAL(12,4) NOT NULL,
    end_close DECIMAL(12,4) NOT NULL,
    forward_return DECIMAL(10,6) NOT NULL,
    direction_return DECIMAL(10,6),  -- 方向收益（卖出取反）
    cost_rate DECIMAL(10,6),  -- 往返成本率
    net_return DECIMAL(10,6),  -- 扣成本后的净收益
    is_win BOOLEAN NOT NULL,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    CONSTRAINT uk_signal_outcomes_user
        UNIQUE(user_id, signal_date, strategy_type, sector_code, direction, horizon_days)
);

-- 持仓记录表
CREATE TABLE IF NOT EXISTS positions (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    strategy_type VARCHAR(20) NOT NULL,
    sector_code VARCHAR(20) NOT NULL,
    sector_name VARCHAR(50) NOT NULL,
    etf_code VARCHAR(20),  -- 实际交易标的（ETF 代码），收盘盯市按此回写最新价
    direction VARCHAR(10) NOT NULL DEFAULT 'BUY',
    quantity DECIMAL(15,4) NOT NULL,
    avg_price DECIMAL(10,4) NOT NULL,
    current_price DECIMAL(10,4),
    position_ratio DECIMAL(5,4) NOT NULL,
    opened_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    closed_at TIMESTAMP,
    status VARCHAR(20) NOT NULL DEFAULT 'OPEN'  -- OPEN / CLOSED
);

-- 交易记录表
CREATE TABLE IF NOT EXISTS trades (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    strategy_type VARCHAR(20) NOT NULL,
    sector_code VARCHAR(20) NOT NULL,
    sector_name VARCHAR(50) NOT NULL,
    position_id BIGINT,  -- 关联 positions(id)，便于开/平仓配对
    direction VARCHAR(10) NOT NULL,  -- BUY / SELL
    quantity DECIMAL(15,4) NOT NULL,
    price DECIMAL(10,4) NOT NULL,
    amount DECIMAL(15,4) NOT NULL,
    commission DECIMAL(10,4) NOT NULL DEFAULT 0,
    stamp_tax DECIMAL(10,4) NOT NULL DEFAULT 0,  -- 印花税（仅卖出）
    slippage DECIMAL(10,4) NOT NULL DEFAULT 0,
    signal_date DATE NOT NULL,
    traded_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 账户净值表
CREATE TABLE IF NOT EXISTS account_nav (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    nav_date DATE NOT NULL,
    total_assets DECIMAL(15,4) NOT NULL,
    cash DECIMAL(15,4) NOT NULL,
    market_value DECIMAL(15,4) NOT NULL,
    daily_return DECIMAL(8,6),
    cumulative_return DECIMAL(8,6),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(user_id, nav_date)
);

-- 银证转账表
CREATE TABLE IF NOT EXISTS bank_transfers (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    transfer_date DATE NOT NULL,
    direction VARCHAR(10) NOT NULL,
    amount DECIMAL(15,4) NOT NULL,
    remark VARCHAR(100),
    idempotency_key VARCHAR(64),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
-- 幂等约束（H5）：同一幂等键在库内唯一，重复提交由数据库兜底拒绝
CREATE UNIQUE INDEX IF NOT EXISTS uq_bank_transfers_idem ON bank_transfers(user_id, idempotency_key)
    WHERE idempotency_key IS NOT NULL;

-- 策略工坊：用户自定义策略、版本与运行记录
CREATE TABLE IF NOT EXISTS user_strategies (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    name VARCHAR(80) NOT NULL,
    scenario VARCHAR(20) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    condition_logic VARCHAR(4) NOT NULL DEFAULT 'AND',
    conditions JSONB NOT NULL DEFAULT '[]'::jsonb,
    actions JSONB NOT NULL DEFAULT '[]'::jsonb,
    risk JSONB NOT NULL DEFAULT '{}'::jsonb,
    is_public BOOLEAN NOT NULL DEFAULT FALSE,
    status VARCHAR(20) NOT NULL DEFAULT 'draft',
    version INT NOT NULL DEFAULT 1,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

CREATE TABLE IF NOT EXISTS user_strategy_versions (
    id BIGSERIAL PRIMARY KEY,
    strategy_id BIGINT NOT NULL REFERENCES user_strategies(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL,
    version INT NOT NULL,
    snapshot JSONB NOT NULL,
    change_note VARCHAR(200) NOT NULL DEFAULT '',
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(strategy_id, version)
);

CREATE TABLE IF NOT EXISTS user_strategy_runs (
    id BIGSERIAL PRIMARY KEY,
    strategy_id BIGINT NOT NULL REFERENCES user_strategies(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL,
    mode VARCHAR(16) NOT NULL,
    status VARCHAR(20) NOT NULL,
    result JSONB,
    error TEXT,
    started_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    finished_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 策略工坊：用户自建算法（可复用的触发条件组合）
CREATE TABLE IF NOT EXISTS user_workshop_algorithms (
    id BIGSERIAL PRIMARY KEY,
    user_id BIGINT NOT NULL REFERENCES users(id),
    name VARCHAR(80) NOT NULL,
    description TEXT NOT NULL DEFAULT '',
    conditions JSONB NOT NULL DEFAULT '[]'::jsonb,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    updated_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 策略工坊：公开策略点赞（同一账号对同一策略唯一）
CREATE TABLE IF NOT EXISTS user_strategy_likes (
    id BIGSERIAL PRIMARY KEY,
    strategy_id BIGINT NOT NULL REFERENCES user_strategies(id) ON DELETE CASCADE,
    user_id BIGINT NOT NULL REFERENCES users(id),
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
    UNIQUE(strategy_id, user_id)
);

-- 板块基础信息表
CREATE TABLE IF NOT EXISTS sectors (
    id BIGSERIAL PRIMARY KEY,
    sector_code VARCHAR(20) NOT NULL UNIQUE,
    sector_name VARCHAR(50) NOT NULL,
    industry_level VARCHAR(10) NOT NULL DEFAULT 'L1',  -- 申万行业级别
    is_active BOOLEAN NOT NULL DEFAULT TRUE,
    created_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);

-- 初始化管理员账号 (username: admin, password: admin123)
INSERT INTO users (username, password, email, role, status) VALUES
('admin', '$2a$10$rd4NHszixtQYCsFQHYL3PO/MXcUYRyFkcc0l8/ev6L7J3Y01bpJqm', 'admin@rotation.com', 'ADMIN', 'ACTIVE')
ON CONFLICT (username) DO NOTHING;

-- 初始化申万一级行业板块
INSERT INTO sectors (sector_code, sector_name) VALUES
('SW801010', '农林牧渔'), ('SW801020', '采掘'), ('SW801030', '化工'),
('SW801040', '钢铁'), ('SW801050', '有色金属'), ('SW801080', '电子'),
('SW801110', '家用电器'), ('SW801120', '食品饮料'), ('SW801130', '纺织服装'),
('SW801140', '轻工制造'), ('SW801150', '医药生物'), ('SW801160', '公用事业'),
('SW801170', '交通运输'), ('SW801180', '房地产'), ('SW801200', '商业贸易'),
('SW801210', '休闲服务'), ('SW801230', '综合'), ('SW801710', '建筑材料'),
('SW801720', '建筑装饰'), ('SW801730', '电气设备'), ('SW801740', '国防军工'),
('SW801750', '计算机'), ('SW801760', '传媒'), ('SW801770', '通信'),
('SW801780', '银行'), ('SW801790', '非银金融'), ('SW801880', '汽车'),
('SW801890', '机械设备')
ON CONFLICT (sector_code) DO NOTHING;

-- 初始化默认策略配置
INSERT INTO strategy_configs (user_id, strategy_type, name, params) VALUES
(1, 'AGGRESSIVE', '激进轮动策略', '{"top_n": 2, "max_position": 1.0, "hold_days": 3, "capital_pct": 0.5, "stop_loss": 0.05}'),
(1, 'MODERATE', '稳健轮动策略', '{"top_n": 3, "max_position": 0.5, "hold_days": 5, "capital_pct": 0.3, "stop_loss": 0.03}'),
(1, 'CONSERVATIVE', '保守轮动策略', '{"top_n": 5, "max_position": 0.3, "hold_days": 10, "capital_pct": 0.2, "stop_loss": 0.02, "valuation_pct_max": 50}')
ON CONFLICT DO NOTHING;

-- 创建索引
CREATE INDEX IF NOT EXISTS idx_trade_signals_date ON trade_signals(signal_date);
CREATE INDEX IF NOT EXISTS idx_trade_signals_strategy ON trade_signals(strategy_type);
CREATE INDEX IF NOT EXISTS idx_trade_signals_user ON trade_signals(user_id, signal_date);
CREATE INDEX IF NOT EXISTS idx_signal_outcomes_perf ON signal_outcomes(strategy_type, horizon_days, signal_date);
CREATE INDEX IF NOT EXISTS idx_signal_outcomes_user ON signal_outcomes(user_id, signal_date);
CREATE INDEX IF NOT EXISTS idx_positions_user ON positions(user_id, status);
CREATE INDEX IF NOT EXISTS idx_trades_user_date ON trades(user_id, traded_at);
CREATE INDEX IF NOT EXISTS idx_account_nav_user_date ON account_nav(user_id, nav_date);
CREATE INDEX IF NOT EXISTS idx_bank_transfers_user_date ON bank_transfers(user_id, transfer_date);
ALTER TABLE user_strategies ADD COLUMN IF NOT EXISTS condition_logic VARCHAR(4) NOT NULL DEFAULT 'AND';
CREATE INDEX IF NOT EXISTS idx_user_strategies_user ON user_strategies(user_id);
CREATE INDEX IF NOT EXISTS idx_user_strategies_public ON user_strategies(is_public) WHERE is_public;
CREATE INDEX IF NOT EXISTS idx_user_strategy_runs_user ON user_strategy_runs(user_id, started_at DESC);
CREATE INDEX IF NOT EXISTS idx_workshop_algorithms_user ON user_workshop_algorithms(user_id);
CREATE INDEX IF NOT EXISTS idx_strategy_likes_strategy ON user_strategy_likes(strategy_id);

-- 迁移（M14）：为已存在的表补外键与幂等唯一约束（CREATE TABLE IF NOT EXISTS 对旧表无效）。
-- 先清理可能存在的孤儿行，避免加约束失败；ON DELETE CASCADE 保证删号后不留脏数据。
DELETE FROM trade_signals WHERE user_id NOT IN (SELECT id FROM users);
DELETE FROM signal_daily_status WHERE user_id NOT IN (SELECT id FROM users);
DELETE FROM signal_outcomes WHERE user_id NOT IN (SELECT id FROM users);
DO $$
BEGIN
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_trade_signals_user') THEN
        ALTER TABLE trade_signals ADD CONSTRAINT fk_trade_signals_user
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_signal_daily_status_user') THEN
        ALTER TABLE signal_daily_status ADD CONSTRAINT fk_signal_daily_status_user
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;
    END IF;
    IF NOT EXISTS (SELECT 1 FROM pg_constraint WHERE conname = 'fk_signal_outcomes_user') THEN
        ALTER TABLE signal_outcomes ADD CONSTRAINT fk_signal_outcomes_user
            FOREIGN KEY (user_id) REFERENCES users(id) ON DELETE CASCADE;
    END IF;
END $$;
