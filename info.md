# ZhongHong Local VRF · 中弘中央空调本地直连

**纯本地、零三方依赖、`<1 ms` 局域网响应**的 **中弘 / 中宏 (ZhongHong) VRF 中央空调网关** Home Assistant 集成（要求 Home Assistant `2026.9.0+`）。

Local-first, zero-dependency, **`<1 ms` local LAN** Home Assistant integration for **ZhongHong (中弘/中宏) VRF central air-conditioning gateways** (requires Home Assistant `2026.9.0+`).

---

## 核心特性 / Highlights

- **原生 `UDP :43708` + `TCP :9999` 双栈引擎**：兼容全部 **B17 / `Keil-EWEB`** 本地固件与 **`HAIF-Hi32`** RS-485 网口网关，支持选错协议自动回退、单帧探测、`0`/`1`/`2` 网关地址自动识别、TCP `15 s` 独立全量同步及控制后 `+1.5s / +4.5s` 主动回读。
  Dual-stack **UDP `:43708`** + **TCP `:9999`** transport with automatic transport fallback, single-frame RS-485 probing (`gateway_addr` auto-detection), independent `15 s` TCP sync, and `+1.5s / +4.5s` post-write readback.
- **精准发现与规范命名**：过滤 `0x02` 空槽位杜绝幽灵实体并自动清理历史孤儿设备；默认命名 `AC X-Y`（`climate.ac_x_y`）并自动迁移 `kong_diao_*` 实体，可选房间映射与自动分区（`餐厅空调` -> `餐厅`）。
  Automatic unit discovery with `0x02` offline-slot ghost filtering, stale device cleanup, clean `AC X-Y` default entity IDs (`kong_diao_*` auto-migration), and optional room/area mapping.
- **完整控制与 OEM 故障诊断**：`6` 种模式、`16–32 °C`、`7` 档原生风速（含微风/中低/中高）、`100 ms` 总线限速与 7 字节回显确认、V2.37 `0x50/0x04` 厂家 ASCII 故障码传感器及网关 RTT 延迟诊断。
  Full `ClimateEntity` + `RestoreEntity` (`6` modes, `16–32 °C`, `7` fan speeds, `100 ms` bus pacing, 7-byte ACK), V2.37 OEM ASCII fault codes (`0x50/0x04`), and gateway RTT diagnostics.
- **兼容性说明 / Compatibility Notice**：仅适用支持中弘二进制 `UDP 43708` / `TCP 9999` 的网口网关（含接入中弘网口网关的多联机与水机末端）；**不适用** B19 米家 Wi-Fi / BLE Mesh 版（如 `qdhkl.gateway.b19`、`b19m`、`b19p`、`b19s`），后者请使用 **UniHome** 或 Xiaomi Home。
  Compatible only with ZhongHong binary `UDP 43708` / `TCP 9999` IP gateways; Mijia Wi-Fi / BLE Mesh B19 gateways (`qdhkl.gateway.b19`, `b19m`, `b19p`, `b19s`) are unsupported — use **UniHome** or Xiaomi Home instead.
