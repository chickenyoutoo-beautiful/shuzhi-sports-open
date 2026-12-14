# 单模拟器环境搭建指南（MuMu 12 + Root + LSPosed）

本文档说明如何在个人电脑上搭建单台模拟器运行环境，以完整复刻本项目的定位注入与自动化功能。

---

## 1. 基础环境要求

- **操作系统**：Windows 10/11（推荐，支持 `ocr.ps1` 原生里程 OCR 与 MuMu 12）；Linux/macOS 可运行全部非 Windows OCR 功能。
- **Python**：3.10 及以上（安装依赖：`pip install -r requirements.txt`）。
- **Android Platform-Tools（`adb`）**：将 `adb` 加入系统 `PATH`，或通过环境变量 `SHUZHI_ADB` 指定路径。
- **JDK 17/21 + Android SDK（仅编译 APK 时需要）**：安装 `platforms;android-34` 与 `build-tools;34.0.0`。

---

## 2. MuMu 模拟器单实例推荐配置

1. **分辨率**：竖屏 `1080 × 1920`，DPI `320` 或 `480`（与 `school_profile.example.json` 默认坐标一致）。
2. **网络设置**：**关闭「网络桥接」**，使用默认 NAT 模式，使 ADB 稳定监听在 `127.0.0.1:16384`。
3. **磁盘权限**：开启「系统盘可写」与「开启 Root 权限」。
4. **验证 ADB 与 Root**：
   ```powershell
   adb connect 127.0.0.1:16384
   adb -s 127.0.0.1:16384 shell su -c "id"
   # 预期输出：uid=0(root) gid=0(root)
   ```

---

## 3. 安装 Magisk / Kitsune Mask 与 LSPosed

为了让通用轨迹模块 `com.shuzhi.tracker` 正常注入目标 App，需要在模拟器中启用 Zygisk + LSPosed：

1. 在模拟器内安装支持模拟器的 Magisk / Kitsune Mask，并开启 **Zygisk**；
2. 刷入 **LSPosed（Zygisk 版）** 模块并重启模拟器；
3. 确认 LSPosed 守护进程已启动：
   ```powershell
   adb -s 127.0.0.1:16384 shell su -c "pidof lspd"
   ```
   有 PID 输出即表示 LSPosed 运行正常。

> **避坑提示**：在 MuMu 模拟器中，如果使用快捷“重启”后偶发 `LSPosed system service is not ready`，请先**彻底关闭模拟器实例**再重新启动，不要使用热重启。

---

## 4. 编译并安装 `shuzhi-tracker.apk`

### Windows
```powershell
set ANDROID_SDK_ROOT=C:\Users\<你的用户名>\AppData\Local\Android\Sdk
cd android\shuzhi-tracker
.\build-app.bat
adb -s 127.0.0.1:16384 install -r out\shuzhi-tracker.apk
```

### Linux / macOS
```bash
export ANDROID_SDK_ROOT="$HOME/Android/Sdk"
cd android/shuzhi-tracker
chmod +x build-app.sh
./build-app.sh
adb -s 127.0.0.1:16384 install -r out/shuzhi-tracker.apk
```

> 构建脚本首次运行时会自动在本地生成临时签名文件 `debug.keystore`（已在 `.gitignore` 中排除，不会进入 Git 仓库）。

---

## 5. 启用模块作用域与权限

1. 在模拟器中打开 **LSPosed 管理器 → 模块 → 数智轨迹**；
2. 启用模块开关，并在作用域中勾选**本校《数智体育》App**；
3. 如使用悬浮微调摇杆，可在模拟器设置中授予「数智轨迹」悬浮窗权限；
4. 强停并重新打开本校《数智体育》App，回到电脑控制台点击「检查 LSPosed」确认显示**已注入**。
