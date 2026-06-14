import serial


class AS608:
    """
    AS608 指纹模块串口通讯类

    对外业务方法只有三个：
    1. send_command()  发送命令包
    2. send_data()     发送数据包/结束包
    3. get_response()  获取并解析应答包
    """

    def __init__(self, port, baudrate=57600, timeout=1, address=0xFFFFFFFF):
        self.ser = serial.Serial(
            port=port,
            baudrate=baudrate,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=timeout
        )
        self.address = address

    def send_command(self, command, params=b""):
        """
        发送命令包

        :param command: 指令码，例如 PS_GetImage = 0x01
        :param params: 参数字节，例如 b'\\x01'
        :return: 实际发送的完整数据包 bytes
        """
        if isinstance(params, list):
            params = bytes(params)

        packet_id = 0x01
        payload = bytes([command]) + params

        length = len(payload) + 2
        length_bytes = length.to_bytes(2, "big")

        checksum = (
                           packet_id
                           + length_bytes[0]
                           + length_bytes[1]
                           + sum(payload)
                   ) & 0xFFFF

        packet = (
                b"\xEF\x01"
                + self.address.to_bytes(4, "big")
                + bytes([packet_id])
                + length_bytes
                + payload
                + checksum.to_bytes(2, "big")
        )

        self.ser.write(packet)
        self.ser.flush()
        return packet

    def send_data(self, data, is_end=False):
        """
        发送数据包或结束包

        :param data: 要发送的数据 bytes 或 list[int]
        :param is_end: False 表示普通数据包 0x02；
                       True 表示结束包 0x08
        :return: 实际发送的完整数据包 bytes
        """
        if isinstance(data, list):
            data = bytes(data)

        packet_id = 0x08 if is_end else 0x02
        payload = data

        length = len(payload) + 2
        length_bytes = length.to_bytes(2, "big")

        checksum = (
                           packet_id
                           + length_bytes[0]
                           + length_bytes[1]
                           + sum(payload)
                   ) & 0xFFFF

        packet = (
                b"\xEF\x01"
                + self.address.to_bytes(4, "big")
                + bytes([packet_id])
                + length_bytes
                + payload
                + checksum.to_bytes(2, "big")
        )

        self.ser.write(packet)
        self.ser.flush()
        return packet

    def get_response(self):
        """
        获取模块应答包，并校验包头、校验和

        :return:
        {
            "address": 模块地址,
            "packet_id": 包标识,
            "length": 包长度,
            "confirm_code": 确认码，应答包才有,
            "params": 返回参数,
            "payload": 原始有效载荷,
            "raw": 完整原始数据包
        }
        """
        header = self.ser.read(9)

        if len(header) != 9:
            raise TimeoutError("接收超时：未读到完整包头")

        if header[0:2] != b"\xEF\x01":
            raise ValueError(f"包头错误：{header[0:2].hex(' ').upper()}")

        address = int.from_bytes(header[2:6], "big")
        packet_id = header[6]
        length = int.from_bytes(header[7:9], "big")

        body = self.ser.read(length)

        if len(body) != length:
            raise TimeoutError("接收超时：未读到完整数据体")

        payload = body[:-2]
        received_checksum = int.from_bytes(body[-2:], "big")

        calc_checksum = (
                                packet_id
                                + header[7]
                                + header[8]
                                + sum(payload)
                        ) & 0xFFFF

        if received_checksum != calc_checksum:
            raise ValueError(
                f"校验和错误：收到 0x{received_checksum:04X}，"
                f"计算 0x{calc_checksum:04X}"
            )

        confirm_code = None
        params = b""

        if packet_id == 0x07 and len(payload) >= 1:
            confirm_code = payload[0]
            params = payload[1:]
        else:
            params = payload

        return {
            "address": address,
            "packet_id": packet_id,
            "length": length,
            "confirm_code": confirm_code,
            "params": params,
            "payload": payload,
            "raw": header + body
        }
