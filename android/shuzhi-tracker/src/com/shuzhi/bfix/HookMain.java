package com.shuzhi.bfix;

import java.lang.reflect.InvocationHandler;
import java.lang.reflect.Method;
import java.lang.reflect.Proxy;
import java.util.Set;

import de.robv.android.xposed.IXposedHookLoadPackage;
import de.robv.android.xposed.XC_MethodHook;
import de.robv.android.xposed.XposedBridge;
import de.robv.android.xposed.XposedHelpers;
import de.robv.android.xposed.callbacks.XC_LoadPackage;

/**
 * 数智体育通用定位修复 + 轨迹注入模块（LSPosed）
 *
 * 不再硬编码单一学校包名：只要在 LSPosed 管理器中勾选本校《数智体育》App 作用域，
 * 模块即自动 hook 当前宿主进程，并动态读写 /data/data/<pkg>/files/track.txt。
 *
 * 覆盖三类检测：
 *  1) weex 进程模式      -> 白屏根因（startupPie 需要 exec ARM64 ELF）
 *  2) DCloud EmulatorCheckUtil / lahm AntiEmulator
 *     -> "应用不能运行到模拟器"（plus.navigator.isSimulator 走的就是这里）
 *  3) easy-protector 插件
 *     -> pages/index.vue 里服务端下发白名单后会调用
 *        easyProtector.checkIsRunningInEmulator，suspectCount>1 就弹窗退出
 */
public class HookMain implements IXposedHookLoadPackage {

    private static final String SELF_PKG = "com.shuzhi.tracker";
    private static final String TAG = "[ShuZhiFix] ";

    private static boolean isSystemIgnored(String pkg) {
        if (pkg == null || pkg.length() == 0) {
            return true;
        }
        return SELF_PKG.equals(pkg)
                || "android".equals(pkg)
                || "com.android.systemui".equals(pkg)
                || "com.android.phone".equals(pkg);
    }

    /** easy-protector 的真实方法名（从 dexdump 里确认过，别猜） */
    private static final String[] EP_METHODS = {
            "checkIsRunningInEmulator",      // 模拟器（含 suspectCount）
            "checkIsRoot",                   // root
            "checkIsRunningInVirtualApk",    // 多开/虚拟空间
            "checkIsXposedExist",            // Xposed/LSPosed
            "checkIsDebug",                  // 可调试
            "checkIsDebuggerConnected",      // 调试器已连接
            "checkIsBeingTracedByC",         // 被 ptrace
            "checkIsUsbCharging",            // 是否 USB 充电（模拟器恒为充电）
            // 以下 5 个是"多开/分身"检测
            "checkByHasSameUid",
            "checkByMultiApkPackageName",
            "checkByOriginApkPackageName",
            "checkByPortListening",
            "checkByPrivateFilePath"
    };

    @Override
    public void handleLoadPackage(XC_LoadPackage.LoadPackageParam lpparam) {
        if (lpparam == null || isSystemIgnored(lpparam.packageName)) {
            return;
        }
        ClassLoader cl = lpparam.classLoader;
        XposedBridge.log(TAG + "hooking " + lpparam.packageName + " proc=" + lpparam.processName);

        hookWeexSingleProcess(cl);
        hookEmulatorCheck(cl, "io.dcloud.common.util.emulator.EmulatorCheckUtil");
        hookEmulatorCheck(cl, "uts.sdk.modules.DCloudUniGetDeviceInfo.EmulatorCheckUtil");
        hookLahm(cl);
        hookEasyProtector(cl, "com.fenger.uniplugin.uniplugin_easyprotector.easyProtector");
        // 系统属性读取器：抹掉 ro.debuggable / ro.secure 这类真机不会出现的破绽
        hookPropertySanitizer(cl, "com.fenger.uniplugin.uniplugin_easyprotector.easyProtector");
        hookPropertySanitizer(cl, "io.dcloud.common.util.emulator.EmulatorCheckUtil");
        hookPropertySanitizer(cl, "io.dcloud.common.util.emulator.CommandUtil");
        hookPropertySanitizer(cl, "com.lahm.library.EmulatorCheckUtil");
        // 传感器 / 光线传感器启发式（本机只有 1 个传感器且 vendor=BlueStacks Inc.）
        hookSensorHeuristics(cl, "io.dcloud.common.util.emulator.EmulatorCheckUtil");
        hookSensorHeuristics(cl, "uts.sdk.modules.DCloudUniGetDeviceInfo.EmulatorCheckUtil");
        hookSensorHeuristics(cl, "com.lahm.library.EmulatorCheckUtil");
        // 模拟位置：若用假 GPS 打卡，每个定位点都会带 mock 标记
        hookLocationMock();
        // 轨迹注入：按当前宿主包名动态读写 /data/data/<pkg>/files/track.txt
        TrackHook.install(cl, lpparam.packageName);
        NetHook.install(cl);
    }

    // --------------------------------------------------- 传感器启发式
    private static void hookSensorHeuristics(ClassLoader cl, final String className) {
        try {
            Class<?> c = XposedHelpers.findClass(className, cl);
            try {
                XposedBridge.hookAllMethods(c, "getSensorNumber", new XC_MethodHook() {
                    @Override
                    protected void beforeHookedMethod(MethodHookParam param) {
                        Class<?> rt = ((Method) param.method).getReturnType();
                        param.setResult(rt == int.class ? (Object) Integer.valueOf(20) : (Object) Boolean.TRUE);
                    }
                });
            } catch (Throwable ignored) {
            }
            try {
                XposedBridge.hookAllMethods(c, "hasLightSensor", new XC_MethodHook() {
                    @Override
                    protected void beforeHookedMethod(MethodHookParam param) {
                        param.setResult(Boolean.TRUE);
                    }
                });
            } catch (Throwable ignored) {
            }
        } catch (Throwable ignored) {
        }
    }

    // --------------------------------------------------- 模拟位置标记
    /**
     * Settings.Secure.ALLOW_MOCK_LOCATION 与每个定位点的 isFromMockProvider()
     * 是运动类应用判定"假定位"的主要依据。真机正常打卡时该值为 false。
     */
    private static void hookLocationMock() {
        try {
            Class<?> loc = XposedHelpers.findClass("android.location.Location", HookMain.class.getClassLoader());
            String[] methods = {"isFromMockProvider", "isMock"};
            for (String m : methods) {
                try {
                    XposedBridge.hookAllMethods(loc, m, new XC_MethodHook() {
                        @Override
                        protected void beforeHookedMethod(MethodHookParam param) {
                            param.setResult(Boolean.FALSE);
                        }
                    });
                    XposedBridge.log(TAG + "location." + m + " -> false");
                } catch (Throwable ignored) {
                }
            }
        } catch (Throwable t) {
            XposedBridge.log(TAG + "location mock hook failed: " + t);
        }
    }

    // ------------------------------------------------------- 系统属性清洗
    /**
     * 真机零售版：ro.debuggable=0、ro.secure=1、ro.kernel.qemu 不存在。
     * 蓝叠这两个值是真机不会出现的，会被算进 suspectCount。只在这几个探测类的
     * getProperty() 上做替换，不改全局属性，风险最小。
     */
    private static String sanitizeProp(String key) {
        if (key == null) {
            return null;
        }
        if ("ro.debuggable".equals(key)) {
            return "0";
        }
        if ("ro.secure".equals(key)) {
            return "1";
        }
        if ("ro.kernel.qemu".equals(key) || "ro.kernel.qemu.gles".equals(key)) {
            return ""; // 真机上不存在
        }
        return null;
    }

    private static void hookPropertySanitizer(ClassLoader cl, final String className) {
        try {
            Class<?> c = XposedHelpers.findClass(className, cl);
            XposedBridge.hookAllMethods(c, "getProperty", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam param) {
                    try {
                        if (param.args == null || param.args.length != 1
                                || !(param.args[0] instanceof String)) {
                            return;
                        }
                        String key = (String) param.args[0];
                        String v = sanitizeProp(key);
                        if (v != null) {
                            param.setResult(v);
                            XposedBridge.log(TAG + "prop(" + key + ") -> \"" + v + "\"  [" + className.substring(className.lastIndexOf('.') + 1) + "]");
                        }
                    } catch (Throwable ignored) {
                    }
                }
            });
        } catch (Throwable t) {
            // 该类没有 getProperty，忽略
        }
    }

    // ---------------------------------------------------------------- weex
    private static void hookWeexSingleProcess(ClassLoader cl) {
        try {
            Class<?> wx = XposedHelpers.findClass("com.taobao.weex.bridge.WXParams", cl);

            XposedBridge.hookAllMethods(wx, "getUseSingleProcess", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam param) {
                    Class<?> rt = ((Method) param.method).getReturnType();
                    if (rt == String.class) {
                        param.setResult("true");
                    } else if (rt == boolean.class || rt == Boolean.class) {
                        param.setResult(Boolean.TRUE);
                    }
                }
            });

            XposedBridge.hookAllMethods(wx, "setUseSingleProcess", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam param) {
                    if (param.args == null || param.args.length == 0) {
                        return;
                    }
                    if (param.args[0] instanceof String) {
                        param.args[0] = "true";
                    } else if (param.args[0] instanceof Boolean) {
                        param.args[0] = Boolean.TRUE;
                    }
                }
            });

            XposedBridge.log(TAG + "weex single-process hook OK");
        } catch (Throwable t) {
            XposedBridge.log(TAG + "weex hook FAILED: " + t);
        }
    }

    // -------------------------------------------------------- DCloud / lahm
    private static void hookEmulatorCheck(ClassLoader cl, final String className) {
        try {
            Class<?> c = XposedHelpers.findClass(className, cl);
            XposedBridge.hookAllMethods(c, "emulatorCheck", new XC_MethodHook() {
                @Override
                protected void beforeHookedMethod(MethodHookParam param) {
                    Class<?> rt = ((Method) param.method).getReturnType();
                    if (rt == boolean.class || rt == Boolean.class) {
                        param.setResult(Boolean.FALSE);
                    } else if (rt == int.class || rt == Integer.class) {
                        param.setResult(Integer.valueOf(2));
                    } else if (rt == String.class) {
                        param.setResult("false");
                    }
                }
            });
            XposedBridge.log(TAG + "emulator hook OK: " + className);
        } catch (Throwable t) {
            XposedBridge.log(TAG + "emulator hook skip " + className + ": " + t);
        }
    }

    private static void hookLahm(ClassLoader cl) {
        try {
            Class<?> c = XposedHelpers.findClass("com.lahm.library.EmulatorCheckUtil", cl);
            XposedBridge.hookAllMethods(c, "readSysProperty", new XC_MethodHook() {
                @Override
                protected void afterHookedMethod(MethodHookParam param) {
                    if (param.args != null && param.args.length >= 2 && param.args[1] != null) {
                        try {
                            XposedHelpers.callMethod(param.args[1], "findEmulator", new Object[]{null});
                        } catch (Throwable ignored) {
                        }
                    }
                }
            });
            XposedBridge.log(TAG + "lahm hook OK");
        } catch (Throwable t) {
            XposedBridge.log(TAG + "lahm hook skip: " + t);
        }
    }

    // --------------------------------------------------------- easy-protector
    private static void hookEasyProtector(ClassLoader cl, final String className) {
        final Class<?> c;
        try {
            c = XposedHelpers.findClass(className, cl);
        } catch (Throwable t) {
            XposedBridge.log(TAG + "easyProtector not present: " + t);
            return;
        }

        for (final String name : EP_METHODS) {
            try {
                Set<XC_MethodHook.Unhook> unhooks = XposedBridge.hookAllMethods(c, name, new XC_MethodHook() {
                    @Override
                    protected void beforeHookedMethod(MethodHookParam param) {
                        String fake = fakeFor(name);
                        try {
                            Class<?> rt = ((Method) param.method).getReturnType();
                            if (rt == String.class) {
                                param.setResult(fake);
                                XposedBridge.log(TAG + "easyProtector." + name + "() -> " + fake);
                                return;
                            }
                            if (rt == boolean.class || rt == Boolean.class) {
                                param.setResult(Boolean.FALSE);
                                XposedBridge.log(TAG + "easyProtector." + name + "() -> false");
                                return;
                            }
                            if (rt == int.class || rt == Integer.class) {
                                param.setResult(Integer.valueOf(0));
                                XposedBridge.log(TAG + "easyProtector." + name + "() -> 0");
                                return;
                            }
                            if (param.args != null && param.args.length > 0 && param.args[0] != null) {
                                Object wrapped = wrapCallback(param.args[0], name, fake);
                                if (wrapped != null) {
                                    param.args[0] = wrapped;
                                    return; // real check runs, callback gets rewritten + logged
                                }
                                // fallback: call it ourselves and skip the real check
                                XposedHelpers.callMethod(param.args[0], "invoke", new Object[]{fake});
                                param.setResult(null);
                                XposedBridge.log(TAG + "easyProtector." + name + " -> forced " + fake);
                            }
                        } catch (Throwable t) {
                            XposedBridge.log(TAG + "easyProtector." + name + " hook err: " + t);
                        }
                    }
                });
                if (unhooks != null && !unhooks.isEmpty()) {
                    XposedBridge.log(TAG + "easyProtector hook OK: " + name);
                }
            } catch (Throwable t) {
                XposedBridge.log(TAG + "easyProtector skip " + name + ": " + t);
            }
        }
    }

    private static String fakeFor(String method) {
        if ("checkIsRunningInEmulator".equals(method)) {
            return "suspectCount=0";          // JS: substring after 'suspectCount' -> 0, not > 1
        }
        return "false";
    }
    /**
     * 包一层 UniJSCallback：先把 SDK 的真实返回值打到日志，再把结果替换成干净值。
     * 这样既能中和检测，又能看清真实暴露程度。失败返回 null 由调用方降级处理。
     */
    private static Object wrapCallback(final Object realCb, final String methodName, final String fake) {
        try {
            final Class<?> iface = Class.forName(
                    "io.dcloud.feature.uniapp.bridge.UniJSCallback", false,
                    realCb.getClass().getClassLoader());
            if (!iface.isInterface()) {
                return null;
            }
            final ClassLoader cl = realCb.getClass().getClassLoader();
            return Proxy.newProxyInstance(cl, new Class<?>[]{iface}, new InvocationHandler() {
                @Override
                public Object invoke(Object proxy, Method method, Object[] args) throws Throwable {
                    try {
                        String mn = method.getName();
                        if (("invoke".equals(mn) || "invokeAndKeepAlive".equals(mn))
                                && args != null && args.length > 0) {
                            XposedBridge.log(TAG + "REAL easyProtector." + methodName
                                    + " => " + String.valueOf(args[0]));
                            args[0] = fake;
                        }
                    } catch (Throwable ignored) {
                    }
                    try {
                        return method.invoke(realCb, args);
                    } catch (Throwable t) {
                        return null;
                    }
                }
            });
        } catch (Throwable t) {
            return null;
        }
    }
}






