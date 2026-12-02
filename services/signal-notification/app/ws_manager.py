"""信号通知服务 - WebSocket连接管理器"""
import asyncio
from fastapi import WebSocket
from typing import Dict, Set
from loguru import logger


class ConnectionManager:
    """WebSocket连接管理器

    每个用户可有多个连接（多标签页/多设备），不再按 user_id 覆盖导致互踢（H10）。
    """

    def __init__(self):
        # user_id -> {websocket, ...}：同账号多连接并存
        self.active_connections: Dict[str, Set[WebSocket]] = {}
        self.user_subscriptions: Dict[str, Set[str]] = {}  # user_id -> {strategy_types}
        self._conn_subscriptions: Dict[WebSocket, Set[str]] = {}  # 每连接独立订阅

    async def connect(self, websocket: WebSocket, user_id: str):
        """建立WebSocket连接（accept + 注册），用于无需首帧认证的场景"""
        await websocket.accept()
        self.accept_authenticated(websocket, user_id)

    def accept_authenticated(self, websocket: WebSocket, user_id: str):
        """注册已 accept 且已完成首帧认证的连接（同账号多连接并存）"""
        self.active_connections.setdefault(user_id, set()).add(websocket)
        self._conn_subscriptions[websocket] = set()
        self.user_subscriptions.setdefault(user_id, set())
        logger.info(f"WebSocket连接建立: user={user_id}, 该用户连接数={len(self.active_connections[user_id])}")

    async def disconnect(self, user_id: str, websocket: WebSocket | None = None):
        """断开连接：不传 websocket 则断开该用户全部连接"""
        conns = self.active_connections.get(user_id, set())
        targets = [websocket] if websocket in conns else list(conns)
        for ws in targets:
            self._conn_subscriptions.pop(ws, None)
            try:
                await ws.close()
            except Exception:
                pass
            conns.discard(ws)
        if not conns:
            self.active_connections.pop(user_id, None)
            self.user_subscriptions.pop(user_id, None)
        logger.info(f"WebSocket连接断开: user={user_id}, 剩余连接数={len(conns)}")

    async def send_personal_message(self, message: dict, user_id: str):
        """发送个人消息给该用户的全部连接（5秒超时，慢客户端断开但不影响其他连接）"""
        for websocket in list(self.active_connections.get(user_id, set())):
            try:
                await asyncio.wait_for(websocket.send_json(message), timeout=5)
            except asyncio.TimeoutError:
                logger.warning(f"WebSocket 发送超时(5s)，断开该连接: user={user_id}")
                await self.disconnect(user_id, websocket)
            except Exception as e:
                logger.error(f"发送消息失败: user={user_id}, error={e}")
                await self.disconnect(user_id, websocket)

    async def broadcast_signal(self, signal: dict, strategy_type: str = None):
        """广播单个信号（兼容旧调用，内部转为批量）"""
        return await self.broadcast_signals([signal], strategy_type)

    async def broadcast_signals(self, signals: list, strategy_type: str = None, prefs: dict = None):
        """批量广播信号给订阅了该策略的用户（一次WebSocket消息含该策略全部信号）

        prefs: {user_id: {"enabled": bool, "types": set}} 由调用方按用户的
        实时推送偏好加载；关闭推送或不在订阅档位内的用户不下发。
        """
        sent_count = 0
        message = {
            "type": "signals",
            "strategy_type": strategy_type,
            "signals": signals,
            "count": len(signals),
        }
        for user_id, subscriptions in list(self.user_subscriptions.items()):
            pref = (prefs or {}).get(str(user_id))
            if pref is not None:
                if not pref.get("enabled", True):
                    continue
                types = pref.get("types") or set()
                if strategy_type and types and strategy_type not in types:
                    continue
            if strategy_type is None or not subscriptions or strategy_type in subscriptions:
                await self.send_personal_message(message, user_id)
                sent_count += 1
        logger.info(f"信号广播完成: strategy={strategy_type}, 信号{len(signals)}条, 发送{sent_count}个客户端")
        return sent_count

    async def send_signals_to_user(
        self, signals: list, strategy_type: str, user_id, prefs: dict | None = None,
    ) -> bool:
        """只把信号下发给指定用户

        信号已按账号隔离计算，甲账号的信号不能广播给乙账号；是否下发仍尊重
        该用户自己的实时推送开关与订阅档位。
        """
        pref = (prefs or {}).get(str(user_id))
        if pref is not None:
            if not pref.get("enabled", True):
                return False
            types = pref.get("types") or set()
            if strategy_type and types and strategy_type not in types:
                return False
        await self.send_personal_message({
            "type": "signals",
            "strategy_type": strategy_type,
            "signals": signals,
            "count": len(signals),
        }, str(user_id))
        return True

    def subscribe(self, user_id: str, strategy_type: str, websocket: WebSocket | None = None):
        """订阅策略信号：全局订阅 + 当前连接订阅"""
        self.user_subscriptions.setdefault(user_id, set()).add(strategy_type)
        if websocket is not None:
            self._conn_subscriptions.setdefault(websocket, set()).add(strategy_type)

    def unsubscribe(self, user_id: str, strategy_type: str, websocket: WebSocket | None = None):
        """取消订阅"""
        if websocket is not None:
            self._conn_subscriptions.get(websocket, set()).discard(strategy_type)
        # 仅当没有任何连接订阅该策略时才移除全局订阅
        if not any(strategy_type in subs for subs in self._conn_subscriptions.values()):
            self.user_subscriptions.get(user_id, set()).discard(strategy_type)

    async def heartbeat_loop(self, interval: int = 25):
        """服务端主动心跳，保持 Cloudflare/手机网络下的长连接活跃。

        手机端经 Cloudflare 隧道访问，空闲连接会被中间代理断开（表现为"时不时报
        连接失败"）。每 25s 发一次 ping，前端回 pong，连接上持续有帧流动。
        ping 失败的连接直接清理，避免留下僵尸连接。
        """
        while True:
            await asyncio.sleep(interval)
            for user_id, conns in list(self.active_connections.items()):
                for ws in list(conns):
                    try:
                        await asyncio.wait_for(
                            ws.send_json({"type": "ping", "ts": asyncio.get_event_loop().time()}),
                            timeout=5,
                        )
                    except Exception:
                        self._conn_subscriptions.pop(ws, None)
                        conns.discard(ws)
            for uid in [u for u, c in self.active_connections.items() if not c]:
                self.active_connections.pop(uid, None)
                self.user_subscriptions.pop(uid, None)

    @property
    def connection_count(self) -> int:
        return sum(len(conns) for conns in self.active_connections.values())


# 全局实例
ws_manager = ConnectionManager()
