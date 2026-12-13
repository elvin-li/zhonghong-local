# ZhongHong Local VRF · 中弘中央空调本地直连

**纯本地、零三方依赖、`<1 ms` 局域网响应**的 **中弘 / 中宏 (ZhongHong) VRF 中央空调网关** Home Assistant 集成（要求 Home Assistant `2026.9.0+`）。

Local-first, zero-dependency, **`<1 ms` local LAN** Home Assistant integration for **ZhongHong (中弘/中宏) VRF central air-conditioning gateways** (requires Home Assistant `2026.9.0+`).

---

## 核心特性 / Highlights

- **原生 `UDP :43708` + `TCP :9999` 双栈引擎**：兼容全部 **B17 / `Keil-EWEB`** 本地固件与 **`HAIF-Hi32`** RS-485 网口网关，支持选错协议自动回退、单帧探测、`0`/`1`/`2` 网关地址自动识别、TCP `3 s` 独立全量同步及控制后 `+0.7s / +2.2s` 主动回读。
  Dual-stack **UDP `:43708`** + **TCP `:9999`** transport with automatic transport fallback, single-frame RS-485 probing (`gateway_addr` auto-detection), independent `3 s` TCP sync, and `+0.7s / +2.2s` post-write readback.
- **精准发现与严格防幽灵门控**：以 `0x50/0x02`（`ST_BUS`）在线表为创建门控并过滤 `0x02` 空槽位，杜绝 `HAIF-Hi32` 后台扫盘幽灵实体并自动清理未映射离线孤儿设备；默认命名 `AC X-Y`（`climate.ac_x_y`）并自动规范化默认 `kong_diao_*` 实体 ID，支持房间映射与自动分区（`餐厅空调` -> `餐厅`）。
  Authoritative `0x50/0x02` (`ST_BUS`) gating and `0x02` offline-slot filtering prevent phantom entities, prune unmapped offline devices, normalize default `kong_diao_*` IDs to `AC X-Y`, and infer room areas.
- **完整控制与 OEM 故障诊断**：`6` 种模式、`16–32 °C`、完整多档中文风速（含微风/柔风/中低/中高）、`100 ms` 总线限速与 5 字节关键字段回显确认、V2.37 `0x50/0x04` 厂家 ASCII 故障码传感器及网关 RTT 延迟诊断。
  Full `ClimateEntity` + `RestoreEntity` (`6` modes, `16–32 °C`, full fan speeds, `100 ms` bus pacing, 5-byte key-field ACK), V2.37 OEM ASCII fault codes (`0x50/0x04`), and gateway RTT diagnostics.
- **兼容性与生态协同 / Compatibility & Ecosystem**：仅适用支持中弘二进制 `UDP 43708` / `TCP 9999` 的网口网关（含接入中弘网口网关的多联机与水机末端）；**不适用** B19 米家 Wi-Fi / BLE Mesh 版（如 `qdhkl.gateway.b19`、`b19m`、`b19p`、`b19s`），后者请使用 **[UniHome](https://github.com/elvin-li/unihome)**（若已部署全屋集成 UniHome，亦可直接启用其内置中弘直连而无需重复安装本集成）。详细安装教程与问答见 [docs/INSTALL.md](docs/INSTALL.md) · [docs/TUTORIAL.md](docs/TUTORIAL.md) · [docs/FAQ.md](docs/FAQ.md)。
  Compatible only with ZhongHong binary `UDP 43708` / `TCP 9999` IP gateways; Mijia Wi-Fi / BLE Mesh B19 gateways (`qdhkl.gateway.b19`, `b19m`, `b19p`, `b19s`) are unsupported — use **[UniHome](https://github.com/elvin-li/unihome)** or Xiaomi Home instead. See [docs/INSTALL.md](docs/INSTALL.md), [docs/TUTORIAL.md](docs/TUTORIAL.md), and [docs/FAQ.md](docs/FAQ.md).
