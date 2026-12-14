# 核心架构与运行原理

## 1. 模块分层

本项目采用 5 层解耦结构，彻底移除生产环境中的多租户、卡密、支付与中央服务器逻辑，只保留单机核心能力：

| 层 | 文件 | 职责 |
|---|---|---|
| 配置层 | `shuzhi_profile.py` + `school_profile.json` | 统一承载包名、UniApp ID、平台 URL、校区围栏、页面路由、文案、坐标、阈值与锻炼时段 |
| 轨迹层 | `shuzhi_route.py` | 生成操场（`stadium`）、椭圆（`ellipse`）、圆角矩形（`rect`）与围栏内收（`fence`）多圈平滑点表，支持 `seed` 随机化 |
| 注入层 | `android/shuzhi-tracker/` | LSPosed 模块：绕过常见模拟器/Root 检测，Hook 定位 SDK 与传感器，按广播指令动态读写目标 App 私有目录的 `track.txt` |
| 驱动层 | `shuzhi_core.py` + `shuzhi_runs.py` + `ocr.ps1` | 单模拟器状态机、UI 自动化、logcat 轨迹监听、OCR 里程校准、自动结束、本地账本与平台成绩单对账 |
| 交互层 | `shuzhi_server.py` + `web/index.html` + `web/tracker.html` | 本地 `127.0.0.1` HTTP API + 控制台前端 + Leaflet 地图预览与实时轨迹回显 |

---

## 2. 状态机与核心流程

```
INIT ──(/login)──► LOGGED_IN / HOME
                        │
                   (/run/start)
                        ▼
           生成随机路线 → 定位钉在起点(speed=0)
                        │
           课外锻炼 → 选场地 → 锻炼须知 → 点 GO
                        ▼
           ┌──── 检测拦截 / 刷脸 ────┐
           │                         │
      [需要刷脸]                [开跑成功]
           ▼                         ▼
       NEED_FACE                  RUNNING ◄──► PAUSED
           │                         │
   真人刷脸 + (/run/retry)      里程达标 / 手动结束
           └──────────────►     (/run/finish)
                                     ▼
                                暂停 → 长按结束 → 确定
                                → 钉住终点 → 写入本地账本
```

---

## 3. 轨迹注入协议（PC ↔ LSPosed 模块）

本机服务与模拟器内 `TrackHook` 通过 App 私有目录文件 + 定向广播通信，**全程无需重启 App**：

| 文件 / 广播 | 作用 |
|---|---|
| `/data/data/<pkg>/files/track_on` | 存在即开启定位注入 |
| `/data/data/<pkg>/files/track.txt` | 首部键值（`speed=`、`loop=`、`smooth=`、`fixed=`、`vary=`、`cadence=`）+ `lat,lng`（GCJ-02）点表 |
| `am broadcast -a com.shuzhi.track.SET -p <pkg> --es cmd reload` | 热重载 `track.txt`（仅在未开跑时调用，防止跑步中瞬移） |
| `am broadcast -a com.shuzhi.track.SET -p <pkg> --es cmd speed --ef speed 2.1` | 实时平滑调速（不重置当前里程与位置） |
| `am broadcast -a com.shuzhi.track.SET -p <pkg> --es cmd pause` / `resume` | 冻结 / 恢复当前轨迹点回放 |
| `am broadcast -a com.shuzhi.track.SET -p <pkg> --es cmd status` | 向 logcat 打印模块内部累计里程 `dist=...` |

---

## 4. 双重开跑/刷脸判定机制

由于 UniApp 地图页的 `uiautomator` 节点树经常滞后且人脸提示为原生对话框，`SingleRunner._detect_face()` 采用三级判定：

1. **NetHook 接口级确认（最高优先级）**：`NetHook` 只读监听 App 的 `/exerciseRecord/startExercise` 响应写入 `logcat`（tag `ShuZhiNet`），直接判断 `statusCode == 1` 或拦截提示文案。
2. **居中白卡视觉检测**：计算截屏中心区域高亮像素占比与整屏亮度均值，识别原生「请完成人脸签到」弹窗。
3. **顶部计时区帧差检测**：间隔 1.6s 采样顶部计时区像素变化率，在阈值 `[timer_diff, timer_diff_max]` 范围内确认秒表已开始走动。
