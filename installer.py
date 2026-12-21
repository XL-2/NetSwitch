# -*- coding: utf-8 -*-
"""
网络优先级 —— 安装程序
把内嵌的 NetSwitch.exe 安装到 %LOCALAPPDATA%\\Programs\\NetSwitch，
创建快捷方式、卸载项，可选注册开机自启任务（最高权限）。
"""

import argparse
import base64
import ctypes
import os
import shutil
import subprocess
import sys
import threading
import time

import tkinter as tk
from tkinter import filedialog, messagebox

APP_NAME = "网络优先级"
APP_EXE = "NetSwitch.exe"
README_NAME = "使用说明.txt"
TASK_NAME = "NetSwitchTray"
VERSION = "1.5.15"
CREATE_NO_WINDOW = 0x08000000


def enable_dpi_awareness():
    """声明 DPI 感知，否则 150%/200% 缩放下整个安装界面会被位图拉伸变糊。"""
    try:
        if ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return True
    except Exception:
        pass
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(2)
        return True
    except Exception:
        pass
    try:
        ctypes.windll.user32.SetProcessDPIAware()
    except Exception:
        pass
    return False


def dpi_scale(root):
    """返回界面缩放系数（100% = 1.0，150% = 1.5）。"""
    dpi = 0
    try:
        dpi = ctypes.windll.user32.GetDpiForSystem()
    except Exception:
        dpi = 0
    if not dpi:
        try:
            dpi = int(round(root.winfo_fpixels("1i")))
        except Exception:
            dpi = 0
    if not dpi:
        dpi = 96
    return max(0.75, min(3.5, dpi / 96.0))


def install_dir():
    base = os.environ.get("LOCALAPPDATA") or os.path.expanduser("~")
    return os.path.join(base, "Programs", "NetSwitch")


def ps(script, timeout=40):
    """用 EncodedCommand 传脚本，避免中文路径的编码问题。"""
    enc = base64.b64encode(script.encode("utf-16-le")).decode()
    try:
        p = subprocess.run(
            ["powershell", "-NoProfile", "-NonInteractive", "-EncodedCommand", enc],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW, timeout=timeout)
        return (p.returncode,
                p.stdout.decode("mbcs", "replace"),
                p.stderr.decode("mbcs", "replace"))
    except Exception as exc:
        return -1, "", str(exc)


def make_shortcut(target_exe, lnk_path):
    work = os.path.dirname(target_exe)
    script = (
        "$ws = New-Object -ComObject WScript.Shell; "
        "$s = $ws.CreateShortcut('%s'); "
        "$s.TargetPath = '%s'; $s.WorkingDirectory = '%s'; "
        "$s.IconLocation = '%s,0'; $s.Description = '网络优先级切换'; $s.Save()"
    ) % (lnk_path.replace("'", "''"), target_exe.replace("'", "''"),
         work.replace("'", "''"), target_exe.replace("'", "''"))
    return ps(script, timeout=25)


def create_task(exe_path):
    script = (
        "$ErrorActionPreference='Stop'; "
        "$a = New-ScheduledTaskAction -Execute '%s' -Argument '--tray'; "
        "$t = New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME; "
        "$t.Delay = 'PT10S'; "
        "$p = New-ScheduledTaskPrincipal -UserId $env:USERNAME -LogonType Interactive -RunLevel Highest; "
        "Register-ScheduledTask -TaskName '%s' -Action $a -Trigger $t -Principal $p -Force | Out-Null"
    ) % (exe_path.replace("'", "''"), TASK_NAME)
    return ps(script, timeout=30)


def remove_task():
    return ps("Unregister-ScheduledTask -TaskName '%s' -Confirm:$false -ErrorAction SilentlyContinue"
              % TASK_NAME, timeout=20)


def task_exists():
    rc, out, err = ps("if (Get-ScheduledTask -TaskName '%s' -ErrorAction SilentlyContinue) { 'YES' } else { 'NO' }"
                      % TASK_NAME, timeout=15)
    return "YES" in out


def write_uninstaller(dest_dir):
    desktop = os.path.join(os.environ["USERPROFILE"], "Desktop", APP_NAME + ".lnk")
    startmenu = os.path.join(os.environ["APPDATA"], "Microsoft", "Windows", "Start Menu",
                             "Programs", APP_NAME + ".lnk")
    content = (
        "@echo off\r\n"
        "chcp 936 >nul\r\n"
        "title 卸载 " + APP_NAME + "\r\n"
        "net session >nul 2>&1\r\n"
        "if %errorlevel% neq 0 (\r\n"
        "  powershell -NoProfile -Command \"Start-Process -FilePath '%~f0' -Verb RunAs\"\r\n"
        "  exit /b\r\n"
        ")\r\n"
        "echo 正在卸载 " + APP_NAME + " ...\r\n"
        "powershell -NoProfile -Command \"Unregister-ScheduledTask -TaskName '" + TASK_NAME + "' "
        "-Confirm:$false -ErrorAction SilentlyContinue\"\r\n"
        "reg delete \"HKCU\\Software\\Microsoft\\Windows\\CurrentVersion\\Uninstall\\NetSwitch\" /f >nul 2>&1\r\n"
        "del \"" + desktop + "\" >nul 2>&1\r\n"
        "del \"" + startmenu + "\" >nul 2>&1\r\n"
        "echo 卸载完成。\r\n"
        "echo 如果程序目录没有自动删除，可手动删除：" + dest_dir + "\r\n"
        "pause\r\n"
    )
    path = os.path.join(dest_dir, "卸载.bat")
    with open(path, "w", encoding="mbcs", errors="replace") as f:
        f.write(content)
    return path


def write_uninstall_reg(dest_dir, uninstall_bat):
    import winreg
    key = r"Software\Microsoft\Windows\CurrentVersion\Uninstall\NetSwitch"
    try:
        with winreg.CreateKey(winreg.HKEY_CURRENT_USER, key) as k:
            winreg.SetValueEx(k, "DisplayName", 0, winreg.REG_SZ, APP_NAME)
            winreg.SetValueEx(k, "DisplayVersion", 0, winreg.REG_SZ, VERSION)
            winreg.SetValueEx(k, "Publisher", 0, winreg.REG_SZ, "NetSwitch")
            winreg.SetValueEx(k, "InstallLocation", 0, winreg.REG_SZ, dest_dir)
            winreg.SetValueEx(k, "DisplayIcon", 0, winreg.REG_SZ,
                              os.path.join(dest_dir, APP_EXE))
            winreg.SetValueEx(k, "UninstallString", 0, winreg.REG_SZ,
                              '"%s"' % uninstall_bat)
            winreg.SetValueEx(k, "NoModify", 0, winreg.REG_DWORD, 1)
            winreg.SetValueEx(k, "NoRepair", 0, winreg.REG_DWORD, 1)
    except Exception:
        pass


def running_instances():
    """枚举正在运行的 NetSwitch.exe：[{pid, path}]。

    用 Toolhelp 快照 + QueryFullProcessImageNameW，不依赖 PowerShell / WMI
    （那两者在这台机器上偶尔要几秒，安装界面不该为这个卡住）。
    """
    TH32CS_SNAPPROCESS = 0x00000002
    PROC_QUERY_LIMITED = 0x1000

    class PROCESSENTRY32(ctypes.Structure):
        _fields_ = [
            ("dwSize", ctypes.c_ulong),
            ("cntUsage", ctypes.c_ulong),
            ("th32ProcessID", ctypes.c_ulong),
            ("th32DefaultHeapID", ctypes.c_void_p),
            ("th32ModuleID", ctypes.c_ulong),
            ("cntThreads", ctypes.c_ulong),
            ("th32ParentProcessID", ctypes.c_ulong),
            ("pcPriClassBase", ctypes.c_long),
            ("dwFlags", ctypes.c_ulong),
            ("szExeFile", ctypes.c_char * 260),
        ]

    res = []
    k32 = ctypes.windll.kernel32
    snap = k32.CreateToolhelp32Snapshot(TH32CS_SNAPPROCESS, 0)
    if not snap or snap == ctypes.c_void_p(-1).value:
        return res
    try:
        entry = PROCESSENTRY32()
        entry.dwSize = ctypes.sizeof(PROCESSENTRY32)
        ok = k32.Process32First(snap, ctypes.byref(entry))
        while ok:
            name = entry.szExeFile.decode("mbcs", "replace")
            if name.lower() == APP_EXE.lower():
                pid = int(entry.th32ProcessID)
                path = ""
                h = k32.OpenProcess(PROC_QUERY_LIMITED, False, pid)
                if h:
                    try:
                        buf = ctypes.create_unicode_buffer(1024)
                        size = ctypes.c_ulong(1024)
                        if k32.QueryFullProcessImageNameW(h, 0, buf, ctypes.byref(size)):
                            path = buf.value
                    finally:
                        k32.CloseHandle(h)
                res.append({"pid": pid, "path": path})
            ok = k32.Process32Next(snap, ctypes.byref(entry))
    finally:
        k32.CloseHandle(snap)
    return res


def _terminate(pid):
    """结束单个进程（先礼貌地 CloseMainWindow 不划算，这里直接 TerminateProcess）。"""
    PROCESS_TERMINATE = 0x0001
    k32 = ctypes.windll.kernel32
    h = k32.OpenProcess(PROCESS_TERMINATE, False, pid)
    if not h:
        return False
    try:
        return bool(k32.TerminateProcess(h, 1))
    finally:
        k32.CloseHandle(h)


def stop_running(grace=12.0, on_wait=None):
    """把跑着的实例全部关掉，并等到进程真的消失。

    返回 (killed, left)：killed=被关掉的 [{pid,path}]，left=关不掉的（通常是权限不够）。
    PyInstaller onefile 是「引导进程 + 子进程」两个同名进程，所以要循环扫，
    直到列表清空——只杀一次常常留下子进程继续占着 exe，覆盖时才会报“正在使用”。
    """
    killed, deadline = [], time.time() + grace
    while True:
        procs = running_instances()
        if not procs:
            return killed, []
        for p in procs:
            if _terminate(p["pid"]):
                killed.append(p)
        if on_wait:
            on_wait("正在关闭正在运行的程序…")
        if time.time() > deadline:
            return killed, running_instances()
        time.sleep(0.35)


def copy_file_retry(src, dst, tries=14, delay=0.4, on_wait=None):
    """覆盖复制：进程刚被杀掉时 exe 句柄可能还没释放，重试到可写为止。"""
    last = None
    for i in range(tries):
        try:
            shutil.copy2(src, dst)
            return
        except (PermissionError, OSError) as exc:
            last = exc
            if on_wait and i % 3 == 0:
                on_wait("正在写入程序文件…（等旧进程释放文件）")
            time.sleep(delay)
    # 还是被占用：把旧文件改名挪开（改名只需要文件所在目录的权限）
    try:
        old = dst + ".old"
        if os.path.exists(old):
            os.remove(old)
        os.replace(dst, old)
        shutil.copy2(src, dst)
        try:
            os.remove(old)
        except Exception:
            pass
        return
    except Exception:
        pass
    raise RuntimeError("程序文件被占用，无法覆盖：%s\n请退出托盘里的程序后再装一次。\n（%s）"
                       % (dst, last))


def do_install(target, desktop_shortcut=True, autostart=True, status_cb=None):
    target = os.path.normpath((target or "").strip().strip('"')) or install_dir()

    def say(text):
        if status_cb:
            status_cb(text)

    say("正在关闭正在运行的程序…")
    killed, left = stop_running(on_wait=say)
    if left:
        raise RuntimeError("还有 %d 个程序实例关不掉（权限不足？）：\n%s"
                           % (len(left), "\n".join("PID %d  %s" % (p["pid"], p["path"])
                                                   for p in left)))

    say("正在创建安装目录…")
    os.makedirs(target, exist_ok=True)

    src = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))), APP_EXE)
    if not os.path.exists(src):
        raise RuntimeError("安装包内缺少 " + APP_EXE)
    dst = os.path.join(target, APP_EXE)
    say("正在复制程序文件…")
    copy_file_retry(src, dst, on_wait=say)
    do_install.last_killed = killed

    src_doc = os.path.join(getattr(sys, "_MEIPASS", os.path.dirname(os.path.abspath(__file__))),
                           README_NAME)
    if os.path.exists(src_doc):
        try:
            shutil.copy2(src_doc, os.path.join(target, README_NAME))
        except Exception:
            say("使用说明复制失败（不影响使用）")

    say("正在创建快捷方式…")
    make_shortcut(dst, os.path.join(os.environ["APPDATA"], "Microsoft", "Windows",
                                    "Start Menu", "Programs", APP_NAME + ".lnk"))
    if desktop_shortcut:
        make_shortcut(dst, os.path.join(os.environ["USERPROFILE"], "Desktop", APP_NAME + ".lnk"))

    say("正在写入卸载信息…")
    uninstall_bat = write_uninstaller(target)
    write_uninstall_reg(target, uninstall_bat)

    if autostart:
        say("正在注册开机自启…")
        rc, out, err = create_task(dst)
        if rc != 0:
            say("开机自启注册失败（可稍后在托盘菜单里勾选）")
    return dst


class InstallerUI:
    def __init__(self, root, target, autostart=True, desktop=True):
        self.root = root
        self.target = target
        self.installing = False
        self.done_exe = None
        self.scale = dpi_scale(root)
        try:
            root.tk.call("tk", "scaling", self.scale * 96 / 72.0)
        except Exception:
            pass

        root.title(APP_NAME + " 安装程序")
        root.resizable(False, False)
        root.configure(bg="#f5f7fb")
        root.protocol("WM_DELETE_WINDOW", self.on_close)

        px = self.px
        pad = px(26)

        tk.Label(root, text=APP_NAME, bg="#f5f7fb", fg="#1e293b",
                 font=("Microsoft YaHei UI", 18, "bold")).pack(anchor="w", padx=pad,
                                                               pady=(px(22), px(2)))
        tk.Label(root, text="手动切换有线 / 无线优先级 · 版本 " + VERSION,
                 bg="#f5f7fb", fg="#64748b",
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=pad)

        box = tk.Frame(root, bg="#ffffff", highlightbackground="#e2e8f0",
                       highlightthickness=1)
        box.pack(fill="x", padx=pad, pady=(px(16), 0))

        tk.Label(box, text="安装位置", bg="#ffffff", fg="#475569",
                 font=("Microsoft YaHei UI", 9)).pack(anchor="w", padx=px(16),
                                                      pady=(px(12), px(6)))

        row = tk.Frame(box, bg="#ffffff")
        row.pack(fill="x", padx=px(16))
        self.var_target = tk.StringVar(value=target)
        self.entry = tk.Entry(row, textvariable=self.var_target,
                              bg="#f8fafc", fg="#0f172a", relief="flat",
                              insertbackground="#0f172a",
                              highlightbackground="#cbd5e1", highlightcolor="#2563eb",
                              highlightthickness=1,
                              font=("Microsoft YaHei UI", 9))
        self.entry.pack(side="left", fill="x", expand=True, ipady=px(4))
        self.btn_browse = tk.Button(row, text="浏览…", command=self.choose_dir,
                                    bg="#e2e8f0", fg="#334155", relief="flat", bd=0,
                                    cursor="hand2", activebackground="#cbd5e1",
                                    font=("Microsoft YaHei UI", 9))
        self.btn_browse.pack(side="left", padx=(px(8), 0), ipady=px(3))

        tk.Label(box, text="默认装到当前用户目录（%LOCALAPPDATA%\\Programs\\NetSwitch），"
                           "也可以改到其他盘；安装包和说明会一起放进去。",
                 bg="#ffffff", fg="#94a3b8", justify="left", wraplength=px(420),
                 font=("Microsoft YaHei UI", 8)).pack(anchor="w", padx=px(16),
                                                      pady=(px(6), px(12)))

        self.var_desktop = tk.BooleanVar(value=desktop)
        self.var_auto = tk.BooleanVar(value=autostart)
        tk.Checkbutton(root, text="创建桌面快捷方式", variable=self.var_desktop,
                       bg="#f5f7fb", fg="#334155", activebackground="#f5f7fb",
                       font=("Microsoft YaHei UI", 9),
                       anchor="w").pack(fill="x", padx=px(24), pady=(px(12), 0))
        tk.Checkbutton(root, text="开机自动启动（静默驻留托盘，不弹 UAC）",
                       variable=self.var_auto,
                       bg="#f5f7fb", fg="#334155", activebackground="#f5f7fb",
                       font=("Microsoft YaHei UI", 9),
                       anchor="w").pack(fill="x", padx=px(24))

        self.lbl_run = tk.Label(root, text="正在检查是否已有程序在运行…",
                                bg="#f5f7fb", fg="#64748b", justify="left",
                                wraplength=px(430), anchor="w",
                                font=("Microsoft YaHei UI", 9))
        self.lbl_run.pack(fill="x", padx=pad, pady=(px(10), 0))

        self.lbl_status = tk.Label(root, text="安装和运行需要管理员权限。安装目录会附带 使用说明.txt。",
                                   bg="#f5f7fb", fg="#64748b", justify="left",
                                   wraplength=px(430),
                                   font=("Microsoft YaHei UI", 9), anchor="w")
        self.lbl_status.pack(fill="x", padx=pad, pady=(px(14), 0))

        btns = tk.Frame(root, bg="#f5f7fb")
        btns.pack(fill="x", padx=pad, pady=(px(14), px(18)))
        self.btn_install = tk.Button(btns, text="安 装", command=self.start_install,
                                     bg="#2563eb", fg="#ffffff", relief="flat", bd=0,
                                     width=12, cursor="hand2",
                                     activebackground="#1d4ed8", activeforeground="#ffffff",
                                     font=("Microsoft YaHei UI", 10, "bold"))
        self.btn_install.pack(side="right", ipady=px(7))
        self.btn_cancel = tk.Button(btns, text="取消", command=self.on_close,
                                    bg="#e2e8f0", fg="#334155", relief="flat", bd=0,
                                    width=7, cursor="hand2", activebackground="#cbd5e1",
                                    font=("Microsoft YaHei UI", 10))
        self.btn_cancel.pack(side="right", padx=(0, px(10)), ipady=px(7))

        # 先刷新「是否在运行」的提示（可能占两行），再按最终内容自适应窗口尺寸，
        # 否则新增的两行文字会把按钮挤到窗口可视区之外、看不到「安装」按钮。
        self._ui_done = True
        self.refresh_running()
        self._fit_window()

    def _fit_window(self):
        """按当前全部控件内容重新计算窗口宽高（多次 update，等文字换行稳定）。"""
        self.root.update_idletasks()
        w = max(self.px(480), self.root.winfo_reqwidth())
        h = self.root.winfo_reqheight()
        self.root.geometry("%dx%d" % (w, h))
        self.root.update_idletasks()
        h = self.root.winfo_reqheight()
        self.root.geometry("%dx%d" % (w, h))

    def refresh_running(self):
        """看一眼现在有没有程序在跑，把结论直接写到界面上（不等用户点安装才发现）。"""
        procs = running_instances()
        self.running = procs
        if not self.lbl_run.winfo_exists():
            return
        if procs:
            paths = []
            for p in procs:
                pth = p["path"] or APP_EXE
                if pth not in paths:
                    paths.append(pth)
            self.lbl_run.configure(
                text="● 检测到程序正在运行（%d 个进程）：%s\n"
                     "　 点「安装」会自动帮它关掉，装完再重新启动，不用手动退出。"
                     % (len(procs), "；".join(paths)),
                fg="#b45309")
        else:
            self.lbl_run.configure(text="○ 当前没有运行中的程序", fg="#64748b")
        # 提示文字变化后窗口高度可能变，重新适配
        if getattr(self, "_ui_done", False):
            self._fit_window()

    def px(self, v):
        return max(1, int(round(v * self.scale)))

    def choose_dir(self):
        start = self.var_target.get().strip() or install_dir()
        if not os.path.isdir(start):
            start = os.path.dirname(start) if os.path.dirname(start) else install_dir()
        picked = filedialog.askdirectory(parent=self.root, title="选择安装位置",
                                         initialdir=start, mustexist=False)
        if not picked:
            return
        picked = os.path.normpath(picked)
        # 选的是普通文件夹时，自动在其下建 NetSwitch 子目录，避免和别的文件混在一起
        if os.path.basename(picked).lower() != "netswitch":
            picked = os.path.join(picked, "NetSwitch")
        self.var_target.set(picked)

    def current_target(self):
        t = (self.var_target.get() or "").strip().strip('"')
        return os.path.normpath(t) if t else install_dir()

    def set_status(self, text):
        try:
            self.lbl_status.configure(text=text)
        except Exception:
            pass

    def start_install(self):
        if self.installing:
            return
        target = self.current_target()
        if os.path.exists(target) and not os.path.isdir(target):
            messagebox.showerror("安装位置无效", "目标路径已经存在且不是文件夹：\n" + target)
            return

        # 装之前再查一次（界面开着的时候用户可能又把它启动了）
        procs = running_instances()
        self.refresh_running()
        if procs:
            paths = []
            for p in procs:
                pth = p["path"] or APP_EXE
                if pth not in paths:
                    paths.append(pth)
            msg = ("检测到「%s」正在运行：\n\n%s\n\n"
                   "安装需要覆盖程序文件，必须先关闭它。\n"
                   "点「是」由安装程序自动关闭并继续安装，装完会自动重新启动。"
                   % (APP_NAME, "\n".join("· " + p for p in paths)))
            if not messagebox.askyesno("程序正在运行", msg, icon="warning"):
                return

        self.target = target
        self.installing = True
        self.btn_install.configure(state="disabled", text="安装中…")
        self.btn_cancel.configure(state="disabled")
        self.entry.configure(state="disabled")
        self.btn_browse.configure(state="disabled")
        threading.Thread(target=self._worker, daemon=True).start()

    def _worker(self):
        try:
            exe = do_install(self.target,
                             desktop_shortcut=self.var_desktop.get(),
                             autostart=self.var_auto.get(),
                             status_cb=lambda t: self.root.after(0, self.set_status, t))
            self.done_exe = exe
            self.was_running = bool(getattr(do_install, "last_killed", []))
            self.root.after(0, self.finish_ok)
        except Exception as exc:
            self.root.after(0, self.finish_err, str(exc))

    def finish_ok(self):
        self.installing = False
        self.refresh_running()
        # 装之前它是开着的 → 装完自动拉起来，别让用户自己去点
        started = False
        if getattr(self, "was_running", False) and self.done_exe and os.path.exists(self.done_exe):
            try:
                os.startfile(self.done_exe)
                started = True
            except Exception:
                pass
        if started:
            self.set_status("安装完成：旧的实例已关闭，新版本已启动。使用说明："
                            + os.path.join(self.target, README_NAME))
        else:
            self.set_status("安装完成。使用说明：" + os.path.join(self.target, README_NAME))
        self.btn_install.configure(state="normal", text="完成",
                                   command=self.root.destroy if started else self.on_finish)
        self.btn_cancel.configure(state="normal", text="退出", command=self.root.destroy)

    def finish_err(self, msg):
        self.installing = False
        self.btn_install.configure(state="normal", text="重试", command=self.start_install)
        self.btn_cancel.configure(state="normal")
        self.entry.configure(state="normal")
        self.btn_browse.configure(state="normal")
        self.set_status("安装失败：" + msg)
        messagebox.showerror("安装失败", msg)

    def on_finish(self):
        if self.done_exe and os.path.exists(self.done_exe):
            try:
                os.startfile(self.done_exe)
            except Exception:
                pass
        self.root.destroy()

    def on_close(self):
        if self.installing:
            return
        self.root.destroy()


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--silent", action="store_true", help="静默安装")
    parser.add_argument("--no-autostart", action="store_true", help="不注册开机自启")
    parser.add_argument("--no-desktop", action="store_true", help="不创建桌面快捷方式")
    parser.add_argument("--target", default=None, help="自定义安装目录")
    args = parser.parse_args()

    target = args.target or install_dir()

    if args.silent:
        try:
            do_install(target, desktop_shortcut=not args.no_desktop,
                       autostart=not args.no_autostart,
                       status_cb=lambda t: print(t, flush=True))
            print("INSTALL_OK " + target, flush=True)
        except Exception as exc:
            print("INSTALL_FAIL " + str(exc), flush=True)
            sys.exit(1)
        return

    if not ctypes.windll.shell32.IsUserAnAdmin():
        enable_dpi_awareness()
        root = tk.Tk()
        root.withdraw()
        messagebox.showerror("需要管理员权限",
                             "安装程序需要管理员权限，\n请右键以管理员身份运行，或重新双击并同意 UAC。")
        return

    enable_dpi_awareness()
    root = tk.Tk()
    InstallerUI(root, target, autostart=not args.no_autostart, desktop=not args.no_desktop)
    root.mainloop()


if __name__ == "__main__":
    main()
