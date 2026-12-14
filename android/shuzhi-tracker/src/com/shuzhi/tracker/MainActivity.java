package com.shuzhi.tracker;

import android.app.Activity;
import android.content.Intent;
import android.os.Bundle;
import android.view.ViewGroup;
import android.webkit.JavascriptInterface;
import android.webkit.WebSettings;
import android.webkit.WebView;
import android.webkit.WebViewClient;
import android.webkit.WebChromeClient;
import android.webkit.ConsoleMessage;
import android.util.Log;
import android.widget.Toast;

/**
 * 数智轨迹：地图选点 / 椭圆跑道生成 / 参数面板 / 一键注入。
 *
 * 与注入模块的通信：发广播 com.shuzhi.track.SET（无需 root）。
 * 模块在目标 App 进程内注册了接收器，收到后写自己的 files/track.txt 并开关注入。
 */
public class MainActivity extends Activity {

    private static final String DEFAULT_TARGET = "uni.UNIEXAMPLE";
    private static final String PREFS = "tracker";
    private static final String ACTION = "com.shuzhi.track.SET";

    private WebView web;

    @Override
    protected void onCreate(Bundle b) {
        super.onCreate(b);
        web = new WebView(this);
        WebSettings s = web.getSettings();
        s.setJavaScriptEnabled(true);
        s.setDomStorageEnabled(true);
        s.setAllowFileAccess(true);
        s.setAllowContentAccess(true);
        s.setUseWideViewPort(true);
        s.setLoadWithOverviewMode(true);
        s.setMixedContentMode(WebSettings.MIXED_CONTENT_ALWAYS_ALLOW);
        s.setCacheMode(WebSettings.LOAD_NO_CACHE);
        web.setWebViewClient(new PlainClient());
        web.setWebChromeClient(new JsConsole());
        web.addJavascriptInterface(new Bridge(this), "Native");
        web.loadUrl("file:///android_asset/map.html?v=" + System.currentTimeMillis());
        setContentView(web, new ViewGroup.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));
        try {
            registerReceiver(new OffsetReceiver(this),
                    new android.content.IntentFilter("com.shuzhi.tracker.OFFSET"));
            registerReceiver(new StateReceiver(this),
                    new android.content.IntentFilter("com.shuzhi.track.STATE"));
        } catch (Throwable ignored) {
        }
        if (!getSharedPreferences("tracker", 0).getBoolean("float_on", false)) {
            stopService(new Intent(this, OverlayService.class));
        }
    }

    @Override
    public void onBackPressed() {
        if (web != null && web.canGoBack()) {
            web.goBack();
        } else {
            super.onBackPressed();
        }
    }

    String target() {
        String t = getSharedPreferences(PREFS, 0).getString("target", DEFAULT_TARGET);
        return (t == null || t.length() == 0) ? DEFAULT_TARGET : t;
    }

    String targetLabel() {
        try {
            android.content.pm.PackageManager pm = getPackageManager();
            return pm.getApplicationLabel(pm.getApplicationInfo(target(), 0)).toString();
        } catch (Throwable t) {
            return target();
        }
    }

    /** 返回可启动应用的 JSON：[{"p":包名,"l":名称}, ...] */
    String listApps() {
        StringBuilder sb = new StringBuilder("[");
        try {
            android.content.pm.PackageManager pm = getPackageManager();
            android.content.Intent it = new android.content.Intent(android.content.Intent.ACTION_MAIN);
            it.addCategory(android.content.Intent.CATEGORY_LAUNCHER);
            java.util.List<android.content.pm.ResolveInfo> list =
                    pm.queryIntentActivities(it, 0);
            java.util.Set<String> seen = new java.util.HashSet<String>();
            boolean first = true;
            for (int i = 0; i < list.size(); i++) {
                android.content.pm.ResolveInfo ri = list.get(i);
                String pkg = ri.activityInfo.packageName;
                if (pkg == null || pkg.equals(getPackageName()) || seen.contains(pkg)) {
                    continue;
                }
                seen.add(pkg);
                String label = String.valueOf(ri.loadLabel(pm));
                if (!first) {
                    sb.append(',');
                }
                first = false;
                sb.append("{\"p\":\"").append(esc(pkg)).append("\",\"l\":\"")
                  .append(esc(label)).append("\"}");
            }
        } catch (Throwable t) {
            // 返回空列表
        }
        sb.append("]");
        return sb.toString();
    }

    private String esc(String v) {
        return v.replace("\\", "\\\\").replace("\"", "\\\"");
    }

    void toast(String m) {
        runOnUiThread(new UiToast(this, m));
    }

    /** root 直写：成功返回 null，失败返回错误串 */
    String writeByRoot(String cfg) {
        try {
            String b64 = android.util.Base64.encodeToString(cfg.getBytes("UTF-8"),
                    android.util.Base64.NO_WRAP);
            String pkg = target();
            if (!pkg.matches("[a-zA-Z0-9_.]+")) {
                return "invalid target package: " + pkg;
            }
            String dir = "/data/data/" + pkg + "/files";
            String cmd = "echo '" + b64 + "' | base64 -d > " + dir + "/track.txt"
                    + " && chmod 644 " + dir + "/track.txt"
                    + " && touch " + dir + "/track_on"
                    + " && chmod 644 " + dir + "/track_on"
                    + " && echo OK";
            String r = sh(cmd);
            return (r != null && r.contains("OK")) ? null : ("su: " + r);
        } catch (Throwable t) {
            return "su err " + t;
        }
    }

    boolean clearByRoot() {
        try {
            String pkg = target();
            if (!pkg.matches("[a-zA-Z0-9_.]+")) {
                return false;
            }
            String r = sh("rm -f /data/data/" + pkg + "/files/track_on && echo OK");
            return r != null && r.contains("OK");
        } catch (Throwable t) {
            return false;
        }
    }

    String sh(String cmd) {
        try {
            Process p = Runtime.getRuntime().exec(new String[]{"su", "-c", cmd});
            String out = read(p.getInputStream()) + read(p.getErrorStream());
            p.waitFor();
            return out.trim();
        } catch (Throwable t) {
            return "exec err: " + t;
        }
    }

    private String read(java.io.InputStream in) {
        try {
            java.io.ByteArrayOutputStream bo = new java.io.ByteArrayOutputStream();
            byte[] buf = new byte[4096];
            int n;
            while ((n = in.read(buf)) > 0) {
                bo.write(buf, 0, n);
            }
            return bo.toString("UTF-8");
        } catch (Throwable t) {
            return "";
        }
    }

    static class PlainClient extends WebViewClient {
    }

    static class HttpTask implements Runnable {
        MainActivity act;
        WebView web;
        String url;
        String cb;

        HttpTask(MainActivity a, WebView w, String u, String c) {
            act = a; web = w; url = u; cb = c;
        }

        @Override
        public void run() {
            String body = "[]";
            try {
                java.net.HttpURLConnection c =
                        (java.net.HttpURLConnection) new java.net.URL(url).openConnection();
                c.setConnectTimeout(8000);
                c.setReadTimeout(12000);
                c.setRequestProperty("User-Agent", "ShuZhiTracker/1.0 (Android)");
                c.setRequestProperty("Accept", "application/json");
                java.io.InputStream in = c.getInputStream();
                java.io.ByteArrayOutputStream bo = new java.io.ByteArrayOutputStream();
                byte[] buf = new byte[4096];
                int n;
                while ((n = in.read(buf)) > 0) {
                    bo.write(buf, 0, n);
                }
                in.close();
                body = bo.toString("UTF-8");
            } catch (Throwable t) {
                body = "[]";
            }
            final String b = body;
            web.post(new JsEval(web, cb, b));
        }
    }

    static class JsEval implements Runnable {
        WebView web;
        String cb;
        String body;

        JsEval(WebView w, String c, String b) {
            web = w; cb = c; body = b;
        }

        @Override
        public void run() {
            try {
                String js = "try{" + cb + "(" + org.json.JSONObject.quote(body) + ")}catch(e){}";
                web.evaluateJavascript(js, null);
            } catch (Throwable ignored) {
            }
        }
    }

    static class StateReceiver extends android.content.BroadcastReceiver {
        private final MainActivity act;

        StateReceiver(MainActivity a) {
            act = a;
        }

        @Override
        public void onReceive(android.content.Context c, Intent i) {
            String st = i.getStringExtra("state");
            if (st == null) {
                return;
            }
            try {
                act.web.post(new JsEval(act.web, "__onState", st));
            } catch (Throwable ignored) {
            }
        }
    }

    static class OffsetReceiver extends android.content.BroadcastReceiver {
        private final MainActivity act;

        OffsetReceiver(MainActivity a) {
            act = a;
        }

        @Override
        public void onReceive(android.content.Context c, Intent i) {
            final double x = i.getDoubleExtra("x", 0);
            final double y = i.getDoubleExtra("y", 0);
            try {
                act.web.post(new JsEval(act.web, "__onOffset", x + "," + y));
            } catch (Throwable ignored) {
            }
        }
    }

    static class JsConsole extends WebChromeClient {
        @Override
        public boolean onConsoleMessage(ConsoleMessage cm) {
            Log.i("TRACKER_JS", cm.message() + " @" + cm.lineNumber() + ":" + cm.sourceId());
            return true;
        }
    }

    static class UiToast implements Runnable {
        private final MainActivity a;
        private final String m;

        UiToast(MainActivity a, String m) {
            this.a = a;
            this.m = m;
        }

        @Override
        public void run() {
            Toast.makeText(a, m, Toast.LENGTH_SHORT).show();
        }
    }

    public static class Bridge {
        private final MainActivity a;

        Bridge(MainActivity a) {
            this.a = a;
        }

        @JavascriptInterface
        public void apply(String cfg) {
            // 广播优先：su 在 KSU 未即时授权时会阻塞等待，导致按钮"没反应"
            Intent i = new Intent(ACTION);
            i.setPackage(a.target());
            i.putExtra("cfg", cfg);
            i.putExtra("on", true);
            a.sendBroadcast(i);
        }

        @JavascriptInterface
        public void stop() {
            Intent i = new Intent(ACTION);
            i.setPackage(a.target());
            i.putExtra("on", false);
            a.sendBroadcast(i);
        }

        /** 运行中调速：把新速度推给模块 */
        @JavascriptInterface
        public void setSpeed(double v) {
            Intent i = new Intent(ACTION);
            i.setPackage(a.target());
            i.putExtra("cmd", "speed");
            i.putExtra("speed", (float) v);
            a.sendBroadcast(i);
        }

        /** 暂停 / 继续 */
        @JavascriptInterface
        public void startJoystick() {
            if (!android.provider.Settings.canDrawOverlays(a)) {
                Intent it = new Intent(android.provider.Settings.ACTION_MANAGE_OVERLAY_PERMISSION,
                        android.net.Uri.parse("package:" + a.getPackageName()));
                it.addFlags(Intent.FLAG_ACTIVITY_NEW_TASK);
                a.startActivity(it);
                a.toast("请先允许「显示在其他应用上层」");
                return;
            }
            a.getSharedPreferences("tracker", 0).edit().putBoolean("float_on", true).apply();
            a.startService(new Intent(a, OverlayService.class));
            a.toast("悬浮摇杆已开启");
        }

        @JavascriptInterface
        public boolean isJoystickOn() {
            return a.getSharedPreferences("tracker", 0).getBoolean("float_on", false);
        }

        /** 把摇杆偏移归零：模块 + 浮窗组件都要清 */
        /** 查询目标进程里模块的当前状态（接续正在运行的任务） */
        @JavascriptInterface
        public void queryState() {
            Intent i = new Intent(ACTION);
            i.setPackage(a.target());
            i.putExtra("cmd", "status");
            i.putExtra("replyTo", a.getPackageName());
            a.sendBroadcast(i);
        }

        @JavascriptInterface
        public void resetOffset() {
            Intent i = new Intent(ACTION);
            i.setPackage(a.target());
            i.putExtra("cmd", "moveReset");
            a.sendBroadcast(i);
            Intent local = new Intent("com.shuzhi.tracker.RESET");
            local.setPackage(a.getPackageName());
            a.sendBroadcast(local);
        }

        @JavascriptInterface
        public void stopJoystick() {
            a.getSharedPreferences("tracker", 0).edit().putBoolean("float_on", false).apply();
            a.stopService(new Intent(a, OverlayService.class));
        }

        @JavascriptInterface
        public void pause(boolean on) {
            Intent i = new Intent(ACTION);
            i.setPackage(a.target());
            i.putExtra("cmd", on ? "pause" : "resume");
            a.sendBroadcast(i);
        }

        /** 缓停：模块在 2 秒内把速度降到 0 并冻结位置 */
        @JavascriptInterface
        public void brake() {
            Intent i = new Intent(ACTION);
            i.setPackage(a.target());
            i.putExtra("cmd", "brake");
            a.sendBroadcast(i);
        }

        @JavascriptInterface
        public String status() {
            return "走广播通道；实际生效见目标 App 的 LSPosed 日志";
        }

        @JavascriptInterface
        public void httpGet(String url, String cb) {
            new Thread(new HttpTask(a, a.web, url, cb)).start();
        }

        @JavascriptInterface
        public String listApps() {
            return a.listApps();
        }

        @JavascriptInterface
        public String currentTarget() {
            return a.targetLabel() + "\\n" + a.target();
        }

        @JavascriptInterface
        public void setTarget(String pkg) {
            a.getSharedPreferences(PREFS, 0).edit().putString("target", pkg).apply();
            a.toast("目标: " + pkg);
        }

        @JavascriptInterface
        public void toast(String msg) {
            a.toast(msg);
        }
    }
}

