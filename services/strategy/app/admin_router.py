"""缓存/数据库管理路由（阶段1从 main.py 抽出）。

通过 create_admin_router() 注入 main.py 的全局依赖（redis_mgr/settings/influx_query/logger），
避免循环 import，同时保持 main.py 中这些全局对象的唯一所有权。
路径 /cache/* 与 /database/status 保持不变。
"""
import os

from fastapi import APIRouter, Header, HTTPException
from loguru import logger


def create_admin_router(*, redis_mgr, settings, influx_query, logger=logger) -> APIRouter:
    router = APIRouter()

    @router.get("/cache/stats")
    def get_cache_stats():
        """获取缓存统计信息"""
        try:
            info = redis_mgr.info("memory")
            keyspace = redis_mgr.info("keyspace")
            db_idx = settings.redis_db
            db_info = keyspace.get(f"db{db_idx}", {})
            total_keys = db_info.get("keys", 0) if isinstance(db_info, dict) else 0

            categories = {}
            # 用户数据统一挂在 user:{id}: 下，统计时用通配覆盖所有账号
            patterns = [
                ("backtest_result", "user:*:backtest:*"),
                ("backtest_history", "user:*:backtest_history:*"),
                ("signals", "user:*:signals:*"),
                ("strategy_configs", "user:*:strategy_configs"),
                ("market_regime", "user:*:market_regime:*"),
                ("sector_data", "sector_capital_flow:*"),
                ("system_settings", "settings:*"),
            ]
            for name, pattern in patterns:
                count = len(list(redis_mgr.scan_iter(match=pattern)))
                if count > 0:
                    categories[name] = count

            return {
                "code": 200,
                "data": {
                    "total_keys": total_keys,
                    "used_memory_human": info.get("used_memory_human", "N/A"),
                    "peak_memory_human": info.get("used_memory_peak_human", "N/A"),
                    "categories": categories,
                    "db_index": db_idx,
                },
            }
        except Exception as e:
            logger.error(f"获取缓存统计失败: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.delete("/cache/clear")
    def clear_all_cache(x_admin_token: str = Header(default="")):
        """清空当前数据库的所有缓存（需要管理员令牌）"""
        admin_token = os.environ.get("ADMIN_TOKEN", "")
        if not admin_token:
            raise HTTPException(status_code=403, detail="管理员令牌未配置，拒绝操作")
        if x_admin_token != admin_token:
            raise HTTPException(status_code=401, detail="无效的管理员令牌")
        try:
            redis_mgr.flushdb()
            logger.info("缓存已全部清空")
            return {"code": 200, "message": "缓存已全部清空"}
        except Exception as e:
            logger.error(f"清空缓存失败: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.delete("/cache/expired")
    def clear_expired_cache():
        """清除已过期的缓存key"""
        try:
            cleared = 0
            for key in redis_mgr.scan_iter(match="*"):
                ttl = redis_mgr.ttl(key)
                if ttl == -1:
                    redis_mgr.expire(key, 7 * 86400)
                    cleared += 1
            return {"code": 200, "message": f"已为 {cleared} 个无过期时间的key设置7天TTL"}
        except Exception as e:
            logger.error(f"清理过期缓存失败: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    @router.get("/database/status")
    def get_database_status():
        """获取数据库状态信息"""
        try:
            # PostgreSQL状态
            pg_status = "unavailable"
            try:
                import psycopg2
                conn = psycopg2.connect(
                    host=settings.postgres_host,
                    database=settings.postgres_db,
                    user=settings.postgres_user,
                    password=settings.postgres_password,
                    connect_timeout=3,
                )
                conn.close()
                pg_status = "connected"
            except Exception as e:
                logger.debug(f"PostgreSQL连接检查: {e}")

            # InfluxDB状态
            influx_status = "unavailable"
            influx_detail = ""
            try:
                health = influx_query.client.health()
                raw_status = health.status if hasattr(health, "status") else "unknown"
                if raw_status == "pass":
                    influx_status = "connected"
                    influx_detail = health.message if hasattr(health, "message") else ""
            except Exception as e:
                logger.debug(f"InfluxDB连接检查: {e}")

            # Redis状态
            redis_status = "connected" if redis_mgr.ping() else "disconnected"
            redis_info = redis_mgr.info("server")
            redis_mem = redis_mgr.info("memory")

            # 数据量统计
            data_counts = {}
            try:
                min_date, max_date = influx_query.get_available_date_range()
                data_counts["influx_days"] = 1 if min_date else 0
                data_counts["date_range"] = f"{min_date} ~ {max_date}" if min_date else "无数据"
            except Exception:
                data_counts["influx_days"] = 0
                data_counts["date_range"] = "查询失败"

            return {
                "code": 200,
                "data": {
                    "postgresql": {"status": pg_status},
                    "influxdb": {
                        "status": influx_status,
                        "detail": influx_detail,
                        "url": settings.influxdb_url,
                        "org": settings.influxdb_org,
                        "bucket": settings.influxdb_bucket,
                        "data_counts": data_counts,
                    },
                    "redis": {
                        "status": redis_status,
                        "version": redis_info.get("redis_version", "unknown"),
                        "used_memory": redis_mem.get("used_memory_human", "N/A"),
                        "connected_clients": redis_mem.get("connected_clients", 0),
                        "uptime_days": redis_info.get("uptime_in_days", 0),
                    },
                },
            }
        except Exception as e:
            logger.error(f"获取数据库状态失败: {e}")
            raise HTTPException(status_code=500, detail=str(e))

    return router
