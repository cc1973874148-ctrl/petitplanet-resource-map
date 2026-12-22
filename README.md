# 星布谷地资源地图 · yueying维护版

**v1.1.0.3 · Windows x64 · 非官方个人维护**

本仓库独立维护 Windows 启动器和完整地图网页，主分支为 `main`。

> **使用风险**　工具使用 Windows PSS 创建游戏进程的快照并读取克隆数据。抓取可能造成游戏卡顿，也可能违反游戏用户协议、触发反作弊或导致账号受限。请在决定是否启动服务前阅读风险说明。没有任何账号安全保证。

<img src="docs/previews/launcher.png" alt="yueying维护版启动器主界面" width="900">

## 已有 Windows 便携包

1. 退出旧启动器及其托盘进程，保留旧版目录。将整个 ZIP 解压到新的可写文件夹。
2. 双击 **星布谷地资源地图.exe**。解压后的第一层只有这个入口和 **程序文件** 文件夹，请将两者保存在一起。需要 .NET Framework 4.8，便携包已带 Python。详细说明在 `程序文件/使用说明.txt`。
3. 普通启动时会询问运行权限。选 **否** 继续使用普通权限。仅当游戏已使用管理员权限，且你信任整个解压目录时，才选 **是** 并核对 Windows 的确认提示。选 **取消** 退出地图。在 Windows 确认时撤销授权则保留普通启动。
4. 查看启动器顶部的权限标记，核对区服，点击 **启动服务**。阅读并确认风险后，点击 **打开资源地图**。
5. 等星球加载好后点击 **单次抓取**。第一次抓取还要生成地形。切换星球后可再次抓取。

地图直接打开，无公告或更新弹窗。更换版本时先退出旧版，将收到的新 ZIP 完整解压到新目录。

关闭网页后本地服务仍会运行。用完请点击 **停止服务** 或退出启动器。正常停服会清理临时地图，保留图鉴进度、主题和间隔偏好。

## 界面与操作

**持续抓取** 默认关闭。可选 5、10、15、20、25、30、45、60、90 或 120 秒。建议先选 30 秒，进度条按服务端倒计时前进。仅切换间隔不会启动已停止的任务。点击停止后，已在进行的抓取可完成。

<img src="docs/previews/controls.png" alt="持续抓取设为 30 秒，距离下一次抓取还剩 12 秒" width="405">

**底部操作栏** 左侧可收起，给地图腾出空间。点击 **展开** 恢复操作栏。网页会记住这项选择。

<img src="docs/previews/bar.png" alt="展开后的地图操作栏，最左侧为收起按钮" width="880">

<img src="docs/previews/bar-collapsed.png" alt="收起后只保留展开按钮" width="64">

**抓取失败时** 点击网页的 **复制简短结果** 或启动器的 **复制错误摘要**。上一次成功的地图在本次服务内仍可查看。明确的资源不足或权限错误会暂停持续抓取，处理后请先手动试一次。

<img src="docs/previews/feedback.png" alt="模拟的提交额度不足提示和复制简短结果按钮" width="312">

<img src="docs/previews/permissions.png" alt="模拟的打开游戏时被拒绝访问提示，错误码 5" width="312">

两个示例均使用模拟数据。摘要显示版本、触发方式、失败阶段、原因和可用的错误码。权限和文件错误省略内存读数。打开游戏被拒绝时，启动器还会附上地图自身的运行权限。原始日志和 `程序文件/state/` 可能包含用户信息，请勿公开。

| 现象 | 可以先检查什么 |
| --- | --- |
| 错误码 1455 | 打开任务管理器的「性能 → 内存 → 已提交」，核对已提交值与上限以及页面文件所在盘的剩余空间。物理可用内存和提交余量是两个指标。 |
| 错误码 1450 | Windows 报告系统资源不足。先关闭不需要的程序，再根据摘要判断。 |
| 打开游戏 · 错误码 5 | Windows 拒绝访问游戏进程。先核对启动器顶部的权限标记。需要切换时请从托盘退出再打开。权限一致仍被拒绝时，请停止重试，不要关闭安全防护。 |
| 读写文件或保存数据失败 | 确认已完整解压到独立可写目录，检查只读属性和文件占用。 |
| 无法确认图鉴归属 | 保留各账号的历史。请在当前账号成功抓取图鉴，确认显示正确后再清除缓存。 |
| 端口 8791 已占用 | 退出旧地图服务，确认端口空闲后启动。服务仅监听本机。 |
| 旧页面提示服务更换 | 刷新网页连接当前服务，避免旧标签页误操作另一份地图。 |

参阅微软的 [Windows 错误码说明](https://learn.microsoft.com/en-us/windows/win32/debug/system-error-codes--1300-1699-) 和 [系统提交限制说明](https://learn.microsoft.com/en-us/troubleshoot/windows-client/performance/introduction-to-the-page-file)。本程序不会自动修改页面文件、系统设置或游戏文件，也没有新增键鼠监听或前台焦点判断。

## 从源码构建

公开仓库只维护源码、说明和界面示例。GitHub 的源码 ZIP 不包含 Windows 运行环境和地图资源。使用者仅通过手动替换压缩包升级，软件没有在线更新通道。

在 Windows x64 准备 .NET 8 SDK、.NET Framework 4.8 开发组件或对应的 NuGet 引用程序集，以及用于打包的 Python 3.10 或更高版本。下载上游 [v1.0.6.2 原始 Windows 压缩包](https://github.com/WeskNissenFOX/petitplanet-resource-map/releases/download/v1.0.6.2/PetitPlanet-Resource-Map-v1.0.6.2-windows-x64.zip)，将它放到仓库上一级目录并命名为 `seed.zip`。无需运行旧包。

在仓库根目录依次执行，任一步失败请先处理错误。

```powershell
dotnet build .\launcher\ResourceMapLauncher.csproj -c Release
python -B -m unittest discover -s tests -p "test_*.py" -v
python tools\build_portable.py --seed ..\seed.zip --output dist\星布谷地资源地图-yueying维护版-v1.1.0.3-Windows-x64.zip
```

打包脚本要求原包 SHA-256 为 `d22a1d9fb7000193a780c6e60be50d7eb265ad52b61e36fecee1e80dedc98fbb`。脚本只从中取运行时、页面资源、图标、通用表和名称，不使用旧启动器或本机抓取目录。启动器由当前项目构建，代码和使用说明取自当前工作树。开发文档、发布记录和页面预览不进入使用者的压缩包。生成后逐项读回校验，最后输出 ZIP 哈希。

网页测试使用 Node.js、Playwright、Chrome 和原包中的 Three.js。接口和剪贴板均由测试替代，无需打开游戏。将原包解压到仓库上一级的 `seed` 目录后执行。

```powershell
npm install --no-save --package-lock=false playwright
$env:THREE_JS_PATH = (Resolve-Path ..\seed\map-assets\vendor\three.min.js).Path
node tests\test_web.cjs
```

## 来源和许可

- [维护版变更记录](RELEASE_NOTES.md) · [源代码基线 v1.1.0](https://github.com/cc1973874148-ctrl/petitplanet-resource-map/tree/ef00e4e8363f4d7c67f133a24aef70022ac54d0e)
- 原作及修改遵循 [PolyForm Noncommercial 1.0.0](LICENSE)，仅限非商业用途。游戏内容及第三方资源的权利归相应权利人，详见 [素材及第三方许可](THIRD_PARTY_NOTICES.md)。
- Required Notice: Copyright (c) 2026 PetitPlanet Resource Map contributors
