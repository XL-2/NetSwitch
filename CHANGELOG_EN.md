# NetSwitch Changelog

[中文](CHANGELOG.md) | [English](CHANGELOG_EN.md)

The complete history of every release from v1.0.0 to date, newest first.

## Version Overview

| Version | Date | Summary |
| --- | --- | --- |
| v1.5.16 | 2026-12-22 | Sync the remaining tray checkmarks (Show window / Panel style / Autostart) |
| v1.5.15 | 2026-12-22 | Fix stale (looks reversed) Game/Download checkmarks in tray menu |
| v1.5.14 | 2026-12-15 | Fix blank Ethernet speed in the panel |
| v1.5.13 | 2026-12-15 | Fix tray icon / panel mode mismatch on startup |
| v1.5.12 | 2026-12-14 | Fix tray icon stuck in loading ring after switching |
| v1.5.11 | 2026-12-14 | Ignore IPv6 failures + only notify on switch results + tray spinner |
| v1.5.10 | 2026-12-14 | Installer auto-closes running instances |
| v1.5.9 | 2026-12-14 | Drop "balanced/custom" state, show the real egress only |
| v1.5.8 | 2026-12-14 | Rewrite writes with netsh/route.exe, drop PowerShell dependency |
| v1.5.7 | 2026-12-13 | **Major fix**: write route metrics too, so "Wi-Fi first" finally works |
| v1.5.6 | 2026-12-13 | Fix undersized tray icons |
| v1.5.5 | 2026-12-13 | Transparent vector icons, light/dark theme aware |
| v1.5.4 | 2026-12-11 | Fix off-center top dock and wrong startup position |
| v1.5.3 | 2026-12-03 | Visible top handle + no instant re-reveal after tucking |
| v1.5.2 | 2026-12-03 | Leave a small handle when docked; stricter top-edge trigger |
| v1.5.1 | 2026-12-03 | Island auto-hides when dragged above the screen |
| v1.5.0 | 2026-12-03 | Three panel styles (island / card / status bar) |
| v1.4.2 | 2026-12-03 | Switching animation + background threads |
| v1.4.1 | 2026-12-03 | Fix hard-edged bright patch at 150% scaling |
| v1.4.0 | 2026-12-03 | High-DPI awareness + configurable install path |
| v1.3.0 | 2026-12-03 | Windows 11 acrylic blur + rounded corners |
| v1.2.0 | 2026-12-03 | Detect adapters by hardware type + gray out single-adapter |
| v1.1.0 | 2026-12-03 | Ship usage guide inside the install directory |
| v1.0.0 | 2026-12-03 | First release: scripts → floating window → tray → installer |

---

## v1.5.16 (2026-12-22)

**Fix the remaining stale tray-menu checkmarks (Show window / Panel style / Autostart)**

- Symptom: after switching modes, the "Show window" checkmark still sat on its previous value; the "Panel style" radio and "Launch at startup" check had the same problem.
- Root cause: same as v1.5.15 — pystray's native menu evaluates `checked` only when the menu is built. These three actions change state later on the main thread via a queue (the menu had already been rebuilt with the old value when the tray callback returned), and previously `update_menu()` was only called when `current` changed.
- Fix: added `App._refresh_tray_menu()` as the single entry point and call `refresh_menu()` right after state changes in `set_style()`, `show_window()`, `hide_window()` and `on_toggle_autostart()`. All four checkable tray groups (mode, show window, panel style, autostart) now stay in sync.
- Also: `show_window()` now calls `_render()` so changes made while hidden show up immediately instead of waiting for the next poll; the three style items in the panel's own context menu now share one `StringVar` so the mutually exclusive highlight no longer briefly shows two checked items.
- Verified: all 5 mock tests pass — menu rebuild on mode change (only on change), `set_style`, hide/show, autostart toggle, and safe when no tray exists.

## v1.5.15 (2026-12-22)

**Fix "reversed" Game / Download checkmarks in the tray context menu**

- Symptom: after switching modes, the checkmark in the tray context menu still sat on the previous mode, looking exactly opposite to the panel and icon.
- Root cause: pystray's native Windows menu evaluates the `checked` callbacks only when the menu is built and never recalculates them. `app.current` changes only after the background switch completes, and the code never called `update_menu()`. pystray rebuilds the menu only when a menu-item callback returns — which happens right after `apply()` is queued, before the switch finishes — so the old mode is baked in.
- Fix: `_set_state()` remembers the previous `current` and calls the new `Tray.refresh_menu()` (`icon.update_menu()`) whenever it changes; an unchanged mode does not rebuild.
- Verified: mocked `_set_state` — rebuild only on change (download → 1, game → 2, same mode → 0 extra, back → 3).

## v1.5.14 (2026-12-15)

**Fix blank Ethernet speed in the panel**

- Root cause: after 1.5.8 switched to `get_iface_state_netsh()`, `ethSpeed` was hardcoded to an empty string; only the old PowerShell fallback filled it in.
- Fix: added `iface_link_speed(idx)` using ctypes `iphlpapi.GetIfEntry` to read `dwSpeed` directly (milliseconds, no PowerShell), formatted by `_fmt_speed` as `100 Mbps` / `1 Gbps` / `2.5 Gbps`.
- Verified: IfIndex 19 → 100 Mbps, 20 → 1.4 Gbps.

## v1.5.13 (2026-12-15)

**Fix "tray shows Ethernet, panel shows Wi-Fi" on startup**

- Root cause: pystray's setup thread hadn't added the icon yet (`icon.visible` still False) when the icon was changed; the startup routine overwrote it with the old image while `_icon_mode` was already marked as updated, so all later syncs were skipped.
- Fix: `Tray.ready()` now checks `icon.visible`; if not ready, retries via `root.after(100, ...)` (up to 6 seconds), and `set_mode` returns False to clear `_icon_mode` for the next refresh.

## v1.5.12 (2026-12-14)

**Fix tray icon stuck spinning after a successful switch**

- Root cause: the spinner changed `icon.icon` directly, bypassing `App._icon_mode`; `sync_tray_icon` compared `(mode, theme)` and returned early when the mode hadn't changed (e.g. clicking "Wi-Fi first" twice), so the icon never reverted.
- Fix: both spinner start/stop invalidate the cache and `after_cancel` pending frames; `_apply_done` restores the icon regardless of read success; `_apply_worker` wrapped in try/except so it can never stay busy forever.

## v1.5.11 (2026-12-14)

- IPv6 interface metric write failures (no IPv6 default route → "element not found") no longer fail the whole operation; the real egress decides success.
- `flash()` gained a `notify` flag: only switch success/failure pops a tray balloon; hiding the window, toggling autostart, opening the guide no longer interrupt.
- Tray icon now shows a 12-frame loading ring during switching, reverting to Ethernet/Wi-Fi afterwards.

## v1.5.10 (2026-12-14)

**Installer auto-closes running instances**

- `running_instances()` uses a Toolhelp32 snapshot + `QueryFullProcessImageNameW` for real paths; `stop_running()` terminates in a loop until empty, reporting PID + path for any it can't close.
- `copy_file_retry()` retries up to 14 times, then renames the old exe to `.old` as a last resort.
- Detects running instances on launch with a yellow warning; clicking Install prompts for confirmation, then closes, overwrites, and relaunches automatically — no manual tray exit needed.

## v1.5.9 (2026-12-14)

- Removed the "balanced/custom" state; the panel and tray now show only "Ethernet first" or "Wi-Fi first".
- Added `best_if_index()` (`GetBestInterface`) to ask the OS directly when metrics tie — millisecond-level, no subprocess.
- Removed all `custom` state code (bidirectional-arrow geometry, text, mappings).

## v1.5.8 (2026-12-14)

**Write mechanism rewritten**

- Writes moved from PowerShell to `netsh interface ipv4/ipv6 set interface` + `route change`. Previously a slow PowerShell startup or a security-software hook could fail the whole script, while `-ErrorAction SilentlyContinue` swallowed the real error.
- Each step now throws its own error; the "run as administrator" hint appears only when the error mentions elevation / access denied.
- Status reads moved to `netsh` (~1.3 s, down from PowerShell's occasional 10+ seconds).

## v1.5.7 (2026-12-13)

**Major fix: "Wi-Fi first" had never actually worked**

- Root cause: Windows chooses routes by the **sum of interface metric + route metric**. The original only changed `Set-NetIPInterface -InterfaceMetric`; the DHCP-created default route kept its RouteMetric (gigabit Ethernet = 10, Wi-Fi = 50), so Wi-Fi 10+50=60 always lost to Ethernet 20+10=30.
- Fix: apply now also runs `Set-NetRoute -RouteMetric` on `0.0.0.0/0` and `::/0`; added `ethCost`/`wlanCost` effective-cost display and mode detection via the real egress.
- Verifies the egress right after writing (red warning on mismatch); stores the chosen mode in config and rewrites once on startup/reconnect if the system reset the metrics.

## v1.5.6 (2026-12-13)

**Fix undersized tray icons**

- Root cause: the glyph occupied only 61%×50% of the 128px canvas; at 150% DPI a 24px tray slot rendered at just ~15×12px.
- Fix: `getbbox()` to trim transparent padding, then scale to 128×0.96 and center; supersampling raised from 512 to 768.
- Kept the "rounded body + 3 enclosed slots" Ethernet glyph — most legible at small sizes (comb-teeth and single-notch variants both blurred at 16–24px and were rejected).

## v1.5.5 (2026-12-13)

**Transparent vector icons**

- Added `_paint_glyph()` to draw Ethernet / Wi-Fi / arrow geometry, shared by panel and tray.
- Tray icons dropped the rounded backdrop for transparent-background pure graphics; 768px supersampling → 128px, then pystray generates 16/24/32/48/64 variants.
- `taskbar_is_light()` reads the registry to darken mode colors to 50% on light taskbars, bright on dark; the 5-second poll also detects theme changes.

## v1.5.4 (2026-12-11)

**Fix off-center startup**

- Cause 1: `dock("top")` used `winfo_x()` as the horizontal position, so the handle always stayed wherever it was last dragged.
- Cause 2: the `-AtLogOn` task had no delay, so `SPI_GETWORKAREA` returned the 1024×768 default at boot and centering landed in the top-left.
- Fix: added `_center_x()` so top docking always recenters; added `_recheck_start_pos()` to re-read the work area and correct after 2.5 s; added `PT10S` task delay (in both the installer and the app).

## v1.5.3 (2026-12-03)

- Fixed "no visible handle after docking, can't tell it's docked": added an `_reveal_armed` gate so it won't bounce back until the mouse leaves the hot zone; handle redrawn as a dark capsule with a mode-colored dot (4x supersampling).
- Fixed `SetWindowRgn` swallowing a queued `geometry()` move — order is now geometry → `update_idletasks` → restore the full window region.
- Fixed switching styles while tucked, which used to push the window off-screen.

## v1.5.2 (2026-12-03)

- Leaves a 12px handle when docked at the top (1.5.1 hid everything with no trace).
- Only docks when dragged beyond the top edge; merely touching the edge doesn't trigger it.
- `CreateRoundRectRgn + SetWindowRgn` clips the window to just the handle, so the rest neither occupies space nor receives clicks.

## v1.5.1 (2026-12-03)

- The island auto-tucks into the top edge when dragged above the screen; slides out on mouse proximity and retracts automatically.
- Added `"top"` to `dock`; `config.json` persists and restores the `dock` field.

## v1.5.0 (2026-12-03)

**Three panel styles**

- Added island (240×40), compact card (300×116), and IME-style bar (216×36); removed the old large panel.
- Different info per style: island collapsed shows mode + speed, expanded shows speed/IP/node + buttons; card shows two rows + one large toggle; status bar has a ⇄ button.
- Added a right-click menu (switch mode / style submenu / refresh / guide / hide / exit), a tray style submenu, and a `--style` launch flag.
- Key gotcha: Tk only fires `<B1-Motion>` during a drag — the threshold check must live there, not in `<Motion>`, where it never fires.

## v1.4.2 (2026-12-03)

- Moved `apply()` / `refresh()` to background threads with a queue, fixing the frozen window during switches.
- Added a 12-frame spinner (pre-rendered with PIL, frame swap every 45 ms without full redraw); buttons disabled during busy state.
- Fixed single-adapter buttons not actually disabling and the misleading "no adapter available" flash during the first read.

## v1.4.1 (2026-12-03)

- Fixed the hard-edged bright patch at the panel's left side under 150% scaling: caused by `root.attributes("-alpha", 0.97)` letting a bright window behind show through; changed to `1.0`.

## v1.4.0 (2026-12-03)

- Declared Per-Monitor DPI V2 awareness; scales at 100/125/150/200% without bitmap blur; `--scale` / env var can force a value.
- Install location became an editable field with a Browse button; the installer itself got DPI and window-size adaptive layout.

## v1.3.0 (2026-12-03)

- Windows 11-style acrylic blur + rounded corners. Testing showed `SetWindowCompositionAttribute` blur fails entirely on layered (`-alpha`) windows, so a custom approach was used: screen grab → 1/6 scale → Gaussian blur → dark overlay + highlight, with `CreateRoundRectRgn` for corners.
- Rebuilt the whole window as a single self-drawn Canvas with four button states (normal / hover / active blue gradient / disabled).

## v1.2.0 (2026-12-03)

- Detect adapters by `PhysicalMediaType` instead of name; prefer the adapter with a default gateway when several of the same type exist.
- With only one adapter, buttons are disabled and the label reads "Wi-Fi only / Ethernet only · no switch needed", with dedicated tray text.

## v1.1.0 (2026-12-03)

- Moved the usage guide to the project root as the single source and bundled it into the installer so it lands in the install directory.
- Added a "Usage guide" entry to the window's second row and the tray menu; `VERSION` 1.0.0 → 1.1.0.

## v1.0.0 (2026-12-03)

The first release, accumulated through a series of iterations:

- Three double-clickable batch files (game / Ethernet first, download / Wi-Fi first, restore defaults) with automatic UAC elevation and English-only output to avoid Chinese character mojibake.
- A borderless, always-on-top, draggable tkinter window showing mode, metrics, link speed, IP, SSID and Mesh node, with three buttons + refresh on a 5-second auto-refresh.
- Edge hiding: drag to the left/right edge to snap with only 18px visible; mouse near the edge slides it out, moving away retracts it.
- Tray integration: right-click menu for mode switching, show/hide window, autostart and exit; config in `config.json`; single-instance Mutex.
- PyInstaller-packaged installer (`NetSwitch-Setup.exe`) and portable build (`NetSwitch-便携版.exe`), with shortcuts, uninstall entry, and a scheduled task for autostart.
- Tray icon follows mode: blue Ethernet port = Ethernet first, teal Wi-Fi = Wi-Fi first, gray arrow = default.
- Simplified to two states: removed "default" as a fake third option, keeping `game(eth10/wlan50)` and `download(eth20/wlan10)`.
