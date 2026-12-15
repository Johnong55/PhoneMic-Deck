package com.phonemic.live;

import android.Manifest;
import android.app.Activity;
import android.content.Context;
import android.content.Intent;
import android.content.pm.PackageManager;
import android.graphics.Canvas;
import android.graphics.Color;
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
import android.widget.Button;
import android.widget.CheckBox;
import android.widget.FrameLayout;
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
import java.util.List;
import java.util.concurrent.ExecutorService;
import java.util.concurrent.Executors;

public class MainActivity extends Activity implements MicForegroundService.StateListener {
    private static final int REQ_PERMISSIONS = 2001;
    private static final String CONTROL_BASE_URL = "http://127.0.0.1:27191";

    private static class SoundPad {
        String id;
        String title;
        String subtitle;
        String category;
        String color;
        int durationMs;
    }

    private final ExecutorService netExec = Executors.newSingleThreadExecutor();
    private final List<SoundPad> allPads = new ArrayList<>();

    // Top bar & VU meter
    private TextView statusPill;
    private Button topMicBtn;
    private Button topMuteBtn;
    private Button stopAllBtn;
    private VuMeterView vuMeter;

    // Tabs
    private Button tabValBtn;
    private Button tabMemeBtn;
    private Button tabCustomBtn;
    private Button tabMicBtn;
    private String activeTab = "valorant";

    // Content containers
    private ScrollView deckScroll;
    private LinearLayout deckGridContainer;
    private TextView deckStatusMsg;
    private ScrollView micScroll;

    // Mic tab controls
    private TextView micDetailText;
    private Button mainToggleBtn;
    private Button micMuteBtn;
    private Button modeVoiceBtn;
    private Button modeStandardBtn;
    private Button modeRawBtn;
    private SeekBar gainSeekBar;
    private TextView gainLabel;
    private SeekBar sfxVolSeekBar;
    private TextView sfxVolLabel;
    private CheckBox monitorSfxCheck;

    private boolean pendingAutoStart = false;
    private MicForegroundService.State lastState = MicForegroundService.State.STOPPED;
    private boolean updatingFromServer = false;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        buildUi();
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

    private void buildUi() {
        LinearLayout root = new LinearLayout(this);
        root.setOrientation(LinearLayout.VERTICAL);
        root.setBackgroundColor(Color.parseColor("#0F172A"));
        root.setPadding(dp(14), dp(18), dp(14), dp(10));

        // --- Top Bar ---
        LinearLayout topBar = new LinearLayout(this);
        topBar.setOrientation(LinearLayout.HORIZONTAL);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        topBar.setPadding(dp(12), dp(10), dp(12), dp(10));
        topBar.setBackground(roundedRect("#1E293B", 14));

        LinearLayout titleCol = new LinearLayout(this);
        titleCol.setOrientation(LinearLayout.VERTICAL);
        TextView title = new TextView(this);
        title.setText("PhoneMic Deck");
        title.setTextColor(Color.WHITE);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 17);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        titleCol.addView(title);

        statusPill = new TextView(this);
        statusPill.setText("ĐÃ TẮT");
        statusPill.setTextColor(Color.WHITE);
        statusPill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10);
        statusPill.setTypeface(Typeface.DEFAULT_BOLD);
        statusPill.setPadding(dp(8), dp(2), dp(8), dp(2));
        statusPill.setBackground(roundedRect("#334155", 10));
        LinearLayout.LayoutParams pillLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        pillLp.topMargin = dp(3);
        titleCol.addView(statusPill, pillLp);

        LinearLayout.LayoutParams titleColLp = new LinearLayout.LayoutParams(0, LinearLayout.LayoutParams.WRAP_CONTENT, 1f);
        topBar.addView(titleCol, titleColLp);

        topMicBtn = createCompactBtn("BẬT", "#0284C7");
        topMicBtn.setOnClickListener(v -> {
            if (MicForegroundService.isRunning()) {
                sendServiceAction(MicForegroundService.ACTION_STOP);
            } else {
                startMicWithPermission();
            }
        });
        LinearLayout.LayoutParams b1Lp = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, dp(36));
        b1Lp.rightMargin = dp(6);
        topBar.addView(topMicBtn, b1Lp);

        topMuteBtn = createCompactBtn("MUTE", "#334155");
        topMuteBtn.setOnClickListener(v -> sendServiceAction(MicForegroundService.ACTION_TOGGLE_MUTE));
        LinearLayout.LayoutParams b2Lp = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, dp(36));
        b2Lp.rightMargin = dp(6);
        topBar.addView(topMuteBtn, b2Lp);

        stopAllBtn = createCompactBtn("⏹ STOP", "#DC2626");
        stopAllBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            postStopAll();
        });
        LinearLayout.LayoutParams b3Lp = new LinearLayout.LayoutParams(LinearLayout.LayoutParams.WRAP_CONTENT, dp(36));
        topBar.addView(stopAllBtn, b3Lp);

        root.addView(topBar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        // --- Compact VU Meter ---
        vuMeter = new VuMeterView(this);
        LinearLayout.LayoutParams vuLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(12));
        vuLp.topMargin = dp(8);
        vuLp.bottomMargin = dp(10);
        root.addView(vuMeter, vuLp);

        // --- 4-Tab Bar ---
        LinearLayout tabRow = new LinearLayout(this);
        tabRow.setOrientation(LinearLayout.HORIZONTAL);
        tabValBtn = createTabBtn("💥 Valorant", "valorant");
        tabMemeBtn = createTabBtn("😂 Meme", "memes");
        tabCustomBtn = createTabBtn("📁 Custom", "custom");
        tabMicBtn = createTabBtn("🎙️ Mic", "mic");

        LinearLayout.LayoutParams tLp1 = new LinearLayout.LayoutParams(0, dp(38), 1f);
        tLp1.rightMargin = dp(5);
        LinearLayout.LayoutParams tLp2 = new LinearLayout.LayoutParams(0, dp(38), 1f);
        tLp2.rightMargin = dp(5);
        LinearLayout.LayoutParams tLp3 = new LinearLayout.LayoutParams(0, dp(38), 1f);
        tLp3.rightMargin = dp(5);
        LinearLayout.LayoutParams tLp4 = new LinearLayout.LayoutParams(0, dp(38), 0.85f);

        tabRow.addView(tabValBtn, tLp1);
        tabRow.addView(tabMemeBtn, tLp2);
        tabRow.addView(tabCustomBtn, tLp3);
        tabRow.addView(tabMicBtn, tLp4);

        LinearLayout.LayoutParams tabRowLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        tabRowLp.bottomMargin = dp(10);
        root.addView(tabRow, tabRowLp);

        // --- Main Content Frame ---
        FrameLayout contentFrame = new FrameLayout(this);
        LinearLayout.LayoutParams cfLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f);
        root.addView(contentFrame, cfLp);

        // 1) Deck ScrollView
        deckScroll = new ScrollView(this);
        LinearLayout deckWrap = new LinearLayout(this);
        deckWrap.setOrientation(LinearLayout.VERTICAL);

        deckStatusMsg = new TextView(this);
        deckStatusMsg.setText("Đang kết nối Stream Deck tới PC...");
        deckStatusMsg.setTextColor(Color.parseColor("#94A3B8"));
        deckStatusMsg.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        deckStatusMsg.setGravity(Gravity.CENTER);
        deckStatusMsg.setPadding(dp(8), dp(14), dp(8), dp(10));
        deckWrap.addView(deckStatusMsg);

        deckGridContainer = new LinearLayout(this);
        deckGridContainer.setOrientation(LinearLayout.VERTICAL);
        deckWrap.addView(deckGridContainer);

        Button reloadBtn = new Button(this);
        reloadBtn.setText("🔄 Tải lại danh sách âm thanh");
        reloadBtn.setTextColor(Color.WHITE);
        reloadBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        reloadBtn.setAllCaps(false);
        reloadBtn.setBackground(roundedRect("#1E293B", 12));
        reloadBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            fetchControlState(true);
        });
        LinearLayout.LayoutParams rlLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(42));
        rlLp.topMargin = dp(10);
        rlLp.bottomMargin = dp(12);
        deckWrap.addView(reloadBtn, rlLp);

        deckScroll.addView(deckWrap);
        contentFrame.addView(deckScroll);

        // 2) Mic Tab ScrollView
        micScroll = new ScrollView(this);
        micScroll.setVisibility(View.GONE);
        LinearLayout micWrap = new LinearLayout(this);
        micWrap.setOrientation(LinearLayout.VERTICAL);
        micWrap.setGravity(Gravity.CENTER_HORIZONTAL);
        micWrap.setPadding(dp(4), dp(8), dp(4), dp(16));

        micDetailText = new TextView(this);
        micDetailText.setText("Nhấn BẬT MIC hoặc cắm cáp để tự kích hoạt");
        micDetailText.setTextColor(Color.parseColor("#CBD5E1"));
        micDetailText.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        micDetailText.setGravity(Gravity.CENTER);
        LinearLayout.LayoutParams mdLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        mdLp.bottomMargin = dp(14);
        micWrap.addView(micDetailText, mdLp);

        mainToggleBtn = new Button(this);
        mainToggleBtn.setText("BẬT MIC");
        mainToggleBtn.setTextColor(Color.WHITE);
        mainToggleBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 18);
        mainToggleBtn.setTypeface(Typeface.DEFAULT_BOLD);
        mainToggleBtn.setAllCaps(false);
        mainToggleBtn.setBackground(circleDrawable("#0EA5E9", "#38BDF8"));
        mainToggleBtn.setOnClickListener(v -> {
            if (MicForegroundService.isRunning()) {
                sendServiceAction(MicForegroundService.ACTION_STOP);
            } else {
                startMicWithPermission();
            }
        });
        LinearLayout.LayoutParams mtLp = new LinearLayout.LayoutParams(dp(132), dp(132));
        mtLp.bottomMargin = dp(14);
        micWrap.addView(mainToggleBtn, mtLp);

        micMuteBtn = new Button(this);
        micMuteBtn.setText("Tắt tiếng (Mute)");
        micMuteBtn.setTextColor(Color.WHITE);
        micMuteBtn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        micMuteBtn.setAllCaps(false);
        micMuteBtn.setBackground(roundedRect("#1E293B", 12));
        micMuteBtn.setPadding(dp(20), dp(8), dp(20), dp(8));
        micMuteBtn.setOnClickListener(v -> sendServiceAction(MicForegroundService.ACTION_TOGGLE_MUTE));
        LinearLayout.LayoutParams mmLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        mmLp.bottomMargin = dp(16);
        micWrap.addView(micMuteBtn, mmLp);

        // Card settings
        LinearLayout card = new LinearLayout(this);
        card.setOrientation(LinearLayout.VERTICAL);
        card.setBackground(roundedRect("#1E293B", 14));
        card.setPadding(dp(14), dp(14), dp(14), dp(14));

        TextView modeTitle = new TextView(this);
        modeTitle.setText("Chế độ micro");
        modeTitle.setTextColor(Color.parseColor("#94A3B8"));
        modeTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        card.addView(modeTitle);

        LinearLayout modeRow = new LinearLayout(this);
        modeRow.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams mrLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        mrLp.topMargin = dp(8);
        mrLp.bottomMargin = dp(16);
        card.addView(modeRow, mrLp);

        modeVoiceBtn = createModeButton("Đàm thoại", MicForegroundService.MODE_VOICE);
        modeStandardBtn = createModeButton("Tiêu chuẩn", MicForegroundService.MODE_STANDARD);
        modeRawBtn = createModeButton("Raw", MicForegroundService.MODE_RAW);

        LinearLayout.LayoutParams m1 = new LinearLayout.LayoutParams(0, dp(38), 1f);
        m1.rightMargin = dp(6);
        LinearLayout.LayoutParams m2 = new LinearLayout.LayoutParams(0, dp(38), 1f);
        m2.rightMargin = dp(6);
        LinearLayout.LayoutParams m3 = new LinearLayout.LayoutParams(0, dp(38), 1f);
        modeRow.addView(modeVoiceBtn, m1);
        modeRow.addView(modeStandardBtn, m2);
        modeRow.addView(modeRawBtn, m3);

        gainLabel = new TextView(this);
        gainLabel.setText("Độ khuếch đại Mic (Gain): 100% (1.0x)");
        gainLabel.setTextColor(Color.parseColor("#E2E8F0"));
        gainLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        card.addView(gainLabel);

        gainSeekBar = new SeekBar(this);
        gainSeekBar.setMax(25);
        gainSeekBar.setProgress(5);
        LinearLayout.LayoutParams gsLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        gsLp.topMargin = dp(6);
        gsLp.bottomMargin = dp(16);
        card.addView(gainSeekBar, gsLp);
        gainSeekBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                float gain = 0.5f + (progress * 0.1f);
                gainLabel.setText(String.format("Độ khuếch đại Mic (Gain): %d%% (%.1fx)", Math.round(gain * 100), gain));
                if (fromUser) {
                    Intent i = new Intent(MainActivity.this, MicForegroundService.class);
                    i.setAction(MicForegroundService.ACTION_UPDATE_SETTINGS);
                    i.putExtra(MicForegroundService.EXTRA_GAIN, gain);
                    startService(i);
                }
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {}
        });

        sfxVolLabel = new TextView(this);
        sfxVolLabel.setText("Âm lượng Meme / Ult (vào Mic): 85%");
        sfxVolLabel.setTextColor(Color.parseColor("#E2E8F0"));
        sfxVolLabel.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        card.addView(sfxVolLabel);

        sfxVolSeekBar = new SeekBar(this);
        sfxVolSeekBar.setMax(150);
        sfxVolSeekBar.setProgress(85);
        LinearLayout.LayoutParams svLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        svLp.topMargin = dp(6);
        svLp.bottomMargin = dp(12);
        card.addView(sfxVolSeekBar, svLp);
        sfxVolSeekBar.setOnSeekBarChangeListener(new SeekBar.OnSeekBarChangeListener() {
            @Override
            public void onProgressChanged(SeekBar seekBar, int progress, boolean fromUser) {
                sfxVolLabel.setText("Âm lượng Meme / Ult (vào Mic): " + progress + "%");
            }
            @Override public void onStartTrackingTouch(SeekBar seekBar) {}
            @Override public void onStopTrackingTouch(SeekBar seekBar) {
                if (!updatingFromServer) {
                    pushPcSettings(seekBar.getProgress() / 100f, monitorSfxCheck.isChecked());
                }
            }
        });

        monitorSfxCheck = new CheckBox(this);
        monitorSfxCheck.setText("Nghe Meme / Ult trên tai nghe PC");
        monitorSfxCheck.setTextColor(Color.parseColor("#E2E8F0"));
        monitorSfxCheck.setChecked(true);
        monitorSfxCheck.setOnCheckedChangeListener((buttonView, isChecked) -> {
            if (!updatingFromServer) {
                pushPcSettings(sfxVolSeekBar.getProgress() / 100f, isChecked);
            }
        });
        card.addView(monitorSfxCheck);

        micWrap.addView(card, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        micScroll.addView(micWrap);
        contentFrame.addView(micScroll);

        setContentView(root);
        switchTab("valorant");
    }

    private Button createCompactBtn(String text, String hexBg) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextColor(Color.WHITE);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAllCaps(false);
        b.setPadding(dp(10), dp(4), dp(10), dp(4));
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        b.setBackground(roundedRect(hexBg, 10));
        return b;
    }

    private Button createTabBtn(String label, final String tabKey) {
        Button b = new Button(this);
        b.setText(label);
        b.setTextColor(Color.WHITE);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAllCaps(false);
        b.setPadding(dp(4), dp(4), dp(4), dp(4));
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        b.setBackground(roundedRect("#1E293B", 10));
        b.setOnClickListener(v -> switchTab(tabKey));
        return b;
    }

    private void switchTab(String tabKey) {
        activeTab = tabKey;
        tabValBtn.setBackground(roundedRect("valorant".equals(tabKey) ? "#0284C7" : "#1E293B", 10));
        tabMemeBtn.setBackground(roundedRect("memes".equals(tabKey) ? "#0284C7" : "#1E293B", 10));
        tabCustomBtn.setBackground(roundedRect("custom".equals(tabKey) ? "#0284C7" : "#1E293B", 10));
        tabMicBtn.setBackground(roundedRect("mic".equals(tabKey) ? "#0284C7" : "#1E293B", 10));

        if ("mic".equals(tabKey)) {
            deckScroll.setVisibility(View.GONE);
            micScroll.setVisibility(View.VISIBLE);
        } else {
            micScroll.setVisibility(View.GONE);
            deckScroll.setVisibility(View.VISIBLE);
            renderDeckGrid();
        }
    }

    private void renderDeckGrid() {
        deckGridContainer.removeAllViews();
        List<SoundPad> filtered = new ArrayList<>();
        for (SoundPad p : allPads) {
            if (activeTab.equals(p.category)) {
                filtered.add(p);
            }
        }

        if (allPads.isEmpty()) {
            deckStatusMsg.setVisibility(View.VISIBLE);
            deckStatusMsg.setText("Chưa kết nối được PhoneMic Deck PC (cổng 27191).\nHãy mở PhoneMic PC trên laptop hoặc bấm Tải lại.");
            return;
        } else if (filtered.isEmpty()) {
            deckStatusMsg.setVisibility(View.VISIBLE);
            deckStatusMsg.setText("Chưa có âm thanh trong mục Custom.\nMở http://127.0.0.1:27191 trên laptop để Upload file MP3/WAV!");
            return;
        } else {
            deckStatusMsg.setVisibility(View.GONE);
        }

        int cols = 3;
        LinearLayout currentRow = null;
        for (int i = 0; i < filtered.size(); i++) {
            if (i % cols == 0) {
                currentRow = new LinearLayout(this);
                currentRow.setOrientation(LinearLayout.HORIZONTAL);
                LinearLayout.LayoutParams rLp = new LinearLayout.LayoutParams(
                        LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
                rLp.bottomMargin = dp(8);
                deckGridContainer.addView(currentRow, rLp);
            }
            SoundPad pad = filtered.get(i);
            View padView = createPadView(pad);
            LinearLayout.LayoutParams pLp = new LinearLayout.LayoutParams(0, dp(96), 1f);
            if (i % cols != cols - 1) {
                pLp.rightMargin = dp(8);
            }
            currentRow.addView(padView, pLp);
        }
        // Fill empty cells in last row for even alignment
        if (currentRow != null) {
            int rem = filtered.size() % cols;
            if (rem != 0) {
                for (int k = rem; k < cols; k++) {
                    View spacer = new View(this);
                    LinearLayout.LayoutParams sLp = new LinearLayout.LayoutParams(0, dp(96), 1f);
                    if (k != cols - 1) sLp.rightMargin = dp(8);
                    currentRow.addView(spacer, sLp);
                }
            }
        }
    }

    private View createPadView(final SoundPad pad) {
        final LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(10), dp(10), dp(10), dp(8));
        box.setBackground(padBg("#1E293B", pad.color));
        box.setClickable(true);
        box.setFocusable(true);

        View bar = new View(this);
        bar.setBackground(roundedRect(pad.color, 3));
        LinearLayout.LayoutParams barLp = new LinearLayout.LayoutParams(dp(28), dp(4));
        barLp.bottomMargin = dp(6);
        box.addView(bar, barLp);

        TextView tTitle = new TextView(this);
        tTitle.setText(pad.title);
        tTitle.setTextColor(Color.WHITE);
        tTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        tTitle.setTypeface(Typeface.DEFAULT_BOLD);
        tTitle.setMaxLines(2);
        tTitle.setEllipsize(TextUtils.TruncateAt.END);
        box.addView(tTitle);

        TextView tSub = new TextView(this);
        tSub.setText(pad.subtitle);
        tSub.setTextColor(Color.parseColor("#94A3B8"));
        tSub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10);
        tSub.setMaxLines(1);
        tSub.setEllipsize(TextUtils.TruncateAt.END);
        LinearLayout.LayoutParams subLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f);
        subLp.topMargin = dp(2);
        box.addView(tSub, subLp);

        TextView tDur = new TextView(this);
        tDur.setText(String.format("%.1fs", pad.durationMs / 1000.0f));
        tDur.setTextColor(Color.parseColor("#64748B"));
        tDur.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10);
        box.addView(tDur);

        box.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            box.setBackground(padBg("#334155", "#22C55E"));
            box.postDelayed(() -> box.setBackground(padBg("#1E293B", pad.color)), 240);
            playPadOnPc(pad.id);
        });
        return box;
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
                        p.color = item.optString("color", "#0EA5E9");
                        p.durationMs = item.optInt("duration_ms", 1000);
                        parsed.add(p);
                    }
                }
                final int sfxVolPct = Math.round((float) obj.optDouble("sfx_volume", 0.85) * 100f);
                final boolean monSfx = obj.optBoolean("monitor_sfx", true);

                runOnUiThread(() -> {
                    allPads.clear();
                    allPads.addAll(parsed);
                    updatingFromServer = true;
                    sfxVolSeekBar.setProgress(Math.max(0, Math.min(150, sfxVolPct)));
                    monitorSfxCheck.setChecked(monSfx);
                    updatingFromServer = false;
                    if (!"mic".equals(activeTab)) {
                        renderDeckGrid();
                    }
                });
            } catch (Exception ignored) {
                runOnUiThread(() -> {
                    if (allPads.isEmpty() && !"mic".equals(activeTab)) {
                        renderDeckGrid();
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

    private Button createModeButton(String text, final String mode) {
        Button btn = new Button(this);
        btn.setText(text);
        btn.setTextColor(Color.WHITE);
        btn.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        btn.setAllCaps(false);
        btn.setPadding(dp(4), dp(4), dp(4), dp(4));
        btn.setBackground(roundedRect("#334155", 10));
        btn.setOnClickListener(v -> {
            Intent i = new Intent(this, MicForegroundService.class);
            i.setAction(MicForegroundService.ACTION_UPDATE_SETTINGS);
            i.putExtra(MicForegroundService.EXTRA_MODE, mode);
            startService(i);
        });
        return btn;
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
                statusPill.setText("THIẾU QUYỀN MIC");
                statusPill.setBackground(roundedRect("#DC2626", 10));
                micDetailText.setText("Hãy cấp quyền Micro để dùng PhoneMic Deck");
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
        if (becameStreaming && allPads.isEmpty()) {
            fetchControlState(false);
        }

        runOnUiThread(() -> {
            vuMeter.setLevel(rmsLevel);
            updateModeHighlight(mode);

            int targetProgress = Math.round((gain - 0.5f) / 0.1f);
            if (targetProgress >= 0 && targetProgress <= 25 && gainSeekBar.getProgress() != targetProgress) {
                gainSeekBar.setProgress(targetProgress);
            }

            switch (state) {
                case STREAMING:
                    statusPill.setText("LIVE 48KHZ");
                    statusPill.setBackground(roundedRect("#16A34A", 10));
                    topMicBtn.setText("DỪNG");
                    topMicBtn.setBackground(roundedRect("#DC2626", 10));
                    topMuteBtn.setEnabled(true);
                    topMuteBtn.setAlpha(1f);
                    topMuteBtn.setText("MUTE");
                    topMuteBtn.setBackground(roundedRect("#334155", 10));
                    micDetailText.setText("Âm thanh micro 48 kHz đang truyền trực tiếp");
                    mainToggleBtn.setText("DỪNG MIC");
                    mainToggleBtn.setBackground(circleDrawable("#DC2626", "#F87171"));
                    micMuteBtn.setEnabled(true);
                    micMuteBtn.setAlpha(1f);
                    micMuteBtn.setText("Tắt tiếng (Mute)");
                    break;
                case MUTED:
                    statusPill.setText("MUTED");
                    statusPill.setBackground(roundedRect("#D97706", 10));
                    topMicBtn.setText("DỪNG");
                    topMicBtn.setBackground(roundedRect("#DC2626", 10));
                    topMuteBtn.setEnabled(true);
                    topMuteBtn.setAlpha(1f);
                    topMuteBtn.setText("UNMUTE");
                    topMuteBtn.setBackground(roundedRect("#D97706", 10));
                    micDetailText.setText("Micro tạm ngắt tiếng — Meme/Ult vẫn phát bình thường");
                    mainToggleBtn.setText("DỪNG MIC");
                    mainToggleBtn.setBackground(circleDrawable("#DC2626", "#F87171"));
                    micMuteBtn.setEnabled(true);
                    micMuteBtn.setAlpha(1f);
                    micMuteBtn.setText("Bật tiếng (Unmute)");
                    break;
                case WAITING_PC:
                    statusPill.setText("CHỜ PC");
                    statusPill.setBackground(roundedRect("#D97706", 10));
                    topMicBtn.setText("DỪNG");
                    topMicBtn.setBackground(roundedRect("#B45309", 10));
                    topMuteBtn.setEnabled(true);
                    topMuteBtn.setAlpha(0.8f);
                    micDetailText.setText("Đang đợi PhoneMic PC trên laptop mở cổng 27190...");
                    mainToggleBtn.setText("DỪNG MIC");
                    mainToggleBtn.setBackground(circleDrawable("#B45309", "#F59E0B"));
                    micMuteBtn.setEnabled(true);
                    micMuteBtn.setAlpha(0.8f);
                    break;
                case ERROR:
                    statusPill.setText("LỖI MIC");
                    statusPill.setBackground(roundedRect("#DC2626", 10));
                    topMicBtn.setText("THỬ LẠI");
                    topMicBtn.setBackground(roundedRect("#DC2626", 10));
                    topMuteBtn.setEnabled(false);
                    topMuteBtn.setAlpha(0.4f);
                    micDetailText.setText(errorMsg != null && !errorMsg.isEmpty() ? errorMsg : "Không thể thu âm");
                    mainToggleBtn.setText("THỬ LẠI");
                    mainToggleBtn.setBackground(circleDrawable("#DC2626", "#F87171"));
                    micMuteBtn.setEnabled(false);
                    micMuteBtn.setAlpha(0.4f);
                    break;
                case STOPPED:
                default:
                    statusPill.setText("ĐÃ TẮT");
                    statusPill.setBackground(roundedRect("#334155", 10));
                    topMicBtn.setText("BẬT");
                    topMicBtn.setBackground(roundedRect("#0284C7", 10));
                    topMuteBtn.setEnabled(false);
                    topMuteBtn.setAlpha(0.4f);
                    topMuteBtn.setText("MUTE");
                    topMuteBtn.setBackground(roundedRect("#334155", 10));
                    micDetailText.setText("Nhấn BẬT MIC hoặc cắm cáp để tự kích hoạt");
                    mainToggleBtn.setText("BẬT MIC");
                    mainToggleBtn.setBackground(circleDrawable("#0EA5E9", "#38BDF8"));
                    micMuteBtn.setEnabled(false);
                    micMuteBtn.setAlpha(0.4f);
                    vuMeter.setLevel(0f);
                    break;
            }
        });
    }

    private void updateModeHighlight(String mode) {
        modeVoiceBtn.setBackground(roundedRect(
                MicForegroundService.MODE_VOICE.equals(mode) ? "#0284C7" : "#334155", 10));
        modeStandardBtn.setBackground(roundedRect(
                MicForegroundService.MODE_STANDARD.equals(mode) ? "#0284C7" : "#334155", 10));
        modeRawBtn.setBackground(roundedRect(
                MicForegroundService.MODE_RAW.equals(mode) ? "#0284C7" : "#334155", 10));
    }

    private GradientDrawable roundedRect(String hexColor, int radiusDp) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(Color.parseColor(hexColor));
        d.setCornerRadius(dp(radiusDp));
        return d;
    }

    private GradientDrawable padBg(String fillHex, String strokeHex) {
        GradientDrawable d = new GradientDrawable();
        d.setColor(Color.parseColor(fillHex));
        d.setCornerRadius(dp(14));
        try {
            d.setStroke(dp(1), Color.parseColor(strokeHex));
        } catch (Exception ignored) {}
        return d;
    }

    private GradientDrawable circleDrawable(String fillHex, String strokeHex) {
        GradientDrawable d = new GradientDrawable();
        d.setShape(GradientDrawable.OVAL);
        d.setColor(Color.parseColor(fillHex));
        d.setStroke(dp(4), Color.parseColor(strokeHex));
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

        VuMeterView(Context ctx) {
            super(ctx);
            bgPaint.setColor(Color.parseColor("#1E293B"));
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
                rect.set(left, 2f, left + segW, h - 2f);
                if (i < active) {
                    if (i < 16) segPaint.setColor(Color.parseColor("#22C55E"));
                    else if (i < 21) segPaint.setColor(Color.parseColor("#F59E0B"));
                    else segPaint.setColor(Color.parseColor("#EF4444"));
                } else {
                    segPaint.setColor(Color.parseColor("#334155"));
                }
                canvas.drawRoundRect(rect, 4f, 4f, segPaint);
            }
        }
    }
}
