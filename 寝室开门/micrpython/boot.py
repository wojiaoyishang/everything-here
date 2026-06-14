import machine
from machine import UART, Pin
from as608 import AS608
import time
from servo import Servo
import uasyncio as asyncio

wdt = machine.WDT(timeout=30000)
servo = Servo(pin=23)
wake = Pin(15, Pin.IN)
led = machine.Pin(2, machine.Pin.OUT)
fp = AS608(UART(2, baudrate=57600, timeout=10), timeout_ms=3000, debug=False)
 
led.value(0)

async def verify_fingerprint(fp):
    # 1. 取图像
    await fp.send_command(0x01)
    resp = await fp.get_response()

    if resp["confirm_code"] == 0x02:
        return False, "没有手指"

    if resp["confirm_code"] != 0x00:
        return False, "取图失败: 0x%02X" % resp["confirm_code"]

    # 2. 生成特征，BufferID = 1
    await fp.send_command(0x02, b"\x01")
    resp = await fp.get_response()

    if resp["confirm_code"] != 0x00:
        return False, "生成特征失败: 0x%02X" % resp["confirm_code"]

    # 3. 搜索指纹
    # BufferID=1, StartPage=0, PageNum=300
    params = b"\x01\x00\x00\x01\x2C"

    await fp.send_command(0x04, params)
    resp = await fp.get_response()

    if resp["confirm_code"] == 0x00:
        data = resp["params"]

        finger_id = (data[0] << 8) | data[1]
        score = (data[2] << 8) | data[3]

        return True, {
            "finger_id": finger_id,
            "score": score
        }

    if resp["confirm_code"] == 0x09:
        return False, "没有搜索到匹配指纹"

    return False, "搜索失败: 0x%02X" % resp["confirm_code"]

async def flash_light(fast=True):
    """闪烁"""
    
    if fast:
        for _ in range(3):
            led.on()
            await asyncio.sleep_ms(100)
            led.off()
            await asyncio.sleep_ms(100)
    else:
        for _ in range(2):
            led.on()
            await asyncio.sleep_ms(100)
            led.off()
            await asyncio.sleep_ms(100)
        
        for _ in range(3):
            led.on()
            await asyncio.sleep_ms(1000)
            led.off()
            await asyncio.sleep_ms(1000)

async def open_door():
    """开门"""
    print("正在与舵机通讯执行开门操作......")
    
    asyncio.create_task(flash_light())
    
    print("Opening......")
    servo.write_angle(0, None)
    
    await asyncio.sleep_ms(5000)
    
    print("Closing......")
    servo.write_angle(180, None)

async def main():
    servo.write_angle(180, None)
    
    start_time = time.time()
    latest_check_time = time.time()

    while True:
        await asyncio.sleep_ms(50)
        
        if time.time() - start_time >= 5:
            wdt.feed()  # 喂狗
            start_time = time.time()
            led.value(not led.value())  # 指示工作状态
        
        if wake.value() and time.time() - latest_check_time > 1:  # 手机放上去了，准备效验指纹
            
            asyncio.create_task(flash_light(False))
            
            latest_check_time = time.time()
            print("高电平唤起检测......")
            
            success, result = await verify_fingerprint(fp)
            
            if success:
                print("指纹效验成功：\n",
                      "指纹ID:", result.get("finger_id", 0),
                      "分数:", result.get("score", 0))
                await open_door()
            else:
                print("验证失败：", result)
                
asyncio.run(main())

