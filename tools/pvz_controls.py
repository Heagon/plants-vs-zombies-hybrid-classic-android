"""Multi-mode mobile touch bridge and zero-overhead control overlay for PvZ Hybrid Classic v3.20.1.

Provides:
  - EXTRA_STUBS: minimal compile-time stubs for Winlator XServer/XKeycode/Pointer/XForm classes
  - TOUCH_BRIDGE_JAVA: com.winlator.PvZTouchBridge (forgiving tap, rapid tap flush, 1-finger drag
    for Beghouled/sliders, 2-finger aimed right-click, 2-finger scroll, armed RMB tap)
  - CONTROLS_OVERLAY_JAVA: com.winlator.PvZControlsOverlay (0% idle CPU overlay with Clean /
    Tactical / Hero-WASD+JKL modes, draggable floating pill, quick macro menu)
  - patch_controls_smali(merged_tree): minimal smali hooks in XServerDisplayActivity.smali and
    TouchpadView.smali
"""
import os

EXTRA_STUBS = {
    "com/winlator/math/XForm.java": """
package com.winlator.math;
public class XForm {
    public static float[] transformPoint(float[] xform, float x, float y, float[] result) { return result; }
}
""",
    "com/winlator/xserver/ScreenInfo.java": """
package com.winlator.xserver;
public class ScreenInfo {
    public short width;
    public short height;
}
""",
    "com/winlator/xserver/Pointer.java": """
package com.winlator.xserver;
public class Pointer {
    public enum Button {
        BUTTON_LEFT, BUTTON_MIDDLE, BUTTON_RIGHT,
        BUTTON_SCROLL_UP, BUTTON_SCROLL_DOWN,
        BUTTON_SCROLL_CLICK_LEFT, BUTTON_SCROLL_CLICK_RIGHT
    }
    public boolean isButtonPressed(Button button) { return false; }
    public short getX() { return 0; }
    public short getY() { return 0; }
}
""",
    "com/winlator/xserver/XKeycode.java": """
package com.winlator.xserver;
public enum XKeycode {
    KEY_NONE, KEY_ESC, KEY_1, KEY_2, KEY_3, KEY_4, KEY_5, KEY_6, KEY_7, KEY_8, KEY_9, KEY_0,
    KEY_TAB, KEY_Q, KEY_W, KEY_E, KEY_R, KEY_T, KEY_Y, KEY_U, KEY_I, KEY_O, KEY_P,
    KEY_ENTER, KEY_A, KEY_S, KEY_D, KEY_F, KEY_G, KEY_H, KEY_J, KEY_K, KEY_L,
    KEY_Z, KEY_X, KEY_C, KEY_V, KEY_B, KEY_N, KEY_M,
    KEY_SPACE, KEY_UP, KEY_DOWN, KEY_LEFT, KEY_RIGHT, KEY_KP_ADD
}
""",
    "com/winlator/xserver/XServer.java": """
package com.winlator.xserver;
public class XServer {
    public final ScreenInfo screenInfo = new ScreenInfo();
    public final Pointer pointer = new Pointer( );
    public void injectPointerMove(int x, int y) {}
    public void injectPointerButtonPress(Pointer.Button buttonCode) {}
    public void injectPointerButtonRelease(Pointer.Button buttonCode) {}
    public void injectKeyPress(XKeycode xKeycode) {}
    public void injectKeyRelease(XKeycode xKeycode) {}
}
""",
}

TOUCH_BRIDGE_JAVA = r"""
package com.winlator;

import android.os.Handler;
import android.os.Looper;
import android.os.SystemClock;
import android.view.HapticFeedbackConstants;
import android.view.InputDevice;
import android.view.MotionEvent;
import android.view.View;

import com.winlator.math.XForm;
import com.winlator.xserver.Pointer;
import com.winlator.xserver.XServer;

/**
 * High-accuracy touch-to-X11 bridge for PvZ Hybrid Classic v3.20.1.
 *
 * Solves every mobile touch limitation of stock Winlator TouchpadView:
 *  - Forgiving tap window (<= 420ms, <= 34 game px) + instant flush of prior release so rapid
 *    taps (sun, coins, Vasebreaker, Whack-a-Zombie) never get swallowed.
 *  - Single-finger drag:
 *      * Instant drag in DRAG mode (Beghouled / Xep Ngoc, volume sliders, scrollbars).
 *      * Hold-to-drag (320ms stationary press) even in default TAP mode so sliders work anytime.
 *  - Aimed right-click:
 *      * 2-finger tap anywhere moves cursor to finger 1 and injects BUTTON_RIGHT there.
 *      * Overlay "Aim RMB" mode converts next 1-finger tap (or all taps if locked) into RMB at
 *        that exact tile (LawnMower11, cancel seed/shovel, right-click abilities).
 *  - Smooth 2-finger vertical scroll wheel (Achievements & scrollable lists).
 *  - Preserves 4-finger tap (Winlator drawer) and passes external USB/BT mouse straight through.
 */
public final class PvZTouchBridge {
    public static final int TOUCH_MODE_TAP = 0;
    public static final int TOUCH_MODE_DRAG = 1;

    private static volatile int touchMode = TOUCH_MODE_TAP;
    private static volatile int rmbArmState = 0; // 0=off, 1=one-shot, 2=locked
    private static volatile Runnable modeChangedListener;

    private static final Handler MAIN = new Handler(Looper.getMainLooper());
    private static final int MAX_PTRS = 4;

    private static final boolean[] active = new boolean[MAX_PTRS];
    private static final int[] downX = new int[MAX_PTRS];
    private static final int[] downY = new int[MAX_PTRS];
    private static final int[] currX = new int[MAX_PTRS];
    private static final int[] currY = new int[MAX_PTRS];
    private static final float[] tmpPt = new float[2];

    private static int activeCount = 0;
    private static int maxFingers = 0;
    private static long gestureStartMs = 0L;
    private static boolean dragging = false;
    private static boolean scrolling = false;
    private static boolean rightClickedGesture = false;
    private static boolean fourFingerFired = false;
    private static float lastMidY = 0f;
    private static float scrollAccumY = 0f;

    private static boolean leftReleasePending = false;
    private static boolean rightReleasePending = false;
    private static XServer activeServer;
    private static View activeView;

    private static final Runnable LEFT_RELEASE_RUNNABLE = () -> {
        leftReleasePending = false;
        XServer s = activeServer;
        if (s != null) {
            s.injectPointerButtonRelease(Pointer.Button.BUTTON_LEFT);
        }
    };

    private static final Runnable RIGHT_RELEASE_RUNNABLE = () -> {
        rightReleasePending = false;
        XServer s = activeServer;
        if (s != null) {
            s.injectPointerButtonRelease(Pointer.Button.BUTTON_RIGHT);
        }
    };

    private static final Runnable LONG_PRESS_DRAG_RUNNABLE = () -> {
        int id = findFirstActive();
        if (activeCount == 1 && maxFingers == 1 && !dragging && !scrolling && id >= 0) {
            XServer s = activeServer;
            if (s != null) {
                float dist = (float) Math.hypot(currX[id] - downX[id], currY[id] - downY[id]);
                if (dist < 26f) {
                    flushPendingLeftRelease(s);
                    s.injectPointerMove(downX[id], downY[id]);
                    s.injectPointerButtonPress(Pointer.Button.BUTTON_LEFT);
                    if (currX[id] != downX[id] || currY[id] != downY[id]) {
                        s.injectPointerMove(currX[id], currY[id]);
                    }
                    dragging = true;
                    View v = activeView;
                    if (v != null) {
                        v.performHapticFeedback(HapticFeedbackConstants.LONG_PRESS);
                    }
                }
            }
        }
    };

    private PvZTouchBridge() {}

    public static void setModeChangedListener(Runnable r) {
        modeChangedListener = r;
    }

    public static int getTouchMode() {
        return touchMode;
    }

    public static void setTouchMode(int mode) {
        touchMode = (mode == TOUCH_MODE_DRAG) ? TOUCH_MODE_DRAG : TOUCH_MODE_TAP;
        notifyModeChanged();
    }

    public static void toggleDragMode() {
        touchMode = (touchMode == TOUCH_MODE_DRAG) ? TOUCH_MODE_TAP : TOUCH_MODE_DRAG;
        notifyModeChanged();
    }

    public static int getRmbArmState() {
        return rmbArmState;
    }

    public static void setRmbArmState(int state) {
        rmbArmState = Math.max(0, Math.min(2, state));
        notifyModeChanged();
    }

    private static void notifyModeChanged() {
        Runnable r = modeChangedListener;
        if (r != null) MAIN.post(r);
    }

    private static void flushPendingLeftRelease(XServer xServer) {
        if (leftReleasePending) {
            MAIN.removeCallbacks(LEFT_RELEASE_RUNNABLE);
            leftReleasePending = false;
            xServer.injectPointerButtonRelease(Pointer.Button.BUTTON_LEFT);
        }
    }

    private static void flushPendingRightRelease(XServer xServer) {
        if (rightReleasePending) {
            MAIN.removeCallbacks(RIGHT_RELEASE_RUNNABLE);
            rightReleasePending = false;
            xServer.injectPointerButtonRelease(Pointer.Button.BUTTON_RIGHT);
        }
    }

    private static int clampX(XServer s, float gx) {
        int max = (s.screenInfo != null && s.screenInfo.width > 1) ? (s.screenInfo.width - 1) : 1079;
        int ix = Math.round(gx);
        return ix < 0 ? 0 : (ix > max ? max : ix);
    }

    private static int clampY(XServer s, float gy) {
        int max = (s.screenInfo != null && s.screenInfo.height > 1) ? (s.screenInfo.height - 1) : 599;
        int iy = Math.round(gy);
        return iy < 0 ? 0 : (iy > max ? max : iy);
    }

    private static void resetGestureState() {
        MAIN.removeCallbacks(LONG_PRESS_DRAG_RUNNABLE);
        for (int i = 0; i < MAX_PTRS; i++) active[i] = false;
        activeCount = 0;
        maxFingers = 0;
        dragging = false;
        scrolling = false;
        rightClickedGesture = false;
        fourFingerFired = false;
        scrollAccumY = 0f;
    }

    private static void fireClick(XServer xServer, int gx, int gy, boolean rightButton, long holdMs) {
        if (rightButton) {
            flushPendingRightRelease(xServer);
            xServer.injectPointerMove(gx, gy);
            xServer.injectPointerButtonPress(Pointer.Button.BUTTON_RIGHT);
            rightReleasePending = true;
            MAIN.postDelayed(RIGHT_RELEASE_RUNNABLE, holdMs);
        } else {
            flushPendingLeftRelease(xServer);
            xServer.injectPointerMove(gx, gy);
            xServer.injectPointerButtonPress(Pointer.Button.BUTTON_LEFT);
            leftReleasePending = true;
            MAIN.postDelayed(LEFT_RELEASE_RUNNABLE, holdMs);
        }
    }

    /**
     * Entry point invoked from the top of TouchpadView.onTouchEvent(MotionEvent).
     * Returns true if handled, false to fall through to upstream Winlator TouchpadView.
     */
    public static boolean handleTouch(
            XServer xServer,
            float[] xform,
            boolean moveCursorToTouchpoint,
            Runnable fourFingersTapCallback,
            View view,
            MotionEvent event) {
        if (xServer == null || xform == null || !moveCursorToTouchpoint || !view.isEnabled()) {
            return false;
        }
        if (event.isFromSource(InputDevice.SOURCE_MOUSE)) {
            return false;
        }

        activeServer = xServer;
        activeView = view;

        final int action = event.getActionMasked();
        final int actionIndex = event.getActionIndex();
        final int ptrId = event.getPointerId(actionIndex);
        if (ptrId < 0 || ptrId >= MAX_PTRS) return true;

        switch (action) {
            case MotionEvent.ACTION_DOWN: {
                resetGestureState();
                XForm.transformPoint(xform, event.getX(actionIndex), event.getY(actionIndex), tmpPt);
                int gx = clampX(xServer, tmpPt[0]);
                int gy = clampY(xServer, tmpPt[1]);

                active[ptrId] = true;
                downX[ptrId] = currX[ptrId] = gx;
                downY[ptrId] = currY[ptrId] = gy;
                activeCount = 1;
                maxFingers = 1;
                gestureStartMs = SystemClock.uptimeMillis();

                // End any lingering prior tap release so rapid consecutive taps never drop
                flushPendingLeftRelease(xServer);
                xServer.injectPointerMove(gx, gy);

                if (touchMode == TOUCH_MODE_TAP && rmbArmState == 0) {
                    MAIN.postDelayed(LONG_PRESS_DRAG_RUNNABLE, 320L);
                }
                return true;
            }

            case MotionEvent.ACTION_POINTER_DOWN: {
                MAIN.removeCallbacks(LONG_PRESS_DRAG_RUNNABLE);
                if (dragging) {
                    xServer.injectPointerButtonRelease(Pointer.Button.BUTTON_LEFT);
                    dragging = false;
                }
                XForm.transformPoint(xform, event.getX(actionIndex), event.getY(actionIndex), tmpPt);
                int gx = clampX(xServer, tmpPt[0]);
                int gy = clampY(xServer, tmpPt[1]);

                if (!active[ptrId]) {
                    active[ptrId] = true;
                    activeCount++;
                }
                downX[ptrId] = currX[ptrId] = gx;
                downY[ptrId] = currY[ptrId] = gy;
                if (activeCount > maxFingers) maxFingers = activeCount;

                if (activeCount == 2) {
                    scrollAccumY = 0f;
                    scrolling = false;
                    lastMidY = computeActiveMidY();
                }
                return true;
            }

            case MotionEvent.ACTION_MOVE: {
                final int count = event.getPointerCount();
                for (int i = 0; i < count; i++) {
                    int id = event.getPointerId(i);
                    if (id >= 0 && id < MAX_PTRS && active[id]) {
                        XForm.transformPoint(xform, event.getX(i), event.getY(i), tmpPt);
                        currX[id] = clampX(xServer, tmpPt[0]);
                        currY[id] = clampY(xServer, tmpPt[1]);
                    }
                }

                if (activeCount == 1 && maxFingers == 1) {
                    int id = findFirstActive();
                    if (id >= 0) {
                        int gx = currX[id];
                        int gy = currY[id];
                        float dist = (float) Math.hypot(gx - downX[id], gy - downY[id]);

                        if (!dragging && touchMode == TOUCH_MODE_DRAG && rmbArmState == 0 && dist >= 10f) {
                            MAIN.removeCallbacks(LONG_PRESS_DRAG_RUNNABLE);
                            flushPendingLeftRelease(xServer);
                            xServer.injectPointerMove(downX[id], downY[id]);
                            xServer.injectPointerButtonPress(Pointer.Button.BUTTON_LEFT);
                            xServer.injectPointerMove(gx, gy);
                            dragging = true;
                        } else {
                            if (!dragging && dist >= 26f) {
                                MAIN.removeCallbacks(LONG_PRESS_DRAG_RUNNABLE);
                            }
                            xServer.injectPointerMove(gx, gy);
                        }
                    }
                } else if (activeCount == 2) {
                    float midY = computeActiveMidY();
                    float dy = midY - lastMidY;
                    lastMidY = midY;
                    scrollAccumY += dy;

                    final float step = 28f;
                    while (scrollAccumY <= -step) {
                        xServer.injectPointerButtonPress(Pointer.Button.BUTTON_SCROLL_DOWN);
                        xServer.injectPointerButtonRelease(Pointer.Button.BUTTON_SCROLL_DOWN);
                        scrollAccumY += step;
                        scrolling = true;
                    }
                    while (scrollAccumY >= step) {
                        xServer.injectPointerButtonPress(Pointer.Button.BUTTON_SCROLL_UP);
                        xServer.injectPointerButtonRelease(Pointer.Button.BUTTON_SCROLL_UP);
                        scrollAccumY -= step;
                        scrolling = true;
                    }
                }
                return true;
            }

            case MotionEvent.ACTION_POINTER_UP:
            case MotionEvent.ACTION_UP: {
                MAIN.removeCallbacks(LONG_PRESS_DRAG_RUNNABLE);
                XForm.transformPoint(xform, event.getX(actionIndex), event.getY(actionIndex), tmpPt);
                int gx = clampX(xServer, tmpPt[0]);
                int gy = clampY(xServer, tmpPt[1]);
                currX[ptrId] = gx;
                currY[ptrId] = gy;

                long elapsed = SystemClock.uptimeMillis() - gestureStartMs;

                if (maxFingers == 4 && !fourFingerFired && elapsed < 360L && fourFingersTapCallback != null) {
                    if (allActiveWithin(32f)) {
                        fourFingerFired = true;
                        fourFingersTapCallback.run();
                    }
                } else if (maxFingers == 2 && !scrolling && !rightClickedGesture && elapsed < 400L) {
                    if (allActiveWithin(32f)) {
                        int firstId = findFirstActive();
                        int targetId = firstId >= 0 ? firstId : ptrId;
                        rightClickedGesture = true;
                        fireClick(xServer, downX[targetId], downY[targetId], true, 75L);
                    }
                } else if (maxFingers == 1 && activeCount == 1) {
                    if (dragging) {
                        xServer.injectPointerMove(gx, gy);
                        dragging = false;
                        leftReleasePending = true;
                        MAIN.postDelayed(LEFT_RELEASE_RUNNABLE, 25L);
                    } else {
                        float dist = (float) Math.hypot(gx - downX[ptrId], gy - downY[ptrId]);
                        if (dist < 34f && elapsed < 450L) {
                            boolean useRight = false;
                            if (rmbArmState == 1) {
                                useRight = true;
                                rmbArmState = 0;
                                notifyModeChanged();
                            } else if (rmbArmState == 2) {
                                useRight = true;
                            }
                            fireClick(xServer, gx, gy, useRight, 75L);
                        }
                    }
                }

                if (active[ptrId]) {
                    active[ptrId] = false;
                    activeCount = Math.max(0, activeCount - 1);
                }
                if (activeCount == 0 || action == MotionEvent.ACTION_UP) {
                    if (dragging) {
                        xServer.injectPointerButtonRelease(Pointer.Button.BUTTON_LEFT);
                    }
                    resetGestureState();
                } else if (activeCount == 2) {
                    lastMidY = computeActiveMidY();
                    scrollAccumY = 0f;
                }
                return true;
            }

            case MotionEvent.ACTION_CANCEL: {
                if (dragging) {
                    xServer.injectPointerButtonRelease(Pointer.Button.BUTTON_LEFT);
                }
                resetGestureState();
                return true;
            }

            default:
                return true;
        }
    }

    private static int findFirstActive() {
        for (int i = 0; i < MAX_PTRS; i++) {
            if (active[i]) return i;
        }
        return -1;
    }

    private static float computeActiveMidY() {
        float sum = 0f;
        int n = 0;
        for (int i = 0; i < MAX_PTRS; i++) {
            if (active[i]) {
                sum += currY[i];
                n++;
            }
        }
        return n > 0 ? (sum / n) : 0f;
    }

    private static boolean allActiveWithin(float maxDist) {
        for (int i = 0; i < MAX_PTRS; i++) {
            if (active[i]) {
                float d = (float) Math.hypot(currX[i] - downX[i], currY[i] - downY[i]);
                if (d > maxDist) return false;
            }
        }
        return true;
    }
}
"""

CONTROLS_OVERLAY_JAVA = r"""
package com.winlator;

import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.DialogInterface;
import android.content.SharedPreferences;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Handler;
import android.os.Looper;
import android.util.DisplayMetrics;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.HapticFeedbackConstants;
import android.view.MotionEvent;
import android.view.View;
import android.view.ViewGroup;
import android.view.inputmethod.InputMethodManager;
import android.widget.FrameLayout;
import android.widget.HorizontalScrollView;
import android.widget.LinearLayout;
import android.widget.TextView;
import android.widget.Toast;

import com.winlator.xserver.Pointer;
import com.winlator.xserver.XKeycode;
import com.winlator.xserver.XServer;

import java.io.File;
import java.io.RandomAccessFile;

/**
 * Zero-overhead multi-mode control overlay for PvZ Hybrid Classic v3.20.1.
 *
 * Covers every verified keyboard/mouse control across all game modes:
 *  - Mode 0 (Clean): single tiny semi-transparent draggable pill at screen edge.
 *  - Mode 1 (Tactical / Classic): compact bottom dock with 1 (Shovel/Special), RMB cancel,
 *    Aim RMB (1-shot/lock), 1-finger Drag (Beghouled/sliders), x2 (5), 0.25x (7), Pause (Space),
 *    Rules (Tab), Shop (6), Glove (GGG macro), Zombie HP (2), Plant HP (4), Hide UI (3),
 *    Scroll Up/Down (Achievements), Esc, and Quick Codes popup (INFO, XXMMSCARD, TEST, +Wave, etc.).
 *  - Mode 2 (Hero / WASD): multi-touch tactile W/A/S/D D-Pad (bottom-left, discrete 1-tile tap +
 *    smooth grid-paced hold/slide repeat for all 4 WASD modes) + J/K/L Active Skill arc
 *    (bottom-right) + compact quick action cluster (Shovel, RMB, x2, Pause).
 *
 * Performance: zero background threads, zero Timers, zero continuous invalidation -> 0% FPS cost.
 */
public final class PvZControlsOverlay {
    public static final String PREFS = "pvz_controls_prefs";
    private static final String KEY_MODE = "overlay_mode";
    private static final String KEY_ALPHA_IDX = "alpha_idx";
    public static final String KEY_FPS_CAP = "fps_cap";
    private static final String KEY_PILL_X = "pill_x";
    private static final String KEY_PILL_Y = "pill_y";

    private static final int MODE_CLEAN = 0;
    private static final int MODE_TACTICAL = 1;
    private static final int MODE_HERO = 2;

    private static final float[] ALPHAS = new float[] {0.48f, 0.74f, 0.94f};
    private static final int[] FPS_MODES = new int[] {30, 60, 90, 120};

    private final Activity activity;
    private final String edition;
    private final FrameLayout root;
    private final XServer xServer;
    private final SharedPreferences prefs;
    private final Handler handler = new Handler(Looper.getMainLooper());
    private final float density;

    private int mode;
    private int alphaIdx;
    private int fpsIdx;
    private boolean modeMenuOpen = false;

    private TextView togglePill;
    private TextView statusBadge;
    private LinearLayout modeMenu;
    private View tacticalBar;
    private View heroLayer;
    private PvZDPadView dpadView;

    // Dynamic highlight references
    private TextView btnTacDrag;
    private TextView btnTacRmbAim;
    private TextView btnMenuClean;
    private TextView btnMenuTac;
    private TextView btnMenuHero;
    private TextView btnMenuDrag;
    private TextView btnMenuFps;
    private TextView btnMenuAlpha;

    public static int sanitizeFpsCap(int fps) {
        for (int v : FPS_MODES) {
            if (v == fps) return v;
        }
        return 60;
    }

    /**
     * Writes 4-byte LE target FPS in-place (preserving Linux inode) so Wine's MapViewOfFile
     * in PlantsVsZombies.exe picks up 30/60/90/120 FPS switches immediately with 0 syscalls.
     */
    public static void writeFpsCapFile(Context ctx, int fps) {
        int val = sanitizeFpsCap(fps);
        try {
            File gameDir = new File(ctx.getFilesDir(), "pvz_game");
            if (!gameDir.exists()) gameDir.mkdirs();
            File f = new File(gameDir, "fps_cap.bin");
            try (RandomAccessFile raf = new RandomAccessFile(f, "rw")) {
                raf.seek(0L);
                byte[] b = new byte[] {
                    (byte) (val & 0xFF),
                    (byte) ((val >>> 8) & 0xFF),
                    (byte) ((val >>> 16) & 0xFF),
                    (byte) ((val >>> 24) & 0xFF)
                };
                raf.write(b);
            }
        } catch (Throwable ignored) {}
    }

    public static void attach(final Activity activity, final FrameLayout root, final XServer xServer) {
        if (activity == null || root == null || xServer == null) return;
        activity.runOnUiThread(() -> new PvZControlsOverlay(activity, root, xServer).build());
    }

    private PvZControlsOverlay(Activity activity, FrameLayout root, XServer xServer) {
        this.activity = activity;
        this.edition = readEdition(activity);
        this.root = root;
        this.xServer = xServer;
        this.prefs = activity.getSharedPreferences(PREFS, Context.MODE_PRIVATE);
        this.density = activity.getResources().getDisplayMetrics().density;
        this.mode = prefs.getInt(KEY_MODE, MODE_CLEAN);
        this.alphaIdx = Math.max(0, Math.min(ALPHAS.length - 1, prefs.getInt(KEY_ALPHA_IDX, 1)));
        int savedFps = sanitizeFpsCap(prefs.getInt(KEY_FPS_CAP, 60));
        this.fpsIdx = 1;
        for (int i = 0; i < FPS_MODES.length; i++) {
            if (FPS_MODES[i] == savedFps) { this.fpsIdx = i; break; }
        }
        writeFpsCapFile(activity, FPS_MODES[this.fpsIdx]);
    }

    private static String readEdition(Activity activity) {
        try (java.io.BufferedReader reader = new java.io.BufferedReader(
                new java.io.InputStreamReader(activity.getAssets().open("pvz_edition.txt"),
                        java.nio.charset.StandardCharsets.UTF_8))) {
            String stamp = reader.readLine();
            if (stamp != null && stamp.matches("v[0-9.]+-CN-Raw-B[.][0-9]+[.][0-9]+")) return "cn";
            if (stamp != null && stamp.matches("v[0-9.]+-EN-B[.][0-9]+[.][0-9]+")) return "en";
        } catch (java.io.IOException ignored) {
            // Retain the legacy labels for shells without an edition stamp.
        }
        return "vi";
    }

    private String label(String vi, String en, String cn) {
        switch (edition) {
            case "cn": return cn;
            case "en": return en;
            default: return vi;
        }
    }

    private int dp(int v) {
        return Math.round(v * density);
    }

    private GradientDrawable pillBg(int fillColor, int strokeColor, int radiusDp) {
        GradientDrawable gd = new GradientDrawable();
        gd.setColor(fillColor);
        gd.setCornerRadius(dp(radiusDp));
        gd.setStroke(Math.max(1, dp(1)), strokeColor);
        return gd;
    }

    private void build() {
        root.setMotionEventSplittingEnabled(true);

        // 1. Tactical Bottom Bar (Mode 1)
        tacticalBar = buildTacticalBar();
        root.addView(tacticalBar);

        // 2. Hero WASD + J/K/L Layer (Mode 2)
        heroLayer = buildHeroLayer();
        root.addView(heroLayer);

        // 3. Active Touch-Mode Badge (top-center, only shown when Drag or RMB Aim active)
        statusBadge = new TextView(activity);
        statusBadge.setTextColor(Color.WHITE);
        statusBadge.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f);
        statusBadge.setTypeface(Typeface.DEFAULT_BOLD);
        statusBadge.setPadding(dp(10), dp(3), dp(10), dp(3));
        statusBadge.setVisibility(View.GONE);
        statusBadge.setOnClickListener(v -> {
            PvZTouchBridge.setRmbArmState(0);
            PvZTouchBridge.setTouchMode(PvZTouchBridge.TOUCH_MODE_TAP);
        });
        FrameLayout.LayoutParams badgeLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP | Gravity.CENTER_HORIZONTAL);
        badgeLp.topMargin = dp(4);
        root.addView(statusBadge, badgeLp);

        // 4. Compact Mode Switcher Bar (top-right, shown when pill is tapped)
        modeMenu = buildModeMenu();
        root.addView(modeMenu);

        // 5. Draggable Floating Pill (always on top, parked below top-right Menu button by default)
        togglePill = buildFloatingPill();
        root.addView(togglePill);

        PvZTouchBridge.setModeChangedListener(this::refreshDynamicBadges);

        applyModeAndAlpha();
        refreshDynamicBadges();
    }

    private TextView buildFloatingPill() {
        final TextView pill = new TextView(activity);
        pill.setText("PAD");
        pill.setTextColor(0xFFF3F7FA);
        pill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f);
        pill.setTypeface(Typeface.DEFAULT_BOLD);
        pill.setGravity(Gravity.CENTER);
        pill.setPadding(dp(10), dp(6), dp(10), dp(6));
        pill.setBackground(pillBg(0xC814212B, 0x9958D68D, 14));

        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP | Gravity.END);
        lp.topMargin = dp(52);
        lp.rightMargin = dp(6);
        pill.setLayoutParams(lp);

        // Restore saved drag translation if present
        if (prefs.contains(KEY_PILL_X) && prefs.contains(KEY_PILL_Y)) {
            pill.setTranslationX(prefs.getFloat(KEY_PILL_X, 0f));
            pill.setTranslationY(prefs.getFloat(KEY_PILL_Y, 0f));
        }

        pill.setOnTouchListener(new PillTouchListener(this));
        return pill;
    }

    private static final class PillTouchListener implements View.OnTouchListener {
        private final PvZControlsOverlay owner;
        private float downRawX, downRawY, startTx, startTy;
        private boolean moved;

        PillTouchListener(PvZControlsOverlay owner) {
            this.owner = owner;
        }

        @Override
        public boolean onTouch(View v, MotionEvent e) {
            switch (e.getActionMasked()) {
                case MotionEvent.ACTION_DOWN:
                    downRawX = e.getRawX();
                    downRawY = e.getRawY();
                    startTx = v.getTranslationX();
                    startTy = v.getTranslationY();
                    moved = false;
                    return true;
                case MotionEvent.ACTION_MOVE:
                    float dx = e.getRawX() - downRawX;
                    float dy = e.getRawY() - downRawY;
                    if (Math.hypot(dx, dy) > owner.dp(8)) {
                        moved = true;
                    }
                    if (moved) {
                        v.setTranslationX(startTx + dx);
                        v.setTranslationY(startTy + dy);
                    }
                    return true;
                case MotionEvent.ACTION_UP:
                    if (moved) {
                        owner.clampPillToScreen(v);
                        owner.prefs.edit()
                                .putFloat(KEY_PILL_X, v.getTranslationX())
                                .putFloat(KEY_PILL_Y, v.getTranslationY())
                                .apply();
                    } else {
                        owner.toggleMenu(v);
                    }
                    return true;
                default:
                    return true;
            }
        }
    }

    private void toggleMenu(View v) {
        modeMenuOpen = !modeMenuOpen;
        modeMenu.setVisibility(modeMenuOpen ? View.VISIBLE : View.GONE);
        v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
    }

    private void clampPillToScreen(View v) {
        DisplayMetrics dm = activity.getResources().getDisplayMetrics();
        int w = dm.widthPixels;
        int h = dm.heightPixels;
        float tx = v.getTranslationX();
        float ty = v.getTranslationY();
        float left = v.getLeft() + tx;
        float top = v.getTop() + ty;
        if (left < dp(4)) tx += (dp(4) - left);
        if (left + v.getWidth() > w - dp(4)) tx -= (left + v.getWidth() - (w - dp(4)));
        if (top < dp(4)) ty += (dp(4) - top);
        if (top + v.getHeight() > h - dp(4)) ty -= (top + v.getHeight() - (h - dp(4)));
        v.setTranslationX(tx);
        v.setTranslationY(ty);
    }

    private LinearLayout buildModeMenu() {
        LinearLayout bar = new LinearLayout(activity);
        bar.setOrientation(LinearLayout.HORIZONTAL);
        bar.setGravity(Gravity.CENTER_VERTICAL);
        bar.setPadding(dp(4), dp(4), dp(4), dp(4));
        bar.setBackground(pillBg(0xDC0F171E, 0x888FA8BD, 12));
        bar.setVisibility(View.GONE);

        btnMenuClean = makeMenuChip(label("Ẩn", "Hide", "隐藏"), v -> { setMode(MODE_CLEAN); closeMenu(); });
        btnMenuTac = makeMenuChip(label("Phím tắt", "Hotkeys", "快捷键"), v -> { setMode(MODE_TACTICAL); closeMenu(); });
        btnMenuHero = makeMenuChip(label("Anh Hùng", "Hero", "英雄"), v -> { setMode(MODE_HERO); closeMenu(); });
        btnMenuDrag = makeMenuChip(label("Kéo thả", "Drag", "拖动"), v -> { PvZTouchBridge.toggleDragMode(); closeMenu(); });
        btnMenuFps = makeMenuChip("60 FPS", v -> cycleFps());
        btnMenuAlpha = makeMenuChip(label("Mờ", "Opacity", "透明度"), v -> cycleAlpha());
        TextView btnKb = makeMenuChip(label("Gõ phím", "Keyboard", "键盘"), v -> { closeMenu(); openSoftKeyboard(); });
        TextView btnDrawer = makeMenuChip(label("Menu", "Menu", "菜单"), v -> { closeMenu(); activity.onBackPressed(); });

        bar.addView(btnMenuClean);
        bar.addView(btnMenuTac);
        bar.addView(btnMenuHero);
        bar.addView(btnMenuDrag);
        bar.addView(btnMenuFps);
        bar.addView(btnMenuAlpha);
        bar.addView(btnKb);
        bar.addView(btnDrawer);

        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.TOP | Gravity.END);
        lp.topMargin = dp(8);
        lp.rightMargin = dp(8);
        bar.setLayoutParams(lp);
        return bar;
    }

    private TextView makeMenuChip(String label, View.OnClickListener listener) {
        TextView tv = new TextView(activity);
        tv.setText(label);
        tv.setTextColor(Color.WHITE);
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setPadding(dp(9), dp(6), dp(9), dp(6));
        tv.setBackground(pillBg(0xAA1E2B36, 0x66FFFFFF, 8));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(dp(2), 0, dp(2), 0);
        tv.setLayoutParams(lp);
        tv.setOnClickListener(listener);
        return tv;
    }

    private View buildTacticalBar() {
        HorizontalScrollView hsv = new HorizontalScrollView(activity);
        hsv.setHorizontalScrollBarEnabled(false);
        hsv.setOverScrollMode(View.OVER_SCROLL_NEVER);

        LinearLayout row = new LinearLayout(activity);
        row.setOrientation(LinearLayout.HORIZONTAL);
        row.setGravity(Gravity.CENTER_VERTICAL);
        row.setPadding(dp(4), dp(3), dp(4), dp(3));
        row.setBackground(pillBg(0xB80E151B, 0x55FFFFFF, 12));

        row.addView(makeKeyBtn(label("Xẻng", "Shovel", "铲子"), XKeycode.KEY_1, 0xCC1E3A2F));
        row.addView(makeActionBtn(label("Hủy R", "R-Cancel", "右键取消"), 0xCC3B2420, v -> sendRightClickNow()));

        btnTacRmbAim = makeActionBtn(label("Nhắm R", "R-Aim", "右键瞄准"), 0xCC3B2D18, v -> {
            int cur = PvZTouchBridge.getRmbArmState();
            PvZTouchBridge.setRmbArmState(cur == 0 ? 1 : 0);
        });
        btnTacRmbAim.setOnLongClickListener(v -> {
            int cur = PvZTouchBridge.getRmbArmState();
            PvZTouchBridge.setRmbArmState(cur == 2 ? 0 : 2);
            v.performHapticFeedback(HapticFeedbackConstants.LONG_PRESS);
            return true;
        });
        row.addView(btnTacRmbAim);

        btnTacDrag = makeActionBtn(label("Kéo", "Drag", "拖动"), 0xCC1A3142, v -> PvZTouchBridge.toggleDragMode());
        row.addView(btnTacDrag);

        row.addView(makeKeyBtn("x2", XKeycode.KEY_5, 0xCC1B3A4B));
        row.addView(makeKeyBtn("0.25x", XKeycode.KEY_7, 0xCC282B4A));
        row.addView(makeKeyBtn(label("Dừng", "Pause", "暂停"), XKeycode.KEY_SPACE, 0xCC2C333A));
        row.addView(makeKeyBtn(label("Luật", "Rules", "规则"), XKeycode.KEY_TAB, 0xCC2C333A));
        row.addView(makeKeyBtn(label("Shop", "Shop", "商店"), XKeycode.KEY_6, 0xCC3E3219));
        row.addView(makeActionBtn(label("Găng", "Glove", "手套"), 0xCC3C2545,
                v -> sendKeySequence(new XKeycode[] {XKeycode.KEY_G, XKeycode.KEY_G, XKeycode.KEY_G}, 55L)));
        row.addView(makeKeyBtn(label("HP ZB", "Zombie HP", "僵尸血量"), XKeycode.KEY_2, 0xCC263238));
        row.addView(makeKeyBtn(label("HP Cây", "Plant HP", "植物血量"), XKeycode.KEY_4, 0xCC263238));
        row.addView(makeKeyBtn(label("Ẩn UI", "Hide UI", "隐藏界面"), XKeycode.KEY_3, 0xCC263238));
        row.addView(makeActionBtn("▲", 0xCC202A33, v -> sendScrollStep(true)));
        row.addView(makeActionBtn("▼", 0xCC202A33, v -> sendScrollStep(false)));
        row.addView(makeKeyBtn("Esc", XKeycode.KEY_ESC, 0xCC2F2428));
        row.addView(makeActionBtn(label("Mã...", "Codes…", "指令…"), 0xCC242C36, v -> showMacrosDialog()));

        hsv.addView(row, new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));

        FrameLayout.LayoutParams lp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM | Gravity.CENTER_HORIZONTAL);
        lp.bottomMargin = dp(4);
        lp.leftMargin = dp(8);
        lp.rightMargin = dp(8);
        hsv.setLayoutParams(lp);
        return hsv;
    }

    private View buildHeroLayer() {
        FrameLayout layer = new FrameLayout(activity);
        layer.setMotionEventSplittingEnabled(true);
        layer.setLayoutParams(new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.MATCH_PARENT));

        // Bottom-Left: Tactile 4-way W/A/S/D D-Pad (handles all 4 WASD modes)
        dpadView = new PvZDPadView(activity, xServer, handler, density);
        FrameLayout.LayoutParams dpadLp = new FrameLayout.LayoutParams(dp(146), dp(146),
                Gravity.BOTTOM | Gravity.START);
        dpadLp.leftMargin = dp(14);
        dpadLp.bottomMargin = dp(12);
        layer.addView(dpadView, dpadLp);

        // Bottom-Right: Skill Arc (J, K, L) + quick combat strip above
        LinearLayout rightCol = new LinearLayout(activity);
        rightCol.setOrientation(LinearLayout.VERTICAL);
        rightCol.setGravity(Gravity.END);

        LinearLayout miniStrip = new LinearLayout(activity);
        miniStrip.setOrientation(LinearLayout.HORIZONTAL);
        miniStrip.setGravity(Gravity.END);
        miniStrip.setLayoutParams(new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT));
        miniStrip.addView(makeCompactBtn(makeKeyBtn(label("Xẻng", "Shovel", "铲子"), XKeycode.KEY_1, 0xCC1E3A2F)));
        miniStrip.addView(makeCompactBtn(makeActionBtn(label("Hủy R", "R-Cancel", "右键取消"), 0xCC3B2420, v -> sendRightClickNow())));
        miniStrip.addView(makeCompactBtn(makeKeyBtn("x2", XKeycode.KEY_5, 0xCC1B3A4B)));
        miniStrip.addView(makeCompactBtn(makeKeyBtn(label("Dừng", "Pause", "暂停"), XKeycode.KEY_SPACE, 0xCC2C333A)));
        miniStrip.addView(makeCompactBtn(makeKeyBtn(label("Luật", "Rules", "规则"), XKeycode.KEY_TAB, 0xCC2C333A)));
        rightCol.addView(miniStrip);

        LinearLayout skillRow = new LinearLayout(activity);
        skillRow.setOrientation(LinearLayout.HORIZONTAL);
        skillRow.setGravity(Gravity.CENTER_VERTICAL | Gravity.END);
        LinearLayout.LayoutParams srLp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        srLp.topMargin = dp(8);
        skillRow.setLayoutParams(srLp);

        skillRow.addView(makeSkillCircle("J", "S1", XKeycode.KEY_J, 0xD81565C0, 0xFF64B5F6));
        skillRow.addView(makeSkillCircle("K", "S2", XKeycode.KEY_K, 0xD86A1B9A, 0xFFCE93D8));
        skillRow.addView(makeSkillCircle("L", "ULT", XKeycode.KEY_L, 0xD8C62828, 0xFFFFB74D));
        rightCol.addView(skillRow);

        FrameLayout.LayoutParams rightLp = new FrameLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT,
                Gravity.BOTTOM | Gravity.END);
        rightLp.rightMargin = dp(14);
        rightLp.bottomMargin = dp(12);
        layer.addView(rightCol, rightLp);

        return layer;
    }

    private TextView makeCompactBtn(TextView tv) {
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10.5f);
        tv.setPadding(dp(7), dp(5), dp(7), dp(5));
        return tv;
    }

    private TextView makeKeyBtn(String label, final XKeycode keycode, int bgColor) {
        final TextView tv = new TextView(activity);
        tv.setText(label);
        tv.setTextColor(Color.WHITE);
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setGravity(Gravity.CENTER);
        tv.setPadding(dp(9), dp(6), dp(9), dp(6));
        final GradientDrawable normalBg = pillBg(bgColor, 0x66FFFFFF, 8);
        final GradientDrawable downBg = pillBg(0xE83498DB, 0xFFFFFFFF, 8);
        tv.setBackground(normalBg);

        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(dp(2), 0, dp(2), 0);
        tv.setLayoutParams(lp);

        tv.setOnTouchListener((v, e) -> {
            int act = e.getActionMasked();
            if (act == MotionEvent.ACTION_DOWN) {
                v.setBackground(downBg);
                v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
                xServer.injectKeyPress(keycode);
                return true;
            } else if (act == MotionEvent.ACTION_UP || act == MotionEvent.ACTION_CANCEL) {
                v.setBackground(normalBg);
                handler.postDelayed(() -> xServer.injectKeyRelease(keycode), 45L);
                return true;
            }
            return true;
        });
        return tv;
    }

    private TextView makeActionBtn(String label, int bgColor, View.OnClickListener listener) {
        TextView tv = new TextView(activity);
        tv.setText(label);
        tv.setTextColor(Color.WHITE);
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setGravity(Gravity.CENTER);
        tv.setPadding(dp(9), dp(6), dp(9), dp(6));
        tv.setBackground(pillBg(bgColor, 0x66FFFFFF, 8));
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.WRAP_CONTENT, ViewGroup.LayoutParams.WRAP_CONTENT);
        lp.setMargins(dp(2), 0, dp(2), 0);
        tv.setLayoutParams(lp);
        tv.setOnClickListener(listener);
        return tv;
    }

    private View makeSkillCircle(String keyLabel, String subLabel, final XKeycode keycode,
                                 int fillColor, int ringColor) {
        final TextView tv = new TextView(activity);
        tv.setText(keyLabel + "\n" + subLabel);
        tv.setTextColor(Color.WHITE);
        tv.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12f);
        tv.setTypeface(Typeface.DEFAULT_BOLD);
        tv.setGravity(Gravity.CENTER);
        tv.setLineSpacing(0f, 0.9f);

        final GradientDrawable normalBg = new GradientDrawable();
        normalBg.setShape(GradientDrawable.OVAL);
        normalBg.setColor(fillColor);
        normalBg.setStroke(dp(2), ringColor);

        final GradientDrawable downBg = new GradientDrawable();
        downBg.setShape(GradientDrawable.OVAL);
        downBg.setColor(ringColor);
        downBg.setStroke(dp(2), Color.WHITE);

        tv.setBackground(normalBg);
        int sz = dp(56);
        LinearLayout.LayoutParams lp = new LinearLayout.LayoutParams(sz, sz);
        lp.setMargins(dp(6), 0, dp(2), 0);
        tv.setLayoutParams(lp);

        tv.setOnTouchListener((v, e) -> {
            int act = e.getActionMasked();
            if (act == MotionEvent.ACTION_DOWN) {
                v.setBackground(downBg);
                v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
                xServer.injectKeyPress(keycode);
                return true;
            } else if (act == MotionEvent.ACTION_UP || act == MotionEvent.ACTION_CANCEL) {
                v.setBackground(normalBg);
                handler.postDelayed(() -> xServer.injectKeyRelease(keycode), 55L);
                return true;
            }
            return true;
        });
        return tv;
    }

    private void setMode(int newMode) {
        if (dpadView != null && newMode != MODE_HERO) {
            dpadView.cancelActive();
        }
        this.mode = newMode;
        prefs.edit().putInt(KEY_MODE, newMode).apply();
        applyModeAndAlpha();
    }

    private void cycleAlpha() {
        alphaIdx = (alphaIdx + 1) % ALPHAS.length;
        prefs.edit().putInt(KEY_ALPHA_IDX, alphaIdx).apply();
        applyModeAndAlpha();
    }

    private void cycleFps() {
        fpsIdx = (fpsIdx + 1) % FPS_MODES.length;
        int target = FPS_MODES[fpsIdx];
        prefs.edit().putInt(KEY_FPS_CAP, target).apply();
        writeFpsCapFile(activity, target);
        applyModeAndAlpha();
        Toast.makeText(activity, label("Giới hạn FPS: ", "FPS limit: ", "帧率上限：") + target + " FPS", Toast.LENGTH_SHORT).show();
    }

    private void closeMenu() {
        modeMenuOpen = false;
        modeMenu.setVisibility(View.GONE);
    }

    private void applyModeAndAlpha() {
        float a = ALPHAS[alphaIdx];
        tacticalBar.setVisibility(mode == MODE_TACTICAL ? View.VISIBLE : View.GONE);
        heroLayer.setVisibility(mode == MODE_HERO ? View.VISIBLE : View.GONE);

        tacticalBar.setAlpha(a);
        heroLayer.setAlpha(a);
        togglePill.setAlpha(Math.max(0.55f, a));

        if (mode == MODE_HERO) {
            togglePill.setText("HERO");
            togglePill.setBackground(pillBg(0xC82E1B3B, 0xCCCE93D8, 14));
        } else if (mode == MODE_TACTICAL) {
            togglePill.setText("KEY");
            togglePill.setBackground(pillBg(0xC8142C24, 0xCC58D68D, 14));
        } else {
            togglePill.setText("PAD");
            togglePill.setBackground(pillBg(0xB014212B, 0x8858D68D, 14));
        }

        btnMenuClean.setBackground(pillBg(mode == MODE_CLEAN ? 0xDD2E7D32 : 0xAA1E2B36, 0x88FFFFFF, 8));
        btnMenuTac.setBackground(pillBg(mode == MODE_TACTICAL ? 0xDD2E7D32 : 0xAA1E2B36, 0x88FFFFFF, 8));
        btnMenuHero.setBackground(pillBg(mode == MODE_HERO ? 0xDD6A1B9A : 0xAA1E2B36, 0x88FFFFFF, 8));
        if (btnMenuFps != null) {
            int curFps = FPS_MODES[fpsIdx];
            int bg = (curFps == 30) ? 0xDD00695C
                   : (curFps == 60) ? 0xDD2E7D32
                   : (curFps == 90) ? 0xDD1565C0
                   : 0xDD6A1B9A;
            btnMenuFps.setBackground(pillBg(bg, 0x99FFFFFF, 8));
            btnMenuFps.setText(curFps + " FPS");
        }
        btnMenuAlpha.setText(label("Mờ ", "Opacity ", "透明度 ") + Math.round(a * 100f) + "%");
    }

    private void refreshDynamicBadges() {
        boolean drag = (PvZTouchBridge.getTouchMode() == PvZTouchBridge.TOUCH_MODE_DRAG);
        int rmb = PvZTouchBridge.getRmbArmState();

        if (btnTacDrag != null) {
            btnTacDrag.setBackground(pillBg(drag ? 0xE800838F : 0xCC1A3142,
                    drag ? 0xFF80DEEA : 0x66FFFFFF, 8));
            btnTacDrag.setText(drag ? label("Kéo:ON", "Drag: ON", "拖动：开") : label("Kéo", "Drag", "拖动"));
        }
        if (btnMenuDrag != null) {
            btnMenuDrag.setBackground(pillBg(drag ? 0xDD00838F : 0xAA1E2B36, 0x88FFFFFF, 8));
            btnMenuDrag.setText(drag ? label("Kéo:ON", "Drag: ON", "拖动：开") : label("Kéo thả", "Drag", "拖动"));
        }
        if (btnTacRmbAim != null) {
            int bg = (rmb == 0) ? 0xCC3B2D18 : (rmb == 1 ? 0xE8E65100 : 0xE8BF360C);
            btnTacRmbAim.setBackground(pillBg(bg, rmb > 0 ? 0xFFFFE082 : 0x66FFFFFF, 8));
            btnTacRmbAim.setText(rmb == 0 ? label("Nhắm R", "R-Aim", "右键瞄准") : (rmb == 1 ? label("R:1 lần", "R: Once", "右键：单次") : label("R:KHÓA", "R: Locked", "右键：锁定")));
        }

        if (rmb > 0) {
            statusBadge.setText(rmb == 1 ? label("CHẠM Ô ĐỂ CHUỘT PHẢI (chạm đây để tắt)", "Tap a tile to right-click (tap here to cancel)", "点击格子执行右键（点此取消）") : label("KHÓA CHUỘT PHẢI (chạm đây để tắt)", "Right-click locked (tap here to cancel)", "右键已锁定（点此取消）"));
            statusBadge.setBackground(pillBg(0xDCE65100, 0xFFFFE082, 10));
            statusBadge.setVisibility(View.VISIBLE);
        } else if (drag) {
            statusBadge.setText(label("CHẾ ĐỘ KÉO THẢ 1 NGÓN — Xếp Ngọc / Thanh trượt (chạm để tắt)", "Single-finger drag for Beghouled and sliders (tap to cancel)", "单指拖动：宝石迷阵和滑块（点此取消）"));
            statusBadge.setBackground(pillBg(0xDC006978, 0xFF80DEEA, 10));
            statusBadge.setVisibility(View.VISIBLE);
        } else {
            statusBadge.setVisibility(View.GONE);
        }
    }

    private void sendRightClickNow() {
        xServer.injectPointerButtonPress(Pointer.Button.BUTTON_RIGHT);
        handler.postDelayed(() -> xServer.injectPointerButtonRelease(Pointer.Button.BUTTON_RIGHT), 70L);
    }

    private void sendScrollStep(boolean up) {
        // Send both Mouse Wheel (Achievements) and Up/Down arrow (GameSelector/lists)
        Pointer.Button btn = up ? Pointer.Button.BUTTON_SCROLL_UP : Pointer.Button.BUTTON_SCROLL_DOWN;
        for (int i = 0; i < 3; i++) {
            xServer.injectPointerButtonPress(btn);
            xServer.injectPointerButtonRelease(btn);
        }
        final XKeycode arrow = up ? XKeycode.KEY_UP : XKeycode.KEY_DOWN;
        xServer.injectKeyPress(arrow);
        handler.postDelayed(() -> xServer.injectKeyRelease(arrow), 45L);
    }

    private void sendKeySequence(final XKeycode[] keys, final long stepMs) {
        for (int i = 0; i < keys.length; i++) {
            final XKeycode k = keys[i];
            long tPress = i * stepMs * 2L;
            long tRel = tPress + stepMs;
            handler.postDelayed(() -> xServer.injectKeyPress(k), tPress);
            handler.postDelayed(() -> xServer.injectKeyRelease(k), tRel);
        }
    }

    private void sendAsciiMacro(String word) {
        XKeycode[] seq = new XKeycode[word.length()];
        int n = 0;
        for (int i = 0; i < word.length(); i++) {
            XKeycode k = charToKeycode(word.charAt(i));
            if (k != null) seq[n++] = k;
        }
        if (n == 0) return;
        XKeycode[] trimmed = new XKeycode[n];
        System.arraycopy(seq, 0, trimmed, 0, n);
        sendKeySequence(trimmed, 42L);
    }

    private static XKeycode charToKeycode(char c) {
        switch (Character.toUpperCase(c)) {
            case 'A': return XKeycode.KEY_A;
            case 'B': return XKeycode.KEY_B;
            case 'C': return XKeycode.KEY_C;
            case 'D': return XKeycode.KEY_D;
            case 'E': return XKeycode.KEY_E;
            case 'F': return XKeycode.KEY_F;
            case 'G': return XKeycode.KEY_G;
            case 'H': return XKeycode.KEY_H;
            case 'I': return XKeycode.KEY_I;
            case 'J': return XKeycode.KEY_J;
            case 'K': return XKeycode.KEY_K;
            case 'L': return XKeycode.KEY_L;
            case 'M': return XKeycode.KEY_M;
            case 'N': return XKeycode.KEY_N;
            case 'O': return XKeycode.KEY_O;
            case 'P': return XKeycode.KEY_P;
            case 'Q': return XKeycode.KEY_Q;
            case 'R': return XKeycode.KEY_R;
            case 'S': return XKeycode.KEY_S;
            case 'T': return XKeycode.KEY_T;
            case 'U': return XKeycode.KEY_U;
            case 'V': return XKeycode.KEY_V;
            case 'W': return XKeycode.KEY_W;
            case 'X': return XKeycode.KEY_X;
            case 'Y': return XKeycode.KEY_Y;
            case 'Z': return XKeycode.KEY_Z;
            case '0': return XKeycode.KEY_0;
            case '5': return XKeycode.KEY_5;
            default: return null;
        }
    }

    private void openSoftKeyboard() {
        try {
            InputMethodManager imm = (InputMethodManager) activity.getSystemService(Context.INPUT_METHOD_SERVICE);
            if (imm != null) {
                imm.toggleSoftInput(InputMethodManager.SHOW_FORCED, 0);
            }
        } catch (Throwable ignored) {}
    }

    private void showMacrosDialog() {
        final String[] labels = new String[] {
            label("Găng Tay di chuyển cây (GGG — tốn 10 xu, Cây ≥ 900m)", "Move a plant with the glove (GGG, costs 10 coins, plant ≥ 900m)", "手套移动植物（GGG，消耗 10 枚金币，植物 ≥ 900m）"),
            label("Bật/Tắt Chọn thẻ Zombie (XXMMSCARD)", "Toggle zombie card selection (XXMMSCARD)", "切换僵尸选卡（XXMMSCARD）"),
            label("Bật/Tắt Bảng Thông Tin (INFO)", "Toggle information panel (INFO)", "切换信息面板（INFO）"),
            label("Bật/Tắt Chế độ Test (TEST)", "Toggle test mode (TEST)", "切换测试模式（TEST）"),
            label("Gọi đợt quái tiếp trong chế độ Test (Numpad +)", "Start the next wave in test mode (Numpad +)", "测试模式中召唤下一波（小键盘 +）"),
            label("Quà Burger King thứ Năm (FKXQSVIVO50)", "Burger King Thursday gift (FKXQSVIVO50)", "汉堡王星期四礼物（FKXQSVIVO50）"),
            label("Mở Bàn phím ảo Android", "Open Android keyboard", "打开安卓软键盘"),
            label("Hướng dẫn điều khiển mọi chế độ", "Controls help", "操作指南")
        };
        new AlertDialog.Builder(activity)
                .setTitle(label("Lệnh nhanh PvZ Hybrid", "PvZ Hybrid quick commands", "杂交版快捷指令"))
                .setItems(labels, (dialog, which) -> {
                    switch (which) {
                        case 0: sendAsciiMacro("GGG"); break;
                        case 1: sendAsciiMacro("XXMMSCARD"); break;
                        case 2: sendAsciiMacro("INFO"); break;
                        case 3: sendAsciiMacro("TEST"); break;
                        case 4: sendKeySequence(new XKeycode[] {XKeycode.KEY_KP_ADD}, 50L); break;
                        case 5: sendAsciiMacro("FKXQSVIVO50"); break;
                        case 6: openSoftKeyboard(); break;
                        case 7: showControlsHelpDialog(); break;
                    }
                    if (which < 6) {
                        Toast.makeText(activity, label("Đã gửi: ", "Sent: ", "已发送：") + labels[which], Toast.LENGTH_SHORT).show();
                    }
                })
                .setNegativeButton(label("Đóng", "Close", "关闭"), null)
                .show();
    }

    private void showControlsHelpDialog() {
        String help =
                label("• Chạm 1 ngón: Chuột trái (trồng cây, nhặt nắng, bắn Pháo Ngô, đập bình)\n", "• One finger: left-click to plant, collect sun, fire the Cob Cannon or smash a vase.\n", "• 单指点击：左键种植、收集阳光、发射玉米加农炮或砸罐。\n")
                + label("• Giữ 0.3s rồi kéo (hoặc bật nút Kéo): Kéo thả 1 ngón cho Xếp Ngọc (Beghouled) & thanh âm lượng\n", "• Hold for 0.3 seconds and drag, or turn on Drag, to move Beghouled pieces and sliders.\n", "• 长按 0.3 秒后拖动，或开启拖动，用于宝石迷阵和滑块。\n")
                + label("• Chạm 2 ngón / nút Nhắm R: Chuột phải đúng ô chạm (Xe Dọn Mái 11, hủy thẻ/xẻng)\n", "• Two fingers or R-Aim: right-click a tile to use specials or cancel a card or shovel.\n", "• 双指点击或右键瞄准：右击指定格子，使用特殊功能或取消卡片、铲子。\n")
                + label("• Vuốt dọc 2 ngón / nút ▲ ▼: Cuộn trang Thành Tựu & danh sách\n", "• Swipe with two fingers or press ▲ ▼ to scroll achievements and lists.\n", "• 双指滑动或按 ▲ ▼：滚动成就和列表。\n")
                + label("• Chế độ Anh Hùng (nút PAD → Anh Hùng): D-Pad W/A/S/D di chuyển (mọi màn Anh Hùng & cây điều khiển) + J/K/L tung 3 chiêu chủ động; chạm đồng thời tay phải để trồng cây/nhặt nắng\n", "• Hero mode (PAD → Hero): use WASD to move and J/K/L to cast skills. Use your other hand to plant or collect sun.\n", "• 英雄模式（PAD → 英雄）：WASD 移动，J/K/L 释放技能。另一只手可以种植或收集阳光。\n")
                + label("• Phím tắt: 1=Xẻng/Găng đặc biệt, 2=Máu ZB, 3=Ẩn UI, 4=Máu Cây, 5=Tốc x2, 6=Shop Dave, 7=Chậm 0.25x, Tab=Luật màn, Space=Tạm dừng, GGG=Găng Tay, Esc=Menu/Về đầu Thành Tựu\n", "• Hotkeys: 1 shovel/special glove, 2 zombie HP, 3 hide UI, 4 plant HP, 5 double speed, 6 Dave’s shop, 7 quarter speed, Tab rules, Space pause, GGG glove, Esc menu.\n", "• 快捷键：1 铲子／特殊手套，2 僵尸血量，3 隐藏界面，4 植物血量，5 双倍速，6 戴夫商店，7 四分之一速，Tab 规则，空格暂停，GGG 手套，Esc 菜单。\n")
                + label("• Chạm 4 ngón / Back: Mở Menu Winlator", "• Four fingers or Back: open the Winlator menu.", "• 四指点击或返回键：打开 Winlator 菜单。");
        new AlertDialog.Builder(activity)
                .setTitle(label("Điều khiển PvZ Hybrid Classic", "PvZ Hybrid Classic controls", "杂交版经典版操作"))
                .setMessage(help)
                .setPositiveButton(label("Đã hiểu", "OK", "知道了"), null)
                .show();
    }

    /**
     * Tactile 4-way W/A/S/D D-Pad designed specifically for PvZ Hybrid's discrete grid movement.
     * - Initial touch sends 1 crisp tap immediately (moves exactly 1 grid tile).
     * - Holding or sliding thumb smoothly repeats every 130ms after 210ms delay.
     * - Only invalidates Canvas when active direction changes (zero idle overhead).
     */
    private static final class PvZDPadView extends View {
        private static final int DIR_NONE = -1;
        private static final int DIR_UP = 0;
        private static final int DIR_DOWN = 1;
        private static final int DIR_LEFT = 2;
        private static final int DIR_RIGHT = 3;

        private final XServer xServer;
        private final Handler handler;
        private final Paint bgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint ringPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint activePaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint textPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF oval = new RectF();

        private int activeDir = DIR_NONE;
        private final Runnable repeatRunnable = this::onRepeatTick;

        PvZDPadView(Context ctx, XServer xServer, Handler handler, float density) {
            super(ctx);
            this.xServer = xServer;
            this.handler = handler;
            bgPaint.setColor(0xB8101820);
            ringPaint.setColor(0x8890A4AE);
            ringPaint.setStyle(Paint.Style.STROKE);
            ringPaint.setStrokeWidth(Math.round(2f * density));
            activePaint.setColor(0xDD43A047);
            textPaint.setColor(Color.WHITE);
            textPaint.setTextSize(TypedValue.applyDimension(
                    TypedValue.COMPLEX_UNIT_SP, 15f, ctx.getResources().getDisplayMetrics()));
            textPaint.setTypeface(Typeface.DEFAULT_BOLD);
            textPaint.setTextAlign(Paint.Align.CENTER);
        }

        private void onRepeatTick() {
            if (activeDir != DIR_NONE) {
                pulseDir(activeDir);
                handler.postDelayed(repeatRunnable, 130L);
            }
        }

        void cancelActive() {
            handler.removeCallbacks(repeatRunnable);
            if (activeDir != DIR_NONE) {
                activeDir = DIR_NONE;
                invalidate();
            }
        }

        @Override
        protected void onDetachedFromWindow() {
            super.onDetachedFromWindow();
            cancelActive();
        }

        private XKeycode dirToKey(int dir) {
            switch (dir) {
                case DIR_UP: return XKeycode.KEY_W;
                case DIR_DOWN: return XKeycode.KEY_S;
                case DIR_LEFT: return XKeycode.KEY_A;
                case DIR_RIGHT: return XKeycode.KEY_D;
                default: return null;
            }
        }

        private void pulseDir(int dir) {
            final XKeycode k = dirToKey(dir);
            if (k == null) return;
            xServer.injectKeyPress(k);
            handler.postDelayed(() -> xServer.injectKeyRelease(k), 45L);
        }

        private int hitDir(float x, float y) {
            float cx = getWidth() * 0.5f;
            float cy = getHeight() * 0.5f;
            float dx = x - cx;
            float dy = y - cy;
            float r = (float) Math.hypot(dx, dy);
            if (r < getWidth() * 0.13f) return DIR_NONE;
            if (Math.abs(dx) > Math.abs(dy)) {
                return dx < 0 ? DIR_LEFT : DIR_RIGHT;
            } else {
                return dy < 0 ? DIR_UP : DIR_DOWN;
            }
        }

        private void setActiveDir(int newDir) {
            if (newDir == activeDir) return;
            handler.removeCallbacks(repeatRunnable);
            activeDir = newDir;
            invalidate();
            if (newDir != DIR_NONE) {
                performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
                pulseDir(newDir);
                handler.postDelayed(repeatRunnable, 210L);
            }
        }

        @Override
        public boolean onTouchEvent(MotionEvent e) {
            int act = e.getActionMasked();
            if (act == MotionEvent.ACTION_DOWN || act == MotionEvent.ACTION_MOVE) {
                setActiveDir(hitDir(e.getX(), e.getY()));
                return true;
            } else if (act == MotionEvent.ACTION_UP || act == MotionEvent.ACTION_CANCEL) {
                setActiveDir(DIR_NONE);
                return true;
            }
            return true;
        }

        @Override
        protected void onDraw(Canvas canvas) {
            float w = getWidth();
            float h = getHeight();
            float cx = w * 0.5f;
            float cy = h * 0.5f;
            float rad = Math.min(w, h) * 0.47f;

            canvas.drawCircle(cx, cy, rad, bgPaint);

            // Highlight active quadrant
            if (activeDir != DIR_NONE) {
                oval.set(cx - rad, cy - rad, cx + rad, cy + rad);
                float startDeg = 0f;
                if (activeDir == DIR_UP) startDeg = 225f;
                else if (activeDir == DIR_RIGHT) startDeg = 315f;
                else if (activeDir == DIR_DOWN) startDeg = 45f;
                else if (activeDir == DIR_LEFT) startDeg = 135f;
                canvas.drawArc(oval, startDeg, 90f, true, activePaint);
            }

            // Outer ring & subtle cross dividers
            canvas.drawCircle(cx, cy, rad, ringPaint);
            float d = rad * 0.707f;
            canvas.drawLine(cx - d, cy - d, cx + d, cy + d, ringPaint);
            canvas.drawLine(cx - d, cy + d, cx + d, cy - d, ringPaint);
            canvas.drawCircle(cx, cy, rad * 0.24f, bgPaint);
            canvas.drawCircle(cx, cy, rad * 0.24f, ringPaint);

            float offset = rad * 0.63f;
            float textYFix = (textPaint.descent() + textPaint.ascent()) * 0.5f;
            canvas.drawText("W", cx, cy - offset - textYFix, textPaint);
            canvas.drawText("S", cx, cy + offset - textYFix, textPaint);
            canvas.drawText("A", cx - offset, cy - textYFix, textPaint);
            canvas.drawText("D", cx + offset, cy - textYFix, textPaint);
        }
    }
}
"""


def patch_controls_smali(merged_tree: str) -> None:
    """Apply minimal 2-hook smali integration into XServerDisplayActivity and TouchpadView."""
    # 1. Hook XServerDisplayActivity.setupUI() right before return-void to attach PvZControlsOverlay
    xact_path = os.path.join(merged_tree, "smali", "com", "winlator", "XServerDisplayActivity.smali")
    xact = open(xact_path, "r", encoding="utf-8").read().replace("\r\n", "\n")
    old_setup_tail = (
        "    invoke-static {v2, v3}, Lcom/winlator/core/AppUtils;->observeSoftKeyboardVisibility"
        "(Landroid/view/View;Lcom/winlator/core/Callback;)V\n\n"
        "    .line 624\n"
        "    return-void\n"
        ".end method"
    )
    new_setup_tail = (
        "    invoke-static {v2, v3}, Lcom/winlator/core/AppUtils;->observeSoftKeyboardVisibility"
        "(Landroid/view/View;Lcom/winlator/core/Callback;)V\n\n"
        "    iget-object v2, p0, Lcom/winlator/XServerDisplayActivity;->xServer:Lcom/winlator/xserver/XServer;\n\n"
        "    invoke-static {p0, v0, v2}, Lcom/winlator/PvZControlsOverlay;->attach"
        "(Landroid/app/Activity;Landroid/widget/FrameLayout;Lcom/winlator/xserver/XServer;)V\n\n"
        "    .line 624\n"
        "    return-void\n"
        ".end method"
    )
    assert old_setup_tail in xact, "Could not find setupUI() return block in XServerDisplayActivity.smali"
    xact = xact.replace(old_setup_tail, new_setup_tail, 1)
    open(xact_path, "w", encoding="utf-8", newline="\n").write(xact)

    # 2. Hook top of TouchpadView.onTouchEvent(MotionEvent) -> PvZTouchBridge.handleTouch(...)
    tpv_path = os.path.join(merged_tree, "smali", "com", "winlator", "widget", "TouchpadView.smali")
    tpv = open(tpv_path, "r", encoding="utf-8").read().replace("\r\n", "\n")
    old_touch_head = (
        ".method public onTouchEvent(Landroid/view/MotionEvent;)Z\n"
        "    .locals 11\n"
        "    .param p1, \"event\"    # Landroid/view/MotionEvent;\n\n"
        "    .line 139"
    )
    new_touch_head = (
        ".method public onTouchEvent(Landroid/view/MotionEvent;)Z\n"
        "    .locals 11\n"
        "    .param p1, \"event\"    # Landroid/view/MotionEvent;\n\n"
        "    iget-object v0, p0, Lcom/winlator/widget/TouchpadView;->xServer:Lcom/winlator/xserver/XServer;\n\n"
        "    iget-object v1, p0, Lcom/winlator/widget/TouchpadView;->xform:[F\n\n"
        "    iget-boolean v2, p0, Lcom/winlator/widget/TouchpadView;->moveCursorToTouchpoint:Z\n\n"
        "    iget-object v3, p0, Lcom/winlator/widget/TouchpadView;->fourFingersTapCallback:Ljava/lang/Runnable;\n\n"
        "    move-object v4, p0\n\n"
        "    move-object v5, p1\n\n"
        "    invoke-static/range {v0 .. v5}, Lcom/winlator/PvZTouchBridge;->handleTouch"
        "(Lcom/winlator/xserver/XServer;[FZLjava/lang/Runnable;Landroid/view/View;Landroid/view/MotionEvent;)Z\n\n"
        "    move-result v0\n\n"
        "    if-eqz v0, :cond_pvz_orig\n\n"
        "    const/4 v0, 0x1\n\n"
        "    return v0\n\n"
        "    :cond_pvz_orig\n"
        "    .line 139"
    )
    assert old_touch_head in tpv, "Could not find onTouchEvent header in TouchpadView.smali"
    tpv = tpv.replace(old_touch_head, new_touch_head, 1)
    open(tpv_path, "w", encoding="utf-8", newline="\n").write(tpv)
    print("Patched XServerDisplayActivity.smali & TouchpadView.smali with PvZControlsOverlay + PvZTouchBridge hooks.")
