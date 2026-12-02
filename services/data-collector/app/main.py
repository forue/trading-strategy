"""数据采集服务 - FastAPI主应用

注意：collector 与 influx_client 的所有调用都是**同步阻塞**的网络 IO。
它们必须通过 asyncio.to_thread 放到线程池执行：一旦直接在 async 端点里调用，
会占住事件循环，导致同一进程内的查询接口（/query/*）在整个采集期间无响应
（2026-09-22 全量板块K线刷新约 12 秒，期间 ai-decision 取市场数据 10 秒超时，
信号解读上下文全部缺失）。
"""
import sys
import os
import asyncio
from datetime import datetime
from fastapi import FastAPI, HTTPException, Query
from loguru import logger

# 添加共享库路径
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))

from .config import settings
from .collector import data_collector
from .influx_client import influx_manager
from shared import RabbitMQManager, install_exception_handlers, success_response, error_response
from shared.sector_etf_map import SECTOR_MAP, SECTOR_ETF_MAP, SECTOR_ETF_CANDIDATES

# 配置日志
logger.remove()
logger.add(sys.stderr, level=settings.log_level)

app = FastAPI(title="数据采集服务", version="1.1.0")
install_exception_handlers(app)

# 初始化 RabbitMQ 连接管理器
rmq = RabbitMQManager()


@app.on_event("startup")
async def startup():
    """应用启动事件"""
    rmq.connect(
        host=settings.rabbitmq_host,
        port=settings.rabbitmq_port,
        user=settings.rabbitmq_user,
        password=settings.rabbitmq_password,
    )


@app.on_event("shutdown")
async def shutdown():
    """应用关闭事件"""
    rmq.close()


@app.get("/health")
async def health_check():
    checks = {}
    # InfluxDB
    try:
        from .influx_client import influx_manager
        h = await asyncio.to_thread(influx_manager.client.health)
        checks["influxdb"] = {"status": h.status}
    except Exception as e:
        checks["influxdb"] = {"status": "fail", "message": str(e)}
    # RabbitMQ
    try:
        rmq_ok = rmq._connection and rmq._connection.is_open
        checks["rabbitmq"] = {"status": "pass" if rmq_ok else "fail"}
    except Exception as e:
        checks["rabbitmq"] = {"status": "fail", "message": str(e)}

    all_ok = all(c.get("status") in ("pass", "pass") for c in checks.values())
    return {
        "status": "healthy" if all_ok else "degraded",
        "service": "data-collector",
        "checks": checks,
        "timestamp": datetime.now().isoformat(),
    }


@app.post("/collect/sector-flow")
async def collect_sector_flow(trade_date: str = None):
    """触发板块资金流数据采集"""
    try:
        results = await asyncio.to_thread(data_collector.collect_sector_capital_flow, trade_date)
        # 通知策略引擎数据已更新
        rmq.publish("data.updated.sector_flow", {
            "event": "sector_flow_updated",
            "trade_date": trade_date or datetime.now().strftime("%Y-%m-%d"),
            "count": len(results),
            "timestamp": datetime.now().isoformat(),
        })
        return success_response(data={"count": len(results)}, message="采集完成")
    except Exception as e:
        logger.error(f"数据采集失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/collect/history")
async def collect_history(days: int = 30, date: str = None):
    """采集历史数据（当日汇总 + K线历史填充）

    Args:
        days: K线回溯天数
        date: 指定采集日期 YYYY-MM-DD，不传则默认今天
    """
    try:
        # 先采集指定日期汇总（或当日）
        results = await asyncio.to_thread(data_collector.collect_sector_history, days, trade_date=date)
        # 再用K线数据填充历史
        kline_results = await asyncio.to_thread(data_collector.collect_sector_history_via_kline, days)
        market = await asyncio.to_thread(
            data_collector.collect_market_index_kline,
            start_date=(datetime.now() - __import__("datetime").timedelta(days=days + 30)).strftime("%Y%m%d"),
        )
        total = len(results) + len(kline_results) + len(market)
        return success_response(data={"count": total, "market_kline": len(market)}, message="采集历史数据完成")
    except Exception as e:
        logger.error(f"历史数据采集失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/collect/backfill-fund-flow")
async def backfill_fund_flow(start_date: str = "20240101", end_date: str = None):
    """回填历史板块资金流数据（使用东财 push2his 历史资金流接口）"""
    try:
        result = await asyncio.to_thread(
            data_collector.backfill_sector_fund_flow_hist, start_date, end_date
        )
        if result.get("aborted"):
            # 数据源限流导致的提前终止不能当作成功返回，否则调用方无从感知缺口
            return error_response(
                message=(
                    f"资金流回填被数据源限流中断：成功 {result['success']}"
                    f"/{result['total_sectors']} 个板块，写入 {result['count']} 条记录，请稍后重试"
                )
            )
        return success_response(
            data=result,
            message=(
                f"资金流回填完成，写入 {result['count']} 条记录"
                + (f"，失败 {result['failed']} 个板块" if result["failed"] else "")
            ),
        )
    except Exception as e:
        logger.error(f"资金流回填失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/collect/backfill-valuation")
def backfill_valuation(days: int = 365):
    """回填板块历史估值（申万行业口径），使估值分位可立即生成

    耗时较长（申万接口分页拉取，约 60~120 秒），请勿在前端同步等待。
    本端点为同步函数，FastAPI 会自动放入线程池执行，不会阻塞事件循环。

    Args:
        days: 回溯自然日数，默认 365 天（与估值分位的 1 年回溯窗口对齐）
    """
    try:
        result = data_collector.backfill_sector_valuation_history(days)
        if result["records"] == 0:
            return error_response(message=f"估值回填未取到数据，请检查申万接口（区间 {result['start']}~{result['end']}）")
        return success_response(
            data=result,
            message=(
                f"估值回填完成：{result['dates']} 个交易日，覆盖 {result['covered_sectors']}"
                f"/{result['sectors']} 个板块，写入 {result['records']} 条"
            ),
        )
    except Exception as e:
        logger.error(f"估值回填失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/collect/north-bound")
async def collect_north_bound(date: str = None):
    """采集北向资金数据

    Args:
        date: 指定采集日期 YYYY-MM-DD，不传则默认今天（非交易日自动回退）
    """
    try:
        results = await asyncio.to_thread(data_collector.collect_north_bound_flow, trade_date=date)
        return success_response(data={"count": len(results)}, message="北向资金数据采集完成")
    except Exception as e:
        logger.error(f"北向资金数据采集失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/collect/kline")
async def collect_kline(sector_name: str = None, start_date: str = None, end_date: str = None):
    """采集板块K线数据

    Args:
        sector_name: 板块名称，不传则采集所有板块
        start_date: 开始日期 YYYYMMDD，默认 20240101
        end_date: 结束日期 YYYYMMDD，默认今天
    """
    try:
        if sector_name:
            results = await asyncio.to_thread(
                data_collector.collect_sector_kline, sector_name, start_date, end_date
            )
            if results:
                await asyncio.to_thread(influx_manager.write_sector_kline, results)
        else:
            # 全量采集 90 个板块耗时十余秒，必须在线程池执行
            results = await asyncio.to_thread(
                data_collector.collect_all_sectors_kline, start_date, end_date
            )
        return success_response(data={"count": len(results)}, message="K线数据采集完成")
    except Exception as e:
        logger.error(f"K线数据采集失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/stocks/pool")
async def get_stock_pool():
    """A 股股票池（剔除 ST/退市/北交所），供盘感训练随机抽题"""
    try:
        pool = await asyncio.to_thread(data_collector.get_stock_pool)
        return success_response(data=pool)
    except Exception as e:
        logger.error(f"获取股票池失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/collect/stock-kline")
async def collect_stock_kline(code: str, start_date: str = None, end_date: str = None):
    """采集单只个股前复权日线并落库 stock_kline

    Args:
        code: 6 位股票代码
        start_date: 开始日期 YYYYMMDD，默认 5 年前
        end_date: 结束日期 YYYYMMDD，默认今天
    """
    try:
        results = await asyncio.to_thread(
            data_collector.collect_stock_kline, code, start_date, end_date
        )
        return success_response(
            data={"code": code, "count": len(results),
                  "start_date": results[0]["date"] if results else None,
                  "end_date": results[-1]["date"] if results else None},
            message="个股K线数据采集完成",
        )
    except Exception as e:
        logger.error(f"个股K线采集失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.post("/collect/etf-quotes")
async def collect_etf_quotes(
    trade_date: str = None, codes: list[str] = Query(None)
):
    """采集板块对应 ETF 的收盘价（供 fund-management 收盘盯市使用）

    数据源（AkShare）由本服务统一收口并落库 InfluxDB，其他服务只通过
    /query/etf-prices 获取，避免各自直连数据源造成口径漂移。

    映射源为 services/shared/sector_etf_map.py（与 strategy 共用同一份）；
    codes 为空则采集映射全集，传入则只采集指定代码（按持仓需求驱动）。
    """
    try:
        results = await asyncio.to_thread(
            data_collector.collect_etf_quotes, trade_date, codes
        )
        return success_response(data={"count": len(results)}, message="ETF 收盘价采集完成")
    except Exception as e:
        logger.error(f"ETF 收盘价采集失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/query/etf-prices")
async def query_etf_prices(date: str):
    """查询指定交易日的 ETF 收盘价，返回 {etf_code: close}"""
    try:
        prices = await asyncio.to_thread(influx_manager.query_etf_prices, date)
        return success_response(data=prices)
    except Exception as e:
        logger.error(f"ETF 收盘价查询失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/sector-etf-map")
async def get_sector_etf_map():
    """板块→ETF 映射全集（静态共享映射），供 fund 校验 ETF 代码是否纳入

    映射的唯一权威出口：fund 不持有映射副本，只查询本端点并缓存，
    确保与采集、信号生成使用的是同一份映射。
    """
    try:
        mapping: dict[str, dict] = {}
        for sector_name, cands in SECTOR_ETF_CANDIDATES.items():
            for c in cands:
                mapping.setdefault(c["code"], {"etf_name": c["name"], "sector_name": sector_name})
        for code, etf in SECTOR_ETF_MAP.items():
            mapping.setdefault(
                etf["code"], {"etf_name": etf["name"], "sector_name": SECTOR_MAP.get(code, "")}
            )
        return success_response(data=mapping)
    except Exception as e:
        logger.error(f"获取板块ETF映射失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/etf-tradable")
async def check_etf_tradable(code: str):
    """校验 ETF 代码是否真实可交易（能取到最近交易日收盘价）

    用于区分「代码错误/已退市」与「标的合法但未纳入映射」两种失败原因。
    """
    try:
        info = await asyncio.to_thread(data_collector.check_etf_tradable, code)
        return success_response(data=info)
    except Exception as e:
        logger.error(f"ETF 可交易性校验失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/trade-dates")
async def get_trade_dates(days: int = 365):
    """获取交易日历（以今天为基准，返回最近 N 个交易日）"""
    try:
        trade_dates = await asyncio.to_thread(data_collector.get_trade_dates, days)
        if trade_dates is None:
            return success_response(data=[])
        today = datetime.now().strftime("%Y%m%d")
        # 取今天及之前最近N个交易日（跳过未来日期）
        past = [d for d in trade_dates if d <= today][-days:]
        return success_response(data=past)
    except Exception as e:
        logger.error(f"获取交易日历失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/query/sector-data")
async def query_sector_data(sector_code: str, start_date: str, end_date: str):
    """查询板块历史数据"""
    try:
        data = await asyncio.to_thread(
            influx_manager.query_sector_data, sector_code, start_date, end_date
        )
        return success_response(data=data)
    except Exception as e:
        logger.error(f"数据查询失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/query/all-sectors")
async def query_all_sectors(start_date: str, end_date: str):
    """查询所有板块数据"""
    try:
        data = await asyncio.to_thread(influx_manager.query_all_sectors_data, start_date, end_date)
        return success_response(data=data)
    except Exception as e:
        logger.error(f"数据查询失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.get("/sectors")
async def get_sectors():
    """获取板块名称列表（同花顺）"""
    try:
        sectors = await asyncio.to_thread(data_collector.get_sector_names)
        return success_response(data=sectors)
    except Exception as e:
        logger.error(f"获取板块列表失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


@app.delete("/data/cleanup")
async def cleanup_data(measurement: str, start_date: str, end_date: str):
    """删除指定测量中某时间范围的数据（用于清理错误数据）

    Args:
        measurement: InfluxDB 测量名 (sector_capital_flow, sector_kline, north_bound_flow)
        start_date: 开始日期 YYYYMMDD
        end_date: 结束日期 YYYYMMDD
    """
    try:
        await asyncio.to_thread(
            influx_manager.delete_by_date_range, measurement, start_date, end_date
        )
        return success_response(message=f"已删除 {measurement} {start_date}~{end_date} 的数据")
    except Exception as e:
        logger.error(f"数据清理失败: {e}")
        raise HTTPException(status_code=500, detail=str(e))


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=settings.service_port)
