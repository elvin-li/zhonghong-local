# ZhongHong Local VRF · 中弘中央空调本地直连

<p align="center">
  <img src="custom_components/zhonghong_local/brand/logo@2x.png" alt="ZhongHong Local VRF" width="520" />
</p>

<p align="center">
  <a href="https://github.com/elvin-li/zhonghong-local/actions/workflows/validate.yml"><img src="https://github.com/elvin-li/zhonghong-local/actions/workflows/validate.yml/badge.svg" alt="hassfest & HACS" /></a>
  <a href="https://github.com/elvin-li/zhonghong-local/actions/workflows/tests.yml"><img src="https://github.com/elvin-li/zhonghong-local/actions/workflows/tests.yml/badge.svg" alt="Tests" /></a>
  <a href="https://github.com/elvin-li/zhonghong-local/releases"><img src="https://img.shields.io/github/v/release/elvin-li/zhonghong-local" alt="Release" /></a>
  <a href="LICENSE"><img src="https://img.shields.io/github/license/elvin-li/zhonghong-local" alt="MIT License" /></a>
</p>

**纯本地、零第三方依赖、`<1 ms` 局域网直连**的 **中弘 / 中宏 (ZhongHong) VRF 中央空调网关** Home Assistant 自定义集成（支持大金、东芝、日立、三菱电机、三菱重工、格力、美的、海信等接入中弘网关的多联机系统）。

[中文说明](#-为什么需要-zhonghong-local) · [HACS 安装](#-安装步骤) · [配置指南](#️-图形化配置指南) · [English Documentation](#-english-documentation)

> [!IMPORTANT]
> **适用与不适用型号说明**
> - **适用型号**：带网口、支持中弘原生本地 V2.37 二进制协议（UDP `43708` / TCP `9999`）的网关（如 **B17** / `Keil-EWEB` 本地版固件等）。
> - **不适用型号**：**中弘 B19 米家 Wi-Fi / 蓝牙 Mesh 版**（如 `qdhkl.gateway.b19`、`b19m`、`b19p`、`b19s` 等，固件形如 `2.2.9_0001`）。这类设备走小米 MIoT / miio（UDP `54321`）或蓝牙 Mesh 协议，并未开放 `43708` / `9999` 端口（`ping` 通仅代表 ICMP 在线，不代表端口开放），请直接使用米家生态集成（如 **UniHome**、Xiaomi Home、Xiaomi Miot Auto）接入；另不含仅开放网页 HTTP `:80` 或 Modbus `:502` 的早期 / OEM 非标准型号。

---

## 🚀 为什么需要 `zhonghong-local`？

市面上常见的中弘 VRF 中央空调网关（尤其是近年出厂搭载 **`Keil-EWEB/2.1`** 嵌入式栈的 **B17 本地版固件**，如 `41.03.xx` 系列）在接入 Home Assistant 时长期存在三大痛点：

1. **官方内置 `zhong_hong` 集成失效（`TCP 9999` 端口关闭 / 单连接锁死）**：
   Home Assistant 旧版内置 `zhong_hong`（基于 `zhong-hong-hvac`）仅支持 `TCP :9999` 且只支持 YAML 配置。在大量 B17 本地版固件中，**`TCP 9999` 端口直接被固件关闭（Connection Refused）**；即便在开启 `9999` 的旧固件上，网关也只允许**唯一一个 TCP 客户端**，一旦打开厂商工具或调试端就会互相踢线。
2. **网页 CGI 轮询桥接（`HTTP 80`）高延迟与假死**：
   基于网关内置网页后台（`HTTP :80` CGI）抓取/轮询的方案受限于 MCU 单连接嵌入式 Web 栈，不仅轮询延迟高达数秒，并发控制多台室内机时还极易触发连接重置、丢指令甚至后台锁死。
3. **风速档位不全与总线拥塞丢包**：
   V2.37 / B17 固件实际具备 **7 档风速**（含 `0x06` 微风、`0x05` 中低速、`0x03` 中高速），且网关下挂 `4800 bps` RS-485 室内机总线——连续无间隔写入“开机 + 模式 + 温度”时极易冲掉队列指令。

### 核心技术突破：原生 `UDP :43708` + `TCP :9999` 双栈引擎

`zhonghong-local` 采用 Clean-room 纯 Python `asyncio` 重写（`manifest.json` 中 `"requirements": []`，**零外部 PyPI 依赖**，国内网络与低配盒子秒装）：

| 对比维度 | `zhonghong-local` (**UDP `:43708` 推荐**) | `zhonghong-local` (**TCP `:9999`**) | HA 内置 `zhong_hong` | HTTP `:80` 网页 CGI 桥接 |
| --- | --- | --- | --- | --- |
| **B17 / Keil-EWEB 新固件兼容** | **100% 原生支持** | 取决于固件是否开放 9999 | 不支持（连接被拒绝） | 勉强可用但极易阻塞 |
| **局域网指令往返延迟 (RTT)** | **`0.3 – 0.8 ms` (`<1 ms`)** | `1 – 3 ms` | `5 – 50 ms` | `500 – 3000+ ms` |
| **单连接占满 / 抢线问题** | **无（无状态数据报）** | 单 TCP 连接自动重连 | 单连接易断线僵死 | Web 后台单连接易卡死 |
| **配置方式** | **全 UI 向导 + 热修改 Options** | **全 UI 向导 + 热修改 Options** | 仅旧式 YAML | 外部桥接配置 |
| **网关地址与内机发现** | **自动识别 `0`/`1` + 自动发现内机** | **自动识别 `1`/`0` + 自动发现内机** | 需手动填网关地址 | 网页解析 |
| **多属性写入保护** | **`100 ms` 队列限速 + 7 字节回显校验** | **`100 ms` 队列限速 + 7 字节回显校验** | 无 | 无 |
| **风速档位与中文翻译** | **完整 7 档风速原生中文** | **完整 7 档风速原生中文** | 仅基础档位 | 视脚本而定 |

---

## ✨ 功能特性

- **双通道自动容错探测**：UI 配置时实时探测网关连通性；若误选了 `TCP`（而网关为仅开放 `UDP 43708` 的 B17 固件）或误选了 `UDP`，向导会**自动回退切换至可用通道**。
- **自动识别网关地址与硬件 UID**：UDP 握手自动发送 `0xB0` 读取 16 字节硬件 UID，并自动适配网关地址字节 `0` 或 `1`（无需手动猜测）。
- **室内机全自动发现 + 房间区域自动推断**：
  - 自动解析 `0x50/0x02` 总线在线表与 `0x50/0xFF` 状态帧，上线即生成实体；运行中新接入的内机也会动态注册。
  - 可选填写 `1-1=餐厅空调` 映射，自动根据前缀（`餐厅空调` → `餐厅`、`主卧中央空调` → `主卧`）设置 Home Assistant 设备的 `suggested_area`（建议区域）。
- **完整 `ClimateEntity` + `RestoreEntity`**：
  - 模式：`关闭 (off)`、`制冷 (cool)`、`制热 (heat)`、`除湿 (dry)`、`送风 (fan_only)`、`自动 (auto)`。
  - 温度：`16–32 °C` 目标温度调节（步进 `1 °C`）+ 实时回风室温监测，基于 Home Assistant `2026.9+` 原生温度接口（最低支持 `2026.9.0`）。
  - 7 档原生风速：`自动 (auto)`、`微风 (breeze)`、`低速 (low)`、`中低速 (medium_low)`、`中速 (medium)`、`中高速 (medium_high)`、`高速 (high)`。
  - 乐观更新 + 回显确认：点击面板瞬间响应，后台以 `100 ms` 间隔平滑下发 RS-485 指令并校验网关 7 字节回显；超时未回显自动回滚并报错提示，绝不“假开机”。
  - 重启状态恢复（`RestoreEntity`）：Home Assistant 重启瞬间自动恢复上次状态，首帧到达后无缝切换为网关实时数据。
- **诊断传感器与隐私脱敏**：
  - 每台室内机独立 **故障码传感器**（`0` = 正常，附带十六进制故障码属性，方便配置故障告警自动化）。
  - 网关 **局域网延迟 (RTT) 诊断传感器**（单位 `ms`，含 EWMA 平滑延迟、收包计数与会话计数）。
  - 支持 Home Assistant **下载诊断信息 (`diagnostics`)**，自动对网关 IP 与硬件序列号进行隐私脱敏（`**REDACTED**`）。

---

## 📦 安装步骤

### 方式一：通过 HACS 安装（推荐）

已安装 HACS 时，可点击按钮快速打开仓库：
[![在 HACS 中打开 ZhongHong Local VRF 仓库](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=zhonghong-local&category=integration)

1. 打开 Home Assistant 中的 **HACS** -> 点击右上角菜单 **Custom repositories（自定义存储库）**。
2. 填入仓库地址：`https://github.com/elvin-li/zhonghong-local`，类别选择 **Integration（集成）**，点击添加。
3. 在 HACS 中搜索 **`ZhongHong Local VRF`** 并点击下载（自动拉取 Release 独立压缩包 `zhonghong_local.zip`，零 pip 依赖）。
4. 重启 Home Assistant。

### 方式二：手动安装

1. 前往 [GitHub Releases](https://github.com/elvin-li/zhonghong-local/releases) 下载最新版本的 `zhonghong_local.zip`。
2. 解压至 Home Assistant 配置目录下的 `custom_components/zhonghong_local/`（确保 `custom_components/zhonghong_local/manifest.json` 存在）。
3. 重启 Home Assistant。

---

## ⚙️ 图形化配置指南

可点击按钮直接添加集成（或按下面步骤手动添加）：
[![添加 ZhongHong Local VRF 集成](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=zhonghong_local)

1. 进入 **设置 (Settings) -> 设备与服务 (Devices & Services) -> 添加集成 (Add Integration)**。
2. 搜索 **`ZhongHong Local VRF`** 或 **`中弘中央空调本地直连`**。
3. 按提示填写表单：
   - **网关 IP 地址 (`host`)**：例如 `10.0.0.9`（建议在路由器中为中弘网关绑定固定 DHCP 静态 IP）。
   - **本地传输协议 (`transport`)**：默认并强烈推荐选择 **`UDP 43708`**。
   - **端口 (`port`)**：保持 `0` 即可（UDP 自动使用 `43708`，TCP 自动使用 `9999`）。
   - **网关地址 (`gateway_addr`)**：保持 `0` 即可（握手阶段自动识别地址 `0` 或 `1`）。
   - **室内机名称映射 (`unit_names`，可选)**：每行一台，格式为 `外机号-内机号=房间空调名`，例如：
     ```text
     1-1=客厅空调
     1-2=餐厅空调
     1-3=主卧空调
     1-4=书房空调
     ```
     *提示：即使完全留空，集成也会自动发现总线上所有在线室内机（默认命名为 `AC 1-1`（实体 ID `climate.ac_1_1`）等），后续随时可在集成页面点击 **配置 (Configure)** 补充或修改名称！*

---

## 🔬 协议速览（Clean-room V2.37 + B17）

所有本地帧均遵循统一二进制格式：`gateway | function | control | count | payload... | checksum`（`checksum = sum(前序所有字节) & 0xFF`）：

- **网关 UID 查询（UDP `43708`）**：发送 `FF B0 00 00 00 00 AF` -> 返回 16 字节网关硬件唯一标识。
- **总线在线列表查询**：`GW 50 02 FF FF FF CS` -> 返回 `count` 组 3 字节记录 `outdoor, indoor, online`（`0x01` 在线，`0x02` 离线）。
- **全量状态同步查询**：`GW 50 FF FF FF FF CS` -> 返回 `count` 组 10 字节记录 `outdoor, indoor, power, target_c, mode, fan, room_c, error, swing, flags`。
- **单机控制指令**：`0x31` 开关、`0x32` 目标温度 (`16–32`)、`0x33` 模式、`0x34` 风速、`0x35` 摆风；网关原样回显 7 字节确认帧。

---

## 🛠️ 常见问题排查 (Troubleshooting)

- **提示“无法连接到中弘网关 (`cannot_connect`)”**：
  1. 确认 Home Assistant 与中弘网关处于同一局域网（或跨 VLAN 已放行 `UDP 43708` / `TCP 9999`）。
  2. 若之前启用了 Home Assistant 内置 YAML 版 `zhong_hong` 集成且使用 `TCP 9999`，请先注释移除旧配置——推荐直接改用本集成的 **`UDP 43708`** 模式，完全不受单 TCP 连接限制。
  3. 确认你的网关不是 **B19 米家 Wi-Fi / 蓝牙 Mesh 版**（如 `qdhkl.gateway.b19` / `b19m` / `b19p` / `b19s`）或仅支持 HTTP `:80` / Modbus `:502` 的定制 OEM 型号——这些型号不开放中弘 `UDP 43708` / `TCP 9999` 本地二进制协议，请改用米家生态集成（如 **UniHome**、Xiaomi Home、Xiaomi Miot Auto）接入。
- **部分室内机显示“不可用 (`unavailable`)”**：
  说明网关 RS-485 总线（`0x50/0x02`）汇报该内机当前断电或离线（`online = 0x02`）。待室内机恢复供电通信后将自动恢复在线。

---

## 🌐 English Documentation

**ZhongHong Local VRF (`zhonghong_local`)** is a clean-room, zero-dependency (`"requirements": []`), **`<1 ms` local LAN** Home Assistant custom integration for **ZhongHong (中弘/中宏) VRF central air-conditioning gateways**.

> [!IMPORTANT]
> **Compatibility Notice:** Mijia Wi-Fi / BLE Mesh **B19** gateways (such as `qdhkl.gateway.b19`, `b19m`, `b19p`, `b19s` with firmware like `2.2.9_0001`) are **not supported**. They speak Xiaomi MIoT / miio (UDP `54321`) or BLE Mesh instead of ZhongHong binary UDP `43708` / TCP `9999` (ICMP `ping` succeeding does not mean those ports are open) — integrate them through a Xiaomi / Mijia integration (e.g., **UniHome** or **Xiaomi Home**) instead. Legacy/OEM variants exposing only HTTP `:80` or Modbus `:502` are also excluded.

### Why `zhonghong-local`?

- **Solves Keil-EWEB / B17 Firmware Lock-outs**: Many modern ZhongHong VRF gateways (such as `Keil-EWEB/2.1` B17 local firmwares `41.xx`) **disable TCP port `9999` entirely**, breaking Home Assistant's legacy YAML-only `zhong_hong` integration, while HTTP `:80` CGI scraping suffers from multi-second latency and single-connection drops.
- **Native Binary `UDP :43708` + `TCP :9999`**: Speaks the native binary protocol over **UDP `43708`** (`0.3–0.8 ms` LAN RTT, stateless, works on every B17 firmware) as well as persistent **TCP `9999`** push sockets.
- **Zero Configuration Headaches**:
  - Full UI `ConfigFlow` and `OptionsFlow` with live connection validation.
  - Automatic **UDP `43708` <-> TCP `9999` fallback** during setup if the wrong mode is chosen.
  - Auto-detection of `gateway_addr` (`0` vs `1`) and 16-byte gateway UID (`0xB0`).
  - Automatic indoor unit discovery from VRF bus frames (`0x50/0x02` & `0x50/0xFF`), plus optional `1-1=Dining Room AC` mapping with automatic `suggested_area` room inference.
- **Rock-solid VRF Bus Control**:
  - Full `ClimateEntity` + `RestoreEntity` (`OFF`, `COOL`, `HEAT`, `DRY`, `FAN_ONLY`, `AUTO`, `16–32 °C` step `1 °C`, 7 fan modes: `auto`, `breeze`, `low`, `medium_low`, `medium`, `medium_high`, `high`).
  - Optimistic updates paired with 7-byte write echo confirmation and `100 ms` write pacing (`min_command_gap = 0.1 s`) to protect the gateway's 4800 bps RS-485 bus queue.
  - Per-unit fault code sensor, gateway RTT (`ms`) diagnostic sensor, and IP-redacted Home Assistant diagnostics.

### Installation (HACS)

If HACS is installed, open the repository with one click:
[![Open in HACS](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=zhonghong-local&category=integration)

1. In **HACS**, add `https://github.com/elvin-li/zhonghong-local` as a **Custom Repository** (Category: **Integration**).
2. Install **ZhongHong Local VRF** and restart Home Assistant.
3. Go to **Settings -> Devices & Services -> Add Integration -> ZhongHong Local VRF**, enter your gateway IP (for example `10.0.0.9`), keep transport on **UDP 43708** (default), and submit.

Or add the integration directly:
[![Add integration to Home Assistant](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=zhonghong_local)

---

## 📄 License

Released under the [MIT License](LICENSE). Copyright (c) 2026 elvin-li.
