# 松果货架顾问 · PineCAM Shelf Advisor

> 在超市货架前拍一张包装，松果 CAM 用 MiniCPM 读出配料表，对照家庭档案给出「能不能买」的绿 / 黄 / 红结论，还能语音播报。

「MiniCPM 火种计划」智能硬件赛道投稿作品 · 独立开发者：刘平

- GitHub：<https://github.com/visithink/pinecam-shopper>
- Gitee：<https://gitee.com/1062752411/pinecam-shopper>
- 演示视频：[docs/demo.mp4](docs/demo.mp4)（约 86 秒，1280×720，旁白 + 板端界面实拍）

![封面](docs/poster.jpg)

![结论页 · 盐焗混合坚果](docs/screenshots/02-scan-red-nuts.jpg)
![对比页](docs/screenshots/04-compare.jpg)

## 它解决什么问题

给孩子、孕妇或需要控糖的家人买预包装食品时，要同时看三件事：**配料表里的致敏原和忌口、营养成分表里的糖和钠、包装状态与保质期**。站在货架前眯着眼翻小字、心算额度，很累还容易漏。

松果货架顾问把这件事变成三步：**拍一张 → 识别这件 → 看结论（可选朗读）**。结论只有三种：

| 结论 | 含义 |
|---|---|
| 🟢 可以买 | 没有命中致敏原 / 忌口，糖钠在合理范围 |
| 🟡 可以买，适量 | 糖或钠偏高、占今日额度 ≥ 50%、含孕期需避开的配料、临期等 |
| 🔴 不建议买 | 命中过敏原（含「可能含微量」）、超今日糖额度、过期、包装异常（胀袋 / 破损） |

界面右侧最多 3 行理由，底部给出糖 / 钠 / 能量的每 100g 数值，并常驻「仅供参考，以包装标示为准」。

## 功能亮点

- **拍才发、点才读**：点「拍一张」只做定格预览（不上传）；点「识别这件」才把这一张 JPEG 发给云端；点「朗读」才把播报文字发给语音模型。
- **一次识别，两层信息**：MiniCPM-OCR-1.0 负责把标签文字读全，MiniCPM-V-4.7-1B 结合照片把内容抽成结构化 JSON 并检查包装是否胀袋 / 破损。
- **家庭档案本地判定**：致敏原、孕期忌口、每日糖 / 钠额度全部在板上用纯 Python 规则计算，离线也能算。内置示例家庭：小宝（3 岁，花生 / 乳过敏）、妈妈（孕期，避开酒精 / 植脂末 / 代可可脂，糖 25g/日、钠 2000mg/日）、爸爸（控糖，糖 25g/日）。
- **两款对比**：结果页点「对比上一件」，按 结论等级 → 糖 → 钠 的优先级自动给出「选哪款 + 一句理由」。
- **离线示例**：没有网络或个人 Key 时，「示例」里 7 个内置样例（燕麦片、坚果、酸奶、苏打饼干、软糖、米饼……）可以完整走完界面与规则。
- **危险提示不止看数字**：「本生产线也加工含花生的食品，可能含有微量花生」会被识别为致敏原提示并给出「建议避开」。

## 它是怎么工作的

```
松果 CAM（MaixCAM2 / MaixPy 4.12.6）
┌──────────────────────────────────────────────────────────────────┐
│ 摄像头取景 →「拍一张」定格预览（不上传）                              │
│      │ 点「识别这件」                                               │
│      ▼                                                             │
│  POST /v1/chat/completions  model=MiniCPM-OCR-1.0                 │
│      标签 Markdown 全文（配料表 / 致敏提示 / 营养成分表）              │
│      │                                                             │
│      ▼                                                             │
│  POST /v1/chat/completions  model=MiniCPM-V-4.7-1B                │
│      OCR 文本 + 照片 → 结构化 JSON（品名、配料、糖、钠、保质期…）      │
│  POST /v1/chat/completions  model=MiniCPM-V-4.7-1B  → 包装状态 JSON │
│      │                                                             │
│      ▼                                                             │
│  本地规则（纯 Python）：致敏原词典 + 微量提示 + 糖钠阈值 + 家庭额度     │
│      │ 绿 / 黄 / 红 + 最多 3 行理由 + 语音文案                       │
│      ▼                                                             │
│  640×480 触摸屏渲染  ·  点「朗读」→ POST /v1/audio/speech VoxCPM2    │
│  SSE 流式 WAV（48 kHz）→ 解析块头 → aplay 播放                       │
└──────────────────────────────────────────────────────────────────┘
```

模型接口为 MAP 的 OpenAI 兼容接口（`https://api.modelbest.cn`），使用个人 API Key（`Authorization: Bearer …`）。

## 硬件与运行环境

- 松果 CAM（PineaCAM，基于 Sipeed MaixCAM2 / AX630C，12.8 TOPS@INT4，Wi-Fi 6 + BT 5.4，2.4 英寸 640×480 触摸屏，双麦 + 1W 扬声器）
- 系统镜像 `maixcam2-2026-11-20-maixpy-v4.12.6`，MaixPy 4.12.6 / Python 3.13.2
- 应用是一个 MaixPy 单文件应用（`main.py` + `app.yaml` + `icon.png`），不依赖 PIL 等第三方库；渲染用 MaixPy 内置 `image` 绘制，字体用系统自带的思源黑体 `SourceHanSansCN-Regular.otf`，音频用 `aplay` 播放。

## 安装与使用

1. 板子连接电脑，进入开发模式（`mode enter`）。
2. 在开发包根目录安装：

   ```bash
   python -B pinecam-shopper/install.py install    # 新建 /maixapp/apps/pinecam_shopper 并刷新首页
   python -B pinecam-shopper/install.py update     # 已有安装时更新三件套（失败自动回滚）
   ```

3. 退出开发模式（`mode exit`），在首页点「松果货架顾问」图标。
4. 需要云端识别 / 朗读时：板子连上外网，并在电脑终端把自己在 [MAP 控制台](https://platform.modelbest.cn/) 创建的个人 API Key 写入板端 `/run/first_lens/key`（`python -B tools/board.py set-key`，输入不显示；`/run` 是内存目录，板子重启后需重设）。不配 Key 也能用「示例」离线体验。
5. 板上操作：`拍一张` → 检查定格照片 → `识别这件` → 看结论 → 可点 `朗读` / `对比上一件`；右上角 `退出`。一次启动识别一件，重启应用后「上一件」仍保留在 `/tmp/pinecam_shopper_last.json`。

修改家庭档案：编辑 `main.py` 里的 `PROFILE` 后重新 `update`。

## 规则速查

| 规则 | 阈值 / 条件 | 结论 |
|---|---|---|
| 致敏原（明确含有） | 命中家庭成员过敏原 | 🔴 |
| 致敏原（可能含微量） | 「可能含有 / 共线 / 本生产线 / 微量」小句命中 | 🔴 建议避开 |
| 忌口配料 | 配料表命中（如植脂末、酒精） | 按档案等级（默认 🟡） |
| 糖（每 100g） | ≤ 5g 低糖；> 15g 偏高；占某成员每日额度 ≥ 50% 🟡、≥ 100% 🔴 | 🟢 / 🟡 / 🔴 |
| 钠（每 100g） | ≤ 120mg 低钠；> 600mg 偏高 | 🟢 / 🟡 |
| 保质期 | ≤ 2 天临期 🟡；已过期 🔴 | 🟡 / 🔴 |
| 包装 | 胀袋 / 破损等 | 🔴 |
| 每份 vs 每 100g | 标签按「每份」标注时自动折算到每 100g | — |

## 实测记录与能力边界（截至 2026-12-23）

已验证（板上运行，松果 CAM / MaixPy 4.12.6）：

- 板上渲染 7 个离线样例界面（黄 / 红 / 绿、对比页）、相机实时预览、`拍一张` 可用；
- 应用三件套安装到 `/maixapp/apps/pinecam_shopper` 并刷新首页；
- 真实 MAP 接口（板上发起、个人 Key）：`MiniCPM-OCR-1.0` 约 2.9s 返回标签 Markdown 全文；`MiniCPM-V-4.7-1B` 约 1.7s 返回包装检查 JSON `{"ok": true, "issues": [], "confidence": 1}`；`VoxCPM2` 约 1.8s 通过 SSE 返回 48 kHz 单声道 16bit 流式 WAV（RIFF / data 长度字段为占位 `0xFFFFFFFF`）。

踩坑复盘：

- **MiniCPM-OCR-1.0 是文档解析模型，不按提示词输出 JSON**，返回的是标签 Markdown 全文 → 改成「OCR 出全文 → MiniCPM-V 结合照片抽 JSON 字段」，包装检查仍由 VLM 做。
- **VoxCPM2 的 SSE 返回的是流式 WAV**：头部长度是占位值、采样率 48000，用 `wave` 模块会读出 2147483647 帧 → 改为手工按块头找 `fmt ` / `data`，取 PCM 后按实际采样率交给 `aplay`。
- 板端 LED / 音频等外设是独占的：拍照后先 `cam.close()` 再请求；使用期间写 `/maixapp/modelbest/run/busy`，退出与超时都在 `finally` 里清理。
- 个人 Key 放在 `/run/first_lens/key`（tmpfs），板子重启即失效，需重新 `set-key`。

尚未验证 / 能力边界：

- 真实货架照片（反光、曲面、小字、多列营养表）还没有做大规模抽样评测，识别准确率以实测为准；看不清时应用会提示「没看清，请靠近一点重拍」。
- 结论是基于标签信息的规则判断，仅供参考，以包装标示为准，不构成医疗或营养建议。
- 端到端「拍照 → OCR → 抽取 → 规则 → 朗读播放」在板上用合成标签图跑通过单接口；完整链路复测需要板子有外网且已 `set-key`。

## 目录结构

```
pinecam-shopper/
├── main.py              # 板端单文件应用（界面、规则、模型调用、音频播放）
├── app.yaml             # MaixPy 应用元数据
├── icon.png             # 应用图标
├── install.py           # 电脑端：check / selftest / install / update
├── docs/
│   ├── demo.mp4         # 演示视频
│   ├── plan.md          # 项目规划与设计说明
│   └── screenshots/     # 板上真实渲染截图
├── README.md
└── LICENSE
```

电脑端快速自检：

```bash
python -B install.py check       # 核对三件套、id 与 PNG 头，检查语法
python -B install.py selftest    # 离线规则自测（7 个样例的结论 + 对比页）
```

## 许可

MIT License © 2026 刘平