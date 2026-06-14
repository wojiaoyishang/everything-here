import asyncio
import base64
import json
import time
import uuid
from typing import Any, Dict

import aiohttp
from Crypto.Cipher import AES
from Crypto.Util.Padding import pad, unpad


# =========================
# 常量配置
# =========================

WS_URL = "wss://api.lovepikachu.top/cws/pikachu"

# 外层 AES 密钥，对应 ShortX 的 globalVarOf$cws全局秘钥
# 可以填 base64 key，也可以填原始 16/24/32 字节字符串
OUTER_AES_KEY = "TPacJESvogAGmUlZFllSTy+085zEJMfyMX5v0rPmT10="

# 内层 AES 密钥，对应 ShortX 的 globalVarOf$cws局部秘钥 或 argOf$key
# 可以填 base64 key，也可以填原始 16/24/32 字节字符串
INNER_AES_KEY = "PKQcJESvogAGmUlZFllLXH+085zEJMfyMX5v0rPmT10="

VERIFY_PREFIX = "verify:"
DATA_PREFIX = "data:"
HEARTBEAT_PREFIX = "heartbeat:"


# =========================
# AES/ECB/PKCS5Padding
# =========================

def load_aes_key(key_text: str) -> bytes:
    """
    兼容两种 key：
    1. base64 编码后的 16/24/32 字节 AES key
    2. 原始字符串 key，长度必须是 16/24/32 字节
    """
    key_text = str(key_text).strip()

    try:
        key_bytes = base64.b64decode(key_text, validate=True)
        if len(key_bytes) in (16, 24, 32):
            return key_bytes
    except Exception:
        pass

    key_bytes = key_text.encode("utf-8")
    if len(key_bytes) in (16, 24, 32):
        return key_bytes

    raise ValueError("AES key must be 16, 24, or 32 bytes")


def aes_encrypt_to_base64(plain_text: str, key_text: str) -> str:
    key_bytes = load_aes_key(key_text)

    cipher = AES.new(key_bytes, AES.MODE_ECB)
    encrypted_bytes = cipher.encrypt(
        pad(plain_text.encode("utf-8"), AES.block_size)
    )

    return base64.b64encode(encrypted_bytes).decode("utf-8")


def aes_decrypt_from_base64(encrypted_base64: str, key_text: str) -> str:
    key_bytes = load_aes_key(key_text)

    encrypted_bytes = base64.b64decode(encrypted_base64)
    cipher = AES.new(key_bytes, AES.MODE_ECB)

    plain_bytes = unpad(cipher.decrypt(encrypted_bytes), AES.block_size)

    return plain_bytes.decode("utf-8")


# =========================
# 协议数据构造
# =========================

def build_inner_json(command: str, target: str, payload: Any) -> str:
    return json.dumps(
        {
            "command": command,
            "target": target,
            "payload": payload,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def build_outer_json(encrypted_data: str) -> str:
    return json.dumps(
        {
            "timestamp": int(time.time()),
            "random": str(uuid.uuid4()),
            "data": encrypted_data,
        },
        ensure_ascii=False,
        separators=(",", ":"),
    )


def build_encrypted_packet(command: str, target: str, payload: Any) -> str:
    """
    生成外层加密后的 Base64 字符串。

    明文结构：

    outer:
    {
        "timestamp": 秒级时间戳,
        "random": 随机字符串,
        "data": 内层加密字符串
    }

    inner:
    {
        "command": command,
        "target": target,
        "payload": payload
    }
    """
    inner_json = build_inner_json(command, target, payload)
    encrypted_inner = aes_encrypt_to_base64(inner_json, INNER_AES_KEY)

    outer_json = build_outer_json(encrypted_inner)
    encrypted_outer = aes_encrypt_to_base64(outer_json, OUTER_AES_KEY)

    return encrypted_outer


def build_verify_message() -> str:
    encrypted_outer = build_encrypted_packet(
        command="verify",
        target="server",
        payload="hello",
    )

    return VERIFY_PREFIX + encrypted_outer


def build_data_message(command: str, target: str, payload: Any) -> str:
    encrypted_outer = build_encrypted_packet(command, target, payload)

    return DATA_PREFIX + encrypted_outer


# =========================
# 解密收到的 data 消息
# =========================

def decrypt_packet_message(message: str) -> Dict[str, Any]:
    text = message.strip()

    if text.startswith(DATA_PREFIX):
        text = text[len(DATA_PREFIX):].strip()
    elif text.startswith(VERIFY_PREFIX):
        text = text[len(VERIFY_PREFIX):].strip()

    outer_json_text = aes_decrypt_from_base64(text, OUTER_AES_KEY)
    outer_obj = json.loads(outer_json_text)

    encrypted_inner = outer_obj.get("data", "")
    if not encrypted_inner:
        return {
            "timestamp": outer_obj.get("timestamp"),
            "random": outer_obj.get("random"),
            "command": "",
            "target": "",
            "payload": "",
        }

    inner_json_text = aes_decrypt_from_base64(encrypted_inner, INNER_AES_KEY)
    inner_obj = json.loads(inner_json_text)

    return {
        "timestamp": outer_obj.get("timestamp"),
        "random": outer_obj.get("random"),
        "command": inner_obj.get("command", ""),
        "target": inner_obj.get("target", ""),
        "payload": inner_obj.get("payload", ""),
    }


# =========================
# WebSocket 任务
# =========================

async def heartbeat_loop(ws: aiohttp.ClientWebSocketResponse) -> None:
    while not ws.closed:
        await ws.send_str(HEARTBEAT_PREFIX + str(int(time.time())))
        await asyncio.sleep(5)


async def receive_loop(ws: aiohttp.ClientWebSocketResponse) -> None:
    async for msg in ws:
        if msg.type == aiohttp.WSMsgType.TEXT:
            text = msg.data

            if text.startswith(HEARTBEAT_PREFIX):
                #print("[recv heartbeat]", text)
                continue

            if text.startswith(DATA_PREFIX):
                print("[recv raw data]", text)

                try:
                    decoded = decrypt_packet_message(text)
                    print("[recv decoded]", decoded)
                except Exception as e:
                    print("[decrypt failed]", repr(e))

                continue

            print("[recv text]", text)

        elif msg.type == aiohttp.WSMsgType.ERROR:
            print("[ws error]", ws.exception())
            break

        elif msg.type in (
            aiohttp.WSMsgType.CLOSED,
            aiohttp.WSMsgType.CLOSE,
            aiohttp.WSMsgType.CLOSING,
        ):
            print("[ws closed]")
            break


async def input_send_loop(ws: aiohttp.ClientWebSocketResponse) -> None:
    """
    交互发送消息。

    输入格式：
        command target payload

    示例：
        shell phone hello
        open app com.example.demo
        ping server 123
    """
    while not ws.closed:
        line = await asyncio.to_thread(input, "请输入 command target payload > ")
        line = line.strip()

        if not line:
            continue

        if line.lower() in ("q", "quit", "exit"):
            await ws.close()
            break

        parts = line.split(" ", 2)

        command = parts[0] if len(parts) > 0 else ""
        target = parts[1] if len(parts) > 1 else ""
        payload = parts[2] if len(parts) > 2 else ""

        data_message = build_data_message(command, target, payload)

        await ws.send_str(data_message)

        print("[sent data]", data_message)


async def main() -> None:
    async with aiohttp.ClientSession() as session:
        async with session.ws_connect(WS_URL) as ws:
            print("[connected]", WS_URL)

            verify_message = build_verify_message()
            await ws.send_str(verify_message)
            print("[sent verify]", verify_message)

            heartbeat_task = asyncio.create_task(heartbeat_loop(ws))
            receive_task = asyncio.create_task(receive_loop(ws))
            input_task = asyncio.create_task(input_send_loop(ws))

            done, pending = await asyncio.wait(
                [heartbeat_task, receive_task, input_task],
                return_when=asyncio.FIRST_COMPLETED,
            )

            for task in pending:
                task.cancel()

            await ws.close()


if __name__ == "__main__":
    asyncio.run(main())