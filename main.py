from __future__ import annotations

import ctypes
import logging
import os
import queue
import subprocess
import sys
import threading
import tkinter as tk
from dataclasses import replace
from datetime import datetime
from pathlib import Path
from typing import Callable
from tkinter import filedialog, messagebox, ttk
from tkinter.scrolledtext import ScrolledText

from services.file_service import copy_offline_installer, md5_file
from services.installed_apps import (
    find_installed_applications,
    list_installed_applications,
    uninstall_application,
)
from services.computer_management import (
    ComputerManagementError,
    get_computer_join_status,
    join_ad_domain,
    rename_computer,
)
from services.installation_service import (
    DEFAULT_INSTALL_ROOT,
    default_install_path,
    default_install_path_arg,
    install_package,
    launch_manual_package,
)
from services.models import InstalledApplication, InstallerError, Package
from services.package_catalog import (
    add_online_package_from_url,
    load_packages,
    register_offline_installer,
    remove_packages,
    update_package_settings,
)
from services.settings_service import (
    ApplicationSettings,
    SettingsError,
    default_software_directory,
    load_settings,
    save_settings,
)
from services.system_info import (
    detect_computer_info,
    package_compatibility_issues,
)


APP_NAME = "Windows 静默安装工具"
ARCHITECTURE_OPTIONS = ("x86", "x64", "ARM64", "通用")


def app_directory() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def data_directory() -> Path:
    local_app_data = os.environ.get("LOCALAPPDATA")
    if local_app_data:
        return Path(local_app_data) / "WindowsSilentInstall"
    return Path.home() / "AppData" / "Local" / "WindowsSilentInstall"


def is_administrator() -> bool:
    try:
        return bool(ctypes.windll.shell32.IsUserAnAdmin())
    except (AttributeError, OSError):
        return False


def relaunch_as_administrator() -> bool:
    if getattr(sys, "frozen", False):
        executable = sys.executable
        arguments = sys.argv[1:]
    else:
        executable = sys.executable
        arguments = [str(Path(__file__).resolve()), *sys.argv[1:]]

    parameters = subprocess.list2cmdline(arguments)
    result = ctypes.windll.shell32.ShellExecuteW(
        None, "runas", executable, parameters, str(app_directory()), 1
    )
    return result > 32


class InstallerApp(tk.Tk):
    def __init__(self) -> None:
        super().__init__()
        self.title(APP_NAME)
        self.geometry("1000x800")
        self.minsize(860, 650)

        self.app_dir = app_directory()
        self.data_dir = data_directory()
        software_directory = default_software_directory()
        self.cache_dir = software_directory / "OnlineDownloads"
        self.offline_source_directory = software_directory / "OfflinePackages"
        self.install_root_directory = DEFAULT_INSTALL_ROOT
        self.settings_path = self.data_dir / "settings.json"
        self.settings_error = ""
        self.log_dir = self.data_dir / "logs"
        self.manifest_path = self.app_dir / "software-manifest.json"
        self.event_queue: queue.Queue[tuple[str, object]] = queue.Queue()
        self.packages: list[Package] = []
        self.unsupported_packages: list[Package] = []
        self.online_packages: list[Package] = []
        self.offline_packages: list[Package] = []
        self.offline_silent_packages: list[Package] = []
        self.offline_manual_packages: list[Package] = []
        self.all_packages: list[Package] = []
        self.installed_applications: dict[str, InstalledApplication] = {}
        self.installed_software: list[InstalledApplication] = []
        self.software_manager_window: tk.Toplevel | None = None
        self.software_manager_tree: ttk.Treeview | None = None
        self.software_manager_rows: dict[str, InstalledApplication] = {}
        self.software_manager_search_var = tk.StringVar()
        self.software_manager_status_var = tk.StringVar()
        self.software_uninstall_button: ttk.Button | None = None
        self.software_update_button: ttk.Button | None = None
        self.software_refresh_button: ttk.Button | None = None
        self.compatibility_scan_generation = 0
        self.reported_compatibility_signature: tuple[
            tuple[str, tuple[str, ...]], ...
        ] = ()
        self.mode_var = tk.StringVar(value="online")
        self.current_view = "dashboard"
        self.busy = False

        self._configure_logging()
        self._load_settings()
        self.system_info = detect_computer_info()
        self._build_widgets()
        self._load_manifest()
        if self.settings_error:
            self._append_log(f"设置文件读取失败，正在使用默认路径：{self.settings_error}")
        self.after(100, self._process_events)

    def _configure_logging(self) -> None:
        try:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            log_path = self.log_dir / "install.log"
            logging.basicConfig(
                filename=log_path,
                encoding="utf-8",
                level=logging.INFO,
                format="%(asctime)s %(levelname)s %(message)s",
                force=True,
            )
            self.log_path = log_path
        except OSError as exc:
            self.log_path = None
            logging.basicConfig(level=logging.INFO, force=True)
            logging.error("Could not create log directory: %s", exc)

    def _load_settings(self) -> None:
        try:
            settings = load_settings(
                self.settings_path,
                ApplicationSettings(
                    online_download_directory=self.cache_dir,
                    offline_package_directory=self.offline_source_directory,
                    software_install_directory=self.install_root_directory,
                ),
                self.data_dir,
            )
        except SettingsError as exc:
            self.settings_error = str(exc)
            logging.exception("Could not load application settings from %s", self.settings_path)
            return
        self.cache_dir = settings.online_download_directory
        self.offline_source_directory = settings.offline_package_directory
        self.install_root_directory = settings.software_install_directory

    def _save_settings(
        self, online_path: str, offline_path: str, install_root_path: str
    ) -> None:
        settings = save_settings(
            self.settings_path,
            self.data_dir,
            online_path,
            offline_path,
            install_root_path,
        )
        self.cache_dir = settings.online_download_directory
        self.offline_source_directory = settings.offline_package_directory
        self.install_root_directory = settings.software_install_directory
        self._refresh_package_lists()

    def _open_settings_dialog(self) -> None:
        dialog = tk.Toplevel(self)
        dialog.title("路径设置")
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.columnconfigure(1, weight=1)

        online_path_var = tk.StringVar(value=str(self.cache_dir))
        offline_path_var = tk.StringVar(value=str(self.offline_source_directory))
        install_root_var = tk.StringVar(value=str(self.install_root_directory))
        fields = (
            ("在线下载缓存目录", online_path_var),
            ("离线安装包选择目录", offline_path_var),
            ("软件目标安装路径", install_root_var),
        )
        for row, (label, variable) in enumerate(fields):
            ttk.Label(dialog, text=label).grid(
                row=row, column=0, sticky="w", padx=(12, 8), pady=8
            )
            ttk.Entry(dialog, textvariable=variable, width=58).grid(
                row=row, column=1, sticky="ew", pady=8
            )
            ttk.Button(
                dialog,
                text="浏览...",
                command=lambda value=variable, title=label: self._browse_settings_directory(
                    value, title, dialog
                ),
            ).grid(row=row, column=2, padx=(8, 12), pady=8)

        buttons = ttk.Frame(dialog)
        buttons.grid(row=len(fields), column=0, columnspan=3, sticky="e", padx=12, pady=(4, 12))

        def save() -> None:
            try:
                self._save_settings(
                    online_path_var.get(),
                    offline_path_var.get(),
                    install_root_var.get(),
                )
            except InstallerError as exc:
                messagebox.showerror("保存设置失败", str(exc), parent=dialog)
                return
            self._append_log("已保存在线缓存、离线包和软件目标安装目录。")
            dialog.destroy()

        ttk.Button(buttons, text="保存", command=save).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="取消", command=dialog.destroy).pack(side="left")
        dialog.grab_set()
        dialog.wait_window()

    @staticmethod
    def _browse_settings_directory(
        variable: tk.StringVar, title: str, parent: tk.Toplevel
    ) -> None:
        current_directory = variable.get().strip()
        if not current_directory or not Path(current_directory).is_dir():
            current_directory = str(Path.home())
        selected_path = filedialog.askdirectory(
            parent=parent,
            title=f"选择{title}",
            initialdir=current_directory,
        )
        if selected_path:
            variable.set(selected_path)

    def _show_add_online_dialog(self) -> None:
        if self.busy:
            messagebox.showwarning("任务进行中", "请等待当前任务完成后再添加在线软件。", parent=self)
            return
        dialog = tk.Toplevel(self)
        dialog.title("新增在线软件")
        dialog.transient(self)
        dialog.columnconfigure(0, weight=1)
        url_var = tk.StringVar()
        target_os_var = tk.StringVar(value=self.system_info.operating_system)
        target_architecture_var = tk.StringVar(
            value=self.system_info.architecture
        )
        status_var = tk.StringVar(value="输入安装包 HTTPS 地址；工具会下载文件并自动识别名称、文件名和安装器类型。")
        ttk.Label(dialog, text="安装包 HTTPS 下载地址").grid(
            row=0, column=0, sticky="w", padx=12, pady=(12, 4)
        )
        url_entry = ttk.Entry(dialog, textvariable=url_var, width=76)
        url_entry.grid(row=1, column=0, sticky="ew", padx=12)
        compatibility = ttk.LabelFrame(dialog, text="安装包兼容性", padding=8)
        compatibility.grid(row=2, column=0, sticky="ew", padx=12, pady=(8, 0))
        compatibility.columnconfigure(1, weight=1)
        self._add_compatibility_fields(
            compatibility, 0, target_os_var, target_architecture_var
        )
        ttk.Label(
            dialog,
            text="在线安装不进行 SHA-256 校验；工具仍会检查 HTTPS 下载和安装包格式。请确认下载源可信，静默参数需按厂商文档核实。",
            wraplength=620,
        ).grid(row=3, column=0, sticky="w", padx=12, pady=8)
        ttk.Label(dialog, textvariable=status_var).grid(
            row=4, column=0, sticky="w", padx=12, pady=(0, 4)
        )
        buttons = ttk.Frame(dialog)
        buttons.grid(
            row=5,
            column=0,
            sticky="e",
            padx=12,
            pady=(5, 12),
        )

        def start_import() -> None:
            download_url = url_var.get().strip()
            if not download_url:
                messagebox.showwarning("缺少下载地址", "请输入安装包 HTTPS 地址。", parent=dialog)
                return
            target_os = target_os_var.get().strip()
            target_architecture = target_architecture_var.get()
            if not target_os or target_architecture not in ARCHITECTURE_OPTIONS:
                messagebox.showwarning(
                    "兼容性信息不完整",
                    "请填写目标 Windows 版本，并选择 x86、x64、ARM64 或通用架构。",
                    parent=dialog,
                )
                return
            self.busy = True
            self.install_button.configure(state="disabled")
            import_button.configure(state="disabled")
            cancel_button.configure(state="disabled")
            status_var.set("正在下载并识别安装包，请稍候...")
            dialog.protocol("WM_DELETE_WINDOW", lambda: None)
            threading.Thread(
                target=self._download_and_add_online_package,
                args=(download_url, target_os, target_architecture, dialog),
                daemon=True,
            ).start()

        import_button = ttk.Button(buttons, text="识别并添加", command=start_import)
        import_button.pack(side="left", padx=(0, 8))
        cancel_button = ttk.Button(buttons, text="取消", command=dialog.destroy)
        cancel_button.pack(side="left")
        dialog.grab_set()
        url_entry.focus_set()

    def _download_and_add_online_package(
        self,
        download_url: str,
        target_os: str,
        target_architecture: str,
        dialog: tk.Toplevel,
    ) -> None:
        try:
            package = add_online_package_from_url(
                self.manifest_path,
                self.cache_dir,
                download_url,
                target_os=target_os,
                target_architecture=target_architecture,
            )
        except InstallerError as exc:
            logging.error("Could not import online package from %s: %s", download_url, exc)
            result: tuple[Package | None, str | None, tk.Toplevel] = (
                None,
                str(exc),
                dialog,
            )
        else:
            result = (package, None, dialog)
        self.event_queue.put(("online_add_done", result))

    def _build_widgets(self) -> None:
        menu_bar = tk.Menu(self, tearoff=False)
        menu_bar.add_command(
            label="系统概览",
            command=lambda: self._switch_view("dashboard"),
        )
        menu_bar.add_command(
            label="在线安装",
            command=lambda: self._switch_view("online"),
        )
        menu_bar.add_command(
            label="离线安装",
            command=lambda: self._switch_view("offline"),
        )
        menu_bar.add_command(
            label="软件管理",
            command=self._open_software_manager,
        )
        menu_bar.add_command(label="设置", command=self._open_settings_dialog)
        self.configure(menu=menu_bar)

        outer = ttk.Frame(self, padding=14)
        outer.pack(fill="both", expand=True)
        outer.columnconfigure(0, weight=1)
        outer.rowconfigure(2, weight=1)
        outer.rowconfigure(4, weight=2)

        ttk.Label(
            outer,
            text="Windows 静默安装工具",
            font=("Microsoft YaHei UI", 16, "bold"),
        ).grid(row=0, column=0, sticky="w")
        ttk.Label(
            outer,
            text="双击应用查看详细参数；在线参数需在详情窗口中选择“编辑”后修改。",
        ).grid(row=1, column=0, sticky="w", pady=(3, 10))

        self.dashboard_frame = ttk.LabelFrame(
            outer, text="当前计算机配置", padding=12
        )
        self.dashboard_frame.grid(row=2, column=0, sticky="nsew")
        self.dashboard_frame.columnconfigure(1, weight=1)
        self.system_info_vars = {
            "computer_name": tk.StringVar(),
            "operating_system": tk.StringVar(),
            "architecture": tk.StringVar(),
            "processor": tk.StringVar(),
            "logical_processors": tk.StringVar(),
            "memory": tk.StringVar(),
        }
        system_fields = (
            ("computer_name", "计算机名称"),
            ("operating_system", "操作系统"),
            ("architecture", "系统架构"),
            ("processor", "处理器"),
            ("logical_processors", "逻辑处理器数"),
            ("memory", "物理内存"),
        )
        for row, (key, label) in enumerate(system_fields):
            ttk.Label(self.dashboard_frame, text=label).grid(
                row=row, column=0, sticky="w", padx=(0, 16), pady=5
            )
            ttk.Label(
                self.dashboard_frame,
                textvariable=self.system_info_vars[key],
                wraplength=680,
            ).grid(row=row, column=1, sticky="w", pady=5)
            if key == "computer_name":
                ttk.Button(
                    self.dashboard_frame,
                    text="设置...",
                    command=self._open_computer_settings_dialog,
                ).grid(row=row, column=2, sticky="w", padx=(12, 0), pady=5)
        dashboard_buttons = ttk.Frame(self.dashboard_frame)
        dashboard_buttons.grid(
            row=len(system_fields), column=0, columnspan=2, sticky="w", pady=(12, 0)
        )
        ttk.Button(
            dashboard_buttons,
            text="重新检测",
            command=self._refresh_system_info,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            dashboard_buttons,
            text="在线安装",
            command=lambda: self._switch_view("online"),
        ).pack(side="left", padx=(0, 8))
        ttk.Button(
            dashboard_buttons,
            text="离线安装",
            command=lambda: self._switch_view("offline"),
        ).pack(side="left")
        self._refresh_system_info()

        list_columns = (
            "name",
            "file_name",
            "publisher",
            "silent",
        )
        self.online_list_frame = ttk.LabelFrame(
            outer, text="静默在线下载安装列表", padding=8
        )
        self.online_list_frame.grid(row=2, column=0, sticky="nsew")
        self.online_tree = self._create_package_tree(
            self.online_list_frame, list_columns
        )
        self._add_list_buttons(self.online_list_frame, include_online_add=True)

        self.offline_list_frame = ttk.LabelFrame(
            outer, text="离线安装列表", padding=8
        )
        self.offline_list_frame.grid(row=2, column=0, sticky="nsew")
        self.offline_list_frame.columnconfigure(0, weight=1)
        self.offline_list_frame.rowconfigure(0, weight=1)
        self.offline_notebook = ttk.Notebook(self.offline_list_frame)
        self.offline_notebook.grid(row=0, column=0, sticky="nsew")
        self.offline_silent_tab = ttk.Frame(self.offline_notebook)
        self.offline_manual_tab = ttk.Frame(self.offline_notebook)
        self.offline_notebook.add(self.offline_silent_tab, text="支持静默安装")
        self.offline_notebook.add(self.offline_manual_tab, text="手动安装（不支持静默）")
        self.offline_notebook.bind(
            "<<NotebookTabChanged>>", self._on_offline_tab_changed
        )
        self.offline_silent_tree = self._create_package_tree(
            self.offline_silent_tab, list_columns
        )
        self.offline_manual_tree = self._create_package_tree(
            self.offline_manual_tab, list_columns
        )
        self._add_list_buttons(
            self.offline_list_frame,
            row=1,
            include_offline_import=True,
        )

        self.controls_frame = ttk.Frame(outer)
        self.controls_frame.grid(row=3, column=0, sticky="ew", pady=10)
        self.controls_frame.columnconfigure(4, weight=1)
        self.install_button = ttk.Button(
            self.controls_frame, text="开始安装", command=self._start_installation
        )
        self.install_button.grid(row=0, column=0, padx=(0, 8))
        ttk.Button(self.controls_frame, text="编辑软件清单", command=self._open_manifest).grid(
            row=0, column=1, padx=(0, 8)
        )
        self.progress = ttk.Progressbar(
            self.controls_frame, mode="determinate", length=160
        )
        self.progress.grid(row=0, column=4, sticky="ew", padx=(12, 0))

        log_frame = ttk.LabelFrame(outer, text="运行日志", padding=6)
        log_frame.grid(row=4, column=0, sticky="nsew")
        log_frame.rowconfigure(0, weight=1)
        log_frame.columnconfigure(0, weight=1)
        self.log_text = ScrolledText(log_frame, height=9, state="disabled", wrap="word")
        self.log_text.grid(row=0, column=0, sticky="nsew")

        self.status_var = tk.StringVar(value=f"清单：{self.manifest_path}")
        ttk.Label(outer, textvariable=self.status_var).grid(
            row=5, column=0, sticky="w", pady=(8, 0)
        )
        self._switch_view("dashboard")

    @staticmethod
    def _add_editor_entry(
        parent: ttk.LabelFrame,
        row: int,
        label: str,
        variable: tk.StringVar,
    ) -> None:
        ttk.Label(parent, text=label).grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=3
        )
        ttk.Entry(parent, textvariable=variable).grid(
            row=row, column=1, columnspan=2, sticky="ew", pady=3
        )

    def _refresh_system_info(self) -> None:
        self.system_info = detect_computer_info()
        for key in self.system_info_vars:
            self.system_info_vars[key].set(getattr(self.system_info, key))
        self._schedule_compatibility_scan()

    def _open_computer_settings_dialog(self) -> None:
        if self.busy:
            messagebox.showwarning(
                "任务进行中",
                "请等待当前安装或下载任务完成后再更改计算机名称或域设置。",
                parent=self,
            )
            return
        try:
            join_status = get_computer_join_status()
        except ComputerManagementError as exc:
            messagebox.showerror("无法读取域状态", str(exc), parent=self)
            return

        dialog = tk.Toplevel(self)
        dialog.title("计算机名称与 AD 域")
        dialog.transient(self)
        dialog.resizable(False, False)
        dialog.columnconfigure(1, weight=1)

        current_name = self.system_info.computer_name.split(".", 1)[0]
        computer_name_var = tk.StringVar(value=current_name)
        domain_name_var = tk.StringVar()
        username_var = tk.StringVar()
        password_var = tk.StringVar()
        if join_status.is_domain_joined:
            join_description = f"已加入 AD 域：{join_status.name}"
        elif join_status.is_workgroup_joined:
            join_description = f"工作组：{join_status.name}"
        else:
            join_description = "当前未加入工作组或 AD 域"

        ttk.Label(
            dialog,
            text=f"当前名称：{current_name}    {join_description}",
            wraplength=620,
        ).grid(row=0, column=0, columnspan=3, sticky="w", padx=12, pady=(12, 8))
        ttk.Label(dialog, text="新计算机名称").grid(
            row=1, column=0, sticky="w", padx=(12, 8), pady=5
        )
        ttk.Entry(dialog, textvariable=computer_name_var, width=38).grid(
            row=1, column=1, columnspan=2, sticky="ew", padx=(0, 12), pady=5
        )
        ttk.Label(dialog, text="AD 域名称").grid(
            row=2, column=0, sticky="w", padx=(12, 8), pady=5
        )
        ttk.Entry(dialog, textvariable=domain_name_var, width=38).grid(
            row=2, column=1, columnspan=2, sticky="ew", padx=(0, 12), pady=5
        )
        ttk.Label(dialog, text="域账户").grid(
            row=3, column=0, sticky="w", padx=(12, 8), pady=5
        )
        ttk.Entry(dialog, textvariable=username_var, width=38).grid(
            row=3, column=1, columnspan=2, sticky="ew", padx=(0, 12), pady=5
        )
        ttk.Label(dialog, text="密码").grid(
            row=4, column=0, sticky="w", padx=(12, 8), pady=5
        )
        ttk.Entry(dialog, textvariable=password_var, show="*", width=38).grid(
            row=4, column=1, columnspan=2, sticky="ew", padx=(0, 12), pady=5
        )
        ttk.Label(
            dialog,
            text=(
                "域账户可填写 DOMAIN\\user 或 user@domain。账户和密码仅用于本次操作，"
                "不会保存或写入日志；两项留空时使用当前 Windows 凭据。"
                "\n名称或域变更都需要重启生效，本工具不会自动重启。"
            ),
            wraplength=620,
        ).grid(row=5, column=0, columnspan=3, sticky="w", padx=12, pady=(4, 10))

        buttons = ttk.Frame(dialog)
        buttons.grid(row=6, column=0, columnspan=3, sticky="e", padx=12, pady=(0, 12))

        def submit_rename() -> None:
            new_name = computer_name_var.get().strip()
            if new_name.casefold() == current_name.casefold():
                messagebox.showinfo("无需修改", "计算机名称没有变化。", parent=dialog)
                return
            action_description = (
                f"将计算机名称从「{current_name}」改为「{new_name}」。"
            )
            if join_status.is_domain_joined:
                action_description += (
                    f"\n当前计算机已加入「{join_status.name}」，将通过域改名接口同步更新 AD 计算机账户。"
                )
            action_description += "\n操作完成后需要重启。是否继续？"
            if not messagebox.askyesno(
                "确认修改计算机名称",
                action_description,
                parent=dialog,
            ):
                return
            account = username_var.get()
            password = password_var.get()
            password_var.set("")
            self._start_computer_action(
                "rename",
                lambda: rename_computer(new_name, account, password),
                "计算机名称变更已提交；重启后生效。",
                dialog,
                (rename_button, join_button),
            )

        def submit_domain_join() -> None:
            new_name = computer_name_var.get().strip()
            if new_name.casefold() != current_name.casefold():
                messagebox.showwarning(
                    "请先应用计算机名称",
                    "计算机名称尚未生效。请先提交名称变更、重启 Windows，再执行加入 AD 域。",
                    parent=dialog,
                )
                return
            domain_name = domain_name_var.get().strip()
            if not domain_name:
                messagebox.showwarning("缺少域名称", "请输入 AD 域名称。", parent=dialog)
                return
            account = username_var.get()
            password = password_var.get()
            if not messagebox.askyesno(
                "确认加入 AD 域",
                f"将计算机「{current_name}」加入 AD 域「{domain_name}」。\n"
                "此操作会更改 Windows 域成员关系，完成后需要重启。是否继续？",
                parent=dialog,
            ):
                return
            password_var.set("")
            self._start_computer_action(
                "join",
                lambda: join_ad_domain(domain_name, account, password),
                f"已提交加入 AD 域「{domain_name}」；重启后生效。",
                dialog,
                (rename_button, join_button),
            )

        rename_button = ttk.Button(
            buttons, text="修改计算机名称", command=submit_rename
        )
        rename_button.pack(side="left", padx=(0, 8))
        join_button = ttk.Button(buttons, text="加入 AD 域", command=submit_domain_join)
        join_button.pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="关闭", command=dialog.destroy).pack(side="left")
        dialog.grab_set()
        dialog.wait_window()

    def _start_computer_action(
        self,
        action: str,
        operation: Callable[[], object],
        success_message: str,
        dialog: tk.Toplevel,
        action_buttons: tuple[ttk.Button, ...],
    ) -> None:
        if self.busy:
            messagebox.showwarning(
                "任务进行中", "请等待当前任务完成后再继续。", parent=dialog
            )
            return
        self.busy = True
        self.install_button.configure(state="disabled")
        for button in action_buttons:
            button.configure(state="disabled")
        self.status_var.set(
            "正在更改计算机名称..."
            if action == "rename"
            else "正在加入 AD 域..."
        )

        def worker() -> None:
            error = ""
            try:
                operation()
            except ComputerManagementError as exc:
                error = str(exc)
            except OSError as exc:
                error = f"Windows 操作失败：{exc}"
            self.event_queue.put(
                (
                    "computer_action_done",
                    (action, error, success_message, dialog, action_buttons),
                )
            )

        threading.Thread(target=worker, daemon=True).start()

    def _add_compatibility_fields(
        self,
        parent: ttk.LabelFrame,
        start_row: int,
        target_os_var: tk.StringVar,
        target_architecture_var: tk.StringVar,
    ) -> None:
        ttk.Label(parent, text="目標 Windows 版本").grid(
            row=start_row, column=0, sticky="w", padx=(0, 8), pady=4
        )
        os_options = tuple(
            dict.fromkeys(
                (
                    self.system_info.operating_system,
                    "Windows 10",
                    "Windows 11",
                    "Windows Server",
                    "Windows 10/11",
                    "通用 Windows",
                )
            )
        )
        ttk.Combobox(
            parent,
            textvariable=target_os_var,
            values=os_options,
            width=46,
        ).grid(row=start_row, column=1, columnspan=2, sticky="ew", pady=4)
        ttk.Label(parent, text="目標系统架构").grid(
            row=start_row + 1, column=0, sticky="w", padx=(0, 8), pady=4
        )
        ttk.Combobox(
            parent,
            textvariable=target_architecture_var,
            values=ARCHITECTURE_OPTIONS,
            state="readonly",
            width=18,
        ).grid(row=start_row + 1, column=1, sticky="w", pady=4)

    def _create_package_tree(
        self,
        parent: ttk.Frame,
        columns: tuple[str, ...],
    ) -> ttk.Treeview:
        parent.columnconfigure(0, weight=1)
        parent.rowconfigure(0, weight=1)
        tree = ttk.Treeview(
            parent,
            columns=columns,
            show="headings",
            selectmode="extended",
            height=8,
        )
        headings = {
            "name": ("软件", 230),
            "file_name": ("安装包文件", 280),
            "publisher": ("发布者", 190),
            "silent": ("安装方式", 150),
        }
        for column, (heading, width) in headings.items():
            tree.heading(column, text=heading)
            tree.column(
                column,
                width=width,
                minwidth=80,
                stretch=column in {"name", "file_name"},
                anchor="w",
            )
        tree.grid(row=0, column=0, sticky="nsew")
        vertical_scrollbar = ttk.Scrollbar(
            parent, orient="vertical", command=tree.yview
        )
        vertical_scrollbar.grid(row=0, column=1, sticky="ns")
        horizontal_scrollbar = ttk.Scrollbar(
            parent, orient="horizontal", command=tree.xview
        )
        horizontal_scrollbar.grid(row=1, column=0, sticky="ew")
        tree.configure(
            yscrollcommand=vertical_scrollbar.set,
            xscrollcommand=horizontal_scrollbar.set,
        )
        tree.bind("<Button-1>", self._clear_selection_on_blank_click, add="+")
        tree.bind("<Double-1>", self._show_package_details)
        return tree

    def _add_list_buttons(
        self,
        parent: ttk.Frame,
        *,
        row: int = 2,
        include_online_add: bool = False,
        include_offline_import: bool = False,
    ) -> None:
        buttons = ttk.Frame(parent)
        buttons.grid(row=row, column=0, columnspan=2, sticky="w", pady=(6, 0))
        ttk.Button(buttons, text="全选列表", command=self._select_all).pack(
            side="left", padx=(0, 6)
        )
        if include_offline_import:
            ttk.Button(
                buttons,
                text="选择安装包",
                command=self._select_offline_installers,
            ).pack(side="left", padx=(0, 6))
        ttk.Button(
            buttons,
            text="删除选中项目",
            command=self._delete_selected_packages,
        ).pack(side="left", padx=(6, 0))
        if include_online_add:
            ttk.Button(
                buttons,
                text="新增在线软件",
                command=self._show_add_online_dialog,
            ).pack(side="left", padx=(6, 0))

    def _switch_view(self, mode: str) -> None:
        if mode not in {"dashboard", "online", "offline"}:
            raise ValueError(f"Unknown installer view: {mode}")
        self.current_view = mode
        if mode == "dashboard":
            self.dashboard_frame.grid()
            self.online_list_frame.grid_remove()
            self.offline_list_frame.grid_remove()
            self.controls_frame.grid_remove()
        elif mode == "online":
            self.mode_var.set(mode)
            self.dashboard_frame.grid_remove()
            self.offline_list_frame.grid_remove()
            self.online_list_frame.grid()
            self.controls_frame.grid()
        else:
            self.mode_var.set(mode)
            self.dashboard_frame.grid_remove()
            self.online_list_frame.grid_remove()
            self.offline_list_frame.grid()
            self.controls_frame.grid()
        self._refresh_package_lists()

    def _on_offline_tab_changed(self, event: tk.Event) -> None:
        if event.widget is self.offline_notebook:
            self._refresh_package_lists()

    def _open_package_editor(self, package_id: str) -> None:
        package = next(
            (item for item in self.all_packages if item.id == package_id),
            None,
        )
        if package is None:
            messagebox.showwarning(
                "无法编辑安装参数",
                "未找到对应的软件条目。",
                parent=self,
            )
            return

        dialog = tk.Toplevel(self)
        dialog.title(f"编辑安装参数 - {package.name}")
        dialog.transient(self)
        dialog.geometry("760x620")
        dialog.minsize(720, 560)
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(0, weight=1)
        editor = ttk.LabelFrame(dialog, text="安装参数", padding=8)
        editor.grid(row=0, column=0, sticky="nsew", padx=12, pady=12)
        editor.columnconfigure(1, weight=1)

        download_url_var = (
            tk.StringVar(value=package.download_url)
            if package.download_url
            else None
        )
        sha256_var = tk.StringVar(value=package.sha256)
        target_os_var = tk.StringVar(value=package.target_os)
        target_architecture_var = tk.StringVar(
            value=package.target_architecture
        )
        detection_name_var = tk.StringVar(
            value=package.detection_name or package.name
        )
        install_path_var = tk.StringVar(
            value=str(default_install_path(package, self.install_root_directory))
        )
        install_path_arg_var = tk.StringVar(value=default_install_path_arg(package))
        row = 0
        if download_url_var is not None:
            self._add_editor_entry(editor, row, "在线下载 URL", download_url_var)
            row += 1
        self._add_editor_entry(editor, row, "SHA-256（仅离线校验）", sha256_var)
        row += 1
        if download_url_var is not None:
            ttk.Label(
                editor,
                text="在线下载不校验 SHA-256；保存在线设置时会清空该值。",
                wraplength=560,
            ).grid(row=row, column=1, columnspan=2, sticky="w", pady=(0, 3))
            row += 1
        self._add_editor_entry(editor, row, "适用 Windows 版本", target_os_var)
        row += 1
        ttk.Label(editor, text="适用系统架构").grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=3
        )
        ttk.Combobox(
            editor,
            textvariable=target_architecture_var,
            values=ARCHITECTURE_OPTIONS,
            state="readonly",
        ).grid(row=row, column=1, sticky="ew", pady=3)
        row += 1
        self._add_editor_entry(
            editor,
            row,
            "已安装应用匹配名称",
            detection_name_var,
        )
        row += 1
        ttk.Label(
            editor,
            text="用于匹配 Windows 已安装应用中的显示名称；如留空则使用软件名称。",
            wraplength=560,
        ).grid(row=row, column=1, columnspan=2, sticky="w", pady=(0, 3))
        row += 1
        ttk.Label(editor, text="目标安装路径").grid(
            row=row, column=0, sticky="w", padx=(0, 8), pady=3
        )
        ttk.Entry(editor, textvariable=install_path_var).grid(
            row=row, column=1, sticky="ew", pady=3
        )
        ttk.Button(
            editor,
            text="浏览...",
            command=lambda: self._browse_install_path(install_path_var, dialog),
        ).grid(row=row, column=2, padx=(8, 0), pady=3)
        row += 1
        self._add_editor_entry(
            editor,
            row,
            "安装路径参数模板",
            install_path_arg_var,
        )
        row += 1
        ttk.Label(
            editor,
            text='可用 {path} 代表路径；7-Zip 默认 /D="{path}"，NSIS 默认 /D={path}，Inno Setup 默认 /DIR="{path}"。其他安装器请按厂商文档确认。',
            wraplength=560,
        ).grid(row=row, column=1, columnspan=2, sticky="w", pady=(0, 3))
        row += 1
        ttk.Label(editor, text="静默安装参数").grid(
            row=row, column=0, sticky="nw", padx=(0, 8), pady=3
        )
        silent_args_text = ScrolledText(editor, height=5, wrap="none")
        silent_args_text.grid(
            row=row, column=1, columnspan=2, sticky="nsew", pady=3
        )
        silent_args_text.insert("1.0", "\n".join(package.silent_args))
        editor.rowconfigure(row, weight=1)

        buttons = ttk.Frame(dialog)
        buttons.grid(row=1, column=0, sticky="e", padx=12, pady=(0, 12))

        def save() -> None:
            silent_args = tuple(
                line.strip()
                for line in silent_args_text.get("1.0", "end").splitlines()
                if line.strip()
            )
            try:
                update_package_settings(
                    self.manifest_path,
                    package_id,
                    download_url=(
                        download_url_var.get().strip()
                        if download_url_var is not None
                        else package.download_url
                    ),
                    sha256=sha256_var.get().strip(),
                    silent_args=silent_args,
                    install_path=install_path_var.get().strip(),
                    install_path_arg=install_path_arg_var.get().strip(),
                    target_os=target_os_var.get().strip(),
                    target_architecture=target_architecture_var.get(),
                    detection_name=detection_name_var.get().strip(),
                )
            except InstallerError as exc:
                messagebox.showerror("保存参数失败", str(exc), parent=dialog)
                return
            self._load_manifest()
            self._append_log(f"已保存 {package_id} 的安装参数。")
            dialog.destroy()

        ttk.Button(buttons, text="保存", command=save).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="取消", command=dialog.destroy).pack(side="left")
        dialog.grab_set()

    def _file_details(self, file_path: Path) -> tuple[str, str, str]:
        try:
            stat = file_path.stat()
            if not file_path.is_file():
                return "文件不存在", "—", "—"
            modified = datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M:%S")
            size = stat.st_size
            if size < 1024:
                formatted_size = f"{size} B"
            elif size < 1024**2:
                formatted_size = f"{size / 1024:.1f} KB"
            elif size < 1024**3:
                formatted_size = f"{size / 1024**2:.1f} MB"
            else:
                formatted_size = f"{size / 1024**3:.2f} GB"
            return modified, formatted_size, md5_file(file_path)
        except OSError as exc:
            logging.warning("Could not read package metadata for %s: %s", file_path, exc)
            return "读取失败", "读取失败", "读取失败"

    def _refresh_package_lists(self) -> None:
        self.online_packages = [
            package
            for package in self.all_packages
            if package.enabled and package.download_url
        ]
        legacy_offline_directory = self.app_dir / "offline"
        self.offline_packages = [
            package
            for package in self.all_packages
            if package.enabled
            and (
                package.offline_path
                or (
                    not package.download_url
                    and (legacy_offline_directory / package.file_name).is_file()
                )
            )
        ]

        for tree in (
            self.online_tree,
            self.offline_silent_tree,
            self.offline_manual_tree,
        ):
            children = tree.get_children()
            if children:
                tree.delete(*children)
        for package in self.online_packages:
            installed = self.installed_applications.get(package.id)
            self.online_tree.insert(
                "",
                "end",
                iid=package.id,
                values=(
                    package.name,
                    package.file_name,
                    (
                        installed.publisher or "未提供"
                        if installed
                        else "未检测到"
                    ),
                    "支持静默" if package.silent_supported else "未确认",
                ),
            )

        self.offline_silent_packages = [
            package for package in self.offline_packages if package.silent_supported
        ]
        self.offline_manual_packages = [
            package for package in self.offline_packages if not package.silent_supported
        ]
        for package_group, tree in (
            (self.offline_silent_packages, self.offline_silent_tree),
            (self.offline_manual_packages, self.offline_manual_tree),
        ):
            for package in package_group:
                installed = self.installed_applications.get(package.id)
                package_path = (
                    Path(package.offline_path)
                    if package.offline_path
                    else legacy_offline_directory / package.file_name
                )
                tree.insert(
                    "",
                    "end",
                    iid=package.id,
                    values=(
                        package.name,
                        package_path.name,
                        (
                            installed.publisher or "未提供"
                            if installed
                            else "未检测到"
                        ),
                        "支持静默" if package.silent_supported else "手动安装",
                    ),
                )

        active_tree = self._active_package_tree()
        self.install_button.configure(
            state=(
                "normal"
                if self.current_view != "dashboard"
                and active_tree.get_children()
                and not self.busy
                else "disabled"
            )
        )

    def _active_package_tree(self) -> ttk.Treeview:
        if self.mode_var.get() == "online":
            return self.online_tree
        selected_tab = self.offline_notebook.select()
        if selected_tab == str(self.offline_manual_tab):
            return self.offline_manual_tree
        return self.offline_silent_tree

    def _show_package_details(self, event: tk.Event) -> None:
        tree = event.widget
        if tree not in {
            self.online_tree,
            self.offline_silent_tree,
            self.offline_manual_tree,
        }:
            return
        package_id = tree.identify_row(event.y)
        if not package_id:
            return
        package = next(
            (item for item in self.all_packages if item.id == package_id),
            None,
        )
        if package is None:
            return

        if tree is self.online_tree:
            package_path = self.cache_dir / package.file_name
        elif package.offline_path:
            package_path = Path(package.offline_path)
        else:
            package_path = self.app_dir / "offline" / package.file_name
        modified, size, md5 = self._file_details(package_path)
        installed = self.installed_applications.get(package.id)
        configured_install_path = default_install_path(
            package, self.install_root_directory
        )
        configured_install_path_arg = default_install_path_arg(package)
        if configured_install_path_arg:
            target_install_path_details = str(configured_install_path)
            template_details = configured_install_path_arg
        else:
            target_install_path_details = (
                f"安装器默认路径（设置目录 {configured_install_path} "
                "无法传入安装器）"
            )
            template_details = "未配置；将按安装器默认路径安装"
        details = (
            ("软件 ID", package.id),
            ("软件名称", package.name),
            (
                "当前安装状态",
                (
                    f"{installed.display_name}，版本 {installed.version}"
                    if installed
                    else "未检测到已安装记录"
                ),
            ),
            (
                "已安装位置",
                installed.install_location if installed and installed.install_location else "未提供",
            ),
            (
                "已安装注册表架构",
                installed.registry_architecture if installed else "未检测到",
            ),
            (
                "注册表匹配名称",
                package.detection_name or package.name,
            ),
            ("安装包文件名", package.file_name),
            ("安装器类型", package.installer_type),
            ("静默能力", "支持" if package.silent_supported else "未确认，需手动安装"),
            ("适用 Windows 版本", package.target_os),
            ("适用系统架构", package.target_architecture),
            ("下载地址", package.download_url or "无"),
            ("安装包路径", str(package_path)),
            ("文件修改时间", modified),
            ("文件大小", size),
            ("MD5", md5),
            (
                "SHA-256",
                "在线安装不进行 SHA-256 校验"
                if package.download_url
                else package.sha256 or "未配置",
            ),
            ("静默参数", "\n".join(package.silent_args) or "未配置"),
            ("目标安装路径", target_install_path_details),
            ("安装路径参数模板", template_details),
            ("识别说明", package.detection_note or "无"),
        )

        dialog = tk.Toplevel(self)
        dialog.title(f"{package.name} - 详细参数")
        dialog.transient(self)
        dialog.geometry("720x500")
        dialog.columnconfigure(0, weight=1)
        dialog.rowconfigure(0, weight=1)
        text = ScrolledText(dialog, wrap="word", state="normal")
        text.grid(row=0, column=0, sticky="nsew", padx=10, pady=10)
        for label, value in details:
            text.insert("end", f"{label}：\n{value}\n\n")
        text.configure(state="disabled")
        buttons = ttk.Frame(dialog)
        buttons.grid(row=1, column=0, sticky="e", padx=10, pady=(0, 10))
        ttk.Button(
            buttons,
            text="编辑参数",
            command=lambda: self._edit_from_details(dialog, package.id),
        ).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="关闭", command=dialog.destroy).pack(side="left")
        dialog.grab_set()

    def _edit_from_details(self, details_dialog: tk.Toplevel, package_id: str) -> None:
        details_dialog.destroy()
        self._open_package_editor(package_id)

    def _browse_install_path(
        self, path_variable: tk.StringVar, parent: tk.Toplevel
    ) -> None:
        current_path = Path(path_variable.get()).expanduser()
        initial_directory = current_path if current_path.is_dir() else current_path.parent
        if not initial_directory.is_dir():
            initial_directory = Path(r"D:\Program Files")
        if not initial_directory.is_dir():
            initial_directory = Path.home()
        selected_path = filedialog.askdirectory(
            parent=parent,
            title="选择目标安装目录",
            initialdir=str(initial_directory),
        )
        if selected_path:
            path_variable.set(selected_path)

    def _load_manifest(self) -> None:
        self.packages = []
        self.unsupported_packages = []
        self.all_packages = []
        self.installed_applications = {}

        try:
            self.all_packages = load_packages(self.manifest_path)
        except InstallerError as exc:
            self._append_log(f"清单错误：{exc}")
            self.status_var.set("请检查软件清单后重新启动。")
            self.install_button.configure(state="disabled")
            self._refresh_package_lists()
            return

        self.installed_applications = find_installed_applications(self.all_packages)
        self._schedule_compatibility_scan()
        enabled_packages = [
            package for package in self.all_packages if package.enabled
        ]
        self.packages = [package for package in enabled_packages if package.silent_supported]
        self.unsupported_packages = [
            package for package in enabled_packages if not package.silent_supported
        ]
        self._refresh_package_lists()

        if not enabled_packages:
            self._append_log("清单中没有软件。可在在线视图配置软件，或在离线视图选择安装包文件。")
            self.status_var.set(f"当前没有软件：{self.manifest_path}")
            self.install_button.configure(state="disabled")
            return

        self.status_var.set(
            f"在线安装 {len(self.online_packages)} 个；离线安装 {len(self.offline_packages)} 个；"
            f"无法确认静默能力 {len(self.unsupported_packages)} 个。"
        )

    def _schedule_compatibility_scan(self) -> None:
        self.compatibility_scan_generation += 1
        generation = self.compatibility_scan_generation
        packages = tuple(package for package in self.all_packages if package.enabled)
        computer_info = self.system_info

        def scan() -> None:
            incompatible = tuple(
                (package.name, tuple(issues))
                for package in packages
                if (issues := package_compatibility_issues(package, computer_info))
            )
            self.event_queue.put(
                ("compatibility_scan_done", (generation, incompatible))
            )

        threading.Thread(target=scan, daemon=True).start()

    def _append_log(self, text: str) -> None:
        self.log_text.configure(state="normal")
        self.log_text.insert("end", text + "\n")
        self.log_text.see("end")
        self.log_text.configure(state="disabled")

    def _select_all(self) -> None:
        tree = self._active_package_tree()
        children = tree.get_children()
        if children:
            tree.selection_set(children)

    @staticmethod
    def _clear_selection_on_blank_click(event: tk.Event) -> None:
        tree = event.widget
        if not tree.identify_row(event.y):
            selection = tree.selection()
            if selection:
                tree.selection_remove(selection)

    def _selected_packages(self) -> list[Package]:
        if self.mode_var.get() == "online":
            selected_tree = self.online_tree
            packages = self.online_packages
        else:
            selected_tree = self._active_package_tree()
            packages = (
                self.offline_manual_packages
                if selected_tree is self.offline_manual_tree
                else self.offline_silent_packages
            )
        selected_ids = set(selected_tree.selection())
        return [package for package in packages if package.id in selected_ids]

    def _delete_selected_packages(self) -> None:
        if self.busy:
            messagebox.showwarning("任务进行中", "请等待当前任务完成后再删除软件。", parent=self)
            return
        selected = self._selected_packages()
        if not selected:
            messagebox.showwarning("尚未选择软件", "请先选择要删除的软件。", parent=self)
            return
        names = "\n".join(package.name for package in selected)
        if not messagebox.askyesno(
            "确认删除",
            f"从软件清单中删除以下项目？\n\n{names}\n\n不会删除已下载或已选择的安装文件。",
            parent=self,
        ):
            return
        try:
            removed_names = remove_packages(
                self.manifest_path,
                {package.id for package in selected},
            )
        except InstallerError as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)
            return
        self._load_manifest()
        self._append_log(f"已从软件清单删除：{', '.join(removed_names)}。")

    def _start_installation(self) -> None:
        selected = self._selected_packages()
        if not selected:
            messagebox.showwarning("尚未选择软件", "请在当前列表中选择至少一个软件。", parent=self)
            return
        already_installed = [
            (package, self.installed_applications[package.id])
            for package in selected
            if package.id in self.installed_applications
        ]
        if already_installed:
            installed_details = "\n".join(
                f"{package.name}：{application.display_name}，当前版本 "
                f"{application.version}"
                for package, application in already_installed
            )
            if not messagebox.askyesno(
                "检测到已安装软件",
                f"发现以下软件已经安装：\n\n{installed_details}\n\n"
                "是否仍要继续运行所选安装包？",
                parent=self,
            ):
                return

        is_manual = (
            self.mode_var.get() == "offline"
            and self._active_package_tree() is self.offline_manual_tree
        )

        self.busy = True
        self.install_button.configure(state="disabled")
        self.progress.configure(maximum=len(selected), value=0)
        mode = "manual" if is_manual else self.mode_var.get()
        self.active_install_mode = mode
        self.status_var.set("正在启动手动安装程序..." if is_manual else "安装进行中...")
        self._append_log(
            f"开始安装：{len(selected)} 个软件；方式："
            f"{'手动' if is_manual else mode}"
        )

        worker = threading.Thread(
            target=self._run_installations,
            args=(selected, mode),
            daemon=True,
        )
        worker.start()

    def _select_offline_installers(self) -> None:
        try:
            self.offline_source_directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror(
                "离线目录不可用",
                f"无法创建离线包选择目录：{self.offline_source_directory}\n{exc}\n请在“设置”中选择有效目录。",
                parent=self,
            )
            return
        selected_paths = filedialog.askopenfilenames(
            parent=self,
            title="选择当前使用的离线安装包文件",
            initialdir=str(self.offline_source_directory),
            filetypes=[
                ("常见 Windows 安装包", "*.exe *.msi *.msp *.msu *.cab *.msix *.appx *.msixbundle *.appxbundle"),
                ("所有文件", "*.*"),
            ],
        )
        if not selected_paths:
            return

        copy_to_offline_directory = messagebox.askyesno(
            "复制离线安装包",
            f"是否将选中的安装包复制到离线安装包目录？\n\n"
            f"{self.offline_source_directory}\n\n"
            "选择“否”将直接使用所选原路径；不会移动或删除源文件。",
            parent=self,
        )
        registered: list[Package] = []
        failures: list[str] = []
        for selected_path in selected_paths:
            try:
                installer_path = Path(selected_path)
                if copy_to_offline_directory:
                    installer_path = copy_offline_installer(
                        installer_path,
                        self.offline_source_directory,
                    )
                package = register_offline_installer(
                    installer_path,
                    self.manifest_path,
                    target_os=self.system_info.operating_system,
                    target_architecture=self.system_info.architecture,
                )
                registered.append(package)
                logging.info(
                    "Selected offline installer %s as %s (%s; silent=%s)",
                    selected_path,
                    package.id,
                    package.installer_type,
                    package.silent_supported,
                )
            except InstallerError as exc:
                failures.append(str(exc))
                logging.exception("Could not register offline installer %s", selected_path)

        self._load_manifest()
        for package in registered:
            if package.silent_supported:
                self._append_log(
                    f"已选择 {package.name}：识别为 {package.installer_type}，"
                    f"安装包路径：{package.offline_path}。"
                )
            else:
                self._append_log(
                    f"已选择 {package.name}：识别为 {package.installer_type}，"
                    f"静默能力未确认；安装包路径：{package.offline_path}。"
                )
        if registered:
            self._switch_view("offline")
            for tree, supported in (
                (self.offline_silent_tree, True),
                (self.offline_manual_tree, False),
            ):
                ids = tuple(
                    package.id
                    for package in registered
                    if package.silent_supported is supported and tree.exists(package.id)
                )
                if ids:
                    self.offline_notebook.select(
                        self.offline_silent_tab
                        if supported
                        else self.offline_manual_tab
                    )
                    tree.selection_set(ids)
        if failures:
            messagebox.showerror("部分安装包选择失败", "\n".join(failures), parent=self)

    def _run_installations(self, packages: list[Package], mode: str) -> None:
        failures: list[str] = []
        for index, package in enumerate(packages, start=1):
            run_interactively = mode == "manual" or (
                mode == "online" and not package.silent_supported
            )
            requested_install_path = str(
                package.install_path
                or default_install_path(package, self.install_root_directory)
            )
            install_path_arg = default_install_path_arg(package)
            if install_path_arg:
                package = replace(
                    package,
                    install_path=package.install_path or requested_install_path,
                    install_path_arg=install_path_arg,
                )
            else:
                package = replace(package, install_path="", install_path_arg="")
                self.event_queue.put(
                    (
                        "log",
                        f"{package.name} 未配置安装路径参数模板，无法传入目标目录 "
                        f"{requested_install_path}；本次将使用安装器默认路径。",
                    )
                )
            self.event_queue.put(("log", f"[{index}/{len(packages)}] 正在安装 {package.name}..."))
            logging.info("Starting package %s in %s mode", package.id, mode)
            stop_after_failure = False
            try:
                if run_interactively:
                    exit_code = launch_manual_package(
                        package,
                        self.app_dir,
                        self.cache_dir if mode == "online" else None,
                    )
                    if exit_code in {1641, 3010}:
                        self.event_queue.put(
                            ("log", f"{package.name} 安装程序已结束，可能需要重启。")
                        )
                    elif exit_code == 1:
                        self.event_queue.put(
                            (
                                "log",
                                f"{package.name} 安装程序返回代码 1；该代码可能由厂商自定义，"
                                "正在通过注册表确认安装状态。",
                            )
                        )
                    else:
                        self.event_queue.put(
                            ("log", f"{package.name} 安装程序已结束，继续下一个安装包。")
                        )
                else:
                    exit_code = install_package(package, mode, self.app_dir, self.cache_dir)
                    if exit_code in {1641, 3010}:
                        self.event_queue.put(("log", f"{package.name} 安装成功，可能需要重启。"))
                    else:
                        self.event_queue.put(("log", f"{package.name} 安装成功。"))
                    logging.info("Package %s completed with exit code %s", package.id, exit_code)
                registry_error = ""
                try:
                    installed_application = find_installed_applications(
                        [package]
                    ).get(package.id)
                except OSError as exc:
                    installed_application = None
                    registry_error = str(exc)
                    logging.warning(
                        "Could not detect installed location for %s: %s",
                        package.id,
                        exc,
                    )
                if installed_application and installed_application.install_location:
                    install_location = installed_application.install_location
                    location_description = "注册表确认的实际安装目录"
                elif installed_application:
                    install_location = "注册表未提供"
                    location_description = (
                        f"注册表已匹配 {installed_application.display_name}，"
                        "但未提供安装目录"
                    )
                elif registry_error:
                    install_location = "未确认"
                    location_description = f"注册表检测失败：{registry_error}"
                else:
                    install_location = "未检测到"
                    location_description = "注册表未确认实际安装目录"
                self.event_queue.put(
                    (
                        "log",
                        f"{package.name} 安装路径：{install_location} "
                        f"[{location_description}]",
                    )
                )
            except InstallerError as exc:
                failures.append(f"{package.name}: {exc}")
                self.event_queue.put(("log", f"安装失败：{package.name}：{exc}"))
                logging.exception("Package %s failed", package.id)
                stop_after_failure = mode == "manual"
            self.event_queue.put(("progress", index))
            if stop_after_failure:
                self.event_queue.put(
                    ("log", "手动安装流程已停止，避免在无法确认上一个安装程序结束时启动后续项目。")
                )
                break
        self.event_queue.put(("done", failures))

    def _process_events(self) -> None:
        try:
            while True:
                event, payload = self.event_queue.get_nowait()
                if event == "log":
                    self._append_log(str(payload))
                elif event == "progress":
                    self.progress.configure(value=int(payload))
                elif event == "compatibility_scan_done":
                    generation, incompatible = payload
                    if generation != self.compatibility_scan_generation:
                        continue
                    signature = tuple(incompatible)
                    if signature != self.reported_compatibility_signature:
                        self.reported_compatibility_signature = signature
                        if signature:
                            details = "\n".join(
                                f"{name}：{' '.join(issues)}"
                                for name, issues in signature
                            )
                            messagebox.showwarning(
                                "发现不适用于当前系统的软件",
                                "后台检测到以下安装包的目标系统或架构与当前电脑不匹配：\n\n"
                                f"{details}\n\n可在软件详情中编辑适用系统。安装时仍会允许继续。",
                                parent=self,
                            )
                elif event == "online_add_done":
                    package, error, dialog = payload
                    self.busy = False
                    if error:
                        self._refresh_package_lists()
                        if dialog.winfo_exists():
                            messagebox.showerror("在线软件识别失败", error, parent=dialog)
                            dialog.destroy()
                        continue

                    self._load_manifest()
                    self._switch_view("online")
                    self._append_log(
                        f"已识别并添加 {package.name} ({package.file_name})；"
                        f"安装器类型：{package.installer_type}。"
                    )
                    self.status_var.set(f"已添加在线软件：{package.name}")
                    if dialog.winfo_exists():
                        dialog.destroy()
                elif event == "computer_action_done":
                    action, error, success_message, dialog, action_buttons = payload
                    self.busy = False
                    self._refresh_package_lists()
                    if error:
                        self.status_var.set(f"{action} 操作失败。")
                        if dialog.winfo_exists():
                            for button in action_buttons:
                                button.configure(state="normal")
                            messagebox.showerror(
                                "计算机设置失败", error, parent=dialog
                            )
                        continue

                    self._append_log(success_message)
                    self.status_var.set(success_message)
                    if dialog.winfo_exists():
                        messagebox.showinfo(
                            "计算机设置已提交",
                            success_message,
                            parent=dialog,
                        )
                        dialog.destroy()
                elif event == "uninstall_done":
                    application, error, exit_code = payload
                    self.busy = False
                    self._load_manifest()
                    self._refresh_software_manager()
                    if error:
                        self.status_var.set(
                            f"卸载 {application.display_name} 失败。"
                        )
                        messagebox.showerror(
                            "软件卸载失败",
                            error,
                            parent=self.software_manager_window or self,
                        )
                    elif exit_code in {0, 1641, 3010, 1605, 1614}:
                        reboot_note = (
                            "\n卸载程序要求重启 Windows。"
                            if exit_code in {1641, 3010}
                            else ""
                        )
                        completion_note = (
                            "卸载程序已结束。"
                            if exit_code in {0, 1641, 3010}
                            else "卸载程序报告软件已不存在。"
                        )
                        self.status_var.set(
                            f"{application.display_name}：{completion_note.strip()}"
                        )
                        self._append_log(
                            f"{application.display_name}：{completion_note.strip()}"
                            f"{reboot_note}"
                        )
                        messagebox.showinfo(
                            "卸载程序已结束",
                            f"{application.display_name}：{completion_note}{reboot_note}",
                            parent=self.software_manager_window or self,
                        )
                    else:
                        messagebox.showerror(
                            "软件卸载失败",
                            f"{application.display_name} 的卸载程序退出代码：{exit_code}",
                            parent=self.software_manager_window or self,
                        )
                elif event == "done":
                    failures = payload
                    self.busy = False
                    self._load_manifest()
                    self._refresh_software_manager()
                    if failures:
                        self.status_var.set(f"安装结束，{len(failures)} 个软件失败。")
                        self._append_log("安装结束：存在失败项，请查看日志。")
                        messagebox.showerror(
                            "安装完成（有失败项）",
                            "\n".join(failures),
                            parent=self,
                        )
                    elif self.active_install_mode == "manual":
                        self.status_var.set("所有手动安装程序均已结束。")
                        self._append_log("所有手动安装程序均已结束。")
                        messagebox.showinfo(
                            "手动安装程序已结束",
                            "所选手动安装程序均已结束；每个程序结束后才启动下一个。",
                            parent=self,
                        )
                    else:
                        self.status_var.set("所有选中的软件均已完成安装。")
                        self._append_log("所有选中的软件均已完成安装。")
                        messagebox.showinfo("安装完成", "所有选中的软件均已完成安装。", parent=self)
        except queue.Empty:
            pass
        self.after(100, self._process_events)

    def _open_software_manager(self) -> None:
        if self.software_manager_window is not None:
            if self.software_manager_window.winfo_exists():
                self.software_manager_window.lift()
                self.software_manager_window.focus_force()
                return

        manager = tk.Toplevel(self)
        self.software_manager_window = manager
        manager.title("已安装软件管理")
        manager.geometry("1040x620")
        manager.minsize(800, 480)
        manager.columnconfigure(0, weight=1)
        manager.rowconfigure(1, weight=1)
        self.software_manager_search_var = tk.StringVar()
        self.software_manager_status_var = tk.StringVar()

        search_frame = ttk.Frame(manager, padding=(12, 12, 12, 6))
        search_frame.grid(row=0, column=0, sticky="ew")
        search_frame.columnconfigure(1, weight=1)
        ttk.Label(search_frame, text="搜索软件").grid(
            row=0, column=0, sticky="w", padx=(0, 8)
        )
        search_entry = ttk.Entry(
            search_frame, textvariable=self.software_manager_search_var
        )
        search_entry.grid(row=0, column=1, sticky="ew")

        def on_search_change(*args: object) -> None:
            _ = args
            self._populate_software_manager()

        self.software_manager_search_var.trace_add(
            "write", on_search_change
        )
        self.software_refresh_button = ttk.Button(
            search_frame,
            text="刷新",
            command=self._refresh_software_manager,
        )
        self.software_refresh_button.grid(row=0, column=2, padx=(8, 0))

        table_frame = ttk.Frame(manager, padding=(12, 0, 12, 6))
        table_frame.grid(row=1, column=0, sticky="nsew")
        table_frame.columnconfigure(0, weight=1)
        table_frame.rowconfigure(0, weight=1)
        columns = ("name", "version", "publisher", "architecture", "location")
        tree = ttk.Treeview(
            table_frame,
            columns=columns,
            show="headings",
            selectmode="browse",
        )
        self.software_manager_tree = tree
        for column, heading, width in (
            ("name", "软件名称", 240),
            ("version", "版本", 110),
            ("publisher", "发布者", 180),
            ("architecture", "注册表架构", 120),
            ("location", "安装位置", 320),
        ):
            tree.heading(column, text=heading)
            tree.column(
                column,
                width=width,
                minwidth=80,
                stretch=column in {"name", "location"},
                anchor="w",
            )
        tree.grid(row=0, column=0, sticky="nsew")
        scrollbar = ttk.Scrollbar(
            table_frame, orient="vertical", command=tree.yview
        )
        scrollbar.grid(row=0, column=1, sticky="ns")
        tree.configure(yscrollcommand=scrollbar.set)

        def on_software_selection(_event: tk.Event) -> None:
            _ = _event
            self._update_software_manager_buttons()

        tree.bind("<<TreeviewSelect>>", on_software_selection)
        tree.bind("<Button-1>", self._clear_selection_on_blank_click, add="+")

        buttons = ttk.Frame(manager, padding=(12, 0, 12, 6))
        buttons.grid(row=2, column=0, sticky="ew")
        self.software_uninstall_button = ttk.Button(
            buttons,
            text="卸载选中软件...",
            command=self._uninstall_selected_software,
            state="disabled",
        )
        self.software_uninstall_button.pack(side="left", padx=(0, 8))
        self.software_update_button = ttk.Button(
            buttons,
            text="覆盖更新...",
            command=self._choose_software_update_source,
            state="disabled",
        )
        self.software_update_button.pack(side="left")
        ttk.Label(
            manager,
            textvariable=self.software_manager_status_var,
            anchor="w",
        ).grid(row=3, column=0, sticky="ew", padx=12, pady=(0, 10))
        manager.protocol("WM_DELETE_WINDOW", self._close_software_manager)
        self._refresh_software_manager()
        search_entry.focus_set()

    def _close_software_manager(self) -> None:
        manager = self.software_manager_window
        self.software_manager_window = None
        self.software_manager_tree = None
        self.software_manager_rows.clear()
        self.software_uninstall_button = None
        self.software_update_button = None
        self.software_refresh_button = None
        if manager is not None and manager.winfo_exists():
            manager.destroy()

    def _refresh_software_manager(self) -> None:
        manager = self.software_manager_window
        if manager is None or not manager.winfo_exists():
            return
        try:
            self.installed_software = list_installed_applications()
        except OSError as exc:
            logging.exception("Could not enumerate installed applications")
            self.software_manager_status_var.set(f"读取已安装软件失败：{exc}")
            messagebox.showerror("读取已安装软件失败", str(exc), parent=manager)
            return
        self._populate_software_manager()

    def _populate_software_manager(self) -> None:
        tree = self.software_manager_tree
        manager = self.software_manager_window
        if tree is None or manager is None or not manager.winfo_exists():
            return
        children = tree.get_children()
        if children:
            tree.delete(*children)
        self.software_manager_rows.clear()
        query = self.software_manager_search_var.get().strip().casefold()
        matches = [
            application
            for application in self.installed_software
            if not query
            or query
            in " ".join(
                (
                    application.display_name,
                    application.version,
                    application.publisher,
                    application.install_location,
                    application.registry_architecture,
                )
            ).casefold()
        ]
        for index, application in enumerate(matches):
            row_id = f"installed-{index}"
            self.software_manager_rows[row_id] = application
            tree.insert(
                "",
                "end",
                iid=row_id,
                values=(
                    application.display_name,
                    application.version,
                    application.publisher or "未提供",
                    application.registry_architecture,
                    application.install_location or "未提供",
                ),
            )
        self.software_manager_status_var.set(
            f"显示 {len(matches)} / {len(self.installed_software)} 个已安装软件"
        )
        self._update_software_manager_buttons()

    def _selected_managed_software(self) -> InstalledApplication | None:
        tree = self.software_manager_tree
        if tree is None:
            return None
        selection = tree.selection()
        if not selection:
            return None
        return self.software_manager_rows.get(selection[0])

    def _update_software_manager_buttons(self) -> None:
        application = self._selected_managed_software()
        enabled = not self.busy
        if self.software_uninstall_button is not None:
            self.software_uninstall_button.configure(
                state=(
                    "normal"
                    if enabled
                    and application is not None
                    and (
                        application.uninstall_string
                        or application.quiet_uninstall_string
                    )
                    else "disabled"
                )
            )
        if self.software_update_button is not None:
            self.software_update_button.configure(
                state="normal" if enabled and application is not None else "disabled"
            )
        if self.software_refresh_button is not None:
            self.software_refresh_button.configure(
                state="normal" if enabled else "disabled"
            )

    def _uninstall_selected_software(self) -> None:
        if self.busy:
            messagebox.showwarning(
                "任务进行中", "请等待当前任务完成后再卸载软件。", parent=self
            )
            return
        application = self._selected_managed_software()
        if application is None:
            messagebox.showwarning(
                "尚未选择软件", "请选择要卸载的软件。", parent=self
            )
            return
        if not (application.uninstall_string or application.quiet_uninstall_string):
            messagebox.showwarning(
                "无法卸载",
                f"{application.display_name} 没有注册可用的卸载命令。",
                parent=self.software_manager_window or self,
            )
            return
        uninstall_mode = (
            "常规卸载程序"
            if application.uninstall_string
            else "仅有静默卸载命令"
        )
        if not messagebox.askyesno(
            "确认卸载软件",
            f"将运行 Windows 为以下软件登记的卸载程序：\n\n"
            f"{application.display_name} {application.version}\n"
            f"发布者：{application.publisher or '未提供'}\n"
            f"方式：{uninstall_mode}\n\n是否继续？",
            parent=self.software_manager_window or self,
        ):
            return

        self.busy = True
        self.install_button.configure(state="disabled")
        self._update_software_manager_buttons()
        self.status_var.set(f"正在卸载 {application.display_name}...")

        def worker() -> None:
            error = ""
            exit_code = -1
            try:
                exit_code = uninstall_application(application)
            except InstallerError as exc:
                error = str(exc)
            except OSError as exc:
                error = f"启动卸载程序失败：{exc}"
            self.event_queue.put(
                ("uninstall_done", (application, error, exit_code))
            )

        threading.Thread(target=worker, daemon=True).start()

    def _choose_software_update_source(self) -> None:
        application = self._selected_managed_software()
        if application is None:
            messagebox.showwarning(
                "尚未选择软件", "请选择要覆盖更新的软件。", parent=self
            )
            return
        if self.busy:
            messagebox.showwarning(
                "任务进行中", "请等待当前任务完成后再更新软件。", parent=self
            )
            return

        matching_packages = []
        for package in self.all_packages:
            installed = self.installed_applications.get(package.id)
            if (
                not package.enabled
                or installed is None
                or installed.display_name.casefold()
                != application.display_name.casefold()
                or installed.version != application.version
                or installed.install_location.casefold()
                != application.install_location.casefold()
            ):
                continue
            if package.download_url:
                matching_packages.append(package)
            elif package.offline_path and Path(package.offline_path).is_file():
                matching_packages.append(package)
            elif (self.app_dir / "offline" / package.file_name).is_file():
                matching_packages.append(package)

        dialog = tk.Toplevel(self.software_manager_window or self)
        dialog.title(f"覆盖更新 - {application.display_name}")
        dialog.transient(self.software_manager_window or self)
        dialog.resizable(False, False)
        ttk.Label(
            dialog,
            text=(
                f"当前版本：{application.version}\n"
                "选择已登记的软件包，或浏览一个新的本地安装包。"
            ),
            justify="left",
        ).grid(row=0, column=0, columnspan=2, sticky="w", padx=12, pady=12)
        ttk.Button(
            dialog,
            text="从现有软件清单选择...",
            command=lambda: self._open_catalog_update_picker(
                application, matching_packages, dialog
            ),
            state="normal" if matching_packages else "disabled",
        ).grid(row=1, column=0, sticky="ew", padx=(12, 6), pady=(0, 12))
        ttk.Button(
            dialog,
            text="选择本地安装包...",
            command=lambda: self._import_update_installer(application, dialog),
        ).grid(row=1, column=1, sticky="ew", padx=(6, 12), pady=(0, 12))
        ttk.Button(dialog, text="取消", command=dialog.destroy).grid(
            row=2, column=0, columnspan=2, sticky="e", padx=12, pady=(0, 12)
        )
        dialog.grab_set()

    def _open_catalog_update_picker(
        self,
        application: InstalledApplication,
        packages: list[Package],
        source_dialog: tk.Toplevel,
    ) -> None:
        picker = tk.Toplevel(self.software_manager_window or self)
        picker.title(f"选择更新包 - {application.display_name}")
        picker.transient(self.software_manager_window or self)
        picker.geometry("720x360")
        picker.columnconfigure(0, weight=1)
        picker.rowconfigure(0, weight=1)
        tree = ttk.Treeview(
            picker,
            columns=("name", "file_name", "mode"),
            show="headings",
            selectmode="browse",
        )
        for column, heading, width in (
            ("name", "软件包", 240),
            ("file_name", "安装包文件", 300),
            ("mode", "来源", 100),
        ):
            tree.heading(column, text=heading)
            tree.column(column, width=width, anchor="w")
        tree.grid(row=0, column=0, sticky="nsew", padx=(12, 0), pady=12)
        scrollbar = ttk.Scrollbar(picker, orient="vertical", command=tree.yview)
        scrollbar.grid(row=0, column=1, sticky="ns", padx=(0, 12), pady=12)
        tree.configure(yscrollcommand=scrollbar.set)
        package_by_id = {package.id: package for package in packages}
        for package in packages:
            tree.insert(
                "",
                "end",
                iid=package.id,
                values=(
                    package.name,
                    package.file_name,
                    "在线" if package.download_url else "离线",
                ),
            )

        def start_selected_update() -> None:
            selection = tree.selection()
            if not selection:
                messagebox.showwarning(
                    "尚未选择安装包", "请选择用于更新的软件包。", parent=picker
                )
                return
            package = package_by_id[selection[0]]
            mode = (
                "online"
                if package.download_url
                else "offline"
                if package.silent_supported
                else "manual"
            )
            if self._start_software_update(package, application, mode, picker):
                source_dialog.destroy()
                picker.destroy()

        buttons = ttk.Frame(picker)
        buttons.grid(row=1, column=0, columnspan=2, sticky="e", padx=12, pady=(0, 12))
        ttk.Button(
            buttons,
            text="使用所选包更新...",
            command=start_selected_update,
        ).pack(side="left", padx=(0, 8))
        ttk.Button(buttons, text="取消", command=picker.destroy).pack(side="left")

        def on_package_double_click(_event: tk.Event) -> None:
            _ = _event
            start_selected_update()

        tree.bind("<Double-1>", on_package_double_click)
        picker.grab_set()

    def _import_update_installer(
        self, application: InstalledApplication, source_dialog: tk.Toplevel
    ) -> None:
        selected_path = filedialog.askopenfilename(
            parent=source_dialog,
            title=f"选择用于更新 {application.display_name} 的安装包",
            filetypes=[
                (
                    "Windows 安装包",
                    "*.exe *.msi *.msp *.msu *.cab *.msix *.appx *.msixbundle *.appxbundle",
                ),
                ("所有文件", "*.*"),
            ],
        )
        if not selected_path:
            return
        try:
            self.offline_source_directory.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            messagebox.showerror(
                "离线目录不可用",
                f"无法创建离线安装包目录：{self.offline_source_directory}\n{exc}",
                parent=source_dialog,
            )
            return
        copy_choice = messagebox.askyesnocancel(
            "复制更新安装包",
            f"是否将安装包复制到离线安装包目录？\n\n"
            f"{self.offline_source_directory}\n\n"
            "选择“否”将使用原路径；不会移动或删除源文件。",
            parent=source_dialog,
        )
        if copy_choice is None:
            return
        try:
            installer_path = Path(selected_path)
            if copy_choice:
                installer_path = copy_offline_installer(
                    installer_path, self.offline_source_directory
                )
            package = register_offline_installer(
                installer_path,
                self.manifest_path,
                target_os=self.system_info.operating_system,
                target_architecture=self.system_info.architecture,
                detection_name=application.display_name,
            )
        except (InstallerError, OSError) as exc:
            messagebox.showerror(
                "更新安装包导入失败", str(exc), parent=source_dialog
            )
            return

        self._load_manifest()
        package = next(
            (item for item in self.all_packages if item.id == package.id),
            None,
        )
        if package is None:
            messagebox.showerror(
                "更新安装包导入失败",
                "安装包已处理，但无法从软件清单中重新载入。",
                parent=source_dialog,
            )
            return
        mode = "offline" if package.silent_supported else "manual"
        if self._start_software_update(package, application, mode, source_dialog):
            source_dialog.destroy()

    def _start_software_update(
        self,
        package: Package,
        application: InstalledApplication,
        mode: str,
        parent: tk.Misc,
    ) -> bool:
        confirmation = (
            f"将使用「{package.name}」安装包对「{application.display_name}」"
            f"（当前版本 {application.version}）执行覆盖安装。\n\n"
            "此操作不会先卸载现有软件；最终升级、修复或降级行为由安装程序决定。"
            "\n确认安装包来源可信后继续。是否继续？"
        )
        if not messagebox.askyesno(
            "确认覆盖更新",
            confirmation,
            parent=parent,
        ):
            return False

        self.busy = True
        self.install_button.configure(state="disabled")
        self.progress.configure(maximum=1, value=0)
        self.active_install_mode = mode
        self.status_var.set(f"正在覆盖更新 {application.display_name}...")
        self._append_log(
            f"开始覆盖更新 {application.display_name}，使用安装包 {package.file_name}。"
        )
        self._update_software_manager_buttons()
        threading.Thread(
            target=self._run_installations,
            args=([package], mode),
            daemon=True,
        ).start()
        return True

    def _open_manifest(self) -> None:
        try:
            if not self.manifest_path.is_file():
                raise OSError(f"找不到清单文件：{self.manifest_path}")
            os.startfile(self.manifest_path)
        except OSError as exc:
            messagebox.showerror("无法打开清单", str(exc), parent=self)

def main() -> int:
    if not is_administrator():
        if relaunch_as_administrator():
            return 0
        ctypes.windll.user32.MessageBoxW(
            None,
            "安装软件需要管理员权限。请在 UAC 提示中允许本程序运行。",
            APP_NAME,
            0x10,
        )
        return 1

    app = InstallerApp()
    app.mainloop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
