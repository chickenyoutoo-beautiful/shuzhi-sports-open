package com.shuzhi.bfix;

import android.util.Log;

import java.lang.reflect.Method;

import de.robv.android.xposed.XC_MethodHook;
import de.robv.android.xposed.XposedBridge;
import de.robv.android.xposed.XposedHelpers;

/**
 * 只读网络审计：hook okhttp3.RealCall 的响应，把 /tyapi/ 的 URL、状态码和
 * 截断后的响应体写到 logcat（tag=ShuZhiNet）。不修改请求/响应。
 */
public final class NetHook {
    private static final String TAG = "ShuZhiNet";
    private static volatile boolean installed = false;

    private NetHook() {
    }

    public static void install(ClassLoader cl) {
        if (installed) {
            return;
        }
        boolean ok = false;
        // DCloud 把 OkHttp 重打包成 dc.squareup.okhttp3，不能只 hook okhttp3。
        for (String name : new String[]{"dc.squareup.okhttp3.RealCall", "okhttp3.RealCall"}) {
            try {
                Class<?> realCall = XposedHelpers.findClass(name, cl);
                XC_MethodHook hook = new XC_MethodHook() {
                    @Override
                    protected void afterHookedMethod(MethodHookParam param) {
                        try {
                            Object response = param.getResult();
                            if (response == null) {
                                return;
                            }
                            Object request = XposedHelpers.callMethod(response, "request");
                            Object urlObj = XposedHelpers.callMethod(request, "url");
                            String url = String.valueOf(urlObj);
                            if (!(url.contains("/exerciseRecord/startExercise")
                                    || url.contains("/exerciseRecord/endExercise")
                                    || url.contains("/exerciseRecord/getRunRecordInfo")
                                    || url.contains("/exerciseRecord/getSemesterSummary")
                                    || url.contains("/exerciseRecord/getMyAllExerciseList"))) {
                                return;
                            }
                            Object code = XposedHelpers.callMethod(response, "code");
                            String method = String.valueOf(XposedHelpers.callMethod(request, "method"));
                            String body = "";
                            try {
                                Object peek = XposedHelpers.callMethod(response, "peekBody", 65536L);
                                if (peek != null) {
                                    body = String.valueOf(XposedHelpers.callMethod(peek, "string"));
                                }
                            } catch (Throwable ignored) {
                            }
                            if (body.length() > 6000) {
                                body = body.substring(0, 6000) + "...";
                            }
                            String line = method + " " + url + " -> " + code + "\n" + body;
                            Log.i(TAG, line);
                            XposedBridge.log("[ShuZhiNet] " + line);
                        } catch (Throwable ignored) {
                        }
                    }
                };
                try {
                    XposedBridge.hookAllMethods(realCall, "getResponseWithInterceptorChain", hook);
                    ok = true;
                } catch (Throwable ignored) {
                }
                try {
                    XposedBridge.hookAllMethods(realCall, "execute", hook);
                    ok = true;
                } catch (Throwable ignored) {
                }
                XposedBridge.log("[ShuZhiNet] hooked=" + name);
            } catch (Throwable t) {
                XposedBridge.log("[ShuZhiNet] skip " + name + ": " + t);
            }
        }
        installed = ok;
        XposedBridge.log("[ShuZhiNet] installed=" + ok);
    }
}

