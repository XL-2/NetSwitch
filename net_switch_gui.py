# -*- coding: utf-8 -*-
"""
网络优先级悬浮窗
- 游戏模式：有线优先（以太网 metric 10 / WLAN 50）
- 下载模式：无线优先（以太网 metric 20 / WLAN 10）
需要管理员权限，请通过同目录的 “启动悬浮窗.bat” 启动。
"""

import argparse
import ctypes
import json
import os
import queue
import re
import subprocess
import sys
import threading
import time
import traceback
from datetime import datetime

import tkinter as tk
from tkinter import messagebox

CREATE_NO_WINDOW = 0x08000000
BASE_DIR = os.path.dirname(os.path.abspath(__file__))
if getattr(sys, "frozen", False):
    # 打包成 exe 后程序目录通常不可写，配置和日志放 %APPDATA%
    DATA_DIR = os.path.join(os.environ.get("APPDATA", BASE_DIR), "NetSwitch")
else:
    DATA_DIR = BASE_DIR
try:
    os.makedirs(DATA_DIR, exist_ok=True)
except Exception:
    DATA_DIR = BASE_DIR
LOG_PATH = os.path.join(DATA_DIR, "net_switch_gui.log")
CONFIG_PATH = os.path.join(DATA_DIR, "config.json")
README_PATH = os.path.join(BASE_DIR, "使用说明.txt")
TASK_NAME = "NetSwitchTray"
POLL_MS = 7000          # 状态轮询间隔：netsh 读一次约 1.3 秒，太密会白烧 CPU

MODES = {
    "game":     {"eth": 10, "wlan": 50, "label": "游戏模式 · 有线优先"},
    "download": {"eth": 20, "wlan": 10, "label": "下载模式 · 无线优先"},
}

# 已知 Mesh 节点的 5G BSSID -> 显示名
NODE_MAP = {
    "28:d1:27:e5:c0:01": "AX1800 (.26)",
    "64:64:4a:2d:cf:e3": "AX6 (.217)",
}

PS_QUERY = r"""
$ErrorActionPreference = 'SilentlyContinue'

# 在候选网卡里挑一块：优先有默认网关的，其次跃点数小的
function Pick-Ad($list) {
  $c = @()
  foreach ($a in @($list)) {
    if (-not $a) { continue }
    $gw = @(Get-NetRoute -InterfaceIndex $a.ifIndex -DestinationPrefix '0.0.0.0/0').Count
    $ipi = @(Get-NetIPInterface -InterfaceIndex $a.ifIndex -AddressFamily IPv4) | Select-Object -First 1
    $m = 9999
    if ($ipi) { $m = $ipi.InterfaceMetric }
    $c += [pscustomobject]@{ Ad = $a; Gw = $gw; Metric = $m }
  }
  if ($c.Count -eq 0) { return $null }
  return ($c | Sort-Object @{Expression={ $_.Gw -gt 0 }; Descending=$true}, Metric | Select-Object -First 1).Ad
}

# Windows 选路看的是「路由跃点 + 接口跃点」，只压接口跃点是不够的。
# 这里算一条接口走公网的真实代价：默认路由里最小的 RouteMetric 加上接口跃点。
function Get-EgressCost($idx, $ifm) {
  if (-not $idx) { return -1 }
  $best = -1
  foreach ($prefix in @('0.0.0.0/0', '::/0')) {
    $rs = @(Get-NetRoute -InterfaceIndex $idx -DestinationPrefix $prefix -ErrorAction SilentlyContinue)
    foreach ($r in $rs) {
      $cost = [int]$r.RouteMetric + [int]$ifm
      if ($best -lt 0 -or $cost -lt $best) { $best = $cost }
    }
  }
  return $best
}

$phys = @(Get-NetAdapter -Physical | Where-Object { $_.Status -eq 'Up' })

# 按物理媒体类型识别，不依赖网卡名字；认不出来时退回名字匹配
$ethList = @($phys | Where-Object { $_.PhysicalMediaType -eq '802.3' })
if ($ethList.Count -eq 0) {
  $ethList = @($phys | Where-Object { $_.InterfaceAlias -match '^(Ethernet|以太网)' })
}
$wlanList = @($phys | Where-Object { $_.PhysicalMediaType -eq 'Native 802.11' })
if ($wlanList.Count -eq 0) {
  $wlanList = @($phys | Where-Object { $_.InterfaceAlias -match '^(WLAN|Wi-Fi)' })
}

$e = Pick-Ad $ethList
$w = Pick-Ad $wlanList

$ethIdx = 0; $ethMetric = -1; $ethIP = ''; $ethSpeed = ''; $ethAlias = ''
if ($e) {
  $ethIdx = $e.ifIndex; $ethAlias = $e.Name; $ethSpeed = $e.LinkSpeed
  $ipi = @(Get-NetIPInterface -InterfaceIndex $ethIdx -AddressFamily IPv4) | Select-Object -First 1
  if ($ipi) { $ethMetric = $ipi.InterfaceMetric }
  $ea = Get-NetIPAddress -InterfaceIndex $ethIdx -AddressFamily IPv4 | Where-Object { $_.IPAddress -ne '127.0.0.1' } | Select-Object -First 1
  if ($ea) { $ethIP = $ea.IPAddress }
}

$wlanIdx = 0; $wlanMetric = -1; $wlanIP = ''; $wlanAlias = ''
if ($w) {
  $wlanIdx = $w.ifIndex; $wlanAlias = $w.Name
  $ipi = @(Get-NetIPInterface -InterfaceIndex $wlanIdx -AddressFamily IPv4) | Select-Object -First 1
  if ($ipi) { $wlanMetric = $ipi.InterfaceMetric }
  $wa = Get-NetIPAddress -InterfaceIndex $wlanIdx -AddressFamily IPv4 | Where-Object { $_.IPAddress -ne '127.0.0.1' } | Select-Object -First 1
  if ($wa) { $wlanIP = $wa.IPAddress }
}

[pscustomobject]@{
  ethIdx = $ethIdx; ethMetric = $ethMetric; ethIP = $ethIP; ethSpeed = $ethSpeed
  ethAlias = $ethAlias; ethCount = $ethList.Count
  ethCost = (Get-EgressCost $ethIdx $ethMetric)
  wlanIdx = $wlanIdx; wlanMetric = $wlanMetric; wlanIP = $wlanIP
  wlanAlias = $wlanAlias; wlanCount = $wlanList.Count
  wlanCost = (Get-EgressCost $wlanIdx $wlanMetric)
} | ConvertTo-Json -Compress
"""


def log(msg):
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as f:
            f.write("[%s] %s\n" % (datetime.now().strftime("%Y-%m-%d %H:%M:%S"), msg))
    except Exception:
        pass


# ==================== 高 DPI 适配 ====================
def enable_dpi_awareness():
    """声明 DPI 感知。不声明的话 Windows 会把整个窗口当成位图拉伸，
    150% 缩放下文字和圆角全糊，这是颗粒感的根因。"""
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return "per-monitor-v2"
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return "per-monitor"
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
        return "system"
    except Exception:
        return "none"


def dpi_scale(root=None):
    """返回界面缩放系数（100% = 1.0，150% = 1.5）。"""
    env = os.environ.get("NETSWITCH_SCALE")
    if env:
        try:
            return max(0.5, min(4.0, float(env)))
        except Exception:
            pass
    dpi = 0
    try:
        if root is not None:
            hwnd = root.winfo_id()
            parent = ctypes.windll.user32.GetParent(hwnd)
            dpi = ctypes.windll.user32.GetDpiForWindow(parent or hwnd)
    except Exception:
        dpi = 0
    if not dpi:
        try:
            dpi = ctypes.windll.user32.GetDpiForSystem()
        except Exception:
            dpi = 0
    if not dpi and root is not None:
        try:
            dpi = int(round(root.winfo_fpixels("1i")))
        except Exception:
            dpi = 0
    if not dpi:
        dpi = 96
    return max(0.75, min(3.5, dpi / 96.0))


def load_config():
    try:
        with open(CONFIG_PATH, "r", encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return {}


def save_config(cfg):
    try:
        with open(CONFIG_PATH, "w", encoding="utf-8") as f:
            json.dump(cfg, f, ensure_ascii=False, indent=2)
    except Exception:
        log("save config failed: " + traceback.format_exc())


def open_readme():
    """打开程序目录下的使用说明，找不到就让资源管理器定位程序目录。"""
    if os.path.exists(README_PATH):
        try:
            os.startfile(README_PATH)
            return True
        except Exception:
            log("open readme failed: " + traceback.format_exc())
    try:
        os.startfile(BASE_DIR)
        return False
    except Exception:
        return False


def autostart_enabled():
    out, err, rc = run_ps(
        "if (Get-ScheduledTask -TaskName '%s' -ErrorAction SilentlyContinue) { 'YES' } else { 'NO' }"
        % TASK_NAME)
    return "YES" in out


def set_autostart(enable):
    """用任务计划程序创建登录任务（最高权限），避免每次开机弹 UAC。"""
    if getattr(sys, "frozen", False):
        exe, arg = sys.executable, "--tray"
    else:
        exe = sys.executable
        arg = '"%s" --tray' % os.path.abspath(__file__)
    exe = exe.replace("'", "''")
    arg = arg.replace("'", "''")
    if enable:
        script = (
            "$ErrorActionPreference='Stop'; "
            "$a = New-ScheduledTaskAction -Execute '%s' -Argument '%s'; "
            "$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; "
            # 延迟 10 秒：开机瞬间桌面、任务栏、DPI 都还没就绪，
            # 那时候读工作区会拿到 1024x768 的默认值，窗口就摆歪了。
            "$t.Delay = 'PT10S'; "
            "$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest; "
            "Register-ScheduledTask -TaskName '%s' -Action $a -Trigger $t -Principal $p -Force | Out-Null"
        ) % (exe, arg, TASK_NAME)
    else:
        script = "Unregister-ScheduledTask -TaskName '%s' -Confirm:$false" % TASK_NAME
    out, err, rc = run_ps(script, timeout=25)
    log("autostart enable=%s rc=%s err=%s" % (enable, rc, err[:300]))
    return rc == 0


ICON_MODES = {
    "game":     ((106, 166, 255), "eth"),   # 有线优先 → 网口图标
    "download": ((52, 211, 180), "wlan"),   # 无线优先 → WiFi 图标
}
ICON_TITLES = {
    "game": "网络优先级 · 有线优先",
    "download": "网络优先级 · 无线优先",
    "solo_eth": "网络优先级 · 仅有线",
    "solo_wlan": "网络优先级 · 仅无线",
    "none": "网络优先级 · 未检测到网卡",
}
# 单网卡状态复用已有图形
ICON_ALIAS = {"solo_eth": "game", "solo_wlan": "download"}
_ICON_CACHE = {}


def icon_key(mode):
    """把任意模式名映射到可用的图标 key（只有网口 / WiFi 两种，没有“均衡”）。"""
    key = ICON_ALIAS.get(mode, mode)
    return key if key in ICON_MODES else "game"


def taskbar_is_light():
    """任务栏当前是否浅色主题。托盘图标要按它换深/浅线条，不然会看不见。"""
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize") as k:
            return int(winreg.QueryValueEx(k, "SystemUsesLightTheme")[0]) == 1
    except Exception:
        return False


def tray_tint(key, light):
    """浅色任务栏压暗、深色任务栏提亮，保证两种情况都看得清。"""
    base = ICON_MODES[key][0]
    f = 0.5 if light else 1.0
    return tuple(max(0, min(255, int(c * f))) for c in base) + (255,)


def make_icon_image(mode="game"):
    """托盘图标：透明底 + 纯几何图形（4 倍超采样，等价矢量，任意 DPI 都清晰）。

    只有两种：有线=网口、无线=WiFi，直接对应当前真实出口；不画底色块，
    让图形浮在任务栏上。浅色任务栏会自动换成压暗的线条色。

    绘制时图形本身留了较大空白（面板里需要），直接交给托盘会显得比邻居小一圈，
    所以这里裁掉透明边、按短边等比放大到接近满格再居中。
    """
    key = icon_key(mode)
    light = taskbar_is_light()
    ck = (key, light)
    if ck in _ICON_CACHE:
        return _ICON_CACHE[ck]

    from PIL import Image, ImageDraw
    S = 128 * 6          # 768 画布（超采样）→ 缩到 128；pystray 再从 128 缩出 16/24/32 各档
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    _paint_glyph(ImageDraw.Draw(img), S, ICON_MODES[key][1], tray_tint(key, light))

    # 裁到实际图形，再等比放大到占满 FILL（留一点边，避免碰壁发毛）
    FILL = 0.96
    bb = img.getchannel("A").getbbox()
    if bb:
        glyph = img.crop(bb)
        k = (128 * FILL) / max(glyph.width, glyph.height)
        glyph = glyph.resize((max(1, int(round(glyph.width * k))),
                              max(1, int(round(glyph.height * k)))), Image.LANCZOS)
        canvas = Image.new("RGBA", (128, 128), (0, 0, 0, 0))
        canvas.paste(glyph, ((128 - glyph.width) // 2,
                             (128 - glyph.height) // 2), glyph)
        img = canvas
    else:
        img = img.resize((128, 128), Image.LANCZOS)

    _ICON_CACHE[ck] = img
    return img


# 托盘切换动画：12 帧旋转加载环（PIL Image，128×128，透明底）
_SPIN_ICON_CACHE = {}


def make_spin_icon(frame, total=12, light=None):
    """切换期间托盘用的旋转加载环，返回 128×128 PIL Image。

    只在切换的那几秒逐帧换图标，转完就换回网口/WiFi；颜色跟主题走
    （浅色任务栏压暗），这样转圈在两种主题下都看得清。
    """
    if light is None:
        light = taskbar_is_light()
    from PIL import Image, ImageDraw
    key = (light,)
    frames = _SPIN_ICON_CACHE.get(key)
    if frames is None:
        # 颜色取中性蓝灰，跟网口/WiFi 都不冲突；浅色主题压暗
        base = (128, 140, 160)
        col = tuple(max(0, min(255, int(c * (0.55 if light else 1.0)))) for c in base)
        S = 128
        pad = 20
        box = [pad, pad, S - 1 - pad, S - 1 - pad]
        width = 13
        segs = 12
        step = 330.0 / segs
        frames = []
        for i in range(total):
            img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
            d = ImageDraw.Draw(img)
            start = 360.0 * i / total
            for k in range(segs):
                alpha = int(25 + 230 * (k + 1) / segs)
                a0 = start + k * step
                d.arc(box, start=a0, end=a0 + step + 1, fill=col + (alpha,), width=width)
            frames.append(img)
        _SPIN_ICON_CACHE[key] = frames
    return frames[frame % total]


def run_ps(script, timeout=25):
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-Command", script],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, encoding="mbcs", errors="replace",
            creationflags=CREATE_NO_WINDOW, timeout=timeout,
        )
        return p.stdout.strip(), p.stderr.strip(), p.returncode
    except Exception as exc:
        return "", str(exc), -1


def run_cmd(args, timeout=10, encoding="utf-8"):
    """跑外部命令。encoding=None 时自动判别编码（netsh 有时吐 UTF-8 有时吐 GBK）。"""
    try:
        p = subprocess.run(
            args, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW, timeout=timeout,
        )

        def dec(b):
            if not b:
                return ""
            if encoding:
                return b.decode(encoding, "replace")
            for enc in ("utf-8", "gbk", "mbcs"):
                try:
                    return b.decode(enc)
                except Exception:
                    continue
            return b.decode("mbcs", "replace")

        return dec(p.stdout).strip(), dec(p.stderr).strip(), p.returncode
    except Exception as exc:
        return "", str(exc), -1


def get_iface_state():
    # 先用 netsh（毫秒级）；读不全再退回 PowerShell（慢，个别机器上会超时）
    try:
        s = get_iface_state_netsh()
    except Exception:
        log("netsh state failed: " + traceback.format_exc())
        s = None
    if s:
        return s
    out, err, rc = run_ps(PS_QUERY)
    if rc != 0 or not out:
        raise RuntimeError(err or "无法读取网卡状态")
    data = json.loads(out.splitlines()[-1])
    return data


def get_wlan_info():
    """解析 netsh wlan show interfaces 的中文/英文输出。"""
    out, _, _ = run_cmd(["netsh", "wlan", "show", "interfaces"])
    kv = {}
    for line in out.splitlines():
        if ":" not in line and "：" not in line:
            continue
        line = line.replace("：", ":")
        k, v = line.split(":", 1)
        k, v = k.strip(), v.strip()
        if k and v:
            kv[k] = v

    def pick(names, exclude=()):
        for n in names:
            if n in kv:
                return kv[n]
        for k, v in kv.items():
            kl = k.lower()
            if any(n.lower() in kl for n in names) and not any(x.lower() in kl for x in exclude):
                return v
        return ""

    return {
        "ssid": pick(["SSID"], exclude=["BSSID"]),
        "bssid": pick(["BSSID"]),
        "signal": pick(["信号", "Signal"]),
        "rx": pick(["接收速率", "Receive rate"]),
        "channel": pick(["通道", "Channel"]),
        "state": pick(["状态", "State"]),
    }


def parse_default_routes():
    """解析 `route print -4` 的默认路由，返回 [{gw, ip, metric}]。

    route print 的“跃点数”列已经是 **路由跃点 + 接口跃点** 的有效值，
    比 Get-NetRoute 更直观，而且 route.exe 比 PowerShell 快一个数量级
    （毫秒级，不会像 PowerShell 那样偶尔几秒才起来）。
    """
    out, err, rc = run_cmd(["route", "print", "-4"], timeout=15, encoding=None)
    if rc != 0:
        return []
    rows, active = [], False
    for line in out.splitlines():
        s = line.strip()
        if not s:
            continue
        if "活动路由" in s or "Active Routes" in s:
            active = True
            continue
        if not active:
            continue
        parts = s.split()
        if len(parts) < 5:
            continue
        if parts[0] != "0.0.0.0" or parts[1] != "0.0.0.0":
            continue
        gw, lip, met = parts[2], parts[3], parts[4]
        if gw.count(".") != 3 or lip.count(".") != 3:
            continue          # “在链路上”之类，跳过
        try:
            rows.append({"gw": gw, "ip": lip, "metric": int(met)})
        except ValueError:
            continue
    return rows


def best_if_index(dest="223.5.5.5"):
    """问系统：去公网实际会用哪块网卡（iphlpapi.GetBestInterface）。

    跃点数打平时，谁先出线由系统自己按接口顺序决定，代码里猜不出来；
    这种情况直接问系统，比显示一个“均衡/自定义”准得多。失败返回 0。
    """
    try:
        a, b, c, d = [int(x) for x in dest.split(".")]
        addr = ctypes.c_ulong(a | (b << 8) | (c << 16) | (d << 24))
        out = ctypes.c_ulong(0)
        rc = ctypes.windll.iphlpapi.GetBestInterface(addr, ctypes.byref(out))
        return int(out.value) if rc == 0 else 0
    except Exception:
        return 0


def apply_metrics(ei, wi, em, wm, eth_ip="", wlan_ip=""):
    """写入跃点：接口跃点用 netsh，默认路由跃点用 route change。

    返回 (ok, detail)。任何一步失败都收集原因，交给界面显示真话，
    不再用“请确认以管理员启动”这种一刀切的兜底文案。
    """
    errs = []

    def step(label, argv):
        out, err, rc = run_cmd(argv, timeout=20, encoding=None)
        if rc != 0:
            msg = (err or out or ("退出码 %d" % rc)).strip().replace("\r", " ").replace("\n", " ")
            errs.append("%s→%s" % (label, msg[:70]))
            return False
        return True

    for label, idx, met in (("有线接口跃点", ei, em), ("无线接口跃点", wi, wm)):
        step(label, ["netsh", "interface", "ipv4", "set", "interface",
                     str(idx), "metric=%d" % met])
        # IPv6 那步只影响 ::/0 的选路，绝大多数家庭网络没有 IPv6 默认路由，
        # 失败（“找不到元素”之类）不该拖累整体判定——IPv4 写成功就算成功。
        out, err, rc = run_cmd(["netsh", "interface", "ipv6", "set", "interface",
                                str(idx), "metric=%d" % met], timeout=20, encoding=None)
        if rc != 0:
            log("ipv6 metric skip if=%d rc=%s %s" % (idx, rc, (err or out).strip()[:60]))

    # 路由跃点：route change 需要网关 + 网卡索引，索引从状态里的 IP 反查
    ip2idx = {}
    if eth_ip:
        ip2idx[eth_ip] = (ei, em)
    if wlan_ip:
        ip2idx[wlan_ip] = (wi, wm)
    for r in parse_default_routes():
        hit = ip2idx.get(r["ip"])
        if not hit:
            continue
        idx, met = hit
        label = "路由跃点 %s" % r["ip"]
        ok = step(label, ["route", "change", "0.0.0.0", "mask", "0.0.0.0",
                          r["gw"], "metric", str(met), "if", str(idx)])
        if not ok:
            # route.exe 偶尔不肯改 DHCP 建的路由，netsh 再试一次（只写活动存储）
            step(label + "(netsh)", ["netsh", "interface", "ipv4", "set", "route",
                                     "0.0.0.0/0", "interface=%d" % idx,
                                     "nexthop=%s" % r["gw"],
                                     "metric=%d" % met, "store=active"])
    return (not errs), "；".join(errs)


# ---------- 用 netsh 读状态（比 PowerShell 快且不超时） ----------
_CONNECTED = ("connected", "已连接")


def _ipv4_ifaces():
    """{idx: {metric, state, name}} —— netsh 的接口表。"""
    out, _, rc = run_cmd(["netsh", "interface", "ipv4", "show", "interfaces"],
                         timeout=15, encoding=None)
    res = {}
    if rc != 0:
        return res
    rx = re.compile(r"^\s*(\d+)\s+(\d+)\s+(\d+)\s+(\S+)\s+(.+?)\s*$")
    for line in out.splitlines():
        m = rx.match(line)
        if not m:
            continue
        idx, met, _mtu, state, name = m.groups()
        res[int(idx)] = {"metric": int(met), "state": state, "name": name}
    return res


def _ipv4_addresses():
    """{接口名: IPv4} —— 解析 netsh 的地址列表（中英文都认）。"""
    out, _, rc = run_cmd(["netsh", "interface", "ipv4", "show", "addresses"],
                         timeout=15, encoding=None)
    res, cur = {}, ""
    if rc != 0:
        return res
    for line in out.splitlines():
        s = line.replace("：", ":").strip()
        m = re.match(r'^(?:接口|Interface)\s+"(.+?)"', s)
        if m:
            cur = m.group(1)
            continue
        if not cur or ":" not in s:
            continue
        k, v = s.split(":", 1)
        if k.strip() in ("IP 地址", "IP Address") or k.strip().startswith("IP 地址"):
            ip = v.strip()
            if ip.count(".") == 3:
                res[cur] = ip
    return res


def _wlan_iface_name():
    out, _, rc = run_cmd(["netsh", "wlan", "show", "interfaces"],
                         timeout=15, encoding=None)
    if rc != 0:
        return ""
    for line in out.splitlines():
        s = line.replace("：", ":").strip()
        if ":" not in s:
            continue
        k, v = s.split(":", 1)
        if k.strip() in ("名称", "Name"):
            return v.strip()
    return ""


def _looks_virtual(name):
    low = (name or "").lower()
    return any(x in low for x in ("wi-fi direct", "virtual", "tap", "tunnel",
                                  "loopback", "vpn", "uu", "虚拟"))


class _MIB_IFROW(ctypes.Structure):
    _fields_ = [
        ("wszName", ctypes.c_wchar * 256),
        ("dwIndex", ctypes.c_uint32),
        ("dwType", ctypes.c_uint32),
        ("dwMtu", ctypes.c_uint32),
        ("dwSpeed", ctypes.c_uint32),
        ("dwPhysAddrLen", ctypes.c_uint32),
        ("bPhysAddr", ctypes.c_ubyte * 8),
        ("dwAdminStatus", ctypes.c_uint32),
        ("dwOperStatus", ctypes.c_uint32),
        ("dwLastChange", ctypes.c_uint32),
        ("dwInOctets", ctypes.c_uint32),
        ("dwInUcastPkts", ctypes.c_uint32),
        ("dwInNUcastPkts", ctypes.c_uint32),
        ("dwInDiscards", ctypes.c_uint32),
        ("dwInErrors", ctypes.c_uint32),
        ("dwInUnknownProtos", ctypes.c_uint32),
        ("dwOutOctets", ctypes.c_uint32),
        ("dwOutUcastPkts", ctypes.c_uint32),
        ("dwOutNUcastPkts", ctypes.c_uint32),
        ("dwOutDiscards", ctypes.c_uint32),
        ("dwOutErrors", ctypes.c_uint32),
        ("dwOutQLen", ctypes.c_uint32),
        ("dwDescrLen", ctypes.c_uint32),
        ("bDescr", ctypes.c_ubyte * 256),
    ]


def _fmt_speed(bps):
    if bps <= 0:
        return ""
    if bps >= 1000000000:
        s = ("%.1f" % (bps / 1e9)).rstrip("0").rstrip(".")
        return s + " Gbps"
    if bps >= 1000000:
        return "%d Mbps" % round(bps / 1e6)
    return "%d Kbps" % round(bps / 1e3)


def iface_link_speed(idx):
    """用 iphlpapi.GetIfEntry 读协商速率（毫秒级，不启 PowerShell）。"""
    try:
        row = _MIB_IFROW()
        row.dwIndex = int(idx)
        rc = ctypes.windll.iphlpapi.GetIfEntry(ctypes.byref(row))
        if rc != 0:
            return ""
        return _fmt_speed(int(row.dwSpeed))
    except Exception:
        return ""


def get_iface_state_netsh():
    """不用 PowerShell 读状态；读不全就返回 None，让调用方回退老路径。"""
    ifs = _ipv4_ifaces()
    if not ifs:
        return None
    up = {i: v for i, v in ifs.items() if v["state"].lower() in _CONNECTED}
    if not up:
        return None
    ips = _ipv4_addresses()
    routes = parse_default_routes()
    route_of = {r["ip"]: r["metric"] for r in routes}

    wname = _wlan_iface_name()
    wlan_idx = 0
    if wname:
        for i, v in up.items():
            if v["name"] == wname:
                wlan_idx = i
                break
    eth_idx = 0
    for i, v in sorted(up.items()):
        if i == wlan_idx or _looks_virtual(v["name"]):
            continue
        if ips.get(v["name"]) in route_of or not wlan_idx:
            eth_idx = i
            break
    if not eth_idx and not wlan_idx:
        return None

    def pack(idx, alias_key):
        if not idx:
            return {alias_key + "Idx": 0, alias_key + "Metric": -1,
                    alias_key + "IP": "", alias_key + "Alias": "",
                    alias_key + "Count": 0, alias_key + "Cost": -1}
        v = up[idx]
        ip = ips.get(v["name"], "")
        cost = route_of.get(ip)
        if cost is None:
            cost = v["metric"]
        return {alias_key + "Idx": idx, alias_key + "Metric": v["metric"],
                alias_key + "IP": ip, alias_key + "Alias": v["name"],
                alias_key + "Count": 1, alias_key + "Cost": cost}

    st = {}
    st.update(pack(eth_idx, "eth"))
    st["ethSpeed"] = iface_link_speed(eth_idx) if eth_idx else ""
    st.update(pack(wlan_idx, "wlan"))
    if not st["ethIdx"] or not st["wlanIdx"]:
        return None
    return st


# ==================== 视觉：Win11 亚克力 + 圆角 ====================
UI = {
    "bg_top": (39, 39, 47),
    "bg_bottom": (26, 26, 31),
    "text": "#F3F3F7",
    "sub": "#9C9CA8",
    "hair": "#3D3D49",
    "pill_text": "#E7E7EE",
    "disabled_text": "#5F5F6B",
}
MODE_COLOR = {
    "game": "#6AA6FF",
    "download": "#34D3B4",
    "solo_eth": "#8C93A6",
    "solo_wlan": "#8C93A6",
    "none": "#FF6B6B",
}
RADIUS = 14
TITLE_H = 48
COLLAPSED_H = 48

# ---------- 三种面板样式 ----------
STYLES = ("island", "card", "strip")
STYLE_NAMES = {
    "island": "顶部灵动岛",
    "card": "小卡片",
    "strip": "输入法状态条",
}
# 逻辑尺寸（96dpi，宽 x 高）
STYLE_SIZE = {
    "island": (240, 40),        # 收拢态：一条胶囊
    "island_open": (252, 172),  # 展开态：详情
    "card": (300, 116),
    "strip": (216, 36),
}
STYLE_RADIUS = {
    "island": 20,
    "island_open": 16,
    "card": 14,
    "strip": 9,
}

FONT_UI = "Microsoft YaHei UI"
FONT_MONO = "Cascadia Mono"
FONT_ICON = "Segoe Fluent Icons"
GLYPH_FOLD = "\ue921"
GLYPH_CLOSE = "\ue8bb"


def _hhmm_rgba(color, alpha):
    if isinstance(color, str):
        c = color.lstrip("#")
        color = tuple(int(c[i:i + 2], 16) for i in (0, 2, 4))
    return (color[0], color[1], color[2], alpha)


def _rounded_img(w, h, radius, grad=None, fill=None, outline=None, ow=1, ss=4):
    """超采样画圆角矩形再缩回去，得到抗锯齿边缘。"""
    from PIL import Image, ImageDraw
    W, H = max(1, w * ss), max(1, h * ss)
    img = Image.new("RGBA", (W, H), (0, 0, 0, 0))
    mask = Image.new("L", (W, H), 0)
    ImageDraw.Draw(mask).rounded_rectangle([0, 0, W - 1, H - 1],
                                           radius=radius * ss, fill=255)
    if grad:
        g = Image.new("RGBA", (W, H))
        gd = ImageDraw.Draw(g)
        (r0, g0, b0), (r1, g1, b1) = grad[0][:3], grad[1][:3]
        for y in range(H):
            t = y / max(1, H - 1)
            gd.line([(0, y), (W, y)],
                    fill=(int(r0 + (r1 - r0) * t), int(g0 + (g1 - g0) * t),
                          int(b0 + (b1 - b0) * t), 255))
        img.paste(g, (0, 0), mask)
    elif fill:
        img.paste(Image.new("RGBA", (W, H), fill), (0, 0), mask)
    if outline:
        d = ImageDraw.Draw(img)
        pad = max(1, ow * ss) // 2
        d.rounded_rectangle([pad, pad, W - 1 - pad, H - 1 - pad],
                            radius=radius * ss, outline=outline,
                            width=max(1, ow * ss))
    return img.resize((w, h), Image.LANCZOS)


_PHOTO_CACHE = {}


def _photo(key, builder):
    """按 key 缓存 PhotoImage（Tk 里图必须保持引用）。"""
    if key not in _PHOTO_CACHE:
        from PIL import ImageTk
        _PHOTO_CACHE[key] = ImageTk.PhotoImage(builder())
    return _PHOTO_CACHE[key]


_SPIN_CACHE = {}
_DOT_CACHE = {}
_GLYPH_CACHE = {}


def glyph_photo(kind, color, size):
    """透明底的线面图标：eth=网口、wlan=WiFi（只有这两种）。

    Tk 面板里没有矢量渲染，所以用 PIL 在 4 倍尺寸上按几何画，再 LANCZOS 缩回去。
    效果等价于矢量：任意 DPI 下都重新按像素尺寸生成，不会糊；比外挂 PNG 少一层缩放。
    """
    key = (kind, _rgb(color), size)
    if key in _GLYPH_CACHE:
        return _GLYPH_CACHE[key]
    from PIL import Image, ImageDraw, ImageTk
    S = max(12, size) * 4
    img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
    _paint_glyph(ImageDraw.Draw(img), S, kind, _rgb(color) + (255,))
    photo = ImageTk.PhotoImage(img.resize((max(10, size), max(10, size)), Image.LANCZOS))
    _GLYPH_CACHE[key] = photo
    return photo


def _paint_glyph(d, S, kind, col):
    """在 S×S 画布上按比例画图标；面板和托盘共用同一套几何。

    只有两种图形：eth=网口、wlan=WiFi。传进来别的值一律按网口画，
    不再有“双向箭头 / 均衡”这一档。
    """
    lw = max(2, int(round(S * 0.10)))
    kind = "wlan" if kind == "wlan" else "eth"

    if kind == "wlan":
        cx, cy = S * 0.5, S * 0.80
        for r in (0.40, 0.255, 0.11):
            rr = S * r
            d.arc([cx - rr, cy - rr, cx + rr, cy + rr],
                  start=225, end=315, fill=col, width=lw)
        rad = max(1.5, S * 0.055)
        d.ellipse([cx - rad, cy - rad, cx + rad, cy + rad], fill=col)

    else:
        # 网口正视图：上面卡扣、下面金手指槽（槽挖空，等于背景透明）
        d.rectangle([S * 0.38, S * 0.16, S * 0.62, S * 0.34], fill=col)
        d.rounded_rectangle([S * 0.17, S * 0.30, S * 0.83, S * 0.86],
                            radius=S * 0.10, fill=col)
        slot = max(1, int(round(S * 0.05)))
        for fx in (0.26, 0.45, 0.64):
            x0 = int(round(S * fx))
            d.rectangle([x0, int(S * 0.54), x0 + slot, int(S * 0.78)],
                        fill=(0, 0, 0, 0))


def glyph_kind(mode):
    """当前出口对应的图标：有线优先→网口，其余（无线/仅无线/未知）→WiFi。"""
    if mode in ("game", "solo_eth"):
        return "eth"
    if mode in ("download", "solo_wlan"):
        return "wlan"
    return "eth"



def _rgb(color):
    """'#RRGGBB' / (r,g,b) / (r,g,b,a) -> (r,g,b)。"""
    if isinstance(color, str):
        s = color.lstrip("#")
        if len(s) == 3:
            s = "".join(ch * 2 for ch in s)
        return tuple(int(s[i:i + 2], 16) for i in (0, 2, 4))
    return tuple(color[:3])


def spinner_frames(color, size, steps=12, ss=4):
    """预生成一圈旋转的加载环（PIL 超采样，比 Tk 的 create_arc 边缘干净）。

    返回 steps 张 PhotoImage，从 0° 开始每帧转 360/steps。整圈分三段不同
    透明度画，看起来像带尾巴的彗星，比均质圆环更像“在转”。
    """
    key = (_rgb(color), size, steps)
    if key in _SPIN_CACHE:
        return _SPIN_CACHE[key]
    from PIL import Image, ImageDraw, ImageTk
    S = max(8, size) * ss
    pad = max(1, ss)
    box = [pad, pad, S - 1 - pad, S - 1 - pad]
    width = max(2, int(round(S * 0.12)))
    rgba = _rgb(color)
    frames = []
    segs = 12
    # 只铺 330°，尾部留 30° 缺口：有缺口才看得出“在转”，而不是一圈静止的环
    step = 330.0 / segs
    for i in range(steps):
        img = Image.new("RGBA", (S, S), (0, 0, 0, 0))
        d = ImageDraw.Draw(img)
        start = 360.0 * i / steps
        # 12 段透明度递增（尾 -> 头），叠出一圈有方向感的彗星轨迹
        for k in range(segs):
            alpha = int(25 + 230 * (k + 1) / segs)
            a0 = start + k * step
            d.arc(box, start=a0, end=a0 + step + 1, fill=rgba + (alpha,), width=width)
        frames.append(ImageTk.PhotoImage(
            img.resize((max(8, size), max(8, size)), Image.LANCZOS)))
    _SPIN_CACHE[key] = frames
    return frames


class _AccentPolicy(ctypes.Structure):
    _fields_ = [("AccentState", ctypes.c_int), ("AccentFlags", ctypes.c_int),
                ("GradientColor", ctypes.c_uint), ("AnimationId", ctypes.c_int)]


def _hwnd_of(root):
    u = ctypes.windll.user32
    h = root.winfo_id()
    p = u.GetParent(h)
    if p and p != u.GetDesktopWindow():
        return p
    return h


def round_window(root, w, h, radius=RADIUS):
    """用窗口区域裁出圆角；比 DWM 圆角更可靠（无边框窗口）。"""
    try:
        handle = _hwnd_of(root)
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(0, 0, w + 1, h + 1,
                                                     radius * 2, radius * 2)
        ctypes.windll.user32.SetWindowRgn(handle, rgn, True)
    except Exception:
        log("round_window failed: " + traceback.format_exc())


def clip_region(root, x1, y1, x2, y2, radius):
    """把窗口裁成任意一块圆角区域（坐标相对窗口左上角）。

    顶部吸边隐藏时用：窗口其实还占着整块大小，只留底部一小片可见，
    屏幕上看到的就是一个居中的小浮块，其余部分完全不接收点击。
    """
    try:
        handle = _hwnd_of(root)
        rgn = ctypes.windll.gdi32.CreateRoundRectRgn(
            int(x1), int(y1), int(x2) + 1, int(y2) + 1,
            max(2, radius * 2), max(2, radius * 2))
        ctypes.windll.user32.SetWindowRgn(handle, rgn, True)
    except Exception:
        log("clip_region failed: " + traceback.format_exc())


class App:
    def __init__(self, root, start_visible=True, scale=None, style=None):
        self.root = root
        self.state = {}
        self.wlan = {}
        self.current = ""
        self._healed = False        # 启动后是否已做过一次“按上次模式自愈”
        self.window_visible = start_visible
        self.tray = None
        self._hide_hint_shown = False
        self._icon_mode = None
        self._q = queue.Queue()
        self._dx = self._dy = 0
        self._flash_timer = None
        self.docked = None          # 'left' / 'right' / None
        self.hidden = False
        self._dragging = False
        self._animating = False
        self._hold_until = 0
        self._busy = None           # 正在切换的目标模式，切换期间锁按钮 + 转圈
        self._busy_job = None       # 加载环动画的 after id
        self._spin_id = None
        self._spin_i = 0
        self._refreshing = False    # 后台读状态中，避免重复起线程
        self._icon_retry = 0        # 托盘未就绪时的图标同步重试计数

        # 所有布局常量按逻辑像素（96dpi）书写，这里统一乘缩放系数
        self.scale = float(scale or dpi_scale(root))
        self.PEEK = self._sp(18)
        # 顶部收纳后露在屏幕上沿的小浮块：高度 = 探出屏幕的量，宽度 = 浮块宽度
        self.TOP_PEEK = self._sp(12)
        self.TOP_HANDLE_W = self._sp(96)
        self.EDGE = self._sp(90)
        self.HOT = self._sp(26)

        # 面板样式：island=顶部灵动岛 / card=小卡片 / strip=输入法状态条
        cfg = load_config()
        self.style = style if style in STYLES else (
            cfg.get("style") if cfg.get("style") in STYLES else "card")
        if style in STYLES:
            cfg["style"] = style
            save_config(cfg)
        self.expanded = False           # 仅 island 用
        self._press_xy = None
        self._press_item = None
        self._saved_pos = tuple(cfg.get("pos") or ()) or None
        self._saved_dock = cfg.get("dock") if cfg.get("dock") in (
            "left", "right", "top") else None

        root.overrideredirect(True)
        root.attributes("-topmost", True)
        # 必须完全不透明：整窗 alpha < 1 会让背后的窗口直接透出来，
        # 形成一块带硬边的亮斑（毛玻璃底图本身已经画好了，不需要再透）
        root.attributes("-alpha", 1.0)
        root.resizable(False, False)
        root.configure(bg="#1E1E23")

        self.W, self.H = self._size_px()
        gx, gy = self._initial_pos()
        root.geometry("%dx%d+%d+%d" % (self.W, self.H, gx, gy))

        # 先抓一张干净的全屏底图（此时窗口还没绘制），后续裁切+模糊当作毛玻璃
        self._screen_shot = None
        self._shot_origin = (0, 0)
        self._bg_version = 0
        self.capture_backdrop()

        self.canvas = tk.Canvas(root, width=self.W, height=self.H, bg="#1E1E23",
                                highlightthickness=0, bd=0)
        self.canvas.pack(fill="both", expand=True)

        self._imgs = []
        self._hit = []
        self.buttons = []
        self._hover = None
        self._pressed = None
        self._usable = False        # 状态读回来之前按钮保持置灰，避免误点
        self._msg = "正在读取网卡状态…"
        self._msg_warn = False
        self._flash_short = ""
        self.collapsed = False
        self._edge_safe = False
        self._tucked = False        # 顶部吸边后是否已收成小浮块
        self._reveal_armed = True   # 鼠标离开热区后才允许自动滑出（避免收起即弹回）

        self.canvas.bind("<Motion>", self._on_motion)
        self.canvas.bind("<Button-1>", self._on_press)
        self.canvas.bind("<Button-3>", self._on_press)
        self.canvas.bind("<B1-Motion>", self.do_move)
        self.canvas.bind("<ButtonRelease-1>", self._on_release)

        # 先画一帧“读取中”，真正的网卡状态由后台线程取回来再刷新
        self._render()
        self.refresh()
        root.after(POLL_MS, self.auto_refresh)
        root.after(150, self.edge_watch)
        root.after(50, self._drain_queue)
        if not start_visible:
            root.withdraw()
        # 上次是贴边隐藏的状态，起来后自己缩回去，不用再拖一次
        if self._saved_dock:
            self.docked = self._saved_dock
            root.after(700, lambda: self.dock(self._saved_dock))
        root.after(80, self._init_native)
        # 桌面/任务栏/DPI 彻底就绪后再核对一次位置（开机自启容易赶早）
        root.after(2500, self._recheck_start_pos)

    def _sp(self, v):
        """逻辑像素 -> 物理像素（按当前 DPI 缩放）。"""
        return max(1, int(round(v * self.scale)))

    # ---------- 尺寸 / 样式 ----------
    def _style_key(self):
        return "island_open" if (self.style == "island" and self.expanded) else self.style

    def _size_px(self):
        w, h = STYLE_SIZE[self._style_key()]
        return self._sp(w), self._sp(h)

    def _radius_px(self):
        return self._sp(STYLE_RADIUS[self._style_key()])

    def work_area(self):
        """任务栏之外的工作区边界（左、上、右、下）。"""
        from ctypes import wintypes
        r = wintypes.RECT()
        try:
            if ctypes.windll.user32.SystemParametersInfoW(
                    0x0030, 0, ctypes.byref(r), 0) and r.right > r.left:
                return r.left, r.top, r.right, r.bottom
        except Exception:
            pass
        return 0, 0, self.root.winfo_screenwidth(), self.root.winfo_screenheight()

    def _center_x(self):
        """工作区里水平居中后的左边距。"""
        wa_l, _wa_t, wa_r, _wa_b = self.work_area()
        return (wa_l + wa_r - self.W) // 2

    def _initial_pos(self):
        wa_l, wa_t, wa_r, wa_b = self.work_area()
        if self._saved_pos:
            x, y = int(self._saved_pos[0]), int(self._saved_pos[1])
            # 上次是吸在顶部的话，横坐标必须重新居中：
            # 存下来的 x 是上一回拖到哪算哪（比如偏右 67px），
            # 直接用会让人以为"开机没居中"。
            if self.style == "island" and self._saved_dock == "top":
                return (self._center_x(), max(wa_t, min(y, wa_b - self.H)))
            return (max(wa_l - 8, min(x, wa_r - self.W)),
                    max(wa_t, min(y, wa_b - self.H)))
        if self.style == "island":
            return self._center_x(), wa_t + self._sp(6)
        return wa_r - self.W - self._sp(24), wa_b - self.H - self._sp(24)

    def _resize_window(self, w, h, x, y):
        self.root.geometry("%dx%d+%d+%d" % (w, h, x, y))
        try:
            self.canvas.configure(width=w, height=h)
        except Exception:
            pass
        self.root.update_idletasks()
        round_window(self.root, w, h, radius=self._radius_px())

    def set_style(self, style):
        """切换面板样式：保存到配置，重新定位并重绘。"""
        if style not in STYLES or style == self.style:
            return
        self.style = style
        self.expanded = False
        self.W, self.H = self._size_px()
        wa_l, wa_t, wa_r, wa_b = self.work_area()
        # 收在顶部/边上时，窗口坐标是"屏幕外"的，换样式要按滑出后的位置算，
        # 否则换完窗口还在屏幕外，界面上什么都看不到
        bx, by = self.root.winfo_x(), self.root.winfo_y()
        if self.hidden and self.docked:
            bx, by = self._shown_pos()
        if style == "island":
            x = (wa_l + wa_r - self.W) // 2
            y = wa_t + self._sp(6)
        else:
            x = min(bx, wa_r - self.W)
            y = min(by, wa_b - self.H)
        x = max(wa_l, x)
        y = max(wa_t, y)
        self.docked = None
        self.hidden = False
        self._tucked = False
        self._reveal_armed = True
        self._bind_normal()
        self._resize_window(self.W, self.H, x, y)
        cfg = load_config()
        cfg["style"] = style
        cfg["pos"] = [x, y]
        cfg["dock"] = None
        save_config(cfg)
        self._invalidate_bg()
        self._render()
        self._refresh_tray_menu()

    def toggle_expand(self):
        """灵动岛：点一下展开详情，再点收起。"""
        if self.style != "island":
            return
        x, y = self.root.winfo_x(), self.root.winfo_y()
        old_w = self.W
        self.expanded = not self.expanded
        self.W, self.H = self._size_px()
        x += (old_w - self.W) // 2
        wa_l, wa_t, wa_r, wa_b = self.work_area()
        x = max(wa_l, min(x, wa_r - self.W))
        y = max(wa_t, min(y, wa_b - self.H))
        self._tucked = False
        self._resize_window(self.W, self.H, x, y)
        self._invalidate_bg()
        self._render()

    def _init_native(self):
        """窗口映射后再裁圆角，否则句柄还不可用。"""
        try:
            self.root.update_idletasks()
            round_window(self.root, self.W, self.root.winfo_height(),
                         radius=self._radius_px())
        except Exception:
            log("init native failed: " + traceback.format_exc())

    def _recheck_start_pos(self):
        """开机自启常常比桌面/任务栏/DPI 就绪更早跑起来，那时
        SPI_GETWORKAREA 还可能返回 1024×768 的默认值，算出来的位置偏左甚至跑到屏外。
        等桌面稳定后复查一次，位置明显不对就重新归位。"""
        if self._dragging or self._animating:
            return
        try:
            wa_l, wa_t, wa_r, wa_b = self.work_area()
            w = self.root.winfo_width()
            h = self.root.winfo_height()
            x, y = self.root.winfo_x(), self.root.winfo_y()
            outside = (x + w <= wa_l or x >= wa_r or y + h <= wa_t or y >= wa_b)
            if self.docked == "top":
                nx, ny = self._hidden_pos() if self.hidden else self._shown_pos()
                if abs(nx - x) <= 2:
                    return
            elif outside:
                if self.style == "island":
                    nx, ny = self._center_x(), max(wa_t, y)
                else:
                    nx, ny = (max(wa_l, min(x, wa_r - w)),
                              max(wa_t, min(y, wa_b - h)))
            else:
                return
            log("startup reposition: (%d,%d) -> (%d,%d) work=%s"
                % (x, y, nx, ny, (wa_l, wa_t, wa_r, wa_b)))
            self.root.geometry("%dx%d+%d+%d" % (w, h, nx, ny))
            try:
                self.root.update_idletasks()
            except Exception:
                pass
            self._invalidate_bg()
            self._render()
            if self.docked == "top" and self.hidden:
                self._clip_to_handle()
        except Exception:
            log("startup reposition failed: " + traceback.format_exc())

    def capture_backdrop(self):
        """抓一张不含本窗口的屏幕底图，供毛玻璃背景裁切。"""
        from PIL import ImageGrab
        shown = False
        try:
            shown = bool(self.root.winfo_viewable())
            if shown:
                self.root.attributes("-alpha", 0.0)
                self.root.update_idletasks()
                self.root.update()
                time.sleep(0.02)
            self._screen_shot = ImageGrab.grab(all_screens=True).convert("RGB")
            self._shot_origin = (ctypes.windll.user32.GetSystemMetrics(76),
                                 ctypes.windll.user32.GetSystemMetrics(77))
            self._invalidate_bg()
            return True
        except Exception:
            log("capture backdrop failed: " + traceback.format_exc())
            return False
        finally:
            if shown:
                try:
                    self.root.attributes("-alpha", 1.0)
                except Exception:
                    pass

    def _drain_queue(self):
        try:
            while True:
                fn = self._q.get_nowait()
                try:
                    fn()
                except Exception:
                    log("queued task failed: " + traceback.format_exc())
        except queue.Empty:
            pass
        finally:
            try:
                self.root.after(50, self._drain_queue)
            except Exception:
                pass

    # ---------- 绘制 ----------
    @staticmethod
    def _mode_texts(mode):
        return {
            "game": ("有线优先", "以太网作为默认出口 · 游戏与办公更稳"),
            "download": ("无线优先", "WLAN 作为默认出口 · 下载跑满带宽"),
            "solo_eth": ("仅有线", "未检测到已连接的无线网卡"),
            "solo_wlan": ("仅无线", "未检测到已连接的有线网卡"),
            "none": ("无可用网卡", "请检查网线与无线连接"),
        }.get(mode, ("未知状态", ""))

    def _backdrop(self, w, h, ss=3):
        """裁切全屏底图 -> 缩小模糊 -> 放大，得到毛玻璃底。"""
        from PIL import Image, ImageFilter
        shot = self._screen_shot
        if shot is None:
            return None
        try:
            ox, oy = self._shot_origin
            x, y = self.root.winfo_x(), self.root.winfo_y()
            box = (x - ox, y - oy, x - ox + w, y - oy + h)
            box = (max(0, box[0]), max(0, box[1]),
                   min(shot.width, box[2]), min(shot.height, box[3]))
            if box[2] - box[0] < 8 or box[3] - box[1] < 8:
                return None
            crop = shot.crop(box)
            tw, th = max(2, w // 6), max(2, h // 6)
            small = crop.resize((tw, th), Image.LANCZOS)
            small = small.filter(ImageFilter.GaussianBlur(max(2.0, 6 * self.scale)))
            return small.resize((w * ss, h * ss), Image.BICUBIC)
        except Exception:
            log("backdrop failed: " + traceback.format_exc())
            return None

    def _make_bg(self, w, h, ss=2):
        """圆角亚克力底板：模糊底图 + 深色蒙版 + 顶部微光 + 1px 描边。"""
        from PIL import Image, ImageDraw
        W, H = w * ss, h * ss
        base = self._backdrop(w, h, ss)
        if base is None:
            base = Image.new("RGBA", (W, H), (26, 26, 31, 255))
        else:
            base = Image.alpha_composite(base.convert("RGBA"),
                                         Image.new("RGBA", (W, H), (20, 20, 26, 208)))
        # 顶部微弱高光（用 1px 宽竖条再拉伸，比逐行画线快得多）
        strip = Image.new("RGBA", (1, H))
        px = strip.load()
        for yy in range(H):
            a = int(30 * max(0.0, 1 - yy / max(1, H * 0.45)))
            px[0, yy] = (255, 255, 255, a)
        base = Image.alpha_composite(base, strip.resize((W, H), Image.BILINEAR))

        mask = Image.new("L", (W, H), 0)
        r_px = self._sp(RADIUS) * ss
        ImageDraw.Draw(mask).rounded_rectangle([0, 0, W - 1, H - 1],
                                               radius=r_px, fill=255)
        out = Image.new("RGBA", (W, H), (0, 0, 0, 0))
        out.paste(base, (0, 0), mask)
        draw = ImageDraw.Draw(out)
        draw.rounded_rectangle([ss // 2, ss // 2, W - 1 - ss // 2, H - 1 - ss // 2],
                               radius=r_px, outline=(255, 255, 255, 40),
                               width=max(1, ss))
        return out.resize((w, h), Image.LANCZOS)

    def _pill_img(self, w, h, style, r=None):
        r = self._sp(10) if r is None else r
        if style == "active":
            return _rounded_img(w, h, r, grad=((104, 166, 255), (58, 122, 236)),
                                outline=(255, 255, 255, 70), ow=1)
        if style == "disabled":
            return _rounded_img(w, h, r, fill=(36, 36, 43, 235),
                                outline=(255, 255, 255, 10), ow=1)
        if style == "hover":
            return _rounded_img(w, h, r, fill=(58, 58, 68, 248),
                                outline=(255, 255, 255, 28), ow=1)
        return _rounded_img(w, h, r, fill=(44, 44, 53, 242),
                            outline=(255, 255, 255, 18), ow=1)

    def _make_pill(self, x, y, w, h, label, key, cmd, active=False,
                   fs=13, radius=None):
        r = self._sp(10) if radius is None else self._sp(radius)
        img = _photo(("pill", w, h, "normal", r),
                     lambda: self._pill_img(w, h, "normal", r))
        iid = self.canvas.create_image(x, y, image=img, anchor="nw")
        tid = self.canvas.create_text(x + w // 2, y + h // 2, text=label,
                                      fill=UI["pill_text"],
                                      font=(FONT_UI, -self._sp(fs), "bold"))
        self.buttons.append({"key": key, "kind": "pill", "w": w, "h": h,
                             "r": r, "cmd": cmd, "active": active,
                             "img": iid, "text": tid,
                             "enabled": self._usable and not self._busy})
        self._hit.append((x, y, x + w, y + h, key))

    def _make_ghost(self, x, y, w, h, label, key, cmd):
        bg = _photo(("ghost", w, h),
                    lambda: _rounded_img(w, h, self._sp(8),
                                         fill=(255, 255, 255, 16)))
        bid = self.canvas.create_image(x, y, image=bg, anchor="nw", state="hidden")
        tid = self.canvas.create_text(x + w // 2, y + h // 2, text=label,
                                      fill="#B4B4C0",
                                      font=(FONT_UI, -self._sp(12)))
        self.buttons.append({"key": key, "kind": "ghost", "w": w, "h": h,
                             "cmd": cmd, "active": False, "bgid": bid, "text": tid})
        self._hit.append((x, y, x + w, y + h, key))

    def _render(self):
        if self._tucked:
            self._draw_top_handle()
            return
        c = self.canvas
        c.delete("all")
        self._imgs = []
        self._hit = []
        self.buttons = []
        self._spin_id = None
        W, H = self.W, self.H
        bg = _photo(("bg", W, H, self._style_key(), self._bg_version),
                    lambda: self._make_bg(W, H))
        self._imgs.append(bg)
        c.create_image(0, 0, image=bg, anchor="nw")

        getattr(self, "_draw_" + self._style_key())()
        self._paint_buttons()

    # ---------- 顶部收纳后的浮块 ----------
    def _handle_img(self, w, h, r):
        """露出屏幕的那一小块：深色胶囊 + 一枚模式色指示灯。

        比窗口底色略亮一档，深色壁纸上也能看出"这里收着一个东西"；
        中间的小圆点顺带告诉你当前是游戏模式还是下载模式。
        """
        from PIL import Image, ImageDraw
        ss = 4
        big = Image.new("RGBA", (w * ss, h * ss), (0, 0, 0, 0))
        d = ImageDraw.Draw(big)
        d.rounded_rectangle([0, 0, w * ss - 1, h * ss - 1],
                            radius=r * ss, fill=(56, 56, 68, 255))
        # 内描边：让胶囊边缘和被裁出来的硬边分开一点，看着更像实体
        inset = ss
        d.rounded_rectangle([inset, inset, w * ss - 1 - inset, h * ss - 1 - inset],
                            radius=max(1, (r - 1)) * ss,
                            outline=(84, 84, 100, 255), width=ss)
        shown = self._shown()
        # 状态还没读回来时用中性灰，别一上来就红灯报警
        col = _rgb(MODE_COLOR.get(shown, "#8C93A6") if self.state else "#8C93A6")
        dot = max(3, int(h * 0.36)) * ss
        cx, cy = w * ss // 2, h * ss // 2
        d.ellipse([cx - dot // 2, cy - dot // 2,
                   cx + dot // 2, cy + dot // 2], fill=col + (255,))
        return big.resize((w, h), Image.LANCZOS)

    def _handle_size(self):
        """浮块的宽、高、左边距、圆角。高度就等于探出屏幕的那十几逻辑像素。"""
        w = self.W
        bw = min(self.TOP_HANDLE_W, w - self._sp(8))
        bh = self.TOP_PEEK
        r = max(2, bh // 2)
        return bw, bh, (w - bw) // 2, r

    def _draw_top_handle(self):
        """收进顶部时只画一个居中的小浮块，画布其余部分在屏幕外／被裁掉。"""
        c = self.canvas
        c.delete("all")
        self._imgs = []
        self._hit = []
        self.buttons = []
        self._spin_id = None
        w, h = self.W, self.H
        bw, bh, bx, r = self._handle_size()
        c.create_rectangle(0, 0, w, h, fill="#383844", outline="")
        img = _photo(("handle", bw, bh, r, self.scale,
                       self._shown() if self.state else "-"),
                     lambda: self._handle_img(bw, bh, r))
        self._imgs.append(img)
        c.create_image(bx, h - bh, image=img, anchor="nw")
        # 整条都算浮块（区域已裁过，只有浮块能收到点击）
        self._hit.append((0, h - bh, w, h, "handle"))

    def _clip_to_handle(self):
        """把窗口区域裁成浮块那一小块，屏幕上只留这个，其余部分彻底不占位。"""
        w, h = self.W, self.H
        bw, bh, bx, r = self._handle_size()
        clip_region(self.root, bx, h - bh, bx + bw, h, r)

    def _restore_region(self):
        round_window(self.root, self.W, self.H, radius=self._radius_px())

    def _untuck(self):
        """从"收成浮块"恢复成完整窗口外观。"""
        if not self._tucked:
            return
        self._tucked = False
        self._restore_region()
        self._render()

    def _shown(self):
        """当前该显示的模式（切换中显示目标模式）。"""
        return self._busy or self.current or "none"

    def _draw_dot(self, cx, cy, color, d=9, kind="eth", spin=True):
        """模式图标（透明底）：有线优先=网口，无线优先=WiFi；切换中换成加载环。"""
        if spin and self._busy:
            frames = spinner_frames(MODE_COLOR.get(self._busy, color), self._sp(15))
            self._spin_ref = frames
            self._spin_id = self.canvas.create_image(
                cx, cy, image=frames[self._spin_i % len(frames)])
        else:
            self._spin_id = None
            ph = glyph_photo(kind, color, self._sp(d))
            self._imgs.append(ph)
            self.canvas.create_image(cx, cy, image=ph)

    # ---------- 样式一：顶部灵动岛 ----------
    def _draw_island(self):
        sp, c, W, H = self._sp, self.canvas, self.W, self.H
        shown = self._shown()
        color = MODE_COLOR.get(shown, UI["sub"])
        main_txt, _ = self._mode_texts(shown)
        if self._busy:
            main_txt = "切换中"
        elif not self.state:
            main_txt, color = "读取中", "#6B7280"
        elif self._flash_short:
            main_txt = self._flash_short

        cy = H // 2
        self._draw_dot(sp(19), cy, color, 16, glyph_kind(shown))
        c.create_text(sp(32), cy, text=main_txt, anchor="w", fill=UI["text"],
                      font=(FONT_UI, -sp(13), "bold"))
        if not self._busy:
            kind = "eth" if shown in ("game", "solo_eth") else "wlan"
            c.create_text(W - sp(14), cy, text=self._rate(kind), anchor="e",
                          fill=UI["sub"], font=(FONT_MONO, -sp(11)))
        self._hit.append((0, 0, W, H, "expand"))

    def _draw_island_open(self):
        sp, c, W, H = self._sp, self.canvas, self.W, self.H
        shown = self._shown()
        color = MODE_COLOR.get(shown, UI["sub"])
        main_txt, _ = self._mode_texts(shown)

        cy = sp(24)
        self._draw_dot(sp(19), cy, color, 16, glyph_kind(shown))
        c.create_text(sp(32), cy, text=main_txt, anchor="w", fill=UI["text"],
                      font=(FONT_UI, -sp(14), "bold"))
        c.create_text(W - sp(16), cy, text=GLYPH_CLOSE, anchor="e",
                      fill="#A9A9B6", font=(FONT_ICON, -sp(10)))
        self._hit.append((W - sp(30), 0, W, sp(44), "close"))
        c.create_line(sp(14), sp(42), W - sp(14), sp(42), fill=UI["hair"])

        rows = (("有线", "eth", self._rate("eth"), self._ip("eth")),
                ("无线", "wlan", self._rate("wlan"), self._ip("wlan")))
        y = sp(62)
        for label, kind, rate, ip in rows:
            self._draw_dot(sp(18), y, MODE_COLOR["game" if kind == "eth" else "download"],
                           14, kind, spin=False)
            c.create_text(sp(31), y, text=label, anchor="w", fill="#8B8B99",
                          font=(FONT_UI, -sp(11)))
            c.create_text(sp(66), y, text=rate, anchor="w", fill="#DCDCE5",
                          font=(FONT_MONO, -sp(11)))
            c.create_text(W - sp(16), y, text=ip, anchor="e", fill="#9A9AA8",
                          font=(FONT_MONO, -sp(10)))
            y += sp(22)
        c.create_text(sp(14), y, text="节点", anchor="w", fill="#8B8B99",
                      font=(FONT_UI, -sp(11)))
        c.create_text(W - sp(16), y, text=self._node_short(), anchor="e",
                      fill="#9A9AA8", font=(FONT_UI, -sp(11)))

        by, bh = sp(126), sp(34)
        bw = (W - sp(28) - sp(6)) // 2
        self._make_pill(sp(14), by, bw, bh, "有线", "game", self.on_game,
                        active=(shown == "game"), fs=12)
        self._make_pill(sp(14) + bw + sp(6), by, bw, bh, "无线", "download",
                        self.on_download, active=(shown == "download"), fs=12)

    # ---------- 样式二：小卡片 ----------
    def _draw_card(self):
        sp, c, W, H = self._sp, self.canvas, self.W, self.H
        shown = self._shown()
        color = MODE_COLOR.get(shown, UI["sub"])

        for i, (name, kind, col) in enumerate((
                ("有线", "eth", MODE_COLOR.get("game", color)),
                ("无线", "wlan", MODE_COLOR.get("download", color)))):
            y = sp(26) + i * sp(24)
            self._draw_dot(sp(21), y, col, 15, kind, spin=False)
            c.create_text(sp(38), y, text=name, anchor="w", fill="#8B8B99",
                          font=(FONT_UI, -sp(11)))
            rate = self._rate(kind)
            if kind == "wlan":
                rate += " · " + self._node_short()
            c.create_text(sp(72), y, text=rate, anchor="w",
                          fill="#DCDCE5", font=(FONT_MONO, -sp(11)))
            c.create_text(W - sp(16), y, text=self._ip(kind), anchor="e",
                          fill="#9A9AA8", font=(FONT_MONO, -sp(10)))

        if self._busy:
            label, target = "切换中…", self._busy
        else:
            label = "切换到无线" if shown in ("game", "solo_eth") else "切换到有线"
            target = "download" if shown in ("game", "solo_eth") else "game"
        self._make_pill(sp(14), sp(70), W - sp(28), sp(32), label, target,
                        (self.on_download if target == "download" else self.on_game),
                        active=False, fs=12)

    # ---------- 样式三：输入法状态条 ----------
    def _draw_strip(self):
        sp, c, W, H = self._sp, self.canvas, self.W, self.H
        shown = self._shown()
        color = MODE_COLOR.get(shown, UI["sub"])
        main_txt, _ = self._mode_texts(shown)
        short = {"game": "有线", "download": "无线",
                 "solo_eth": "有线", "solo_wlan": "无线", "none": "无网卡"}
        name = short.get(shown, "读取中" if not self.state else "—")

        cy = H // 2
        self._draw_dot(sp(16), cy, color, 15, glyph_kind(shown))
        c.create_text(sp(28), cy, text=name, anchor="w", fill=UI["text"],
                      font=(FONT_UI, -sp(11), "bold"))
        if not self._busy:
            kind = "eth" if shown in ("game", "solo_eth") else "wlan"
            c.create_text(sp(58), cy, text=self._rate_compact(kind), anchor="w",
                          fill=UI["sub"], font=(FONT_MONO, -sp(10)))
        c.create_line(W - sp(44), cy - sp(8), W - sp(44), cy + sp(8),
                      fill=UI["hair"])
        self._make_pill(W - sp(36), cy - sp(11), sp(22), sp(22), "⇄",
                        "swap", self.on_swap, active=False, fs=11, radius=6)

    def _paint_buttons(self):
        for b in self.buttons:
            enabled = b.get("enabled", True)
            hover = enabled and (self._hover == b["key"] or self._pressed == b["key"])
            if b["kind"] == "pill":
                if b["active"]:
                    # 切换中也要保持高亮：让用户知道“这条正在生效”
                    style = "active"
                elif not enabled:
                    style = "disabled"
                elif hover:
                    style = "hover"
                else:
                    style = "normal"
                img = _photo(("pill", b["w"], b["h"], style, b["r"]),
                             lambda w=b["w"], h=b["h"], s=style, r=b["r"]:
                             self._pill_img(w, h, s, r))
                self.canvas.itemconfigure(b["img"], image=img)
                fill = ("#FFFFFF" if style == "active" else
                        UI["disabled_text"] if style == "disabled" else UI["pill_text"])
                self.canvas.itemconfigure(b["text"], fill=fill)
            else:
                self.canvas.itemconfigure(b["text"],
                                          fill="#F2F2F8" if hover else "#B4B4C0")
                self.canvas.itemconfigure(b["bgid"],
                                          state="normal" if hover else "hidden")

    # ---------- 交互 ----------
    def _hit_test(self, x, y):
        for x1, y1, x2, y2, name in self._hit:
            if x1 <= x <= x2 and y1 <= y <= y2:
                return name
        return None

    def _is_button(self, name):
        return any(b["key"] == name for b in self.buttons)

    def _on_motion(self, event):
        # 按下后移动超过阈值才进入拖动，避免点一下窗口就跟着跑
        if self._press_xy and not self._dragging:
            dx = abs(event.x - self._press_xy[0])
            dy = abs(event.y - self._press_xy[1])
            if dx + dy > self._sp(4) and not self._is_button(self._press_item):
                self._begin_drag()
        name = self._hit_test(event.x, event.y)
        if name != self._hover:
            self._hover = name
            self._paint_buttons()
        if self._is_button(name) or name in ("close", "expand", "handle"):
            self.canvas.configure(cursor="hand2")
        else:
            self.canvas.configure(cursor="fleur")

    def _on_press(self, event):
        if event.num == 3:
            self._popup_menu(event)
            return
        name = self._hit_test(event.x, event.y)
        self._press_xy = (event.x, event.y)
        self._press_item = name
        if self._is_button(name):
            b = next(b for b in self.buttons if b["key"] == name)
            if b.get("enabled", True):
                self._pressed = name
                self._paint_buttons()

    def _on_release(self, event):
        if self._dragging:
            self._dragging = False
            self.on_drag_release(event)
            self._press_xy = None
            self._press_item = None
            return
        name = self._press_item
        self._press_xy = None
        self._press_item = None
        self._pressed = None
        self._paint_buttons()
        # 灵动岛展开时，点空白处收回（和 iOS 灵动岛一个手感）
        if name is None and self.style == "island" and self.expanded:
            self.toggle_expand()
            return
        if not name or self._hit_test(event.x, event.y) != name:
            return
        if self.hidden and self.docked and self._edge_safe:
            self.reveal()
            return
        if name == "close":
            self.hide_window()
        elif name == "expand":
            self.toggle_expand()
        elif name == "swap":
            self.on_swap()
        else:
            for b in self.buttons:
                if b["key"] == name:
                    if b.get("enabled", True):
                        b["cmd"]()
                    break

    def _begin_drag(self):
        if self.hidden and self.docked:
            # 从贴边隐藏状态直接拖：先滑出来，不然拖的是半个屏幕外的窗口。
            # 必须先把窗口挪回屏幕内并落位，再恢复整窗区域 —— SetWindowRgn
            # 会把还在队列里的那次位移吃掉，顺序反了窗口就一直停在屏幕外。
            sx, sy = self._shown_pos()
            self.root.geometry("%dx%d+%d+%d" % (self.W, self.H, sx, sy))
            self.hidden = False
            self._bind_normal()
            try:
                self.root.update_idletasks()
            except Exception:
                pass
            self._untuck()
        self._dragging = True
        self._dx = self.root.winfo_pointerx() - self.root.winfo_x()
        self._dy = self.root.winfo_pointery() - self.root.winfo_y()

    def _popup_menu(self, event):
        """右键菜单：三个样式随时可换，不用去托盘里翻。"""
        try:
            m = tk.Menu(self.root, tearoff=0)
            m.add_command(label="有线优先", command=self.on_game)
            m.add_command(label="无线优先", command=self.on_download)
            m.add_separator()
            sm = tk.Menu(m, tearoff=0)
            # 三个样式项必须共用同一个变量，Tk 的 radio 才是互斥的一组
            style_var = tk.StringVar(value=self.style)
            for key in STYLES:
                sm.add_radiobutton(label=STYLE_NAMES[key], value=key,
                                   variable=style_var,
                                   command=lambda k=key: self.set_style(k))
            m.add_cascade(label="面板样式", menu=sm)
            m.add_command(label="刷新状态", command=self.refresh_all)
            m.add_command(label="使用说明", command=self.on_readme)
            m.add_separator()
            m.add_command(label="隐藏到托盘", command=self.hide_window)
            m.add_command(label="退出", command=self.quit)
            m.tk_popup(event.x_root, event.y_root)
        except Exception:
            log("popup menu failed: " + traceback.format_exc())

    # ---------- 数值文案 ----------
    def _ip(self, kind):
        s = self.state or {}
        if not s:
            return "…"
        return str(s.get(kind + "IP") or "—")

    def _rate(self, kind):
        """有线取协商速率，无线取信号强度。"""
        s = self.state or {}
        if not s:
            return "…"
        if kind == "eth":
            if int(s.get("ethIdx") or 0) <= 0:
                return "未连接"
            return str(s.get("ethSpeed") or "—")
        if int(s.get("wlanIdx") or 0) <= 0:
            return "未连接"
        return str((self.wlan or {}).get("signal") or "—")

    def _rate_compact(self, kind):
        """状态条太窄，速率压成 1G / 100M。"""
        v = self._rate(kind)
        if "Gbps" in v:
            return v.replace(" Gbps", "G")
        if "Mbps" in v:
            return v.replace(" Mbps", "M")
        return v

    def _node_short(self):
        w = self.wlan or {}
        bssid = (w.get("bssid") or "").lower()
        if not bssid:
            return "—"
        name = NODE_MAP.get(bssid, "未知节点")
        return name.split(" (")[0]

    def _eth_value(self):
        s = self.state or {}
        if not s:
            return "…"
        if int(s.get("ethIdx") or 0) <= 0:
            return "未连接"
        parts = ["跃点 %s" % s.get("ethMetric")]
        if s.get("ethSpeed"):
            parts.append(str(s["ethSpeed"]))
        if s.get("ethIP"):
            parts.append(str(s["ethIP"]))
        return " · ".join(parts)

    def _wlan_value(self):
        s = self.state or {}
        if not s:
            return "…"
        if int(s.get("wlanIdx") or 0) <= 0:
            return "未连接"
        w = self.wlan or {}
        parts = ["跃点 %s" % s.get("wlanMetric")]
        if w.get("signal"):
            parts.append(str(w["signal"]))
        if s.get("wlanIP"):
            parts.append(str(s["wlanIP"]))
        return " · ".join(parts)

    def _node_value(self):
        w = self.wlan or {}
        bssid = (w.get("bssid") or "").lower()
        if not bssid:
            return "-"
        return "%s · 信道 %s" % (NODE_MAP.get(bssid, "未知节点"), w.get("channel") or "-")

    # ---------- 窗口显隐 / 托盘 ----------
    def show_window(self):
        self.window_visible = True
        self.root.deiconify()
        self.root.attributes("-topmost", True)
        if self.hidden and self.docked:
            self.reveal()
        cfg = load_config()
        cfg["show_window"] = True
        save_config(cfg)
        # 隐藏期间轮询只在更新数据、没重绘过画布：显示时补一次重绘，
        # 让面板立刻反映当前模式，而不是等下一轮轮询。
        self._render()
        self._refresh_tray_menu()

    def hide_window(self):
        if not self.window_visible:
            return
        if not self.tray or not self.tray.icon:
            self.quit()  # 托盘不可用时，关闭按钮就是退出
            return
        self.window_visible = False
        self.root.withdraw()
        cfg = load_config()
        cfg["show_window"] = False
        save_config(cfg)
        self._refresh_tray_menu()
        # 关闭悬浮窗不再弹“仍在后台运行”的气泡（用户要求：非切换结果不打扰）

    def toggle_window(self):
        if self.window_visible:
            self.hide_window()
        else:
            self.show_window()

    def quit(self):
        try:
            if self.tray and self.tray.icon:
                self.tray.icon.stop()
        except Exception:
            pass
        try:
            self.root.destroy()
        except Exception:
            pass

    def toggle_fold(self):
        # 旧的大面板才有“折叠成一条”，现在三种样式本身就是精简形态
        pass

    # ---------- 拖到屏幕边缘自动隐藏 ----------
    def _hidden_pos(self):
        """隐藏时应处的坐标：贴边滑出去，只留一小截当把手。"""
        wa_l, wa_t, wa_r, wa_b = self.work_area()
        if self.docked == "left":
            return wa_l - self.W + self.PEEK, self.root.winfo_y()
        if self.docked == "top":
            return self._center_x(), wa_t - self.H + self.TOP_PEEK
        return wa_r - self.PEEK, self.root.winfo_y()

    def _shown_pos(self):
        """滑出后应处的坐标。"""
        wa_l, wa_t, wa_r, wa_b = self.work_area()
        if self.docked == "left":
            return wa_l, self.root.winfo_y()
        if self.docked == "top":
            return self._center_x(), wa_t
        return wa_r - self.W, self.root.winfo_y()

    def _bind_edge_safe(self):
        # 隐藏时露在最边缘的是关闭/折叠按钮，先改成"滑出"避免误点
        self._edge_safe = True

    def _bind_normal(self):
        self._edge_safe = False

    def reveal(self):
        if not self.docked:
            return
        if self._animating:
            self.root.after(120, self.reveal)
            return
        self.hidden = False
        self._hold_until = time.time() + 1.5
        self._bind_normal()
        self._untuck()
        x, y = self._shown_pos()
        self.animate_to(x, y)

    def start_move(self, event):
        if self.hidden and self.docked:
            x, y = self._shown_pos()
            self.hidden = False
            self._bind_normal()
            # 顺序很关键：SetWindowRgn（恢复整窗区域）会吞掉刚排队的位移，
            # 所以先把窗口挪回屏幕内、让 Tk 真正落位，再恢复区域。
            self.root.geometry("%dx%d+%d+%d" % (self.W, self.H, x, y))
            try:
                self.root.update_idletasks()
            except Exception:
                pass
            self._untuck()
        self._begin_drag()

    def do_move(self, event):
        # 拖拽时 Tk 只发 <B1-Motion>，阈值判定必须放在这里，否则永远进不了拖动
        if not self._dragging:
            if not self._press_xy or self._is_button(self._press_item):
                return
            if abs(event.x - self._press_xy[0]) + abs(event.y - self._press_xy[1]) \
                    <= self._sp(4):
                return
            self._begin_drag()
        x = self.root.winfo_pointerx() - self._dx
        y = self.root.winfo_pointery() - self._dy
        self.root.geometry("+%d+%d" % (x, y))

    def on_drag_release(self, event):
        x, y = self.root.winfo_x(), self.root.winfo_y()
        wa_l, wa_t, wa_r, wa_b = self.work_area()
        # 顶部必须真的拖出屏幕（窗口上沿高过屏幕顶边）才吸；只是贴近顶部不吸，
        # 左右两边沿用"离边缘足够近就吸"的旧规则。
        if y < wa_t:
            self.dock("top")
        elif x - wa_l <= self.EDGE:
            self.dock("left")
        elif wa_r - (x + self.W) <= self.EDGE:
            self.dock("right")
        else:
            self.docked = None
            self.hidden = False
            self._bind_normal()
        # 位置变了，重新按新位置裁底图（不重抓屏幕，避免闪一下）
        self._invalidate_bg()
        self._render()
        # 记住位置，下次启动还在原地（贴边时记"滑出后"的位置，别存到屏幕外）
        try:
            if self.docked:
                sx, sy = self._shown_pos()
            else:
                sx, sy = self.root.winfo_x(), self.root.winfo_y()
            cfg = load_config()
            cfg["pos"] = [sx, sy]
            cfg["dock"] = self.docked
            save_config(cfg)
        except Exception:
            pass

    def _invalidate_bg(self):
        self._bg_version += 1
        for k in [k for k in list(_PHOTO_CACHE)
                  if isinstance(k, tuple) and k and k[0] == "bg"]:
            _PHOTO_CACHE.pop(k, None)

    def dock(self, side):
        self.docked = side
        self.hidden = False
        self._bind_normal()
        self._untuck()
        if side == "top":
            # 顶部模式的把手固定在屏幕正中。不这么做的话，它会停在
            # "上次拖到哪算哪"的横坐标上（例如 1167 而不是 1100），
            # 开机看起来就是没居中。
            try:
                w, h = self.root.winfo_width(), self.root.winfo_height()
                self.root.geometry("%dx%d+%d+%d"
                                   % (w, h, self._center_x(), self.root.winfo_y()))
                self.root.update_idletasks()
            except Exception:
                log("center on dock failed: " + traceback.format_exc())
        x, y = self._hidden_pos()
        self.animate_to(x, y, callback=self._mark_hidden)

    def _mark_hidden(self):
        self.hidden = True
        self._bind_edge_safe()
        # 刚收起的这一下，鼠标位置几乎一定还在吸边热区里（拖出屏幕后松手就在顶边），
        # 如果这时允许自动滑出，就会出现"刚吸住又弹出来"的死循环。
        # 所以收起后先取消武装，等鼠标离开热区再重新武装。
        self._reveal_armed = False
        if self.docked == "top":
            # 先换成浮块画面，再把窗口裁成浮块大小，屏幕上只留这小东西
            self._tucked = True
            self._render()
            try:
                self.root.update_idletasks()
            except Exception:
                pass
            self._clip_to_handle()

    def animate_to(self, tx, ty, duration=180, callback=None):
        if self._animating:
            return
        self._animating = True
        x0, y0 = self.root.winfo_x(), self.root.winfo_y()
        w, h = self.root.winfo_width(), self.root.winfo_height()
        steps = max(2, int(duration / 16))

        def step(i):
            if i >= steps:
                self.root.geometry("%dx%d+%d+%d" % (w, h, tx, ty))
                self._animating = False
                if callback:
                    callback()
                return
            nx = int(x0 + (tx - x0) * (i + 1) / steps)
            ny = int(y0 + (ty - y0) * (i + 1) / steps)
            self.root.geometry("%dx%d+%d+%d" % (w, h, nx, ny))
            self.root.after(16, lambda: step(i + 1))

        step(0)

    def edge_watch(self):
        try:
            if self.window_visible and self.docked and not self._dragging and not self._animating:
                px, py = self.root.winfo_pointerxy()
                wa_l, wa_t, wa_r, wa_b = self.work_area()
                wx, wy = self.root.winfo_x(), self.root.winfo_y()
                w = self.root.winfo_width()
                h = self.root.winfo_height()
                tol = self._sp(4)
                if self.docked == "top":
                    # 顶部：鼠标碰到屏幕上沿、且横向落在胶囊这一列里就算靠近
                    near = py <= wa_t + self.HOT and wx - tol <= px <= wx + w + tol
                elif self.docked == "left":
                    near = px <= wa_l + self.HOT and wy - tol <= py <= wy + h + tol
                else:
                    near = px >= wa_r - self.HOT and wy - tol <= py <= wy + h + tol
                if self.hidden:
                    if near and self._reveal_armed:
                        self.reveal()
                    elif not near:
                        # 鼠标走开了才算"下一次靠近"，否则收起瞬间就会被自己弹开
                        self._reveal_armed = True
                else:
                    if time.time() < self._hold_until:
                        pass  # 刚滑出，留一会儿给用户操作
                    else:
                        tin = self._sp(6)
                        inside = (wx - tin <= px <= wx + w + tin and
                                  wy - tin <= py <= wy + h + tin)
                        if not inside:
                            hx, hy = self._hidden_pos()
                            self.animate_to(hx, hy, callback=self._mark_hidden)
        finally:
            self.root.after(150, self.edge_watch)

    def flash(self, text, warn=False, notify=False):
        """面板提示 + 可选托盘气泡。

        notify=True 才弹气泡——只有“切换成功/失败”这种用户真正关心的结果才弹；
        关闭悬浮窗、开关自启、打开说明这类操作不弹，避免打扰。
        """
        self._msg = text
        self._msg_warn = warn
        # 小样式放不下长句：胶囊里只显示两三个字，完整提示走托盘气泡
        self._flash_short = "切换失败" if warn else "已切换"
        if notify:
            try:
                if self.tray and self.tray.icon:
                    self.tray.icon.notify(text, "网络优先级")
            except Exception:
                pass
        self._render()
        if self._flash_timer:
            self.root.after_cancel(self._flash_timer)
        self._flash_timer = self.root.after(2800, self._clear_msg)

    def _clear_msg(self):
        self._msg = ""
        self._msg_warn = False
        self._flash_short = ""
        self._render()

    def refresh_all(self):
        """重抓底图并刷新状态（点“刷新状态”时用，玻璃背景也会跟着更新）。"""
        self.capture_backdrop()
        self.refresh()

    # ---------- 状态读取（后台线程，避免卡住界面） ----------
    def refresh(self):
        """异步读网卡状态：PowerShell 要几百毫秒，放主线程会整窗卡住。"""
        if self._refreshing:
            return
        self._refreshing = True
        threading.Thread(target=self._refresh_worker, daemon=True).start()

    def _refresh_worker(self):
        try:
            s = get_iface_state()
            w = get_wlan_info()
        except Exception as exc:
            err = str(exc)
            self._q.put(lambda: self._refresh_failed(err))
            return
        self._q.put(lambda: self._refresh_done(s, w))

    def _refresh_failed(self, err):
        self._refreshing = False
        log("refresh error: %s" % err)
        self._msg = "读取失败：%s" % err
        self._msg_warn = True
        self._render()

    def _refresh_done(self, s, w):
        self._refreshing = False
        if self._msg == "正在读取网卡状态…":
            self._msg = "拖动标题栏移动 · 关闭即隐藏到托盘"
        self._set_state(s, w)
        self._maybe_heal()

    @staticmethod
    def _cost(s, which):
        """某条网卡走公网的真实代价（路由跃点 + 接口跃点），读不到返回 -1。"""
        try:
            return int(s.get(which + "Cost", -1))
        except (TypeError, ValueError):
            return -1

    def _egress(self, s):
        """按真实代价判断现在到底走哪条线；判不出来返回 None。"""
        if not s:
            return None
        ec, wc = self._cost(s, "eth"), self._cost(s, "wlan")
        if ec <= 0 or wc <= 0:
            return None
        if ec == wc:
            # 代价撞平：别猜，直接问系统这次会从哪块网卡出去
            idx = best_if_index()
            if idx and idx == int(s.get("wlanIdx") or 0):
                return "wlan"
            if idx and idx == int(s.get("ethIdx") or 0):
                return "eth"
            return None
        return "eth" if ec < wc else "wlan"

    def _maybe_heal(self):
        """重连/重启后默认路由的 RouteMetric 可能被重置，导致上次选的模式失效。
        这里发现实际出口不是上次选的，就按上次的模式再写一次（只做一次）。"""
        if self._healed or not self._usable:
            return
        self._healed = True
        want = load_config().get("mode")
        if want not in MODES:
            return
        got = self._egress(self.state)
        target = "wlan" if MODES[want]["wlan"] < MODES[want]["eth"] else "eth"
        if got and got != target:
            log("self-heal: want=%s got=%s ethCost=%s wlanCost=%s"
                % (want, got, self.state.get("ethCost"), self.state.get("wlanCost")))
            self.apply(want, quiet=True)

    def _set_state(self, s, w):
        """把一份状态数据落到界面上（模式判定 + 托盘图标 + 重绘）。"""
        self.state = s
        self.wlan = w or {}
        em, wm = int(s["ethMetric"]), int(s["wlanMetric"])
        has_eth, has_wlan = em > 0, wm > 0
        self._usable = has_eth and has_wlan

        if self._usable:
            # 判定依据必须是「真实代价」，只比接口跃点会在路由跃点不一致时判错
            ec, wc = self._cost(s, "eth"), self._cost(s, "wlan")
            if ec <= 0 or wc <= 0:
                ec, wc = em, wm
            if ec == wc:
                # 撞平了：以系统实际出口为准，界面永远只显示“有线优先/无线优先”
                got = self._egress(s)
                mode = "download" if got == "wlan" else "game"
            elif ec < wc:
                mode = "game"
            else:
                mode = "download"
        elif has_wlan:
            mode = "solo_wlan"
        elif has_eth:
            mode = "solo_eth"
        else:
            mode = "none"

        prev = self.current
        self.current = mode
        # pystray 的原生菜单只在“构建那一刻”求值一次 checked（Windows 上
        # 不是每次右键都重算）。模式在后台刷新里变了，必须显式重建菜单，
        # 否则托盘右键里那两个 radio 的勾永远停在上次重建时的模式上——
        # 切完模式再看菜单，勾正好是反的。
        if prev != mode:
            self._refresh_tray_menu()
        self.sync_tray_icon(mode)
        if self.window_visible:
            self._render()

    def _refresh_tray_menu(self):
        """托盘菜单上的勾选（模式 / 显示悬浮窗 / 面板样式 / 开机自启）都是
        构建菜单时求值一次的；对应状态一变就要主动重建，否则菜单里的勾滞后。"""
        if self.tray:
            self.tray.refresh_menu()

    def sync_tray_icon(self, mode):
        """模式变化时切换托盘图标（有线=网口 / 无线=WiFi，没有第三种）。

        任务栏深浅主题也算在 key 里：系统在“浅色/深色”之间切换时，下一次
        5 秒轮询就会把图标重绘成对比度合适的那一版。
        """
        key = mode if mode in ICON_TITLES else "game"
        stamp = (key, taskbar_is_light())
        if stamp == self._icon_mode:
            return
        if self.tray and not self.tray.ready():
            # pystray 的启动线程还没把图标真正加进托盘（visible 仍为 False）。
            # 这窗口里改 icon 会被它的启动流程用旧图覆盖，而 _icon_mode 又已记成新值，
            # 之后所有同步都会跳过 → 托盘永远停在初始的网口图标（启动时常见的那个坑）。
            # 所以先不记账，等它 visible 后再设一次。
            if self._icon_retry < 60:
                self._icon_retry += 1
                self.root.after(100, lambda: self.sync_tray_icon(self.current or key))
            return
        self._icon_retry = 0
        self._icon_mode = stamp
        if self.tray:
            if not self.tray.set_mode(key):
                # 没设成功就别记成已设，留给下一次刷新重试
                self._icon_mode = None

    def auto_refresh(self):
        if not self._busy:
            self.refresh()
        self.root.after(POLL_MS, self.auto_refresh)

    # ---------- 切换（带过场动画） ----------
    def _begin_busy(self, key, quiet=False):
        self._busy = key
        self._busy_quiet = quiet
        self._spin_i = 0
        self._render()
        self._spin_tick()
        # 托盘图标也切到旋转加载环，让只看任务栏的人也能看到“正在切换”
        if self.tray:
            self.tray.set_spinning(True)

    def _spin_tick(self):
        if not self._busy:
            return
        frames = getattr(self, "_spin_ref", None)
        if frames:
            self._spin_i = (self._spin_i + 1) % len(frames)
            try:
                self.canvas.itemconfigure(self._spin_id, image=frames[self._spin_i])
            except Exception:
                pass
        self._busy_job = self.root.after(45, self._spin_tick)

    def _end_busy(self):
        self._busy = None
        self._spin_id = None
        if self._busy_job:
            try:
                self.root.after_cancel(self._busy_job)
            except Exception:
                pass
            self._busy_job = None
        # 停掉托盘转圈；同时作废图标缓存，保证随后无论模式变没变都会重设一次真实图标
        self._icon_mode = None
        if self.tray:
            self.tray.set_spinning(False)
        self._render()

    def apply(self, key, quiet=False):
        if self._busy:
            return
        if not self.state:
            self.flash("正在读取网卡状态，请稍候…", warn=True)
            return
        m = MODES[key]
        ei, wi = self.state.get("ethIdx", 0), self.state.get("wlanIdx", 0)
        if not ei or not wi:
            if not quiet:
                self.flash("需要同时有有线和无线网卡才能切换", warn=True)
            return
        self._begin_busy(key, quiet=quiet)
        threading.Thread(target=self._apply_worker, args=(key, m, ei, wi, quiet),
                         daemon=True).start()

    def _apply_worker(self, key, m, ei, wi, quiet=False):
        # 选路代价 = 路由跃点 + 接口跃点，两个都要写。
        # 1.5.8：改走 netsh / route.exe，不再叫 PowerShell——之前那版一旦 PowerShell
        # 启动慢或被安全软件拖住，就会超时；-ErrorAction SilentlyContinue 又会把
        # Set-NetRoute 的失败吞掉，最后只剩一个退出码 1，界面上只能瞎猜“是不是没管理员”。
        st = self.state or {}
        s = w = None
        try:
            ok, detail = apply_metrics(ei, wi, m["eth"], m["wlan"],
                                       st.get("ethIP", ""), st.get("wlanIP", ""))
            log("apply %s -> eth=%d wlan=%d ok=%s %s"
                % (key, m["eth"], m["wlan"], ok, detail))
            try:
                s = get_iface_state()
                w = get_wlan_info()
            except Exception:
                log("post-apply refresh failed: " + traceback.format_exc())
        except Exception as exc:
            # 兜底：无论发生什么都要回主线程结束 busy，否则界面和托盘会一直转圈
            log("apply worker fatal: " + traceback.format_exc())
            ok, detail = False, str(exc)
        self._q.put(lambda: self._apply_done(key, ok, s, w, quiet, detail))

    def _apply_done(self, key, ok, s, w, quiet=False, detail=""):
        self._end_busy()
        if s:
            self._set_state(s, w)
        else:
            # 读不到状态时也得把加载环换回真实图标，不能停在转圈帧
            self.sync_tray_icon(self.current or "game")
        target = "wlan" if MODES[key]["wlan"] < MODES[key]["eth"] else "eth"
        got = self._egress(self.state) if s else None
        if got == target:
            # 真正生效了就以出口为准：个别步骤报错但结果对了，也算成功
            cfg = load_config()
            if cfg.get("mode") != key:
                cfg["mode"] = key
                save_config(cfg)
            self.flash("已切换：" + MODES[key]["label"], notify=True)
            return
        # 跃点写成功了但出口还没变：可能是读状态读到了旧值（时序），重读一次再判
        if ok and got != target:
            try:
                s2 = get_iface_state()
                w2 = get_wlan_info()
            except Exception:
                s2 = w2 = None
            if s2:
                self._set_state(s2, w2)
                got2 = self._egress(self.state)
                if got2 == target:
                    cfg = load_config()
                    if cfg.get("mode") != key:
                        cfg["mode"] = key
                        save_config(cfg)
                    self.flash("已切换：" + MODES[key]["label"], notify=True)
                    return
        # 没生效：把真实原因说出来，别再一律甩给“管理员”
        reason = detail or ("读不到状态" if not s else "跃点已写但出口未变")
        log("apply failed: want=%s got=%s detail=%s" % (target, got, reason))
        if not quiet:
            hint = "（需要以管理员身份运行）" if ("提升" in reason or "拒绝访问" in reason
                                              or "Access is denied" in reason) else ""
            self.flash("切换失败：%s%s" % (reason[:34], hint), warn=True, notify=True)

    def on_game(self):
        self.apply("game")

    def on_download(self):
        self.apply("download")

    def on_swap(self):
        """状态条上的 ⇄：直接翻到另一条线。"""
        if self._shown() in ("game", "solo_eth"):
            self.apply("download")
        else:
            self.apply("game")

    def on_readme(self):
        if not open_readme():
            self.flash("未找到 使用说明.txt，已打开程序目录", warn=True)


class Tray:
    def __init__(self, app, root):
        self.app = app
        self.root = root
        self.icon = None
        self.pystray = None
        self.autostart = autostart_enabled()

    def ui(self, fn):
        self.app._q.put(fn)

    def _style_cb(self, key):
        def cb(icon, item):
            self.ui(lambda: self.app.set_style(key))
        return cb

    def start(self):
        try:
            import pystray
        except Exception:
            log("pystray unavailable: " + traceback.format_exc())
            return False
        self.pystray = pystray
        style_menu = pystray.Menu(*[
            pystray.MenuItem(STYLE_NAMES[k], self._style_cb(k),
                             checked=(lambda item, k=k: self.app.style == k),
                             radio=True)
            for k in STYLES])
        menu = pystray.Menu(
            pystray.MenuItem("显示悬浮窗", self.on_toggle_window,
                             checked=lambda item: self.app.window_visible, default=True),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("游戏模式 · 有线优先", self.on_game,
                             checked=lambda item: self.app.current == "game", radio=True),
            pystray.MenuItem("下载模式 · 无线优先", self.on_download,
                             checked=lambda item: self.app.current == "download", radio=True),
            pystray.MenuItem("面板样式", style_menu),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("开机自启", self.on_toggle_autostart,
                             checked=lambda item: self.autostart),
            pystray.MenuItem("使用说明", self.on_readme),
            pystray.MenuItem("退出", self.on_quit),
        )
        try:
            mode = self.app.current if self.app.current in ICON_TITLES else "game"
            self.app._icon_mode = (mode, taskbar_is_light())
            self.icon = pystray.Icon("net_switch", make_icon_image(mode),
                                     ICON_TITLES[mode], menu)
            threading.Thread(target=self.icon.run, daemon=True).start()
            return True
        except Exception:
            log("tray start failed: " + traceback.format_exc())
            return False

    def ready(self):
        """pystray 是否已经把图标 NIM_ADD 到任务栏（visible 为 True 才算就绪）。"""
        try:
            return bool(self.icon and self.icon.visible)
        except Exception:
            return False

    def set_mode(self, mode):
        """在托盘线程外安全地换图标和提示文字；没就绪/失败返回 False 让上层重试。"""
        if not self.icon:
            return False
        if not self.ready():
            return False
        try:
            self.icon.icon = make_icon_image(mode)
            self.icon.title = ICON_TITLES.get(mode, "网络优先级")
            return True
        except Exception:
            log("tray icon update failed: " + traceback.format_exc())
            return False

    def refresh_menu(self):
        """重建托盘菜单，让「游戏/下载」radio 的 checked 跟上当前模式。

        pystray 只在构建菜单时求值 checked 回调（Windows 不随属性变化自动刷新），
        模式在后台切换完成时得主动调 update_menu，否则菜单里的勾会滞后一拍。
        """
        if not self.icon:
            return
        try:
            self.icon.update_menu()
        except Exception:
            log("tray menu refresh failed: " + traceback.format_exc())

    # ---------- 切换期间的托盘转圈动画 ----------
    def set_spinning(self, spinning):
        """切换中把托盘图标换成旋转加载环，切完由 set_mode 换回网口/WiFi。"""
        if not self.icon:
            return
        if spinning and not self.ready():
            return
        # 先取消尚未触发的下一帧，避免停转后还有一帧把图标又改回转圈
        job = getattr(self, "_spin_job", None)
        if job:
            try:
                self.root.after_cancel(job)
            except Exception:
                pass
            self._spin_job = None
        self._spinning = spinning
        self._spin_frame = 0
        if not spinning:
            return
        # 转圈是直接改 icon.icon 的，必须把“上次设过的图标”标记作废，
        # 否则切完后模式若没变，sync_tray_icon 会认为无需更新而跳过恢复，
        # 图标就永久卡在转圈帧上。
        self.app._icon_mode = None
        self._spin_tick()

    def _spin_tick(self):
        if not getattr(self, "_spinning", False) or not self.icon:
            return
        try:
            self.icon.icon = make_spin_icon(self._spin_frame)
            self.icon.title = "网络优先级 · 切换中"
            self._spin_frame += 1
        except Exception:
            log("tray spin failed: " + traceback.format_exc())
        # 60ms 一帧，约 12 帧一圈；用 root.after 排到主线程，切完前持续转
        self._spin_job = self.root.after(60, self._spin_tick)

    def on_toggle_window(self, icon, item):
        self.ui(self.app.toggle_window)

    def on_game(self, icon, item):
        self.ui(lambda: self.app.apply("game"))

    def on_download(self, icon, item):
        self.ui(lambda: self.app.apply("download"))

    def on_readme(self, icon, item):
        self.ui(self.app.on_readme)

    def on_toggle_autostart(self, icon, item):
        target = not self.autostart
        ok = set_autostart(target)
        if ok:
            self.autostart = target
            # 自启状态在托盘菜单里是个 checked 项，变了立刻重建菜单
            self.refresh_menu()
        msg = ("开机自启已开启" if target else "开机自启已关闭") if ok else "设置失败：需要管理员权限"
        # 自启开关属于操作，不弹气泡，只在面板里显示结果
        self.ui(lambda: self.app.flash(msg, warn=not ok))
        return ok

    def on_quit(self, icon, item):
        self.ui(self.app.quit)


def main():
    parser = argparse.ArgumentParser(description="网络优先级悬浮窗")
    parser.add_argument("--tray", action="store_true",
                        help="开机自启模式：按上次保存的设置决定是否显示悬浮窗")
    parser.add_argument("--scale", type=float, default=None,
                        help="强制界面缩放（1.0 = 100%%），默认按系统 DPI 自动判定")
    parser.add_argument("--style", default=None, choices=list(STYLES),
                        help="强制面板样式：island 灵动岛 / card 小卡片 / strip 状态条")
    args = parser.parse_args()

    # 必须在任何窗口创建之前声明 DPI 感知
    mode = enable_dpi_awareness()
    log("dpi awareness: %s" % mode)

    if not ctypes.windll.shell32.IsUserAnAdmin():
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("需要管理员权限",
                             "请双击同目录下的 “启动悬浮窗.bat” 启动，\n不要直接运行 net_switch_gui.py。")
        return

    # 单实例：开机自启和手动双击同时存在时，只保留一个进程
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.CreateMutexW(None, False, "NetSwitchTrayMutex")
    if ctypes.get_last_error() == 183:  # ERROR_ALREADY_EXISTS
        if not args.tray:
            root = tk.Tk()
            root.withdraw()
            messagebox.showinfo("网络优先级", "程序已经在托盘里运行了。")
        return

    if args.tray:
        start_visible = bool(load_config().get("show_window", False))
    else:
        start_visible = True

    root = tk.Tk()
    app = App(root, start_visible=start_visible, scale=args.scale, style=args.style)
    tray = Tray(app, root)
    if tray.start():
        app.tray = tray
        if start_visible:
            app.flash("已驻留托盘，关闭窗口不会退出")
    else:
        app.flash("托盘不可用，关闭窗口即退出", warn=True)
    root.mainloop()


if __name__ == "__main__":
    try:
        main()
    except Exception:
        log("fatal: " + traceback.format_exc())
        raise
