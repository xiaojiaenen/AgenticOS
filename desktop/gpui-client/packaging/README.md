# AgenticOS Desktop 打包与分发（Windows）

## 构建分发包

```powershell
powershell -ExecutionPolicy Bypass -File .\packaging\build_package.ps1
```

脚本会以 `cargo build --release --offline` 构建 `workbench-desktop.exe`，把 exe、官方吉祥物 `.ico`、安装/卸载脚本与说明打入 `dist/AgenticOS-Desktop-win64.zip`。

## 安装

解压后以普通用户身份运行：

```powershell
powershell -ExecutionPolicy Bypass -File .\Install.ps1
```

安装器会：
- 复制 exe 和图标到 `%LOCALAPPDATA%\Programs\AgenticOS`
- 创建开始菜单与桌面快捷方式（使用官方吉祥物图标）
- 在 `HKCU\...\Uninstall\AgenticOSDesktop` 注册卸载入口（可在「设置 → 应用」中卸载）

卸载：运行同目录下的 `Uninstall.ps1`，或在 Windows 应用列表中卸载。

## 系统托盘

程序启动后在通知区域显示与主程序一致的吉祥物图标；点击可打开/恢复主窗口，右键菜单提供「打开 AgenticOS」与「退出」。托盘在 `src/tray.rs` 中通过 Win32 `Shell_NotifyIconW` 实现，不依赖 GPUI 未提供的托盘 API。

## 版本自检更新

登录时客户端会请求 `GET /api/v1/desktop/update`，将服务端版本与自身 `CARGO_PKG_VERSION` 比较。管理员在后端设置以下环境变量即可发布更新提示：

| 变量 | 说明 |
| --- | --- |
| `AGENTICOS_DESKTOP_UPDATE_VERSION` | 最新版本号（如 `0.2.0`） |
| `AGENTICOS_DESKTOP_UPDATE_URL` | 下载页或安装包地址（可选） |
| `AGENTICOS_DESKTOP_UPDATE_NOTES` | 更新说明（可选） |

客户端**不会自动下载或安装未签名二进制**，只提示并引导用户打开下载页。

## 代码签名

当前分发包未做 Authenticode 签名，首次运行可能触发 Windows SmartScreen 提示。正式发布需使用代码签名证书对 `workbench-desktop.exe` 执行 `signtool sign`，再重新打包。
