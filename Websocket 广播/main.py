import asyncio
import base64
import json
import os
import time
from collections import defaultdict
from typing import Dict, Set, Optional

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from Crypto.Cipher import AES
from Crypto.Util.Padding import unpad


app = FastAPI()


# =========================
# 配置
# =========================

VERIFY_PREFIX = "verify:"
DATA_PREFIX = "data:"
HEARTBEAT_PREFIX = "heartbeat:"

VERIFY_EXPIRE_SECONDS = 60
HEARTBEAT_TIMEOUT_SECONDS = 10

AES_KEY_ENV_NAME = "WS_AES_KEY"


# =========================
# AES/ECB/PKCS5Padding 兼容解密
# =========================

def load_aes_key() -> bytes:
    """
    兼容两种 key：

    1. base64 key，例如 Python 生成的：
       base64(os.urandom(32))

    2. 原始字符串 key，例如：
       1234567890123456

    AES key 长度必须是 16 / 24 / 32 bytes
    """
    raw_key = os.getenv(AES_KEY_ENV_NAME)

    if not raw_key:
        raise RuntimeError(f"Missing env: {AES_KEY_ENV_NAME}")

    # 优先尝试 base64
    try:
        key_bytes = base64.b64decode(raw_key, validate=True)
        if len(key_bytes) in (16, 24, 32):
            return key_bytes
    except Exception:
        pass

    # 再尝试原始字符串
    key_bytes = raw_key.encode("utf-8")
    if len(key_bytes) in (16, 24, 32):
        return key_bytes

    raise RuntimeError(
        f"Invalid {AES_KEY_ENV_NAME}, AES key must be 16, 24, or 32 bytes"
    )


AES_KEY = load_aes_key()


def aes_ecb_decrypt_base64(encrypted_base64: str, key: bytes) -> str:
    """
    解密 ShortX / Java MVEL 生成的：

        AES/ECB/PKCS5Padding
        Base64(ciphertext)

    Java 的 PKCS5Padding 对 AES 来说等价于 Python 里的 PKCS7 unpad。
    """
    try:
        encrypted_bytes = base64.b64decode(encrypted_base64, validate=True)
    except Exception:
        raise ValueError("Invalid base64 encrypted text")

    try:
        cipher = AES.new(key, AES.MODE_ECB)
        plain_bytes = unpad(cipher.decrypt(encrypted_bytes), AES.block_size)
    except Exception:
        raise ValueError("AES decrypt failed")

    try:
        return plain_bytes.decode("utf-8")
    except Exception:
        raise ValueError("Plain text is not UTF-8")


def decrypt_verify_payload(encrypted_text: str) -> dict:
    """
    verify: 后面的内容直接是：

        Base64(AES/ECB/PKCS5Padding(JSON))

    不需要 nonce。
    """
    plain_text = aes_ecb_decrypt_base64(encrypted_text, AES_KEY)

    try:
        data = json.loads(plain_text)
    except Exception:
        raise ValueError("Verify payload is not valid JSON")

    if not isinstance(data, dict):
        raise ValueError("Verify payload must be JSON object")

    return data


def validate_verify_data(data: dict) -> None:
    """
    ShortX 外层 JSON 格式：

    {
        "timestamp": 秒级时间戳,
        "random": "随机内容",
        "data": "加密字符串"
    }

    这里只校验 timestamp 和 random。
    data 可以存在，但服务端验证连接时不强制解密它。
    """
    timestamp = data.get("timestamp")

    if timestamp is None:
        raise ValueError("Missing timestamp")

    try:
        client_timestamp = float(timestamp)
    except Exception:
        raise ValueError("Invalid timestamp")

    now = time.time()

    if abs(now - client_timestamp) > VERIFY_EXPIRE_SECONDS:
        raise ValueError("Verify timestamp expired")

    random_value = data.get("random")

    if not isinstance(random_value, str) or not random_value:
        raise ValueError("Missing or invalid random")


async def verify_first_message(websocket: WebSocket) -> None:
    """
    第一条消息必须是：

        verify:<Base64(AES加密后的JSON)>
    """
    try:
        message = await asyncio.wait_for(
            websocket.receive_text(),
            timeout=HEARTBEAT_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        raise ValueError("Verify message timeout")

    if not message.startswith(VERIFY_PREFIX):
        raise ValueError("First message must start with verify:")

    encrypted_text = message[len(VERIFY_PREFIX):].strip()

    if not encrypted_text:
        raise ValueError("Empty verify payload")

    data = decrypt_verify_payload(encrypted_text)
    validate_verify_data(data)


# =========================
# 连接管理
# =========================

class ConnectionManager:
    def __init__(self) -> None:
        self._subscriptions: Dict[str, Set[WebSocket]] = defaultdict(set)
        self._lock = asyncio.Lock()

    async def connect(self, subscription: str, websocket: WebSocket) -> None:
        async with self._lock:
            self._subscriptions[subscription].add(websocket)

    async def disconnect(self, subscription: str, websocket: WebSocket) -> None:
        async with self._lock:
            clients = self._subscriptions.get(subscription)

            if not clients:
                return

            clients.discard(websocket)

            if not clients:
                self._subscriptions.pop(subscription, None)

    async def broadcast(
        self,
        subscription: str,
        message: str,
        sender: Optional[WebSocket] = None,
    ) -> None:
        async with self._lock:
            clients = list(self._subscriptions.get(subscription, set()))

        dead_clients = []

        for client in clients:
            if sender is not None and client is sender:
                continue

            try:
                await client.send_text(message)
            except Exception:
                dead_clients.append(client)

        if dead_clients:
            async with self._lock:
                current_clients = self._subscriptions.get(subscription)

                if current_clients:
                    for client in dead_clients:
                        current_clients.discard(client)

                    if not current_clients:
                        self._subscriptions.pop(subscription, None)


manager = ConnectionManager()


# =========================
# WebSocket 路由
# =========================

@app.websocket("/cws/{subscription}")
async def websocket_endpoint(websocket: WebSocket, subscription: str):
    """
    只接受：

        /cws/{subscription}

    不接受：

        /cws
    """
    if not subscription:
        await websocket.close(code=1008, reason="subscription required")
        return

    await websocket.accept()

    last_heartbeat_at = time.monotonic()
    closed = False

    async def heartbeat_checker():
        nonlocal closed

        while not closed:
            await asyncio.sleep(1)

            if time.monotonic() - last_heartbeat_at > HEARTBEAT_TIMEOUT_SECONDS:
                closed = True

                try:
                    await websocket.close(code=1001, reason="heartbeat timeout")
                except Exception:
                    pass

                break

    checker_task = asyncio.create_task(heartbeat_checker())

    try:
        # 第一条消息验证
        await verify_first_message(websocket)

        # 验证成功后加入订阅
        await manager.connect(subscription, websocket)

        while True:
            message = await websocket.receive_text()

            if message.startswith(HEARTBEAT_PREFIX):
                last_heartbeat_at = time.monotonic()
                await websocket.send_text(HEARTBEAT_PREFIX)
                continue

            if message.startswith(DATA_PREFIX):
                await manager.broadcast(
                    subscription=subscription,
                    message=message,
                    sender=websocket,
                )
                continue

            # 其它消息忽略
            # 如果你想严格一点，可以直接断开：
            # await websocket.close(code=1008, reason="invalid message")
            # break

    except WebSocketDisconnect:
        pass

    except Exception:
        try:
            await websocket.close(code=1008, reason="protocol error")
        except Exception:
            pass

    finally:
        closed = True
        checker_task.cancel()

        await manager.disconnect(subscription, websocket)

        try:
            await checker_task
        except asyncio.CancelledError:
            pass