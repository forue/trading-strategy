"""因子分析路由（阶段2从 main.py 抽出）。

只依赖可直接 import 的模块级单例（influx_query/scoring_model）与标准库，
无 main.py 私有状态，直接独立挂载。路径 /factors/* 保持不变，函数体为原文精确搬移。
"""
import hashlib
import threading
from datetime import datetime, timedelta

from fastapi import APIRouter, HTTPException
from pydantic import BaseModel
from loguru import logger

from shared import success_response

from .models import StrategyType, StrategyParams, FactorAnalyzeRequest
from .influx_query import influx_query
from .scoring import scoring_model

router = APIRouter()

@router.post("/factors/analyze")
def analyze_factors(request: FactorAnalyzeRequest):
    """因子分析 - 计算单个板块的所有因子得分"""
    try:
        sector_code = request.sector_code
        strategy_type_str = request.strategy_type
        date = request.date

        if not sector_code:
            raise HTTPException(status_code=400, detail="必须提供 sector_code")

        try:
            strategy_type = StrategyType(strategy_type_str)
        except ValueError:
            raise HTTPException(status_code=400, detail=f"未知策略类型: {strategy_type_str}")

        # 查询板块数据（自动回退到最近有数据的日期）
        daily_data = None
        actual_date = date
        if date:
            daily_data = influx_query.query_daily_sectors(date, date)
            if not daily_data or date not in daily_data:
                daily_data = None

        if not daily_data:
            # 自动查找最近有数据的日期
            min_range, max_range = influx_query.get_available_date_range()
            if max_range:
                actual_date = max_range
                daily_data = influx_query.query_daily_sectors(actual_date, actual_date)

        if not daily_data or actual_date not in daily_data:
            raise HTTPException(status_code=404, detail="无可用数据，请先采集历史数据")

        sector_data = None
        for s in daily_data[actual_date]:
            if s.get("sector_code") == sector_code:
                sector_data = s
                break

        if not sector_data:
            raise HTTPException(status_code=404, detail=f"板块 {sector_code} 无数据")

        # 查询历史数据（用于技术指标计算）
        start_date = (datetime.strptime(actual_date, "%Y-%m-%d") - timedelta(days=60)).strftime("%Y-%m-%d")
        history_data = influx_query.query_sector_history(sector_code, start_date, actual_date)
        if history_data:
            sector_data["_history"] = history_data

        from .combiner import DEFAULT_WEIGHTS

        abs_score, _val_score, category_detail, engine_fallback, factor_results = scoring_model._calculate_composite_score(
            sector_data, strategy_type, StrategyParams(), history_data, None
        )

        weights = DEFAULT_WEIGHTS.get(strategy_type.value, DEFAULT_WEIGHTS["MODERATE"])

        factors = []
        if factor_results:
            for r in factor_results:
                factors.append({
                    "name": r.name,
                    "category": r.category.value,
                    "raw_value": r.raw_value,
                    "score": r.score,
                    "weight": r.weight,
                    "confidence": r.confidence,
                    "detail": r.detail,
                })

        return success_response(data={
            "sector_code": sector_code,
            "sector_name": sector_data.get("sector_name", ""),
            "date": actual_date,
            "strategy_type": strategy_type.value,
            "composite_score": abs_score,
            "abs_composite_score": abs_score,
            "rank_composite_score": None,
            "engine_fallback": engine_fallback,
            "factors": factors,
            "note": "单独分析仅计算绝对评分，批量排名页面会结合截面排名计算混合评分（0.65*绝对 + 0.35*截面）",
        })
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"因子分析失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


class FactorBatchRequest(BaseModel):
    """批量因子分析请求"""
    date: str = ""
    strategy_type: str = "MODERATE"
    sector_codes: list[str] = []


# 批量因子结果缓存：因子只依赖"交易日 + 策略类型 + 板块范围 + 当日数据本身"。
# 命中时省掉一次 60 天历史查询 + 90 个板块的因子计算（实测 1.5s -> 0.05s），
# 前端来回切页面不再重算。缓存键里带当日数据指纹，手动重采集或补采后自动失效。
_FACTOR_BATCH_CACHE: dict[tuple, dict] = {}
_FACTOR_BATCH_CACHE_MAX = 64
_FACTOR_BATCH_CACHE_LOCK = threading.Lock()


def _daily_data_fingerprint(sectors: list[dict]) -> str:
    """当日板块数据的指纹：任一板块任一标量字段变化都会改变结果

    只取标量字段（numpy 数值也算），跳过 _history 这类内部附加字段。
    """
    parts = []
    for s in sectors:
        fields = ",".join(
            f"{k}={s.get(k)}"
            for k in sorted(s)
            if not k.startswith("_")
            and not isinstance(s.get(k), (dict, list, tuple, type(None)))
        )
        parts.append(f"{s.get('sector_code')}[{fields}]")
    return hashlib.md5("|".join(sorted(parts)).encode()).hexdigest()


@router.post("/factors/batch")
def analyze_factors_batch(request_body: FactorBatchRequest):
    """批量因子分析 - 计算多个板块的因子得分并排名

    同步路由（非 async）：内部是 InfluxDB 查询 + numpy 计算的阻塞调用，
    放在 async 路由里会独占事件循环，前端并发发两个请求就要排队（实测 1.5s -> 3.0s）。
    """
    try:
        date = request_body.date
        strategy_type = StrategyType(request_body.strategy_type)

        # 查询数据（自动回退到最近有数据的日期）
        daily_data = None
        actual_date = date
        if date:
            daily_data = influx_query.query_daily_sectors(date, date)
            if not daily_data or date not in daily_data:
                daily_data = None

        if not daily_data:
            min_range, max_range = influx_query.get_available_date_range()
            if max_range:
                actual_date = max_range
                daily_data = influx_query.query_daily_sectors(actual_date, actual_date)

        if not daily_data or actual_date not in daily_data:
            raise HTTPException(status_code=404, detail="无可用数据")

        # 数据已取回（当日 90 条，约 0.05 秒），用它算指纹后查缓存
        cache_key = (
            actual_date,
            strategy_type.value,
            tuple(sorted(request_body.sector_codes)),
            _daily_data_fingerprint(daily_data[actual_date]),
        )
        with _FACTOR_BATCH_CACHE_LOCK:
            cached = _FACTOR_BATCH_CACHE.get(cache_key)
            if cached is not None:
                return success_response(data=cached)

        from .factors import FactorRegistry
        from .combiner import FactorCombiner, DEFAULT_WEIGHTS

        weights = DEFAULT_WEIGHTS.get(strategy_type.value, DEFAULT_WEIGHTS["MODERATE"])
        combiner = FactorCombiner()
        alpha = max(0.0, min(1.0, StrategyParams().cross_section_alpha))

        sectors = daily_data[actual_date]
        if request_body.sector_codes:
            sectors = [s for s in sectors if s.get("sector_code") in request_body.sector_codes]

        context = scoring_model._build_cross_section_context(sectors)
        all_fr: dict = {}
        abs_by_code: dict[str, float] = {}
        meta_by_code: dict[str, dict] = {}

        # 历史序列一次批量取回：逐板块查询是 90 板块 × 3 次 InfluxQL 往返（实测 6.2s），
        # 批量后只剩 3 次（资金流 + 北向资金 + K线），输出字段口径不变。
        hist_start = (datetime.strptime(actual_date, "%Y-%m-%d") - timedelta(days=60)).strftime("%Y-%m-%d")
        history_map = influx_query.query_all_sector_history_map(hist_start, actual_date)

        for sector in sectors:
            code = sector.get("sector_code")
            if not code:
                continue
            try:
                history_data = history_map.get(str(code)) or []
                if history_data:
                    sector["_history"] = history_data
                factor_results = FactorRegistry.calculate_all(sector, history_data, context)
                abs_score, _ = combiner.combine_weighted(factor_results, weights)
                all_fr[str(code)] = factor_results
                abs_by_code[str(code)] = abs_score
                meta_by_code[str(code)] = {
                    "sector_code": code,
                    "sector_name": sector.get("sector_name", ""),
                }
            except Exception:
                continue

        rank_by_code: dict[str, float] = {}
        if len(all_fr) >= 3:
            rank_by_code = combiner.combine_ranking(all_fr, weights)

        results = []
        for code, meta in meta_by_code.items():
            abs_s = abs_by_code[code]
            rk = rank_by_code.get(code, abs_s)
            final = round((1 - alpha) * abs_s + alpha * rk, 2) if rank_by_code else round(abs_s, 2)
            
            # 获取板块原始数据
            sector_data = next((s for s in sectors if s.get("sector_code") == code), {})
            
            # 计算类别得分（与combiner逻辑一致，按confidence加权）
            category_scores = {}
            for fr in all_fr.get(code, []):
                cat = fr.category.value if hasattr(fr, 'category') else 'unknown'
                if cat not in category_scores:
                    category_scores[cat] = {"score": 0, "weight_sum": 0}
                eff_w = fr.weight * max(fr.confidence, 0.0)
                category_scores[cat]["score"] += fr.score * eff_w
                category_scores[cat]["weight_sum"] += eff_w
            
            category_result = {}
            for cat, v in category_scores.items():
                if v["weight_sum"] > 1e-12:
                    category_result[cat] = round(v["score"] / v["weight_sum"], 2)
            
            results.append({
                **meta,
                "composite_score": final,
                "abs_composite_score": round(abs_s, 2),
                "rank_composite_score": round(rk, 2) if rank_by_code else None,
                "change_pct": round(sector_data.get("index_change_pct", 0), 2),
                "main_inflow": round(sector_data.get("main_net_inflow", 0) / 1e8, 2),
                "north_inflow": round(sector_data.get("north_net_inflow", 0) / 1e8, 2),
                "category_scores": category_result,
            })

        results.sort(key=lambda x: x["composite_score"], reverse=True)
        for i, r in enumerate(results):
            r["rank"] = i + 1

        payload = {"date": actual_date, "strategy_type": strategy_type.value, "rankings": results}
        with _FACTOR_BATCH_CACHE_LOCK:
            if len(_FACTOR_BATCH_CACHE) >= _FACTOR_BATCH_CACHE_MAX:
                _FACTOR_BATCH_CACHE.clear()
            _FACTOR_BATCH_CACHE[cache_key] = payload

        return success_response(data=payload)
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"批量因子分析失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/factors/config")
def get_factor_config():
    """获取因子配置"""
    try:
        from .factors import FactorRegistry
        from .combiner import DEFAULT_WEIGHTS
        return success_response(data={
            "weights": {k: v.model_dump() for k, v in DEFAULT_WEIGHTS.items()},
            "factors": [
                {"name": f.name, "category": f.category.value, "default_weight": f.default_weight}
                for f in FactorRegistry.get_all().values()
            ],
        })
    except Exception as e:
        logger.error(f"获取因子配置失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


