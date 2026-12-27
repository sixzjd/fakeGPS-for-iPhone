# FakeGPS v6.2.5 - iPhone 虚拟定位工具 | iOS GPS 模拟器

**中文** · [English](README_EN.md)

跨平台（macOS + Windows）iPhone 虚拟 GPS 定位工具。通过 USB 为 iPhone 设置虚拟定位，无需越狱和 Xcode。

想测试签到打卡或朋友圈的位置功能？可以用 FakeGPS 模拟不同地点，具体 App 是否接受模拟位置取决于其自身规则。

![macOS](https://img.shields.io/badge/macOS-FakeGPS.app-blue?logo=apple) ![Windows](https://img.shields.io/badge/Windows-FakeGPS.exe-blue?logo=windows) ![License](https://img.shields.io/badge/license-MIT-green)
> **关键词**：iPhone 虚拟定位、iOS GPS 模拟器、免越狱改定位、fakegps、虚拟定位工具、macOS 虚拟定位、Windows 虚拟定位、GPX 轨迹模拟

## 功能特性

- **虚拟定位**：将 iPhone 定位修改到世界上任意位置
- **简约 GUI**：基于 pywebview 的地图界面，高德瓦片 + Leaflet 渲染
- **地点搜索**：高德 API 关键词搜索，下拉框选结果
- **GPX 轨迹**：支持轨迹、路线和航点。播放时优先使用相邻轨迹点的时间差，其次使用记录的速度，两者都不可用时才使用备用播放速度（默认 5 km/h）。
- **坐标转换**：自动采用 GCJ-02（高德）→ WGS-84（GPS）偏移
- **检查更新**：启动时自动检查 GitHub Releases。可在「设置 → 通用」关闭启动检查或手动检查。
- **一键恢复**：停止模拟定位。建议保持 USB 连接，等停止命令发送后再拔掉数据线。
- **跨平台**：macOS（WebKit）+ Windows（Edge WebView2）
- **安卓支持(Beta)**：Android 12+ 同样免安装，通过 adb 的 test provider 注入（手机上不装任何 App）

## 下载安装

### 方式一：下载可执行文件（推荐）

前往 [Releases](https://github.com/sixzjd/fakeGPS-for-iPhone/releases/latest) 下载最新版本。

| 平台 | 文件 | 说明 |
|------|------|------|
| macOS | `FakeGPS-macOS.dmg` | 打开后将 FakeGPS 拖入 Applications |
| Windows | `FakeGPS-Windows-Setup.exe` | 安装时可选择目标路径 |

不需要安装 Python 或任何依赖。

> **Windows 用户注意**：FakeGPS 启动时会自动解除下载文件的锁定标记。如果弹出 SmartScreen 警告，点“更多信息” → “仍要运行”。程序启动时会请求一次管理员权限，用于 iOS 17+ 的 tunneld 隧道服务。

### 方式二：官网下载（推荐）

前往 [fakegps.sixzjd.sbs](https://fakegps.sixzjd.sbs) 下载 macOS 或 Windows 版本。

### 方式三：源码运行

```bash
git clone https://github.com/sixzjd/fakeGPS-for-iPhone.git
cd fakeGPS-for-iPhone
pip install -r requirements.txt
python run_gui.py
```

## 环境要求

### iPhone 设置
- 用**数据线**连接（部分线只支持充电）
- iPhone 上点击**信任此电脑**并输入密码
- iOS 16+ 需开启**开发者模式**（设置 → 隐私与安全性 → 开发者模式）
- iOS 17+ 首次设置位置时系统会请求一次管理员权限，用于 tunneld 隧道服务；**iOS 16 及以下不需要管理员权限**
- iOS 15/16 首次注入前会自动从 github.com 下载对应版本的开发者镜像（约 10 MB）

### 安卓 / 澎湃OS 设置 (Beta)
- **Android 12 及以上**。更低版本系统没有 `cmd location providers` 接口，需要自行安装 mock 应用。
- 开发者选项 → 打开 **USB 调试**，插入电脑后在手机上点 **"允许 USB 调试"**
- 手机上**不需要安装任何 App**
- **不需要另外安装 adb**：安装包已内置 adb。
- 小米（MIUI / 澎湃OS）额外需要开发者选项里的 **USB 调试（安全设置）**
- Android 会为通过测试提供程序注入的位置添加模拟标记，App 可以检查这一标记。

## 使用方式

> （可选）**配置高德 API Key（仅地点搜索需要）**
>
> 1. 打开 [高德开放平台控制台](https://console.amap.com/dev/key/app) 并注册/登录。
> 2. 创建应用，添加 **Web 服务** Key，复制 Key。
> 3. 点击右上角齿轮，进入「地图与搜索」，输入高德密钥并保存。
>
> 没有 Key 仍可直接点击地图或输入经纬度进行定位。

### 图形界面

```bash
python run_gui.py
```

- 交互式地图：点击地图选点，点 "Set Location" 即定位
- 高德 API 地点搜索（需配置 Key）
- 设备状态显示、预设地点快捷按钮
- GPX 轨迹播放、一键恢复真实定位

## 内置地点

| 地点 | 纬度 (WGS-84) | 经度 (WGS-84) |
| --- | ---: | ---: |
| 天安门 | 39.9073 | 116.391215 |
| 国贸CBD | 39.90775 | 116.455672 |
| 鸟巢 | 39.991497 | 116.390159 |
| 上海外滩 | 31.240807 | 121.485998 |
| 广州塔 | 23.109 | 113.319111 |
| 巴黎埃菲尔铁塔 | 48.8584 | 2.2945 |
| 纽约时代广场 | 40.7580 | -73.9855 |
| 东京塔 | 35.6586 | 139.7454 |
| 伦敦大本钟 | 51.5007 | -0.1246 |
| 罗马斗兽场 | 41.8902 | 12.4922 |

## 设置

双击地图左下角的坐标可输入 WGS-84 坐标，支持十进制度和度分秒。先输入纬度，再输入经度。确认后仅选点，点击「设置定位」后才会应用到设备。

点击右上角齿轮，或在 Mac 上按 Command + 逗号。界面采用深色主题，可选跟随系统语言、简体中文或 English。

- **通用**：启动时检查正式版本、退出时尝试恢复 iPhone 定位、记住地图位置和缩放级别。
- **地图与搜索**：选择自动、高德或全球底图，设置坐标格式、初始城市和高德密钥。自动模式在全球视野使用全球地图，放大后根据当前位置切换。
- **GPX 播放**：设置备用播放速度（km/h）、播放结束动作和地图跟随。使用应用内文件浏览器选择轨迹，也可以输入完整路径。
- **数据与维护**：清理前会显示确认框。清除所有缓存会移除保存的高德密钥、地图缓存、已保存视野、当前搜索、GPX 路径及应用日志。保留偏好设置、GPX 原文件和手机配对。恢复默认设置会保留密钥。
- **关于**：查看版本、发布说明及项目链接。

## 搜索配置

搜索功能使用高德 API，需要配置 Key：

1. 访问 https://console.amap.com/dev/key/app 注册账号
2. 创建应用，获取 **Web 服务** API Key
3. 在「设置 → 地图与搜索」中输入 Key，点击「测试」验证后保存

没有 Key 也可以手动输入坐标或点击地图定位。

## Windows 说明

- 需要安装 [Apple Devices](https://apps.microsoft.com/store/detail/apple-devices/9NP83LWLPZ9K)（Apple 设备）
- tunneld 需以管理员身份运行
- 首次运行 exe 可能触发 SmartScreen 警告，点击"仍要运行"即可

## 技术栈

| 组件 | 说明 |
|------|------|
| [pymobiledevice3](https://github.com/doronz88/pymobiledevice3) | iOS 设备通信（USB + tunneld） |
| [pywebview](https://pywebview.flowrl.com/) | 系统原生 WebView（WebKit / Edge WebView2） |
| [Leaflet](https://leafletjs.com/) | 开源地图渲染 |
| [高德地图](https://www.amap.com/) | 地图瓦片 + POI 搜索 |
| [PyInstaller](https://pyinstaller.org/) | 打包为独立可执行文件 |

## 构建

```bash
pip install pyinstaller
pyinstaller packaging/fakegps.spec --clean -y
# 产物在 dist/ 目录
```

macOS 产出 `FakeGPS.app`，Windows 产出 `FakeGPS/` 文件夹。

本地打包如需内置 ADB，请先将对应系统的 [Android SDK Platform-Tools](https://developer.android.com/tools/releases/platform-tools) 解压到 `vendor/platform-tools/`。GitHub Actions 会自动下载。

提交到 main 或提交 PR 时，CI 会校验版本、运行测试并构建两个平台的安装包。准备发布时，在 GitHub Actions 的 CI 页面选择 main，手动运行并输入与 `fakegps/__init__.py` 一致的版本号（如 `X.Y.Z`）。两个安装包通过测试和 SHA256 校验后，工作流会创建 Release 草稿，供真机验收后发布。


## 常见问题

### fakeGPS 是什么？
fakeGPS 是一款跨平台（macOS + Windows）iPhone 虚拟定位工具，可以通过 USB 将 iPhone 的 GPS 定位修改到世界上任意位置。免越狱、无需 Xcode，提供图形界面地图交互。

### 使用 fakeGPS 需要越狱吗？
完全不需要。fakeGPS 基于 pymobiledevice3 协议与 iPhone 通信，不需要在 iPhone 上安装任何 App 或进行越狱操作。

### fakeGPS 支持哪些 iOS 版本？
iOS 15 及以上。iOS 15/16 走 lockdown 的 `com.apple.dt.simulatelocation` 服务，**不需要管理员权限**（iOS 16+ 仍需在手机上开启开发者模式）；iOS 17+ 改走 tunneld 隧道，由 GUI 自动启动，首次会请求一次管理员权限。

### 安卓手机能用吗？
Android 12 及以上可以直接用，手机上不装任何 App——通过 adb 的 test provider 接口注入。Android 11 及以下暂不支持（该系统版本没有这个接口，需要装一个手机端 mock 应用）。

### 鸿蒙支持吗？
HarmonyOS 2/3/4 走的是安卓那套接口，理论上同样可用。**HarmonyOS NEXT（5/6）不支持**：华为已在该系统版本中移除"选择模拟位置信息应用"，且模拟位置权限只开放给系统应用，这是厂商在产品层面关掉的，软件绕不过去。

### 修改的位置会被发现吗？
**有可能。** iOS 15 及以上的 App 可通过 [`isSimulatedBySoftware`](https://developer.apple.com/documentation/corelocation/cllocationsourceinformation/issimulatedbysoftware) 检查软件模拟标记，Android 12 及以上的 App 可通过 [`Location.isMock()`](https://developer.android.com/reference/android/location/Location#isMock()) 检查模拟标记。打卡、银行、游戏等 App 是否检查和拒绝模拟位置，取决于各自规则。

### 为什么恢复真实定位后，地图还停在原来的位置？

停止模拟后，手机可能还在等待新的定位结果。请先保持 USB 连接，轻点 iPhone「地图」里的定位箭头回到当前位置。如果蓝色圆圈较大，表示当前位置仍是估算值。可参考 [Apple 定位服务说明](https://support.apple.com/zh-cn/102515)。

### 如何安装 fakeGPS？
推荐从 [GitHub Releases](https://github.com/sixzjd/fakeGPS-for-iPhone/releases/latest) 或官网 [fakegps.sixzjd.sbs](https://fakegps.sixzjd.sbs) 下载可执行文件，开箱即用；也可以克隆源码运行。

### 支持哪些城市的地标？
内置北京、上海、广州、巴黎、纽约、东京、伦敦和罗马的 [10 个地点](#内置地点)。点击预设会直接将位置应用到设备。


## 免责声明

本工具仅供学习和研究使用。使用者应遵守当地法律法规。使用本工具所产生的一切后果由使用者自行承担。

## License

MIT
