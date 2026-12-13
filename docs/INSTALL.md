# ZhongHong Local VRF 详细安装与型号甄别手册 / Installation Guide

[中文安装手册](#中文安装手册) | [English Installation Guide](#english-installation-guide)

---

## 中文安装手册

### 1. 第一步：确认你的中弘网关型号是否适用

在安装前请务必先核对网关类型（避免把米家 Wi-Fi 网关误判为网络配置故障）：

| 网关类型 | 是否支持 | 协议与端口 | 正确接入方式 |
| --- | --- | --- | --- |
| **带网口的 B17 / `Keil-EWEB` 本地固件网关** | **支持（原生）** | `UDP 43708`（或 `TCP 9999`） | 使用本集成（推荐选 `UDP 43708`） |
| **部分 B17 嵌入式 Linux / `Apache/2.4.x` 米家有线网口网关**（如 `119.xx` 固件） | **视 Web 控制台端口/协议配置而定** | 自定义 TCP/UDP 端口或小米 `UDP 54321` | 若 Web 控制台可开启或自定义 V2.37 端口可试用本集成；若仅开放小米 `miio` 请改用 **[UniHome](https://github.com/elvin-li/unihome)** |
| **`HAIF-Hi32` RS-485 网口网关**（含挂接的大金/东芝/日立/三菱/格力/美的/海信多联机与水机风盘） | **支持（原生）** | `TCP 9999` / `UDP 43708` 双栈 | 使用本集成（支持单帧错峰与自动回退） |
| **中弘 B19 米家 Wi-Fi / BLE Mesh 版**（如 `qdhkl.gateway.b19`、`b19m`、`b19p`、`b19s`，固件形如 `2.2.9_0001`） | **不支持** | 小米 MIoT / miio (`UDP 54321`) | 请改用 **[UniHome](https://github.com/elvin-li/unihome)** 或 Xiaomi Home |
| **仅开放网页 HTTP `:80` 或纯裸 Modbus `:502`（无中弘网口网关）** | **不支持** | HTTP / Modbus | 不在二进制 V2.37 协议支持范围内 |

---

### 2. 网络与前置准备

1. **固定网关 IP**：登录路由器后台，为中弘网关 MAC 地址绑定静态 DHCP IP（例如 `10.0.0.9`）。
2. **跨网段放行**：如果 Home Assistant 与网关在不同 VLAN，请在防火墙放行 `UDP 43708` 与 `TCP 9999` 双向通信。
3. **释放独占 TCP 连接槽位**：如果你正在使用 Home Assistant 内置 YAML 版 `zhong_hong`（它会长期占用某些网关唯一的 `TCP 9999` 连接），请先在 `configuration.yaml` 注释掉 `zhong_hong` 并重启 HA。
4. **确认 HA 版本**：需要 **Home Assistant `2026.9.0` 或更高版本**。

---

### 3. 安装步骤

#### 方式一：HACS / Home Assistant `2026.11+` 内置市场（推荐）

1. 点击一键添加仓库按钮（或进入 **HACS / Marketplace → 右上角 `⋮` 菜单 → 自定义存储库**，添加 `https://github.com/elvin-li/zhonghong-local`，类别选择 **Integration / 集成**）：

   [![Open in HACS / Marketplace](https://my.home-assistant.io/badges/hacs_repository.svg)](https://my.home-assistant.io/redirect/hacs_repository/?owner=elvin-li&repository=zhonghong-local&category=integration)

2. 搜索并下载 **`ZhongHong Local VRF`**（直接拉取自包含的 `zhonghong_local.zip`，零 `pip` 外部依赖）。
3. **重启 Home Assistant**。

#### 方式二：GitHub Releases 手动安装

1. 前往 [GitHub Releases](https://github.com/elvin-li/zhonghong-local/releases) 下载最新 `zhonghong_local.zip`。
2. 解压至 HA 配置目录下的 `custom_components/zhonghong_local/`：
   ```text
   config/
   └── custom_components/
       └── zhonghong_local/
           ├── __init__.py
           ├── manifest.json
           ├── config_flow.py
           ├── core/
           └── transport/
   ```
   确保 `manifest.json` 直接处于 `custom_components/zhonghong_local/` 根目录下。
3. **重启 Home Assistant**。

---

### 4. 添加集成与参数说明

重启后点击一键添加按钮（或进入 **设置 → 设备与服务 → 添加集成 → 搜索 `ZhongHong Local VRF`**）：

[![Add Integration](https://my.home-assistant.io/badges/config_flow_start.svg)](https://my.home-assistant.io/redirect/config_flow_start/?domain=zhonghong_local)

| 配置项 | 默认值 | 说明 |
| --- | --- | --- |
| **网关 IP 地址 (`host`)** | 必填 | 网关局域网 IP 或主机名（如 `10.0.0.9`） |
| **本地传输协议 (`transport`)** | `UDP 43708` | 强烈推荐保持 `UDP 43708`；纯 TCP 网关如 `HAIF-Hi32` 会在探测失败时自动切至 `TCP 9999` |
| **端口 (`port`)** | `0` | 保持 `0` 即自动使用协议默认端口（UDP `43708` / TCP `9999`） |
| **网关地址 (`gateway_addr`)** | `0` | 保持 `0` 即可在握手阶段自动识别网关地址字节 `0` / `1` / `2` |
| **室内机名称映射 (`unit_names`)** | 可选 | 每行一台，格式 `外机-内机=名称`（如 `1-1=客厅空调`），会自动推断并匹配 HA 房间区域 |

> 家里有多台中弘网口网关时，可多次添加集成，每台网关按独立配置条目管理。

---

### 5. 升级与卸载

- **升级**：在 HACS / Marketplace 直接更新并重启 HA；手动安装用新版 `zhonghong_local.zip` 覆盖 `custom_components/zhonghong_local/` 后重启即可（所有配置与实体 ID 原样保留）。
- **卸载**：在 **设置 → 设备与服务 → ZhongHong Local VRF** 删除集成条目，随后在 HACS 移除或删除 `custom_components/zhonghong_local/` 目录并重启 HA。

---

## English Installation Guide

1. **Verify Hardware Compatibility**:
   - **Supported**: ZhongHong IP gateways supporting the V2.37 binary protocol (`UDP 43708` / `TCP 9999`), including **B17 / `Keil-EWEB`** local firmware, **`HAIF-Hi32`** RS-485 gateways, and commercial VRF / FCU systems wired behind them.
   - **Check Web Console (B17 Embedded Linux / `Apache/2.4.x`, `119.xx` firmware)**: Mijia + RJ45 Ethernet B17 variants running embedded Linux (`Apache/2.4.x`) often close or remap default `TCP 9999` / `UDP 43708` (`Connection refused`). Check the gateway Web console for custom TCP/UDP port or native-protocol switches, and check whether only `UDP 54321` (`miio`) is active (in which case use **[UniHome](https://github.com/elvin-li/unihome)** or Xiaomi Home).
   - **Unsupported**: Mijia Wi-Fi / BLE Mesh **B19** gateways (`qdhkl.gateway.b19*`, firmware `2.2.9_0001`, which use Xiaomi `UDP 54321` — use **[UniHome](https://github.com/elvin-li/unihome)** or Xiaomi Home instead) and HTTP `:80` / raw Modbus `:502` variants.
2. **Prepare the Network**: Reserve a static DHCP IP (e.g. `10.0.0.9`), allow `UDP 43708` and `TCP 9999` across VLANs if applicable, and remove any built-in YAML `zhong_hong` entry holding the single TCP `:9999` socket.
3. **Install (Requires Home Assistant `2026.9.0+`)**:
   - **HACS / Marketplace**: Add `https://github.com/elvin-li/zhonghong-local` (Category: **Integration**), download **ZhongHong Local VRF**, and restart Home Assistant.
   - **Manual**: Extract `zhonghong_local.zip` from [GitHub Releases](https://github.com/elvin-li/zhonghong-local/releases) into `config/custom_components/zhonghong_local/` and restart Home Assistant.
4. **Configure**: Go to **Settings -> Devices & services -> Add Integration -> ZhongHong Local VRF**, enter your gateway IP (`10.0.0.9`), keep `transport = UDP 43708`, `port = 0`, and `gateway_addr = 0`, and optionally list `1-1=Living Room AC` mappings.
