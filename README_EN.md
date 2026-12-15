# NetSwitch · Network Priority

[中文](README.md) | **English**

Many PCs have both an Ethernet cable and Wi-Fi connected — and face a dilemma: **Ethernet is often only 100 Mbps but rock-solid with no ping spikes, while Wi-Fi can saturate a gigabit link but may stutter when roaming or signal fluctuates**. NetSwitch was built for exactly this case. It lives in the system tray and lets you switch the outbound priority between the two adapters with one click: stable Ethernet for gaming, full-speed Wi-Fi for downloads. Switching just adjusts interface metrics — no unplugging cables, no digging through system settings.

> This project was developed and debugged entirely with AI, powered by the **WorkBuddy agent**.

- Switch to **Ethernet first** for gaming — stable and low-latency.
- Switch to **Wi-Fi first** for downloads — let your wireless connection run at full speed.

Current version: **1.5.14** · [Full changelog](CHANGELOG_EN.md)

![Preview](界面预览.png)

## Features

- **Three panel styles**: top Dynamic Island, compact card, and IME-style status bar. Switch anytime via the right-click menu on the panel or tray icon; your choice is remembered.
- **Tray icon follows the mode**: blue Ethernet port for "Ethernet first", teal Wi-Fi for "Wi-Fi first". Transparent background, vector-drawn at runtime for any scale — crisp on both light and dark taskbars.
- **Judges by the real route**: the icon and panel show which interface the system is actually using, not what you last clicked. When metrics tie, it asks the OS directly.
- **Non-blocking switches**: switching and status reads run in background threads. A spinning loading ring is shown and the button is disabled to prevent double-clicks.
- **DPI-aware**: scales cleanly at 100% / 125% / 150% / 200%, with Per-Monitor DPI awareness declared — no blurry bitmap stretching.
- **Optional auto-start**: registered as a scheduled task running with highest privileges, so no UAC prompt on login.

## Download & Install

Grab the latest build from [Releases](https://github.com/XL-2/NetSwitch/releases):

- `NetSwitch-Setup.exe` — installer; creates shortcuts, Start Menu entry, and optional auto-start.
- `NetSwitch-便携版.exe` — portable build; run it directly, no shortcuts or auto-start.

Installation steps:

1. Double-click `NetSwitch-Setup.exe`.
2. If Windows says "Windows protected your PC", click **More info → Run anyway** (the binary is unsigned, which is normal).
3. Click "Yes" on the UAC prompt.
4. The default install path is `%LOCALAPPDATA%\Programs\NetSwitch`; change it if you like.
5. Leave "Launch at startup" checked and click "Install".
6. It starts automatically. Open "网络优先级" (Network Priority) from the desktop or Start Menu afterwards.

> Administrator rights are required to change interface metrics. Auto-start runs via Task Scheduler at highest privileges, so it won't prompt.

## Run from Source

Requires Windows and Python 3.8+. Third-party dependencies:

```powershell
pip install pillow pystray
python net_switch_gui.py
```

A UAC prompt appears once on manual launch. You can also use `启动悬浮窗.bat` to start it.

## Three Panel Styles

| Style | Size | Description |
| --- | --- | --- |
| Top Dynamic Island | 240×40 | Centered at the top of the screen; click to expand details; drag past the top edge and release to collapse into a small auto-hiding capsule |
| Compact Card | 300×116 | Docked bottom-right by default; two rows for Ethernet and Wi-Fi, with a large toggle button at the bottom |
| IME Status Bar | 216×36 | Looks like an input-method toolbar; a ⇄ button on the right switches instantly |

All three styles support: dragging by empty space; snapping to left/right screen edges; and a right-click menu (switch mode, change style, refresh, usage guide, hide, exit).

See [使用说明.txt](使用说明.txt) (in Chinese) for full details.

## How It Works

Switching writes two values at once: the **interface metric** and the **default route metric** (gaming: Ethernet 10 / Wi-Fi 50; downloads: Ethernet 20 / Wi-Fi 10). Windows computes the sum when choosing a route — changing only the interface metric is not enough.

Since 1.5.8, writes use `netsh` / `route.exe` instead of PowerShell, avoiding failures caused by slow security-software hooks. Status reads use `netsh` (~1.3 s), and the negotiated link speed is read directly via `iphlpapi.GetIfEntry`.

## FAQ

**Administrator rights**: required to change interface metrics.

**Both adapters needed**: the toggle is disabled if only one adapter (Ethernet or Wi-Fi) is detected.

**Detected by hardware type**: interface names don't matter — renaming to "Office Network" still works. With multiple adapters of the same type, the one with a default gateway is preferred.

**Automatic metric**: turned off after writing, so later link-speed changes won't re-adjust it; uninstalling does not restore it.

**Cross-monitor dragging**: font size does not follow when moving between displays with different DPI (restart required). Use the `--scale 1.25` argument to set it manually.

**Uninstall**: Start Menu → Network Priority → Uninstall, or run `卸载.bat` in the install directory.

## Packaging

The main program and installer are packaged with PyInstaller; the resulting installers are in `发布/` (installer and portable editions).

## License

See [LICENSE](LICENSE).
