import time

try:
    import uasyncio as asyncio
except ImportError:
    import asyncio


class AS608:
    PACKET_HEADER = b"\xEF\x01"
    PACKET_COMMAND = 0x01
    PACKET_DATA = 0x02
    PACKET_ACK = 0x07
    PACKET_END = 0x08

    def __init__(self, uart, address=0xFFFFFFFF, timeout_ms=3000, debug=True):
        self.uart = uart
        self.address = address
        self.timeout_ms = timeout_ms
        self.debug = debug

        self._log("AS608 async init ok")
        self._log("address: 0x%08X" % self.address)
        self._log("timeout_ms:", self.timeout_ms)

    async def send_command(self, command, params=b"", clear_rx=True):
        """
        异步发送命令包。

        command: 指令码，例如：
            0x01 -> PS_GetImage
            0x02 -> PS_GenChar
            0x04 -> PS_Search

        params: 指令参数，bytes 或 list[int]
        clear_rx: 发送前是否清空旧接收缓存
        """
        if isinstance(params, list):
            params = bytes(params)

        data = bytes([command]) + params
        packet_id = self.PACKET_COMMAND
        packet = self._make_packet(packet_id, data)

        if clear_rx:
            self.clear_rx()

        self._log("<--", self._hex(packet))
        self.uart.write(packet)

        # 让出调度权，避免阻塞其他协程
        await asyncio.sleep_ms(0)
        return packet

    async def send_data(self, data, is_end=False, clear_rx=False):
        """
        异步发送数据包或结束包。

        is_end=False -> 数据包，包标识 0x02
        is_end=True  -> 结束包，包标识 0x08

        注意：数据包通常跟在某些命令/应答之后发送，
        所以这里默认不清空 RX，避免误删模块刚返回的数据。
        """
        if isinstance(data, list):
            data = bytes(data)

        packet_id = self.PACKET_END if is_end else self.PACKET_DATA
        packet = self._make_packet(packet_id, data)

        if clear_rx:
            self.clear_rx()

        self._log("<--", self._hex(packet))
        self.uart.write(packet)

        await asyncio.sleep_ms(0)
        return packet

    async def get_response(self, timeout_ms=None):
        """
        异步获取 AS608 返回包。

        返回格式：
        {
            "address": 模块地址,
            "packet_id": 包标识，正常应答包为 0x07,
            "length": 包长度,
            "confirm_code": 确认码，应答包才有,
            "params": 返回参数,
            "payload": 确认码 + 返回参数，或数据包 payload,
            "raw": 完整原始包
        }
        """
        if timeout_ms is None:
            timeout_ms = self.timeout_ms

        self._log("[RX] wait response, timeout =", timeout_ms, "ms")

        header = await self._read_packet_header(timeout_ms)

        address = self._bytes_to_u32(header[2:6])
        packet_id = header[6]
        length = self._bytes_to_u16(header[7:9])

        self._log("[RX HEADER]", self._hex(header))
        self._log("[RX INFO] address=0x%08X packet_id=0x%02X length=%d"
                  % (address, packet_id, length))

        body = await self._read_exact(length, timeout_ms)
        raw = header + body

        self._log("[RX BODY]", self._hex(body))
        self._log("-->", self._hex(raw))

        if length < 2:
            raise Exception("包长度异常: %d" % length)

        payload = body[:-2]
        recv_checksum = self._bytes_to_u16(body[-2:])

        calc_checksum = (
            packet_id
            + header[7]
            + header[8]
            + sum(payload)
        ) & 0xFFFF

        self._log("[CHECKSUM] recv=0x%04X calc=0x%04X"
                  % (recv_checksum, calc_checksum))

        if recv_checksum != calc_checksum:
            raise Exception(
                "校验和错误: recv=0x%04X calc=0x%04X"
                % (recv_checksum, calc_checksum)
            )

        confirm_code = None
        params = b""

        if packet_id == self.PACKET_ACK:
            if len(payload) < 1:
                raise Exception("应答包 payload 为空")
            confirm_code = payload[0]
            params = payload[1:]
        else:
            params = payload

        self._log("[CONFIRM CODE]", confirm_code)
        self._log("[PARAMS]", self._hex(params))

        return {
            "address": address,
            "packet_id": packet_id,
            "length": length,
            "confirm_code": confirm_code,
            "params": params,
            "payload": payload,
            "raw": raw
        }

    async def _read_exact(self, size, timeout_ms):
        """
        异步读取指定长度。
        UART.read() 在 MicroPython 下可能立即返回 None，
        所以必须循环读；没有数据时 await，让出 CPU。
        """
        buf = bytearray()
        start = time.ticks_ms()

        self._log("[READ EXACT] need", size, "bytes")

        while len(buf) < size:
            chunk = self.uart.read(size - len(buf))

            if chunk:
                buf.extend(chunk)
                self._log("[RX CHUNK]", self._hex(chunk),
                          "total:", len(buf), "/", size)
            else:
                await asyncio.sleep_ms(2)

            if time.ticks_diff(time.ticks_ms(), start) > timeout_ms:
                self._log("[READ TIMEOUT] got:", self._hex(buf))
                raise Exception(
                    "读取超时: need=%d got=%d" % (size, len(buf))
                )

        return bytes(buf)

    async def _read_packet_header(self, timeout_ms):
        """
        异步等待 EF 01 包头，然后继续读取后 7 字节：
        地址 4 字节 + 包标识 1 字节 + 包长度 2 字节。
        """
        start = time.ticks_ms()
        state = 0
        header = bytearray()

        self._log("[WAIT HEADER] waiting EF 01 ...")

        while True:
            b = self.uart.read(1)

            if b:
                value = b[0]
                self._log("[RX BYTE] 0x%02X" % value)

                if state == 0:
                    if value == 0xEF:
                        header = bytearray([value])
                        state = 1

                elif state == 1:
                    if value == 0x01:
                        header.append(value)
                        rest = await self._read_exact(7, timeout_ms)
                        header.extend(rest)
                        return bytes(header)

                    elif value == 0xEF:
                        # 连续出现 EF，重新作为包头第 1 字节
                        header = bytearray([value])
                        state = 1

                    else:
                        header = bytearray()
                        state = 0

            else:
                await asyncio.sleep_ms(2)

            if time.ticks_diff(time.ticks_ms(), start) > timeout_ms:
                self._log("[TIMEOUT HEADER] current:", self._hex(header))
                raise Exception("等待 EF01 包头超时")

    def clear_rx(self):
        """
        清空串口接收缓存。
        这是立即操作，不需要 async。
        """
        try:
            while self.uart.any():
                old = self.uart.read()
                if old:
                    self._log("[CLEAR RX]", self._hex(old))
        except Exception as e:
            self._log("[CLEAR RX ERROR]", e)

    def _make_packet(self, packet_id, payload):
        length = len(payload) + 2
        length_bytes = self._u16(length)

        checksum = (
            packet_id
            + length_bytes[0]
            + length_bytes[1]
            + sum(payload)
        ) & 0xFFFF

        return (
            self.PACKET_HEADER
            + self._u32(self.address)
            + bytes([packet_id])
            + length_bytes
            + payload
            + self._u16(checksum)
        )

    def _u16(self, value):
        return bytes([
            (value >> 8) & 0xFF,
            value & 0xFF
        ])

    def _u32(self, value):
        return bytes([
            (value >> 24) & 0xFF,
            (value >> 16) & 0xFF,
            (value >> 8) & 0xFF,
            value & 0xFF
        ])

    def _bytes_to_u16(self, data):
        return (data[0] << 8) | data[1]

    def _bytes_to_u32(self, data):
        return (
            (data[0] << 24)
            | (data[1] << 16)
            | (data[2] << 8)
            | data[3]
        )

    def _hex(self, data):
        if data is None:
            return "None"
        return " ".join("%02X" % b for b in data)

    def _log(self, *args):
        if self.debug:
            print(*args)
