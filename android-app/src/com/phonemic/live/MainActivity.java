package com.phonemic.live;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.HapticFeedbackConstants;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.LinearLayout;
import android.widget.SeekBar;
import android.widget.TextView;
import android.widget.Toast;

import java.util.ArrayList;
import java.util.List;

public class MainActivity extends Activity implements MicForegroundService.StateListener {
    private static final int REQ_PERMISSIONS = 2001;
    private static final String PREFS_NAME = "phonemic_prefs";
    private static final String PREF_LIGHT_MODE = "light_mode";

    private boolean lightMode = false;
    private boolean pendingAutoStart = false;

    private MicForegroundService.State uiState = MicForegroundService.State.STOPPED;
    private String uiMode = MicForegroundService.MODE_VOICE;
    private float uiGain = 1.0f;
    private String uiError = "";
    private boolean themeAppliedOnce = false;
    private boolean isDraggingGain = false;

    private LinearLayout rootLayout;
    private TextView titleText;
    private TextView statusPill;
    private Button themeBtn;
    private TextView stateHeading;
    private TextView stateSub;
    private LevelMeterView levelMeter;
    private Button powerBtn;
    private Button muteBtn;
    private TextView modeLabel;
    private Button modeVoiceBtn;
    private Button modeStdBtn;
    private Button modeRawBtn;
    private TextView gainLabel;
    private SeekBar gainSeek;
    private View divider;

    private static class LevelMeterView extends View {
        private final Paint bgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint fgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF rect = new RectF();
        private float level = 0f;
        private int bgColor = Color.parseColor("#222222");
        private int fgColor = Color.WHITE;

        LevelMeterView(Context ctx) {
            super(ctx);
        }

        void setColors(int bg, int fg) {
            bgColor = bg;
            fgColor = fg;
            invalidate();
        }

        void setLevel(float rms) {
            float target = Math.min(1.0f, Math.max(0.0f, rms * 5.0f));
            level = target > level ? target : level * 0.78f + target * 0.22f;
            invalidate();
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            float h = getHeight();
            float w = getWidth();
            float r = h * 0.5f;
            bgPaint.setColor(bgColor);
            rect.set(0, 0, w, h);
            canvas.drawRoundRect(rect, r, r, bgPaint);
            if (level > 0.01f) {
                fgPaint.setColor(fgColor);
                rect.set(0, 0, Math.max(h, w * level), h);
                canvas.drawRoundRect(rect, r, r, fgPaint);
            }
        }
    }

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);

        SharedPreferences prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        lightMode = prefs.getBoolean(PREF_LIGHT_MODE, false);
        uiMode = prefs.getString(MicForegroundService.EXTRA_MODE, MicForegroundService.MODE_VOICE);
        uiGain = prefs.getFloat(MicForegroundService.EXTRA_GAIN, 1.0f);

        buildUi();
        applyTheme();
        applySystemBars();

        handleIncomingIntent(getIntent());
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIncomingIntent(intent);
    }

    @Override
    protected void onStart() {
        super.onStart();
        MicForegroundService.setListener(this);
    }

    @Override
    protected void onStop() {
        MicForegroundService.setListener(null);
        super.onStop();
    }

    private void handleIncomingIntent(Intent intent) {
        if (intent == null) return;
        if (intent.getBooleanExtra("stop_mic", false)) {
            intent.removeExtra("stop_mic");
            stopMicService();
            return;
        }
        if (intent.getBooleanExtra("auto_start", false)) {
            intent.removeExtra("auto_start");
            if (hasMicPermission()) {
                startMicService();
            } else {
                pendingAutoStart = true;
                requestMicPermissions();
            }
        }
    }

    private int dp(int v) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP, v, getResources().getDisplayMetrics()));
    }

    private int bgColor() { return lightMode ? Color.WHITE : Color.BLACK; }
    private int inkColor() { return lightMode ? Color.BLACK : Color.WHITE; }
    private int mutedColor() { return lightMode ? Color.parseColor("#555555") : Color.parseColor("#999999"); }
    private int borderColor() { return lightMode ? Color.parseColor("#CCCCCC") : Color.parseColor("#333333"); }
    private int trackColor() { return lightMode ? Color.parseColor("#E5E5E5") : Color.parseColor("#222222"); }

    private GradientDrawable pillBg(int fill, int stroke, int radiusDp) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(fill);
        d.setCornerRadius(dp(radiusDp));
        if (stroke != 0) {
            d.setStroke(dp(1), stroke);
        }
        return d;
    }

    private void buildUi() {
        rootLayout = new LinearLayout(this);
        rootLayout.setOrientation(LinearLayout.VERTICAL);
        rootLayout.setPadding(dp(20), dp(18), dp(20), dp(20));

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            rootLayout.setOnApplyWindowInsetsListener((v, insets) -> {
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars());
                v.setPadding(dp(20) + bars.left, dp(16) + bars.top, dp(20) + bars.right, dp(20) + bars.bottom);
                return insets;
            });
        }

        // Top bar
        LinearLayout topBar = new LinearLayout(this);
        topBar.setOrientation(LinearLayout.HORIZONTAL);
        topBar.setGravity(Gravity.CENTER_VERTICAL);

        titleText = new TextView(this);
        titleText.setText("PhoneMic");
        titleText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 22);
        titleText.setTypeface(Typeface.DEFAULT_BOLD);
        topBar.addView(titleText, new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f));

        statusPill = new TextView(this);
        statusPill.setText("READY");
        statusPill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        statusPill.setTypeface(Typeface.DEFAULT_BOLD);
        statusPill.setPadding(dp(10), dp(4), dp(10), dp(4));
        LinearLayout.LayoutParams pillLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        pillLp.setMargins(0, 0, dp(8), 0);
        topBar.addView(statusPill, pillLp);

        themeBtn = new Button(this);
        themeBtn.setText("◐");
        themeBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        themeBtn.setAllCaps(false);
        themeBtn.setPadding(0, 0, 0, 0);
        themeBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY);
            lightMode = !lightMode;
            getSharedPreferences(PREFS_NAME, MODE_PRIVATE).edit().putBoolean(PREF_LIGHT_MODE, lightMode).apply();
            applyTheme();
            applySystemBars();
        });
        topBar.addView(themeBtn, new LinearLayout.LayoutParams(dp(40), dp(36)));
        rootLayout.addView(topBar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        // Center status + level meter
        LinearLayout centerBox = new LinearLayout(this);
        centerBox.setOrientation(LinearLayout.VERTICAL);
        centerBox.setGravity(Gravity.CENTER);
        centerBox.setPadding(0, dp(24), 0, dp(24));

        stateHeading = new TextView(this);
        stateHeading.setText("MIC ĐANG TẮT");
        stateHeading.setTextSize(TypedValue.COMPLEX_UNIT_SP, 26);
        stateHeading.setTypeface(Typeface.DEFAULT_BOLD);
        stateHeading.setGravity(Gravity.CENTER);
        centerBox.addView(stateHeading);

        stateSub = new TextView(this);
        stateSub.setText("Cắm cáp USB ADB • 48 kHz 16-bit PCM");
        stateSub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        stateSub.setGravity(Gravity.CENTER);
        stateSub.setPadding(0, dp(6), 0, dp(24));
        centerBox.addView(stateSub);

        levelMeter = new LevelMeterView(this);
        LinearLayout.LayoutParams meterLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(14));
        meterLp.setMargins(dp(8), 0, dp(8), 0);
        centerBox.addView(levelMeter, meterLp);

        rootLayout.addView(centerBox, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        // Main buttons
        powerBtn = new Button(this);
        powerBtn.setText("BẬT MIC");
        powerBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        powerBtn.setTypeface(Typeface.DEFAULT_BOLD);
        powerBtn.setAllCaps(false);
        powerBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY);
            if (MicForegroundService.isRunning()) {
                stopMicService();
            } else if (hasMicPermission()) {
                startMicService();
            } else {
                pendingAutoStart = true;
                requestMicPermissions();
            }
        });
        LinearLayout.LayoutParams powerLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(60));
        powerLp.setMargins(0, 0, 0, dp(10));
        rootLayout.addView(powerBtn, powerLp);

        muteBtn = new Button(this);
        muteBtn.setText("TẮT TIẾNG (MUTE)");
        muteBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        muteBtn.setTypeface(Typeface.DEFAULT_BOLD);
        muteBtn.setAllCaps(false);
        muteBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY);
            Intent i = new Intent(this, MicForegroundService.class);
            i.setAction(MicForegroundService.ACTION_TOGGLE_MUTE);
            startService(i);
        });
        LinearLayout.LayoutParams muteLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(48));
        muteLp.setMargins(0, 0, 0, dp(20));
        rootLayout.addView(muteBtn, muteLp);

        divider = new View(this);
        LinearLayout.LayoutParams divLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1));
        divLp.setMargins(0, 0, 0, dp(16));
        rootLayout.addView(divider, divLp);

        // Mic Mode selector
        modeLabel = new TextView(this);
        modeLabel.setText("CHẾ ĐỘ MICRO");
        modeLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        modeLabel.setTypeface(Typeface.DEFAULT_BOLD);
        modeLabel.setPadding(0, 0, 0, dp(8));
        rootLayout.addView(modeLabel);

        LinearLayout modeRow = new LinearLayout(this);
        modeRow.setOrientation(LinearLayout.HORIZONTAL);
        modeVoiceBtn = makeModeBtn("Lọc ồn", MicForegroundService.MODE_VOICE);
        modeStdBtn = makeModeBtn("Chuẩn", MicForegroundService.MODE_STANDARD);
        modeRawBtn = makeModeBtn("Thô", MicForegroundService.MODE_RAW);
        LinearLayout.LayoutParams mLp1 = new LinearLayout.LayoutParams(0, dp(42), 1f);
        mLp1.setMargins(0, 0, dp(6), 0);
        LinearLayout.LayoutParams mLp2 = new LinearLayout.LayoutParams(0, dp(42), 1f);
        mLp2.setMargins(0, 0, dp(6), 0);
        LinearLayout.LayoutParams mLp3 = new LinearLayout.LayoutParams(0, dp(42), 1f);
        modeRow.addView(modeVoiceBtn, mLp1);
        modeRow.addView(modeStdBtn, mLp2);
        modeRow.addView(modeRawBtn, mLp3);
        LinearLayout.LayoutParams mrLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        mrLp.setMargins(0, 0, 0, dp(16));
        rootLayout.addView(modeRow, mrLp);

        // Gain slider
        gainLabel = new TextView(this);
        gainLabel.setText(String.format("ĐỘ NHẠY MIC (GAIN): %.1fx", uiGain));
        gainLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        gainLabel.setTypeface(Typeface.DEFAULT_BOLD);
        gainLabel.setPadding(0, 0, 0, dp(4));
        rootLayout.addView(gainLabel);

        gainSeek = new SeekBar(this);
        gainSeek.setMax(25); // 0.5x .. 3.0x step 0.1
        gainSeek.setProgress(Math.max(0, Math.min(25, Math.round((uiGain - 0.5f) * 10f))));
        gainSeek.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                uiGain = 0.5f + progress * 0.1f;
                gainLabel.setText(String.format("ĐỘ NHẠY MIC (GAIN): %.1fx", uiGain));
                if (fromUser) {
                    sendSettingsUpdate();
                }
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) { isDraggingGain = true; }
            @Override public void onStopTrackingTouch(SeekBar seekBar) { isDraggingGain = false; }
        });
        rootLayout.addView(gainSeek, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        setContentView(rootLayout);
    }

    private Button makeModeBtn(String label, String mode) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAllCaps(false);
        b.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.VIRTUAL_KEY);
            uiMode = mode;
            applyTheme();
            sendSettingsUpdate();
        });
        return b;
    }

    private void applySystemBars() {
        getWindow().setStatusBarColor(bgColor());
        getWindow().setNavigationBarColor(bgColor());
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController c = getWindow().getInsetsController();
            if (c != null) {
                int mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                        | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                c.setSystemBarsAppearance(lightMode ? mask : 0, mask);
            }
        }
    }

    private void applyTheme() {
        int bg = bgColor();
        int ink = inkColor();
        int muted = mutedColor();
        int border = borderColor();
        int track = trackColor();

        rootLayout.setBackgroundColor(bg);
        titleText.setTextColor(ink);
        stateHeading.setTextColor(ink);
        stateSub.setTextColor(muted);
        modeLabel.setTextColor(muted);
        gainLabel.setTextColor(muted);
        divider.setBackgroundColor(border);
        levelMeter.setColors(track, ink);

        themeBtn.setTextColor(ink);
        themeBtn.setBackground(pillBg(bg, border, 8));

        boolean live = (uiState == MicForegroundService.State.STREAMING || uiState == MicForegroundService.State.MUTED);
        boolean active = (uiState != MicForegroundService.State.STOPPED);

        if (uiState == MicForegroundService.State.STREAMING) {
            statusPill.setText("LIVE 48KHZ");
            statusPill.setTextColor(bg);
            statusPill.setBackground(pillBg(ink, 0, 99));
            stateHeading.setText("ĐANG THU TRỰC TIẾP");
            stateSub.setText("Đang truyền âm thanh 48 kHz qua USB ADB");
        } else if (uiState == MicForegroundService.State.MUTED) {
            statusPill.setText("MUTED");
            statusPill.setTextColor(ink);
            statusPill.setBackground(pillBg(bg, ink, 99));
            stateHeading.setText("ĐANG TẮT TIẾNG");
            stateSub.setText("Bấm Mute lần nữa để mở tiếng lại");
        } else if (uiState == MicForegroundService.State.WAITING_PC) {
            statusPill.setText("WAITING PC");
            statusPill.setTextColor(muted);
            statusPill.setBackground(pillBg(bg, border, 99));
            stateHeading.setText("ĐANG CHỜ MÁY TÍNH");
            stateSub.setText("Kiểm tra PhoneMic PC đang chạy & adb reverse");
        } else if (uiState == MicForegroundService.State.ERROR) {
            statusPill.setText("ERROR");
            statusPill.setTextColor(ink);
            statusPill.setBackground(pillBg(bg, ink, 99));
            stateHeading.setText("LỖI MICRO");
        } else {
            statusPill.setText("STOPPED");
            statusPill.setTextColor(muted);
            statusPill.setBackground(pillBg(bg, border, 99));
            stateHeading.setText("MIC ĐANG TẮT");
            stateSub.setText("Cắm cáp USB ADB • 48 kHz 16-bit PCM");
        }

        powerBtn.setText(active ? "TẮT MIC" : "BẬT MIC");
        powerBtn.setTextColor(active ? ink : bg);
        powerBtn.setBackground(pillBg(active ? bg : ink, ink, 12));

        muteBtn.setEnabled(live);
        muteBtn.setAlpha(live ? 1.0f : 0.4f);
        boolean isMuted = (uiState == MicForegroundService.State.MUTED);
        muteBtn.setText(isMuted ? "MỞ TIẾNG (UNMUTE)" : "TẮT TIẾNG (MUTE)");
        muteBtn.setTextColor(isMuted ? bg : ink);
        muteBtn.setBackground(pillBg(isMuted ? ink : bg, border, 10));

        styleModeBtn(modeVoiceBtn, MicForegroundService.MODE_VOICE.equals(uiMode), bg, ink, border);
        styleModeBtn(modeStdBtn, MicForegroundService.MODE_STANDARD.equals(uiMode), bg, ink, border);
        styleModeBtn(modeRawBtn, MicForegroundService.MODE_RAW.equals(uiMode), bg, ink, border);
    }

    private void styleModeBtn(Button b, boolean selected, int bg, int ink, int border) {
        b.setTextColor(selected ? bg : ink);
        b.setBackground(pillBg(selected ? ink : bg, selected ? ink : border, 8));
    }

    private boolean hasMicPermission() {
        return checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED;
    }

    private void requestMicPermissions() {
        List<String> req = new ArrayList<>();
        if (!hasMicPermission()) {
            req.add(Manifest.permission.RECORD_AUDIO);
        }
        if (Build.VERSION.SDK_INT >= 33 &&
                checkSelfPermission(Manifest.permission.POST_NOTIFICATIONS) != PackageManager.PERMISSION_GRANTED) {
            req.add(Manifest.permission.POST_NOTIFICATIONS);
        }
        if (!req.isEmpty()) {
            requestPermissions(req.toArray(new String[0]), REQ_PERMISSIONS);
        }
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_PERMISSIONS) {
            if (hasMicPermission()) {
                if (pendingAutoStart) {
                    pendingAutoStart = false;
                    startMicService();
                }
            } else {
                pendingAutoStart = false;
                Toast.makeText(this, "Cần cấp quyền Micro để truyền âm thanh", Toast.LENGTH_SHORT).show();
            }
        }
    }

    private void startMicService() {
        Intent i = new Intent(this, MicForegroundService.class);
        i.setAction(MicForegroundService.ACTION_START);
        i.putExtra(MicForegroundService.EXTRA_MODE, uiMode);
        i.putExtra(MicForegroundService.EXTRA_GAIN, uiGain);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(i);
        } else {
            startService(i);
        }
    }

    private void stopMicService() {
        Intent i = new Intent(this, MicForegroundService.class);
        i.setAction(MicForegroundService.ACTION_STOP);
        startService(i);
    }

    private void sendSettingsUpdate() {
        getSharedPreferences(PREFS_NAME, MODE_PRIVATE).edit()
                .putString(MicForegroundService.EXTRA_MODE, uiMode)
                .putFloat(MicForegroundService.EXTRA_GAIN, uiGain)
                .apply();
        if (MicForegroundService.isRunning()) {
            Intent i = new Intent(this, MicForegroundService.class);
            i.setAction(MicForegroundService.ACTION_UPDATE_SETTINGS);
            i.putExtra(MicForegroundService.EXTRA_MODE, uiMode);
            i.putExtra(MicForegroundService.EXTRA_GAIN, uiGain);
            startService(i);
        }
    }

    @Override
    public void onStateChanged(MicForegroundService.State state, float rmsLevel, String mode, float gain, String errorMsg) {
        runOnUiThread(() -> {
            String err = errorMsg != null ? errorMsg : "";
            boolean changed = !themeAppliedOnce
                    || state != uiState
                    || (mode != null && !mode.equals(uiMode))
                    || !err.equals(uiError);
            uiState = state;
            if (mode != null) uiMode = mode;
            uiError = err;
            if (!isDraggingGain && Math.abs(gain - uiGain) > 0.02f) {
                uiGain = gain;
                gainSeek.setProgress(Math.max(0, Math.min(25, Math.round((uiGain - 0.5f) * 10f))));
                gainLabel.setText(String.format("ĐỘ NHẠY MIC (GAIN): %.1fx", uiGain));
            }
            if (changed) {
                themeAppliedOnce = true;
                applyTheme();
                if (state == MicForegroundService.State.ERROR && !err.isEmpty()) {
                    stateSub.setText(err);
                }
            }
            levelMeter.setLevel(state == MicForegroundService.State.STREAMING ? rmsLevel : 0f);
        });
    }
}
