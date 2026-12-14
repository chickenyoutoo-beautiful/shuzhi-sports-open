# 适配其他学校《数智体育》全流程手册

不同高校的《数智体育》客户端大多由同一套 DCloud（UniApp）方案打包定制，核心差异主要集中在以下 6 处：

1. **Android 包名与 UniApp ID**（如 `uni.UNIxxxxxxx` 与 `__UNI__xxxxxxx`）
2. **学校后台域名与接口前缀**（如 `https://ty.xxx.edu.cn/app` + `/tyapi/mobile`）
3. **校区/场地列表与电子围栏多边形**（`venueName`、`venueId`、`eventId`、`venueRange`）
4. **UI 按钮文案、页面路由与分辨率坐标**（1080×1920 基准）
5. **开跑前置校验弹窗**（人脸签到、锻炼时段、协议确认框）
6. **最小有效里程与学期时间窗**

本项目已经将上述差异全部抽象到 **`school_profile.json`**，并让 **LSPosed 模块自动跟随作用域包名**，因此适配一所新学校通常只需要 **10～20 分钟**，无需改写主流程代码。

---

## 第一步：确认 App 包名与页面特征

1. 启动已开启 Root + ADB 的单台模拟器（建议分辨率固定为 **1080×1920，DPI 320/480**）。
2. 在模拟器内安装并打开本校《数智体育》App。
3. 在电脑终端执行探测脚本：

```bash
python tools/inspect_ui.py --serial 127.0.0.1:16384 --shot home.png
```

记录输出中的关键字段：
- `前台包名` → 填入 `school_profile.json` 的 `app.pkg`
- `前台Activity` → 填入 `app.activity`（UniApp 通常为 `io.dcloud.PandoraEntry`）
- `UniApp ID` → 填入 `app.uni_appid`（如 `__UNI__ABCDEF0`，留空也会自动按包名推导）
- `当前页面路由` → 核对 `pages.home` / `pages.login` / `pages.exercise` / `pages.map`

---

## 第二步：配置 LSPosed 模块作用域（无需重编译）

1. 按 [EMULATOR_SETUP.md](EMULATOR_SETUP.md) 编译并安装 `android/shuzhi-tracker/out/shuzhi-tracker.apk`。
2. 打开模拟器内的 **LSPosed 管理器 → 模块 → 数智轨迹**：
   - 打开模块开关；
   - 在**作用域列表**里勾选第一步查到的**本校《数智体育》App 包名**。
3. 强停并重启本校 App，在电脑终端验证注入日志：

```bash
adb -s 127.0.0.1:16384 logcat -d -s LSPosedFramework:I | findstr ShuZhiFix
```

看到类似输出即代表注入成功：
```
[ShuZhiFix] hooking uni.UNIXXXXXXX proc=uni.UNIXXXXXXX
[ShuZhiFix] track hook v9 installed pkg=uni.UNIXXXXXXX ...
```

> **提示**：如果本校 App 在启动时仍提示「应用不能运行到模拟器」，可点击控制台上的「检测/修补模拟器限制」按钮（或 `POST /patch`），自动修补 `/data/data/<pkg>/files/apps/<uni_appid>/www/app-service.js` 中的 `isSimulator()` 逻辑。

---

## 第三步：一键探测本校场地、围栏与平台地址

先在模拟器里**手动登录一次**本校《数智体育》App，使 App 在私有数据库 `DCStorage` 中写入 `configUrl` 和 `sysToken`，然后运行：

```bash
python tools/probe_campus_venues.py \
  --adb 127.0.0.1:16384 \
  --pkg uni.UNIXXXXXXX \
  --school-name "某某大学" \
  --write-profile school_profile.json
```

脚本会以**完全只读**方式完成以下工作：
1. 读取 `DCStorage` 中的 `configUrl`（自动填入 `api.base_url`）；
2. 调用 `getExerciseEvent` → `getExerciseLocationAreas` → `getPolygonsMarker`；
3. 提取每个校区的 `venueName`、`venueId`、`eventId` 与电子围栏多边形 `fence`；
4. 自动计算**完全落入围栏内部**的推荐标准操场参数（`center`, `a`, `b`, `rot`）；
5. 直接生成可运行的 `school_profile.json`！

### 如果 `probe_campus_venues.py` 报错怎么办？

| 现象 | 排查方式 |
|---|---|
| 提示找不到 `DCStorage` | 确认模拟器已开启 Root 且 `--pkg` 拼写正确；非 DCloud 系 App 需改写 `shuzhi_runs.py` 中的本地存储读取方式 |
| 提示平台返回 404 / 非 JSON | 打开 `adb logcat -s ShuZhiNet:I`，在 App 里点一次「跑步 / 记录」，观察真实接口路径前缀，通过 `--prefix` 传入 |
| 学校没有围栏（自由跑模式） | 直接复制 `school_profile.example.json` 为 `school_profile.json`，在网页地图上点击本校操场中心获取经纬度填入 `campuses.*.center`，`fence` 留空 `[]` 即可 |

---

## 第四步：逐页校对 UI 文案与坐标

在不同学校或不同版本的《数智体育》中，按钮文案或坐标可能略有偏移。建议按顺序打开以下 4 个页面，分别运行一次 `python tools/inspect_ui.py` 核对：

| 流程节点 | 对应 `school_profile.json` 配置项 | 说明 |
|---|---|---|
| 登录页 | `pages.login`, `coords.agree_checkbox`, `coords.login_submit` | 优先按 `EditText` 和「登录」可见文本自动点击，坐标作兜底 |
| 首页 → 课外锻炼 | `pages.home`, `texts.exercise_entry`, `coords.exercise_entry` | 部分学校叫「阳光长跑」「课外跑」，改 `texts.exercise_entry` 即可 |
| 选场地弹窗 | `texts.venue_list_hint`, `texts.place_confirm_title`, `texts.notice_title`, `coords.venue_ok`, `coords.place_ok`, `coords.notice_ok` | 按可见场地名点击，读不到文字时按 `venue_item`/`venue_item2` 位置步进 |
| 跑步地图页 | `pages.map`, `coords.go_btn`, `coords.pause_btn`, `coords.stop_btn`, `coords.dialog_ok`, `thresholds.go_yellow` | 若 GO 按钮不是黄色，按截图 RGB 调整 `thresholds.go_yellow` |

修改 `school_profile.json` 后，无需重启服务，直接在网页右上角点**「重载配置」**（或 `POST /api/config/reload`）即可生效。

---

## 第五步：验证核心闭环（建议顺序）

1. **轨迹注入验证**：在控制台点「生成并下发轨迹（钉在起点）」→ 打开 App 跑步地图页，确认蓝点定位精确落在操场起点且在围栏内。
2. **网络日志验证**：在电脑运行 `adb logcat -s ShuZhiNet:I`，确认点击 GO 后能看到 `startExercise` 响应（如果有该日志，刷脸/开跑判定会达到最高准确率）。
3. **刷脸与重试验证**：点击控制台「开始跑步」→ 观察是否进入 `NEED_FACE` → 完成刷脸后点「刷脸完成 · 重试」→ 确认进入 `RUNNING` 且绿线沿操场平滑移动。
4. **暂停 / 继续 / 结束验证**：点击暂停/继续确认速度归零与平滑恢复，最后点「结束跑步」确认能自动完成「暂停 → 长按结束 → 确定」。

---

## 第六步：把你的学校适配分享给社区（可选）

如果你想把自己学校的脱敏配置提交 PR 到 `profiles/` 目录：

1. 将 `school_profile.json` 另存为 `profiles/<school_slug>.json`；
2. **务必移除任何个人学号、token、本机路径（`runtime.mumu_manager` 留空）**；
3. 运行脱敏扫描与单测：
   ```bash
   python scripts/check_secrets.py
   python -m unittest discover -s tests -v
   ```
4. 提交 PR，注明适用的学校名称、App 版本号与已验证的功能项。
