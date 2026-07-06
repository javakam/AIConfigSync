import json
import os
import queue
import re
import shutil
import subprocess
import threading
import time
import webbrowser
import zipfile
from datetime import datetime
from pathlib import Path, PurePosixPath
from tkinter import BOTH, END, LEFT, RIGHT, VERTICAL, X, BooleanVar, StringVar, Tk, filedialog, messagebox
from tkinter import ttk
from tkinter.scrolledtext import ScrolledText
from urllib.parse import urlparse


APP_TITLE = "AIConfigSync"
DEFAULT_REPO_URL = ""
WINDOW_WIDTH = 1360
WINDOW_HEIGHT = 900
MIN_WINDOW_WIDTH = 1200
MIN_WINDOW_HEIGHT = 800
TOOL_INSTALLERS = {
    "git": ("Git", "Git.Git"),
    "chezmoi": ("chezmoi", "twpayne.chezmoi"),
}
WINGET_AGREEMENT_FLAGS = ["--accept-package-agreements", "--accept-source-agreements"]
WINGET_SOURCE_FLAGS = ["--accept-source-agreements"]
MCP_COMMON_TEXT = """[mcp_servers.memory]
type = "stdio"
command = "cmd"
args = ["/c", "npx", "-y", "@modelcontextprotocol/server-memory"]

[mcp_servers.fetch]
type = "stdio"
command = "uvx"
args = ["mcp-server-fetch"]

[mcp_servers.server-filesystem]
type = "stdio"
command = "npx"
args = ["-y", "@modelcontextprotocol/server-filesystem", "${workspaceFolder}"]
"""

SECRET_LINE_PATTERN = re.compile(
    r"(token|api[_-]?key|secret|password|passwd|bearer|auth|credential|private[_-]?key)",
    re.IGNORECASE,
)
SECRET_VALUE_PATTERN = re.compile(r"^(\s*[\"']?[^\"':=]+[\"']?\s*[:=]\s*)(.*?)(\s*,?\s*)$")
SANITIZABLE_SUFFIXES = {".cfg", ".conf", ".env", ".ini", ".json", ".toml", ".yaml", ".yml"}


class AIConfigSyncApp:
    def __init__(self, root: Tk) -> None:
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry(f"{WINDOW_WIDTH}x{WINDOW_HEIGHT}")
        self.root.minsize(MIN_WINDOW_WIDTH, MIN_WINDOW_HEIGHT)

        self.user_profile = Path(os.environ.get("USERPROFILE", str(Path.home())))
        self.codex_home = self.user_profile / ".codex"
        self.cc_switch_home = self.user_profile / ".cc-switch"
        self.backup_dir = self.user_profile / "AIConfigSync" / "backups"
        settings = self.load_app_settings()
        self.repo_history = self.repo_history_from_settings(settings)
        self.repo_url = StringVar(value=str(settings.get("last_repo_url") or DEFAULT_REPO_URL))
        self.commit_message = StringVar(value="update agent config")
        self.include_sessions_var = BooleanVar(value=False)
        self.install_status_var = StringVar(value="")
        self.deploy_guide_var = StringVar(value="")
        self.task_status_var = StringVar(value="就绪")
        self.status_vars: dict[str, StringVar] = {}
        self.action_buttons: dict[str, ttk.Button] = {}
        self.command_running = False
        self.status_refresh_running = False
        self.last_deploy_context: dict[str, object] = {}

        self.build_ui()
        self.refresh_status()

    def build_ui(self) -> None:
        root_frame = ttk.Frame(self.root, padding=12)
        root_frame.pack(fill=BOTH, expand=True)

        header = ttk.Frame(root_frame)
        header.pack(fill=X)

        ttk.Label(header, text="Gitee 仓库").pack(side=LEFT)
        repo_entry = ttk.Combobox(header, textvariable=self.repo_url, values=self.repo_history)
        self.repo_entry = repo_entry
        repo_entry.pack(side=LEFT, fill=X, expand=True, padx=(8, 8))
        repo_entry.bind("<<ComboboxSelected>>", lambda _event: self.save_current_repo_url())
        repo_entry.bind("<Return>", lambda _event: self.save_current_repo_url())
        ttk.Button(header, text="保存仓库", command=self.save_current_repo_url).pack(side=LEFT, padx=(0, 8))
        ttk.Button(header, text="删除记录", command=self.delete_current_repo_url).pack(side=LEFT, padx=(0, 8))
        ttk.Button(header, text="刷新状态", command=self.refresh_status).pack(side=LEFT)

        hint = ttk.Label(
            root_frame,
            text="定位：管理 Codex / ccswitch 的安全配置同步，不同步 auth、sqlite、完整 config.toml。",
            foreground="#555555",
        )
        hint.pack(fill=X, pady=(8, 10))

        main_pane = ttk.PanedWindow(root_frame, orient=VERTICAL)
        main_pane.pack(fill=BOTH, expand=True)

        notebook_frame = ttk.Frame(main_pane)
        log_frame = ttk.Frame(main_pane)
        main_pane.add(notebook_frame, weight=4)
        main_pane.add(log_frame, weight=1)

        notebook = ttk.Notebook(notebook_frame)
        notebook.pack(fill=BOTH, expand=True)

        self.dashboard_tab = ttk.Frame(notebook, padding=10)
        self.actions_tab = ttk.Frame(notebook, padding=10)
        self.backup_tab = ttk.Frame(notebook, padding=10)

        notebook.add(self.dashboard_tab, text="环境状态")
        notebook.add(self.actions_tab, text="一键操作")
        notebook.add(self.backup_tab, text="本地备份")

        self.build_dashboard_tab()
        self.build_actions_tab()
        self.build_backup_tab()
        self.build_log_panel(log_frame)

    def app_settings_path(self) -> Path:
        return self.user_profile / "AIConfigSync" / "settings.json"

    def load_app_settings(self) -> dict[str, object]:
        path = self.app_settings_path()
        if not path.exists():
            return {"last_repo_url": DEFAULT_REPO_URL, "repo_history": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return {"last_repo_url": DEFAULT_REPO_URL, "repo_history": []}
        if not isinstance(data, dict):
            return {"last_repo_url": DEFAULT_REPO_URL, "repo_history": []}
        return {
            "last_repo_url": str(data.get("last_repo_url") or DEFAULT_REPO_URL).strip(),
            "repo_history": self.normalize_repo_history(data.get("repo_history", [])),
        }

    def save_app_settings(self, settings: dict[str, object]) -> None:
        path = self.app_settings_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        data = {
            "last_repo_url": str(settings.get("last_repo_url") or "").strip(),
            "repo_history": self.normalize_repo_history(settings.get("repo_history", [])),
        }
        path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")

    def normalize_repo_history(self, value: object) -> list[str]:
        if not isinstance(value, list):
            return []
        history = []
        seen_keys = set()
        for item in value:
            repo = str(item).strip()
            if not repo:
                continue
            key = self.repo_identity_key(repo)
            if key in seen_keys:
                continue
            seen_keys.add(key)
            history.append(repo)
        return history[:10]

    def repo_history_from_settings(self, settings: dict[str, object]) -> list[str]:
        history = self.normalize_repo_history(settings.get("repo_history", []))
        last_repo = str(settings.get("last_repo_url") or "").strip()
        if last_repo:
            last_key = self.repo_identity_key(last_repo)
            history = [last_repo, *[repo for repo in history if self.repo_identity_key(repo) != last_key]]
        return history[:10]

    def remember_repo_url(self, repo: str) -> None:
        normalized = repo.strip()
        if not normalized:
            return
        normalized_key = self.repo_identity_key(normalized)
        history = [normalized, *[item for item in getattr(self, "repo_history", []) if self.repo_identity_key(item) != normalized_key]][:10]
        self.repo_history = history
        self.save_app_settings({"last_repo_url": normalized, "repo_history": history})
        self.refresh_repo_history_values()

    def remove_repo_url(self, repo: str) -> None:
        normalized = repo.strip()
        current_history = getattr(self, "repo_history", None)
        if current_history is None:
            current_history = self.repo_history_from_settings(self.load_app_settings())
        normalized_key = self.repo_identity_key(normalized)
        history = [item for item in current_history if self.repo_identity_key(item) != normalized_key]
        self.repo_history = history
        self.save_app_settings({"last_repo_url": history[0] if history else "", "repo_history": history})
        self.refresh_repo_history_values()

    def refresh_repo_history_values(self) -> None:
        if hasattr(self, "repo_entry"):
            values = list(self.repo_history)
            self.post_to_ui(lambda values=values: self.repo_entry.configure(values=values))

    def save_current_repo_url(self) -> None:
        repo = self.repo_url.get().strip()
        if not repo:
            messagebox.showwarning(APP_TITLE, "请先填写仓库 clone 地址。")
            return
        self.repo_url.set(repo)
        self.remember_repo_url(repo)
        self.task_status_var.set("已保存仓库地址")
        self.refresh_status()

    def delete_current_repo_url(self) -> None:
        repo = self.repo_url.get().strip()
        if not repo:
            return
        self.remove_repo_url(repo)
        next_repo = self.repo_history[0] if self.repo_history else ""
        self.repo_url.set(next_repo)
        self.task_status_var.set("已删除仓库地址记录")
        self.refresh_status()

    def build_dashboard_tab(self) -> None:
        columns = ("item", "value")
        self.status_tree = ttk.Treeview(self.dashboard_tab, columns=columns, show="headings", height=13)
        self.status_tree.heading("item", text="项目")
        self.status_tree.heading("value", text="当前状态")
        self.status_tree.column("item", width=220, anchor="w")
        self.status_tree.column("value", width=760, anchor="w")
        self.status_tree.pack(fill=BOTH, expand=True)

        button_row = ttk.Frame(self.dashboard_tab)
        button_row.pack(fill=X, pady=(10, 0))
        ttk.Button(button_row, text="打开 .codex", command=lambda: self.open_path(self.codex_home)).pack(side=LEFT)
        ttk.Button(button_row, text="打开 .cc-switch", command=lambda: self.open_path(self.cc_switch_home)).pack(side=LEFT, padx=(8, 0))
        ttk.Button(button_row, text="打开 chezmoi 源仓库", command=self.open_chezmoi_source).pack(side=LEFT, padx=(8, 0))
        ttk.Button(button_row, text="打开备份目录", command=lambda: self.open_path(self.backup_dir)).pack(side=LEFT, padx=(8, 0))
        ttk.Button(button_row, text="复制环境状态", command=lambda: self.copy_tree(self.status_tree, "环境状态")).pack(side=LEFT, padx=(8, 0))

        warn = ttk.Label(
            self.dashboard_tab,
            text="红线：不要把 .codex/auth.json、*.sqlite*、plugins/cache、完整 config.toml 放进同步仓库。",
            foreground="#9a5b00",
        )
        warn.pack(fill=X, pady=(10, 0))

    def build_actions_tab(self) -> None:
        intro = ttk.Label(
            self.actions_tab,
            text="按顺序用：确认工具状态，测试仓库访问，初始化仓库，纳入默认配置。日常只需要“拉取并应用”和“采集并推送”。",
            foreground="#555555",
        )
        intro.pack(fill=X, pady=(0, 10))

        body = ttk.Frame(self.actions_tab)
        body.pack(fill=BOTH, expand=True)
        body.columnconfigure(0, weight=1, uniform="actions")
        body.columnconfigure(1, weight=1, uniform="actions")
        body.rowconfigure(0, weight=1)

        left_col = ttk.Frame(body)
        left_col.grid(row=0, column=0, sticky="nsew", padx=(0, 6))
        left_col.rowconfigure(0, weight=1)
        left_col.columnconfigure(0, weight=1)

        right_col = ttk.Frame(body)
        right_col.grid(row=0, column=1, sticky="nsew", padx=(6, 0))
        right_col.columnconfigure(0, weight=1)

        status_box = ttk.LabelFrame(left_col, text="部署状态", padding=8)
        status_box.grid(row=0, column=0, sticky="nsew")
        status_box.rowconfigure(0, weight=1)
        status_box.columnconfigure(0, weight=1)
        self.deploy_tree = ttk.Treeview(status_box, columns=("step", "status", "detail"), show="headings", height=7)
        self.deploy_tree.heading("step", text="步骤")
        self.deploy_tree.heading("status", text="状态")
        self.deploy_tree.heading("detail", text="说明")
        self.deploy_tree.column("step", width=110, anchor="w")
        self.deploy_tree.column("status", width=70, anchor="center")
        self.deploy_tree.column("detail", width=300, anchor="w")
        self.deploy_tree.grid(row=0, column=0, sticky="nsew")
        status_button_row = ttk.Frame(status_box)
        status_button_row.grid(row=1, column=0, sticky="ew", pady=(6, 0))
        ttk.Button(status_button_row, text="刷新诊断", command=self.refresh_status).pack(side=LEFT)
        ttk.Button(status_button_row, text="复制部署状态", command=lambda: self.copy_tree(self.deploy_tree, "部署状态")).pack(
            side=LEFT, padx=(8, 0)
        )

        guide_box = ttk.LabelFrame(left_col, text="当前提示", padding=8)
        guide_box.grid(row=1, column=0, sticky="ew", pady=(8, 0))
        self.install_status_label = ttk.Label(guide_box, textvariable=self.install_status_var, wraplength=620, foreground="#555555")
        self.install_status_label.pack(fill=X)
        self.deploy_guide_label = ttk.Label(guide_box, textvariable=self.deploy_guide_var, wraplength=620, foreground="#744b00")
        self.deploy_guide_label.pack(fill=X, pady=(4, 0))
        ttk.Button(guide_box, text="复制当前提示", command=self.copy_deploy_guidance).pack(anchor="w", pady=(6, 0))

        install_box = ttk.LabelFrame(right_col, text="工具和仓库访问", padding=8)
        install_box.grid(row=0, column=0, sticky="ew", pady=(0, 4))
        self.grid_action_buttons(
            install_box,
            [
                ("install_missing", "自检修复工具", self.repair_tools),
                ("install_git", "安装 Git", lambda: self.install_tools(["git"], "安装 Git")),
                ("install_chezmoi", "安装 chezmoi", lambda: self.install_tools(["chezmoi"], "安装 chezmoi")),
                ("clean_cache", "清理缓存", self.clean_install_cache),
                ("test_repo", "测试仓库", self.test_repo_access),
                ("test_ssh", "测试 SSH", self.test_gitee_ssh),
                ("generate_ssh_key", "生成公钥", self.generate_ssh_key),
                ("copy_ssh_key", "复制公钥", self.copy_ssh_public_key),
                ("open_ssh_key", "打开公钥", self.open_ssh_public_key),
                ("open_gitee_ssh_settings", "Gitee SSH", self.open_gitee_ssh_settings),
            ],
            columns=4,
        )

        init_box = ttk.LabelFrame(right_col, text="主力电脑初始化", padding=8)
        init_box.grid(row=1, column=0, sticky="ew", pady=(0, 4))
        self.grid_action_buttons(
            init_box,
            [
                ("init_chezmoi", "初始化/绑定", self.init_chezmoi),
                ("create_mcp", "创建 MCP", self.create_mcp_common),
                ("add_default_configs", "纳入配置", self.add_default_configs),
                ("commit_initial", "提交初始化", self.commit_initial_config),
            ],
            columns=4,
        )

        sync_box = ttk.LabelFrame(right_col, text="日常同步", padding=8)
        sync_box.grid(row=2, column=0, sticky="ew", pady=(0, 4))
        self.grid_action_buttons(
            sync_box,
            [
                ("show_diff", "查看差异", self.show_diff),
                ("apply_config", "应用配置", self.apply_config),
                ("update_config", "拉取并应用", self.update_config),
                ("readd_commit_push", "采集并推送", self.readd_commit_push),
            ],
            columns=4,
        )
        push_row = ttk.Frame(sync_box)
        push_row.grid(row=1, column=0, columnspan=4, sticky="ew", pady=(2, 0))
        push_row.columnconfigure(1, weight=1)
        ttk.Label(push_row, text="提交说明").pack(side=LEFT)
        ttk.Entry(push_row, textvariable=self.commit_message, width=22).pack(side=LEFT, fill=X, expand=True, padx=(8, 0))

        config_box = ttk.LabelFrame(right_col, text="手动编辑", padding=8)
        config_box.grid(row=3, column=0, sticky="ew")
        for column in range(3):
            config_box.columnconfigure(column, weight=1)
        ttk.Button(config_box, text="编辑 mcp-common.toml", command=lambda: self.open_path(self.codex_home / "mcp-common.toml")).grid(
            row=0, column=0, sticky="ew", padx=(0, 4)
        )
        ttk.Button(config_box, text="编辑 Codex config.toml", command=lambda: self.open_path(self.codex_home / "config.toml")).grid(
            row=0, column=1, sticky="ew", padx=4
        )
        ttk.Button(config_box, text="打开 ccswitch skills", command=lambda: self.open_path(self.cc_switch_home / "skills")).grid(
            row=0, column=2, sticky="ew", padx=(4, 0)
        )

    def grid_action_buttons(self, parent, specs: list[tuple[str, str, object]], columns: int) -> None:
        for column in range(columns):
            parent.columnconfigure(column, weight=1)
        for index, (key, text, command) in enumerate(specs):
            row = index // columns
            column = index % columns
            padx = (0 if column == 0 else 4, 0 if column == columns - 1 else 4)
            button = self.make_action_button(key, parent, text, command)
            button.grid(row=row, column=column, sticky="ew", padx=padx, pady=(0, 6))

    def build_backup_tab(self) -> None:
        explanation = (
            "本地 zip 备份只打包安全配置：ccswitch skills/settings、Codex 自定义 skills、rules、memories、"
            "mcp-common.toml，以及脱敏后的 config.toml。会话历史可手动勾选；不会备份 auth、sqlite、cache。"
        )
        ttk.Label(self.backup_tab, text=explanation, wraplength=900, foreground="#555555").pack(fill=X)

        button_row = ttk.Frame(self.backup_tab)
        button_row.pack(fill=X, pady=(12, 10))
        ttk.Button(button_row, text="立即创建本地 zip 备份", command=self.create_zip_backup).pack(side=LEFT)
        ttk.Button(button_row, text="从 zip 恢复安全配置", command=self.restore_zip_backup).pack(side=LEFT, padx=(8, 0))
        ttk.Button(button_row, text="选择备份目录", command=self.choose_backup_dir).pack(side=LEFT, padx=(8, 0))
        ttk.Button(button_row, text="打开备份目录", command=lambda: self.open_path(self.backup_dir)).pack(side=LEFT, padx=(8, 0))
        ttk.Button(button_row, text="复制备份项", command=lambda: self.copy_tree(self.backup_tree, "备份项")).pack(side=LEFT, padx=(8, 0))

        option_row = ttk.Frame(self.backup_tab)
        option_row.pack(fill=X, pady=(0, 10))
        ttk.Checkbutton(
            option_row,
            text="包含 Codex 会话历史（sessions、archived_sessions、session_index.jsonl）",
            variable=self.include_sessions_var,
            command=self.refresh_backup_items,
        ).pack(side=LEFT)

        self.backup_tree = ttk.Treeview(self.backup_tab, columns=("path", "note"), show="headings", height=12)
        self.backup_tree.heading("path", text="备份项")
        self.backup_tree.heading("note", text="说明")
        self.backup_tree.column("path", width=520, anchor="w")
        self.backup_tree.column("note", width=360, anchor="w")
        self.backup_tree.pack(fill=BOTH, expand=True)
        self.refresh_backup_items()

    def build_log_panel(self, parent) -> None:
        log_box = ttk.LabelFrame(parent, text="运行日志", padding=8)
        log_box.pack(fill=BOTH, expand=True, pady=(10, 0))
        self.log_text = ScrolledText(log_box, height=14, wrap="word")
        self.log_text.pack(fill=BOTH, expand=True)
        bottom = ttk.Frame(log_box)
        bottom.pack(fill=X, pady=(6, 0))
        ttk.Label(bottom, textvariable=self.task_status_var, foreground="#555555").pack(side=LEFT)
        ttk.Button(bottom, text="清空日志", command=lambda: self.log_text.delete("1.0", END)).pack(side=RIGHT)
        ttk.Button(bottom, text="复制日志", command=self.copy_log_text).pack(side=RIGHT, padx=(0, 8))

    def make_action_button(self, key: str, parent, text: str, command):
        button = ttk.Button(parent, text=text, command=command)
        self.action_buttons[key] = button
        return button

    def refresh_status(self) -> None:
        if self.command_running:
            self.apply_busy_deploy_state()
            return
        if self.status_refresh_running:
            return

        self.status_refresh_running = True
        self.task_status_var.set("正在刷新诊断...")

        def worker() -> None:
            try:
                snapshot = self.collect_status_snapshot()
            except Exception as exc:  # noqa: BLE001
                message = str(exc)

                def fail() -> None:
                    self.status_refresh_running = False
                    self.task_status_var.set("诊断失败")
                    self.log(f"诊断失败：{message}")

                self.post_to_ui(fail)
                return

            def done() -> None:
                self.status_refresh_running = False
                self.apply_status_snapshot(snapshot)
                self.task_status_var.set("诊断完成")

            self.post_to_ui(done)

        threading.Thread(target=worker, daemon=True).start()

    def collect_status_snapshot(self) -> dict[str, object]:
        git_path = self.resolve_tool_executable("git")
        chezmoi_path = self.resolve_tool_executable("chezmoi")
        ssh_path = self.resolve_tool_executable("ssh")
        tool_availability = self.current_tool_availability()
        source_path = self.get_chezmoi_source_path()
        source_git_state = self.chezmoi_source_state(source_path)
        remote_text = self.get_chezmoi_remote_text(source_path, source_git_state) if chezmoi_path else "未检测"
        repo = self.repo_url.get().strip()
        deploy_context = self.build_deploy_context(tool_availability, repo, source_path, remote_text, ssh_path, source_git_state)
        rows = [
            ("Git", self.tool_status_text("git", git_path, tool_availability["git"])),
            ("chezmoi", self.tool_status_text("chezmoi", chezmoi_path, tool_availability["chezmoi"])),
            ("SSH", ssh_path or "未安装"),
            ("Gitee 仓库", repo),
            ("仓库 URL 类型", self.repo_url_kind(repo)),
            ("用户目录", str(self.user_profile)),
            (".codex", self.path_status(self.codex_home)),
            (".cc-switch", self.path_status(self.cc_switch_home)),
            ("ccswitch skills", self.path_status(self.cc_switch_home / "skills")),
            ("Codex mcp-common.toml", self.path_status(self.codex_home / "mcp-common.toml")),
            ("Codex config.toml", self.path_status(self.codex_home / "config.toml")),
            ("chezmoi 源仓库", source_path or "未初始化或未安装"),
            ("chezmoi 源状态", self.chezmoi_source_state_text(source_git_state)),
            ("chezmoi remote", remote_text),
            ("备份目录", str(self.backup_dir)),
        ]
        return {
            "rows": rows,
            "git_path": git_path,
            "chezmoi_path": chezmoi_path,
            "ssh_path": ssh_path,
            "repo": repo,
            "source_path": source_path,
            "source_git_state": source_git_state,
            "remote_text": remote_text,
            "tool_availability": tool_availability,
            "deploy_context": deploy_context,
        }

    def apply_status_snapshot(self, snapshot: dict[str, object]) -> None:
        self.status_tree.delete(*self.status_tree.get_children())
        for item, value in snapshot["rows"]:
            self.status_tree.insert("", END, values=(item, value))
        self.update_deploy_text(
            snapshot["git_path"],
            snapshot["chezmoi_path"],
            snapshot["ssh_path"],
            snapshot["repo"],
            snapshot["source_path"],
            snapshot["remote_text"],
            snapshot["tool_availability"],
            snapshot["source_git_state"],
        )
        deploy_context = snapshot["deploy_context"]
        self.last_deploy_context = dict(deploy_context)
        self.refresh_deploy_status(deploy_context)
        self.refresh_backup_items()

    def apply_busy_deploy_state(self) -> None:
        context = dict(self.last_deploy_context)
        context["command_running"] = True
        self.refresh_deploy_status(context)

    def build_deploy_context(
        self,
        tool_availability: dict[str, str],
        repo: str,
        source_path: str,
        remote_text: str,
        ssh_path: str | None,
        source_git_state: str | None = None,
    ) -> dict[str, object]:
        source_state = source_git_state if source_git_state is not None else ("git_repo" if source_path else "missing")
        return {
            "git": tool_availability.get("git", "missing"),
            "chezmoi": tool_availability.get("chezmoi", "missing"),
            "ssh": "available" if ssh_path else "missing",
            "repo": repo,
            "repo_kind": self.repo_url_kind(repo),
            "source_path": source_path,
            "source_git_state": source_state,
            "remote_text": remote_text,
            "remote_matches": source_state == "git_repo" and self.remote_matches_repo(remote_text, repo),
            "mcp_common_exists": (self.codex_home / "mcp-common.toml").exists(),
            "safe_configs_found": any(path.exists() for path in self.get_default_config_candidates()),
            "command_running": self.command_running,
        }

    def build_deploy_action_states(self, context: dict[str, object]) -> dict[str, bool]:
        keys = [
            "install_missing",
            "install_git",
            "install_chezmoi",
            "clean_cache",
            "test_repo",
            "test_ssh",
            "generate_ssh_key",
            "copy_ssh_key",
            "open_ssh_key",
            "open_gitee_ssh_settings",
            "init_chezmoi",
            "create_mcp",
            "add_default_configs",
            "commit_initial",
            "show_diff",
            "apply_config",
            "update_config",
            "readd_commit_push",
        ]
        if context.get("command_running"):
            return {key: False for key in keys}

        git_ready = context.get("git") == "available"
        chezmoi_ready = context.get("chezmoi") == "available"
        tools_ready = git_ready and chezmoi_ready
        repo_ready = bool(context.get("repo"))
        source_state = str(context.get("source_git_state") or ("git_repo" if context.get("source_path") else "missing"))
        source_ready = source_state == "git_repo"
        safe_configs_found = bool(context.get("safe_configs_found"))
        mcp_common_exists = bool(context.get("mcp_common_exists"))
        ssh_ready = context.get("ssh") == "available"
        remote_matches = bool(context.get("remote_matches"))

        return {
            "install_missing": context.get("git") != "available" or context.get("chezmoi") != "available",
            "install_git": context.get("git") != "available",
            "install_chezmoi": context.get("chezmoi") != "available",
            "clean_cache": True,
            "test_repo": git_ready and repo_ready,
            "test_ssh": ssh_ready,
            "generate_ssh_key": True,
            "copy_ssh_key": True,
            "open_ssh_key": True,
            "open_gitee_ssh_settings": True,
            "init_chezmoi": tools_ready and repo_ready and not (source_ready and remote_matches),
            "create_mcp": tools_ready and source_ready and not mcp_common_exists,
            "add_default_configs": tools_ready and source_ready and safe_configs_found,
            "commit_initial": tools_ready and source_ready and safe_configs_found,
            "show_diff": tools_ready and source_ready,
            "apply_config": tools_ready and source_ready,
            "update_config": tools_ready and source_ready,
            "readd_commit_push": tools_ready and source_ready,
        }

    def build_deploy_steps(self, context: dict[str, object]) -> list[dict[str, str]]:
        git_state = str(context.get("git", "missing"))
        chezmoi_state = str(context.get("chezmoi", "missing"))
        repo = str(context.get("repo", ""))
        repo_kind = str(context.get("repo_kind") or self.repo_url_kind(repo))
        source_path = str(context.get("source_path", ""))
        source_state = str(context.get("source_git_state") or ("git_repo" if source_path else "missing"))
        source_ready = source_state == "git_repo"
        remote_matches = bool(context.get("remote_matches"))
        mcp_common_exists = bool(context.get("mcp_common_exists"))
        safe_configs_found = bool(context.get("safe_configs_found"))
        tools_ready = git_state == "available" and chezmoi_state == "available"

        tool_issues = []
        if git_state != "available":
            tool_issues.append("Git 未就绪" if git_state == "missing" else "Git 包已安装但命令不可用，点“自检并修复工具”")
        if chezmoi_state != "available":
            tool_issues.append("chezmoi 未就绪" if chezmoi_state == "missing" else "chezmoi 包已安装但命令不可用，点“自检并修复工具”")
        tool_status = "完成" if not tool_issues else "需处理"
        tool_detail = "Git 和 chezmoi 命令均可用" if not tool_issues else "；".join(tool_issues)

        if repo and repo_kind in {"HTTPS", "SSH"}:
            repo_status = "完成"
            repo_detail = f"{repo_kind} 仓库地址已填写：{repo}"
        elif repo:
            repo_status = "需处理"
            repo_detail = "仓库地址格式不明确，请使用 Gitee 的 HTTPS 或 SSH clone 地址"
        else:
            repo_status = "需处理"
            repo_detail = "请填写 Gitee 私有仓库 clone 地址"

        if not tools_ready or not repo:
            access_status = "等待"
            access_detail = "等待工具和仓库地址就绪"
        else:
            access_status = "可执行"
            access_detail = "点击“测试仓库访问”，HTTPS 会触发 Git/Gitee 凭据校验"

        if source_ready and remote_matches:
            init_status = "完成"
            init_detail = "chezmoi 源仓库已绑定同一仓库；HTTPS/SSH 只是访问方式不同"
        elif source_state == "dir_not_git" and tools_ready and repo:
            init_status = "需处理"
            init_detail = "chezmoi 源目录存在但不是 Git 仓库，点击“初始化/绑定 Gitee 仓库”会自动修复并绑定 origin"
        elif tools_ready and repo:
            init_status = "需处理"
            init_detail = "点击“初始化/绑定 Gitee 仓库”"
        else:
            init_status = "等待"
            init_detail = "等待工具、仓库访问和仓库地址就绪"

        if mcp_common_exists:
            mcp_status = "完成"
            mcp_detail = "mcp-common.toml 已存在"
        elif tools_ready and source_ready:
            mcp_status = "可执行"
            mcp_detail = "点击“创建 mcp-common.toml”"
        else:
            mcp_status = "等待"
            mcp_detail = "等待 chezmoi 初始化完成"

        if safe_configs_found and tools_ready and source_ready:
            configs_status = "可执行"
            configs_detail = "可纳入安全配置并提交初始化"
        elif tools_ready and source_ready:
            configs_status = "需处理"
            configs_detail = "没有找到可纳入的安全配置，请先确认 .codex/.cc-switch 内容"
        else:
            configs_status = "等待"
            configs_detail = "等待 chezmoi 初始化完成"

        sync_status = "可执行" if tools_ready and source_ready else "等待"
        sync_detail = "可查看差异、拉取应用、采集并推送" if sync_status == "可执行" else "等待初始化完成"

        return [
            {"key": "tools", "name": "工具状态", "status": tool_status, "detail": tool_detail},
            {"key": "repo", "name": "仓库地址", "status": repo_status, "detail": repo_detail},
            {"key": "access", "name": "访问测试", "status": access_status, "detail": access_detail},
            {"key": "init", "name": "初始化", "status": init_status, "detail": init_detail},
            {"key": "mcp", "name": "MCP 片段", "status": mcp_status, "detail": mcp_detail},
            {"key": "configs", "name": "配置入库", "status": configs_status, "detail": configs_detail},
            {"key": "sync", "name": "日常同步", "status": sync_status, "detail": sync_detail},
        ]

    def refresh_deploy_status(self, context: dict[str, object]) -> None:
        if hasattr(self, "deploy_tree"):
            self.deploy_tree.delete(*self.deploy_tree.get_children())
            for step in self.build_deploy_steps(context):
                self.deploy_tree.insert("", END, values=(step["name"], step["status"], step["detail"]))

        states = self.build_deploy_action_states(context)
        for key, button in self.action_buttons.items():
            button.configure(state="normal" if states.get(key, True) else "disabled")

    def refresh_backup_items(self) -> None:
        if not hasattr(self, "backup_tree"):
            return

        self.backup_tree.delete(*self.backup_tree.get_children())
        for path, note in self.get_backup_sources():
            self.backup_tree.insert("", END, values=(str(path), note))

    def table_rows_to_text(self, rows) -> str:
        return "\n".join("\t".join(str(cell) for cell in row) for row in rows)

    def tree_to_text(self, tree: ttk.Treeview) -> str:
        rows = [tree.item(item_id, "values") for item_id in tree.get_children("")]
        return self.table_rows_to_text(rows)

    def copy_text(self, text: str, label: str = "内容") -> None:
        content = text.strip()
        if not content:
            messagebox.showinfo(APP_TITLE, f"没有可复制的{label}。")
            return
        self.root.clipboard_clear()
        self.root.clipboard_append(content)
        if hasattr(self, "task_status_var"):
            self.task_status_var.set(f"已复制：{label}")
        self.log(f"已复制：{label}")

    def copy_tree(self, tree: ttk.Treeview, label: str) -> None:
        self.copy_text(self.tree_to_text(tree), label)

    def copy_deploy_guidance(self) -> None:
        text = "\n".join(
            part
            for part in [
                self.install_status_var.get() if hasattr(self, "install_status_var") else "",
                self.deploy_guide_var.get() if hasattr(self, "deploy_guide_var") else "",
            ]
            if part
        )
        self.copy_text(text, "当前提示")

    def copy_log_text(self) -> None:
        self.copy_text(self.log_text.get("1.0", END), "运行日志")

    def path_status(self, path: Path) -> str:
        if path.exists():
            if path.is_dir():
                return f"存在，目录：{path}"
            return f"存在，文件：{path}"
        return f"不存在：{path}"

    def chezmoi_source_state(self, source_path: str) -> str:
        if not source_path:
            return "missing"
        path = Path(source_path)
        if not path.exists():
            return "missing"
        if self.is_git_repository(path):
            return "git_repo"
        return "dir_not_git"

    def chezmoi_source_state_text(self, state: str) -> str:
        if state == "git_repo":
            return "已初始化，源目录是 Git 仓库"
        if state == "dir_not_git":
            return "需处理，源目录存在但不是 Git 仓库"
        return "未初始化"

    def is_git_repository(self, path: Path) -> bool:
        if not path.exists():
            return False
        git = self.resolve_tool_executable("git") or shutil.which("git")
        if not git:
            return (path / ".git").exists()
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                [git, "-C", str(path), "rev-parse", "--is-inside-work-tree"],
                capture_output=True,
                creationflags=creationflags,
                encoding="utf-8",
                errors="replace",
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return result.returncode == 0 and result.stdout.strip().lower() == "true"

    def is_empty_directory(self, path: Path) -> bool:
        return path.is_dir() and not any(path.iterdir())

    def run_async(self, title: str, worker) -> None:
        if self.command_running:
            messagebox.showinfo(APP_TITLE, "已有任务正在运行，请等当前任务结束。")
            return

        self.command_running = True
        if hasattr(self, "task_status_var"):
            self.task_status_var.set(f"正在执行：{title}")
        self.log(f"\n=== {title} ===")
        self.refresh_status_if_ready()

        def target() -> None:
            try:
                worker()
            except Exception as exc:  # noqa: BLE001
                message = str(exc)
                self.log(f"失败：{message}")
                self.post_to_ui(lambda message=message: messagebox.showerror(APP_TITLE, message))
            finally:
                self.command_running = False
                if hasattr(self, "task_status_var"):
                    self.post_to_ui(lambda title=title: self.task_status_var.set(f"任务结束：{title}"))
                self.post_to_ui(self.refresh_status)

        threading.Thread(target=target, daemon=True).start()

    def post_to_ui(self, callback) -> None:
        try:
            self.root.after(0, callback)
        except Exception:
            pass

    def refresh_status_if_ready(self) -> None:
        if hasattr(self, "status_tree"):
            self.refresh_status()

    def run_command(self, command: list[str], timeout: int = 180, allow_failure: bool = False) -> subprocess.CompletedProcess[str]:
        resolved_command = self.resolve_command(command)
        self.log("$ " + " ".join(self.quote_for_log(part) for part in resolved_command))
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            process = subprocess.Popen(
                resolved_command,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                creationflags=creationflags,
                encoding="utf-8",
                errors="replace",
                text=True,
                bufsize=1,
            )
        except OSError as exc:
            if allow_failure:
                return subprocess.CompletedProcess(resolved_command, 1, "", str(exc))
            raise RuntimeError(str(exc)) from exc

        output_queue: queue.Queue[str | None] = queue.Queue()

        def reader() -> None:
            assert process.stdout is not None
            try:
                for line in process.stdout:
                    output_queue.put(line.rstrip("\r\n"))
            finally:
                process.stdout.close()
                output_queue.put(None)

        threading.Thread(target=reader, daemon=True).start()
        output_lines: list[str] = []
        deadline = time.monotonic() + timeout
        reader_done = False

        while True:
            remaining = max(0.05, min(0.2, deadline - time.monotonic()))
            try:
                item = output_queue.get(timeout=remaining)
            except queue.Empty:
                item = None
            if item is None:
                if item is None and not output_queue.empty():
                    continue
                if process.poll() is not None:
                    reader_done = True
                    while not output_queue.empty():
                        queued = output_queue.get_nowait()
                        if queued is not None:
                            output_lines.append(queued)
                            if queued:
                                self.log(queued)
                    break
            else:
                output_lines.append(item)
                if item:
                    self.log(item)

            if time.monotonic() >= deadline and process.poll() is None:
                process.kill()
                process.wait(timeout=5)
                output = "\n".join(output_lines)
                message = f"命令超时（{timeout} 秒）：{' '.join(resolved_command)}"
                if output:
                    message = f"{output}\n{message}"
                if allow_failure:
                    self.log("退出码：-1")
                    return subprocess.CompletedProcess(resolved_command, -1, output, message)
                raise RuntimeError(message)

        if not reader_done:
            process.wait()
        returncode = process.returncode if process.returncode is not None else process.wait()
        output = "\n".join(output_lines)
        self.log(f"退出码：{returncode}")
        result = subprocess.CompletedProcess(resolved_command, returncode, output, "")
        if returncode != 0 and not allow_failure:
            raise RuntimeError(output or f"命令执行失败：{' '.join(resolved_command)}")
        return result

    def run_command_capture(self, command: list[str], timeout: int = 180) -> subprocess.CompletedProcess[str]:
        resolved_command = self.resolve_command(command)
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        return subprocess.run(
            resolved_command,
            capture_output=True,
            creationflags=creationflags,
            encoding="utf-8",
            errors="replace",
            text=True,
            timeout=timeout,
            check=False,
        )

    def resolve_command(self, command: list[str]) -> list[str]:
        if not command:
            return command
        executable = self.resolve_tool_executable(command[0])
        if not executable:
            return command
        return [executable, *command[1:]]

    def quote_for_log(self, value: str) -> str:
        if " " in value or "\t" in value:
            return '"' + value.replace('"', '\\"') + '"'
        return value

    def require_command(self, name: str) -> None:
        if not self.resolve_tool_executable(name):
            raise RuntimeError(f"未检测到 {name}。请先在“首次准备”里安装，或手动安装后重新打开本工具。")

    def update_deploy_text(
        self,
        git_path: str | None,
        chezmoi_path: str | None,
        ssh_path: str | None,
        repo: str,
        source_path: str,
        remote_text: str,
        tool_installed: dict[str, bool | str] | None = None,
        source_git_state: str | None = None,
    ) -> None:
        installed = tool_installed or self.current_tool_availability()
        if hasattr(self, "install_status_var"):
            self.install_status_var.set(self.build_install_status_text(git_path, chezmoi_path, installed))
        if hasattr(self, "deploy_guide_var"):
            self.deploy_guide_var.set(
                self.build_deploy_guidance(
                    git_path or "",
                    chezmoi_path or "",
                    ssh_path or "",
                    repo,
                    source_path,
                    remote_text,
                    installed,
                    source_git_state,
                )
            )

    def tool_status_text(self, tool_name: str, path: str | None, state: str) -> str:
        display_name = TOOL_INSTALLERS[tool_name][0]
        if state == "available" and path:
            return f"已安装，命令路径：{path}"
        if state == "package_only":
            return f"winget 显示已安装，但当前程序找不到 {display_name} 命令。点“安装缺失工具”会执行修复安装。"
        return "未安装"

    def build_install_status_text(
        self,
        git_path: str | None,
        chezmoi_path: str | None,
        installed: dict[str, bool | str] | None = None,
    ) -> str:
        tool_installed = installed or {"git": bool(git_path), "chezmoi": bool(chezmoi_path)}
        git_state = self.normalize_tool_state(tool_installed.get("git"), git_path)
        chezmoi_state = self.normalize_tool_state(tool_installed.get("chezmoi"), chezmoi_path)
        git_status = "Git 已可用" if git_state == "available" else ("Git 已安装但命令不可用" if git_state == "package_only" else "Git 未安装")
        chezmoi_status = (
            "chezmoi 已可用"
            if chezmoi_state == "available"
            else ("chezmoi 已安装但命令不可用" if chezmoi_state == "package_only" else "chezmoi 未安装")
        )
        return f"{git_status}；{chezmoi_status}。安装按钮会自动跳过已安装工具。"

    def repo_url_kind(self, repo: str) -> str:
        if repo.startswith("https://"):
            return "HTTPS"
        if repo.startswith("git@") or repo.startswith("ssh://"):
            return "SSH"
        if not repo:
            return "未填写"
        return "未知，建议使用 Gitee 的 HTTPS 或 SSH clone 地址"

    def repo_identity_key(self, repo: str) -> str:
        return self.canonical_repo_key(repo) or repo.strip().lower()

    def canonical_repo_key(self, repo: str) -> str:
        value = repo.strip().strip("\"'")
        if not value:
            return ""

        parts = value.split()
        if len(parts) >= 2 and parts[0].lower() == "origin":
            value = parts[1]
        elif len(parts) >= 1:
            value = parts[0]
        value = re.sub(r"\s+\((fetch|push)\)\s*$", "", value, flags=re.IGNORECASE).strip()

        match = re.match(r"^[^@/\s]+@(?P<host>[^:\s]+):(?P<path>.+)$", value)
        if match:
            host = match.group("host")
            path = match.group("path")
            return self.format_canonical_repo_key(host, path)

        parsed = urlparse(value)
        if parsed.scheme in {"http", "https", "ssh", "git"} and parsed.netloc:
            host = parsed.hostname or parsed.netloc
            return self.format_canonical_repo_key(host, parsed.path)

        return ""

    def format_canonical_repo_key(self, host: str, path: str) -> str:
        normalized_host = host.strip().lower()
        normalized_path = path.strip().replace("\\", "/").strip("/")
        if normalized_path.lower().endswith(".git"):
            normalized_path = normalized_path[:-4]
        normalized_path = normalized_path.strip("/").lower()
        if not normalized_host or not normalized_path:
            return ""
        return f"{normalized_host}/{normalized_path}"

    def remote_urls_from_text(self, remote_text: str) -> list[str]:
        urls = []
        for line in remote_text.splitlines():
            parts = line.strip().split()
            if len(parts) >= 2 and parts[0].lower() == "origin":
                urls.append(parts[1])
        if urls:
            return urls

        for token in remote_text.split():
            stripped = token.strip()
            if "://" in stripped or "@" in stripped or stripped.lower().endswith(".git"):
                urls.append(stripped)
        return urls

    def remote_matches_repo(self, remote_text: str, repo: str) -> bool:
        repo_key = self.canonical_repo_key(repo)
        if not repo_key:
            return bool(repo and repo in remote_text)
        return any(self.canonical_repo_key(remote_url) == repo_key for remote_url in self.remote_urls_from_text(remote_text))

    def build_deploy_guidance(
        self,
        git_path: str,
        chezmoi_path: str,
        ssh_path: str,
        repo: str,
        source_path: str,
        remote_text: str,
        installed: dict[str, bool | str] | None = None,
        source_git_state: str | None = None,
    ) -> str:
        tool_installed = installed or {"git": bool(git_path), "chezmoi": bool(chezmoi_path)}
        git_state = self.normalize_tool_state(tool_installed.get("git"), git_path)
        chezmoi_state = self.normalize_tool_state(tool_installed.get("chezmoi"), chezmoi_path)
        source_state = source_git_state if source_git_state is not None else self.chezmoi_source_state(source_path)
        if git_state == "package_only":
            return "Git 包已安装但命令不可用。点“安装缺失工具”会执行 force 修复安装，完成后重开 AIConfigSync。"
        if chezmoi_state == "package_only":
            return "chezmoi 包已安装但命令不可用。点“安装缺失工具”会执行 force 修复安装，完成后重开 AIConfigSync。"
        if not git_path:
            return "下一步：先安装 Git。已安装的工具会自动跳过，不会重复安装。"
        if not chezmoi_path:
            return "下一步：安装 chezmoi。Git 已检测到，不会重复安装 Git。"
        if not repo:
            return "下一步：填写 Gitee 仓库地址，支持 HTTPS 或 SSH clone 地址。"

        kind = self.repo_url_kind(repo)
        if source_path and source_state == "dir_not_git":
            return "检测到 chezmoi 源目录存在但不是 Git 仓库。点“初始化/绑定 Gitee 仓库”会自动执行 git init、切到 main 分支并绑定 origin。"
        remote_matches = self.remote_matches_repo(remote_text, repo)
        if source_path and remote_matches:
            return f"{kind} 仓库已绑定到同一 Gitee 仓库。HTTPS/SSH 只是访问方式不同；日常使用“拉取并应用”和“采集并推送”。"
        if kind == "HTTPS":
            if not source_path:
                return "当前是 HTTPS 私有仓库：先点“测试仓库访问”，按 Git/Gitee 凭据提示登录；通过后点“初始化/绑定 Gitee 仓库”。"
            if not remote_matches:
                return "当前 chezmoi 已初始化，但 remote 和输入的 HTTPS 私有仓库不一致；点“初始化/绑定 Gitee 仓库”会修正 origin。"
            return "HTTPS 私有仓库已绑定。日常使用“拉取并应用”和“采集并推送”。"
        if kind == "SSH":
            if not ssh_path:
                return "当前是 SSH 仓库地址，但未检测到 ssh 命令；先安装 Git，或改用 HTTPS clone 地址。"
            if not source_path:
                return "当前是 SSH 仓库地址：点“生成 SSH 公钥”，复制后添加到 Gitee SSH 设置，再点“测试 Gitee SSH”，最后初始化。"
            if not remote_matches:
                return "当前 chezmoi 已初始化，但 remote 和输入的 SSH 仓库不一致；点“初始化/绑定 Gitee 仓库”会修正 origin。"
            return "SSH 仓库已绑定。日常使用“拉取并应用”和“采集并推送”。"
        return "仓库地址格式不明确。请复制 Gitee 仓库页面里的 HTTPS 或 SSH clone 地址。"

    def normalize_tool_state(self, value: bool | str | None, path: str | None) -> str:
        if value in {"available", "package_only", "missing"}:
            return str(value)
        if path:
            return "available"
        if value:
            return "package_only"
        return "missing"

    def current_tool_install_status(self) -> dict[str, bool]:
        return {tool: state != "missing" for tool, state in self.current_tool_availability().items()}

    def current_tool_availability(self) -> dict[str, str]:
        return {tool: self.tool_availability(tool) for tool in TOOL_INSTALLERS}

    def tool_availability(self, tool_name: str) -> str:
        if self.resolve_tool_executable(tool_name):
            return "available"
        installer = TOOL_INSTALLERS.get(tool_name)
        if not installer:
            return "missing"
        _display_name, package_id = installer
        if self.is_winget_package_installed(package_id):
            return "package_only"
        return "missing"

    def is_tool_installed(self, tool_name: str) -> bool:
        return self.tool_availability(tool_name) != "missing"

    def resolve_tool_executable(self, tool_name: str) -> str | None:
        direct = shutil.which(tool_name)
        if direct:
            return direct
        if Path(tool_name).exists():
            return tool_name
        installer = TOOL_INSTALLERS.get(tool_name)
        if not installer:
            return None
        _display_name, package_id = installer
        executable_name = f"{tool_name}.exe" if os.name == "nt" and not tool_name.lower().endswith(".exe") else tool_name
        for candidate in self.winget_package_executable_paths(package_id, executable_name):
            if candidate.exists():
                return str(candidate)
        return None

    def winget_package_executable_paths(self, package_id: str, executable_name: str) -> list[Path]:
        local_root = self.local_app_data_path()
        links_dir = local_root / "Microsoft" / "WinGet" / "Links"
        packages_dir = local_root / "Microsoft" / "WinGet" / "Packages"
        paths = [links_dir / executable_name]
        if packages_dir.exists():
            for package_dir in sorted(packages_dir.glob(f"{package_id}_*")):
                paths.append(package_dir / executable_name)
                paths.extend(sorted(package_dir.rglob(executable_name)))
        return paths

    def local_app_data_path(self) -> Path:
        env_path = os.environ.get("LOCALAPPDATA")
        if env_path:
            env = Path(env_path)
            try:
                env.relative_to(self.user_profile)
                return env
            except ValueError:
                pass
        return self.user_profile / "AppData" / "Local"

    def is_winget_package_installed(self, package_id: str) -> bool:
        if not shutil.which("winget"):
            return False
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                self.winget_list_command(package_id),
                capture_output=True,
                creationflags=creationflags,
                encoding="utf-8",
                errors="replace",
                text=True,
                timeout=60,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return False
        return package_id.lower() in (result.stdout + result.stderr).lower()

    def winget_list_command(self, package_id: str) -> list[str]:
        return ["winget", "list", "-e", "--id", package_id, *WINGET_SOURCE_FLAGS]

    def winget_install_command(self, package_id: str) -> list[str]:
        return ["winget", "install", "-e", "--id", package_id, *WINGET_AGREEMENT_FLAGS]

    def winget_force_install_command(self, package_id: str) -> list[str]:
        return ["winget", "install", "-e", "--id", package_id, "--force", *WINGET_AGREEMENT_FLAGS]

    def install_commands_for_status(self, installed: dict[str, bool], tool_names: list[str]) -> list[list[str]]:
        commands = []
        for tool_name in tool_names:
            if installed.get(tool_name):
                continue
            installer = TOOL_INSTALLERS.get(tool_name)
            if not installer:
                raise ValueError(f"不支持的工具：{tool_name}")
            _display_name, package_id = installer
            commands.append(self.winget_install_command(package_id))
        return commands

    def install_commands_for_availability(self, availability: dict[str, str], tool_names: list[str]) -> list[list[str]]:
        commands = []
        for tool_name in tool_names:
            state = availability.get(tool_name, "missing")
            installer = TOOL_INSTALLERS.get(tool_name)
            if not installer:
                raise ValueError(f"不支持的工具：{tool_name}")
            _display_name, package_id = installer
            if state == "available":
                continue
            if state == "package_only":
                commands.append(self.winget_force_install_command(package_id))
                continue
            commands.append(self.winget_install_command(package_id))
        return commands

    def install_tools(self, tool_names: list[str] | None = None, title: str = "安装缺失工具") -> None:
        selected_tools = tool_names or ["git", "chezmoi"]

        def worker() -> None:
            availability = self.current_tool_availability()
            commands = self.install_commands_for_availability(availability, selected_tools)
            for tool_name in selected_tools:
                display_name = TOOL_INSTALLERS[tool_name][0]
                state = availability.get(tool_name, "missing")
                if state == "available":
                    self.log(f"{display_name} 命令已可用，跳过。")
                elif state == "package_only":
                    self.log(f"{display_name} 包已安装但命令不可用，将执行 force 修复安装。")
            if not commands:
                self.log("所选工具已经安装，无需重复下载。")
                return

            self.require_command("winget")
            try:
                for command in commands:
                    result = self.run_command(command, timeout=900, allow_failure=True)
                    output = "\n".join(part for part in (result.stdout.strip(), result.stderr.strip()) if part)
                    if self.is_winget_already_current_output(output):
                        self.log("winget 提示该工具已安装且没有可升级版本，按已安装处理。")
                        continue
                    if result.returncode != 0:
                        raise RuntimeError(output or f"命令执行失败：{' '.join(command)}")
            finally:
                removed = self.clean_install_cache_contents(log_missing=False)
                self.log(f"安装缓存清理完成，删除项数：{removed}")
            self.log("安装命令已执行。如刚安装完成，请关闭并重新打开本程序后再刷新状态。")

        self.run_async(title, worker)

    def repair_tools(self) -> None:
        self.install_tools(["git", "chezmoi"], "自检并修复工具")

    def is_winget_already_current_output(self, output: str) -> bool:
        normalized = output.lower()
        chinese_markers = [
            "找到已安装的现有包",
            "找不到可用的升级",
            "没有可用的较新的包版本",
        ]
        english_markers = [
            "found an existing package already installed",
            "no available upgrade found",
            "no newer package versions are available",
            "no applicable update found",
        ]
        return any(marker in output for marker in chinese_markers) or any(marker in normalized for marker in english_markers)

    def clean_install_cache(self) -> None:
        def worker() -> None:
            removed = self.clean_install_cache_contents(log_missing=True)
            self.log(f"安装缓存清理完成，删除项数：{removed}")

        self.run_async("清理安装缓存", worker)

    def get_install_cache_paths(self, local_app_data: Path | None = None, temp_dir: Path | None = None) -> list[Path]:
        local_root = local_app_data or Path(os.environ.get("LOCALAPPDATA", str(self.user_profile / "AppData" / "Local")))
        temp_root = temp_dir or Path(os.environ.get("TEMP", str(local_root / "Temp")))
        return [
            local_root / "Packages" / "Microsoft.DesktopAppInstaller_8wekyb3d8bbwe" / "LocalCache" / "WinGet",
            local_root / "Packages" / "Microsoft.DesktopAppInstaller_8wekyb3d8bbwe" / "LocalState" / "WinGet",
            temp_root / "WinGet",
        ]

    def clean_install_cache_contents(self, log_missing: bool) -> int:
        removed = 0
        for cache_path in self.get_install_cache_paths():
            if not cache_path.exists():
                if log_missing:
                    self.log(f"安装缓存不存在，跳过：{cache_path}")
                continue
            if not self.is_safe_install_cache_path(cache_path):
                self.log(f"跳过非 winget 缓存路径：{cache_path}")
                continue
            for child in cache_path.iterdir() if cache_path.is_dir() else [cache_path]:
                try:
                    if child.is_dir():
                        shutil.rmtree(child)
                    else:
                        child.unlink()
                    removed += 1
                    self.log(f"已删除安装缓存：{child}")
                except OSError as exc:
                    self.log(f"删除安装缓存失败：{child}；{exc}")
        return removed

    def is_safe_install_cache_path(self, path: Path) -> bool:
        lower = str(path).replace("/", "\\").lower()
        if "\\microsoft\\winget\\packages" in lower:
            return False
        return "winget" in lower or "desktopappinstaller" in lower

    def test_gitee_ssh(self) -> None:
        def worker() -> None:
            self.require_command("ssh")
            result = self.run_command(self.gitee_ssh_test_command(), timeout=45, allow_failure=True)
            output = result.stdout + result.stderr
            if result.returncode == 0 or "successfully authenticated" in output.lower() or "welcome" in output.lower():
                self.log("Gitee SSH 认证已通过。仓库地址可以使用 SSH clone 地址，例如 git@gitee.com:your-name/ai-agent-config.git")
            else:
                self.log("Gitee SSH 尚未通过：请先生成/复制 SSH 公钥，添加到 Gitee SSH 设置后再测试。")

        self.run_async("测试 Gitee SSH", worker)

    def gitee_ssh_test_command(self) -> list[str]:
        return [
            "ssh",
            "-T",
            "-o",
            "BatchMode=yes",
            "-o",
            "ConnectTimeout=15",
            "-o",
            "StrictHostKeyChecking=accept-new",
            "git@gitee.com",
        ]

    def test_repo_access(self) -> None:
        repo = self.repo_url.get().strip()
        if not repo:
            messagebox.showwarning(APP_TITLE, "请先填写 Gitee 仓库地址。")
            return
        self.remember_repo_url(repo)

        def worker() -> None:
            self.require_command("git")
            self.log(
                self.build_deploy_guidance(
                    self.resolve_tool_executable("git") or "",
                    self.resolve_tool_executable("chezmoi") or "",
                    self.resolve_tool_executable("ssh") or "",
                    repo,
                    self.get_chezmoi_source_path(),
                    self.get_chezmoi_remote_text(),
                )
            )
            result = self.run_command(["git", "ls-remote", repo], timeout=120, allow_failure=True)
            if result.returncode != 0:
                if self.repo_url_kind(repo) == "HTTPS":
                    self.log("HTTPS 私有仓库访问失败：请确认 Gitee 账号有权限，并完成 Git Credential Manager 的登录/凭据保存。")
                else:
                    self.log("SSH 仓库访问失败：请确认已把本机 SSH 公钥添加到 Gitee。")

        self.run_async("测试仓库访问", worker)

    def open_ssh_public_key(self) -> None:
        key_path = self.first_existing_path(self.ssh_public_key_candidates())
        if not key_path.exists():
            messagebox.showwarning(APP_TITLE, f"没有找到 SSH 公钥：\n{self.user_profile / '.ssh'}\n\n请先点“生成 SSH 公钥”。")
            return
        self.open_path(key_path)

    def generate_ssh_key(self) -> None:
        def worker() -> None:
            self.require_command("ssh-keygen")
            private_key = self.default_ssh_private_key()
            public_key = self.default_ssh_public_key()
            private_key.parent.mkdir(parents=True, exist_ok=True)

            if public_key.exists():
                self.log(f"SSH 公钥已存在，跳过生成：{public_key}")
            elif private_key.exists():
                result = self.run_command_capture(["ssh-keygen", "-y", "-f", str(private_key)], timeout=30)
                if result.returncode != 0:
                    raise RuntimeError((result.stdout + result.stderr).strip() or f"无法从私钥生成公钥：{private_key}")
                public_key.write_text(result.stdout.strip() + "\n", encoding="utf-8")
                self.log(f"已从现有私钥生成公钥：{public_key}")
            else:
                self.run_command(self.ssh_keygen_command(private_key), timeout=60)

            key_text = public_key.read_text(encoding="utf-8", errors="replace")
            self.post_to_ui(lambda key_text=key_text: self.copy_text(key_text, "SSH 公钥"))
            self.log("下一步：打开 Gitee SSH 设置，新增刚复制的公钥；然后点“测试 Gitee SSH”。")

        self.run_async("生成 SSH 公钥", worker)

    def copy_ssh_public_key(self) -> None:
        key_path = self.first_existing_path(self.ssh_public_key_candidates())
        if not key_path.exists():
            messagebox.showwarning(APP_TITLE, "没有找到 SSH 公钥，请先点“生成 SSH 公钥”。")
            return
        self.copy_text(key_path.read_text(encoding="utf-8", errors="replace"), "SSH 公钥")

    def open_gitee_ssh_settings(self) -> None:
        webbrowser.open("https://gitee.com/profile/sshkeys")

    def ssh_public_key_candidates(self) -> list[Path]:
        return [
            self.default_ssh_public_key(),
            self.user_profile / ".ssh" / "id_rsa.pub",
        ]

    def default_ssh_private_key(self) -> Path:
        return self.user_profile / ".ssh" / "id_ed25519"

    def default_ssh_public_key(self) -> Path:
        return self.user_profile / ".ssh" / "id_ed25519.pub"

    def ssh_keygen_command(self, private_key: Path) -> list[str]:
        return [
            "ssh-keygen",
            "-t",
            "ed25519",
            "-C",
            "gitee-ai-agent-config",
            "-f",
            str(private_key),
            "-N",
            "",
        ]

    def init_chezmoi(self) -> None:
        repo = self.repo_url.get().strip()
        if not repo:
            messagebox.showwarning(APP_TITLE, "请先填写 Gitee 仓库地址。")
            return
        self.remember_repo_url(repo)

        def worker() -> None:
            self.require_command("git")
            self.require_command("chezmoi")
            self.log(
                self.build_deploy_guidance(
                    self.resolve_tool_executable("git") or "",
                    self.resolve_tool_executable("chezmoi") or "",
                    self.resolve_tool_executable("ssh") or "",
                    repo,
                    self.get_chezmoi_source_path(),
                    self.get_chezmoi_remote_text(),
                )
            )
            source_path = self.get_chezmoi_source_path()
            source_state = self.chezmoi_source_state(source_path)
            if source_path and source_state in {"git_repo", "dir_not_git"}:
                self.log(f"检测到 chezmoi 源仓库：{source_path}")
                remote_text = self.get_git_remote_text(source_path) if source_state == "git_repo" else ""
                source_is_empty = source_state == "dir_not_git" and self.is_empty_directory(Path(source_path))
                for command in self.source_repair_commands(source_path, repo, source_state == "git_repo", remote_text, source_is_empty):
                    self.run_command(command, timeout=180)
                return

            self.run_command(["chezmoi", "init", repo], timeout=180)

        self.run_async("初始化/绑定 Gitee 仓库", worker)

    def create_mcp_common(self) -> None:
        path = self.codex_home / "mcp-common.toml"
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists():
            if not messagebox.askyesno(APP_TITLE, f"{path} 已存在，是否用默认内容覆盖？"):
                self.open_path(path)
                return
        path.write_text(MCP_COMMON_TEXT, encoding="utf-8")
        self.log(f"已写入：{path}")
        self.open_path(path)
        self.refresh_status()

    def add_default_configs(self) -> None:
        def worker() -> None:
            self.require_command("chezmoi")
            candidates = self.get_default_config_candidates()

            added = 0
            for path in candidates:
                if path.exists():
                    self.run_command(["chezmoi", "add", str(path)], timeout=180)
                    added += 1
                else:
                    self.log(f"跳过，不存在：{path}")

            if added == 0:
                self.log("没有找到可加入 chezmoi 的默认配置。")
            else:
                self.run_command(["chezmoi", "git", "--", "status"], allow_failure=True)

        self.run_async("纳入默认配置", worker)

    def commit_initial_config(self) -> None:
        def worker() -> None:
            self.require_command("chezmoi")
            repo = self.repo_url.get().strip()
            self.remember_repo_url(repo)
            self.run_command(["chezmoi", "git", "--", "branch", "-M", "main"], allow_failure=True)
            self.ensure_chezmoi_remote(repo)
            self.run_command(["chezmoi", "git", "--", "add", "."], timeout=180)
            status = self.run_command(["chezmoi", "git", "--", "status", "--short"], allow_failure=True)
            if status.stdout.strip():
                self.run_command(["chezmoi", "git", "--", "commit", "-m", "init agent config"], timeout=180)
            else:
                self.log("没有需要提交的本地变化。")
            self.run_command(["chezmoi", "git", "--", "push", "-u", "origin", "main"], timeout=240, allow_failure=True)

        self.run_async("提交初始化", worker)

    def show_diff(self) -> None:
        def worker() -> None:
            self.require_command("chezmoi")
            self.run_command(["chezmoi", "diff"], timeout=180, allow_failure=True)

        self.run_async("查看差异", worker)

    def apply_config(self) -> None:
        if not messagebox.askyesno(APP_TITLE, "确定要把 chezmoi 源仓库里的配置应用到当前电脑吗？"):
            return

        def worker() -> None:
            self.require_command("chezmoi")
            self.run_command(["chezmoi", "apply", "-v"], timeout=240)

        self.run_async("应用配置", worker)

    def update_config(self) -> None:
        def worker() -> None:
            self.require_command("chezmoi")
            self.run_command(["chezmoi", "update", "-v"], timeout=300)

        self.run_async("拉取并应用", worker)

    def readd_commit_push(self) -> None:
        message = self.commit_message.get().strip() or "update agent config"

        def worker() -> None:
            self.require_command("chezmoi")
            self.remember_repo_url(self.repo_url.get().strip())
            self.run_command(["chezmoi", "re-add"], timeout=240)
            self.run_command(["chezmoi", "git", "--", "add", "."], timeout=180)
            status = self.run_command(["chezmoi", "git", "--", "status", "--short"], allow_failure=True)
            if status.stdout.strip():
                self.run_command(["chezmoi", "git", "--", "commit", "-m", message], timeout=180)
            else:
                self.log("没有需要提交的本地变化。仍会尝试 push，防止存在未推送提交。")
            self.run_command(["chezmoi", "git", "--", "push"], timeout=240, allow_failure=True)

        self.run_async("采集并推送", worker)

    def choose_backup_dir(self) -> None:
        selected = filedialog.askdirectory(initialdir=str(self.backup_dir.parent if self.backup_dir.parent.exists() else self.user_profile))
        if selected:
            self.backup_dir = Path(selected)
            self.refresh_status()

    def create_zip_backup(self) -> None:
        def worker() -> None:
            self.backup_dir.mkdir(parents=True, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d-%H%M%S")
            zip_path = self.backup_dir / f"ai-config-sync-{timestamp}.zip"
            count = 0

            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                for source, _note in self.get_backup_sources():
                    if not source.exists():
                        self.log(f"跳过，不存在：{source}")
                        continue
                    count += self.add_to_zip(archive, source)

                config_path = self.codex_home / "config.toml"
                if config_path.exists():
                    sanitized = self.sanitize_text(config_path.read_text(encoding="utf-8", errors="replace"))
                    archive.writestr("codex/config.sanitized.toml", sanitized)
                    count += 1

            self.log(f"备份完成：{zip_path}")
            self.log(f"写入文件数：{count}")
            self.root.after(0, lambda: messagebox.showinfo(APP_TITLE, f"备份完成：\n{zip_path}"))

        self.run_async("创建本地 zip 备份", worker)

    def restore_zip_backup(self) -> None:
        selected = filedialog.askopenfilename(
            initialdir=str(self.backup_dir if self.backup_dir.exists() else self.user_profile),
            filetypes=[("AIConfigSync zip 备份", "*.zip"), ("所有文件", "*.*")],
        )
        if not selected:
            return
        zip_path = Path(selected)
        if not messagebox.askyesno(APP_TITLE, f"确定从这个 zip 恢复安全配置吗？\n\n{zip_path}\n\n同名文件会被覆盖。"):
            return

        def worker() -> None:
            restored = self.restore_zip_file(zip_path)
            self.log(f"恢复完成，写入文件数：{restored}")

        self.run_async("从 zip 恢复安全配置", worker)

    def get_backup_sources(self) -> list[tuple[Path, str]]:
        sources = [
            (self.cc_switch_home / "skills", "ccswitch skill 目录"),
            (self.cc_switch_home / "settings.json", "ccswitch 基础设置"),
        ]
        sources.extend((path, f"Codex 自定义 skill：{path.name}") for path in self.get_custom_codex_skill_dirs())
        sources.extend(
            [
                (self.codex_home / "rules", "Codex 规则"),
                (self.codex_home / "memories", "Codex 记忆"),
                (self.codex_home / "mcp-common.toml", "公共 MCP 片段"),
                (self.codex_home / "config.toml", "仅写入脱敏副本到 zip"),
            ]
        )
        if self.include_sessions_enabled():
            sources.extend(
                [
                    (self.codex_home / "sessions", "Codex 会话历史（可选）"),
                    (self.codex_home / "archived_sessions", "Codex 已归档会话历史（可选）"),
                    (self.codex_home / "session_index.jsonl", "Codex 会话索引（可选）"),
                ]
            )
        return sources

    def include_sessions_enabled(self) -> bool:
        variable = getattr(self, "include_sessions_var", None)
        if variable is not None:
            try:
                return bool(variable.get())
            except Exception:
                pass
        return bool(getattr(self, "include_sessions", False))

    def get_default_config_candidates(self) -> list[Path]:
        candidates = [
            self.cc_switch_home / "skills",
            self.codex_home / "mcp-common.toml",
        ]
        candidates.extend(self.get_custom_codex_skill_dirs())
        return candidates

    def get_custom_codex_skill_dirs(self) -> list[Path]:
        skills_dir = self.codex_home / "skills"
        if not skills_dir.exists():
            return []
        return sorted(
            [
                path
                for path in skills_dir.iterdir()
                if path.is_dir() and path.name != ".system" and not self.should_skip_backup(path)
            ],
            key=lambda path: path.name.lower(),
        )

    def add_to_zip(self, archive: zipfile.ZipFile, source: Path) -> int:
        if source.name == "config.toml":
            return 0

        if source.is_file():
            self.write_file_to_archive(archive, source)
            return 1

        count = 0
        for file_path in source.rglob("*"):
            if not file_path.is_file():
                continue
            if self.should_skip_backup(file_path):
                continue
            self.write_file_to_archive(archive, file_path)
            count += 1
        return count

    def write_file_to_archive(self, archive: zipfile.ZipFile, path: Path) -> None:
        archive_path = self.archive_name(path)
        if self.is_sanitizable_text_file(path):
            text = path.read_text(encoding="utf-8", errors="replace")
            archive.writestr(archive_path, self.sanitize_file_text(path, text))
            return
        archive.write(path, archive_path)

    def archive_name(self, path: Path) -> str:
        try:
            relative = path.relative_to(self.user_profile)
        except ValueError:
            relative = path.name
        return str(relative).replace("\\", "/").lstrip(".")

    def should_skip_backup(self, path: Path) -> bool:
        lower = str(path).replace("/", "\\").lower()
        blocked_parts = [
            "\\.codex\\auth.json",
            "\\.codex\\skills\\.system",
            "\\.codex\\plugins\\cache\\",
            "\\.codex\\.sandbox",
            "\\.codex\\tmp\\",
            "\\.codex\\.tmp\\",
            "\\.cc-switch\\logs\\",
            "\\.cc-switch\\backups\\",
            "\\.cc-switch\\skill-backups\\",
        ]
        if any(part in lower for part in blocked_parts):
            return True
        blocked_names = {"id_rsa", "id_ed25519", "known_hosts.old"}
        if path.name.lower() in blocked_names:
            return True
        return path.suffix.lower() in {".sqlite", ".sqlite-shm", ".sqlite-wal", ".log"}

    def is_sanitizable_text_file(self, path: Path) -> bool:
        return path.suffix.lower() in SANITIZABLE_SUFFIXES

    def sanitize_file_text(self, path: Path, text: str) -> str:
        if path.suffix.lower() == ".json":
            return self.sanitize_json_text(text)
        return self.sanitize_text(text)

    def sanitize_json_text(self, text: str) -> str:
        try:
            data = json.loads(text)
        except json.JSONDecodeError:
            return self.sanitize_text(text)
        return json.dumps(self.redact_sensitive_json_values(data), ensure_ascii=False, indent=2) + "\n"

    def redact_sensitive_json_values(self, value):
        if isinstance(value, dict):
            redacted = {}
            for key, item in value.items():
                if SECRET_LINE_PATTERN.search(str(key)):
                    redacted[key] = "***REDACTED***"
                else:
                    redacted[key] = self.redact_sensitive_json_values(item)
            return redacted
        if isinstance(value, list):
            return [self.redact_sensitive_json_values(item) for item in value]
        return value

    def sanitize_text(self, text: str) -> str:
        lines = []
        for line in text.splitlines():
            match = SECRET_VALUE_PATTERN.match(line)
            if not match:
                lines.append(line)
                continue
            prefix, _value, suffix = match.groups()
            key = prefix.rsplit(":", 1)[0] if ":" in prefix else prefix.rsplit("=", 1)[0]
            if SECRET_LINE_PATTERN.search(key.strip().strip("\"'")):
                lines.append(f'{prefix}"***REDACTED***"{suffix}')
                continue
            lines.append(line)
        return "\n".join(lines) + "\n"

    def remote_fix_commands(self, remote_text: str, repo: str) -> list[list[str]]:
        if not repo:
            return []
        origin_lines = [line for line in remote_text.splitlines() if line.lower().startswith("origin")]
        if not origin_lines:
            return [["chezmoi", "git", "--", "remote", "add", "origin", repo]]
        if self.remote_matches_repo(remote_text, repo):
            return []
        return [["chezmoi", "git", "--", "remote", "set-url", "origin", repo]]

    def source_remote_fix_commands(self, source_path: str, remote_text: str, repo: str) -> list[list[str]]:
        if not repo or not source_path:
            return []
        origin_lines = [line for line in remote_text.splitlines() if line.lower().startswith("origin")]
        if not origin_lines:
            return [["git", "-C", source_path, "remote", "add", "origin", repo]]
        if self.remote_matches_repo(remote_text, repo):
            return []
        return [["git", "-C", source_path, "remote", "set-url", "origin", repo]]

    def source_repair_commands(
        self,
        source_path: str,
        repo: str,
        source_is_git_repo: bool,
        remote_text: str,
        source_is_empty: bool = False,
    ) -> list[list[str]]:
        if not source_path:
            return [["chezmoi", "init", repo]] if repo else []
        commands: list[list[str]] = []
        if not source_is_git_repo:
            if source_is_empty:
                return [["git", "clone", repo, source_path]]
            commands.extend(
                [
                    ["git", "-C", source_path, "init"],
                    ["git", "-C", source_path, "branch", "-M", "main"],
                ]
            )
            remote_text = ""
        commands.extend(self.source_remote_fix_commands(source_path, remote_text, repo))
        return commands

    def ensure_chezmoi_remote(self, repo: str) -> None:
        if not repo:
            return
        source_path = self.get_chezmoi_source_path()
        if source_path and self.is_git_repository(Path(source_path)):
            remote_text = self.get_git_remote_text(source_path)
            for command in self.source_remote_fix_commands(source_path, remote_text, repo):
                self.run_command(command, timeout=180)
            return

        remote_result = self.run_command(["chezmoi", "git", "--", "remote", "-v"], allow_failure=True)
        for command in self.remote_fix_commands(remote_result.stdout + remote_result.stderr, repo):
            self.run_command(command, timeout=180)

    def get_git_remote_text(self, source_path: str) -> str:
        git = self.resolve_tool_executable("git") or "git"
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                [git, "-C", source_path, "remote", "-v"],
                capture_output=True,
                creationflags=creationflags,
                encoding="utf-8",
                errors="replace",
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "读取失败"
        text = (result.stdout + result.stderr).strip()
        return text or "未设置 remote"

    def restore_zip_file(self, zip_path: Path) -> int:
        restored = 0
        with zipfile.ZipFile(zip_path) as archive:
            for info in archive.infolist():
                if info.is_dir():
                    continue
                target = self.restore_target_for_archive_name(info.filename)
                if target is None:
                    self.log(f"跳过不安全或不支持的备份项：{info.filename}")
                    continue
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(archive.read(info))
                self.log(f"已恢复：{target}")
                restored += 1
        return restored

    def restore_target_for_archive_name(self, name: str) -> Path | None:
        normalized = PurePosixPath(name.replace("\\", "/"))
        parts = [part for part in normalized.parts if part not in {"", "."}]
        if len(parts) < 2 or ".." in parts:
            return None
        root_name = parts[0].lower()
        if root_name in {"codex", ".codex"}:
            target = self.codex_home.joinpath(*parts[1:])
        elif root_name in {"cc-switch", ".cc-switch"}:
            target = self.cc_switch_home.joinpath(*parts[1:])
        else:
            return None
        if not target.name or self.should_skip_backup(target):
            return None
        return target

    def first_existing_path(self, paths: list[Path]) -> Path:
        for path in paths:
            if path.exists():
                return path
        return paths[0]

    def get_chezmoi_source_path(self) -> str:
        chezmoi = self.resolve_tool_executable("chezmoi")
        if not chezmoi:
            return ""
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                [chezmoi, "source-path"],
                capture_output=True,
                creationflags=creationflags,
                encoding="utf-8",
                errors="replace",
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return ""
        if result.returncode == 0:
            return result.stdout.strip()
        return ""

    def get_chezmoi_remote_text(self, source_path: str | None = None, source_git_state: str | None = None) -> str:
        chezmoi = self.resolve_tool_executable("chezmoi")
        if not chezmoi:
            return "未安装"
        resolved_source_path = source_path if source_path is not None else self.get_chezmoi_source_path()
        resolved_source_state = source_git_state if source_git_state is not None else self.chezmoi_source_state(resolved_source_path)
        if resolved_source_path and resolved_source_state == "dir_not_git":
            return "源目录存在但不是 Git 仓库"
        if resolved_source_path and resolved_source_state == "git_repo":
            return self.get_git_remote_text(resolved_source_path)
        if resolved_source_path and not Path(resolved_source_path).exists():
            return "源目录尚未创建"

        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        try:
            result = subprocess.run(
                [chezmoi, "git", "--", "remote", "-v"],
                capture_output=True,
                creationflags=creationflags,
                encoding="utf-8",
                errors="replace",
                text=True,
                timeout=15,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired):
            return "读取失败"
        text = (result.stdout + result.stderr).strip()
        return text or "未设置 remote"

    def open_chezmoi_source(self) -> None:
        source_path = self.get_chezmoi_source_path()
        if not source_path:
            messagebox.showwarning(APP_TITLE, "未检测到 chezmoi 源仓库。")
            return
        self.open_path(Path(source_path))

    def open_path(self, path: Path) -> None:
        try:
            if path.exists():
                os.startfile(path)  # type: ignore[attr-defined]
                return

            if path.suffix:
                path.parent.mkdir(parents=True, exist_ok=True)
                path.touch(exist_ok=True)
                os.startfile(path)  # type: ignore[attr-defined]
                return

            path.mkdir(parents=True, exist_ok=True)
            os.startfile(path)  # type: ignore[attr-defined]
        except OSError as exc:
            messagebox.showerror(APP_TITLE, f"打开失败：\n{path}\n\n{exc}")

    def log(self, text: str) -> None:
        def append() -> None:
            timestamp = datetime.now().strftime("%H:%M:%S")
            self.log_text.insert(END, f"[{timestamp}] {text}\n")
            self.log_text.see(END)

        if hasattr(self, "log_text"):
            self.post_to_ui(append)


def main() -> None:
    root = Tk()
    try:
        style = ttk.Style(root)
        if "vista" in style.theme_names():
            style.theme_use("vista")
    except Exception:
        pass
    app = AIConfigSyncApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
