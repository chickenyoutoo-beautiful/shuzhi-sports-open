package com.shuzhi.bfix;

import java.io.BufferedReader;
import java.io.File;
import java.io.FileReader;
import java.util.ArrayList;
import java.util.List;

import de.robv.android.xposed.XC_MethodHook;
import de.robv.android.xposed.XposedBridge;
import de.robv.android.xposed.XposedHelpers;

/**
 * 轨迹注入 + 定位质量伪装。
 *
 * 思路参考开源模块 mokrrun / AnyDoor 的做法：不去改系统 LocationManager，
 * 而是直接 hook 高德 SDK 的数据对象 getter（APMLocation），这样无论上层
 * 从哪里读坐标/质量，拿到的都是我们的值。
 *
 * 配置（App 私有目录）：
 *   files/track_on    开关，存在=注入
 *   files/track.txt   路径点表（GCJ-02）
 *       speed=3.0     m/s
 *       loop=1        1=循环
 *       delay=0       起步前等待秒数
 *       39.908700,116.397500   起点
 *       ...
 */
public final class TrackHook {

    private static final String TAG = "[ShuZhiFix] ";
    private static volatile String activePkg = "";
    private static volatile String switchPath = "";
    private static volatile String configPath = "";

    private static final double CX = 116.397500;
    private static final double CY = 39.908700;
    private static final double RX = 0.00045;
    private static final double RY = 0.00060;

    private static volatile boolean installed = false;
    private static long firstMs = 0L;
    private static int count = 0;

    private static long cfgStamp = -1L;
    private static double[] cum = null;
    private static double[][] pts = null;
    private static double[] segMult = null;
    private static volatile int lastSegIdx = 0;
    private static volatile double[] posSnap = null;
    private static volatile long posSnapMs = 0L;
    private static double cfgSpeed = 3.0;
    private static boolean cfgLoop = false;
    private static double cfgDelay = 0.0;
    private static boolean cfgSmooth = true;
    private static double cfgVary = 0.0;
    private static int cfgCadence = 175;
    private static float cfgAcc = 4.0f;
    private static double cfgAlt = 8.0;
    private static volatile boolean paused = false;
    private static long diagMs = 0L;
    private static boolean cfgDiag = false;
    private static volatile double lastD = 0.0;
    private static volatile double startD = 0.0;
    private static volatile double brakeD0 = 0.0;
    private static volatile double offLat = 0.0;
    private static volatile double offLng = 0.0;
    private static boolean cfgFixed = false;
    private static double distAcc = 0.0;
    private static long lastTick = 0L;
    private static volatile boolean braking = false;
    private static long brakeStart = 0L;
    private static volatile double waveP1 = 0.7;
    private static volatile double waveP2 = 2.1;
    private static volatile double waveP3 = 4.3;
    private static volatile double waveP4 = 1.4;
    private static volatile double waveDrift = 0.0;
    private static volatile double lastVt = 1.95;

    private static volatile double waveStartBoost = 0.025;

    private static void randomizeWave() {
        try {
            java.util.Random r = new java.util.Random(System.nanoTime() ^ System.currentTimeMillis());
            waveP1 = r.nextDouble() * 6.283185307179586;
            waveP2 = r.nextDouble() * 6.283185307179586;
            waveP3 = r.nextDouble() * 6.283185307179586;
            waveP4 = r.nextDouble() * 6.283185307179586;
            // 贴合真机「前略快、后略慢」体能曲线（前 10% 约 +1.5%~+4%，后程平滑回落 -2%~-6%）
            waveStartBoost = 0.015 + r.nextDouble() * 0.025;
            waveDrift = -0.060 + r.nextDouble() * 0.045;
        } catch (Throwable ignored) {
        }
    }

    /** 高德会检查这些"虚拟定位类"包名，命中就降低定位可信度 */
    private static final String[] FAKE_PKGS = {
            "com.lexa.fakegps", "com.lexa.fakegpsdonate",
            "ru.gavrikov.mocklocations", "com.blogspot.newapphorizons.fakegps",
            "com.incorporateapps.fakegps.fre", "com.fakegps.mock",
            "com.cxorz.anywhere", "com.locusmimic.app",
            "com.lerist.fakelocation", "com.rongyok.fakelocation",
            "com.shuzhi.tracker"
    };

    private TrackHook() {
    }

    public static void install(ClassLoader cl) {
        install(cl, "");
    }

    public static void install(ClassLoader cl, String pkg) {
        if (pkg != null && pkg.length() > 0) {
            activePkg = pkg;
            switchPath = "/data/data/" + pkg + "/files/track_on";
            configPath = "/data/data/" + pkg + "/files/track.txt";
        }
        if (installed) {
            return;
        }
        installed = true;
        installReceiver();
        hookLocationGetters(cl);
        hookLocationInterval(cl);
        hookGnss(cl);
        hookLocationManager(cl);
        hookNetworkSources(cl);
        hookStepCount(cl);
        hookNfcBle(cl);
        hookAntiDetect(cl);
        hookDeviceSpoof(cl);
        hookNativeEnv(cl);
        hookWebView(cl);
        hideFakePackages(cl);
        XposedBridge.log(TAG + "track hook v9 installed pkg=" + activePkg + " (getter+gnss+lm+net+step+nfc+anti+spoof)");
    }

    // ------------------------------------------------ ④ NFC / 蓝牙

    private static volatile String bleName = "M6";
    private static volatile String bleMac = "C8:47:8C:11:22:33";
    private static Object scanCallback = null;
    private static Thread bleTicker = null;
    private static boolean bleErrLogged = false;

    private static void hookNfcBle(ClassLoader cl) {
        // ---------- NFC ----------
        try {
            Class<?> nfc = XposedHelpers.findClass("android.nfc.NfcAdapter", cl);
            XposedBridge.hookAllMethods(nfc, "isEnabled", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult(Boolean.TRUE);
                    }
                }
            });
            XposedBridge.hookAllMethods(nfc, "enableReaderMode", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    XposedBridge.log(TAG + "NFC enableReaderMode called");
                }
            });
            XposedBridge.hookAllMethods(nfc, "enableForegroundDispatch", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    XposedBridge.log(TAG + "NFC enableForegroundDispatch called");
                }
            });
            XposedBridge.log(TAG + "nfc isEnabled -> true");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " nfc hook skipped: " + t);
        }

        // ---------- 蓝牙：抓扫描回调，定期投喂假设备 ----------
        try {
            Class<?> ble = XposedHelpers.findClass("android.bluetooth.le.BluetoothLeScanner", cl);
            XposedBridge.hookAllMethods(ble, "startScan", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    try {
                        if (p.args != null) {
                            for (int i = 0; i < p.args.length; i++) {
                                Object a = p.args[i];
                                if (a != null && a.getClass().getName().contains("ScanCallback")) {
                                    scanCallback = a;
                                    XposedBridge.log(TAG + "BLE callback captured: "
                                            + a.getClass().getName());
                                    startBleTicker();
                                }
                            }
                        }
                        XposedBridge.log(TAG + "BLE startScan (args="
                                + (p.args == null ? 0 : p.args.length) + ")");
                    } catch (Throwable ignored) {
                    }
                }
            });
            XposedBridge.log(TAG + "ble scan observed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " ble hook skipped: " + t);
        }
    }

    /** 每秒投喂一次假 BLE 设备（名字/MAC 由配置 ble_name / ble_mac 指定） */
    private static void startBleTicker() {
        if (bleTicker != null) {
            return;
        }
        bleTicker = new Thread(new Runnable() {
            @Override
            public void run() {
                for (; ; ) {
                    try {
                        Thread.sleep(1000);
                    } catch (Throwable ignored) {
                        return;
                    }
                    try {
                        if (!enabled() || scanCallback == null) {
                            continue;
                        }
                        Class<?> devCls = XposedHelpers.findClass(
                                "android.bluetooth.BluetoothDevice", null);
                        Object dev = XposedHelpers.newInstance(devCls, bleMac);
                        try {
                            XposedHelpers.callMethod(dev, "setAlias", bleName);
                        } catch (Throwable ignored) {
                        }
                        Class<?> resCls = XposedHelpers.findClass(
                                "android.bluetooth.le.ScanResult", null);
                        Object res = XposedHelpers.newInstance(resCls, dev, null,
                                Integer.valueOf(-55),
                                Long.valueOf(System.currentTimeMillis() * 1000000L));
                        XposedHelpers.callMethod(scanCallback, "onScanResult",
                                Integer.valueOf(1), res);
                    } catch (Throwable t) {
                        if (!bleErrLogged) {
                            bleErrLogged = true;
                            XposedBridge.log(TAG + " ble fake err: " + t);
                        }
                    }
                }
            }
        });
        bleTicker.setDaemon(true);
        bleTicker.start();
    }

    // ------------------------------------------------ ⑤ Root / Xposed / 调试器 / 电量 / 运营商

    private static final ThreadLocal<Boolean> IN_EXISTS = new ThreadLocal<Boolean>();

    private static final String[] SU_PATHS = {
            "/system/bin/su", "/system/xbin/su", "/sbin/su", "/su/bin/su",
            "/system/app/Superuser.apk", "/system/app/SuperSU.apk",
            "/data/adb/magisk", "/data/adb/modules", "/system/xbin/daemonsu"
    };

    private static boolean isSensitivePath(String p) {
        if (p == null) {
            return false;
        }
        for (int i = 0; i < SU_PATHS.length; i++) {
            if (p.startsWith(SU_PATHS[i])) {
                return true;
            }
        }
        return false;
    }

    private static void hookAntiDetect(ClassLoader cl) {
        // 1) 隐藏 root 相关文件
        try {
            XposedHelpers.findAndHookMethod(java.io.File.class, "exists", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (IN_EXISTS.get() != null) {
                        return;                 // 防递归：enabled() 自己也要读文件
                    }
                    IN_EXISTS.set(Boolean.TRUE);
                    try {
                        if (enabled()) {
                            Object f = p.thisObject;
                            String path = (String) XposedHelpers.callMethod(f, "getAbsolutePath");
                            if (isSensitivePath(path)) {
                                p.setResult(Boolean.FALSE);
                            }
                        }
                    } catch (Throwable ignored) {
                    } finally {
                        IN_EXISTS.remove();
                    }
                }
            });
            XposedBridge.log(TAG + "root files hidden");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " root hook skip: " + t);
        }

        // 2) Debug.isDebuggerConnected -> false
        try {
            XposedHelpers.findAndHookMethod("android.os.Debug", cl, "isDebuggerConnected",
                    new XC_MethodHook() {
                        @Override
                        protected void afterHookedMethod(MethodHookParam p) {
                            if (enabled()) {
                                p.setResult(Boolean.FALSE);
                            }
                        }
                    });
            XposedBridge.log(TAG + "debugger check hidden");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " debug hook skip: " + t);
        }

        // 3) Xposed / LSPosed / frida 相关包查询 -> 包不存在
        try {
            Class<?> pmCls = XposedHelpers.findClass("android.app.ApplicationPackageManager", cl);
            XposedBridge.hookAllMethods(pmCls, "getPackageInfo", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    if (!enabled() || p.args == null || p.args.length == 0) {
                        return;
                    }
                    Object a0 = p.args[0];
                    if (!(a0 instanceof String)) {
                        return;
                    }
                    String n = (String) a0;
                    if (n.startsWith("de.robv.android.xposed") || n.contains("lsposed")
                            || n.contains("frida")) {
                        p.setThrowable(new android.content.pm.PackageManager.NameNotFoundException(n));
                    }
                }
            });
            XposedBridge.log(TAG + "xposed package lookup hidden");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " pkg hook skip: " + t);
        }

        // 4) 电量：容量固定 85%
        try {
            Class<?> bm = XposedHelpers.findClass("android.os.BatteryManager", cl);
            XposedBridge.hookAllMethods(bm, "getIntProperty", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (!enabled() || p.args == null || p.args.length == 0) {
                        return;
                    }
                    Object k = p.args[0];
                    if (k instanceof Integer && ((Integer) k) == 4) {   // BATTERY_PROPERTY_CAPACITY
                        p.setResult(Integer.valueOf(85));
                    }
                }
            });
            XposedBridge.log(TAG + "battery faked");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " battery hook skip: " + t);
        }

        // 5) 运营商：固定中国移动
        try {
            Class<?> tm = XposedHelpers.findClass("android.telephony.TelephonyManager", cl);
            XC_MethodHook opHook = new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult("46000");
                    }
                }
            };
            try {
                XposedHelpers.findAndHookMethod(tm, "getNetworkOperator", opHook);
            } catch (Throwable ignored) {
            }
            try {
                XposedHelpers.findAndHookMethod(tm, "getSimOperator", opHook);
            } catch (Throwable ignored) {
            }
            XposedBridge.log(TAG + "operator faked");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " operator hook skip: " + t);
        }
    }


    // ------------------------------------------------ ⑥ 设备指纹 / 多开环境伪装

    private static final String[][] HIDDEN_PATHS = {
            {"/dev/qemu_pipe", "1"}, {"/dev/socket/qemud", "1"}, {"/dev/qemu_trace", "1"},
            {"/system/lib/libc_malloc_debug_qemu.so", "1"},
            {"/system/lib64/libc_malloc_debug_qemu.so", "1"},
            {"/data/adb/ksu", "1"}, {"/data/adb/modules", "1"}, {"/sbin/ksu", "1"},
            {"/system/bin/ksud", "1"}, {"/data/adb/ksud", "1"},
            {"/data/local/tmp/module.apk", "1"}, {"/data/local/tmp/a.apk", "1"},
            {"/data/local/tmp/m.apk", "1"}, {"/data/local/tmp/u.sql", "1"}
    };

    private static boolean isHiddenPath(String path) {
        if (path == null) {
            return false;
        }
        for (int i = 0; i < HIDDEN_PATHS.length; i++) {
            if (path.startsWith(HIDDEN_PATHS[i][0]) || path.contains("frida")
                    || path.contains("xposed") || path.contains("magisk")) {
                return true;
            }
        }
        return false;
    }

    private static void hookDeviceSpoof(ClassLoader cl) {
        // 1) Build 字段改成常见国产机型
        try {
            XposedHelpers.setStaticObjectField(android.os.Build.class, "BRAND", "Redmi");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "MANUFACTURER", "Xiaomi");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "MODEL", "Redmi K60");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "DEVICE", "mondrian");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "PRODUCT", "mondrian");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "HARDWARE", "qcom");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "BOARD", "kalama");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "DISPLAY", "TKQ1.221114.001");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "FINGERPRINT",
                    "Redmi/mondrian/mondrian:14/TKQ1.221114.001/1:user/release-keys");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "TAGS", "release-keys");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "BOOTLOADER", "unknown");
            XposedHelpers.setStaticObjectField(android.os.Build.class, "HOST", "localhost");
            XposedBridge.log(TAG + "build fields spoofed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " build spoof skip: " + t);
        }

        // 2) SystemProperties 里的模拟器/调试标记
        try {
            Class<?> sp = XposedHelpers.findClass("android.os.SystemProperties", cl);
            XposedBridge.hookAllMethods(sp, "get", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    if (!enabled() || p.args == null || p.args.length == 0) {
                        return;
                    }
                    Object a0 = p.args[0];
                    if (!(a0 instanceof String)) {
                        return;
                    }
                    String k = (String) a0;
                    if ("ro.product.model".equals(k)) {
                        p.setResult("Redmi K60");
                    } else if ("ro.product.brand".equals(k)) {
                        p.setResult("Redmi");
                    } else if ("ro.product.manufacturer".equals(k)) {
                        p.setResult("Xiaomi");
                    } else if ("ro.product.device".equals(k) || "ro.product.name".equals(k)
                            || "ro.product.product".equals(k) || "ro.build.product".equals(k)) {
                        p.setResult("mondrian");
                    } else if ("ro.product.board".equals(k)) {
                        p.setResult("kalama");
                    } else if ("ro.build.fingerprint".equals(k)) {
                        p.setResult("Redmi/mondrian/mondrian:14/"
                                    + "TKQ1.221114.001/1:user/release-keys");
                    } else if ("ro.kernel.qemu".equals(k) || "ro.hardware".equals(k)) {
                        p.setResult("qcom");
                    } else if ("ro.debuggable".equals(k)) {
                        p.setResult("0");
                    } else if ("ro.secure".equals(k)) {
                        p.setResult("1");
                    } else if ("ro.build.tags".equals(k)) {
                        p.setResult("release-keys");
                    } else if (k.startsWith("ro.kernel.qemu") || k.startsWith("qemu.")) {
                        p.setResult("");
                    }
                }
            });
            XposedBridge.log(TAG + "system properties spoofed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " prop hook skip: " + t);
        }

        // 3) 隐藏 qemu / ksu / 我们的临时文件
        try {
            XposedHelpers.findAndHookMethod(java.io.File.class, "exists", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    try {
                        if (java.lang.Boolean.TRUE.equals(p.getResult())) {
                            Object f = p.thisObject;
                            String path = (String) XposedHelpers.callMethod(f, "getAbsolutePath");
                            if (isHiddenPath(path)) {
                                p.setResult(Boolean.FALSE);
                            }
                        }
                    } catch (Throwable ignored) {
                    }
                }
            });
            XposedBridge.log(TAG + "emulator paths hidden");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " path hook skip: " + t);
        }

        // 4) 进程名/多开痕迹：过滤 getRunningAppProcesses 里带 :p0 之类后缀的自身进程
        try {
            Class<?> am = XposedHelpers.findClass("android.app.ActivityManager", cl);
            XposedBridge.hookAllMethods(am, "getRunningAppProcesses", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (!enabled()) {
                        return;
                    }
                    Object r = p.getResult();
                    if (!(r instanceof java.util.List)) {
                        return;
                    }
                    java.util.List<?> list = (java.util.List<?>) r;
                    java.util.Iterator<?> it = list.iterator();
                    while (it.hasNext()) {
                        Object info = it.next();
                        try {
                            String pn = (String) XposedHelpers.getObjectField(info, "processName");
                            if (pn != null && pn.contains(":p") && pn.contains("shuzhi")) {
                                it.remove();
                            }
                        } catch (Throwable ignored) {
                        }
                    }
                }
            });
            XposedBridge.log(TAG + "multi-open traces filtered");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " am hook skip: " + t);
        }
    }

    private static void hookNativeEnv(ClassLoader cl) {
        // Build.SERIAL / getSerial（部分检测会直接读）
        try {
            XposedHelpers.setStaticObjectField(android.os.Build.class, "SERIAL", "R58M12345678");
            XposedBridge.log(TAG + "Build.SERIAL spoofed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " serial spoof skip: " + t);
        }
        try {
            XposedHelpers.findAndHookMethod(android.os.Build.class, "getSerial",
                    new XC_MethodHook() {
                        @Override
                        protected void beforeHookedMethod(MethodHookParam p) {
                            if (enabled()) {
                                p.setResult("R58M12345678");
                            }
                        }
                    });
        } catch (Throwable t) {
            XposedBridge.log(TAG + " getSerial hook skip: " + t);
        }

        // 电话/IMEI/IMSI：真机有值，模拟器常为空或固定值
        try {
            Class<?> tm = XposedHelpers.findClass("android.telephony.TelephonyManager", cl);
            String[] ids = {"getDeviceId", "getImei", "getMeid", "getSubscriberId",
                            "getSimSerialNumber"};
            for (final String name : ids) {
                try {
                    XposedBridge.hookAllMethods(tm, name, new XC_MethodHook() {
                        @Override
                        protected void beforeHookedMethod(MethodHookParam p) {
                            if (enabled()) {
                                p.setResult("000000000000000");
                            }
                        }
                    });
                } catch (Throwable ignored) {
                }
            }
            try {
                XposedBridge.hookAllMethods(tm, "getLine1Number", new XC_MethodHook() {
                    @Override
                    protected void beforeHookedMethod(MethodHookParam p) {
                        if (enabled()) {
                            p.setResult("");
                        }
                    }
                });
            } catch (Throwable ignored) {
            }
            XposedBridge.log(TAG + " telephony ids spoofed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " telephony hook skip: " + t);
        }

        // WiFi MAC（Android 6+ 本来就会返回 02:00:00:00:00:00，这里显式统一）
        try {
            Class<?> wi = XposedHelpers.findClass("android.net.wifi.WifiInfo", cl);
            XposedBridge.hookAllMethods(wi, "getMacAddress", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult("02:00:00:00:00:00");
                    }
                }
            });
            XposedBridge.log(TAG + " wifi mac spoofed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " wifi mac hook skip: " + t);
        }

        // GPU 字符串：模拟器常暴露 SwiftShader / llvmpipe / Google
        try {
            Class<?> gl = XposedHelpers.findClass("android.opengl.GLES20", cl);
            XposedBridge.hookAllMethods(gl, "glGetString", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    if (!enabled() || p.args == null || p.args.length == 0) {
                        return;
                    }
                    Object a0 = p.args[0];
                    if (!(a0 instanceof Integer)) {
                        return;
                    }
                    switch ((Integer) a0) {
                        case 0x1F00: // GL_VENDOR
                            p.setResult("Qualcomm");
                            break;
                        case 0x1F01: // GL_RENDERER
                            p.setResult("Adreno (TM) 740");
                            break;
                        case 0x1F02: // GL_VERSION
                            p.setResult("OpenGL ES 3.2 V@0530.0 (GIT@6f2b0e5)");
                            break;
                        case 0x8B8C: // GL_SHADING_LANGUAGE_VERSION
                            p.setResult("OpenGL ES GLSL ES 3.20");
                            break;
                        default:
                            break;
                    }
                }
            });
            XposedBridge.log(TAG + " GLES strings spoofed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " GLES hook skip: " + t);
        }
        try {
            Class<?> egl = XposedHelpers.findClass("android.opengl.EGL14", cl);
            XposedBridge.hookAllMethods(egl, "eglQueryString", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    if (!enabled() || p.args == null || p.args.length < 2) {
                        return;
                    }
                    Object a1 = p.args[1];
                    if (!(a1 instanceof Integer)) {
                        return;
                    }
                    switch ((Integer) a1) {
                        case 0x3053: // EGL_VENDOR
                            p.setResult("Qualcomm");
                            break;
                        case 0x3054: // EGL_VERSION
                            p.setResult("1.4 Android META-EGL");
                            break;
                        default:
                            break;
                    }
                }
            });
            XposedBridge.log(TAG + " EGL strings spoofed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " EGL hook skip: " + t);
        }
    }

    // ------------------------------------------------ ① 让地图蓝箭头跟着走

    /** 高德地图图层用的是 LocationManager 的回调，不走 App 的 AMapLocation，
        所以要把 listener 包一层，把回调里的 Location 换成我们的位置 */
    // ---------------- 打开 WebView 调试（供宿主通过 CDP 直接读页面） ----------------
    private static void hookWebView(ClassLoader cl) {
        try {
            Class<?> wv = XposedHelpers.findClass("android.webkit.WebView", cl);
            XposedHelpers.callStaticMethod(wv, "setWebContentsDebuggingEnabled", true);
            XposedBridge.log(TAG + "wv debug enabled");
        } catch (Throwable t) {
            XposedBridge.log(TAG + "wv debug err: " + t);
        }
    }

    private static void hookLocationManager(ClassLoader cl) {
        try {
            Class<?> lm = XposedHelpers.findClass("android.location.LocationManager", cl);
            XposedBridge.hookAllMethods(lm, "requestLocationUpdates", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    if (!enabled()) {
                        return;
                    }
                    for (int i = 0; i < p.args.length; i++) {
                        Object a = p.args[i];
                        if (a instanceof Long) {
                            long ms = ((Long) a).longValue();
                            if (ms >= 2500L && ms <= 5000L) {
                                p.args[i] = Long.valueOf(2000L);
                            }
                        } else if (a instanceof android.location.LocationListener) {
                            p.args[i] = wrapListener((android.location.LocationListener) a);
                        }
                    }
                }
            });
            XposedBridge.hookAllMethods(lm, "getLastKnownLocation", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled() && p.getResult() instanceof android.location.Location) {
                        applyTo((android.location.Location) p.getResult());
                    }
                }
            });
            XposedBridge.log(TAG + "LocationManager wrapped for arrow");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " lm hook skipped: " + t);
        }
        // 同步隐藏系统 Location 对象的模拟标记（isFromMockProvider / API 31+ isMock）
        try {
            Class<?> locCls = XposedHelpers.findClass("android.location.Location", cl);
            String[] mockMethods = {"isFromMockProvider", "isMock"};
            for (final String mn : mockMethods) {
                try {
                    XposedHelpers.findAndHookMethod(locCls, mn, new XC_MethodHook() {
                        @Override
                        protected void afterHookedMethod(MethodHookParam p) {
                            if (enabled()) {
                                p.setResult(Boolean.FALSE);
                            }
                        }
                    });
                } catch (Throwable ignored) {
                }
            }
            XposedBridge.log(TAG + "Location mock flags hooked");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " Location mock hook skipped: " + t);
        }
    }

    private static android.location.LocationListener wrapListener(
            final android.location.LocationListener real) {
        try {
            return (android.location.LocationListener) java.lang.reflect.Proxy.newProxyInstance(
                    real.getClass().getClassLoader(),
                    new Class<?>[]{android.location.LocationListener.class},
                    new java.lang.reflect.InvocationHandler() {
                        @Override
                        public Object invoke(Object proxy, java.lang.reflect.Method m, Object[] a)
                                throws Throwable {
                            try {
                                if ("onLocationChanged".equals(m.getName())
                                        && a != null && a.length > 0
                                        && a[0] instanceof android.location.Location) {
                                    applyTo((android.location.Location) a[0]);
                                }
                            } catch (Throwable ignored) {
                            }
                            try {
                                return m.invoke(real, a);
                            } catch (java.lang.reflect.InvocationTargetException e) {
                                throw e.getCause();
                            }
                        }
                    });
        } catch (Throwable t) {
            return real;
        }
    }

    /** 动态模拟 GPS 水平精度（围绕 cfgAcc 在 3.2~12.5m 间自然呼吸起伏） */
    private static float dynAccuracy() {
        double t = System.currentTimeMillis() / 1000.0;
        double base = (cfgAcc > 1.0f && cfgAcc < 30.0f) ? cfgAcc : 4.5;
        double v = base
                + 1.35 * Math.sin(t * 0.041 + waveP1)
                + 0.75 * Math.sin(t * 0.173 + waveP3)
                + 0.40 * Math.cos(t * 0.431 + waveP4);
        if (v < 3.2) {
            v = 3.2;
        } else if (v > 12.5) {
            v = 12.5;
        }
        return (float) (Math.round(v * 10.0) / 10.0);
    }

    /** 动态模拟海拔（围绕 cfgAlt 缓慢漂移约 ±1.7m） */
    private static double dynAltitude() {
        double t = System.currentTimeMillis() / 1000.0;
        double base = (Double.isNaN(cfgAlt) || Double.isInfinite(cfgAlt)) ? 8.0 : cfgAlt;
        double v = base
                + 1.15 * Math.sin(t * 0.023 + waveP2)
                + 0.55 * Math.cos(t * 0.097 + waveP4);
        return Math.round(v * 10.0) / 10.0;
    }

    /** 动态模拟可见卫星数（9~15 颗平滑变化） */
    private static int dynSatellites() {
        double t = System.currentTimeMillis() / 1000.0;
        double s = 12.0
                + 2.1 * Math.sin(t * 0.019 + waveP1)
                + 1.0 * Math.cos(t * 0.071 + waveP3);
        int n = (int) Math.round(s);
        if (n < 9) {
            n = 9;
        } else if (n > 15) {
            n = 15;
        }
        return n;
    }

    /** 动态模拟参与解算的卫星数（始终 ≤ 总卫星数，差值 2~3 颗） */
    private static int dynUsedSatellites() {
        int total = dynSatellites();
        double t = System.currentTimeMillis() / 1000.0;
        int gap = Math.abs(Math.sin(t * 0.053 + waveP2)) > 0.75 ? 3 : 2;
        int used = total - gap;
        if (used < 7) {
            used = 7;
        }
        if (used > total) {
            used = total;
        }
        return used;
    }

    /** 统一计算对外上报的瞬时速度（暂停/定点归零） */
    private static float reportedSpeed() {
        if (paused || cfgFixed) {
            return 0.0f;
        }
        double v = (cfgVary > 0.0001) ? lastVt : cfgSpeed;
        if (braking && cfgVary <= 0.0001) {
            double el = (System.currentTimeMillis() - brakeStart) / 1000.0;
            double bf = Math.max(0.0, 1.0 - el / 2.0);
            v = cfgSpeed * bf;
        }
        if (v < 0.0) {
            v = 0.0;
        }
        return (float) v;
    }

    /** 把任意 Location 就地改成我们的轨迹点 */
    private static void applyTo(android.location.Location l) {
        try {
            double[] q = pos();
            XposedHelpers.callMethod(l, "setLatitude", q[0]);
            XposedHelpers.callMethod(l, "setLongitude", q[1]);
            XposedHelpers.callMethod(l, "setAccuracy", dynAccuracy());
            XposedHelpers.callMethod(l, "setAltitude", dynAltitude());
            XposedHelpers.callMethod(l, "setSpeed", reportedSpeed());
            XposedHelpers.callMethod(l, "setBearing", (float) q[2]);
            XposedHelpers.callMethod(l, "setTime", System.currentTimeMillis());
            try {
                XposedHelpers.callMethod(l, "setElapsedRealtimeNanos",
                        android.os.SystemClock.elapsedRealtimeNanos());
            } catch (Throwable ignored) {
            }
            XposedHelpers.callMethod(l, "setProvider", "gps");
        } catch (Throwable ignored) {
        }
    }

    // ------------------------------------------------ ② 中和基站 / WiFi 定位源

    /** 高德会拿基站/WiFi 指纹反查真实位置，把定位拉回去；这里让它们查不到 */
    private static void hookNetworkSources(ClassLoader cl) {
        try {
            Class<?> tm = XposedHelpers.findClass("android.telephony.TelephonyManager", cl);
            XposedBridge.hookAllMethods(tm, "getAllCellInfo", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult(new java.util.ArrayList<Object>());
                    }
                }
            });
            XposedBridge.hookAllMethods(tm, "getCellLocation", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult(null);
                    }
                }
            });
            XposedBridge.log(TAG + "cell info suppressed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " cell hook skipped: " + t);
        }
        try {
            Class<?> wm = XposedHelpers.findClass("android.net.wifi.WifiManager", cl);
            XposedBridge.hookAllMethods(wm, "getScanResults", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult(new java.util.ArrayList<Object>());
                    }
                }
            });
            XposedBridge.log(TAG + "wifi scan suppressed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " wifi hook skipped: " + t);
        }
    }

    // ------------------------------------------------ ③ 步数 / 步频注入

    /** 数智体育的步数来自 io.dcloud.uniplugin.step.StepCount 的计数器，
        定时把计数值改写成「时长 × 步频」 */
    private static Object stepCountInst = null;

    private static void hookStepCount(ClassLoader cl) {
        try {
            Class<?> sc = XposedHelpers.findClass("io.dcloud.uniplugin.step.StepCount", cl);
            XposedBridge.hookAllConstructors(sc, new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    stepCountInst = p.thisObject;
                    XposedBridge.log(TAG + "StepCount captured");
                    startStepTicker();
                }
            });
        } catch (Throwable t) {
            XposedBridge.log(TAG + " step hook skipped: " + t);
        }
    }

    private static volatile long stepLastTick = 0L;
    private static volatile double stepAcc = 0.0;
    private static volatile int stepInjected = 0;

    private static void startStepTicker() {
        if (stepTicker != null) {
            return;
        }
        stepTicker = new Thread(new Runnable() {
            @Override
            public void run() {
                for (; ; ) {
                    try {
                        Thread.sleep(250);
                    } catch (Throwable ignored) {
                        return;
                    }
                    try {
                        long now = System.currentTimeMillis();
                        boolean active = enabled() && stepCountInst != null && cfgCadence > 0
                                && !paused && !cfgFixed && !braking && cfgSpeed > 0.1
                                && !(cfgVary > 0.0001 && lastVt < 0.25);
                        if (!active) {
                            // 暂停/定点/刹停期间重置时间基线，恢复后不会一次性补发积压步数
                            stepLastTick = now;
                            continue;
                        }
                        if (stepLastTick == 0L) {
                            stepLastTick = now;
                            continue;
                        }
                        double dt = (now - stepLastTick) / 1000.0;
                        stepLastTick = now;
                        if (dt <= 0.0) {
                            continue;
                        }
                        if (dt > 2.0) {
                            dt = 2.0;               // 防止模拟器短卡顿导致突发补步
                        }
                        double curSpd = (cfgVary > 0.0001) ? lastVt : cfgSpeed;
                        double ratio = (cfgSpeed > 0.1) ? (curSpd / cfgSpeed) : 1.0;
                        if (ratio < 0.70) {
                            ratio = 0.70;
                        } else if (ratio > 1.30) {
                            ratio = 1.30;
                        }
                        // 步频随瞬时配速联动 + ±1.5% 微波动
                        double micro = 1.0 + 0.015 * Math.sin(now / 1000.0 * 0.37 + waveP2);
                        double effCad = cfgCadence * (0.85 + 0.15 * ratio) * micro;
                        stepAcc += dt * effCad / 60.0;
                        int delta = (int) Math.floor(stepAcc);
                        if (delta <= 0) {
                            continue;
                        }
                        if (delta > 5) {
                            delta = 5;              // 防止一次补太多
                            stepAcc = 0.0;
                        } else {
                            stepAcc -= delta;
                        }
                        // 调 countStep()：内部自增并回调 listener，UI 与计数同步
                        for (int i = 0; i < delta; i++) {
                            XposedHelpers.callMethod(stepCountInst, "countStep");
                            stepInjected++;
                        }
                        if (stepInjected % 100 == 0) {
                            XposedBridge.log(TAG + "steps=" + stepInjected + " cad=" + (int) Math.round(effCad));
                        }
                    } catch (Throwable ignored) {
                    }
                }
            }
        });
        stepTicker.setDaemon(true);
        stepTicker.start();
    }

    private static Thread stepTicker = null;

    // ---------------------------------------------------------------- GNSS 合成

    /** 参考 mokrrun GnssHook：让卫星数/使用中数量看起来健康 */
    private static void hookGnss(ClassLoader cl) {
        try {
            Class<?> gs = Class.forName("android.location.GnssStatus", false, cl);
            XposedHelpers.findAndHookMethod(gs, "getSatelliteCount", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult(Integer.valueOf(dynSatellites()));
                    }
                }
            });
            XposedBridge.log(TAG + "gnss getSatelliteCount hooked");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " gnss sat skipped: " + t);
        }
        try {
            Class<?> gs2 = Class.forName("android.location.GnssStatus", false, cl);
            for (java.lang.reflect.Method m : gs2.getDeclaredMethods()) {
                if (!"getUsedInFixCount".equals(m.getName())) {
                    continue;
                }
                XposedBridge.hookMethod(m, new XC_MethodHook() {
                    @Override
                    protected void afterHookedMethod(MethodHookParam p) {
                        if (enabled()) {
                            p.setResult(Integer.valueOf(dynUsedSatellites()));
                        }
                    }
                });
                XposedBridge.log(TAG + "gnss usedInFix hooked");
            }
        } catch (Throwable ignored) {
        }
        try {
            Class<?> gps = Class.forName("android.location.GpsStatus", false, cl);
            XposedHelpers.findAndHookMethod(gps, "getMaxSatellites", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult(Integer.valueOf(24));
                    }
                }
            });
            XposedHelpers.findAndHookMethod(gps, "getTimeToFirstFix", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (enabled()) {
                        p.setResult(Integer.valueOf(1200));
                    }
                }
            });
        } catch (Throwable ignored) {
        }
    }

    // ------------------------------------------------------- 配置接收（免 root）

    /** 配套 App 发 action=com.shuzhi.track.SET，cfg=文本，on=true/false */
    static class CfgReceiver extends android.content.BroadcastReceiver {
        @Override
        public void onReceive(android.content.Context ctx, android.content.Intent it) {
            try {
                String cmd = it.getStringExtra("cmd");
                if ("reload".equals(cmd)) {
                    forceReload();
                    loadConfig();
                    XposedBridge.log(TAG + "cfg: reload, pts=" + (pts == null ? 0 : pts.length));
                    return;
                }
                if ("status".equals(cmd)) {
                    loadConfig();
                    double[] nowPos = null;
                    try {
                        nowPos = pos();
                    } catch (Throwable ignored) {
                    }
                    String reply = it.getStringExtra("replyTo");
                    StringBuilder sb = new StringBuilder();
                    sb.append("on=").append(enabled() ? 1 : 0);
                    sb.append(";pts=").append(pts == null ? 0 : pts.length);
                    sb.append(";speed=").append(cfgSpeed);
                    sb.append(";loop=").append(cfgLoop ? 1 : 0);
                    sb.append(";paused=").append(paused ? 1 : 0);
                    sb.append(";fixed=").append(cfgFixed ? 1 : 0);
                    sb.append(";cad=").append(cfgCadence);
                    sb.append(";dist=").append(String.format(java.util.Locale.US, "%.1f",
                            cfgVary > 0.0001 ? distAcc : lastD));
                    try {
                        if (nowPos != null) {
                            sb.append(";lat=").append(String.format(java.util.Locale.US, "%.7f", nowPos[0]));
                            sb.append(";lon=").append(String.format(java.util.Locale.US, "%.7f", nowPos[1]));
                        }
                    } catch (Throwable ignored) {
                    }
                    sb.append(";off=").append(String.format(java.util.Locale.US, "%.1f",
                            Math.hypot(offLat * 111320.0, offLng * 86300.0)));
                    try {
                        android.content.Intent r = new android.content.Intent("com.shuzhi.track.STATE");
                        if (reply != null && reply.length() > 0) {
                            r.setPackage(reply);
                        }
                        ctx.sendBroadcast(r);
                    } catch (Throwable ignored) {
                    }
                    XposedBridge.log(TAG + "cfg: status -> " + sb);
                    return;
                }
                if ("move".equals(cmd)) {
                    offLat += it.getDoubleExtra("dLat", 0.0);
                    offLng += it.getDoubleExtra("dLng", 0.0);
                    invalidatePosCache();
                    return;
                }
                if ("moveReset".equals(cmd)) { offLat = 0.0; offLng = 0.0; invalidatePosCache(); return; }
                if ("pause".equals(cmd)) {
                    paused = true;
                    stepLastTick = System.currentTimeMillis();
                    invalidatePosCache();
                    XposedBridge.log(TAG + "cfg: pause");
                    return;
                }
                if ("resume".equals(cmd)) {
                    paused = false;
                    lastTick = System.currentTimeMillis();
                    stepLastTick = System.currentTimeMillis();
                    invalidatePosCache();
                    XposedBridge.log(TAG + "cfg: resume");
                    return;
                }
                if ("speed".equals(cmd)) {
                    cfgSpeed = it.getFloatExtra("speed", (float) cfgSpeed);
                    invalidatePosCache();
                    XposedBridge.log(TAG + "cfg: speed -> " + cfgSpeed);
                    return;
                }
                if ("brake".equals(cmd)) {
                    brakeD0 = lastD;
                    braking = true;
                    brakeStart = System.currentTimeMillis();
                    stepLastTick = System.currentTimeMillis();
                    invalidatePosCache();
                    XposedBridge.log(TAG + "cfg: brake");
                    return;
                }
                boolean on = it.getBooleanExtra("on", true);
                if (on) {
                    // 配置生效即对齐时钟，避免"第一次被读取"才开始计时导致落后
                    firstMs = System.currentTimeMillis();
                    distAcc = 0.0;
                    lastTick = 0L;
                    lastSegIdx = 0;
                    braking = false;
                    stepLastTick = 0L;
                    stepAcc = 0.0;
                    stepInjected = 0;
                    invalidatePosCache();
                }
                String cfg = it.getStringExtra("cfg");
                java.io.File dir = ctx.getFilesDir();
                java.io.File sw = new java.io.File(dir, "track_on");
                if (!on) {
                    if (sw.exists() && !sw.delete()) {
                        XposedBridge.log(TAG + "cfg: delete switch failed");
                    }
                    stepLastTick = 0L;
                    stepAcc = 0.0;
                    invalidatePosCache();
                    XposedBridge.log(TAG + "cfg: injection OFF");
                    return;
                }
                if (cfg != null) {
                    java.io.File tmpF = new java.io.File(dir, "track.txt.tmp");
                    java.io.File dstF = new java.io.File(dir, "track.txt");
                    java.io.FileWriter w = null;
                    try {
                        w = new java.io.FileWriter(tmpF);
                        w.write(cfg);
                        w.flush();
                    } finally {
                        if (w != null) {
                            try { w.close(); } catch (Throwable ignored) {}
                        }
                    }
                    if (!tmpF.renameTo(dstF)) {
                        java.io.FileWriter w2 = null;
                        try {
                            w2 = new java.io.FileWriter(dstF);
                            w2.write(cfg);
                            w2.flush();
                        } finally {
                            if (w2 != null) {
                                try { w2.close(); } catch (Throwable ignored) {}
                            }
                        }
                        tmpF.delete();
                    }
                }
                if (!sw.exists() && !sw.createNewFile()) {
                    XposedBridge.log(TAG + "cfg: create switch failed");
                }
                forceReload();
                XposedBridge.log(TAG + "cfg: loaded from broadcast, switch=" + sw.exists());
            } catch (Throwable t) {
                XposedBridge.log(TAG + "cfg err: " + t);
            }
        }
    }

    private static volatile boolean receiverRegistered = false;

    private static void installReceiver() {
        // handleLoadPackage 阶段 Application 还没创建，必须等 onCreate 之后再注册
        try {
            Class<?> appCls = Class.forName("android.app.Application");
            XposedBridge.hookAllMethods(appCls, "onCreate", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam p) {
                    if (receiverRegistered) {
                        return;
                    }
                    try {
                        Object o = p.thisObject;
                        if (!(o instanceof android.content.Context)) {
                            return;
                        }
                        android.content.Context ctx = (android.content.Context) o;
                        android.content.IntentFilter f =
                                new android.content.IntentFilter("com.shuzhi.track.SET");
                        if (android.os.Build.VERSION.SDK_INT >= 33) {
                            try {
                                java.lang.reflect.Method m = android.content.Context.class.getMethod(
                                        "registerReceiver",
                                        android.content.BroadcastReceiver.class,
                                        android.content.IntentFilter.class,
                                        int.class);
                                // Context.RECEIVER_EXPORTED = 2（供 adb am broadcast 投递）
                                m.invoke(ctx, new CfgReceiver(), f, 2);
                            } catch (Throwable ignored) {
                                ctx.registerReceiver(new CfgReceiver(), f);
                            }
                        } else {
                            ctx.registerReceiver(new CfgReceiver(), f);
                        }
                        receiverRegistered = true;
                        XposedBridge.log(TAG + "cfg receiver registered");
                    } catch (Throwable t) {
                        XposedBridge.log(TAG + "cfg receiver reg err: " + t);
                    }
                }
            });
        } catch (Throwable t) {
            XposedBridge.log(TAG + "cfg receiver hook skipped: " + t);
        }
    }

    private static void forceReload() {
        synchronized (TrackHook.class) {
            cfgStamp = -1L;
            firstMs = System.currentTimeMillis();   // 以配置生效时刻为 0，避免等首次定位
            distAcc = 0.0;
            lastTick = 0L;
            lastSegIdx = 0;
            braking = false;
            stepLastTick = 0L;
            stepAcc = 0.0;
            stepInjected = 0;
            invalidatePosCache();
            randomizeWave();
        }
    }

    // ---------------------------------------------------------------- 高德对象

    private static void hookLocationGetters(ClassLoader cl) {
        String cls = "com.amap.api.location.AMapLocation";
        hook(cl, cls, "getLatitude");
        hook(cl, cls, "getLongitude");
        hook(cl, cls, "getSpeed");
        hook(cl, cls, "getBearing");
        hook(cl, cls, "getAccuracy");
        hook(cl, cls, "getLocationType");   // 1 = GPS 定位结果，避免被判"前次定位"丢弃
        hook(cl, cls, "getErrorCode");
        hook(cl, cls, "getSatellites");
        hook(cl, cls, "getProvider");
        hook(cl, cls, "isMock");
        hook(cl, cls, "isFixLastLocation");
        hook(cl, cls, "getAltitude");
        hook(cl, cls, "getGpsAccuracyStatus");
        hookQualityReport(cl, cls);
        hookCoordType(cl, cls);
    }

    /** 将高德定位周期对齐到真机常见的 2000ms（避免模拟器落到 3000ms 指纹） */
    private static void hookLocationInterval(ClassLoader cl) {
        try {
            Class<?> opt = XposedHelpers.findClass(
                    "com.amap.api.location.AMapLocationClientOption", cl);
            XposedBridge.hookAllMethods(opt, "setInterval", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam p) {
                    if (!enabled() || p.args == null || p.args.length == 0) {
                        return;
                    }
                    if (p.args[0] instanceof Long) {
                        long ms = ((Long) p.args[0]).longValue();
                        if (ms >= 2500L && ms <= 5000L) {
                            p.args[0] = Long.valueOf(2000L);
                        }
                    }
                }
            });
            XposedBridge.log(TAG + "AMap setInterval normalized to 2000ms");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " setInterval hook skipped: " + t);
        }
    }

    private static void hook(ClassLoader cl, String cls, final String method) {
        try {
            XposedHelpers.findAndHookMethod(cls, cl, method, new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam param) {
                    if (!enabled()) {
                        return;
                    }
                    try {
                        applyFake(method, param);
                    } catch (Throwable ignored) {
                    }
                }
            });
        } catch (Throwable t) {
            XposedBridge.log(TAG + " hook " + method + " skipped: " + t);
        }
    }

    private static void applyFake(String method, XC_MethodHook.MethodHookParam param) {
        if ("getLatitude".equals(method)) {
            param.setResult(Double.valueOf(pos()[0]));
            logPoint();
        } else if ("getLongitude".equals(method)) {
            param.setResult(Double.valueOf(pos()[1]));
        } else if ("getSpeed".equals(method)) {
            param.setResult(Float.valueOf(reportedSpeed()));
        } else if ("getBearing".equals(method)) {
            param.setResult(Float.valueOf((float) pos()[2]));
        } else if ("getAccuracy".equals(method)) {
            param.setResult(Float.valueOf(dynAccuracy()));
        } else if ("getLocationType".equals(method)) {
            param.setResult(Integer.valueOf(1));
        } else if ("getErrorCode".equals(method)) {
            param.setResult(Integer.valueOf(0));
        } else if ("getSatellites".equals(method)) {
            param.setResult(Integer.valueOf(dynSatellites()));
        } else if ("getProvider".equals(method)) {
            param.setResult("gps");
        } else if ("isMock".equals(method)) {
            param.setResult(Boolean.FALSE);
        } else if ("isFixLastLocation".equals(method)) {
            param.setResult(Boolean.FALSE);
        } else if ("getAltitude".equals(method)) {
            param.setResult(Double.valueOf(dynAltitude()));
        } else if ("getGpsAccuracyStatus".equals(method)) {
            param.setResult(Integer.valueOf(1)); // 1 = 精度好
        }
    }

    /** 我们注入的是 GCJ-02 坐标，必须把高德的坐标类型也标成 GCJ-02，
        否则 App 会按 WGS84 再做一次纠偏 → 约 500 m 偏移 */
    private static void hookCoordType(ClassLoader cl, String cls) {
        try {
            Class<?> c = XposedHelpers.findClass(cls, cl);
            final Object gcj = XposedHelpers.getStaticObjectField(c, "COORD_TYPE_GCJ02");
            XposedBridge.log(TAG + "COORD_TYPE_GCJ02 = " + gcj
                    + " (" + (gcj == null ? "null" : gcj.getClass().getSimpleName()) + ")");
            for (java.lang.reflect.Method m : c.getDeclaredMethods()) {
                if (!"getCoordType".equals(m.getName()) || m.getParameterTypes().length != 0) {
                    continue;
                }
                XposedBridge.hookMethod(m, new XC_MethodHook() {
                    @Override
                    protected void afterHookedMethod(MethodHookParam p) {
                        if (enabled() && gcj != null) {
                            p.setResult(gcj);
                        }
                    }
                });
                XposedBridge.log(TAG + "getCoordType hooked -> " + m.getReturnType().getSimpleName());
            }
        } catch (Throwable t) {
            XposedBridge.log(TAG + " getCoordType skipped: " + t);
        }
    }
    /** 质量报告：getGPSStatus / getGPSSatellites / isInstalledHighDangerMockApp */
    private static boolean sReportHooked = false;

    private static void hookQualityReport(ClassLoader cl, String cls) {
        try {
            XposedHelpers.findAndHookMethod(cls, cl, "getLocationQualityReport", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam param) {
                    Object r = param.getResult();
                    if (r == null || sReportHooked) {
                        return;
                    }
                    sReportHooked = true;
                    hookReportGetters(r.getClass());
                }
            });
        } catch (Throwable t) {
            XposedBridge.log(TAG + " quality report skipped: " + t);
        }
    }

    private static void hookReportGetters(Class<?> rc) {
        String[] names = {"getGPSStatus", "getGPSSatellites",
                "isInstalledHighDangerMockApp", "isWifiAble"};
        for (final String n : names) {
            try {
                XposedHelpers.findAndHookMethod(rc, n, new XC_MethodHook() {
                    @Override
                    protected void afterHookedMethod(MethodHookParam p) {
                        if (!enabled()) {
                            return;
                        }
                        if ("getGPSStatus".equals(n)) {
                            p.setResult(Integer.valueOf(1));
                        } else if ("getGPSSatellites".equals(n)) {
                            p.setResult(Integer.valueOf(dynSatellites()));
                        } else if ("isInstalledHighDangerMockApp".equals(n)) {
                            p.setResult(Boolean.FALSE);
                        } else if ("isWifiAble".equals(n)) {
                            p.setResult(Boolean.TRUE);
                        }
                    }
                });
            } catch (Throwable ignored) {
            }
        }
        XposedBridge.log(TAG + "quality report hooked: " + rc.getName());
    }

    // ------------------------------------------------------------ 包名隐藏

    private static void hideFakePackages(ClassLoader cl) {
        try {
            Class<?> pm = XposedHelpers.findClass("android.app.ApplicationPackageManager", cl);
            XposedBridge.hookAllMethods(pm, "getPackageInfo", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam param) throws Throwable {
                    if (!enabled() || param.args.length == 0) {
                        return;
                    }
                    if (isFake(String.valueOf(param.args[0]))) {
                        param.setThrowable(new android.content.pm.PackageManager.NameNotFoundException(
                                String.valueOf(param.args[0])));
                    }
                }
            });
            XposedBridge.hookAllMethods(pm, "getInstalledPackages", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam param) {
                    strip(param);
                }
            });
            XposedBridge.hookAllMethods(pm, "getInstalledApplications", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam param) {
                    strip(param);
                }
            });
            XposedBridge.log(TAG + "fake package hiding installed");
        } catch (Throwable t) {
            XposedBridge.log(TAG + " hideFakePackages skipped: " + t);
        }
    }

    @SuppressWarnings("unchecked")
    private static void strip(XC_MethodHook.MethodHookParam param) {
        if (!enabled()) {
            return;
        }
        Object r = param.getResult();
        if (!(r instanceof List)) {
            return;
        }
        List<Object> list = (List<Object>) r;
        for (int i = list.size() - 1; i >= 0; i--) {
            Object o = list.get(i);
            String name = null;
            if (o instanceof android.content.pm.PackageInfo) {
                name = ((android.content.pm.PackageInfo) o).packageName;
            } else if (o instanceof android.content.pm.ApplicationInfo) {
                name = ((android.content.pm.ApplicationInfo) o).packageName;
            }
            if (name != null && isFake(name)) {
                list.remove(i);
            }
        }
    }

    private static boolean isFake(String pkg) {
        for (String p : FAKE_PKGS) {
            if (p.equals(pkg)) {
                return true;
            }
        }
        return false;
    }

    // --------------------------------------------------------------- 轨迹引擎

    private static boolean enabled() {
        try {
            if (switchPath == null || switchPath.length() == 0) {
            return false;
        }
        return new File(switchPath).exists();
        } catch (Throwable t) {
            return false;
        }
    }

    private static void invalidatePosCache() {
        posSnap = null;
        posSnapMs = 0L;
    }

    /** 返回 {lat, lon, bearing}；80ms 内原子复用，保证同一次回调内 lat/lon/bearing 完全一致 */
    private static double[] pos() {
        long now = System.currentTimeMillis();
        double[] snap = posSnap;
        if (snap != null && (now - posSnapMs) >= 0L && (now - posSnapMs) < 80L) {
            return snap;
        }
        synchronized (TrackHook.class) {
            now = System.currentTimeMillis();
            snap = posSnap;
            if (snap != null && (now - posSnapMs) >= 0L && (now - posSnapMs) < 80L) {
                return snap;
            }
            double[] r = posRaw();
            r[0] += offLat;
            r[1] += offLng;
            posSnap = r;
            posSnapMs = now;
            return r;
        }
    }

    private static double[] posRaw() {
        long now = System.currentTimeMillis();
        if (firstMs == 0L) {
            firstMs = now;
        }
        double sec = (now - firstMs) / 1000.0 - cfgDelay;
        if (sec < 0) {
            sec = 0;
        }
        loadConfig();
        // 定点模拟：固定在一个坐标，不推进
        if (cfgFixed && pts != null && pts.length >= 1) {
            lastD = 0.0;
            lastVt = 0.0;
            double[] r = new double[3];
            r[0] = pts[0][0];
            r[1] = pts[0][1];
            r[2] = 0.0;
            return r;
        }
        // 缓停：2 秒内速度线性降到 0，之后冻结在当前位置
        double brakeFactor = 1.0;
        if (braking) {
            double el = (now - brakeStart) / 1000.0;
            brakeFactor = 1.0 - el / 2.0;
            if (brakeFactor < 0) {
                brakeFactor = 0;
            }
        }
        if (cum != null && pts != null && pts.length >= 2) {
            double total = cum[cum.length - 1];
            double tEff = sec;
            if (cfgSmooth) {
                double dur = total / Math.max(cfgSpeed, 0.1);
                double ramp = 4.0;
                if (tEff < ramp) {
                    tEff = tEff * tEff / (2.0 * ramp);          // 起步缓加速
                }
                double left = dur - tEff;
                if (left < ramp) {
                    double x = Math.max(0.0, left);
                    tEff = dur - x * x / (2.0 * ramp);          // 到点缓减速
                }
            }
            double d;
            if (cfgVary > 0.0001) {
                long nowT = System.currentTimeMillis();
                if (lastTick == 0L) {
                    lastTick = nowT;
                }
                double dt = (nowT - lastTick) / 1000.0;
                lastTick = nowT;
                if (dt <= 0) {
                    dt = 0;
                } else if (dt > 5.0) {
                    dt = 5.0;                                   // 防止模拟器长卡顿导致单步大跳点红段
                }
                double wave = 0.38 * Math.sin(sec * 0.0097 + waveP1)
                        + 0.30 * Math.sin(sec * 0.053 + waveP2)
                        + 0.20 * Math.sin(sec * 0.211 + waveP3)
                        + 0.12 * Math.sin(sec * 0.577 + waveP4);
                // 4 频段非相关波叠加 RMS 约为峰值的 0.52，乘 1.35 让实际 CV 更贴近真机
                double prog = Math.min(1.0, sec / 2400.0);
                double trend = waveStartBoost * (1.0 - prog) + waveDrift * prog;
                double curSegMult = 1.0;
                if (segMult != null && segMult.length > 0) {
                    int si = lastSegIdx;
                    if (si < 0) {
                        si = 0;
                    } else if (si >= segMult.length) {
                        si = segMult.length - 1;
                    }
                    curSegMult = segMult[si];
                }
                double vt = cfgSpeed * curSegMult * (1.0 + cfgVary * 1.35 * wave + trend);
                if (cfgSpeed >= 1.75 && vt < 1.60) {
                    vt = 1.60;
                } else if (cfgSpeed >= 1.70 && vt < 1.55) {
                    vt = 1.55;
                }
                if (vt < 0.0) {
                    vt = 0.0;
                }
                lastVt = paused ? 0.0 : (vt * brakeFactor);
                if (!paused) {
                    distAcc += vt * brakeFactor * dt;
                }
                d = distAcc;
                if (!cfgLoop && d > total) {
                    d = total;
                }
            } else {
                double dt = lastTick == 0L ? 0.0 : (now - lastTick) / 1000.0;
                if (dt < 0.0 || dt > 10.0) {
                    dt = 0.0;
                }
                lastTick = now;
                lastVt = paused ? 0.0 : (cfgSpeed * brakeFactor);
                if (!paused) {
                    distAcc += cfgSpeed * brakeFactor * dt;
                }
                d = distAcc;
            }
            d += startD;
            if (braking) {
                double el = (now - brakeStart) / 1000.0;
                if (el > 2.0) {
                    el = 2.0;
                }
                d = brakeD0 + cfgSpeed * (el - el * el / 4.0);
            }
            if (total > 0) {
                if (cfgLoop) {
                    d = d % total;
                } else if (d > total) {
                    d = total;
                }
            }
            lastD = d;
            if (cfgDiag && now - diagMs > 3000) {
                diagMs = now;
                XposedBridge.log(TAG + "DIAG d=" + String.format(java.util.Locale.US, "%.1f", d)
                        + " sec=" + String.format(java.util.Locale.US, "%.1f", sec)
                        + " speed=" + cfgSpeed
                        + " startD=" + String.format(java.util.Locale.US, "%.1f", startD)
                        + " smooth=" + (cfgSmooth ? 1 : 0)
                        + " vary=" + cfgVary
                        + " distAcc=" + String.format(java.util.Locale.US, "%.1f", distAcc)
                        + " total=" + String.format(java.util.Locale.US, "%.1f", total)
                        + " firstMs=" + firstMs);
            }
            int i = 0;
            while (i < cum.length - 2 && cum[i + 1] < d) {
                i++;
            }
            lastSegIdx = i;
            double segLen = cum[i + 1] - cum[i];
            double t = segLen > 0 ? (d - cum[i]) / segLen : 0;
            double lat = pts[i][0] + (pts[i + 1][0] - pts[i][0]) * t;
            double lon = pts[i][1] + (pts[i + 1][1] - pts[i][1]) * t;
            return new double[]{lat, lon, bearingOf(pts[i][0], pts[i][1], pts[i + 1][0], pts[i + 1][1])};
        }
        double meanR = Math.sqrt((RX * RX + RY * RY) / 2.0) * 111320.0 * Math.cos(Math.toRadians(CY));
        double ang = cfgSpeed * sec / Math.max(meanR, 1.0);
        double bearing = Math.toDegrees(Math.atan2(RY * Math.cos(ang), -RX * Math.sin(ang))) % 360.0;
        if (bearing < 0) {
            bearing += 360.0;
        }
        return new double[]{CY + RY * Math.sin(ang), CX + RX * Math.cos(ang), bearing};
    }

    private static void logPoint() {
        count++;
        if (count % 20 == 1) {
            double[] p = pos();
            XposedBridge.log(TAG + "track#" + count + " -> " + p[0] + "," + p[1]
                    + " v=" + cfgSpeed + " bear=" + p[2]
                    + (cum != null ? (" total=" + (int) cum[cum.length - 1] + "m") : " ellipse"));
        }
    }

    private static double bearingOf(double lat1, double lon1, double lat2, double lon2) {
        double dLon = Math.toRadians(lon2 - lon1);
        double y = Math.sin(dLon) * Math.cos(Math.toRadians(lat2));
        double x = Math.cos(Math.toRadians(lat1)) * Math.sin(Math.toRadians(lat2))
                - Math.sin(Math.toRadians(lat1)) * Math.cos(Math.toRadians(lat2)) * Math.cos(dLon);
        return (Math.toDegrees(Math.atan2(y, x)) + 360.0) % 360.0;
    }

    private static double distM(double lat1, double lon1, double lat2, double lon2) {
        double dy = (lat1 - lat2) * 111320.0;
        double dx = (lon1 - lon2) * 111320.0 * Math.cos(Math.toRadians((lat1 + lat2) / 2.0));
        return Math.hypot(dx, dy);
    }

    private static synchronized void loadConfig() {
        if (configPath == null || configPath.length() == 0) {
            return;
        }
        File f = new File(configPath);
        if (!f.exists()) {
            if (cfgStamp != -2L) {
                cfgStamp = -2L;
                cum = null;
                pts = null;
                segMult = null;
                lastSegIdx = 0;
                invalidatePosCache();
            }
            return;
        }
        long st = f.lastModified();
        if (st == cfgStamp) {
            return;
        }
        List<double[]> list = new ArrayList<>();
        List<Double> explicitMult = new ArrayList<>();
        boolean hasExplicitMult = false;
        double speed = 3.0;
        boolean loop = false;
        boolean smooth = true;
        double vary = 0.0;
        int cad = 175;
        boolean fixed = false;
        double from = 0.0;
        boolean diag = false;
        float acc = 4.0f;
        double alt = 8.0;
        double delay = 0.0;
        try {
            BufferedReader r = new BufferedReader(new FileReader(f));
            String line;
            while ((line = r.readLine()) != null) {
                line = line.trim();
                if (line.isEmpty() || line.startsWith("#")) {
                    continue;
                }
                if (line.startsWith("speed=")) {
                    speed = Double.parseDouble(line.substring(6).trim());
                    continue;
                }
                if (line.startsWith("loop=")) {
                    loop = "1".equals(line.substring(5).trim());
                    continue;
                }
                if (line.startsWith("ble_name=")) {
                    bleName = line.substring(9).trim();
                    continue;
                }
                if (line.startsWith("ble_mac=")) {
                    bleMac = line.substring(8).trim();
                    continue;
                }
                if (line.startsWith("diag=")) {
                    diag = "1".equals(line.substring(5).trim());
                    continue;
                }
                if (line.startsWith("from=")) {
                    from = Double.parseDouble(line.substring(5).trim());
                    continue;
                }
                if (line.startsWith("fixed=")) {
                    fixed = "1".equals(line.substring(6).trim());
                    continue;
                }
                if (line.startsWith("accuracy=")) {
                    acc = Float.parseFloat(line.substring(9).trim());
                    continue;
                }
                if (line.startsWith("altitude=")) {
                    alt = Double.parseDouble(line.substring(9).trim());
                    continue;
                }
                if (line.startsWith("cadence=")) {
                    cad = Integer.parseInt(line.substring(8).trim());
                    continue;
                }
                if (line.startsWith("vary=")) {
                    vary = Double.parseDouble(line.substring(5).trim());
                    continue;
                }
                if (line.startsWith("smooth=")) {
                    smooth = "1".equals(line.substring(7).trim());
                    continue;
                }
                if (line.startsWith("delay=")) {
                    delay = Double.parseDouble(line.substring(6).trim());
                    continue;
                }
                String[] parts = line.split(",");
                if (parts.length < 2) {
                    continue;
                }
                double lat = Double.parseDouble(parts[0].trim());
                double lon = Double.parseDouble(parts[1].trim());
                double mult = Double.NaN;
                if (parts.length >= 3 && parts[2].trim().length() > 0) {
                    try {
                        mult = Double.parseDouble(parts[2].trim());
                        if (!Double.isNaN(mult) && !Double.isInfinite(mult)) {
                            hasExplicitMult = true;
                        }
                    } catch (Throwable ignored) {
                        mult = Double.NaN;
                    }
                }
                list.add(new double[]{lat, lon});
                explicitMult.add(Double.valueOf(mult));
            }
            r.close();
        } catch (Throwable t) {
            XposedBridge.log(TAG + " cfg parse err: " + t);
            return;
        }
        // 定点模式只需要 1 个点
        if (list.size() >= 2 || (list.size() == 1 && fixed)) {
            double[][] p = list.toArray(new double[0][]);
            double[] c = new double[p.length];
            for (int i = 1; i < p.length; i++) {
                c[i] = c[i - 1] + distM(p[i - 1][0], p[i - 1][1], p[i][0], p[i][1]);
            }
            double[] sm = computeSegMult(p, c, explicitMult, hasExplicitMult, loop);
            pts = p;
            cum = c;
            segMult = sm;
            lastSegIdx = 0;
            cfgSpeed = speed;
            cfgLoop = loop;
            cfgDelay = delay;
            cfgSmooth = smooth;
            cfgVary = vary;
            cfgCadence = cad;
            cfgFixed = fixed;
            startD = from;
            cfgDiag = diag;
            cfgAcc = acc;
            cfgAlt = alt;
            cfgStamp = st;
            invalidatePosCache();
            XposedBridge.log(TAG + "cfg loaded: " + p.length + " pts, "
                    + (int) c[c.length - 1] + "m, speed=" + speed + " loop=" + loop);
        }
    }

    /** 基于轨迹局部曲率自动生成分段配速系数（直道略快、弯道略慢，并兼容 CSV 第 3 列显式倍率） */
    private static double[] computeSegMult(double[][] p, double[] c,
            List<Double> explicitMult, boolean hasExplicitMult, boolean loop) {
        int n = p.length;
        double[] out = new double[n];
        if (n < 5) {
            for (int i = 0; i < n; i++) {
                out[i] = 1.0;
            }
            return out;
        }
        double avgStep = c[n - 1] / Math.max(1, n - 1);
        int w = (int) Math.round(18.0 / Math.max(avgStep, 0.5));
        if (w < 2) {
            w = 2;
        } else if (w > 20) {
            w = 20;
        }
        double[] raw = new double[n];
        for (int i = 0; i < n; i++) {
            int prev = i - w;
            int next = i + w;
            if (loop) {
                prev = ((prev % n) + n) % n;
                next = ((next % n) + n) % n;
            } else {
                if (prev < 0) {
                    prev = 0;
                }
                if (next >= n) {
                    next = n - 1;
                }
            }
            if (prev == i || next == i) {
                raw[i] = 1.0;
                continue;
            }
            double b1 = bearingOf(p[prev][0], p[prev][1], p[i][0], p[i][1]);
            double b2 = bearingOf(p[i][0], p[i][1], p[next][0], p[next][1]);
            double turn = Math.abs(b2 - b1);
            if (turn > 180.0) {
                turn = 360.0 - turn;
            }
            // 18m 弦长在 400m 跑道弯道转角约 18~28°、直道约 0~7°：直道 ~1.04、弯道 ~0.975
            double curv = Math.min(1.0, turn / 22.0);
            raw[i] = 1.03 - 0.075 * curv;
        }
        // 9 点滑动平均（约 ±4m），保证直道↔弯道过渡柔和
        double sumAuto = 0.0;
        for (int i = 0; i < n; i++) {
            double acc = 0.0;
            int cnt = 0;
            for (int k = -4; k <= 4; k++) {
                int j = i + k;
                if (loop) {
                    j = ((j % n) + n) % n;
                } else if (j < 0 || j >= n) {
                    continue;
                }
                acc += raw[j];
                cnt++;
            }
            double v = cnt > 0 ? (acc / cnt) : 1.0;
            out[i] = v;
            sumAuto += v;
        }
        // 均值归一化到 1.0，使全程平均配速严格贴合目标 speed
        double mean = sumAuto / n;
        if (!hasExplicitMult && mean > 0.90 && mean < 1.10) {
            for (int i = 0; i < n; i++) {
                double v = out[i] / mean;
                if (v < 0.93) {
                    v = 0.93;
                } else if (v > 1.05) {
                    v = 1.05;
                }
                out[i] = v;
            }
        } else {
            for (int i = 0; i < n; i++) {
                double em = (explicitMult != null && i < explicitMult.size())
                        ? explicitMult.get(i).doubleValue() : Double.NaN;
                if (!Double.isNaN(em) && !Double.isInfinite(em)) {
                    if (em < 0.50) {
                        em = 0.50;
                    } else if (em > 1.50) {
                        em = 1.50;
                    }
                    out[i] = em;
                } else {
                    if (out[i] < 0.93) {
                        out[i] = 0.93;
                    } else if (out[i] > 1.05) {
                        out[i] = 1.05;
                    }
                }
            }
        }
        return out;
    }
}









