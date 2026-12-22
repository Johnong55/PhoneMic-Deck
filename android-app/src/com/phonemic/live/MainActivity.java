package com.phonemic.live;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
import android.content.SharedPreferences;
import android.content.pm.PackageManager;
import android.content.res.Configuration;
import android.graphics.Canvas;
import android.graphics.Color;
import android.graphics.Insets;
import android.graphics.Paint;
import android.graphics.RectF;
import android.graphics.Typeface;
import android.graphics.drawable.GradientDrawable;
import android.os.Build;
import android.os.Bundle;
import android.text.TextUtils;
import android.util.TypedValue;
import android.view.Gravity;
import android.view.HapticFeedbackConstants;
import android.view.View;
import android.view.WindowInsets;
import android.view.WindowInsetsController;
import android.view.WindowManager;
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.LinearLayout;
import android.widget.ScrollView;
import android.widget.SeekBar;
import android.widget.TextView;
import android.widget.Toast;

import org.json.JSONArray;
import org.json.JSONObject;

import java.io.BufferedReader;
import java.io.InputStreamReader;
import java.io.OutputStream;
import java.net.HttpURLConnection;
import java.net.URL;
import java.nio.charset.StandardCharsets;
import java.util.ArrayList;
import java.util.Arrays;
import java.util.Comparator;
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity implements MicForegroundService.StateListener {
    private static final int REQ_PERMISSIONS = 2001;
    private static final String CONTROL_BASE_URL = "http://127.0.0.1:27191";
    private static final String PREFS_NAME = "phonemic_prefs";
    private static final String PREF_LIGHT_MODE = "light_mode";

    private static final List<String> VALORANT_PRIORITY = Arrays.asList(
            "val_raze", "val_jett", "val_sova", "val_spike_defuse", "val_spike_plant", "val_reyna"
    );

    private static class SoundPad {
        String id;
        String title;
        String subtitle;
        String category;
        int durationMs;
    }

    private static class VoicePreset {
        String id;
        String label;
        float pitchHz;
        float pitch;
        float formant;

        VoicePreset(String id, String label, float pitchHz, float pitch, float formant) {
            this.id = id;
            this.label = label;
            this.pitchHz = pitchHz;
            this.pitch = pitch;
            this.formant = formant;
        }
    }

    private final ExecutorService netExec = Executors.newSingleThreadExecutor();
    private final List<SoundPad> allPads = new ArrayList<>();
    private final List<VoicePreset> voicePresets = new ArrayList<>(Arrays.asList(
            new VoicePreset("off", "Giọng Gốc", 0f, 0f, 1.00f),
            new VoicePreset("vn_girl", "Nữ VN Tự Nhiên", 0f, 5.0f, 1.15f),
            new VoicePreset("vn_soft", "Nữ Nhẹ Nhàng", 0f, 4.0f, 1.12f),
            new VoicePreset("banhbeo", "Gái Bánh Bèo", 0f, 6.5f, 1.18f),
            new VoicePreset("anime", "Anime Nhẹ", 0f, 7.5f, 1.20f),
            new VoicePreset("deep", "Quỷ Trầm", 0f, -4.5f, 0.86f)
    ));

    private LinearLayout rootLayout;
    private LinearLayout topBar;
    private TextView statusPill;
    private Button topMicBtn;
    private Button topMuteBtn;
    private Button stopAllBtn;
    private Button themeBtn;
    private Button settingsBtn;
    private Button refreshBtn;
    private VuMeterView vuMeter;

    private ScrollView deckScroll;
    private LinearLayout deckGridContainer;
    private TextView deckStatusMsg;

    private boolean lightMode = false;
    private boolean pendingAutoStart = false;
    private MicForegroundService.State lastState = MicForegroundService.State.STOPPED;
    private float serverSfxVolume = 0.85f;
    private boolean serverMonitorSfx = true;
    private String activeVoicePreset = "vn_girl";
    private float serverVoicePitch = 5.0f;
    private float serverVoiceFormant = 1.15f;
    private float serverVoiceDenoise = 0.35f;
    private boolean serverMonitorVoice = false;
    private String currentMicMode = MicForegroundService.MODE_VOICE;
    private float currentMicGain = 1.0f;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
        SharedPreferences prefs = getSharedPreferences(PREFS_NAME, MODE_PRIVATE);
        lightMode = prefs.getBoolean(PREF_LIGHT_MODE, false);

        buildUi();
        applyTheme();
        handleIntent(getIntent());
        fetchControlState(false);
    }

    @Override
    protected void onNewIntent(Intent intent) {
        super.onNewIntent(intent);
        setIntent(intent);
        handleIntent(intent);
    }

    @Override
    public void onConfigurationChanged(Configuration newConfig) {
        super.onConfigurationChanged(newConfig);
        renderSingleScreenDeck();
    }

    @Override
    protected void onResume() {
        super.onResume();
        MicForegroundService.setListener(this);
        fetchControlState(false);
    }

    @Override
    protected void onPause() {
        MicForegroundService.setListener(null);
        super.onPause();
    }

    @Override
    protected void onDestroy() {
        netExec.shutdownNow();
        super.onDestroy();
    }

    // Monochrome palette helpers
    private String cBg() { return lightMode ? "#FFFFFF" : "#000000"; }
    private String cCard() { return lightMode ? "#F8F8F8" : "#0D0D0D"; }
    private String cBorder() { return lightMode ? "#C8C8C8" : "#3A3A3A"; }
    private String cInk() { return lightMode ? "#000000" : "#FFFFFF"; }
    private String cMuted() { return lightMode ? "#555555" : "#9A9A9A"; }
    private String cInvBg() { return lightMode ? "#000000" : "#FFFFFF"; }
    private String cInvInk() { return lightMode ? "#FFFFFF" : "#000000"; }
    private String cVuOff() { return lightMode ? "#E5E5E5" : "#222222"; }
    private String cVuOn() { return lightMode ? "#000000" : "#FFFFFF"; }

    private void buildUi() {
        rootLayout = new LinearLayout(this);
        rootLayout.setOrientation(LinearLayout.VERTICAL);
        rootLayout.setPadding(dp(10), dp(10), dp(10), dp(8));

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            rootLayout.setOnApplyWindowInsetsListener((v, insets) -> {
                Insets bars = insets.getInsets(WindowInsets.Type.systemBars());
                v.setPadding(
                        bars.left + dp(10),
                        bars.top + dp(6),
                        bars.right + dp(10),
                        bars.bottom + dp(6)
                );
                return insets;
            });
        }

        // --- Compact Single-Row Top Bar ---
        topBar = new LinearLayout(this);
        topBar.setOrientation(LinearLayout.HORIZONTAL);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        topBar.setPadding(dp(8), dp(7), dp(8), dp(7));

        statusPill = new TextView(this);
        statusPill.setText("OFF");
        statusPill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 9.5f);
        statusPill.setTypeface(Typeface.DEFAULT_BOLD);
        statusPill.setPadding(dp(7), dp(5), dp(7), dp(5));
        LinearLayout.LayoutParams pillLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        pillLp.rightMargin = dp(5);
        topBar.addView(statusPill, pillLp);

        topMicBtn = createCompactBtn("BẬT");
        topMicBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            if (MicForegroundService.isRunning()) {
                sendServiceAction(MicForegroundService.ACTION_STOP);
            } else {
                startMicWithPermission();
            }
        });
        LinearLayout.LayoutParams micLp = new LinearLayout.LayoutParams(0, dp(34), 1f);
        micLp.rightMargin = dp(4);
        topBar.addView(topMicBtn, micLp);

        topMuteBtn = createCompactBtn("MUTE");
        topMuteBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            sendServiceAction(MicForegroundService.ACTION_TOGGLE_MUTE);
        });
        LinearLayout.LayoutParams muteLp = new LinearLayout.LayoutParams(dp(48), dp(34));
        muteLp.rightMargin = dp(4);
        topBar.addView(topMuteBtn, muteLp);

        stopAllBtn = createCompactBtn("STOP");
        stopAllBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            postStopAll();
        });
        LinearLayout.LayoutParams stopLp = new LinearLayout.LayoutParams(dp(50), dp(34));
        stopLp.rightMargin = dp(4);
        topBar.addView(stopAllBtn, stopLp);

        themeBtn = createCompactBtn("◐");
        themeBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 14);
        themeBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            lightMode = !lightMode;
            getSharedPreferences(PREFS_NAME, MODE_PRIVATE)
                    .edit()
                    .putBoolean(PREF_LIGHT_MODE, lightMode)
                    .apply();
            applyTheme();
        });
        LinearLayout.LayoutParams thLp = new LinearLayout.LayoutParams(dp(34), dp(34));
        thLp.rightMargin = dp(4);
        topBar.addView(themeBtn, thLp);

        settingsBtn = createCompactBtn("⚙");
        settingsBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        settingsBtn.setOnClickListener(v -> showSettingsDialog());
        LinearLayout.LayoutParams setLp = new LinearLayout.LayoutParams(dp(34), dp(34));
        setLp.rightMargin = dp(4);
        topBar.addView(settingsBtn, setLp);

        refreshBtn = createCompactBtn("↻");
        refreshBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 15);
        refreshBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            fetchControlState(true);
        });
        LinearLayout.LayoutParams refLp = new LinearLayout.LayoutParams(dp(34), dp(34));
        topBar.addView(refreshBtn, refLp);

        rootLayout.addView(topBar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        // --- Thin Live VU Meter ---
        vuMeter = new VuMeterView(this);
        LinearLayout.LayoutParams vuLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(7));
        vuLp.topMargin = dp(6);
        vuLp.bottomMargin = dp(8);
        rootLayout.addView(vuMeter, vuLp);

        // --- Single-Screen Scrollable Stream Deck ---
        deckScroll = new ScrollView(this);
        deckScroll.setVerticalScrollBarEnabled(false);
        LinearLayout deckWrap = new LinearLayout(this);
        deckWrap.setOrientation(LinearLayout.VERTICAL);

        deckStatusMsg = new TextView(this);
        deckStatusMsg.setText("Đang tải Stream Deck từ Laptop...");
        deckStatusMsg.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        deckStatusMsg.setGravity(Gravity.CENTER);
        deckStatusMsg.setPadding(dp(8), dp(24), dp(8), dp(12));
        deckWrap.addView(deckStatusMsg);

        deckGridContainer = new LinearLayout(this);
        deckGridContainer.setOrientation(LinearLayout.VERTICAL);
        deckWrap.addView(deckGridContainer);

        deckScroll.addView(deckWrap);
        rootLayout.addView(deckScroll, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f));

        setContentView(rootLayout);
    }

    private void applyTheme() {
        int bgColor = Color.parseColor(cBg());
        rootLayout.setBackgroundColor(bgColor);
        getWindow().setStatusBarColor(bgColor);
        getWindow().setNavigationBarColor(bgColor);

        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.R) {
            WindowInsetsController ic = getWindow().getInsetsController();
            if (ic != null) {
                int mask = WindowInsetsController.APPEARANCE_LIGHT_STATUS_BARS
                        | WindowInsetsController.APPEARANCE_LIGHT_NAVIGATION_BARS;
                ic.setSystemBarsAppearance(lightMode ? mask : 0, mask);
            }
        }

        topBar.setBackground(monoBox(cCard(), cBorder(), 12, 1));
        deckStatusMsg.setTextColor(Color.parseColor(cMuted()));
        vuMeter.setColors(cBg(), cVuOff(), cVuOn());

        styleMonoButton(stopAllBtn, true);
        styleMonoButton(themeBtn, false);
        styleMonoButton(settingsBtn, false);
        styleMonoButton(refreshBtn, false);

        renderTopBarMicState(lastState);
        renderSingleScreenDeck();
    }

    private void styleMonoButton(Button b, boolean inverted) {
        b.setBackground(monoBox(inverted ? cInvBg() : cCard(), inverted ? cInvBg() : cBorder(), 8, 1));
        b.setTextColor(Color.parseColor(inverted ? cInvInk() : cInk()));
    }

    private Button createCompactBtn(String text) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10.5f);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAllCaps(false);
        b.setPadding(dp(4), dp(2), dp(4), dp(2));
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        return b;
    }

    private String shortVoiceTag() {
        if ("off".equals(activeVoicePreset)) return "";
        if ("vn_girl".equals(activeVoicePreset)) return " • NỮ VN";
        if ("vn_soft".equals(activeVoicePreset)) return " • NHẸ";
        if ("banhbeo".equals(activeVoicePreset)) return " • BÁNH BÈO";
        if ("anime".equals(activeVoicePreset)) return " • ANIME";
        if ("deep".equals(activeVoicePreset)) return " • DEEP";
        return " • VC";
    }

    private void renderTopBarMicState(MicForegroundService.State state) {
        switch (state) {
            case STREAMING:
                statusPill.setText("LIVE" + shortVoiceTag());
                statusPill.setBackground(monoBox(cInvBg(), cInvBg(), 8, 1));
                statusPill.setTextColor(Color.parseColor(cInvInk()));
                topMicBtn.setText("DỪNG");
                styleMonoButton(topMicBtn, true);
                topMuteBtn.setEnabled(true);
                topMuteBtn.setAlpha(1f);
                topMuteBtn.setText("MUTE");
                styleMonoButton(topMuteBtn, false);
                break;
            case MUTED:
                statusPill.setText("MUTED");
                statusPill.setBackground(monoBox(cInvBg(), cInvBg(), 8, 1));
                statusPill.setTextColor(Color.parseColor(cInvInk()));
                topMicBtn.setText("DỪNG");
                styleMonoButton(topMicBtn, true);
                topMuteBtn.setEnabled(true);
                topMuteBtn.setAlpha(1f);
                topMuteBtn.setText("UNMUTE");
                styleMonoButton(topMuteBtn, true);
                break;
            case WAITING_PC:
                statusPill.setText("CHỜ PC");
                statusPill.setBackground(monoBox(cCard(), cBorder(), 8, 1));
                statusPill.setTextColor(Color.parseColor(cInk()));
                topMicBtn.setText("DỪNG");
                styleMonoButton(topMicBtn, false);
                topMuteBtn.setEnabled(true);
                topMuteBtn.setAlpha(0.75f);
                topMuteBtn.setText("MUTE");
                styleMonoButton(topMuteBtn, false);
                break;
            case ERROR:
                statusPill.setText("LỖI");
                statusPill.setBackground(monoBox(cInvBg(), cInvBg(), 8, 1));
                statusPill.setTextColor(Color.parseColor(cInvInk()));
                topMicBtn.setText("THỬ LẠI");
                styleMonoButton(topMicBtn, false);
                topMuteBtn.setEnabled(false);
                topMuteBtn.setAlpha(0.35f);
                styleMonoButton(topMuteBtn, false);
                break;
            case STOPPED:
            default:
                statusPill.setText("OFF");
                statusPill.setBackground(monoBox(cCard(), cBorder(), 8, 1));
                statusPill.setTextColor(Color.parseColor(cMuted()));
                topMicBtn.setText("BẬT");
                styleMonoButton(topMicBtn, false);
                topMuteBtn.setEnabled(false);
                topMuteBtn.setAlpha(0.35f);
                topMuteBtn.setText("MUTE");
                styleMonoButton(topMuteBtn, false);
                vuMeter.setLevel(0f);
                break;
        }
    }

    private void addSectionHeader(String titleText) {
        LinearLayout headerRow = new LinearLayout(this);
        headerRow.setOrientation(LinearLayout.VERTICAL);
        LinearLayout.LayoutParams hLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        hLp.topMargin = dp(6);
        hLp.bottomMargin = dp(6);

        TextView label = new TextView(this);
        label.setText(titleText);
        label.setTextColor(Color.parseColor(cMuted()));
        label.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10.5f);
        label.setTypeface(Typeface.DEFAULT_BOLD);
        label.setLetterSpacing(0.06f);
        headerRow.addView(label);

        View divider = new View(this);
        divider.setBackgroundColor(Color.parseColor(cBorder()));
        LinearLayout.LayoutParams divLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1));
        divLp.topMargin = dp(4);
        headerRow.addView(divider, divLp);

        deckGridContainer.addView(headerRow, hLp);
    }

    private void addVoiceChangerSection(boolean isLandscape) {
        addSectionHeader("VOICE CHANGER (ĐỔI GIỌNG LIVE)");
        int cols = isLandscape ? 6 : 3;

        LinearLayout currentRow = null;
        for (int i = 0; i < voicePresets.size(); i++) {
            if (i % cols == 0) {
                currentRow = new LinearLayout(this);
                currentRow.setOrientation(LinearLayout.HORIZONTAL);
                LinearLayout.LayoutParams rLp = new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
                rLp.bottomMargin = dp(6);
                deckGridContainer.addView(currentRow, rLp);
            }
            final VoicePreset vp = voicePresets.get(i);
            final boolean isActive = vp.id.equals(activeVoicePreset);

            LinearLayout box = new LinearLayout(this);
            box.setOrientation(LinearLayout.VERTICAL);
            box.setGravity(Gravity.CENTER);
            box.setPadding(dp(6), dp(8), dp(6), dp(8));
            box.setBackground(monoBox(isActive ? cInvBg() : cCard(), isActive ? cInvBg() : cBorder(), 10, 1));
            box.setClickable(true);
            box.setFocusable(true);

            TextView tTitle = new TextView(this);
            tTitle.setText(vp.label);
            tTitle.setTextColor(Color.parseColor(isActive ? cInvInk() : cInk()));
            tTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11.5f);
            tTitle.setTypeface(Typeface.DEFAULT_BOLD);
            tTitle.setGravity(Gravity.CENTER);
            tTitle.setMaxLines(1);
            tTitle.setEllipsize(TextUtils.TruncateAt.END);
            box.addView(tTitle);

            TextView tSub = new TextView(this);
            if ("off".equals(vp.id)) {
                tSub.setText("Bypass");
            } else {
                tSub.setText(String.format("%s%.1fst | %.2fx", vp.pitch > 0 ? "+" : "", vp.pitch, vp.formant));
            }
            tSub.setTextColor(Color.parseColor(isActive ? cInvInk() : cMuted()));
            tSub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 9f);
            tSub.setGravity(Gravity.CENTER);
            tSub.setMaxLines(1);
            box.addView(tSub);

            box.setOnClickListener(v -> {
                v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
                activeVoicePreset = vp.id;
                serverVoicePitch = vp.pitch;
                serverVoiceFormant = vp.formant;
                renderTopBarMicState(lastState);
                renderSingleScreenDeck();
                postVoicePreset(vp.id);
            });

            LinearLayout.LayoutParams pLp = new LinearLayout.LayoutParams(0, dp(48), 1f);
            if (i % cols != cols - 1) pLp.rightMargin = dp(6);
            currentRow.addView(box, pLp);
        }
    }

    private void renderSingleScreenDeck() {
        deckGridContainer.removeAllViews();
        boolean isLandscape = getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE;
        int cols = isLandscape ? 5 : 3;

        // Always render Voice Changer quick presets at top
        addVoiceChangerSection(isLandscape);

        if (allPads.isEmpty()) {
            deckStatusMsg.setVisibility(View.VISIBLE);
            deckStatusMsg.setText("Chưa kết nối được PhoneMic Deck PC (cổng 27191).\nHãy mở PhoneMic PC trên laptop hoặc bấm ↻.");
            return;
        }
        deckStatusMsg.setVisibility(View.GONE);

        List<SoundPad> valPads = new ArrayList<>();
        List<SoundPad> memePads = new ArrayList<>();
        List<SoundPad> customPads = new ArrayList<>();

        for (SoundPad p : allPads) {
            if ("valorant".equals(p.category)) {
                valPads.add(p);
            } else if ("custom".equals(p.category)) {
                customPads.add(p);
            } else {
                memePads.add(p);
            }
        }

        valPads.sort(Comparator.comparingInt(p -> {
            int idx = VALORANT_PRIORITY.indexOf(p.id);
            return idx >= 0 ? idx : 100;
        }));

        if (!valPads.isEmpty()) {
            addSection("VALORANT ULTS & FAKE SPIKE", valPads, cols);
        }
        if (!memePads.isEmpty()) {
            addSection("MEME HÀI", memePads, cols);
        }
        if (!customPads.isEmpty()) {
            addSection("CUSTOM", customPads, cols);
        }
    }

    private void addSection(String headerText, List<SoundPad> pads, int cols) {
        addSectionHeader(headerText + " (" + pads.size() + ")");

        LinearLayout currentRow = null;
        for (int i = 0; i < pads.size(); i++) {
            if (i % cols == 0) {
                currentRow = new LinearLayout(this);
                currentRow.setOrientation(LinearLayout.HORIZONTAL);
                LinearLayout.LayoutParams rLp = new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
                rLp.bottomMargin = dp(6);
                deckGridContainer.addView(currentRow, rLp);
            }
            View padView = createPadView(pads.get(i));
            LinearLayout.LayoutParams pLp = new LinearLayout.LayoutParams(0, dp(68), 1f);
            if (i % cols != cols - 1) {
                pLp.rightMargin = dp(6);
            }
            currentRow.addView(padView, pLp);
        }

        if (currentRow != null) {
            int rem = pads.size() % cols;
            if (rem != 0) {
                for (int k = rem; k < cols; k++) {
                    View spacer = new View(this);
                    LinearLayout.LayoutParams sLp = new LinearLayout.LayoutParams(0, dp(68), 1f);
                    if (k != cols - 1) sLp.rightMargin = dp(6);
                    currentRow.addView(spacer, sLp);
                }
            }
        }
    }

    private View createPadView(final SoundPad pad) {
        final LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(9), dp(8), dp(9), dp(7));
        box.setBackground(monoBox(cCard(), cBorder(), 10, 1));
        box.setClickable(true);
        box.setFocusable(true);

        final TextView tTitle = new TextView(this);
        tTitle.setText(pad.title);
        tTitle.setTextColor(Color.parseColor(cInk()));
        tTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        tTitle.setTypeface(Typeface.DEFAULT_BOLD);
        tTitle.setMaxLines(2);
        tTitle.setEllipsize(TextUtils.TruncateAt.END);
        LinearLayout.LayoutParams ttLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f);
        box.addView(tTitle, ttLp);

        final TextView tSub = new TextView(this);
        tSub.setText(pad.subtitle);
        tSub.setTextColor(Color.parseColor(cMuted()));
        tSub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 9.5f);
        tSub.setMaxLines(1);
        tSub.setEllipsize(TextUtils.TruncateAt.END);
        box.addView(tSub);

        box.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            box.setBackground(monoBox(cInvBg(), cInvBg(), 10, 1));
            tTitle.setTextColor(Color.parseColor(cInvInk()));
            tSub.setTextColor(Color.parseColor(cInvInk()));
            box.postDelayed(() -> {
                box.setBackground(monoBox(cCard(), cBorder(), 10, 1));
                tTitle.setTextColor(Color.parseColor(cInk()));
                tSub.setTextColor(Color.parseColor(cMuted()));
            }, 180);
            playPadOnPc(pad.id);
        });
        return box;
    }

    private void showSettingsDialog() {
        ScrollView sv = new ScrollView(this);
        LinearLayout wrap = new LinearLayout(this);
        wrap.setOrientation(LinearLayout.VERTICAL);
        wrap.setBackgroundColor(Color.parseColor(cBg()));
        wrap.setPadding(dp(18), dp(16), dp(18), dp(12));

        TextView title = new TextView(this);
        title.setText("Cài đặt Mic, Voice Changer & SFX");
        title.setTextColor(Color.parseColor(cInk()));
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        LinearLayout.LayoutParams tLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        tLp.bottomMargin = dp(12);
        wrap.addView(title, tLp);

        // Voice Changer Pitch (+3..+8), Formant (1.10..1.20), Denoise (0..100%)
        final TextView pitchLbl = new TextView(this);
        pitchLbl.setText(String.format("Pitch (+3..+8 st): %s%.1f st", serverVoicePitch > 0 ? "+" : "", serverVoicePitch));
        pitchLbl.setTextColor(Color.parseColor(cInk()));
        pitchLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        wrap.addView(pitchLbl);

        final SeekBar pitchBar = new SeekBar(this);
        pitchBar.setMax(10); // +3.0 to +8.0 in 0.5 steps
        pitchBar.setProgress(Math.max(0, Math.min(10, Math.round((serverVoicePitch - 3.0f) * 2.0f))));
        LinearLayout.LayoutParams pbLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        pbLp.topMargin = dp(4);
        pbLp.bottomMargin = dp(10);
        wrap.addView(pitchBar, pbLp);

        final TextView formantLbl = new TextView(this);
        formantLbl.setText(String.format("Formant (1.10–1.20): %.2fx", serverVoiceFormant));
        formantLbl.setTextColor(Color.parseColor(cInk()));
        formantLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        wrap.addView(formantLbl);

        final SeekBar formantBar = new SeekBar(this);
        formantBar.setMax(10); // 1.10x to 1.20x in 0.01 steps
        formantBar.setProgress(Math.max(0, Math.min(10, Math.round((serverVoiceFormant - 1.10f) * 100.0f))));
        LinearLayout.LayoutParams fbLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        fbLp.topMargin = dp(4);
        fbLp.bottomMargin = dp(10);
        wrap.addView(formantBar, fbLp);

        final TextView denoiseLbl = new TextView(this);
        denoiseLbl.setText(String.format("Khử ồn đầu vào (Denoise): %d%%", Math.round(serverVoiceDenoise * 100f)));
        denoiseLbl.setTextColor(Color.parseColor(cInk()));
        denoiseLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        wrap.addView(denoiseLbl);

        final SeekBar denoiseBar = new SeekBar(this);
        denoiseBar.setMax(20); // 0% to 100% in 5% steps
        denoiseBar.setProgress(Math.max(0, Math.min(20, Math.round(serverVoiceDenoise * 20.0f))));
        LinearLayout.LayoutParams dnLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        dnLp.topMargin = dp(4);
        dnLp.bottomMargin = dp(8);
        wrap.addView(denoiseBar, dnLp);

        final CheckBox monVoiceChk = new CheckBox(this);
        monVoiceChk.setText("Nghe thử giọng đã đổi trên tai nghe PC");
        monVoiceChk.setTextColor(Color.parseColor(cInk()));
        monVoiceChk.setChecked(serverMonitorVoice);
        LinearLayout.LayoutParams mvLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        mvLp.bottomMargin = dp(14);
        wrap.addView(monVoiceChk, mvLp);

        pitchBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                float p = 3.0f + (progress / 2.0f);
                pitchLbl.setText(String.format("Pitch (+3..+8 st): +%.1f st", p));
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                serverVoicePitch = 3.0f + (seekBar.getProgress() / 2.0f);
                activeVoicePreset = "custom";
                postVoiceParams(serverVoicePitch, serverVoiceFormant, serverVoiceDenoise, monVoiceChk.isChecked());
                renderSingleScreenDeck();
                renderTopBarMicState(lastState);
            }
        });
        formantBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                float f = 1.10f + (progress / 100.0f);
                formantLbl.setText(String.format("Formant (1.10–1.20): %.2fx", f));
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                serverVoiceFormant = 1.10f + (seekBar.getProgress() / 100.0f);
                activeVoicePreset = "custom";
                postVoiceParams(serverVoicePitch, serverVoiceFormant, serverVoiceDenoise, monVoiceChk.isChecked());
                renderSingleScreenDeck();
                renderTopBarMicState(lastState);
            }
        });
        denoiseBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                denoiseLbl.setText(String.format("Khử ồn đầu vào (Denoise): %d%%", progress * 5));
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                serverVoiceDenoise = (seekBar.getProgress() * 5) / 100.0f;
                postVoiceDenoise(serverVoiceDenoise);
            }
        });
        monVoiceChk.setOnCheckedChangeListener((btn, checked) -> {
            serverMonitorVoice = checked;
            postVoiceMonitor(checked);
        });

        // Divider
        View div = new View(this);
        div.setBackgroundColor(Color.parseColor(cBorder()));
        LinearLayout.LayoutParams dLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(1));
        dLp.bottomMargin = dp(12);
        wrap.addView(div, dLp);

        // Mic Mode
        TextView modeLbl = new TextView(this);
        modeLbl.setText("Chế độ micro");
        modeLbl.setTextColor(Color.parseColor(cMuted()));
        modeLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        wrap.addView(modeLbl);

        LinearLayout modeRow = new LinearLayout(this);
        modeRow.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams mrLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        mrLp.topMargin = dp(6);
        mrLp.bottomMargin = dp(12);

        final Button bVoice = createCompactBtn("Đàm thoại");
        final Button bStd = createCompactBtn("Tiêu chuẩn");
        final Button bRaw = createCompactBtn("Raw");
        Runnable syncModeBtns = () -> {
            styleMonoButton(bVoice, MicForegroundService.MODE_VOICE.equals(currentMicMode));
            styleMonoButton(bStd, MicForegroundService.MODE_STANDARD.equals(currentMicMode));
            styleMonoButton(bRaw, MicForegroundService.MODE_RAW.equals(currentMicMode));
        };
        syncModeBtns.run();

        View.OnClickListener modeClick = v -> {
            if (v == bVoice) currentMicMode = MicForegroundService.MODE_VOICE;
            else if (v == bStd) currentMicMode = MicForegroundService.MODE_STANDARD;
            else currentMicMode = MicForegroundService.MODE_RAW;
            syncModeBtns.run();
            Intent i = new Intent(MainActivity.this, MicForegroundService.class);
            i.setAction(MicForegroundService.ACTION_UPDATE_SETTINGS);
            i.putExtra(MicForegroundService.EXTRA_MODE, currentMicMode);
            startService(i);
        };
        bVoice.setOnClickListener(modeClick);
        bStd.setOnClickListener(modeClick);
        bRaw.setOnClickListener(modeClick);

        LinearLayout.LayoutParams m1 = new LinearLayout.LayoutParams(0, dp(36), 1f);
        m1.rightMargin = dp(6);
        LinearLayout.LayoutParams m2 = new LinearLayout.LayoutParams(0, dp(36), 1f);
        m2.rightMargin = dp(6);
        LinearLayout.LayoutParams m3 = new LinearLayout.LayoutParams(0, dp(36), 1f);
        modeRow.addView(bVoice, m1);
        modeRow.addView(bStd, m2);
        modeRow.addView(bRaw, m3);
        wrap.addView(modeRow, mrLp);

        final TextView gainLbl = new TextView(this);
        gainLbl.setText(String.format("Độ khuếch đại Mic (Gain): %d%% (%.1fx)", Math.round(currentMicGain * 100), currentMicGain));
        gainLbl.setTextColor(Color.parseColor(cInk()));
        gainLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        wrap.addView(gainLbl);

        SeekBar gainBar = new SeekBar(this);
        gainBar.setMax(25);
        gainBar.setProgress(Math.max(0, Math.min(25, Math.round((currentMicGain - 0.5f) / 0.1f))));
        LinearLayout.LayoutParams gbLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        gbLp.topMargin = dp(4);
        gbLp.bottomMargin = dp(12);
        wrap.addView(gainBar, gbLp);
        gainBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                currentMicGain = 0.5f + (progress * 0.1f);
                gainLbl.setText(String.format("Độ khuếch đại Mic (Gain): %d%% (%.1fx)", Math.round(currentMicGain * 100), currentMicGain));
                if (fromUser) {
                    Intent i = new Intent(MainActivity.this, MicForegroundService.class);
                    i.setAction(MicForegroundService.ACTION_UPDATE_SETTINGS);
                    i.putExtra(MicForegroundService.EXTRA_GAIN, currentMicGain);
                    startService(i);
                }
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {}
        });

        final TextView sfxLbl = new TextView(this);
        int initSfxPct = Math.round(serverSfxVolume * 100f);
        sfxLbl.setText("Âm lượng Meme / Ult (vào Mic): " + initSfxPct + "%");
        sfxLbl.setTextColor(Color.parseColor(cInk()));
        sfxLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        wrap.addView(sfxLbl);

        final SeekBar sfxBar = new SeekBar(this);
        sfxBar.setMax(150);
        sfxBar.setProgress(Math.max(0, Math.min(150, initSfxPct)));
        LinearLayout.LayoutParams sbLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        sbLp.topMargin = dp(4);
        sbLp.bottomMargin = dp(8);
        wrap.addView(sfxBar, sbLp);

        final CheckBox monChk = new CheckBox(this);
        monChk.setText("Nghe Meme / Ult trên tai nghe PC");
        monChk.setTextColor(Color.parseColor(cInk()));
        monChk.setChecked(serverMonitorSfx);
        wrap.addView(monChk);

        sfxBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                sfxLbl.setText("Âm lượng Meme / Ult (vào Mic): " + progress + "%");
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                serverSfxVolume = seekBar.getProgress() / 100f;
                pushPcSettings(serverSfxVolume, monChk.isChecked());
            }
        });
        monChk.setOnCheckedChangeListener((btn, checked) -> {
            serverMonitorSfx = checked;
            pushPcSettings(sfxBar.getProgress() / 100f, serverMonitorSfx);
        });

        sv.addView(wrap);
        new AlertDialog.Builder(this)
                .setView(sv)
                .setPositiveButton("Đóng", null)
                .show();
    }

    private void fetchControlState(final boolean reloadFirst) {
        netExec.execute(() -> {
            try {
                if (reloadFirst) {
                    httpPostJson("/api/reload", "{}");
                }
                String body = httpGet("/api/state");
                JSONObject obj = new JSONObject(body);
                JSONArray arr = obj.optJSONArray("pads");
                final List<SoundPad> parsed = new ArrayList<>();
                if (arr != null) {
                    for (int i = 0; i < arr.length(); i++) {
                        JSONObject item = arr.getJSONObject(i);
                        SoundPad p = new SoundPad();
                        p.id = item.optString("id");
                        p.title = item.optString("title", p.id);
                        p.subtitle = item.optString("subtitle", "");
                        p.category = item.optString("category", "memes");
                        p.durationMs = item.optInt("duration_ms", 1000);
                        parsed.add(p);
                    }
                }
                JSONArray vpArr = obj.optJSONArray("voice_presets");
                final List<VoicePreset> parsedVp = new ArrayList<>();
                if (vpArr != null) {
                    for (int i = 0; i < vpArr.length(); i++) {
                        JSONObject item = vpArr.getJSONObject(i);
                        parsedVp.add(new VoicePreset(
                                item.optString("id", "off"),
                                item.optString("label", ""),
                                (float) item.optDouble("pitch_hz", 0.0),
                                (float) item.optDouble("pitch", 0.0),
                                (float) item.optDouble("formant", 1.0)
                        ));
                    }
                }
                final float vol = (float) obj.optDouble("sfx_volume", 0.85);
                final boolean mon = obj.optBoolean("monitor_sfx", true);
                final String vp = obj.optString("voice_preset", "off");
                final float vPitch = (float) obj.optDouble("voice_pitch", 5.0);
                final float vFormant = (float) obj.optDouble("voice_formant", 1.15);
                final float vDenoise = (float) obj.optDouble("voice_denoise", 0.35);
                final boolean vMon = obj.optBoolean("monitor_voice", false);

                runOnUiThread(() -> {
                    allPads.clear();
                    allPads.addAll(parsed);
                    if (!parsedVp.isEmpty()) {
                        voicePresets.clear();
                        voicePresets.addAll(parsedVp);
                    }
                    serverSfxVolume = vol;
                    serverMonitorSfx = mon;
                    activeVoicePreset = vp;
                    serverVoicePitch = vPitch;
                    serverVoiceFormant = vFormant;
                    serverVoiceDenoise = vDenoise;
                    serverMonitorVoice = vMon;
                    renderTopBarMicState(lastState);
                    renderSingleScreenDeck();
                });
            } catch (Exception ignored) {
                runOnUiThread(() -> {
                    if (allPads.isEmpty()) {
                        renderSingleScreenDeck();
                    }
                });
            }
        });
    }

    private void playPadOnPc(final String padId) {
        netExec.execute(() -> {
            try {
                JSONObject payload = new JSONObject();
                payload.put("id", padId);
                httpPostJson("/api/play", payload.toString());
            } catch (Exception e) {
                runOnUiThread(() -> Toast.makeText(
                        MainActivity.this,
                        "Không gửi được lệnh tới PC (cổng 27191)",
                        Toast.LENGTH_SHORT
                ).show());
            }
        });
    }

    private void postStopAll() {
        netExec.execute(() -> {
            try {
                httpPostJson("/api/stop_all", "{}");
            } catch (Exception ignored) {}
        });
    }

    private void postVoicePreset(final String presetId) {
        netExec.execute(() -> {
            try {
                JSONObject payload = new JSONObject();
                payload.put("preset", presetId);
                httpPostJson("/api/voice", payload.toString());
            } catch (Exception e) {
                runOnUiThread(() -> Toast.makeText(
                        MainActivity.this,
                        "Không đổi được giọng (kiểm tra PhoneMic PC)",
                        Toast.LENGTH_SHORT
                ).show());
            }
        });
    }

    private void postVoiceParams(final float pitch, final float formant, final float denoise, final boolean monitorVoice) {
        netExec.execute(() -> {
            try {
                JSONObject payload = new JSONObject();
                payload.put("pitch", pitch);
                payload.put("formant", formant);
                payload.put("denoise", denoise);
                payload.put("monitor_voice", monitorVoice);
                httpPostJson("/api/voice", payload.toString());
            } catch (Exception ignored) {}
        });
    }

    private void postVoiceDenoise(final float denoise) {
        netExec.execute(() -> {
            try {
                JSONObject payload = new JSONObject();
                payload.put("denoise", denoise);
                httpPostJson("/api/voice", payload.toString());
            } catch (Exception ignored) {}
        });
    }

    private void postVoiceMonitor(final boolean monitorVoice) {
        netExec.execute(() -> {
            try {
                JSONObject payload = new JSONObject();
                payload.put("monitor_voice", monitorVoice);
                httpPostJson("/api/voice", payload.toString());
            } catch (Exception ignored) {}
        });
    }

    private void pushPcSettings(final float sfxVolume, final boolean monitorSfx) {
        netExec.execute(() -> {
            try {
                JSONObject payload = new JSONObject();
                payload.put("sfx_volume", sfxVolume);
                payload.put("monitor_sfx", monitorSfx);
                httpPostJson("/api/settings", payload.toString());
            } catch (Exception ignored) {}
        });
    }

    private String httpGet(String path) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(CONTROL_BASE_URL + path).openConnection();
        conn.setRequestMethod("GET");
        conn.setConnectTimeout(1500);
        conn.setReadTimeout(2500);
        int code = conn.getResponseCode();
        if (code < 200 || code >= 300) {
            throw new RuntimeException("HTTP " + code);
        }
        try (BufferedReader br = new BufferedReader(new InputStreamReader(conn.getInputStream(), StandardCharsets.UTF_8))) {
            StringBuilder sb = new StringBuilder();
            String line;
            while ((line = br.readLine()) != null) sb.append(line);
            return sb.toString();
        } finally {
            conn.disconnect();
        }
    }

    private void httpPostJson(String path, String jsonBody) throws Exception {
        HttpURLConnection conn = (HttpURLConnection) new URL(CONTROL_BASE_URL + path).openConnection();
        conn.setRequestMethod("POST");
        conn.setConnectTimeout(1500);
        conn.setReadTimeout(2500);
        conn.setDoOutput(true);
        conn.setRequestProperty("Content-Type", "application/json; charset=utf-8");
        byte[] bytes = jsonBody.getBytes(StandardCharsets.UTF_8);
        try (OutputStream os = conn.getOutputStream()) {
            os.write(bytes);
        }
        int code = conn.getResponseCode();
        conn.disconnect();
        if (code < 200 || code >= 300) {
            throw new RuntimeException("HTTP " + code);
        }
    }

    private void handleIntent(Intent intent) {
        if (intent == null) return;
        String cmd = intent.getStringExtra("cmd");
        boolean autoStart = intent.getBooleanExtra("auto_start", false) || "start".equals(cmd);
        boolean stopMic = intent.getBooleanExtra("stop_mic", false) || "stop".equals(cmd);
        boolean toggleMute = "toggle_mute".equals(cmd);

        if (stopMic) {
            pendingAutoStart = false;
            sendServiceAction(MicForegroundService.ACTION_STOP);
        } else if (toggleMute) {
            sendServiceAction(MicForegroundService.ACTION_TOGGLE_MUTE);
        } else if (autoStart) {
            startMicWithPermission();
        }
    }

    private void startMicWithPermission() {
        List<String> missing = new ArrayList<>();
        if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) != PackageManager.PERMISSION_GRANTED) {
            missing.add(Manifest.permission.RECORD_AUDIO);
        }
        if (Build.VERSION.SDK_INT >= 33 &&
                checkSelfPermission("android.permission.POST_NOTIFICATIONS") != PackageManager.PERMISSION_GRANTED) {
            missing.add("android.permission.POST_NOTIFICATIONS");
        }

        if (!missing.isEmpty()) {
            pendingAutoStart = true;
            requestPermissions(missing.toArray(new String[0]), REQ_PERMISSIONS);
            return;
        }

        pendingAutoStart = false;
        Intent i = new Intent(this, MicForegroundService.class);
        i.setAction(MicForegroundService.ACTION_START);
        if (Build.VERSION.SDK_INT >= Build.VERSION_CODES.O) {
            startForegroundService(i);
        } else {
            startService(i);
        }
    }

    private void sendServiceAction(String action) {
        Intent i = new Intent(this, MicForegroundService.class);
        i.setAction(action);
        startService(i);
    }

    @Override
    public void onRequestPermissionsResult(int requestCode, String[] permissions, int[] grantResults) {
        super.onRequestPermissionsResult(requestCode, permissions, grantResults);
        if (requestCode == REQ_PERMISSIONS) {
            if (checkSelfPermission(Manifest.permission.RECORD_AUDIO) == PackageManager.PERMISSION_GRANTED) {
                if (pendingAutoStart) {
                    startMicWithPermission();
                }
            } else {
                pendingAutoStart = false;
                statusPill.setText("NO MIC");
                statusPill.setBackground(monoBox(cInvBg(), cInvBg(), 8, 1));
                statusPill.setTextColor(Color.parseColor(cInvInk()));
            }
        }
    }

    @Override
    public void onStateChanged(
            final MicForegroundService.State state,
            final float rmsLevel,
            final String mode,
            final float gain,
            final String errorMsg
    ) {
        final boolean becameStreaming = (state == MicForegroundService.State.STREAMING && lastState != state);
        lastState = state;
        currentMicMode = mode;
        currentMicGain = gain;
        if (becameStreaming && allPads.isEmpty()) {
            fetchControlState(false);
        }

        runOnUiThread(() -> {
            vuMeter.setLevel(rmsLevel);
            renderTopBarMicState(state);
        });
    }

    private GradientDrawable monoBox(String fillHex, String strokeHex, int radiusDp, int strokeDp) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(Color.parseColor(fillHex));
        d.setCornerRadius(dp(radiusDp));
        d.setStroke(dp(strokeDp), Color.parseColor(strokeHex));
        return d;
    }

    private int dp(int value) {
        return Math.round(TypedValue.applyDimension(
                TypedValue.COMPLEX_UNIT_DIP, value, getResources().getDisplayMetrics()));
    }

    private static class VuMeterView extends View {
        private final Paint bgPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final Paint segPaint = new Paint(Paint.ANTI_ALIAS_FLAG);
        private final RectF rect = new RectF();
        private float level = 0f;
        private int offColor = Color.parseColor("#222222");
        private int onColor = Color.parseColor("#FFFFFF");

        VuMeterView(Context ctx) {
            super(ctx);
            bgPaint.setColor(Color.parseColor("#000000"));
        }

        void setColors(String bgHex, String offHex, String onHex) {
            bgPaint.setColor(Color.parseColor(bgHex));
            offColor = Color.parseColor(offHex);
            onColor = Color.parseColor(onHex);
            invalidate();
        }

        void setLevel(float newLevel) {
            this.level = Math.max(0f, Math.min(1f, newLevel));
            invalidate();
        }

        @Override
        protected void onDraw(Canvas canvas) {
            super.onDraw(canvas);
            float w = getWidth();
            float h = getHeight();
            rect.set(0, 0, w, h);
            canvas.drawRoundRect(rect, h / 2f, h / 2f, bgPaint);

            int segments = 24;
            float gap = 4f;
            float segW = (w - gap * (segments + 1)) / segments;
            int active = Math.round(level * segments);

            for (int i = 0; i < segments; i++) {
                float left = gap + i * (segW + gap);
                rect.set(left, 1f, left + segW, h - 1f);
                segPaint.setColor(i < active ? onColor : offColor);
                canvas.drawRoundRect(rect, 3f, 3f, segPaint);
            }
        }
    }
}
