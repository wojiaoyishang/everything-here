from new.as608 import AS608


def verify_fingerprint(fp):
    """
    验证指纹
    :param fp: AS608 对象
    :return:
        成功：{"ok": True, "finger_id": id, "score": score}
        失败：{"ok": False, "msg": "..."}
    """

    # 1. 采集图像 PS_GetImage = 0x01
    fp.send_command(0x01)
    resp = fp.get_response()

    if resp["confirm_code"] == 0x02:
        return {"ok": False, "msg": "传感器上没有手指"}

    if resp["confirm_code"] != 0x00:
        return {
            "ok": False,
            "msg": f"采集图像失败，错误码：0x{resp['confirm_code']:02X}"
        }

    # 2. 生成特征 PS_GenChar = 0x02，BufferID = 1
    fp.send_command(0x02, b"\x01")
    resp = fp.get_response()

    if resp["confirm_code"] != 0x00:
        return {
            "ok": False,
            "msg": f"生成特征失败，错误码：0x{resp['confirm_code']:02X}"
        }

    # 3. 搜索指纹 PS_Search = 0x04
    # 参数格式：
    # BufferID: 1 byte
    # StartPage: 2 bytes
    # PageNum: 2 bytes
    # 搜索 CharBuffer1，从第 0 页开始，搜索 300 枚
    params = b"\x01" + b"\x00\x00" + b"\x01\x2C"

    fp.send_command(0x04, params)
    resp = fp.get_response()

    if resp["confirm_code"] == 0x00:
        # 返回参数通常为：
        # PageID: 2 bytes
        # MatchScore: 2 bytes
        params = resp["params"]

        finger_id = int.from_bytes(params[0:2], "big")
        score = int.from_bytes(params[2:4], "big")

        return {
            "ok": True,
            "finger_id": finger_id,
            "score": score
        }

    elif resp["confirm_code"] == 0x09:
        return {"ok": False, "msg": "没搜索到匹配指纹"}

    else:
        return {
            "ok": False,
            "msg": f"搜索失败，错误码：0x{resp['confirm_code']:02X}"
        }


fp = AS608("COM5")

result = verify_fingerprint(fp)

if result["ok"]:
    print("验证成功")
    print("指纹ID：", result["finger_id"])
    print("匹配得分：", result["score"])
else:
    print("验证失败：", result["msg"])
