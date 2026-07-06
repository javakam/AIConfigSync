# AIConfigSync

AIConfigSync 是一个面向 Windows 的 AI 配置同步管家，用于备份、迁移和同步 Codex / ccswitch 等 AI 工具的本地配置。

它通过 chezmoi + Git 仓库管理配置文件，并内置 Git、chezmoi、SSH、公钥、仓库访问、初始化、备份、恢复、拉取、应用和推送等常用流程。

## 能做什么

- 管理 Codex / ccswitch 的安全配置、skills、rules、memories 和 MCP 片段。
- 一键检测 Git、chezmoi、SSH、仓库地址、源仓库状态和同步状态。
- 自动修复常见初始化问题，例如 chezmoi 源目录存在但不是 Git 仓库。
- 支持 Gitee / Git 私有仓库，通过 HTTPS 或 SSH 同步配置；同一仓库的 HTTPS / SSH clone 地址会按同一仓库识别。
- 支持生成 SSH 公钥、复制公钥、打开 Gitee SSH 设置页和测试 SSH 连接。
- 支持本地 zip 备份和恢复。
- 可选备份 Codex 会话历史。

## 安全边界

默认不会把以下高风险内容放进同步仓库或普通备份：

- `.codex/auth.json`
- `*.sqlite`、`*.sqlite-shm`、`*.sqlite-wal`
- `.codex/plugins/cache`
- `.codex/tmp`、`.codex/.tmp`
- `.cc-switch/logs`
- `.cc-switch/backups`
- SSH 私钥

`config.toml` 在 zip 备份中只写入脱敏副本。会话历史需要在“本地备份”页手动勾选。

## 公司电脑能不能直接用

可以把 `AIConfigSync.exe` 复制到公司 Windows 电脑上直接运行，不需要安装 Python。

但完整同步能力依赖以下外部条件：

- 公司电脑允许运行未签名 exe，或你能通过 Windows SmartScreen / 安全软件提示。
- 能访问目标 Git 仓库，例如 Gitee 或 GitHub。
- 能使用 `winget`、Git、OpenSSH、chezmoi，或允许本程序通过 winget 安装/修复 Git 和 chezmoi。
- 私有仓库需要完成 HTTPS 凭据登录，或把本机 SSH 公钥添加到仓库平台。
- 如果公司网络拦截 Git、SSH、HTTPS 代理或 winget，程序会打开，但安装、测试访问或同步可能失败，需要按日志处理。

首次在新电脑使用建议流程：

1. 打开 `AIConfigSync.exe`。
2. 填写你的配置仓库 clone 地址，支持 `https://gitee.com/<owner>/<repo>.git` 或 `git@gitee.com:<owner>/<repo>.git`。
3. 点击“保存仓库”。程序会把地址记录到 `%USERPROFILE%\AIConfigSync\settings.json`，下次启动会自动带出；同一仓库的 HTTPS / SSH 地址会合并为一条记录，不需要的记录可以点“删除记录”。
4. 点击“自检修复工具”。
5. HTTPS 仓库：点击“测试仓库”，按 Git 凭据提示登录。
6. SSH 仓库：点击“生成公钥”，复制到 Gitee/GitHub SSH Keys，再点击“测试 SSH”。
7. 点击“初始化/绑定”。如果状态已显示绑定到同一仓库，这个按钮会禁用，直接进入下一步。
8. 点击“拉取并应用”。
9. 后续日常使用“采集并推送”和“拉取并应用”。

## 常见问题

### chezmoi 包已安装但命令不可用

点击“自检修复工具”。程序会通过 winget 执行 force 修复安装，并清理安装缓存。

### SSH 提示 Permission denied (publickey)

说明 SSH 公钥还没有添加到仓库平台。点击“生成公钥”或“复制公钥”，把公钥添加到 Gitee/GitHub 的 SSH Keys 后再测试。

### 公司电脑无法安装 Git 或 chezmoi

通常是公司策略禁用了 winget、安装权限或网络访问。此时可以让管理员预装 Git 和 chezmoi，或切换到允许访问的网络环境。

### exe 被安全软件拦截

当前 exe 是 PyInstaller 打包的未签名程序，部分公司电脑会弹出安全提示。可以从源码重新构建，或后续增加代码签名。

## 开发

运行测试：

```powershell
python -m unittest -v
python -m py_compile .\ai_config_sync.py .\test_ai_config_sync.py
```

构建 exe：

```powershell
pyinstaller --clean --noconfirm --distpath . .\AIConfigSync.spec
```

## 项目文件

- `ai_config_sync.py`：主程序。
- `test_ai_config_sync.py`：单元测试。
- `AIConfigSync.spec`：PyInstaller 构建配置。
- `AIConfigSync.exe`：可直接运行的 Windows 打包产物。
