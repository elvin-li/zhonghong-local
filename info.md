# ZhongHong Local VRF · 中弘中央空调本地直连

纯本地、零依赖、**`<1 ms` 局域网响应**的 **中弘 / 中宏 (ZhongHong) VRF 中央空调网关** Home Assistant 集成。

- **突破 B17 / Keil-EWEB 本地固件限制**：原生直连 **UDP `43708`** 二进制通道（兼容全部 B17 本地固件，彻底告别 `TCP 9999` 端口关闭报错与 `HTTP 80` 网页轮询卡顿掉线），同时完整支持旧版固件的 **TCP `9999`** 长连接推送。
- **全图形化向导与自动容错**：支持网关在线校验、UDP `43708` 与 TCP `9999` 选错自动回退、网关地址（`0`/`1`）自动识别、室内机自动发现，以及根据名称自动分配 Home Assistant 房间区域（如 `餐厅空调` -> `餐厅`）。
- **完整 7 档风速与断电状态恢复**：支持制冷/制热/除湿/送风/自动、`16–32 °C` 控温、7 档风速中文展示（自动/微风/低速/中低速/中速/中高速/高速）、`100 ms` RS-485 总线写保护间隔、7 字节回显确认、故障码与网关延迟诊断传感器。
- **兼容性说明**：仅适用支持 UDP `43708` / TCP `9999` 本地二进制协议的网关（如 B17 / `Keil-EWEB`）；**不适用**中弘 B19 米家 Wi-Fi / 蓝牙 Mesh 版（如 `qdhkl.gateway.b19`、`b19m`、`b19p`、`b19s`，固件形如 `2.2.9_0001`），请直接用 UniHome / Xiaomi Home 等米家集成接入。

---

Zero-dependency, **`<1 ms` local LAN** Home Assistant integration for **ZhongHong (中弘/中宏) VRF central air-conditioning gateways** over **UDP `:43708`** (works on all Keil-EWEB / B17 firmwares where TCP 9999 is closed) and **TCP `:9999`** persistent push sockets. **Not compatible** with Mijia Wi-Fi / BLE Mesh B19 gateways (`qdhkl.gateway.b19`, `b19m`, `b19p`, `b19s`), which use Xiaomi MIoT / miio (`:54321`) or BLE Mesh — use UniHome or Xiaomi Home instead.
