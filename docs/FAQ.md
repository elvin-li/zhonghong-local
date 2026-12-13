# ZhongHong Local VRF 常见问题解答 / FAQ & Troubleshooting

[中文常见问题](#中文常见问题) | [English FAQ](#english-faq)

---

## 中文常见问题

### 1. 我的中弘网关是 B19 米家版（如 `qdhkl.gateway.b19`，固件 `2.2.9_0001`）或 B17 米家有线版（`Apache/2.4.x`、`119.xx` 固件），电脑能 `ping` 通但 `TCP 9999` / `UDP 43708` 被拒绝，怎么办？
*参考真实用户反馈*：能 `ping` 通仅说明网络连通，端口是否开放取决于网关实际运行的固件分支：
- **B19 米家 Wi-Fi / 蓝牙 Mesh 版**（`qdhkl.gateway.b19*`）：仅运行小米加密 `miio`（`UDP 54321`）与 BLE Mesh，没有监听 `UDP 43708` 或 `TCP 9999`，请直接使用 **[UniHome](https://github.com/elvin-li/unihome)** 或 Xiaomi Home 接入；
- **B17 嵌入式 Linux / 米家 + 有线网口分支**（HTTP 响应头为 `Apache/2.4.x`、固件形如 `119.xx`）：与 `Keil-EWEB` 裸机固件不同，这类固件默认常关闭或重映射了 `TCP 9999` / `UDP 43708`（导致两个端口均返回 `Connection refused`）。请先检查 Web 控制台中的 TCP/UDP 自定义端口与原生协议开关（配置时可在集成中手动填写对应端口）；若仅开放小米 `UDP 54321`（`miio`），请改用 **[UniHome](https://github.com/elvin-li/unihome)**。

### 2. 配置时提示 `cannot_connect`（无法连接）怎么一步步排查？
请依次确认以下 5 项：
1. 核对网关不是 B19 米家版、纯网页 HTTP `:80` 版或纯裸 Modbus `:502` 版；
2. 在 HA 宿主机确认局域网 IP 无误（例如 `10.0.0.9`），且未包含 `http://` 或端口号前缀；
3. 如果 HA 与网关跨 VLAN，确认防火墙放行了 **`UDP 43708`** 与 **`TCP 9999`**；
4. 检查 `configuration.yaml` 是否仍残留 HA 内置的 `zhong_hong` 配置——内置集成会死占单连接 TCP `9999` 槽位，导致新连接被网关拒绝；
5. `port` 与 `gateway_addr` 建议保持 **`0`**（自动默认端口与自动识别 `0/1/2` 网关地址字节）。

### 3. `UDP 43708` 和 `TCP 9999` 该选哪个？选错了会不会连不上？
- **首选 `UDP 43708`**：响应在 `0.3–0.8 ms` 之间，且无状态数据报不存在 TCP 断连僵死或抢线问题；
- **选错了也能自动回退**：ConfigFlow 在实时验证阶段，如果发现首选协议握手无应答，会自动切换并探测另一协议（例如 `HAIF-Hi32` 纯 TCP 网关会自动切至 `TCP 9999` 并启用单帧错峰探测）。

### 4. 部分室内机突然显示 `unavailable`（不可用）是什么原因？
集成严格依据网关回复的 `0x50/0x02`（`ST_BUS`）总线在线表判定设备状态。当某台室内机在 RS-485 总线上处于断电或未就绪状态（`0x02`）时，对应实体会诚实显示 `unavailable`；一旦恢复通电通信，下一轮同步即自动上线。

### 5. `HAIF-Hi32` 后台扫盘会产生很多不存在的幽灵空调实体吗？
**不会。** 集成强制要求每台内机必须由权威的 `0x50/0x02` 总线在线表确认在线（`0x01`）才允许创建实体，严格忽略 `0x02` 空槽位及未上总线 `0x50/0x01` 杂散帧，并在收到 `ST_BUS` 时自动清理未配置的孤儿实体。

### 6. 网关地址（`gateway_addr`）应该填 `0`、`1` 还是 `2`？
保持默认 **`0`** 即可。连接握手阶段会自动依次探测 `0`、`1`、`2` 三个网关地址并记住实际应答的网关字节，无需手工查阅拨码开关。

### 7. 室温为什么有时候能正常显示零下低温、不会出现 `255 °C` 这种异常值？
集成对室温字节执行有符号 `int8` 解析（`>= 0x80` 按负数解码），并对超出 `-40 °C ~ 100 °C` 物理量程的传感器故障哨兵值进行严格过滤，避免异常数值污染 HA 历史曲线。

### 8. 家里有 2 台或更多中弘网口网关，支持同时添加吗？
**完全支持。** 再次点击「添加集成 → 中弘中央空调本地直连」，为另一台网关填写它的局域网 IP 即可，各网关互不干扰。

### 9. 已经安装了 `UniHome` 还需要再安装 `zhonghong-local` 吗？
**不需要。** UniHome 已经内置了同源的中弘 VRF 协议栈，直接在「UniHome → 多生态」中开启即可。本仓库适合不打算安装 UniHome、只想超轻量单装中弘空调的用户。

### 10. 如何反馈问题？
在 **设置 → 设备与服务 → ZhongHong Local VRF → `⋮` 菜单 → 下载诊断信息** 获取已自动脱敏（隐藏 IP 与硬件序列号）的诊断文件，连同网关正面照片/型号说明提交至 [GitHub Issues](https://github.com/elvin-li/zhonghong-local/issues)。

---

## English FAQ

### 1. My gateway is a Mijia B19 (`qdhkl.gateway.b19`, `2.2.9_0001`) or a wired B17 Linux/Mijia variant (`Apache/2.4.x`, `119.xx` firmware). It responds to `ping`, yet both `TCP 9999` and `UDP 43708` return `Connection refused`. Why?
ICMP `ping` only verifies IP reachability:
- **B19 Wi-Fi / BLE Mesh models** (`qdhkl.gateway.b19*`) speak Xiaomi encrypted `miio` (`UDP 54321`) / BLE Mesh rather than ZhongHong native binary ports (`43708`/`9999`); use **[UniHome](https://github.com/elvin-li/unihome)** or Xiaomi Home.
- **B17 embedded Linux (`Apache/2.4.x`, `119.xx`) + Mijia wired variants** differ from `Keil-EWEB` firmware and often disable or remap native `TCP 9999` / `UDP 43708` (`Connection refused` on both). Inspect the gateway Web console for custom TCP/UDP port or native-protocol toggles (enter the custom port in the integration config if enabled); if only `UDP 54321` (`miio`) is open, use **[UniHome](https://github.com/elvin-li/unihome)** instead.

### 2. How do I troubleshoot `cannot_connect`?
1. Confirm the gateway is not a B19 Mijia variant or HTTP `:80` / raw Modbus `:502` OEM unit.
2. Verify the LAN IP (e.g. `10.0.0.9`, without `http://` or port suffixes) and ensure `UDP 43708` / `TCP 9999` are permitted across VLANs.
3. Disable any built-in YAML `zhong_hong` configuration that may occupy the gateway's single TCP `:9999` socket.
4. Leave `port = 0` and `gateway_addr = 0` for automatic protocol/address detection.

### 3. Does `HAIF-Hi32` background bus scanning spawn phantom `AC X-Y` entities?
No. Entity creation is strictly gated on authoritative `0x50/0x02` (`ST_BUS`) online confirmation (`0x01`), filtering out `0x02` empty slots and unsolicited scratch frames.

### 4. Should I install `zhonghong-local` if I already run UniHome?
No—UniHome includes this ZhongHong VRF engine natively under **Ecosystems**. Install `zhonghong-local` when you want a minimal standalone integration.
