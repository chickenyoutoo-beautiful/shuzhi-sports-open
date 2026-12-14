package com.shuzhi.tracker;

import android.app.Service;
import android.content.Context;
import android.content.Intent;
import android.graphics.Canvas;
import android.graphics.Paint;
import android.graphics.PixelFormat;
import android.hardware.display.DisplayManager;
import android.os.Handler;
import android.os.IBinder;
import android.os.Looper;
import android.provider.Settings;
import android.view.Display;
import android.view.Gravity;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.WindowManager;
import android.widget.LinearLayout;
import android.widget.TextView;

import java.util.ArrayList;

/** 悬浮摇杆：挂到每个 display 上（MuMu 每个应用一个虚拟屏），拖动微调位置 */
public class OverlayService extends Service {

    private static final String ACTION = "com.shuzhi.track.SET";
    private static final String TARGET = "uni.UNIEXAMPLE";
    private static final String PREFS = "tracker";

    /** 每个 display 一套 */
    static class Pad {
        WindowManager wm;
        LinearLayout box;
        JoystickPad view;
        WindowManager.LayoutParams lp;
    }

    private final ArrayList<Pad> pads = new ArrayList<Pad>();
    volatile double accX = 0, accY = 0;
    private Handler ui;
    private boolean resetting = false;

    private ResetReceiver receiver;

    @Override
    public IBinder onBind(Intent i) {
        return null;
    }

    static class ResetReceiver extends android.content.BroadcastReceiver {
        private final OverlayService svc;

        ResetReceiver(OverlayService s) {
            svc = s;
        }

        @Override
        public void onReceive(android.content.Context c, Intent i) {
            svc.accX = 0;
            svc.accY = 0;
            svc.resetting = false;
            svc.sendOffset();
            svc.invalidateAll();
        }
    }

    @Override
    public void onCreate() {
        super.onCreate();
        ui = new Handler(Looper.getMainLooper());
        receiver = new ResetReceiver(this);
        try {
            registerReceiver(receiver, new android.content.IntentFilter("com.shuzhi.tracker.RESET"));
        } catch (Throwable ignored) {
        }
        buildAll();
    }

    private void buildAll() {
        if (!Settings.canDrawOverlays(this)) {
            return;
        }
        DisplayManager dm = (DisplayManager) getSystemService(Context.DISPLAY_SERVICE);
        Display[] ds = dm.getDisplays();
        for (int i = 0; i < ds.length; i++) {
            addTo(ds[i]);
        }
    }

    private void addTo(Display d) {
        try {
            Context ctx = createDisplayContext(d);
            WindowManager wm = (WindowManager) ctx.getSystemService(Context.WINDOW_SERVICE);
            float dp = getResources().getDisplayMetrics().density;

            LinearLayout box = new LinearLayout(ctx);
            box.setOrientation(LinearLayout.VERTICAL);
            box.setGravity(Gravity.CENTER_HORIZONTAL);

            JoystickPad padView = new JoystickPad(this, ctx);
            box.addView(padView, new LinearLayout.LayoutParams((int) (150 * dp), (int) (150 * dp)));

            LinearLayout row = new LinearLayout(ctx);
            row.setOrientation(LinearLayout.HORIZONTAL);
            row.setGravity(Gravity.CENTER);
            TextView reset = miniBtn(ctx, "归位", dp);
            TextView close = miniBtn(ctx, "关闭", dp);
            reset.setOnClickListener(new ResetClick(this));
            close.setOnClickListener(new CloseClick(this));
            LinearLayout.LayoutParams bp = new LinearLayout.LayoutParams((int) (62 * dp), (int) (34 * dp));
            bp.setMargins((int) (4 * dp), (int) (6 * dp), (int) (4 * dp), 0);
            row.addView(reset, bp);
            LinearLayout.LayoutParams bp2 = new LinearLayout.LayoutParams((int) (62 * dp), (int) (34 * dp));
            bp2.setMargins((int) (4 * dp), (int) (6 * dp), (int) (4 * dp), 0);
            row.addView(close, bp2);
            box.addView(row, new LinearLayout.LayoutParams(
                    ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

            WindowManager.LayoutParams lp = new WindowManager.LayoutParams(
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    WindowManager.LayoutParams.WRAP_CONTENT,
                    WindowManager.LayoutParams.TYPE_APPLICATION_OVERLAY,
                    WindowManager.LayoutParams.FLAG_NOT_FOCUSABLE,
                    PixelFormat.TRANSLUCENT);
            lp.gravity = Gravity.TOP | Gravity.START;
            lp.x = getSharedPreferences(PREFS, 0).getInt("joy_x", (int) (12 * dp));
            lp.y = getSharedPreferences(PREFS, 0).getInt("joy_y", (int) (240 * dp));

            wm.addView(box, lp);

            Pad p = new Pad();
            p.wm = wm;
            p.box = box;
            p.view = padView;
            p.lp = lp;
            pads.add(p);
        } catch (Throwable ignored) {
            // 某些 display 不允许加窗，跳过
        }
    }

    private TextView miniBtn(Context ctx, String text, float d) {
        TextView t = new TextView(ctx);
        t.setText(text);
        t.setTextSize(12);
        t.setTextColor(0xFFCFE4F7);
        t.setBackgroundColor(0xAA1B2733);
        t.setGravity(Gravity.CENTER);
        return t;
    }

    @Override
    public void onDestroy() {
        try {
            if (!pads.isEmpty()) {
                Pad p0 = pads.get(0);
                getSharedPreferences(PREFS, 0).edit()
                        .putInt("joy_x", p0.lp.x).putInt("joy_y", p0.lp.y).apply();
            }
        } catch (Throwable ignored) {
        }
        for (int i = 0; i < pads.size(); i++) {
            try {
                pads.get(i).wm.removeView(pads.get(i).box);
            } catch (Throwable ignored) {
            }
        }
        pads.clear();
        try {
            if (receiver != null) {
                unregisterReceiver(receiver);
            }
        } catch (Throwable ignored) {
        }
        super.onDestroy();
    }

    private String target() {
        String t = getSharedPreferences(PREFS, 0).getString("target", TARGET);
        return (t == null || t.length() == 0) ? TARGET : t;
    }

    void sendMove(double dLat, double dLng) {
        try {
            Intent i = new Intent(ACTION);
            i.setPackage(target());
            i.putExtra("cmd", "move");
            i.putExtra("dLat", dLat);
            i.putExtra("dLng", dLng);
            sendBroadcast(i);
        } catch (Throwable ignored) {
        }
    }

    void dragBy(float px, float py) {
        if (resetting) {
            return;
        }
        double mPerPx = 0.25;
        accX += px * mPerPx;
        accY -= py * mPerPx;
        sendMove((-py * mPerPx) / 111320.0, (px * mPerPx) / (111320.0 * 0.86));
        sendOffset();
        invalidateAll();
    }

    /** 把当前偏移（米）同步给控制端界面 */
    void sendOffset() {
        try {
            Intent i = new Intent("com.shuzhi.tracker.OFFSET");
            i.setPackage(getPackageName());
            i.putExtra("x", accX);
            i.putExtra("y", accY);
            sendBroadcast(i);
        } catch (Throwable ignored) {
        }
    }

    void invalidateAll() {
        for (int i = 0; i < pads.size(); i++) {
            pads.get(i).view.invalidate();
        }
    }

    /** 归位：立即清零（不发渐变动画） */
    void resetOffset() {
        accX = 0;
        accY = 0;
        resetting = false;
        try {
            Intent i = new Intent(ACTION);
            i.setPackage(target());
            i.putExtra("cmd", "moveReset");
            sendBroadcast(i);
        } catch (Throwable ignored) {
        }
        sendOffset();
        invalidateAll();
    }

    void moveWindow(float dx, float dy) {
        for (int i = 0; i < pads.size(); i++) {
            try {
                Pad p = pads.get(i);
                p.lp.x += (int) dx;
                p.lp.y += (int) dy;
                p.wm.updateViewLayout(p.box, p.lp);
            } catch (Throwable ignored) {
            }
        }
        try {
            getSharedPreferences(PREFS, 0).edit().putInt("joy_x", pads.get(0).lp.x)
                    .putInt("joy_y", pads.get(0).lp.y).apply();
        } catch (Throwable ignored) {
        }
    }

    static class ResetClick implements View.OnClickListener {
        private final OverlayService svc;

        ResetClick(OverlayService s) {
            svc = s;
        }

        @Override
        public void onClick(View v) {
            svc.resetOffset();
        }
    }

    static class CloseClick implements View.OnClickListener {
        private final OverlayService svc;

        CloseClick(OverlayService s) {
            svc = s;
        }

        @Override
        public void onClick(View v) {
            svc.getSharedPreferences(PREFS, 0).edit().putBoolean("float_on", false).apply();
            svc.stopSelf();
        }
    }

    /** 圆形摇杆盘 */
    static class JoystickPad extends View {
        private final Paint bg = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint ring = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint knob = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint txt = new Paint(Paint.ANTI_ALIAS_FLAG);
        private float cx, cy, R, krx, kry;
        private boolean movingWin = false;
        private float lastX, lastY;
        private long downAt = 0;
        private OverlayService svc;

        JoystickPad(OverlayService s, Context ctx) {
            super(ctx);
            svc = s;
            bg.setColor(0xAA0B1219);
            ring.setStyle(Paint.Style.STROKE);
            ring.setStrokeWidth(3f);
            ring.setColor(0xFF2C4156);
            knob.setColor(0xFF1C9CF7);
            txt.setColor(0xFF9FB6CC);
            txt.setTextSize(24f);
            txt.setTextAlign(Paint.Align.CENTER);
        }

        @Override
        protected void onSizeChanged(int w, int h, int ow, int oh) {
            super.onSizeChanged(w, h, ow, oh);
            cx = w / 2f;
            cy = h / 2f;
            R = Math.min(w, h) / 2f - 6;
        }

        @Override
        protected void onDraw(Canvas c) {
            if (R <= 0) {
                cx = getWidth() / 2f;
                cy = getHeight() / 2f;
                R = Math.min(getWidth(), getHeight()) / 2f - 6;
            }
            c.drawCircle(cx, cy, R, bg);
            c.drawCircle(cx, cy, R, ring);
            c.drawCircle(cx, cy, R * 0.80f, ring);
            c.drawCircle(cx + krx, cy + kry, R * 0.30f, knob);
            String label = movingWin ? "移动" : "拖动";
            double dist = Math.hypot(svc.accX, svc.accY);
            if (!movingWin && dist >= 0.3) {
                label = String.format("%.0f m", dist);
            }
            if (svc.resetting) {
                label = "归位中";
            }
            c.drawText(label, cx, cy + R * 0.62f, txt);
        }

        @Override
        public boolean onTouchEvent(MotionEvent e) {
            switch (e.getActionMasked()) {
                case MotionEvent.ACTION_DOWN: {
                    float dx = e.getX() - cx, dy = e.getY() - cy;
                    float len = (float) Math.hypot(dx, dy);
                    lastX = e.getX();
                    lastY = e.getY();
                    downAt = System.currentTimeMillis();
                    movingWin = len > R * 0.80f;
                    if (!movingWin) {
                        krx = 0;
                        kry = 0;
                    }
                    invalidate();
                    return true;
                }
                case MotionEvent.ACTION_MOVE: {
                    if (movingWin) {
                        svc.moveWindow(e.getX() - lastX, e.getY() - lastY);
                        lastX = e.getX();
                        lastY = e.getY();
                        return true;
                    }
                    float dx = e.getX() - cx, dy = e.getY() - cy;
                    float len = (float) Math.hypot(dx, dy);
                    float max = R * 0.66f;
                    float sx = dx, sy = dy;
                    if (len > max) {
                        sx = dx / len * max;
                        sy = dy / len * max;
                    }
                    float moveX = sx - krx;
                    float moveY = sy - kry;
                    krx = sx;
                    kry = sy;
                    if (moveX != 0 || moveY != 0) {
                        svc.dragBy(moveX, moveY);
                    }
                    invalidate();
                    return true;
                }
                case MotionEvent.ACTION_UP: {
                    if (!movingWin && System.currentTimeMillis() - downAt > 700) {
                        svc.resetOffset();
                    }
                    movingWin = false;
                    krx = 0;
                    kry = 0;
                    invalidate();
                    return true;
                }
                case MotionEvent.ACTION_CANCEL: {
                    movingWin = false;
                    krx = 0;
                    kry = 0;
                    invalidate();
                    return true;
                }
                default:
                    return true;
            }
        }
    }
}
