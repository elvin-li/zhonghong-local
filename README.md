# ZhongHong Local VRF · 中弘中央空调本地直连

<p align="center">
  <img src="custom_components/zhonghong_local/brand/logo@2x.png" alt="ZhongHong Local VRF" width="520" />
</p>

<p align="center">
  <a href="https://github.com/elvin-li/zhonghong-local/actions/workflows/validate.yml"><img src="https://github.com/elvin-li/zhonghong-local/actions/workflows/validate.yml/badge.svg" alt="hassfest & HACS" /></a>
  <a href="https://github.com/elvin-li/zhonghong-local/actions/workflows/tests.yml"><img src="https://github.com/elvin-li/zhonghong-local/actions/workflows/tests.yml/badge.svg" alt="Tests" /></a>
  <a href="https://github.com/elvin-li/zhonghong-local/releases"><img src="https://img.shields.io/github/v/release/elvin-li/zhonghong-local?style=flat-square&label=Release" alt="Release" /></a>
  <a href="https://www.home-assistant.io/"><img src="https://img.shields.io/badge/Home%20Assistant-2026.9.0%2B-41BDF5?style=flat-square&logo=home-assistant" alt="Home Assistant 2026.9.0+" /></a>
  <img src="https://img.shields.io/badge/Dependencies-Zero%20(stdlib%20only)-2EA043?style=flat-square" alt="Zero Dependencies" />
  <a href="LICENSE"><img src="https://img.shields.io/github/license/elvin-li/zhonghong-local?style=flat-square" alt="MIT License" /></a>
</p>

<p align="center">
  <a href="https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=zhonghong-local&category=integration"><img src="https://my.home-assistant.io/badges/hacs_repository.svg" alt="Open in HACS / Marketplace" /></a>
  &nbsp;
  <a href="https://my.home-assistant.io/redirect/config_flow_start/?domain=zhonghong_local"><img src="https://my.home-assistant.io/badges/config_flow_start.svg" alt="Add Integration" /></a>
</p>

<p align="center">
  <a href="#简体中文">简体中文</a> &nbsp;|&nbsp; <a href="#english">English</a>
</p>

---

## 简体中文

**纯本地、零外部三方库依赖、`<1 ms` 局域网直连**的 **中弘 / 中宏（ZhongHong）VRF 中央空调网关** Home Assistant 自定义集成（支持接入中弘网关的大金、东芝、日立、三菱电机、三菱重工、格力、美的、海信等多联机系统及挂接中弘网口网关的商用两联供/水机风盘，要求 Home Assistant `2026.9.0` 或更高版本）。

> [!IMPORTANT]
> **适用与不适用型号说明**
> - **适用型号**：具备网口并开放中弘原生 V2.37 本地二进制协议（UDP `43708` / TCP `9999`）的网关，包括 **B17 / `Keil-EWEB`** 本地版固件、**`HAIF-Hi32`** RS-485 网口网关，以及前端挂接中弘网口网关的商用多联机与水机末端。
> - **不适用型号**：**中弘 B19 米家 Wi-Fi / 蓝牙 Mesh 版**（如 `qdhkl.gateway.b19`、`b19m`、`b19p`、`b19s` 等，固件形如 `2.2.9_0001`）。这类网关采用小米 MIoT / miio（UDP `54321`）或 BLE Mesh 协议，未开放 `43708` / `9999` 端口（`ping` 通仅代表 ICMP 可达），请直接使用 **UniHome** 或 Xiaomi Home 等米家集成；另不含仅开放网页 HTTP `:80` 或纯裸 Modbus `:502`（无中弘网口网关）的型号。

### 为什么选择 `zhonghong-local`？

1. **突破官方内置 `zhong_hong` 限制**：Home Assistant 内置旧版 `zhong_hong` 仅支持 YAML 与 `TCP :9999`；面对关闭了 TCP `9999` 的大量 B17 / `Keil-EWEB` 本地固件会直接连接被拒，即便在开启 TCP `9999` 的网关上也只能维持单连接，极易与调试工具或重启断连冲突。
2. **告别 HTTP `:80` CGI 轮询延迟与假死**：基于网页后台抓取的桥接方案受限于 MCU 单线程 Web 栈，轮询延迟常达数秒，并发控多台内机容易丢指令或锁死网页服务。
3. **全面兼容 V2.37 + `HAIF-Hi32` 协议栈**：采用纯 Python `asyncio` Clean-room 重写（`manifest.json` 中 `"requirements": []`），完整支持 **7 档风速**、V2.37 `0x50/0x04` 厂家 ASCII 故障码、TCP `15 s` 独立全量同步、写后主动回读以及 `HAIF-Hi32` `0x02` 空槽位精准过滤。

| 对比维度 | `zhonghong-local` (**UDP `:43708` 推荐**) | `zhonghong-local` (**TCP `:9999`**) | HA 内置 `zhong_hong` | HTTP `:80` 网页 CGI |
| --- | --- | --- | --- | --- |
| **B17 / `Keil-EWEB` 新固件** | **100% 原生支持** | 视网关是否开启 9999 | 不支持（连接被拒） | 易拥塞卡死 |
| **`HAIF-Hi32` RS-485 网关** | 自动回退 / 支持双栈 | **单帧 Pacing + 15s 同步 + 写后回读** | 易丢失/状态不更新 | 不适用 |
| **局域网指令往返延迟 (RTT)** | **`0.3 – 0.8 ms` (`<1 ms`)** | `1 – 3 ms` | `5 – 50 ms` | `500 – 3000+ ms` |
| **单连接占满 / 抢线** | **无（无状态数据报）** | 自动重连与心跳隔离 | 单连接易僵死 | Web 栈易锁死 |
| **配置与发现** | **全 UI 向导 + 自动识别 `0`/`1`/`2` + 自动分区** | **全 UI 向导 + 自动识别 `1`/`0`/`2` + 自动分区** | 仅旧式 YAML | 外部脚本配置 |
| **多属性写入保护** | **`100 ms` 队列限速 + 7 字节回显校验** | **`100 ms` 队列限速 + 7 字节回显校验** | 无 | 无 |
| **风速与故障诊断** | **完整 7 档中文风速 + `0x50/0x04` 故障码** | **完整 7 档中文风速 + `0x50/0x04` 故障码** | 仅基础档位 | 视脚本而定 |

### 核心特性

- **双通道自动探测与回退**：ConfigFlow 实时探测网关，选错 `UDP 43708` / `TCP 9999` 时自动切换至可用端口；TCP 探测采用单帧 RS-485 错峰节奏并自动适配 `0` / `1` / `2` 网关地址，UDP 自动通过 `0xB0` 获取 16 字节硬件 UID。
- **精准内机发现与防幽灵过滤**：
  - 自动解析 `0x50/0x02` 总线在线表与 `0x50/0xFF` 状态帧，上线即创建实体，动态支持新接入内机。
  - 将状态字节 `0x02` 严格识别为离线/空槽位，避免 `HAIF-Hi32` 后台扫盘未接槽位产生多余幽灵空调实体，并在收到总线在线列表后自动清理历史未配置幽灵设备。
  - 默认生成简洁规范的 `AC X-Y` 名称（`climate.ac_x_y`），启动时自动将未手动改名的 `kong_diao_*` 实体无缝迁移为 `ac_*`；支持可选配置 `1-1=餐厅空调` 自动匹配设备 `suggested_area`（`餐厅空调` -> `餐厅`）。
- **完整 `ClimateEntity` + `RestoreEntity` 控制**：
  - 支持 `关闭 (off)`、`制冷 (cool)`、`制热 (heat)`、`除湿 (dry)`、`送风 (fan_only)`、`自动 (auto)`、`16–32 °C`（步进 `1 °C`）控温、带 `int8` 符号位与传感器异常过滤的实时室温。
  - 完整 **7 档风速**：`自动 (auto)`、`微风 (breeze)`、`低速 (low)`、`中低速 (medium_low)`、`中速 (medium)`、`中高速 (medium_high)`、`高速 (high)`。
  - 乐观 UI 更新 + `100 ms` 队列防冲突 + 7 字节网关回显校验；TCP 模式提供不受心跳干扰的 `15 s` 独立全量刷新与控制后 `+1.5 s / +4.5 s` 主动回读；HA 重启即刻恢复上次状态并在首帧到达后切回实时值。
- **丰富诊断与隐私脱敏**：
  - 每台内机配备独立 **故障码传感器**（支持 V2.37 `0x50/0x04` 厂家 ASCII 故障码属性 `manufacturer_fault_code`）。
  - 网关 **RTT 延迟（ms）诊断传感器**（含 EWMA 平滑均值、收包与会话统计）。
  - 支持 Home Assistant **下载诊断信息 (`diagnostics`)**，自动对网关 IP 与序列号脱敏（`**REDACTED**`）。

### 安装步骤

#### 方式一：HACS / Home Assistant 内置 Marketplace（推荐）

1. 点击页面顶部 **Open in HACS / Marketplace** 按钮，或在 **HACS / Marketplace** 右上角添加自定义存储库 `https://github.com/elvin-li/zhonghong-local`（类别选择 **Integration / 集成**）。
2. 搜索 **`ZhongHong Local VRF`** 并下载（直接拉取独立发版包 `zhonghong_local.zip`，零 `pip` 依赖）。
3. 重启 Home Assistant（需 **Home Assistant `2026.9.0` 及以上**）。

#### 方式二：手动安装

1. 前往 [GitHub Releases](https://github.com/elvin-li/zhonghong-local/releases) 下载最新 `zhonghong_local.zip`。
2. 解压至 HA 配置目录 `custom_components/zhonghong_local/`（确保存在 `manifest.json`）。
3. 重启 Home Assistant。

### 图形化配置指南

进入 **设置 (Settings) -> 设备与服务 (Devices & Services) -> 添加集成 (Add Integration)**，搜索 **`ZhongHong Local VRF`** 或 **`中弘中央空调本地直连`**：

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| **网关 IP 地址 (`host`)** | 必填 | 网关局域网 IP（建议在路由器绑定静态 DHCP IP，如 `10.0.0.9`） |
| **本地传输协议 (`transport`)** | `UDP 43708` | 强烈推荐默认 `UDP 43708`；纯 TCP 网关如 `HAIF-Hi32` 会自动适配 `TCP 9999` |
| **端口 (`port`)** | `0` | 保持 `0` 即自动对应 UDP `43708` / TCP `9999` |
| **网关地址 (`gateway_addr`)** | `0` | 保持 `0` 即可在握手时自动识别 `0` / `1` / `2` |
| **室内机名称映射 (`unit_names`)** | 可选 | 每行一台（如 `0-0=客厅空调`、`0-1=餐厅空调`），支持自动推断房间分区 |

> *提示：留空 `unit_names` 也会自动发现全部在线内机（默认命名为 `AC 1-1`、实体 ID `climate.ac_1_1`），随时可在集成页点击 **配置 (Configure)** 增改名称。*

### 协议速览（Clean-room V2.37 + B17）

所有本地帧遵循二进制结构：`gateway | function | control | count | payload... | checksum`（`checksum = sum(前序字节) & 0xFF`）：

- **网关 UID 查询（UDP `43708`）**：`FF B0 00 00 00 00 AF` -> 返回 16 字节硬件 UID。
- **总线在线表**：`GW 50 02 FF FF FF CS` -> 返回 `count` 组 3 字节记录 `outdoor, indoor, online`（`0x01` 在线，`0x02` 离线）。
- **全量状态同步**：`GW 50 FF FF FF FF CS` -> 返回 `count` 组 10 字节记录 `outdoor, indoor, power, target_c, mode, fan, room_c, error, swing, flags`。
- **厂家故障码（V2.37 OEM）**：`GW 50 04 FF FF FF CS` -> 返回 `count` 组 10 字节记录（含 8 字节 ASCII 故障字符串）。
- **控制指令**：`0x31` 开关、`0x32` 目标温度 (`16–32`)、`0x33` 模式、`0x34` 风速、`0x35` 摆风；网关原样回显 7 字节确认帧。

### 常见问题排查

- **无法连接 (`cannot_connect`)**：确认 HA 与网关同网段（跨 VLAN 放行 `UDP 43708` / `TCP 9999`）；若正运行旧 YAML 版 `zhong_hong` 占用唯一 TCP `9999` 连接，请先注释移除旧配置并重载；确认网关非 B19 米家 Wi-Fi/Mesh 版或纯 HTTP `:80` / Modbus `:502` 型号。
- **部分内机显示 `unavailable`**：总线在线表（`0x50/0x02`）汇报该内机当前离线或断电（`0x02`），恢复通电通信后自动上线。

---

## English

**Zero-dependency (`"requirements": []`), local-first, `<1 ms` LAN** Home Assistant integration for **ZhongHong (中弘/中宏) VRF central air-conditioning gateways** (supporting Daikin, Toshiba, Hitachi, Mitsubishi Electric, Mitsubishi Heavy, Gree, Midea, Hisense VRF systems and commercial hydronic/FCU systems bridged via ZhongHong IP gateways; requires Home Assistant **`2026.9.0+`**).

> [!IMPORTANT]
> **Compatibility Notice**
> - **Supported**: IP-enabled ZhongHong gateways speaking the native V2.37 local binary protocol (**UDP `43708`** / **TCP `9999`**), including **B17 / `Keil-EWEB`** local firmwares, **`HAIF-Hi32`** RS-485 Ethernet gateways, and commercial VRF / chiller FCU controllers wired behind a ZhongHong IP gateway.
> - **Unsupported**: Mijia Wi-Fi / BLE Mesh **B19** gateways (`qdhkl.gateway.b19`, `b19m`, `b19p`, `b19s`, firmware e.g. `2.2.9_0001`). Those devices use Xiaomi MIoT / miio (UDP `54321`) or BLE Mesh rather than ZhongHong UDP `43708` / TCP `9999` (ICMP `ping` replies do not mean those ports are open) — use **UniHome** or **Xiaomi Home** instead. Legacy/OEM variants exposing only HTTP `:80` CGI or raw Modbus `:502` (without a ZhongHong IP gateway) are also excluded.

### Why `zhonghong-local`?

1. **Solves B17 / `Keil-EWEB` TCP `:9999` Lockouts**: Built-in YAML `zhong_hong` supports only TCP `:9999` and fails immediately with connection-refused errors on B17 / `Keil-EWEB` firmwares where TCP `9999` is disabled, or drops connections whenever another single-slot TCP client connects.
2. **Eliminates HTTP `:80` CGI Polling Delays**: Web-scraping bridges rely on single-threaded MCU web servers, causing multi-second lag, dropped commands, and frozen web interfaces under concurrent updates.
3. **Complete V2.37 + `HAIF-Hi32` Stack**: Built cleanly on pure Python `asyncio` with zero PyPI requirements, supporting all **7 fan speeds**, V2.37 OEM ASCII fault codes (`0x50/0x04`), independent `15 s` TCP full-bus sync, post-write readback, and strict `HAIF-Hi32` `0x02` empty-slot filtering.

| Feature | `zhonghong-local` (**UDP `:43708` Recommended**) | `zhonghong-local` (**TCP `:9999`**) | Built-in `zhong_hong` | HTTP `:80` CGI Bridge |
| --- | --- | --- | --- | --- |
| **B17 / `Keil-EWEB` Firmwares** | **100% Native** | Depends on firmware | Unsupported (refused) | Slow / prone to lockups |
| **`HAIF-Hi32` RS-485 Bridge** | Auto-fallback / dual-stack | **Single-frame pacing + 15s sync + readback** | Unreliable / stale feedback | N/A |
| **LAN Round-Trip Latency (RTT)** | **`0.3 – 0.8 ms` (`<1 ms`)** | `1 – 3 ms` | `5 – 50 ms` | `500 – 3000+ ms` |
| **Single-TCP Slot Contention** | **None (stateless datagrams)** | Managed persistent socket | Frequent disconnects | Web server lockups |
| **Setup & Auto-Discovery** | **UI ConfigFlow + Auto `gw` (`0`/`1`/`2`) + Areas** | **UI ConfigFlow + Auto `gw` (`1`/`0`/`2`) + Areas** | Legacy YAML only | External config |
| **RS-485 Bus Write Protection** | **`100 ms` pacing + 7-byte echo verification** | **`100 ms` pacing + 7-byte echo verification** | None | None |
| **Fan Speeds & OEM Faults** | **All 7 native speeds + `0x50/0x04` ASCII faults** | **All 7 native speeds + `0x50/0x04` ASCII faults** | Basic speeds only | Script-dependent |

### Key Features

- **Resilient Dual-Transport Probing & Auto-Fallback**: Live ConfigFlow validation automatically switches between **UDP `:43708`** and **TCP `:9999`** if the wrong mode is selected, probes TCP gateways with single-frame RS-485 pacing (`gw` `0` / `1` / `2`), and identifies 16-byte hardware UIDs via UDP `0xB0`.
- **Clean Auto-Discovery & Ghost-Entity Filtering**:
  - Discovers indoor units live from `0x50/0x02` bus presence tables and `0x50/0xFF` status frames.
  - Treats `0x02` status/power bytes strictly as offline empty bus slots so `HAIF-Hi32` background scans never spawn phantom entities, and automatically prunes stale unmapped ghost devices/entities upon receiving `0x50/0x02`.
  - Uses clean default unit names (`AC X-Y` -> `climate.ac_x_y`) with automatic startup migration from uncustomized `kong_diao_*` entity IDs, plus optional `1-1=Dining Room AC` mappings with automatic `suggested_area` room inference.
- **Full `ClimateEntity` + `RestoreEntity`**:
  - Supports `OFF`, `COOL`, `HEAT`, `DRY`, `FAN_ONLY`, `AUTO`, `16–32 °C` (`1 °C` step) setpoints, and signed `int8` room temperature readings with sensor-fault sentinel filtering.
  - All **7 fan speeds**: `auto`, `breeze`, `low`, `medium_low`, `medium`, `medium_high`, `high`.
  - Optimistic UI state backed by `100 ms` command pacing, 7-byte echo confirmation, independent `15 s` TCP full-bus sync (unaffected by `0x12 0x34` heartbeats), and `+1.5 s / +4.5 s` post-command readback; restores state immediately across Home Assistant restarts.
- **Diagnostics & Privacy Redaction**:
  - Per-unit **Fault Code Sensor** with V2.37 `0x50/0x04` `manufacturer_fault_code` attribute.
  - Gateway **RTT Diagnostic Sensor** (`ms`, EWMA latency, frame & session counters).
  - Home Assistant **Diagnostics** download with automatic redaction (`**REDACTED**`) of IP addresses and hardware serials.

### Installation

#### Option 1: HACS / Home Assistant Marketplace (Recommended)

1. Click **Open in HACS / Marketplace** at the top of this page, or add `https://github.com/elvin-li/zhonghong-local` as a **Custom Repository** (Category: **Integration**).
2. Download **ZhongHong Local VRF** (fetches self-contained `zhonghong_local.zip` with zero `pip` dependencies).
3. Restart Home Assistant (**requires `2026.9.0` or newer**).

#### Option 2: Manual Installation

1. Download `zhonghong_local.zip` from [GitHub Releases](https://github.com/elvin-li/zhonghong-local/releases).
2. Extract into `custom_components/zhonghong_local/` inside your Home Assistant config directory (`manifest.json` must reside directly inside).
3. Restart Home Assistant.

### Configuration Guide

Go to **Settings -> Devices & Services -> Add Integration** and search for **`ZhongHong Local VRF`**:

| Field | Default | Description |
| --- | --- | --- |
| **Gateway IP (`host`)** | Required | Local IP/hostname of the ZhongHong gateway (e.g. `10.0.0.9`; DHCP reservation recommended) |
| **Transport (`transport`)** | `UDP 43708` | Recommended default; auto-falls back to `TCP 9999` on TCP-only gateways like `HAIF-Hi32` |
| **Port (`port`)** | `0` | `0` selects protocol defaults (`43708` UDP / `9999` TCP) |
| **Gateway Address (`gateway_addr`)** | `0` | `0` auto-detects gateway address byte (`0`, `1`, or `2`) during handshake |
| **Unit Names (`unit_names`)** | Optional | One mapping per line (`0-0=Living Room AC`), with automatic `suggested_area` assignment |

### Wire Protocol Overview (Clean-room V2.37 + B17)

Every frame uses `gateway | function | control | count | payload... | checksum` (`checksum = sum(preceding_bytes) & 0xFF`):

- **Gateway UID (UDP `43708`)**: `FF B0 00 00 00 00 AF` -> 16-byte hardware UID.
- **Bus Presence**: `GW 50 02 FF FF FF CS` -> `count` × 3-byte records (`outdoor, indoor, online`: `0x01` online, `0x02` offline).
- **Full Status**: `GW 50 FF FF FF FF CS` -> `count` × 10-byte records (`outdoor, indoor, power, target_c, mode, fan, room_c, error, swing, flags`).
- **OEM ASCII Faults (V2.37)**: `GW 50 04 FF FF FF CS` -> `count` × 10-byte records containing 8-byte ASCII fault strings.
- **Control Commands**: `0x31` power, `0x32` target temp (`16–32`), `0x33` mode, `0x34` fan speed, `0x35` swing (echoed verbatim as a 7-byte ACK).

### Troubleshooting

- **`cannot_connect`**: Verify LAN/VLAN reachability for `UDP 43708` / `TCP 9999`; remove any legacy YAML `zhong_hong` entry holding the single TCP `:9999` slot; confirm the hardware is not a B19 Mijia Wi-Fi/Mesh gateway or HTTP `:80` / Modbus `:502` OEM variant.
- **Units showing `unavailable`**: The gateway's bus presence reply (`0x50/0x02`) reports that unit as offline/unpowered (`0x02`), and it will return online automatically once powered and communicating on RS-485.

---

## 📄 License / 开源协议

Released under the [MIT License](LICENSE). Copyright (c) 2026 elvin-li.
