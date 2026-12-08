# ZhongHong Local VRF Integration Standards

Standards for contributors and AI agents working in this repository.

## 1. Home Assistant Core & Minimum Floor `2026.9.0`

- **Verify against latest HA first**: Consult the latest Home Assistant Developer Documentation (`https://developers.home-assistant.io/`) and inspect the installed `homeassistant` package in the active Python environment before changing HA integration logic.
- **Minimum HA floor is `2026.9.0`**:
  - Keep the minimum supported HA version at `2026.9.0` across `hacs.json` (`"homeassistant": "2026.9.0"`), `README.md`, `info.md`, and `tests/test_strings_and_hygiene.py`.
  - **Never** add `"homeassistant"` to `custom_components/zhonghong_local/manifest.json` (`hassfest` rejects unknown manifest keys, and `test_strings_and_hygiene.py` enforces sorted keys after `"domain"` and `"name"`).
- **Use HA `2026.9+` native APIs directly**:
  - Use typed `ConfigEntry[ZhongHongHub]` (`entry.runtime_data`), `async_forward_entry_setups` / `async_unload_platforms`, `has_entity_name = True`, `translation_key`, `EntityDescription`, `ClimateEntityFeature.TURN_ON` / `TURN_OFF`, `homeassistant.helpers.*`, and strict non-blocking async I/O.
  - Do not introduce pre-`2026.9` compatibility shims, fallbacks, or version probes.

## 2. Subpackage Organization

- **Keep HA root contract files at `custom_components/zhonghong_local/`**:
  - `__init__.py`, `manifest.json`, `config_flow.py`, `const.py`, `diagnostics.py`, `strings.json`, `translations/`, `brand/`, and thin platform entry modules (`climate.py`, `sensor.py`, etc.).
- **Group same-type internal `.py` modules into directory-based Python packages** with explicit `__init__.py` interfaces when subsystems have multiple files (e.g., `transport/` for `protocol.py` + `client.py`, `core/` for `hub.py` + `entity.py`).
- Use static relative imports (`from .transport import ...`), avoid synchronous `importlib.import_module` on the event loop, and ensure `scripts/build_release_zip.py` packages all subpackages cleanly.

## 3. Repository Hygiene

- Never commit local paths, LAN IPs, or personal identifiers; keep `tests/test_strings_and_hygiene.py`, `ruff`, `hassfest`, and `hacs` checks green.
