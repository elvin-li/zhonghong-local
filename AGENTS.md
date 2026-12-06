# ZhongHong Local VRF Integration Standards

These rules apply to all AI agents and contributors working on `custom_components/zhonghong_local/`.

## 1. Latest Home Assistant Docs & Core Source First — Minimum Floor `2026.9.0`

- **Verify against latest HA first**: Before designing, coding, or refactoring HA integration logic, consult the latest Home Assistant Developer Documentation (`https://developers.home-assistant.io/`) and inspect the installed Home Assistant Core source (`homeassistant` package in the active Python environment).
- **Minimum HA floor is `2026.9.0`**:
  - Raise and synchronize the minimum version from `2024.7.0` to `2026.9.0` in `hacs.json` (`"homeassistant": "2026.9.0"`), `README.md`, and `tests/test_strings_and_hygiene.py`.
  - **Never** add `"homeassistant"` to `custom_components/zhonghong_local/manifest.json` (`hassfest` forbids unknown manifest keys, and `test_strings_and_hygiene.py` enforces sorted keys after `"domain"` and `"name"`).
- **Use HA `2026.9+` native APIs directly**:
  - Use typed `ConfigEntry[ZhongHongRuntimeData]` (`entry.runtime_data`), `async_forward_entry_setups` / `async_unload_platforms`, `has_entity_name = True`, `translation_key`, `EntityDescription`, `ClimateEntityFeature.TURN_ON` / `TURN_OFF`, `homeassistant.helpers.*`, and strict non-blocking async I/O.
  - Drop any pre-`2026.9` compatibility fallbacks or version probes.

## 2. Organize Same-Type `.py` Modules as Python Subpackages

- **Keep HA root contract files at `custom_components/zhonghong_local/`**:
  - `__init__.py`, `manifest.json`, `config_flow.py`, `const.py`, `diagnostics.py`, `strings.json`, `translations/`, `brand/`, and thin platform entry modules (`climate.py`, `sensor.py`, etc.).
- **Group same-type internal `.py` modules into directory-based Python packages** with explicit `__init__.py` interfaces when subsystems have multiple files (e.g., `transport/` for `protocol.py` + `client.py`, `core/` for `hub.py` + `entity.py`, or future platforms/features like screen switches, extended sensors, and firmware/gateway helpers).
- Use static relative imports (`from .transport import ...`), avoid synchronous `importlib.import_module` on the event loop, and ensure `scripts/` / `zip_release` packaging includes all subpackages cleanly.

## 3. Repository Hygiene

- Never commit local paths, LAN IPs, or personal identifiers; keep `tests/test_strings_and_hygiene.py`, `ruff`, `hassfest`, and `hacs` checks green.
