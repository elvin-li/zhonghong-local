# ZhongHong Local VRF 实战配置与自动化教程 / Tutorials

本文档介绍室内机命名分区、协议行为差异、7 档风速控制、OEM 故障监控与脱敏诊断使用技巧。安装步骤请见 [安装手册](INSTALL.md)，排查疑难请见 [常见问题](FAQ.md)。

---

## 目录

1. [室内机发现、`AC X-Y` 规范命名与自动房间分区](#1-室内机发现ac-x-y-规范命名与自动房间分区)
2. [`UDP 43708` 与 `TCP 9999` 双栈行为与热修改选项](#2-udp-43708-与-tcp-9999-双栈行为与热修改选项)
3. [模式、风速与实用 Home Assistant 自动化示例](#3-模式风速与实用-home-assistant-自动化示例)
4. [OEM ASCII 故障码传感器与网关 RTT 延迟监控](#4-oem-ascii-故障码传感器与网关-rtt-延迟监控)
5. [下载脱敏诊断包与 UniHome 生态协同](#5-下载脱敏诊断包与-unihome-生态协同)

---

## 1. 室内机发现、`AC X-Y` 规范命名与自动房间分区

### 1.1 总线在线表权威门控（零幽灵实体）
集成连接网关后，以 `0x50/0x02`（`ST_BUS`）总线在线表作为唯一创建依据：
- 仅在总线报告 `0x01` 在线的真实室内机才会创建实体；
- 严格过滤 `0x02` 空槽位与未确认的杂散广播帧，彻底避免 `HAIF-Hi32` 后台扫盘产生幽灵空调；
- 未填写 `unit_names` 的机器也会全部自动发现，统一命名为 **`AC 1-1`、`AC 1-2`**（实体 ID 为 `climate.ac_1_1`、`climate.ac_1_2`）。

### 1.2 用 `unit_names` 自动分配房间（`suggested_area`）
进入 **设置 → 设备与服务 → ZhongHong Local VRF → 配置（Configure）**，在 **室内机名称映射** 中按每行一台填入：

```text
1-1=客厅空调
1-2=餐厅空调
1-3=主卧中央空调
1-4=书房内机
```

保存后集成会自动去掉末尾常见的 `空调` / `中央空调` / `室内机` / `内机` / `AC` 后缀，提取出房间名（`客厅`、`餐厅`、`主卧`、`书房`）并自动填充设备的 **`suggested_area`**（若你已在 HA 手工移动过房间，绝不会覆盖）。

---

## 2. `UDP 43708` 与 `TCP 9999` 双栈行为与热修改选项

- **优先 `UDP 43708`**：无状态数据报，无单 TCP 连接抢线或半死连接问题，往返延迟低至 **`0.3 – 0.8 ms`**；
- **自动回退 `TCP 9999`**：当面对仅开放 TCP `9999` 的 `HAIF-Hi32` 等 RS-485 网关时，ConfigFlow 探测阶段会自动切换到 TCP，采用单帧 RS-485 错峰节奏探测网关地址（`1`/`0`/`2`），并在运行期提供不受心跳干扰的 `3 s` 独立全量同步与写命令后 `+0.7 s / +2.2 s` 主动回读；
- **选项即时热重载**：在集成页点击「配置」更改网关 IP、传输协议或 `unit_names` 保存后立即重载生效，无需重启 Home Assistant。

---

## 3. 模式、风速与实用 Home Assistant 自动化示例

每台室内机暴露标准 `ClimateEntity`（支持 `RestoreEntity` 重启即刻恢复持久化状态）：
- **运行模式**：`off`（关闭）、`cool`（制冷）、`heat`（制热）、`dry`（除湿）、`fan_only`（送风）、`auto`（自动）；
- **设定温度**：`16–32 °C`（`1 °C` 步进），实时读取带 `int8` 符号位与异常哨兵过滤的室温；
- **完整风速档位**：`auto`（自动）、`breeze`（微风）、`low`（低速）、`medium_low`（中低速）、`medium`（中速）、`medium_high`（中高速）、`high`（高速）（协议亦兼容 `diffuse` 柔风译文映射）；
- **RS-485 写保护**：所有连续控制指令经 `100 ms` 队列限速并校验网关 7 字节回显确认。

### 示例：离家一键关闭全部中弘室内机（基于区域或实体列表）
```yaml
alias: 离家关闭所有中弘空调
mode: single
triggers:
  - trigger: state
    entity_id: binary_sensor.home_occupied
    to: "off"
    for:
      minutes: 10
actions:
  - action: climate.turn_off
    target:
      entity_id:
        - climate.ac_1_1
        - climate.ac_1_2
        - climate.ac_1_3
```

---

## 4. OEM ASCII 故障码传感器与网关 RTT 延迟监控

每个室内机设备下附带一个 **`故障码（fault_code）`** 诊断传感器：
- 当检测到非零故障码时，集成会自动向支持 V2.37 的网关查询 `0x50/0x04` 厂家原始 ASCII 故障字符串，写入传感器属性 **`manufacturer_fault_code`**；
- 网关设备下附带 **`网关延迟（gateway_rtt）`** 诊断传感器，实时记录往返毫秒值（`ms`）、EWMA 平滑均值与收包计数，可用于网络健康监控告警。

```yaml
alias: 中弘空调故障码告警通知
mode: single
triggers:
  - trigger: numeric_state
    entity_id: sensor.ac_1_1_fault_code
    above: 0
actions:
  - action: notify.mobile_app_your_phone
    data:
      title: "中央空调故障告警"
      message: >
        {{ device_attr('sensor.ac_1_1_fault_code', 'name') }} 上报故障码
        {{ states('sensor.ac_1_1_fault_code') }}
        （厂家代码: {{ state_attr('sensor.ac_1_1_fault_code', 'manufacturer_fault_code') }}）
```

---

## 5. 下载脱敏诊断包与 UniHome 生态协同

- **下载脱敏诊断包**：在 **设置 → 设备与服务 → ZhongHong Local VRF → `⋮` 菜单 → 下载诊断信息**。导出的 JSON 会自动将网关 IP 与 16 字节硬件序列号替换为 `**REDACTED**`，可安心附在 GitHub Issue 中反馈。
- **与 [UniHome](https://github.com/elvin-li/unihome) 的协同关系**：如果你只需轻量接入中弘中央空调，单装本集成最精简高效（发布包不足 `80 KB`）；如果你同时运行全屋米家/海尔/格力/美的/视频监控/AI，则可直接安装 UniHome 并在其「多生态」面板中启用同源中弘直连模块，不必重复添加。
