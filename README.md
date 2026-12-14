# 数智体育 · 单模拟器开源控制台（shuzhi-sports-open）

一套面向**单台模拟器个人学习、自动化测试与跨高校分支适配**的轻量开源项目：
通过本地网页控制台驱动单台 Android 模拟器（如 MuMu 12）运行各高校《数智体育》（DCloud / UniApp 系）客户端，完成登录、场地选择、刷脸等待与重试、围栏内拟真轨迹回放、里程校准与自动结束。

> 本仓库为**纯单机精简开源版**：
> - **无上游账号中心 / 无 SSO / 无多租户 / 无卡密计费 / 无支付打赏 / 无云端边缘反代**；
> - 默认仅监听 `127.0.0.1:8765`，所有运行状态与配置仅保存在本地；
> - 所有学校差异项统一抽离到 `school_profile.json`，LSPosed 模块支持**动态包名**，无需为不同学校硬编码重编译 APK。

---

## 核心架构

```
┌──────────────────┐   HTTP (127.0.0.1)   ┌───────────────────────┐   ADB / u2   ┌───────────────────────┐
│ 本地网页控制台    │ ◄──────────────────► │ shuzhi_server.py      │ ───────────► │ 单台 Android 模拟器    │
│ web/index.html   │                      │ shuzhi_core.py        │              │ (如 MuMu 12, Root)    │
│ web/tracker.html │                      │ shuzhi_profile.py     │ ◄─────────── │ 目标高校《数智体育》App │
└──────────────────┘                      │ shuzhi_route.py       │   logcat /   │ + com.shuzhi.tracker  │
                                          │ shuzhi_runs.py        │   screencap  │   (LSPosed 通用模块)   │
                                          └───────────────────────┘              └───────────────────────┘
```

---

## 目录结构

```
shuzhi-sports-open/
├─ school_profile.example.json   学校适配配置模板（复制为 school_profile.json 使用）
├─ profiles/                     社区高校适配预设目录（PR 共享各校脱敏配置）
├─ shuzhi_profile.py             统一学校配置加载器（包名/接口/校区/围栏/坐标/阈值）
├─ shuzhi_route.py               拟真轨迹生成器（操场/椭圆/圆角矩形/围栏内收/随机 seed）
├─ shuzhi_core.py                单模拟器自动化核心（Ui + TrackWatcher + SingleRunner）
├─ shuzhi_runs.py                本地跑步账本 + rundata.db 读取 + 平台成绩单只读对账
├─ shuzhi_server.py              本地轻量 HTTP 服务（仅 127.0.0.1）
├─ ocr.ps1                       Windows 原生 OCR（读取 App 顶部公里数）
├─ web/
│  ├─ index.html                 单模拟器控制台界面
│  └─ tracker.html               Leaflet 交互式轨迹编辑器 & 实时轨迹回显
├─ android/
│  ├─ libs/                      XposedBridge API 82 & Shizuku 依赖 jar
│  └─ shuzhi-tracker/            通用 LSPosed 轨迹与模拟器兼容模块（动态包名，免改代码适配他校）
├─ tools/
│  ├─ inspect_ui.py              新学校适配助手：探测包名、UniApp ID、页面路由与 UI 坐标
│  └─ probe_campus_venues.py     跨校只读探测：自动抓取本校场地、围栏并生成 school_profile.json
├─ scripts/
│  ├─ start.ps1                  Windows 一键启动脚本
│  └─ check_secrets.py           提交前敏感信息与隐私残留扫描器
├─ docs/
│  ├─ ADAPTATION_GUIDE.md        ★ 适配其他学校《数智体育》全流程手册
│  ├─ EMULATOR_SETUP.md          单 MuMu 模拟器 + Root / LSPosed 环境搭建手册
│  └─ ARCHITECTURE.md            核心原理、状态机与协议说明
└─ tests/                        单元测试与本地 HTTP API 冒烟测试
```

---

## 快速开始（5 步跑通）

### 1. 准备 Python 环境与模拟器

- Python 3.10+，安装依赖：
  ```bash
  pip install -r requirements.txt
  ```
- 安装单台 MuMu 模拟器并配置 Root + LSPosed + `shuzhi-tracker.apk`，详见 [docs/EMULATOR_SETUP.md](docs/EMULATOR_SETUP.md)。

### 2. 编译并安装通用 LSPosed 模块

```powershell
cd android\shuzhi-tracker
.\build-app.bat
adb -s 127.0.0.1:16384 install -r out\shuzhi-tracker.apk
```
在模拟器内打开 **LSPosed 管理器 → 模块 → 数智轨迹 → 启用并勾选本校《数智体育》App 作用域**，重启目标 App 即可生效（无需修改任何 Java 包名硬编码）。

### 3. 一键探测并生成本校 `school_profile.json`

1. 在模拟器中打开并手动登录一次本校《数智体育》App；
2. 探测包名与页面结构：
   ```bash
   python tools/inspect_ui.py --serial 127.0.0.1:16384
   ```
3. 自动抓取本校场地、平台围栏与推荐跑道参数并写入配置：
   ```bash
   python tools/probe_campus_venues.py --adb 127.0.0.1:16384 --pkg <你的App包名> --school-name "XX大学" --write-profile school_profile.json
   ```

详细适配步骤与疑难排查见 [docs/ADAPTATION_GUIDE.md](docs/ADAPTATION_GUIDE.md)。

### 4. 启动本地控制台

```bash
python shuzhi_server.py --host 127.0.0.1 --port 8765
# Windows 也可以直接运行：
powershell -ExecutionPolicy Bypass -File scripts\start.ps1
```
浏览器打开 `http://127.0.0.1:8765/` 即可使用。

### 5. 运行测试与提交前脱敏检查

```bash
python -m unittest discover -s tests -v
python scripts/check_secrets.py
```

---

## 本地 HTTP 接口一览

| 分组 | 接口 | 说明 |
|---|---|---|
| 配置 | `GET /health` `GET /api/config` `POST /api/config/reload` | 健康检查与动态重载 `school_profile.json` |
| 环境 | `POST /emulator/boot` `GET /lsposed/check` `POST /lsposed/fix` `POST /patch` `GET /dump` | 模拟器启动、LSPosed 检测、模拟器补丁与 UI Dump |
| 账号 | `POST /login` `POST /switch` `POST /logout` | 本机登录、切号、退出清数据 |
| 校区/轨迹 | `GET/POST /campus` `GET /track` `GET /sim/status` `POST /sim/apply` `POST /sim/speed` `POST /sim/vary` `POST /sim/pin` `POST /sim/stop` `POST /sim/target` | 校区切换、路线生成、调速/波动、定点与目标里程 |
| 跑步控制 | `POST /run/start` `POST /run/retry` `POST /run/pause` `POST /run/resume` `POST /run/finish` | 开跑、刷脸后重试、暂停/继续、结束 |
| 账本 | `GET /runs` `GET /runs/summary` `GET /runs/app` | 本地跑步账本与 App 平台成绩单只读查询 |

---

## 许可协议（禁止商用）

本项目采用 **[PolyForm Noncommercial License 1.0.0](LICENSE)**（SPDX: `PolyForm-Noncommercial-1.0.0`）非商用软件许可协议：

- **允许**：个人学习、研究、测试、自用、Fork 与分支二次开发、适配其他高校并以非商用方式分享（分发时须保留 `LICENSE` 与 `Required Notice`）。
- **禁止**：任何形式的商业用途（包括但不限于代跑收费、售卖卡密/授权/激活码、付费部署、商业托管服务或集成至商业软件中），未经作者书面许可严禁商用。

---

## 免责声明

本项目仅用于 Android 自动化测试、UI 自动化框架（uiautomator2）、Xposed/LSPosed 定位与传感器机制学习以及跨版本适配研究。
- 本项目不包含、不分发任何高校 App 安装包、账号凭据、平台私有接口密钥或绕过商业授权的代码；
- 请遵守所在学校管理规定与相关法律法规，任何使用后果由使用者自行承担。
