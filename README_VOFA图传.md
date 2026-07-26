# MaixCAM2 → VOFA+ WiFi 图传指南

本文整理自 Sipeed 官方 Wiki 与 VOFA+ 官方文档，包含：MaixCAM2 图传/WiFi 相关硬件说明、官方示例代码出处、VOFA+ 图传协议详解、以及本目录 `vofa_stream.py` 脚本的使用方法。

---

## 一、MaixCAM2 与图传/WiFi 相关的硬件

来源：[MaixCAM2 官方介绍页](https://wiki.sipeed.com/hardware/zh/maixcam/maixcam2.html)

| 组件 | 说明 |
|---|---|
| 主控 SoC | 爱芯元智 **AX630C**（1.2GHz 双核 A53 跑 Linux/Ubuntu + RISC-V E907 小核跑 RTT） |
| **无线网络** | **板载 WiFi6 + BLE5.4 模组**（图传主要走这条链路） |
| 有线网络 | 板载 6pin FPC 以太网接口（需外接 FPC 转 RJ45 模块，图传更稳时可用） |
| 摄像头 | 最高 8M(4K)@30fps，4-lane MIPI CSI，22Pin 接口，支持拆分双路 CSI |
| 硬件编解码 | **H.264 / H.265 / MJPEG 硬编解码**，最高 4K@30fps 编码——JPEG 图传就是靠它压缩，CPU 占用很低 |
| USB | Type-C USB2.0，支持 Device/Host（也可通过 USB 虚拟网卡（RNDIS/NCM）连电脑图传，不占 WiFi） |
| 内存/存储 | 1GB/4GB LPDDR4，32GB EMMC + TF 卡槽 |

对图传的意义：
- **WiFi6 带宽充裕**。640×480、质量80 的 JPEG 单帧约 30~60KB，30fps 大约 8~16Mbps，WiFi6 轻松承载；1080p 图传也可行。
- **JPEG 为硬件编码**，`img.to_jpeg()` 几乎不耗 CPU，主频率瓶颈通常在网络而非编码。
- 若 WiFi 环境干扰大，可改用 FPC 以太网或 USB 网卡，脚本无需修改（都是走 socket）。

## 二、官方软件文档与示例代码出处

| 文档 | 内容 | 链接 |
|---|---|---|
| 网络设置（WiFi） | `network.wifi.Wifi()` 连接热点示例 | [network_settings](https://wiki.sipeed.com/maixpy/doc/zh/network/network_settings.html) |
| JPEG 串流 | 摄像头取图→`to_jpeg()`→网络发送 / HTTP 推流示例 | [jpeg_streaming](https://wiki.sipeed.com/maixpy/doc/zh/video/jpeg_streaming.html) |
| socket 通信 | 设备端 TCP/UDP 用法 | [socket](https://wiki.sipeed.com/maixpy/doc/zh/network/socket.html) |
| RTSP/RTMP 串流 | 高分辨率高帧率的正规推流方案（VOFA+ 不支持，供备选） | [rtsp](https://wiki.sipeed.com/maixpy/doc/zh/video/rtsp_streaming.html) |

官方 WiFi 连接示例（原文照录）：

```python
from maix import network, err
w = network.wifi.Wifi()
print("ip:", w.get_ip())
e = w.connect("SSID", "PASSWORD", wait=True, timeout=60)
err.check_raise(e, "connect wifi failed")
print("ip:", w.get_ip())
```

官方摄像头 + JPEG 编码示例（原文精简）：

```python
from maix import camera
cam = camera.Camera(320, 240)
img = cam.read()
jpg_bytes = img.to_jpeg().to_bytes()
```

> 另外设备开机进入"设置"应用 → WiFi，可以扫二维码或手动输入密码连网，连接成功后界面会显示 IP。用这种方式连过网后，脚本里就不用再填 SSID/密码。

## 三、VOFA+ 图传协议详解

来源：VOFA+ 官方文档 [图片格式](https://www.vofa.plus/docs/learning/dataengines/picture_format/)、[justfloat](https://www.vofa.plus/docs/learning/dataengines/justfloat/)、[firewater](https://www.vofa.plus/docs/learning/dataengines/firewater/)、[image 控件](https://www.vofa.plus/docs/learning/widgets/image)

VOFA+ 的图传原理：**先发一个"图片前导帧"声明图片的 ID/大小/格式，紧接着把图片原始字节流发出去**。前导帧 + 图片数据合称"图片数据包"。两种协议引擎的前导帧格式不同：

### 1. JustFloat 引擎（二进制，推荐用于图传）

**曲线数据帧**：N 个小端 float + 4 字节帧尾：

```
[float ch0][float ch1]...[float chN]  [0x00 0x00 0x80 0x7F]
                                       ↑ 帧尾 = 小端 0x7F800000 (float +Inf)
```

**图片前导帧**：7 个小端 int32，以两个 `0x7F800000` 结尾：

| 偏移 | 字段 | 说明 |
|---|---|---|
| 0 | IMG_ID | 图片通道 ID，用于区分多路图像 |
| 4 | IMG_SIZE | 紧随其后的图片数据总字节数 |
| 8 | IMG_WIDTH | 图片宽度；**JPEG/PNG 等自带宽高的格式填 -1** |
| 12 | IMG_HEIGHT | 图片高度；同上填 -1 |
| 16 | IMG_FORMAT | 图片格式枚举，见下表 |
| 20 | 0x7F800000 | 约定的前导帧结尾（两个连续 +Inf） |
| 24 | 0x7F800000 | 同上 |

前导帧后紧跟 IMG_SIZE 字节的图片原始数据。Python 打包方式：

```python
struct.pack('<7i', img_id, size, -1, -1, 27, 0x7F800000, 0x7F800000)
```

### 2. FireWater 引擎（文本，简单直观）

**曲线数据帧**：`"任意前缀:ch0,ch1,...,chN\n"`（前缀和冒号可省略，`\n` 不可省略，前缀不能是 `image`）。

**图片前导帧**：一行文本，之后紧跟图片原始数据：

```
image:IMG_ID,IMG_SIZE,IMG_WIDTH,IMG_HEIGHT,IMG_FORMAT\n
```

### 3. IMG_FORMAT 常用取值

| 值 | 格式 | 备注 |
|---|---|---|
| **27** | **Format_JPG** | **本方案使用；宽高填 -1** |
| 28 | Format_PNG | 宽高填 -1 |
| 24 | Format_Grayscale8 | 8 位灰度裸数据，须填真实宽高 |
| 13 | Format_RGB888 | 24 位 RGB 裸数据，须填真实宽高 |
| 7 | Format_RGB16 | RGB565，须填真实宽高 |

完整枚举表见[官方图片格式文档](https://www.vofa.plus/docs/learning/dataengines/picture_format/)。

### 4. 协议注意事项

- **引擎必须两端一致**：脚本 `ENGINE` 与 VOFA+ 左下角选择的协议引擎必须相同，否则解析不出来。
- JustFloat 引擎收不到帧尾 `00 00 80 7F` 就不会解析，数据会堆爆缓冲区导致软件卡死——所以每帧必须完整发送。
- 图片数据包（前导帧+数据）中间**不能插入其他数据**；`vofa_stream.py` 把整包拼好后一次 `sendall`，天然满足。
- 图传**建议用 TCP**。UDP 丢包/乱序会让 VOFA+ 字节流错位，出现花屏甚至卡死；UDP 只适合发曲线数据。
- 正常的有限 float 曲线值不会撞上帧尾字节序列（0x7F800000 是 +Inf），不必担心误判。

## 四、使用方法（一步步来）

### 第 1 步：电脑端配置 VOFA+

1. 打开 VOFA+，数据接口类型选择 **TCP服务器**，监听端口填 `1347`（或自定），点击连接开始监听。
2. 协议引擎选择 **justfloat**（与脚本默认一致）。
3. `cmd` 里运行 `ipconfig`，记下电脑在局域网中的 IPv4 地址（如 `192.168.1.100`）。
4. 若连不上，检查 Windows 防火墙是否放行了 VOFA+ 的入站连接。

### 第 2 步：设备端配置并运行脚本

1. 打开本目录的 `vofa_stream.py`，修改顶部配置区：
   - `WIFI_SSID` / `WIFI_PASSWORD`：你的 WiFi（若已在设备"设置"应用里连过网，保持任意值即可，脚本会检测到已有 IP 直接跳过连接）；
   - `SERVER_IP`：第 1 步记下的电脑 IP；
   - `SERVER_PORT`：与 VOFA+ 监听端口一致。
2. 用 **MaixVision** 连接 MaixCAM2，把脚本传上去运行（或直接在 MaixVision 编辑器里运行）。
3. 串口/MaixVision 终端会依次打印 `WiFi 连接成功, ip: ...` 和 `已连接 VOFA+ ...`。

注意：**电脑和 MaixCAM2 必须在同一个局域网**（连同一个路由器/热点）。

### 第 3 步：VOFA+ 端查看画面

1. 右键工作区 → 添加 **image 控件**。
2. 在 image 控件上右键 → **指定图片** → 勾选图片通道 `0`（即脚本里的 `IMG_ID`，收到第一帧后才会出现）。
3. 画面即实时显示。再添加一个波形图控件可看到两条曲线：`ch0` = 实时帧率(fps)，`ch1` = 单帧 JPEG 大小(KB)。
4. 字节接收区建议勾选"十六进制"显示；可在接收区设置里隐藏图片数据包，避免刷屏。

### 调优建议

| 现象 | 处理 |
|---|---|
| 帧率低/卡顿 | 降低分辨率（`CAM_W/CAM_H` 改 320×240）或 `JPEG_QUALITY` 改 60；关闭 `SHOW_ON_SCREEN` |
| 画面糊 | 提高 `JPEG_QUALITY`（85~95）或分辨率 |
| 连不上 VOFA+ | 确认同一局域网、IP/端口正确、防火墙放行、VOFA+ 已点"连接"开始监听 |
| WiFi 不稳 | 靠近路由器；或改用 FPC 以太网 / USB 虚拟网卡，脚本不用改 |
| 多路图像 | 复制发送逻辑，用不同 `IMG_ID`，VOFA+ 里加第二个 image 控件绑定对应通道 |

### 备选：串口图传

同样的协议也可以走串口（VOFA+ 数据接口选"串口"），把脚本中 socket 发送换成 `maix.uart` 写入即可。但 MaixCAM2 串口波特率（常用 115200，最高几 Mbps）远低于 WiFi，只适合传小分辨率灰度图或低帧率场景，正常图传用 WiFi。

---

## 参考来源

- [MaixCAM2 官方介绍页 - Sipeed Wiki](https://wiki.sipeed.com/hardware/zh/maixcam/maixcam2.html)
- [MaixPy 网络设置（WiFi）](https://wiki.sipeed.com/maixpy/doc/zh/network/network_settings.html)
- [MaixPy JPEG 串流文档](https://wiki.sipeed.com/maixpy/doc/zh/video/jpeg_streaming.html)
- [VOFA+ 图片格式（IMG_FORMAT 枚举）](https://www.vofa.plus/docs/learning/dataengines/picture_format/)
- [VOFA+ JustFloat 协议](https://www.vofa.plus/docs/learning/dataengines/justfloat/)
- [VOFA+ FireWater 协议](https://www.vofa.plus/docs/learning/dataengines/firewater/)
- [VOFA+ image 控件](https://www.vofa.plus/docs/learning/widgets/image)
- [知乎：Vofa+玩耍指南（图像专题）](https://zhuanlan.zhihu.com/p/18418226374)
