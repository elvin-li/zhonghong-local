# Changelog

All notable changes to **ZhongHong Local VRF** (`zhonghong_local`) are documented in this file.

## [0.1.11] - 2026-12-13

### Fixed
- **Protocol & Framing Resilience**: Consume 5-byte `count=0` empty status replies cleanly without counting dropped bytes, restore 1-byte resync on corrupted reflected `FN_STATUS count=0xFF` frames, prioritize valid frames in `_is_heartbeat_head`, drain trailing heartbeat bytes in `decode_datagram` while preserving 16-byte hardware UID priority, and format invalid control functions safely in `command()`.
- **Transport, Hub Concurrency & Edge Guards**: Bracket IPv6 hosts in `GatewayConfig.gateway_key`, bind stale-transport tokens and unexpected-close handling on `_UdpProtocol`, isolate callback exceptions in `_close_acks_and_notify()`, close TCP writers immediately on `drain()` failure, roll back partial `async_setup_entry`/`async_start` startup and cancel orphaned readback tasks, isolate `_rejected_bus_addrs` offline records with deferred fault queries, match rollback tokens on partial multi-command failures, enforce `math.isfinite` in climate parsing, keep RTT availability synced with `hub.connected`, redact hostnames across diagnostic `title` and `last_error`, tolerate `None`/tuple keys in ConfigFlow/naming helpers, write release zips atomically via `.zip.tmp`, and ignore fenced code blocks in `scripts/changelog_section.py`.

### Changed
- **Hot-Path Throughput & Package Compaction**: Switch `Frame.statuses`/`presence`/`addresses` to precompiled `Struct.iter_unpack`, use single-`bytearray` builds, reuse single-frame `bytes` slices without copying in `FrameReader.feed()`, verify 7-byte control datagram checksums in closed form, inline `UnitState.pending` checks and hoist hot-loop bindings in `ZhongHongHub._on_frame`, cache default schema and empty fault signatures, preserve live entity properties, and add AST-verified whitespace compaction + 0-space continuation lines in `scripts/build_release_zip.py` (`-8.2%` entity render latency, `-3.1%` dynamic UDP latency, `-2.5%` stream decode latency).
- **Documentation & Test Suite Hardening (`93` tests, `98%` branch+statement coverage)**: Add bilingual B17 embedded Linux (`Apache/2.4.x`, `119.xx` firmware) troubleshooting guidance to `docs/INSTALL.md` and `docs/FAQ.md`; add `tests/test_chaos_and_invariance.py` (phantom flood bounds, concurrent write rollback convergence, 15-cycle reload task/memory invariance), full-integration `strip_python` AST equivalence tests, and Markdown relative link/anchor hygiene validation.

## [0.1.10] - 2026-12-09

### Changed
- **Entity Render Deduplication & +30% Dynamic Throughput**: Centralized single-lookup `_state_signature(unit)` deduplication on `ZhongHongUnitEntity` (`-22.3%` entity render latency, `+30.1%` dynamic UDP `ST_ALL` throughput at `222k pkt/s`), preserved CPython 3.12+ inline managed entity dictionaries (`-2.2%` heap across 16 units / 33 entities), pre-stored slotted `UnitState.addr`, fast-pathed empty `pending` checks, gated `ST_BUS` registry pruning on topology changes, and skipped `units` deep-cloning during diagnostics redaction.
- **Zero-Buffer-Copy `FrameReader.feed()` & Codec/Session Dedup**: Scanned incoming chunks directly via `memoryview` when `FrameReader._buf` is empty, verified checksums before `bytes` slicing, used C `bytes.find` for empty-status probing, unified `_broadcast_query` / `_unit_frame` / `_UnitAddr` in `transport/protocol.py`, and consolidated Future cleanup (`_settle_future`), port/gateway helpers, and `stats()` in `transport/client.py`.
- **Smaller Release Bundle (`-18.6%` Unpacked Python) & Stricter Lint/Doc Hygiene**: Stripped runtime-dead `if TYPE_CHECKING:` blocks and excess indentation in `scripts/build_release_zip.py` (`zhonghong_local.zip` `78.9 KB`, unpacked `.py` `-25.0 KB`), expanded Ruff rules (`I`, `SIM`, `PIE`, `C4`, `RUF`), added automated present-tense comment/doc hygiene tests, and synchronized `README.md`, `info.md`, and `zh-Hans.json` (`柔风` for `diffuse`, `3 s` TCP sync, `+0.7 s / +2.2 s` readback, `ST_BUS` anti-phantom gating).

## [0.1.9] - 2026-12-08

### Changed
- **Zero-Copy Cursor `FrameReader` & Faster Stream Resync**: Upgraded `FrameReader` (`_scan_frames(memoryview)`) to parse binary gateway streams in a single cursor pass without intermediate `bytearray` `memmove` shifts or generator allocations (`1.91x` faster stream decoding and `-30.1%` peak allocation), while supporting `memoryview` / `bytearray` inputs in `decode_datagram`.
- **0-ms TCP Handshake EOF, Gateway-Agnostic ACKs & Eager HA Background Tasks**: Woke pending handshake waiters immediately on socket EOF in `ZhongHongTcpClient._read_loop`, switched control echo tracking (`_acks`) to gateway-agnostic 5-byte command slices (`raw[1:6]`), strictly validated bracketed IPv6 literals and canonicalized IP addresses in `validate_host`, and routed background tasks through `hass.async_create_background_task(..., eager_start=True)`.
- **Shared `DeviceInfo`, Slotted Unsubscribe Handles & Immutable Static Attributes**: Shared one cached `DeviceInfo` instance and `addr_str` per indoor unit across `ZhongHongClimateEntity` and `ZhongHongFaultSensor`, replaced unsubscribe closures with slotted `_UnitUnsub` / `_StateUnsub` objects (`-18.0%` heap across 16 units / 33 entities), and froze zero-fault static attributes with read-only `MappingProxyType`.

## [0.1.8] - 2026-12-08

### Fixed
- **Strict `ST_BUS` Gate Against Phantom Indoor Units (`HAIF-Hi32` TCP `:9999`)**: Require an authoritative `0x50/0x02` (`ST_BUS`, strict `0x01` online byte) bus confirmation before registering any unit seen in `ST_ONE` / `ST_SOME` / post-bus `ST_ALL` frames so unpopulated RS-485 slots carrying reused scratch bytes (`0x00`/`0x01`) can never spawn phantom `AC X-Y` entities, and purge pre-bus phantoms plus orphaned entities when `ST_BUS` arrives.
- **5x Faster TCP Status Sync & Post-Write Readback**: Lower default TCP periodic sync (`probe_interval`) from `15.0 s` to `3.0 s`, split `ST_BUS` / `ST_ALL` handshake waits in `ZhongHongTcpClient` with single-frame TCP transmit pacing, and accelerate post-write readback to `+0.7 s / +2.2 s` with a full `query_all` check on every step.

## [0.1.7] - 2026-12-08

### Changed
- **Zero-Allocation Hot Paths & Memory Reduction**: Added `__slots__` across `ZhongHongHub`, `_GatewaySession`, `ZhongHongUdpClient`, and `ZhongHongTcpClient`; added an identical-datagram fast path in `ZhongHongUdpClient`; reclaimed high-water `FrameReader` buffers above `256 B`; replaced global query dicts with fixed immutable tuples for gateways `0–2`; switched listener buckets to copy-on-write `tuple`s; replaced per-unit `9 B` slicing and `UnitStatus`/dict allocations with zero-alloc `startswith` and scalar `_apply_unit_raw` dispatch; and made regex compilation lazy with an O(1) prefix fast path in `infer_suggested_area`.
- **Entity State Deduplication & HA `recorder` SQLite Relief**: Added `_unrecorded_attributes` on `ZhongHongClimateEntity`, `ZhongHongFaultSensor`, and `ZhongHongGatewayRttSensor` (`-95%` daily `state_attributes` churn); pre-cached zero-fault `extra_state_attributes` dicts; added state signature deduplication on climate and fault sensors; and increased steady gateway RTT reporting cadence to `60.0 s` with a `1.0 s` spike cooldown.
- **Compact Release Archive & Brand Assets**: Quantized `brand/*.png` to premultiplied 256-color indexed RGBA palettes (`-56.7%` PNG asset size at `59–63 dB` PSNR), stripped Python comments/docstrings via AST/tokenize in `scripts/build_release_zip.py`, minified `.json` assets, and stored `.png` entries with `ZIP_STORED` (`zhonghong_local.zip` reduced from `131.7 KB` to `77.5 KB`, `-41.2%`).
- **Bilingual Documentation**: Updated `README.md`, `info.md`, and repository metadata with symmetric English and Simplified Chinese documentation.

## [0.1.6] - 2026-12-07

### Fixed
- **Ignore `HAIF-Hi32` Empty-Slot (`0x02`) Scans & Prune Orphan Devices**: Treat power/online byte `0x02` (`ONLINE_OFF`) in `ST_ONE` / `ST_ALL` / `ST_SOME` frames as offline instead of spawning phantom indoor unit entities, lock `FrameReader` onto the discovered status gateway address to avoid binary banner collisions, and remove stale unconfigured phantom devices/entities when an authoritative `0x50/0x02` bus list arrives.
- **TCP Status Sync & Post-Command Readback**: Decouple TCP periodic `query_all` refreshes (`15 s` interval) from `last_rx` so gateway heartbeats and background `ST_ONE` scans no longer starve status updates; wait for the `ST_BUS` response before sending and awaiting `ST_ALL` on session startup; and schedule `+1.5 s` / `+4.5 s` post-write readback queries so units whose gateways omit automatic pushes after TCP writes update promptly instead of reverting.
- **Clean Default Entity IDs & Legacy Migration**: Change default unmapped unit naming from `空调 X-Y` (which `slugify` converted to `kong_diao_x_y`) to `AC X-Y` (`climate.ac_x_y`), and automatically migrate untouched `kong_diao_*` entity IDs and default device names on startup.

## [0.1.5] - 2026-12-07

### Fixed
- **Single-Frame RS485 Pacing on TCP `:9999` (`HAIF-Hi32` Compatibility)**: Send single 7-byte `query_bus` and `query_all` frames sequentially with dedicated RS485 response windows during ConfigFlow probing (`8 s` TCP scan budget, probing gateways `1`, `0`, and `2`, plus single-slot EOF reconnect retry) and runtime TCP session startup, preventing concatenated 14-byte TCP bursts and early `0.4 s` timeouts on 9600-baud RS485 bridges.
- **5-Byte Empty Status & Heartbeat Stream Disambiguation**: Accept valid checksum-verified 5-byte `0x50` status replies with `count == 0` during TCP probing, resolve `0x12 0x34` heartbeats followed directly by a valid frame in `FrameReader`, persist auto-detected non-default gateway addresses (`gw=2`) from ConfigFlow, and raise default `probe_timeout` to `5.0 s`.

## [0.1.4] - 2026-12-07

### Added
- **V2.37 `0x50/0x04` OEM ASCII Fault Decoding**: Added `ST_FAULT` / `UnitFault` (`Frame.faults()`) and `client.query_faults()`, auto-querying OEM fault strings on non-zero unit errors and exposing `manufacturer_fault_code` in the fault sensor attributes and diagnostics.
- **Multi-Unit Broadcast Echoes & Swing Write**: Supported 7-byte multi-unit broadcast control echoes (`FF FF`) and optional `swing` (`0x35`) writes in `ZhongHongHub.async_write_unit()`.
- **Property-Based Fuzz Suite**: Added deterministic `Hypothesis` fuzz coverage in `tests/test_fuzz.py` and wired `hypothesis` into CI (`tests.yml` and `release.yml`).

### Changed
- **Protocol & Codec Hot-Path Optimization**: Added per-gateway query caches (`query_all`, `query_bus`, `query_faults`), static `query_gateway_id()`, single-allocation integer fast paths for `query_one`/`command`, zero-`FrameReader` UDP single-frame decoding with `expect_uid` gating, and `gw=0x12` vs `0x12 0x34` heartbeat disambiguation.
- **Decoupled Async Transport & Zero-Task UDP Poll Loop**: Split command pacing (`_cmd_lock`) from TCP/UDP reads and probes (`_write_lock` / synchronous `_sendto`), added FIFO ACK queues for concurrent identical writes, replaced per-poll `asyncio.ensure_future` tasks with single-Future waiters, and added multi-round cold-ARP handshakes plus periodic `query_bus` discovery every 30 UDP polls.
- **Hub Short-Circuit Caching & Telemetry Throttling**: Added two-level `ST_ALL` / per-unit raw byte short-circuiting (`ZhongHongHub._on_frame`) and `ZhongHongGatewayRttSensor` state-write throttling for sub-`0.5 ms` steady jitter.

### Fixed
- **Home Assistant `2026.9+` Native `OptionsFlow`**: Switched `ZhongHongLocalConfigFlow.async_get_options_flow` to a zero-argument `ZhongHongLocalOptionsFlow()` avoiding `ValueError` on `self.config_entry` initialization.
- **Direct Task Cancellation Cleanup**: Ensured `_GatewaySession._run()` closes its underlying UDP/TCP transport cleanly on `CancelledError`.

## [0.1.3] - 2026-12-06

### Changed
- **Minimum Home Assistant `2026.9.0`**: Raised the minimum supported Home Assistant version in `hacs.json` and documentation to `2026.9.0`.
- **HA `2026.9+` Native APIs**: Standardized on typed `ZhongHongConfigEntry = ConfigEntry[ZhongHongHub]` (`entry.runtime_data`), removed `hass.data[DOMAIN]` fallback storage, and used native `ClimateEntity` temperature attributes (`native_*`) and `ClimateEntityFeature.TURN_ON`/`TURN_OFF` directly without pre-`2026.9` compatibility shims.
- **Modular Subpackage Structure**: Reorganized internal integration modules under `transport/` (`protocol.py`, `client.py`) and `core/` (`hub.py`, `entity.py`) using static relative imports while keeping root Home Assistant contract and platform files intact.

## [0.1.2] - 2026-12-06

### Changed
- Internal refactor with no change to features or behavior: UDP and TCP sessions share one session base, climate and fault-sensor entities share one unit-entity base, config and options flows share one validation/probe path, and fan-mode tables come from a single protocol definition.
- Frame handling parses presence and status records once per frame.
- Release zip omits files Home Assistant does not load at runtime (`strings.json`, brand SVG sources).
- Losslessly optimized brand PNG assets (`optimize=True`, pixel-identical).
- Docstrings and comments rewritten to describe the current implementation.

## [0.1.1] - 2026-12-04

### Fixed
- **TCP Gateway Auto-Fallback (`0` vs `1`)**: `ZhongHongTcpClient` and TCP ConfigFlow probing now use `FrameReader(None)` and automatically fall back between gateway address `0` and `1` on handshake timeout, matching `ZhongHongUdpClient` so `gw=0` B17/Keil TCP gateways work out of the box even when `gateway_addr=1` is configured.
- **Signed `int8` Room Temperature & Sentinel Filtering**: Decode room temperature bytes as signed `int8` (`room - 256` when `>= 0x80`) so sub-zero readings render accurately instead of `251..255 °C`, and ignore out-of-range sensor fault sentinels (`< -40 °C` or `> 100 °C`).

## [0.1.0] - 2026-12-04

### Added
- **Zero-dependency `<1 ms` Local Binary Engine**: Pure Python `asyncio` implementation supporting both **UDP `:43708`** (universal across Keil-EWEB / B17 local-only firmwares where TCP `:9999` is disabled) and **TCP `:9999`** persistent push sockets (`"requirements": []`).
- **Smart Handshake & Auto-Discovery**: Automatic `gateway_addr` (`0` vs `1`) detection, `0xB0` 16-byte hardware UID identification on UDP, and live indoor unit discovery from `0x50`/`0x02` bus presence and `0x50`/`0x01`/`0x0F`/`0xFF` status frames.
- **UI `ConfigFlow` & `OptionsFlow`**: Graphical setup with live gateway probing and automatic **UDP `:43708` <-> TCP `:9999` fallback** if the wrong transport mode is selected, plus optional `1-1=餐厅空调` multiline room mapping.
- **Full `ClimateEntity` + `RestoreEntity`**: Supports `OFF`, `COOL`, `HEAT`, `DRY`, `FAN_ONLY`, `AUTO`, `16–32 °C` (`1 °C` step), live room temperature, 7 native fan speeds (`auto`, `breeze`, `low`, `medium_low`, `medium`, `medium_high`, `high`) with complete `zh-Hans` & `en` translations, optimistic UI feedback, 7-byte write echo verification, `100 ms` RS-485 bus write pacing, and automatic `suggested_area` inference (`餐厅空调` -> `餐厅`).
- **Diagnostics & Sensors**: Per-unit fault code diagnostic sensor, gateway round-trip latency (`ms`) diagnostic sensor, and IP-redacted Home Assistant integration diagnostics.
