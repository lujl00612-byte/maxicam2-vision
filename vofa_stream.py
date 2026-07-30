'''
MaixCAM2 --WiFi--> VOFA+ 图传脚本 (MaixPy)

功能:
  1. 连接 WiFi (若已在"设置"应用中连过网, 会直接复用已有连接)
  2. 摄像头取图 -> 硬件 JPEG 编码
  3. 按 VOFA+ 图片协议(JustFloat 或 FireWater 引擎)通过 TCP 发送到电脑上的 VOFA+
  4. 同时发送 fps / JPEG大小 两条曲线数据, 可在 VOFA+ 波形图中查看
  5. 设备屏幕同步预览

VOFA+ 端配置(电脑):
  - 数据接口选 "TCP服务器", 监听端口与下方 SERVER_PORT 一致
  - 协议引擎选择与下方 ENGINE 一致 (justfloat 或 firewater)
  - 添加 image 控件, 右键 -> 指定图片 -> 勾选图片通道(IMG_ID)
'''

from maix import camera, display, network, err, app, time
import socket
import struct

# ============================ 配置区 ============================
WIFI_SSID     = "你的WiFi名称"        # 已在设备"设置"应用连过网可不填
WIFI_PASSWORD = "你的WiFi密码"

SERVER_IP   = "10.200.154.100"        # 运行 VOFA+ 的电脑 IP (当前为 USB NCM 直连地址)
SERVER_PORT = 1347                   # VOFA+ TCP服务器 监听端口

ENGINE = "justfloat"                 # "justfloat" 或 "firewater", 必须与 VOFA+ 所选协议引擎一致

CAM_W, CAM_H   = 640, 480            # 采集分辨率, 图传卡顿可降为 320x240
JPEG_QUALITY   = 80                  # JPEG 压缩质量 1~100, 越大越清晰、带宽越高
IMG_ID         = 0                   # VOFA+ 图片通道 ID
SHOW_ON_SCREEN = False               # SSH/后台运行时关闭，避免与设备桌面争用显示输出
# ===============================================================

FMT_JPG = 27                         # VOFA+ ImgFormat 枚举: Format_JPG = 27
JUSTFLOAT_TAIL = b'\x00\x00\x80\x7f' # JustFloat 帧尾 (小端 0x7F800000, 即 float +Inf)


def wifi_connect():
    w = network.wifi.Wifi()
    ip = w.get_ip()
    if ip:
        print("WiFi 已连接, ip:", ip)
        return ip
    print("正在连接 WiFi:", WIFI_SSID)
    e = w.connect(WIFI_SSID, WIFI_PASSWORD, wait=True, timeout=60)
    err.check_raise(e, "WiFi 连接失败, 请检查账号密码")
    ip = w.get_ip()
    print("WiFi 连接成功, ip:", ip)
    return ip


def build_image_packet(jpg_bytes):
    '''图片数据包 = 前导帧 + JPEG 原始数据
    JPEG 自带宽高信息, 前导帧中 IMG_WIDTH/IMG_HEIGHT 填 -1 即可'''
    if ENGINE == "justfloat":
        # 前导帧: 7 个小端 int32 {ID, SIZE, W, H, FORMAT, 0x7F800000, 0x7F800000}
        pre = struct.pack('<7i', IMG_ID, len(jpg_bytes), -1, -1, FMT_JPG,
                          0x7F800000, 0x7F800000)
    else:
        # FireWater 前导帧: "image:ID,SIZE,W,H,FORMAT\n"
        pre = ("image:%d,%d,-1,-1,%d\n" % (IMG_ID, len(jpg_bytes), FMT_JPG)).encode()
    return pre + jpg_bytes


def build_channels_frame(values):
    '''曲线数据帧, values 为若干 float 通道'''
    if ENGINE == "justfloat":
        return struct.pack('<%df' % len(values), *values) + JUSTFLOAT_TAIL
    else:
        # FireWater 前缀不能是 "image", 其余随意
        return ("stat:" + ",".join("%.3f" % v for v in values) + "\n").encode()


def encode_jpeg(img):
    try:
        return img.to_jpeg(JPEG_QUALITY).to_bytes()
    except TypeError:   # 旧版 MaixPy to_jpeg 不带 quality 参数
        return img.to_jpeg().to_bytes()


def try_connect():
    try:
        s = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        s.settimeout(5)
        s.connect((SERVER_IP, SERVER_PORT))
        s.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        print("已连接 VOFA+ %s:%d" % (SERVER_IP, SERVER_PORT))
        return s
    except OSError as e:
        print("连接 VOFA+ 失败(%s), 2秒后重试..." % e)
        try:
            s.close()
        except Exception:
            pass
        return None


def main():
    wifi_connect()
    cam = camera.Camera(CAM_W, CAM_H)
    disp = display.Display() if SHOW_ON_SCREEN else None
    sock = None
    last_ms = time.ticks_ms()

    while not app.need_exit():
        if sock is None:
            sock = try_connect()
            if sock is None:
                time.sleep(2)
                continue

        img = cam.read()
        jpg = encode_jpeg(img)

        now = time.ticks_ms()
        fps = 1000.0 / max(now - last_ms, 1)
        last_ms = now

        # 图片包和曲线帧都是完整帧, 拼在一起一次发出, 避免半包
        packet = build_image_packet(jpg) + build_channels_frame([fps, len(jpg) / 1024.0])
        try:
            sock.sendall(packet)
        except OSError as e:
            print("发送失败(%s), 准备重连..." % e)
            try:
                sock.close()
            except Exception:
                pass
            sock = None
            continue

        if disp:
            disp.show(img)

    if sock:
        sock.close()
    print("已退出")


if __name__ == '__main__':
    main()
