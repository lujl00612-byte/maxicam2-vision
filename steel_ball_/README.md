# 钢珠(铁球)检测 · MaixCAM2 · YOLO26

一份开源分享，跑在 MaixCAM2 上的钢珠检测。**请照实理解：这不是我们最新/最强的模型，，放出来给大家参考学习。**


## 后续更新

这个模型会**持续为粉丝更新**——后面会放出更强的版本。
Star / 关注本仓库不迷路，新模型第一时间同步。

## 内容

```
code/    MaixCAM2 上板代码
  main.py    YOLO26 检测 + 串口上报，1024x768，含"滑行跟踪器"(小球漏检帧绿框不闪)
  app.yaml   MaixCAM App 描述
model/   模型（v5）
  v5_best.pt                 PyTorch 权重（需自行转 axmodel 才能上板）
  ball_v5_1024.mud           MaixCAM2 模型描述
  ball_v5_1024_npu.axmodel   NPU 量化模型（可直接上板）
  ball_v5_1024_vnpu.axmodel  VNPU 量化模型
data/
  real_field_sample/   237 张真实现场图 + YOLO 标签
    images/  labels/
  synth_field/         3000 张 copy-paste 合成（真实球重排到真实场景，偏 16-48px）
    images/  labels/
```

## 上板部署

1. 把 `model/` 里 3 个文件拷到板子 `/root/models/`：
   `ball_v5_1024.mud` / `ball_v5_1024_npu.axmodel` / `ball_v5_1024_vnpu.axmodel`
2. 跑 `code/main.py`（MaixVision 打开运行，或装成 App 放 `/maixapp/apps/`）。
3. 环境：MaixPy ≥ 4.12.5（需 YOLO26 支持）。

## 标签格式

YOLO 检测：每行 `0 cx cy w h`（归一化），class 0 = ball。

## 关键参数（main.py 顶部）

- `CONF_TH=0.20`；`IOU_TH=0.7`（yolo26 NMS-free 头，作用小）
- 跟踪器：`CONFIRM_HITS=2`、`COAST_MAX=8`、`EMA_ALPHA=0.5`
  —— 解决"小球绿框闪烁/偶尔消失"的关键：确认目标即使漏检帧也滑行保持不灭。
