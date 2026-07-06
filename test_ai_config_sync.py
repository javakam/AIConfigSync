import subprocess
import tempfile
import time
import unittest
import zipfile
from pathlib import Path
from tkinter import Tk
from unittest.mock import patch

from ai_config_sync import AIConfigSyncApp, APP_TITLE, MIN_WINDOW_HEIGHT, MIN_WINDOW_WIDTH


def make_app(user_profile: Path) -> AIConfigSyncApp:
    app = object.__new__(AIConfigSyncApp)
    app.user_profile = user_profile
    app.codex_home = user_profile / ".codex"
    app.cc_switch_home = user_profile / ".cc-switch"
    app.backup_dir = user_profile / "AIConfigSync" / "backups"
    return app


class AIConfigSyncTests(unittest.TestCase):
    def test_run_async_keeps_exception_message_for_later_tk_callback(self) -> None:
        class FakeRoot:
            def __init__(self) -> None:
                self.callbacks = []

            def after(self, _delay, callback) -> None:
                self.callbacks.append(callback)

        app = make_app(Path("C:/Users/example"))
        app.root = FakeRoot()
        app.command_running = False
        app.log = lambda _text: None
        app.refresh_status = lambda: None

        with patch("ai_config_sync.messagebox.showerror") as showerror:
            app.run_async("失败路径", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
            deadline = time.time() + 2
            while app.command_running and time.time() < deadline:
                time.sleep(0.01)
            for callback in app.root.callbacks:
                callback()

            showerror.assert_called_once_with(APP_TITLE, "boom")

    def test_run_command_streams_output_before_returning(self) -> None:
        app = make_app(Path("C:/Users/example"))
        logs = []
        app.log = logs.append

        result = app.run_command(
            [
                "python",
                "-c",
                "import sys; print('hello'); print('problem', file=sys.stderr)",
            ],
            timeout=10,
        )

        self.assertEqual(result.returncode, 0)
        self.assertIn("hello", result.stdout)
        self.assertIn("problem", result.stdout)
        self.assertTrue(any("hello" in line for line in logs))
        self.assertTrue(any("problem" in line for line in logs))

    def test_install_commands_skip_existing_git_and_only_install_missing_chezmoi(self) -> None:
        app = make_app(Path("C:/Users/example"))

        commands = app.install_commands_for_status({"git": True, "chezmoi": False}, ["git", "chezmoi"])

        self.assertEqual(len(commands), 1)
        self.assertIn("twpayne.chezmoi", commands[0])
        self.assertNotIn("Git.Git", commands[0])

    def test_current_tool_status_uses_winget_list_when_path_is_not_refreshed(self) -> None:
        app = make_app(Path("C:/Users/example"))

        def fake_which(name: str) -> str | None:
            if name == "winget":
                return "C:/Windows/System32/winget.exe"
            return None

        def fake_run(command, **_kwargs):
            package_id = command[command.index("--id") + 1]
            if package_id == "Git.Git":
                return subprocess.CompletedProcess(command, 0, stdout="Git Git.Git 2.51.0 winget\n", stderr="")
            return subprocess.CompletedProcess(command, 1, stdout="", stderr="")

        with patch("ai_config_sync.shutil.which", side_effect=fake_which), patch("ai_config_sync.subprocess.run", side_effect=fake_run):
            status = app.current_tool_install_status()

        self.assertTrue(status["git"])
        self.assertFalse(status["chezmoi"])

    def test_winget_already_current_output_is_treated_as_installed(self) -> None:
        app = make_app(Path("C:/Users/example"))

        output = "找到已安装的现有包，正在尝试升级已安装的包...\n找不到可用的升级。\n配置的源中没有可用的较新的包版本。"

        self.assertTrue(app.is_winget_already_current_output(output))

    def test_winget_list_command_uses_only_source_agreement_flag(self) -> None:
        app = make_app(Path("C:/Users/example"))

        command = app.winget_list_command("Git.Git")

        self.assertIn("--accept-source-agreements", command)
        self.assertNotIn("--accept-package-agreements", command)

    def test_package_installed_but_command_unavailable_uses_force_install_repair(self) -> None:
        app = make_app(Path("C:/Users/example"))

        commands = app.install_commands_for_availability({"git": "available", "chezmoi": "package_only"}, ["git", "chezmoi"])

        self.assertEqual(len(commands), 1)
        self.assertIn("twpayne.chezmoi", commands[0])
        self.assertIn("--force", commands[0])

    def test_resolve_tool_executable_finds_winget_portable_package_exe(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            exe = (
                root
                / "AppData"
                / "Local"
                / "Microsoft"
                / "WinGet"
                / "Packages"
                / "twpayne.chezmoi_Microsoft.Winget.Source_8wekyb3d8bbwe"
                / "chezmoi.exe"
            )
            exe.parent.mkdir(parents=True)
            exe.write_text("", encoding="utf-8")

            with patch("ai_config_sync.shutil.which", return_value=None):
                resolved = app.resolve_tool_executable("chezmoi")

            self.assertEqual(resolved, str(exe))

    def test_install_commands_allow_separate_git_and_chezmoi_install(self) -> None:
        app = make_app(Path("C:/Users/example"))

        git_commands = app.install_commands_for_status({"git": False, "chezmoi": False}, ["git"])
        chezmoi_commands = app.install_commands_for_status({"git": False, "chezmoi": False}, ["chezmoi"])

        self.assertEqual(len(git_commands), 1)
        self.assertIn("Git.Git", git_commands[0])
        self.assertNotIn("twpayne.chezmoi", git_commands[0])
        self.assertEqual(len(chezmoi_commands), 1)
        self.assertIn("twpayne.chezmoi", chezmoi_commands[0])
        self.assertNotIn("Git.Git", chezmoi_commands[0])

    def test_deploy_guidance_explains_private_https_gitee_repo_flow(self) -> None:
        app = make_app(Path("C:/Users/example"))

        guide = app.build_deploy_guidance(
            git_path="C:/Program Files/Git/cmd/git.exe",
            chezmoi_path="C:/Program Files/chezmoi/bin/chezmoi.exe",
            ssh_path="",
            repo="https://gitee.com/example/ai-agent-config.git",
            source_path="",
            remote_text="未设置 remote",
        )

        self.assertIn("HTTPS 私有仓库", guide)
        self.assertIn("测试仓库访问", guide)
        self.assertIn("初始化/绑定 Gitee 仓库", guide)

    def test_repo_settings_load_last_repo_and_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            settings = root / "AIConfigSync" / "settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text(
                '{"last_repo_url":"https://gitee.com/example/ai-agent-config.git","repo_history":["git@gitee.com:example/ai-agent-config.git"]}',
                encoding="utf-8",
            )

            loaded = app.load_app_settings()

            self.assertEqual(loaded["last_repo_url"], "https://gitee.com/example/ai-agent-config.git")
            self.assertEqual(loaded["repo_history"], ["git@gitee.com:example/ai-agent-config.git"])

    def test_remember_repo_url_saves_last_repo_and_deduplicated_history(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            repo = "https://gitee.com/example/ai-agent-config.git"

            app.remember_repo_url(repo)
            app.remember_repo_url("git@gitee.com:example/ai-agent-config.git")
            app.remember_repo_url(repo)

            loaded = app.load_app_settings()

            self.assertEqual(loaded["last_repo_url"], repo)
            self.assertEqual(loaded["repo_history"], [repo])

    def test_remove_repo_url_deletes_current_repo_and_promotes_next_history_item(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            first = "https://gitee.com/example/ai-agent-config.git"
            second = "git@gitee.com:example/other-config.git"
            app.save_app_settings({"last_repo_url": first, "repo_history": [first, second]})

            app.remove_repo_url(first)
            loaded = app.load_app_settings()

            self.assertEqual(loaded["last_repo_url"], second)
            self.assertEqual(loaded["repo_history"], [second])

    def test_canonical_repo_key_treats_gitee_https_and_ssh_as_same_repo(self) -> None:
        app = make_app(Path("C:/Users/example"))

        self.assertEqual(
            app.canonical_repo_key("https://gitee.com/example/ai-agent-config.git"),
            "gitee.com/example/ai-agent-config",
        )
        self.assertEqual(
            app.canonical_repo_key("git@gitee.com:example/ai-agent-config.git"),
            "gitee.com/example/ai-agent-config",
        )
        self.assertEqual(
            app.canonical_repo_key("ssh://git@gitee.com/example/ai-agent-config.git"),
            "gitee.com/example/ai-agent-config",
        )

    def test_remote_matches_treats_gitee_https_and_ssh_as_same_repo(self) -> None:
        app = make_app(Path("C:/Users/example"))

        https_remote = (
            "origin\thttps://gitee.com/example/ai-agent-config.git (fetch)\n"
            "origin\thttps://gitee.com/example/ai-agent-config.git (push)"
        )
        ssh_remote = (
            "origin\tgit@gitee.com:example/ai-agent-config.git (fetch)\n"
            "origin\tgit@gitee.com:example/ai-agent-config.git (push)"
        )

        self.assertTrue(app.remote_matches_repo(https_remote, "git@gitee.com:example/ai-agent-config.git"))
        self.assertTrue(app.remote_matches_repo(ssh_remote, "https://gitee.com/example/ai-agent-config.git"))

    def test_build_deploy_context_treats_equivalent_remote_urls_as_matched(self) -> None:
        app = make_app(Path("C:/Users/example"))
        app.command_running = False

        context = app.build_deploy_context(
            {"git": "available", "chezmoi": "available"},
            "git@gitee.com:example/ai-agent-config.git",
            "C:/Users/example/.local/share/chezmoi",
            "origin\thttps://gitee.com/example/ai-agent-config.git (fetch)\n"
            "origin\thttps://gitee.com/example/ai-agent-config.git (push)",
            "C:/Windows/System32/OpenSSH/ssh.exe",
            "git_repo",
        )

        self.assertTrue(context["remote_matches"])

    def test_init_button_disabled_when_remote_already_matches_canonical_repo(self) -> None:
        app = make_app(Path("C:/Users/example"))

        states = app.build_deploy_action_states(
            {
                "git": "available",
                "chezmoi": "available",
                "repo": "git@gitee.com:example/ai-agent-config.git",
                "source_path": "C:/Users/example/.local/share/chezmoi",
                "source_git_state": "git_repo",
                "mcp_common_exists": True,
                "safe_configs_found": True,
                "remote_matches": True,
                "command_running": False,
            }
        )

        self.assertFalse(states["init_chezmoi"])
        self.assertTrue(states["update_config"])

    def test_remote_fix_commands_skip_equivalent_protocol_forms(self) -> None:
        app = make_app(Path("C:/Users/example"))

        self.assertEqual(
            app.remote_fix_commands(
                "origin\thttps://gitee.com/example/ai-agent-config.git (fetch)\n"
                "origin\thttps://gitee.com/example/ai-agent-config.git (push)",
                "git@gitee.com:example/ai-agent-config.git",
            ),
            [],
        )
        self.assertEqual(
            app.source_remote_fix_commands(
                "C:/Users/example/.local/share/chezmoi",
                "origin\tgit@gitee.com:example/ai-agent-config.git (fetch)\n"
                "origin\tgit@gitee.com:example/ai-agent-config.git (push)",
                "https://gitee.com/example/ai-agent-config.git",
            ),
            [],
        )

    def test_deploy_action_states_disable_conflicting_steps_until_ready(self) -> None:
        app = make_app(Path("C:/Users/example"))

        states = app.build_deploy_action_states(
            {
                "git": "missing",
                "chezmoi": "missing",
                "repo": "https://gitee.com/example/ai-agent-config.git",
                "source_path": "",
                "mcp_common_exists": False,
                "safe_configs_found": False,
                "remote_matches": False,
                "command_running": False,
            }
        )

        self.assertTrue(states["install_missing"])
        self.assertFalse(states["test_repo"])
        self.assertFalse(states["init_chezmoi"])
        self.assertFalse(states["commit_initial"])
        self.assertFalse(states["update_config"])

    def test_deploy_action_states_disable_all_while_command_running(self) -> None:
        app = make_app(Path("C:/Users/example"))

        states = app.build_deploy_action_states(
            {
                "git": "available",
                "chezmoi": "available",
                "repo": "https://gitee.com/example/ai-agent-config.git",
                "source_path": "C:/Users/example/.local/share/chezmoi",
                "mcp_common_exists": True,
                "safe_configs_found": True,
                "remote_matches": True,
                "command_running": True,
            }
        )

        self.assertTrue(states)
        self.assertTrue(all(enabled is False for enabled in states.values()))

    def test_actions_tab_keeps_primary_buttons_visible_at_min_window_size(self) -> None:
        root = Tk()
        root.geometry(f"{MIN_WINDOW_WIDTH}x{MIN_WINDOW_HEIGHT}")
        try:
            with patch.object(AIConfigSyncApp, "refresh_status", lambda _self: None):
                app = AIConfigSyncApp(root)
            root.geometry(f"{MIN_WINDOW_WIDTH}x{MIN_WINDOW_HEIGHT}")
            notebook = self.find_tk_widget(root, "TNotebook")
            notebook.select(1)
            for _ in range(5):
                root.update()
                time.sleep(0.01)

            visible_keys = self.visible_action_button_keys(app)

            self.assertIn("init_chezmoi", visible_keys)
            self.assertIn("add_default_configs", visible_keys)
            self.assertIn("update_config", visible_keys)
            self.assertIn("readd_commit_push", visible_keys)
            visible_button_texts = self.visible_button_texts(app)
            self.assertIn("编辑 mcp-common.toml", visible_button_texts)
            self.assertIn("编辑 Codex config.toml", visible_button_texts)
            self.assertIn("打开 ccswitch skills", visible_button_texts)
            self.assertGreaterEqual(root.winfo_width(), 1200)
            self.assertGreaterEqual(root.winfo_height(), 800)
        finally:
            root.destroy()

    def test_actions_tab_uses_wider_guidance_labels(self) -> None:
        root = Tk()
        try:
            with patch.object(AIConfigSyncApp, "refresh_status", lambda _self: None):
                app = AIConfigSyncApp(root)

            self.assertGreaterEqual(app.install_status_label.cget("wraplength"), 560)
            self.assertGreaterEqual(app.deploy_guide_label.cget("wraplength"), 560)
        finally:
            root.destroy()

    def find_tk_widget(self, widget, widget_class: str):
        if widget.winfo_class() == widget_class:
            return widget
        for child in widget.winfo_children():
            try:
                return self.find_tk_widget(child, widget_class)
            except LookupError:
                continue
        raise LookupError(widget_class)

    def visible_action_button_keys(self, app: AIConfigSyncApp) -> set[str]:
        top = app.actions_tab.winfo_rooty()
        height = app.actions_tab.winfo_height()
        visible = set()
        for key, button in app.action_buttons.items():
            if not button.winfo_ismapped():
                continue
            y = button.winfo_rooty() - top
            if 0 <= y and y + button.winfo_height() <= height:
                visible.add(key)
        return visible

    def visible_button_texts(self, app: AIConfigSyncApp) -> set[str]:
        top = app.actions_tab.winfo_rooty()
        height = app.actions_tab.winfo_height()
        visible = set()

        def collect(widget) -> None:
            if widget.winfo_class() == "TButton":
                y = widget.winfo_rooty() - top
                if 0 <= y and y + widget.winfo_height() <= height:
                    visible.add(widget.cget("text"))
            for child in widget.winfo_children():
                collect(child)

        collect(app.actions_tab)
        return visible

    def test_deploy_steps_explain_next_blocker(self) -> None:
        app = make_app(Path("C:/Users/example"))

        steps = app.build_deploy_steps(
            {
                "git": "available",
                "chezmoi": "package_only",
                "repo": "https://gitee.com/example/ai-agent-config.git",
                "source_path": "",
                "mcp_common_exists": False,
                "safe_configs_found": False,
                "remote_matches": False,
                "command_running": False,
            }
        )

        step_by_key = {step["key"]: step for step in steps}
        self.assertEqual(step_by_key["tools"]["status"], "需处理")
        self.assertIn("chezmoi", step_by_key["tools"]["detail"])
        self.assertEqual(step_by_key["init"]["status"], "等待")

    def test_source_path_exists_but_not_git_needs_repair_not_initialized(self) -> None:
        app = make_app(Path("C:/Users/example"))

        steps = app.build_deploy_steps(
            {
                "git": "available",
                "chezmoi": "available",
                "repo": "https://gitee.com/example/ai-agent-config.git",
                "repo_kind": "HTTPS",
                "source_path": "C:/Users/example/.local/share/chezmoi",
                "source_git_state": "dir_not_git",
                "mcp_common_exists": False,
                "safe_configs_found": True,
                "remote_matches": False,
                "command_running": False,
            }
        )

        step_by_key = {step["key"]: step for step in steps}
        self.assertEqual(step_by_key["init"]["status"], "需处理")
        self.assertIn("不是 Git 仓库", step_by_key["init"]["detail"])
        self.assertEqual(step_by_key["mcp"]["status"], "等待")
        self.assertEqual(step_by_key["sync"]["status"], "等待")

    def test_source_repair_commands_initialize_existing_dir_and_bind_origin(self) -> None:
        app = make_app(Path("C:/Users/example"))
        repo = "https://gitee.com/example/ai-agent-config.git"
        source_path = "C:/Users/example/.local/share/chezmoi"

        commands = app.source_repair_commands(source_path, repo, source_is_git_repo=False, remote_text="", source_is_empty=False)

        self.assertEqual(
            commands,
            [
                ["git", "-C", source_path, "init"],
                ["git", "-C", source_path, "branch", "-M", "main"],
                ["git", "-C", source_path, "remote", "add", "origin", repo],
            ],
        )

    def test_source_repair_commands_clone_remote_into_empty_existing_source_dir(self) -> None:
        app = make_app(Path("C:/Users/example"))
        repo = "https://gitee.com/example/ai-agent-config.git"
        source_path = "C:/Users/example/.local/share/chezmoi"

        commands = app.source_repair_commands(source_path, repo, source_is_git_repo=False, remote_text="", source_is_empty=True)

        self.assertEqual(commands, [["git", "clone", repo, source_path]])

    def test_source_repair_commands_update_existing_git_remote(self) -> None:
        app = make_app(Path("C:/Users/example"))
        repo = "git@gitee.com:example/ai-agent-config.git"
        source_path = "C:/Users/example/.local/share/chezmoi"

        commands = app.source_repair_commands(
            source_path,
            repo,
            source_is_git_repo=True,
            remote_text="origin\tgit@gitee.com:other/config.git (fetch)\norigin\tgit@gitee.com:other/config.git (push)",
        )

        self.assertEqual(commands, [["git", "-C", source_path, "remote", "set-url", "origin", repo]])

    def test_install_cache_paths_are_limited_to_winget_related_locations(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)

            paths = app.get_install_cache_paths(local_app_data=root / "LocalAppData", temp_dir=root / "Temp")

            self.assertTrue(paths)
            for path in paths:
                lower = str(path).lower()
                self.assertTrue("winget" in lower or "desktopappinstaller" in lower)

    def test_install_cache_cleanup_never_targets_winget_installed_packages(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)

            paths = app.get_install_cache_paths(local_app_data=root / "LocalAppData", temp_dir=root / "Temp")

            forbidden = (root / "LocalAppData" / "Microsoft" / "WinGet" / "Packages").resolve()
            self.assertNotIn(forbidden, [path.resolve() for path in paths])
            self.assertFalse(app.is_safe_install_cache_path(forbidden / "twpayne.chezmoi_Microsoft.Winget.Source_8wekyb3d8bbwe"))

    def test_backup_sources_include_all_custom_codex_skills_but_skip_system_skills(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            (app.codex_home / "skills" / "brainstorming").mkdir(parents=True)
            (app.codex_home / "skills" / "codeagent").mkdir(parents=True)
            (app.codex_home / "skills" / ".system" / "openai-docs").mkdir(parents=True)

            sources = {
                path.relative_to(root).as_posix()
                for path, _note in app.get_backup_sources()
                if path.exists()
            }

            self.assertIn(".codex/skills/brainstorming", sources)
            self.assertIn(".codex/skills/codeagent", sources)
            self.assertNotIn(".codex/skills/.system", sources)
            self.assertNotIn(".codex/skills/.system/openai-docs", sources)

    def test_zip_backup_sanitizes_sensitive_json_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            settings = app.cc_switch_home / "settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text('{\n  "api_key": "secret-value",\n  "theme": "dark"\n}\n', encoding="utf-8")
            zip_path = root / "backup.zip"

            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                app.add_to_zip(archive, settings)

            with zipfile.ZipFile(zip_path) as archive:
                content = archive.read("cc-switch/settings.json").decode("utf-8")

            self.assertNotIn("secret-value", content)
            self.assertIn('"api_key": "***REDACTED***"', content)
            self.assertIn('"theme": "dark"', content)

    def test_zip_backup_sanitizes_compact_nested_json_values(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            settings = app.cc_switch_home / "settings.json"
            settings.parent.mkdir(parents=True)
            settings.write_text('{"provider":{"api_key":"secret-value"},"theme":"dark"}', encoding="utf-8")
            zip_path = root / "backup.zip"

            with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED) as archive:
                app.add_to_zip(archive, settings)

            with zipfile.ZipFile(zip_path) as archive:
                content = archive.read("cc-switch/settings.json").decode("utf-8")

            self.assertNotIn("secret-value", content)
            self.assertIn('"api_key": "***REDACTED***"', content)
            self.assertIn('"theme": "dark"', content)

    def test_remote_fix_commands_add_or_update_origin(self) -> None:
        app = make_app(Path("C:/Users/example"))
        repo = "git@gitee.com:example/ai-agent-config.git"

        self.assertEqual(
            app.remote_fix_commands("", repo),
            [["chezmoi", "git", "--", "remote", "add", "origin", repo]],
        )
        self.assertEqual(
            app.remote_fix_commands("origin\tgit@gitee.com:other/config.git (fetch)\norigin\tgit@gitee.com:other/config.git (push)", repo),
            [["chezmoi", "git", "--", "remote", "set-url", "origin", repo]],
        )
        self.assertEqual(
            app.remote_fix_commands(f"origin\t{repo} (fetch)\norigin\t{repo} (push)", repo),
            [],
        )

    def test_ssh_keygen_command_uses_ed25519_without_passphrase(self) -> None:
        app = make_app(Path("C:/Users/example"))
        private_key = Path("C:/Users/example/.ssh/id_ed25519")

        command = app.ssh_keygen_command(private_key)

        self.assertEqual(
            command,
            [
                "ssh-keygen",
                "-t",
                "ed25519",
                "-C",
                "gitee-ai-agent-config",
                "-f",
                str(private_key),
                "-N",
                "",
            ],
        )

    def test_gitee_ssh_test_command_uses_batch_mode_and_timeout(self) -> None:
        app = make_app(Path("C:/Users/example"))

        command = app.gitee_ssh_test_command()

        self.assertIn("BatchMode=yes", command)
        self.assertIn("ConnectTimeout=15", command)
        self.assertIn("StrictHostKeyChecking=accept-new", command)
        self.assertEqual(command[-1], "git@gitee.com")

    def test_tree_rows_to_text_supports_copyable_status_details(self) -> None:
        app = make_app(Path("C:/Users/example"))

        text = app.table_rows_to_text(
            [
                ("工具状态", "完成", "Git 和 chezmoi 命令均可用"),
                ("初始化", "需处理", "源目录存在但不是 Git 仓库"),
            ]
        )

        self.assertEqual(
            text,
            "工具状态\t完成\tGit 和 chezmoi 命令均可用\n初始化\t需处理\t源目录存在但不是 Git 仓库",
        )

    def test_backup_sources_exclude_codex_sessions_by_default(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            (app.codex_home / "sessions").mkdir(parents=True)
            (app.codex_home / "archived_sessions").mkdir(parents=True)
            (app.codex_home / "session_index.jsonl").parent.mkdir(parents=True, exist_ok=True)
            (app.codex_home / "session_index.jsonl").write_text("{}", encoding="utf-8")

            sources = {path.relative_to(root).as_posix() for path, _note in app.get_backup_sources() if path.exists()}

            self.assertNotIn(".codex/sessions", sources)
            self.assertNotIn(".codex/archived_sessions", sources)
            self.assertNotIn(".codex/session_index.jsonl", sources)

    def test_backup_sources_include_codex_sessions_when_enabled(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)
            app.include_sessions = True
            (app.codex_home / "sessions").mkdir(parents=True)
            (app.codex_home / "archived_sessions").mkdir(parents=True)
            (app.codex_home / "session_index.jsonl").parent.mkdir(parents=True, exist_ok=True)
            (app.codex_home / "session_index.jsonl").write_text("{}", encoding="utf-8")

            sources = {path.relative_to(root).as_posix() for path, _note in app.get_backup_sources() if path.exists()}

            self.assertIn(".codex/sessions", sources)
            self.assertIn(".codex/archived_sessions", sources)
            self.assertIn(".codex/session_index.jsonl", sources)

    def test_restore_archive_entry_targets_are_safe_and_map_project_dirs(self) -> None:
        with tempfile.TemporaryDirectory() as temp_dir:
            root = Path(temp_dir)
            app = make_app(root)

            self.assertEqual(
                app.restore_target_for_archive_name("codex/skills/foo/SKILL.md"),
                app.codex_home / "skills" / "foo" / "SKILL.md",
            )
            self.assertEqual(
                app.restore_target_for_archive_name("cc-switch/skills/bar/SKILL.md"),
                app.cc_switch_home / "skills" / "bar" / "SKILL.md",
            )
            self.assertIsNone(app.restore_target_for_archive_name("../secrets.txt"))
            self.assertIsNone(app.restore_target_for_archive_name("codex/../auth.json"))
            self.assertIsNone(app.restore_target_for_archive_name("codex"))
            self.assertIsNone(app.restore_target_for_archive_name("cc-switch"))

    def test_pyinstaller_spec_uses_project_relative_source_path(self) -> None:
        spec = Path("AIConfigSync.spec").read_text(encoding="utf-8")

        self.assertNotIn("E:\\AI\\AIConfigSync", spec)
        self.assertIn("SPECPATH", spec)


if __name__ == "__main__":
    unittest.main()
