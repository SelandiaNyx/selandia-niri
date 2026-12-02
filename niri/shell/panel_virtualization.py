"""Virtualization (KVM/QEMU), Local AI Runtime (Ollama) & App Sandboxing."""
from __future__ import annotations

import shutil
import subprocess

import gi
gi.require_version("Gtk", "3.0")
from gi.repository import Gtk

from control_widgets import card_grid, data_row, grid_add, pack, status_badge, style, wrap_label
from i18n import tr
from omni_ui import (
    DependencyStrip,
    SubtabBar,
    bento_card,
    omni_action_grid,
    omni_combo,
    omni_segmented,
    omni_slider,
    omni_switch,
)


class VirtualizationPage(Gtk.Box):
    SUBTABS = (
        ("kvm", "KVM / QEMU VMs", "KVM 虚拟机"),
        ("ai", "Local AI (Ollama)", "本地大模型引擎"),
        ("sandbox", "App Sandboxing", "应用权限沙盒"),
    )

    def __init__(self, panel):
        super().__init__(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        self.panel = panel
        wide = getattr(panel, "panel_width", 1200) >= 1020

        # Missing packages are auto-detected inline inside each feature card.
        self.subtabs = SubtabBar(self.SUBTABS, lambda k: self.stack.set_visible_child_name(k))
        pack(self, self.subtabs)

        self.stack = Gtk.Stack()
        self.stack.set_hhomogeneous(False)
        self.stack.set_vhomogeneous(False)
        self.stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.stack.set_transition_duration(120)

        self.stack.add_named(self._build_kvm(wide), "kvm")
        self.stack.add_named(self._build_ai(wide), "ai")
        self.stack.add_named(self._build_sandbox(wide), "sandbox")
        pack(self, self.stack, True)

    def _build_kvm(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        kvm = bento_card(tr("KVM / QEMU & LIBVIRT", "KVM 硬件虚拟化"),
                         tr("Controls libvirtd.socket via Polkit and launches Virt-Manager",
                            "通过 Polkit 控制 libvirtd.socket 并快速打开 Virt-Manager"),
                         icon_name="computer-symbolic", live=True, requires=("libvirt",))
        pack(kvm, omni_switch(self.panel, "vm.libvirt_autostart", tr("Enable libvirtd socket activation on boot", "开机自启 libvirtd 虚拟化守护"))[0])
        pack(kvm, omni_action_grid([
            (tr("Launch Virt-Manager", "启动 Virt-Manager"), "computer-symbolic",
             lambda: self.panel.launch_external(["virt-manager"]), ("virt-manager",)),
            (tr("Inspect Services", "查看 Libvirt 服务"), "preferences-system-symbolic",
             lambda: self.panel.select_control_tab("services")),
        ]))
        grid_add(grid, kvm, full_width=True)
        return page

    def _build_ai(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        grid = pack(page, card_grid(wide, 12))

        eng = bento_card(tr("LOCAL OLLAMA LLM ENGINE", "Ollama 本地大模型推理引擎"),
                         tr("Controls ollama.service via Polkit & inspects local downloaded models",
                            "通过 Polkit 控制 ollama.service 并实时查看本地已下载模型"),
                         icon_name="system-search-symbolic", live=True, requires=("ollama",))
        pack(eng, omni_switch(self.panel, "vm.ollama_autostart", tr("Start Ollama local API on boot", "开机自启 Ollama 本地推理服务"))[0])
        pack(eng, omni_action_grid([
            (tr("Open AI Chat Sidebar", "打开 AI 助手侧栏"), "system-search-symbolic",
             lambda: self.panel.launch_external([self.panel.desktop_script(), "ai"])),
            (tr("Refresh Local Models", "刷新已下载模型"), "view-refresh-symbolic", self.refresh, ("ollama",)),
        ]))
        grid_add(grid, eng)

        models_card = bento_card(tr("LOCAL MODEL INVENTORY", "本机已拉取模型列表"),
                                 icon_name="folder-saved-search-symbolic", live=True)
        self.models_box = pack(models_card, Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6))
        grid_add(grid, models_card)
        return page

    def _build_sandbox(self, wide: bool) -> Gtk.Box:
        page = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=12)
        sb = bento_card(tr("APPLICATION SANDBOXING (BUBBLEWRAP)", "应用轻量沙盒隔离（Bubblewrap）"),
                        tr("Bubblewrap powers Steam Pressure Vessel & isolated user namespaces natively",
                           "系统已原生使用 Bubblewrap 驱动 Steam 与桌面沙盒隔离"),
                        icon_name="security-high-symbolic", live=True)
        bwrap_ok = bool(shutil.which("bwrap"))
        pack(sb, data_row(
            wrap_label("Bubblewrap (bwrap)", "control-label"),
            status_badge(tr("Ready", "已就绪") if bwrap_ok else tr("Missing", "未安装"), "ok" if bwrap_ok else "warn"),
        ))
        pack(page, sb)
        return page

    def select_subtab(self, key: str | None):
        if key:
            self.subtabs.select(key, notify=True)

    def cycle_subtab(self, delta: int):
        self.subtabs.cycle(delta)

    def refresh(self):
        def probe_models():
            if not shutil.which("ollama"):
                return None
            try:
                res = subprocess.run(["ollama", "list"], capture_output=True, text=True, timeout=4)
                if res.returncode != 0:
                    return []
                return [ln.strip() for ln in res.stdout.splitlines()[1:] if ln.strip()]
            except (OSError, subprocess.SubprocessError):
                return []

        self.panel.work(probe_models, self._render_models)

    def _render_models(self, models):
        for child in self.models_box.get_children():
            child.destroy()
        if models is None:
            pack(self.models_box, wrap_label(tr("Ollama is not installed. Use the install button in the Ollama card to install it.",
                                                "本机未安装 Ollama，可点击左侧卡片内的安装按钮进行安装。"), "hint"))
        elif not models:
            pack(self.models_box, wrap_label(tr("Ollama installed; no local models downloaded yet (or daemon stopped).",
                                                "Ollama 已安装，当前未检测到本地模型或服务未启动。"), "hint"))
        else:
            for ln in models[:16]:
                pack(self.models_box, data_row(wrap_label(ln, "control-label"), status_badge("LLM", "ok")))
        self.models_box.show_all()
