"""运维端点（health / trade-day/check / collect），从 main.py 抽出。

通过 create_ops_router() 注入 main.py 的全局依赖，避免循环 import。
路径与函数体保持原文不变。
"""
from datetime import datetime

from fastapi import APIRouter, HTTPException
from loguru import logger

from .trade_calendar import _is_trade_day


def create_ops_router(*, redis_mgr, rmq, influx_query, logger=logger) -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    def health_check():
        checks = {}
        # InfluxDB
        try:
            checks["influxdb"] = influx_query.health_check()
        except Exception as e:
            checks["influxdb"] = {"status": "fail", "message": str(e)}
        # Redis
        try:
            redis_mgr._client.ping()
            checks["redis"] = {"status": "pass"}
        except Exception as e:
            checks["redis"] = {"status": "fail", "message": str(e)}
        # RabbitMQ
        try:
            rmq_ok = rmq._connection and rmq._connection.is_open
            checks["rabbitmq"] = {"status": "pass" if rmq_ok else "fail"}
        except Exception as e:
            checks["rabbitmq"] = {"status": "fail", "message": str(e)}

        all_ok = all(c.get("status") == "pass" for c in checks.values())
        return {
            "status": "healthy" if all_ok else "degraded",
            "service": "strategy",
            "checks": checks,
            "timestamp": datetime.now().isoformat(),
        }

    @router.get("/trade-day/check")
    def check_trade_day(date: str = None):
        """检查指定日期是否为交易日"""
        try:
            target_date = date or datetime.now().strftime("%Y-%m-%d")
            is_trade = _is_trade_day(target_date)
            return {
                "code": 200,
                "data": {
                    "date": target_date,
                    "is_trade_day": is_trade,
                    "message": f"{target_date} {'是' if is_trade else '不是'}交易日",
                },
            }
        except Exception as e:
            logger.error(f"交易日检查失败: {e}")
            raise HTTPException(status_code=500, detail=f"交易日检查失败: {e}")

    @router.post("/collect")
    async def collect_data():
        """触发数据采集：从数据采集服务获取最新板块数据并写入InfluxDB"""
        try:
            import httpx
            async with httpx.AsyncClient(timeout=60) as client:
                resp = await client.post("http://data-collector:8003/collect/sector-flow")
                if resp.status_code == 200:
                    result = resp.json()
                    logger.info(f"数据采集完成: {result}")
                    return {"code": 200, "message": "数据采集完成", "data": result}
                else:
                    logger.error(f"数据采集失败: {resp.status_code}")
                    return {"code": 500, "message": "数据采集失败"}
        except Exception as e:
            logger.error(f"数据采集异常: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    return router
