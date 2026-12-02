"""Storage and peripherals page: disks/mounts, TRIM, SMART/firmware, USB, PCI, and CUPS printers."""
from __future__ import annotations

import shutil

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

from control_widgets import (
    card_grid,
    data_row,
    grid_add,
    icon,
    pack,
    status_badge,
    style,
    wrap_label,
)
from i18n import tr
from metrics import format_bytes
from omni_ui import (
    DependencyStrip,
    SubtabBar,
    bento_card,
    omni_action_grid,
    omni_combo,
    omni_slider,
    omni_switch,
    run_terminal_command,
)
import storage_backend as backend


class StoragePage(Gtk.Box):
    SUBTABS = (
        ("disks", "Disks & Mounts", "磁盘与挂载"),
        ("health", "SMART & TRIM", "健康检查与 TRIM"),
        ("peripherals", "USB, PCI & Printers", "USB、PCI 与打印机"),
    )

    def __init__(self, panel):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.panel = panel
        self.busy = False
        wide = getattr(panel, "panel_width", 1200) >= 1020

        # Missing packages are auto-detected inline inside each feature card.
        self.subtabs = SubtabBar(self.SUBTABS, lambda k: self.stack.set_visible_child_name(k))
        pack(self, self.subtabs)

        top = pack(self, Gtk.Box(spacing=8))
        self.notice = pack(top, wrap_label("", "hint"), True)
        refresh_btn = style(Gtk.Button(label=tr("Refresh devices", "刷新全部设备")), "small-button")
        refresh_btn.connect("clicked", lambda _: self.refresh())
        pack(top, refresh_btn)

        self.stack = Gtk.Stack()
        self.stack.set_hhomogeneous(False)
        self.stack.set_vhomogeneous(False)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)

        self.stack.add_named(self._build_disks(), "disks")
        self.stack.add_named(self._build_health(wide), "health")
        self.stack.add_named(self._build_peripherals(wide), "peripherals")
        pack(self, self.stack, True)

    def _build_disks(self) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        extra_btn = None
        if shutil.which("gnome-disks"):
            extra_btn = style(Gtk.Button(label=tr("GNOME Disks…", "打开磁盘工具…")), "small-button")
            extra_btn.connect("clicked", lambda _: self.panel.launch_external(["gnome-disks"]))
        disks_card = bento_card(tr("DISKS & PARTITIONS", "磁盘与分区挂载"),
                                tr("Mount, unmount, or safely eject local and removable partitions via udisks2",
                                   "通过 udisks2 挂载、卸载或安全弹出本地与移动存储分区"),
                                icon_name="drive-harddisk-symbolic", live=True, header_extra=extra_btn)
        self.disks_box = pack(disks_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8))
        pack(page, disks_card)
        return page

    def _build_health(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        opt = bento_card(tr("SSD TRIM TIMER", "固态硬盘定时 TRIM"),
                         tr("Controls systemd fstrim.timer via Polkit for weekly discard on SSD/NVMe filesystems",
                            "通过 Polkit 控制 systemd 的 fstrim.timer，每周自动对 SSD 与 NVMe 执行 TRIM"),
                         icon_name="drive-harddisk-symbolic", live=True)
        pack(opt, omni_switch(self.panel, "storage.fstrim_timer", tr("Weekly SSD TRIM (fstrim.timer)", "启用每周自动 TRIM（fstrim.timer）"))[0])
        grid_add(grid, opt)

        smart = bento_card(tr("S.M.A.R.T. & LVFS FIRMWARE", "硬盘 S.M.A.R.T. 与固件更新"),
                           tr("Open GNOME Disks for SMART diagnostics/benchmarks or check firmware updates with fwupdmgr",
                              "使用磁盘工具查看 S.M.A.R.T. 状态与测速，或通过 fwupdmgr 检查固件更新"),
                           icon_name="emblem-system-symbolic", live=True, requires=("gnome-disk-utility", "fwupd"), any_of=True)
        pack(smart, wrap_label(tr("Inspect NVMe/SATA health in GNOME Disks or run fwupdmgr get-updates in a terminal.",
                                  "可通过磁盘工具检查硬盘健康状态，或在终端运行 fwupdmgr 检查硬件固件更新。"), "hint"))
        pack(smart, omni_action_grid([
            (tr("Open GNOME Disks", "打开磁盘工具（SMART）"), "drive-harddisk-symbolic",
             lambda: self.panel.launch_external(["gnome-disks"]), ("gnome-disk-utility",)),
            (tr("Check LVFS Firmware", "检查固件更新"), "software-update-available-symbolic",
             lambda: self.panel.launch_external(run_terminal_command(["fwupdmgr", "get-updates"],
                                                                     title=tr("LVFS Firmware Check", "LVFS 固件检查"))),
             ("fwupd",)),
        ]))
        grid_add(grid, smart)
        return page

    def _build_peripherals(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        usb_card = bento_card(tr("USB PERIPHERALS", "USB 外设列表"), icon_name="drive-removable-media-symbolic", live=True)
        self.usb_box = pack(usb_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        grid_add(grid, usb_card)

        right = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        pci_card = bento_card(tr("PCI HARDWARE BUS", "PCI 硬件总线"), icon_name="computer-symbolic", live=True)
        self.pci_box = pack(pci_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        pack(right, pci_card)

        print_card = bento_card(tr("PRINTERS (CUPS)", "打印机服务（CUPS）"), icon_name="printer-symbolic", live=True)
        self.printer_box = pack(print_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        pack(right, print_card)
        grid_add(grid, right)
        return page

    def select_subtab(self, key: str | None):
        if key:
            self.subtabs.select(key, notify=True)

    def cycle_subtab(self, delta: int):
        self.subtabs.cycle(delta)

    def refresh(self):
        if self.busy:
            return
        self.busy = True
        self.notice.set_text(tr("Scanning storage and peripherals…", "正在扫描磁盘与外设…"))
        self.panel.work(backend.read_state, self._done, self._failed)

    def _failed(self, err):
        self.busy = False
        self.notice.set_text(str(err))

    def _done(self, state: dict):
        self.busy = False
        self.notice.set_text("")
        udisks_ok = state.get("udisks_available", False)

        for box in (self.disks_box, self.usb_box, self.pci_box, self.printer_box):
            for child in box.get_children():
                child.destroy()

        disks = state.get("disks") or []
        if not disks:
            pack(self.disks_box, wrap_label(tr("No block storage detected.", "未检测到块存储设备。"), "hint"))
        for disk in disks:
            header = Gtk.Box(spacing=8)
            pack(header, icon("drive-removable-media-symbolic" if disk["removable"] else "drive-harddisk-symbolic", 18))
            pack(header, wrap_label(f"{disk['model']}  ({disk['path']})", "control-label"), True)
            tag = f"{format_bytes(disk['size'])}" + (f" · {disk['tran']}" if disk["tran"] else "")
            pack(header, status_badge(tag, "warn" if disk["removable"] else "info"))
            pack(self.disks_box, header)

            for part in disk["partitions"]:
                col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=3)
                col._row_expand = True
                title = f"{part['path']}" + (f" · {part['label']}" if part["label"] else "")
                subtitle = f"{part['fstype'] or 'raw'} · {format_bytes(part['size'])}"
                if part["mountpoint"]:
                    subtitle += f" · {part['mountpoint']}"
                pack(col, wrap_label(title, "control-label"))
                pack(col, wrap_label(subtitle, "hint"))
                if part["percent"] is not None:
                    bar = style(Gtk.ProgressBar(), "metric-progress")
                    bar.set_fraction(max(0.0, min(1.0, part["percent"] / 100.0)))
                    bar.set_tooltip_text(f"{format_bytes(part['used'])} / {format_bytes(part['total'])} ({part['percent']}%)")
                    pack(col, bar)
                actions = Gtk.Box(spacing=6)
                if part["mountpoint"]:
                    if part["mountpoint"] not in ("/", "/boot", "/boot/efi", "/home"):
                        um = style(Gtk.Button(label=tr("Eject", "安全弹出") if part["removable"] else tr("Unmount", "卸载")), "small-button")
                        um.set_sensitive(udisks_ok)
                        um.connect("clicked", lambda _b, p=part: self._unmount(p["path"], p["removable"]))
                        pack(actions, um)
                    else:
                        pack(actions, status_badge(tr("System", "系统卷"), "ok"))
                elif part["fstype"] and part["fstype"] != "swap":
                    mt = style(Gtk.Button(label=tr("Mount", "挂载")), "small-button")
                    mt.set_sensitive(udisks_ok)
                    mt.connect("clicked", lambda _b, p=part: self._mount(p["path"]))
                    pack(actions, mt)
                pack(self.disks_box, data_row(col, actions))

        usb = state.get("usb") or []
        if not usb:
            pack(self.usb_box, wrap_label(tr("No external USB devices detected.", "未检测到外部 USB 设备。"), "hint"))
        for item in usb:
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            col._row_expand = True
            pack(col, wrap_label(item["name"], "control-label"))
            sub = " · ".join(p for p in (item["vendor"], item["id"]) if p)
            if sub:
                pack(col, wrap_label(sub, "hint"))
            pack(self.usb_box, data_row(icon("drive-removable-media-symbolic", 16), col))

        pci = state.get("pci") or []
        if not pci:
            pack(self.pci_box, wrap_label(tr("PCI summary unavailable.", "无法读取 PCI 硬件信息。"), "hint"))
        for dev in pci:
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=1)
            col._row_expand = True
            pack(col, wrap_label(dev["name"], "control-label"))
            pack(col, wrap_label(f"{dev['class']} · {dev['vendor']}", "hint"))
            pack(self.pci_box, data_row(col))

        pr = state.get("printers") or {}
        if not pr.get("available"):
            pack(self.printer_box, wrap_label(
                tr("CUPS printing service is not installed. Install the cups package to configure printers.",
                   "未安装 CUPS 打印服务，安装 cups 软件包后可在此查看已配置的打印机。"),
                "hint",
            ))
        elif not pr.get("printers"):
            pack(self.printer_box, wrap_label(tr("CUPS is installed; no printers configured yet.", "CUPS 已就绪，当前尚未配置打印机。"), "hint"))
        else:
            for line in pr["printers"]:
                pack(self.printer_box, data_row(icon("printer-symbolic", 16), wrap_label(line, "control-label")))

        for box in (self.disks_box, self.usb_box, self.pci_box, self.printer_box):
            box.show_all()

    def _mount(self, path: str):
        self.notice.set_text(tr(f"Mounting {path}…", f"正在挂载 {path}…"))
        self.panel.work(lambda: backend.mount_partition(path), lambda _: self.refresh(),
                        lambda err: self.notice.set_text(str(err)), commit=True)

    def _unmount(self, path: str, power_off: bool):
        self.notice.set_text(tr(f"Unmounting {path}…", f"正在卸载 {path}…"))
        self.panel.work(lambda: backend.unmount_partition(path, power_off=power_off), lambda _: self.refresh(),
                        lambda err: self.notice.set_text(str(err)), commit=True)
