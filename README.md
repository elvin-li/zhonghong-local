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
  <a href="#简体中文">简体中文</a> &nbsp;|&nbsp; <a href="#english">English</a> &nbsp;|&nbsp; <a href="docs/INSTALL.md">安装手册</a> &nbsp;|&nbsp; <a href="docs/TUTORIAL.md">配置教程</a> &nbsp;|&nbsp; <a href="docs/FAQ.md">常见问题 FAQ</a> &nbsp;|&nbsp; <a href="CHANGELOG.md">Changelog</a>
</p>

---

## 简体中文

**纯本地、零外部三方库依赖、`<1 ms` 局域网直连**的 **中弘 / 中宏（ZhongHong）VRF 中央空调网关** Home Assistant 自定义集成（支持接入中弘网关的大金、东芝、日立、三菱电机、三菱重工、格力、美的、海信等多联机系统及挂接中弘网口网关的商用两联供/水机风盘，要求 Home Assistant `2026.9.0` 或更高版本）。

> [!IMPORTANT]
> **适用与不适用型号说明**
> - **适用型号**：具备网口并开放中弘原生 V2.37 本地二进制协议（UDP `43708` / TCP `9999`）的网关，包括 **B17 / `Keil-EWEB`** 本地版固件、**`HAIF-Hi32`** RS-485 网口网关，以及前端挂接中弘网口网关的商用多联机与水机末端。
> - **不适用型号**：**中弘 B19 米家 Wi-Fi / 蓝牙 Mesh 版**（如 `qdhkl.gateway.b19`、`b19m`、`b19p`、`b19s` 等，固件形如 `2.2.9_0001`）。这类网关采用小米 MIoT / miio（UDP `54321`）或 BLE Mesh 协议，未开放 `43708` / `9999` 端口（`ping` 通仅代表 ICMP 可达），请直接使用 **[UniHome](https://github.com/elvin-li/unihome)** 或 Xiaomi Home 等米家集成；另不含仅开放网页 HTTP `:80` 或纯裸 Modbus `:502`（无中弘网口网关）的型号。

### 关联项目与生态选型

| 项目 | 定位与职责 | 选型建议 |
| --- | --- | --- |
| **[ZhongHong Local VRF](https://github.com/elvin-li/zhonghong-local)**（当前项目） | 中弘中央空调 VRF `<1 ms` 零依赖专项 HA 集成 | **只想超轻量单接中弘空调**（发布包 `<80 KB`、零三方依赖）时选用 |
| **[UniHome](https://github.com/elvin-li/unihome)** | 全屋多生态本地统一 HA 集成（15+ 品牌 / WebRTC / BLE Mesh / 能源 / AI） | **全屋主入口**：已内置同源中弘直连引擎与 B19 小米链路支持，需要统一管理全屋设备时选它即可 |
| **[ESPHome Xiaomi Mesh](https://github.com/elvin-li/esphome-xiaomi-mesh)** | ESP32 代理免网关接入小米 BLE Mesh 1.0/2.0 与被动蓝牙 | 用于免网关接入小米生态开关/温湿度/人在传感器，可与中弘空调联动 |
| **[ESPHome Daikin BRY88AB151K](https://github.com/elvin-li/esphome-daikin-bry88ab151k)** | 大金空气检测仪免拆机无线直刷 ESPHome 预编译固件 | 为各房间提供 CO₂ / PM2.5 / 温湿度传感，方便联动中弘中央空调新风控温 |
| **[XiaomiHub](https://github.com/elvin-li/xiaomihub)** | 小米中枢备网关、容灾接管与纯本地蓝牙 / Mesh 2.0 网关 | 搭配小米主中枢容灾或极客版使用 |
| **[BE6500 Panel](https://github.com/elvin-li/be6500-panel)** | 小米 BE6500 / BE6500Pro OpenWrt `:7777` 统一面板 | 路由器端管理 ShellCrash 与小米中枢 `runc` 拆包省内存 |

### 方案对比与核心优势

1. **全面兼容 B17 / `Keil-EWEB` 与 `HAIF-Hi32`**：Home Assistant 内置 `zhong_hong` 仅支持静态 YAML 与单连接 TCP `:9999`，无法连接未开放 TCP `9999` 的 B17 / `Keil-EWEB` 网关；`zhonghong-local` 原生提供 UDP `:43708` 与 TCP `:9999` 双栈零依赖实现（`manifest.json` 中 `"requirements": []`）。
2. **微秒级二进制解析，无 HTTP CGI 卡顿**：直接基于 Python `asyncio` 与零拷贝 `memoryview` 游标解码原始二进制帧，支持多属性连续限速下发与 7 字节回显确认，规避 MCU 网页栈轮询延迟与锁死。

| 对比维度 | `zhonghong-local` (**UDP `:43708` 推荐**) | `zhonghong-local` (**TCP `:9999`**) | HA 内置 `zhong_hong` | HTTP `:80` 网页 CGI |
| --- | --- | --- | --- | --- |
| **B17 / `Keil-EWEB` 本地固件** | **100% 原生支持** | 视网关是否开启 9999 | 不支持（连接被拒） | 易拥塞卡死 |
| **`HAIF-Hi32` RS-485 网关** | 自动回退 / 支持双栈 | **单帧 Pacing + 3s 同步 + 0.7s/2.2s 回读** | 易丢失/状态不更新 | 不适用 |
| **局域网指令往返延迟 (RTT)** | **`0.3 – 0.8 ms` (`<1 ms`)** | `1 – 3 ms` | `5 – 50 ms` | `500 – 3000+ ms` |
| **单连接占满 / 抢线** | **无（无状态数据报）** | 自动重连与心跳隔离 | 单连接易僵死 | Web 栈易锁死 |
| **配置与发现** | **全 UI 向导 + 自动识别 `0`/`1`/`2` + 自动分区** | **全 UI 向导 + 自动识别 `1`/`0`/`2` + 自动分区** | 仅静态 YAML | 外部脚本配置 |
| **多属性写入保护** | **`100 ms` 队列限速 + 7 字节回显校验** | **`100 ms` 队列限速 + 7 字节回显校验** | 无 | 无 |
| **风速与故障诊断** | **完整多档中文风速 + `0x50/0x04` 故障码** | **完整多档中文风速 + `0x50/0x04` 故障码** | 仅基础档位 | 视脚本而定 |

### 核心特性

- **双通道自动探测与回退**：ConfigFlow 实时探测网关，选错 `UDP 43708` / `TCP 9999` 时自动切换至可用端口；TCP 探测采用单帧 RS-485 错峰节奏与 EOF 快速重连，自动适配 `0` / `1` / `2` 网关地址，UDP 自动通过 `0xB0` 获取 16 字节硬件 UID。
- **精准内机发现与严格防幽灵门控**：
  - 以 `0x50/0x02`（`ST_BUS`）总线在线表作为创建与剪枝权威依据，严格过滤 `0x02` 离线/空槽位及未上总线 `0x50/0x01` 杂散帧，彻底杜绝 `HAIF-Hi32` 后台扫盘产生幽灵空调实体，并自动清理未映射的离线孤儿设备。
  - 默认生成规范的 `AC X-Y` 名称（`climate.ac_x_y`），启动时自动将默认 `kong_diao_*` 实体 ID 规范化为 `ac_*`；支持可选配置 `1-1=餐厅空调` 自动匹配设备 `suggested_area`（`餐厅空调` -> `餐厅`）。
- **完整 `ClimateEntity` + `RestoreEntity` 控制**：
  - 支持 `关闭 (off)`、`制冷 (cool)`、`制热 (heat)`、`除湿 (dry)`、`送风 (fan_only)`、`自动 (auto)`、`16–32 °C`（步进 `1 °C`）控温、带 `int8` 符号位与传感器异常过滤的实时室温。
  - 完整多档风速：`自动 (auto)`、`微风 (breeze)`、`柔风 (diffuse)`、`低速 (low)`、`中低速 (medium_low)`、`中速 (medium)`、`中高速 (medium_high)`、`高速 (high)`。
  - 乐观 UI 更新 + `100 ms` 队列防冲突 + 跨网关地址无关的 5 字节关键字段回显校验；TCP 模式提供不受心跳干扰的 `3 s` 独立全量同步与控制后 `+0.7 s / +2.2 s` 主动回读；HA 重启即刻载入持久化状态并在首帧到达后同步为实时值。
- **丰富诊断与隐私脱敏**：
  - 每台内机配备独立 **故障码传感器**（支持 V2.37 `0x50/0x04` 厂家 ASCII 故障码属性 `manufacturer_fault_code`）。
  - 网关 **RTT 延迟（ms）诊断传感器**（含 EWMA 平滑均值、收包与会话统计）。
  - 支持 Home Assistant **下载诊断信息 (`diagnostics`)**，自动对网关 IP 与序列号脱敏（`**REDACTED**`）。

### 安装与配置速览

> 完整型号核对、网络放行、自动化示例与多网关设置请参阅 **[详细安装手册 docs/INSTALL.md](docs/INSTALL.md)** 与 **[配置教程 docs/TUTORIAL.md](docs/TUTORIAL.md)**。

#### 方式一：HACS / Home Assistant 内置 Marketplace（推荐）

1. 点击页面顶部 **Open in HACS / Marketplace** 按钮，或在 **HACS / Marketplace** 右上角添加自定义存储库 `https://github.com/elvin-li/zhonghong-local`（类别选择 **Integration / 集成**）。
2. 搜索 **`ZhongHong Local VRF`** 并下载（直接拉取独立发版包 `zhonghong_local.zip`，零 `pip` 依赖）。
3. 重启 Home Assistant（需 **Home Assistant `2026.9.0` 及以上**）。

#### 方式二：手动安装

1. 前往 [GitHub Releases](https://github.com/elvin-li/zhonghong-local/releases) 下载最新 `zhonghong_local.zip`。
2. 解压至 HA 配置目录 `custom_components/zhonghong_local/`（确保存在 `manifest.json`）。
3. 重启 Home Assistant。

#### 图形化配置参数

进入 **设置 (Settings) -> 设备与服务 (Devices & Services) -> 添加集成 (Add Integration)**，搜索 **`ZhongHong Local VRF`** 或 **`中弘中央空调本地直连`**：

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| **网关 IP 地址 (`host`)** | 必填 | 网关局域网 IP（建议在路由器绑定静态 DHCP IP，如 `10.0.0.9`） |
| **本地传输协议 (`transport`)** | `UDP 43708` | 强烈推荐默认 `UDP 43708`；纯 TCP 网关如 `HAIF-Hi32` 会自动适配 `TCP 9999` |
| **端口 (`port`)** | `0` | 保持 `0` 即自动对应 UDP `43708` / TCP `9999` |
| **网关地址 (`gateway_addr`)** | `0` | 保持 `0` 即可在握手时自动识别 `0` / `1` / `2` |
| **室内机名称映射 (`unit_names`)** | 可选 | 每行一台（如 `1-1=客厅空调`、`1-2=餐厅空调`），支持自动推断房间分区 |

> *提示：留空 `unit_names` 也会自动发现全部在线内机（默认命名为 `AC 1-1`、实体 ID `climate.ac_1_1`），随时可在集成页点击 **配置 (Configure)** 增改名称。*

### 协议速览（V2.37 + B17）

所有本地帧遵循二进制结构：`gateway | function | control | count | payload... | checksum`（`checksum = sum(前序字节) & 0xFF`）：

- **网关 UID 查询（UDP `43708`）**：`FF B0 00 00 00 00 AF` -> 返回 16 字节硬件 UID。
- **总线在线表**：`GW 50 02 FF FF FF CS` -> 返回 `count` 组 3 字节记录 `outdoor, indoor, online`（`0x01` 在线，`0x02` 离线；同时作为发现与幽灵实体裁剪依据）。
- **全量状态同步**：`GW 50 FF FF FF FF CS` -> 返回 `count` 组 10 字节记录 `outdoor, indoor, power, target_c, mode, fan, room_c, error, swing, reserved`。
- **厂家故障码（V2.37 OEM）**：`GW 50 04 FF FF FF CS` -> 返回 `count` 组 10 字节记录（含 8 字节 ASCII 故障字符串）。
- **控制指令**：`0x31` 开关、`0x32` 目标温度 (`16–32`)、`0x33` 模式、`0x34` 风速、`0x35` 摆风；网关原样回显 7 字节确认帧。

### 高频问答精选（FAQ）

> 完整 10 项中英双语问答与排查清单请见 **[常见问题解答 docs/FAQ.md](docs/FAQ.md)**。

<details>
<summary><strong>1. 我的 B19 中弘网关（<code>qdhkl.gateway.b19</code>，固件 <code>2.2.9_0001</code>）能 ping 通却连不上？</strong></summary>

`qdhkl.gateway.b19` / `b19m` / `b19p` / `b19s` 属于米家 Wi-Fi/BLE Mesh 版，走小米 `UDP 54321` miio 加密协议，并未开放中弘本地 `43708` / `9999` 端口。请直接安装 **[UniHome](https://github.com/elvin-li/unihome)** 或 Xiaomi Home 接入。
</details>

<details>
<summary><strong>2. 提示 <code>cannot_connect</code>（无法连接）如何快速排查？</strong></summary>

① 确认网关非 B19 或纯 HTTP `:80`/Modbus `:502`；② 检查 HA 与网关是否同网段及跨 VLAN 是否放行 `UDP 43708` / `TCP 9999`；③ 若同时在 `configuration.yaml` 启用了内置 `zhong_hong`（占用唯一 `TCP 9999` 连接），请先停用并重启 HA；④ `port` 与 `gateway_addr` 保持 `0` 自动识别。
</details>

<details>
<summary><strong>3. 部分室内机显示 <code>unavailable</code> 或担心后台扫盘出现幽灵空调？</strong></summary>

集成以权威的 `0x50/0x02`（`ST_BUS`）总线在线表为唯一创建依据，不会产生幽灵空调；当某台室内机在 RS-485 总线上断电或汇报离线（`0x02`）时显示 `unavailable`，恢复供电通信后自动上线。
</details>

<details>
<summary><strong>4. 已经装了 UniHome 还需要装本集成吗？</strong></summary>

不需要重复装。UniHome 已原生内置同源中弘 VRF 引擎；仅当你不需要 UniHome、想极简单独接入中弘空调时安装本集成。
</details>

---

## English

**Zero-dependency (`"requirements": []`), local-first, `<1 ms` LAN** Home Assistant integration for **ZhongHong (中弘/中宏) VRF central air-conditioning gateways** (supporting Daikin, Toshiba, Hitachi, Mitsubishi Electric, Mitsubishi Heavy, Gree, Midea, Hisense VRF systems and commercial hydronic/FCU systems bridged via ZhongHong IP gateways; requires Home Assistant **`2026.9.0+`**).

> [!IMPORTANT]
> **Compatibility Notice**
> - **Supported**: IP-enabled ZhongHong gateways speaking the native V2.37 local binary protocol (**UDP `43708`** / **TCP `9999`**), including **B17 / `Keil-EWEB`** local firmware, **`HAIF-Hi32`** RS-485 Ethernet gateways, and commercial VRF / chiller FCU controllers wired behind a ZhongHong IP gateway.
> - **Unsupported**: Mijia Wi-Fi / BLE Mesh **B19** gateways (`qdhkl.gateway.b19`, `b19m`, `b19p`, `b19s`, firmware e.g. `2.2.9_0001`). Those devices use Xiaomi MIoT / miio (UDP `54321`) or BLE Mesh rather than ZhongHong UDP `43708` / TCP `9999` (ICMP `ping` replies do not mean those ports are open) — use **[UniHome](https://github.com/elvin-li/unihome)** or **Xiaomi Home** instead. OEM variants exposing only HTTP `:80` CGI or raw Modbus `:502` (without a ZhongHong IP gateway) are also excluded.

### Why `zhonghong-local`?

1. **Solves B17 / `Keil-EWEB` TCP `:9999` Lockouts**: Built-in YAML `zhong_hong` supports only static YAML over single-slot TCP `:9999` and fails on B17 / `Keil-EWEB` firmware where TCP `9999` is disabled; `zhonghong-local` natively supports both UDP `:43708` and TCP `:9999` with zero PyPI requirements.
2. **Zero-Copy Binary Codec Without HTTP `:80` Lag**: Pure Python `asyncio` with a zero-copy `memoryview` cursor decoder avoids single-threaded MCU web-server lockups and delivers paced multi-attribute writes with 7-byte echo verification.

| Feature | `zhonghong-local` (**UDP `:43708` Recommended**) | `zhonghong-local` (**TCP `:9999`**) | Built-in `zhong_hong` | HTTP `:80` CGI Bridge |
| --- | --- | --- | --- | --- |
| **B17 / `Keil-EWEB` Firmware** | **100% Native** | Depends on firmware | Unsupported (refused) | Slow / prone to lockups |
| **`HAIF-Hi32` RS-485 Bridge** | Auto-fallback / dual-stack | **Single-frame pacing + 3s sync + 0.7s/2.2s readback** | Unreliable / stale feedback | N/A |
| **LAN Round-Trip Latency (RTT)** | **`0.3 – 0.8 ms` (`<1 ms`)** | `1 – 3 ms` | `5 – 50 ms` | `500 – 3000+ ms` |
| **Single-TCP Slot Contention** | **None (stateless datagrams)** | Managed persistent socket | Frequent disconnects | Web server lockups |
| **Setup & Auto-Discovery** | **UI ConfigFlow + Auto `gw` (`0`/`1`/`2`) + Areas** | **UI ConfigFlow + Auto `gw` (`1`/`0`/`2`) + Areas** | Static YAML only | External config |
| **RS-485 Bus Write Protection** | **`100 ms` pacing + 7-byte echo verification** | **`100 ms` pacing + 7-byte echo verification** | None | None |
| **Fan Speeds & OEM Faults** | **Full fan modes + `0x50/0x04` ASCII faults** | **Full fan modes + `0x50/0x04` ASCII faults** | Basic speeds only | Script-dependent |

### Key Features

- **Resilient Dual-Transport Probing & Auto-Fallback**: Live ConfigFlow validation switches automatically between **UDP `:43708`** and **TCP `:9999`** when needed, probes TCP gateways with single-frame RS-485 pacing (`gw` `0` / `1` / `2`) and fast EOF recovery, and discovers 16-byte hardware UIDs via UDP `0xB0`.
- **Clean Auto-Discovery & Strict Anti-Phantom Gating**:
  - Uses `0x50/0x02` (`ST_BUS`) online bus tables as the authority for unconfigured unit creation and pruning, filtering out `0x02` empty slots and unverified unsolicited `0x50/0x01` frames so `HAIF-Hi32` background scans never spawn phantom entities.
  - Generates clean default unit names (`AC X-Y` -> `climate.ac_x_y`) with automatic startup normalization of default `kong_diao_*` entity IDs, plus optional `1-1=Dining Room AC` mappings with automatic `suggested_area` room inference.
- **Full `ClimateEntity` + `RestoreEntity`**:
  - Supports `OFF`, `COOL`, `HEAT`, `DRY`, `FAN_ONLY`, `AUTO`, `16–32 °C` (`1 °C` step) setpoints, and signed `int8` room temperature readings with sensor-fault sentinel filtering.
  - Supports native fan modes (`auto`, `breeze`, `diffuse`, `low`, `medium_low`, `medium`, `medium_high`, `high`), optimistic UI backed by `100 ms` command pacing, 5-byte command echo confirmation, independent `3 s` TCP full-bus sync, and `+0.7 s / +2.2 s` post-command readback.
- **Diagnostics & Privacy Redaction**: Per-unit **Fault Code Sensor** (`manufacturer_fault_code` from V2.37 `0x50/0x04`), gateway **RTT Diagnostic Sensor** (`ms`), and HA **Diagnostics** download with automatic redaction (`**REDACTED**`).

### Installation & Configuration

> Detailed guide: **[docs/INSTALL.md](docs/INSTALL.md)** · Step-by-step tutorials: **[docs/TUTORIAL.md](docs/TUTORIAL.md)** · Complete FAQ: **[docs/FAQ.md](docs/FAQ.md)**

1. **HACS / Marketplace (Recommended, requires `2026.9.0+`)**: Click **Open in HACS / Marketplace** at the top of this page (or add `https://github.com/elvin-li/zhonghong-local` as an **Integration**), download **ZhongHong Local VRF**, and restart Home Assistant. *(Manual: extract `zhonghong_local.zip` from [Releases](https://github.com/elvin-li/zhonghong-local/releases) into `custom_components/zhonghong_local/` and restart HA.)*
2. Go to **Settings -> Devices & services -> Add Integration -> ZhongHong Local VRF**:

| Field | Default | Description |
| --- | --- | --- |
| **Gateway IP (`host`)** | Required | Local IP/hostname of the ZhongHong gateway (e.g. `10.0.0.9`; DHCP reservation recommended) |
| **Transport (`transport`)** | `UDP 43708` | Recommended default; auto-falls back to `TCP 9999` on TCP-only gateways like `HAIF-Hi32` |
| **Port (`port`)** | `0` | `0` selects protocol defaults (`43708` UDP / `9999` TCP) |
| **Gateway Address (`gateway_addr`)** | `0` | `0` auto-detects gateway address byte (`0`, `1`, or `2`) during handshake |
| **Unit Names (`unit_names`)** | Optional | One mapping per line (`1-1=Living Room AC`), with automatic `suggested_area` assignment |

### Quick FAQ (English)

<details>
<summary><strong>1. Why does a Mijia B19 gateway (<code>qdhkl.gateway.b19</code>, firmware <code>2.2.9_0001</code>) reply to ping yet fail with <code>cannot_connect</code>?</strong></summary>

B19 gateways use Xiaomi's encrypted `miio` (`UDP 54321`) or BLE Mesh protocol rather than ZhongHong `UDP 43708` / `TCP 9999`. Please use **[UniHome](https://github.com/elvin-li/unihome)** or Xiaomi Home instead.
</details>

<details>
<summary><strong>2. How do I fix <code>cannot_connect</code> on a B17 or <code>HAIF-Hi32</code> gateway?</strong></summary>

Allow `UDP 43708` and `TCP 9999` across VLANs, disable any built-in YAML `zhong_hong` entry holding the single TCP `:9999` slot, and leave `port = 0` and `gateway_addr = 0` for auto-detection.
</details>

---

## 📄 License / 开源协议

Released under the [MIT License](LICENSE). Copyright (c) 2026 elvin-li.
