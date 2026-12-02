"""数据回放查询路由（阶段1从 main.py 抽出）。

这 5 个端点只依赖 influx_query 单例，不持有进程内缓存、不参与账号鉴权，
是最先可以安全分离的纯查询模块。路径保持 /data/replay/* 不变。
"""
from datetime import datetime

from fastapi import APIRouter, HTTPException
from loguru import logger

from .influx_query import influx_query

router = APIRouter()


@router.get("/data/replay/dates")
def get_replay_dates(start_date: str = None, end_date: str = None):
    """获取可用于回放的交易日列表"""
    try:
        dates = influx_query.get_trading_dates()
        if start_date:
            dates = [d for d in dates if d >= start_date]
        if end_date:
            dates = [d for d in dates if d <= end_date]
        return {"code": 200, "data": dates}
    except Exception as e:
        logger.error(f"获取回放日期列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/data/replay/sectors")
def get_replay_sectors():
    """获取所有可用的板块列表"""
    try:
        sectors = influx_query.get_sector_list()
        return {"code": 200, "data": sectors}
    except Exception as e:
        logger.error(f"获取板块列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/data/replay/sector/{sector_code}")
def get_replay_sector_history(sector_code: str, start_date: str = None, end_date: str = None):
    """获取单个板块的历史数据序列"""
    try:
        min_range, max_range = influx_query.get_available_date_range()
        history = influx_query.query_sector_history(
            sector_code=sector_code,
            start_date=start_date or (min_range or "2020-01-01"),
            end_date=end_date or (max_range or datetime.now().strftime("%Y-%m-%d")),
        )
        return {"code": 200, "data": history}
    except Exception as e:
        logger.error(f"获取板块历史数据失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/data/replay/day/{date}")
def get_replay_day_data(date: str, sector_code: str = None):
    """获取某一天的板块交易数据用于回放"""
    try:
        daily_data = influx_query.query_daily_sectors(date, date, sector_code=sector_code)
        if date not in daily_data:
            raise HTTPException(status_code=404, detail=f"{date} 无数据")
        sectors = daily_data[date]
        sectors.sort(key=lambda x: x.get("index_change_pct", 0), reverse=True)
        return {"code": 200, "data": {"date": date, "sectors": sectors, "count": len(sectors)}}
    except HTTPException:
        raise
    except Exception as e:
        logger.error(f"获取回放数据失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@router.get("/data/replay/heatmap")
def get_replay_heatmap(days: int = 5):
    """板块资金流热力图：按最近 days 个有数据的交易日，一次范围查询后服务端聚合

    days 是交易日个数（前端按钮仍显示 5日/10日/20日），不再按自然日回退：
    跨周末或节假日时自然日窗口的实际样本数会漂移，板块排序失去可比性。
    交易日取自 influx_query.get_trading_dates()（库里有 index_close 数据的日期）。
    聚合口径与前端保持一致：每个板块在所有出现过的交易日上取算术平均，缺失字段按 0 计入。
    """
    try:
        days = max(1, min(int(days), 60))
        trading_dates = influx_query.get_trading_dates()
        if not trading_dates:
            return {"code": 200, "data": {"dates": [], "days": days, "sectors": []}}
        selected = trading_dates[-days:]
        daily_data = influx_query.query_daily_sectors(selected[0], selected[-1])
        dates = [d for d in selected if d in daily_data]

        acc: dict[str, dict] = {}
        for date in dates:
            for sector in daily_data[date]:
                name = sector.get("sector_name") or sector.get("sector_code") or ""
                if not name:
                    continue
                item = acc.setdefault(name, {"inflow_sum": 0.0, "pct_sum": 0.0, "count": 0})
                item["inflow_sum"] += float(sector.get("main_net_inflow") or 0.0)
                item["pct_sum"] += float(sector.get("index_change_pct") or 0.0)
                item["count"] += 1

        sectors = [
            {
                "sector_name": name,
                "main_net_inflow": v["inflow_sum"] / v["count"] if v["count"] else 0.0,
                "index_change_pct": v["pct_sum"] / v["count"] if v["count"] else 0.0,
                "days": v["count"],
            }
            for name, v in acc.items()
        ]
        sectors.sort(key=lambda x: x["main_net_inflow"], reverse=True)
        return {"code": 200, "data": {"dates": dates, "days": days, "sectors": sectors}}
    except Exception as e:
        logger.error(f"获取热力图数据失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))
