import spidev
import time
import argparse

# WS2812B 编码表（每个 WS2812 bit -> 3 个 SPI bit）
WS2812B_BIT_PATTERNS = {
    0: [1, 0, 0],  # "0"
    1: [1, 1, 0],  # "1"
}

def encode_ws2812_byte(byte):
    """把一个 8bit 数据转为 SPI 比特流"""
    bits = []
    for i in range(8):
        bit_val = (byte >> (7 - i)) & 1
        bits.extend(WS2812B_BIT_PATTERNS[bit_val])
    return bits

def encode_ws2812_data(rgb_data):
    """rgb_data = [(R,G,B), ...]"""
    spi_bits = []
    for (r, g, b) in rgb_data:
        # WS2812B 使用 GRB 顺序
        for val in (g, r, b):
            spi_bits.extend(encode_ws2812_byte(val))
    # 转成字节数组
    spi_bytes = []
    for i in range(0, len(spi_bits), 8):
        byte = 0
        for j in range(8):
            if i + j < len(spi_bits):
                byte = (byte << 1) | spi_bits[i+j]
        spi_bytes.append(byte)
    return spi_bytes

class WS2812B:
    def __init__(self, num_leds, spi_bus=0, spi_dev=0, spi_speed=2400000):
        self.num_leds = num_leds
        self.leds = [(0,0,0)] * num_leds  # 初始全灭
        self.spi = spidev.SpiDev()
        self.spi.open(1, 0)
        self.spi.max_speed_hz = spi_speed
        self.spi.mode = 0

    def set_pixel(self, index, r, g, b):
        """设置指定灯珠颜色 (0-based index)"""
        if 0 <= index < self.num_leds:
            self.leds[index] = (r, g, b)
        self.show()

    def clear(self):
        """全部清零"""
        self.leds = [(0,0,0)] * self.num_leds
        self.show()

    def show(self):
        """更新到灯带"""
        spi_data = encode_ws2812_data(self.leds)
        self.spi.xfer2(spi_data)
        time.sleep(0.001)  # reset > 50us

    def close(self):
        self.spi.close()
    
    def set_all_same_color(self, val_r, val_g, val_b):
        for i in range(self.num_leds):
            self.leds[i] = (val_r, val_g, val_b)
        self.show()





# 使用示例
if __name__ == "__main__":
    strip = WS2812B(num_leds=4)
    strip.set_pixel(0, 255, 225, 255)   # 第0颗 -> 白色
    # strip.set_pixel(1, 0, 255, 0)   # 第1颗 -> 绿色
    # strip.set_pixel(2, 0, 0, 255)   # 第2颗 -> 蓝色
    # strip.set_pixel(3, 255, 255, 0) # 第3颗 -> 黄色
    # strip.set_all_same_color(0, 255, 0)

    time.sleep(2)

    strip.clear()

    strip.close()
