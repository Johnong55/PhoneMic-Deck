package com.phonemic.live;

import android.Manifest;
import android.app.Activity;
import android.app.AlertDialog;
import android.content.Context;
import android.content.Intent;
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

    private static final List<String> VALORANT_PRIORITY = Arrays.asList(
            "val_raze", "val_jett", "val_sova", "val_spike_defuse", "val_spike_plant", "val_reyna"
    );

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

    private LinearLayout rootLayout;
    private TextView statusPill;
    private Button topMicBtn;
    private Button topMuteBtn;
    private Button stopAllBtn;
    private Button settingsBtn;
    private Button refreshBtn;
    private VuMeterView vuMeter;

    private ScrollView deckScroll;
    private LinearLayout deckGridContainer;
    private TextView deckStatusMsg;

    private boolean pendingAutoStart = false;
    private MicForegroundService.State lastState = MicForegroundService.State.STOPPED;
    private float serverSfxVolume = 0.85f;
    private boolean serverMonitorSfx = true;
    private String currentMicMode = MicForegroundService.MODE_VOICE;
    private float currentMicGain = 1.0f;

    @Override
    protected void onCreate(Bundle savedInstanceState) {
        super.onCreate(savedInstanceState);
        getWindow().addFlags(WindowManager.LayoutParams.FLAG_KEEP_SCREEN_ON);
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

    private void buildUi() {
        rootLayout = new LinearLayout(this);
        rootLayout.setOrientation(LinearLayout.VERTICAL);
        rootLayout.setBackgroundColor(Color.parseColor("#0F172A"));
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
        LinearLayout topBar = new LinearLayout(this);
        topBar.setOrientation(LinearLayout.HORIZONTAL);
        topBar.setGravity(Gravity.CENTER_VERTICAL);
        topBar.setPadding(dp(10), dp(8), dp(10), dp(8));
        topBar.setBackground(roundedRect("#1E293B", 14));

        statusPill = new TextView(this);
        statusPill.setText("OFF");
        statusPill.setTextColor(Color.WHITE);
        statusPill.setTextSize(TypedValue.COMPLEX_UNIT_SP, 10);
        statusPill.setTypeface(Typeface.DEFAULT_BOLD);
        statusPill.setPadding(dp(9), dp(5), dp(9), dp(5));
        statusPill.setBackground(roundedRect("#334155", 10));
        LinearLayout.LayoutParams pillLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.WRAP_CONTENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        pillLp.rightMargin = dp(6);
        topBar.addView(statusPill, pillLp);

        topMicBtn = createCompactBtn("🎙️ BẬT", "#0284C7");
        topMicBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            if (MicForegroundService.isRunning()) {
                sendServiceAction(MicForegroundService.ACTION_STOP);
            } else {
                startMicWithPermission();
            }
        });
        LinearLayout.LayoutParams micLp = new LinearLayout.LayoutParams(0, dp(34), 1f);
        micLp.rightMargin = dp(5);
        topBar.addView(topMicBtn, micLp);

        topMuteBtn = createCompactBtn("🔊", "#334155");
        topMuteBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            sendServiceAction(MicForegroundService.ACTION_TOGGLE_MUTE);
        });
        LinearLayout.LayoutParams muteLp = new LinearLayout.LayoutParams(dp(42), dp(34));
        muteLp.rightMargin = dp(5);
        topBar.addView(topMuteBtn, muteLp);

        stopAllBtn = createCompactBtn("⏹ STOP", "#DC2626");
        stopAllBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            postStopAll();
        });
        LinearLayout.LayoutParams stopLp = new LinearLayout.LayoutParams(0, dp(34), 1f);
        stopLp.rightMargin = dp(5);
        topBar.addView(stopAllBtn, stopLp);

        settingsBtn = createCompactBtn("⚙️", "#334155");
        settingsBtn.setOnClickListener(v -> showSettingsDialog());
        LinearLayout.LayoutParams setLp = new LinearLayout.LayoutParams(dp(40), dp(34));
        setLp.rightMargin = dp(5);
        topBar.addView(settingsBtn, setLp);

        refreshBtn = createCompactBtn("🔄", "#334155");
        refreshBtn.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            fetchControlState(true);
        });
        LinearLayout.LayoutParams refLp = new LinearLayout.LayoutParams(dp(40), dp(34));
        topBar.addView(refreshBtn, refLp);

        rootLayout.addView(topBar, new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT));

        // --- Thin Live VU Meter ---
        vuMeter = new VuMeterView(this);
        LinearLayout.LayoutParams vuLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, dp(8));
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
        deckStatusMsg.setTextColor(Color.parseColor("#94A3B8"));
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

    private Button createCompactBtn(String text, String hexBg) {
        Button b = new Button(this);
        b.setText(text);
        b.setTextColor(Color.WHITE);
        b.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        b.setTypeface(Typeface.DEFAULT_BOLD);
        b.setAllCaps(false);
        b.setPadding(dp(6), dp(2), dp(6), dp(2));
        b.setMinWidth(0);
        b.setMinimumWidth(0);
        b.setBackground(roundedRect(hexBg, 10));
        return b;
    }

    private void renderSingleScreenDeck() {
        deckGridContainer.removeAllViews();
        if (allPads.isEmpty()) {
            deckStatusMsg.setVisibility(View.VISIBLE);
            deckStatusMsg.setText("Chưa kết nối được PhoneMic Deck PC (cổng 27191).\nHãy mở PhoneMic PC trên laptop hoặc bấm 🔄.");
            return;
        }
        deckStatusMsg.setVisibility(View.GONE);

        boolean isLandscape = getResources().getConfiguration().orientation == Configuration.ORIENTATION_LANDSCAPE;
        int cols = isLandscape ? 5 : 3;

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
            addSection("💥 VALORANT ULTS & FAKE SPIKE", "#EA580C", valPads, cols);
        }
        if (!memePads.isEmpty()) {
            addSection("😂 MEME HÀI", "#E11D48", memePads, cols);
        }
        if (!customPads.isEmpty()) {
            addSection("📁 CUSTOM", "#14B8A6", customPads, cols);
        }
    }

    private void addSection(String headerText, String accentHex, List<SoundPad> pads, int cols) {
        LinearLayout headerRow = new LinearLayout(this);
        headerRow.setOrientation(LinearLayout.HORIZONTAL);
        headerRow.setGravity(Gravity.CENTER_VERTICAL);
        LinearLayout.LayoutParams hLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        hLp.topMargin = dp(4);
        hLp.bottomMargin = dp(6);

        View dot = new View(this);
        dot.setBackground(roundedRect(accentHex, 4));
        LinearLayout.LayoutParams dLp = new LinearLayout.LayoutParams(dp(4), dp(14));
        dLp.rightMargin = dp(6);
        headerRow.addView(dot, dLp);

        TextView label = new TextView(this);
        label.setText(headerText + " (" + pads.size() + ")");
        label.setTextColor(Color.parseColor("#CBD5E1"));
        label.setTextSize(TypedValue.COMPLEX_UNIT_SP, 11);
        label.setTypeface(Typeface.DEFAULT_BOLD);
        headerRow.addView(label);
        deckGridContainer.addView(headerRow, hLp);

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
            LinearLayout.LayoutParams pLp = new LinearLayout.LayoutParams(0, dp(74), 1f);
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
                    LinearLayout.LayoutParams sLp = new LinearLayout.LayoutParams(0, dp(74), 1f);
                    if (k != cols - 1) sLp.rightMargin = dp(6);
                    currentRow.addView(spacer, sLp);
                }
            }
        }
    }

    private View createPadView(final SoundPad pad) {
        final LinearLayout box = new LinearLayout(this);
        box.setOrientation(LinearLayout.VERTICAL);
        box.setPadding(dp(8), dp(7), dp(8), dp(6));
        box.setBackground(padBg("#1E293B", pad.color));
        box.setClickable(true);
        box.setFocusable(true);

        View bar = new View(this);
        bar.setBackground(roundedRect(pad.color, 3));
        LinearLayout.LayoutParams barLp = new LinearLayout.LayoutParams(dp(22), dp(3));
        barLp.bottomMargin = dp(5);
        box.addView(bar, barLp);

        TextView tTitle = new TextView(this);
        tTitle.setText(pad.title);
        tTitle.setTextColor(Color.WHITE);
        tTitle.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        tTitle.setTypeface(Typeface.DEFAULT_BOLD);
        tTitle.setMaxLines(2);
        tTitle.setEllipsize(TextUtils.TruncateAt.END);
        LinearLayout.LayoutParams ttLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, 0, 1f);
        box.addView(tTitle, ttLp);

        TextView tSub = new TextView(this);
        tSub.setText(pad.subtitle);
        tSub.setTextColor(Color.parseColor("#94A3B8"));
        tSub.setTextSize(TypedValue.COMPLEX_UNIT_SP, 9.5f);
        tSub.setMaxLines(1);
        tSub.setEllipsize(TextUtils.TruncateAt.END);
        box.addView(tSub);

        box.setOnClickListener(v -> {
            v.performHapticFeedback(HapticFeedbackConstants.KEYBOARD_TAP);
            box.setBackground(padBg("#334155", "#22C55E"));
            box.postDelayed(() -> box.setBackground(padBg("#1E293B", pad.color)), 220);
            playPadOnPc(pad.id);
        });
        return box;
    }

    private void showSettingsDialog() {
        LinearLayout wrap = new LinearLayout(this);
        wrap.setOrientation(LinearLayout.VERTICAL);
        wrap.setBackgroundColor(Color.parseColor("#0F172A"));
        wrap.setPadding(dp(18), dp(16), dp(18), dp(12));

        TextView title = new TextView(this);
        title.setText("Cài đặt Mic & Âm lượng SFX");
        title.setTextColor(Color.WHITE);
        title.setTextSize(TypedValue.COMPLEX_UNIT_SP, 16);
        title.setTypeface(Typeface.DEFAULT_BOLD);
        LinearLayout.LayoutParams tLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        tLp.bottomMargin = dp(14);
        wrap.addView(title, tLp);

        TextView modeLbl = new TextView(this);
        modeLbl.setText("Chế độ micro");
        modeLbl.setTextColor(Color.parseColor("#94A3B8"));
        modeLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 12);
        wrap.addView(modeLbl);

        LinearLayout modeRow = new LinearLayout(this);
        modeRow.setOrientation(LinearLayout.HORIZONTAL);
        LinearLayout.LayoutParams mrLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        mrLp.topMargin = dp(6);
        mrLp.bottomMargin = dp(14);

        final Button bVoice = createCompactBtn("Đàm thoại", "#334155");
        final Button bStd = createCompactBtn("Tiêu chuẩn", "#334155");
        final Button bRaw = createCompactBtn("Raw", "#334155");
        Runnable syncModeBtns = () -> {
            bVoice.setBackground(roundedRect(MicForegroundService.MODE_VOICE.equals(currentMicMode) ? "#0284C7" : "#334155", 10));
            bStd.setBackground(roundedRect(MicForegroundService.MODE_STANDARD.equals(currentMicMode) ? "#0284C7" : "#334155", 10));
            bRaw.setBackground(roundedRect(MicForegroundService.MODE_RAW.equals(currentMicMode) ? "#0284C7" : "#334155", 10));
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
        gainLbl.setTextColor(Color.parseColor("#E2E8F0"));
        gainLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        wrap.addView(gainLbl);

        SeekBar gainBar = new SeekBar(this);
        gainBar.setMax(25);
        gainBar.setProgress(Math.max(0, Math.min(25, Math.round((currentMicGain - 0.5f) / 0.1f))));
        LinearLayout.LayoutParams gbLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        gbLp.topMargin = dp(4);
        gbLp.bottomMargin = dp(14);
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
        sfxLbl.setTextColor(Color.parseColor("#E2E8F0"));
        sfxLbl.setTextSize(TypedValue.COMPLEX_UNIT_SP, 13);
        wrap.addView(sfxLbl);

        final SeekBar sfxBar = new SeekBar(this);
        sfxBar.setMax(150);
        sfxBar.setProgress(Math.max(0, Math.min(150, initSfxPct)));
        LinearLayout.LayoutParams sbLp = new LinearLayout.LayoutParams(
                LinearLayout.LayoutParams.MATCH_PARENT, LinearLayout.LayoutParams.WRAP_CONTENT);
        sbLp.topMargin = dp(4);
        sbLp.bottomMargin = dp(10);
        wrap.addView(sfxBar, sbLp);

        final CheckBox monChk = new CheckBox(this);
        monChk.setText("Nghe Meme / Ult trên tai nghe PC");
        monChk.setTextColor(Color.parseColor("#E2E8F0"));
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

        new AlertDialog.Builder(this)
                .setView(wrap)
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
                        p.color = item.optString("color", "#0EA5E9");
                        p.durationMs = item.optInt("duration_ms", 1000);
                        parsed.add(p);
                    }
                }
                final float vol = (float) obj.optDouble("sfx_volume", 0.85);
                final boolean mon = obj.optBoolean("monitor_sfx", true);

                runOnUiThread(() -> {
                    allPads.clear();
                    allPads.addAll(parsed);
                    serverSfxVolume = vol;
                    serverMonitorSfx = mon;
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
                statusPill.setBackground(roundedRect("#DC2626", 10));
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
            switch (state) {
                case STREAMING:
                    statusPill.setText("LIVE");
                    statusPill.setBackground(roundedRect("#16A34A", 10));
                    topMicBtn.setText("🎙️ DỪNG");
                    topMicBtn.setBackground(roundedRect("#DC2626", 10));
                    topMuteBtn.setEnabled(true);
                    topMuteBtn.setAlpha(1f);
                    topMuteBtn.setText("🔊");
                    topMuteBtn.setBackground(roundedRect("#334155", 10));
                    break;
                case MUTED:
                    statusPill.setText("MUTED");
                    statusPill.setBackground(roundedRect("#D97706", 10));
                    topMicBtn.setText("🎙️ DỪNG");
                    topMicBtn.setBackground(roundedRect("#DC2626", 10));
                    topMuteBtn.setEnabled(true);
                    topMuteBtn.setAlpha(1f);
                    topMuteBtn.setText("🔇");
                    topMuteBtn.setBackground(roundedRect("#D97706", 10));
                    break;
                case WAITING_PC:
                    statusPill.setText("CHỜ PC");
                    statusPill.setBackground(roundedRect("#D97706", 10));
                    topMicBtn.setText("🎙️ DỪNG");
                    topMicBtn.setBackground(roundedRect("#B45309", 10));
                    topMuteBtn.setEnabled(true);
                    topMuteBtn.setAlpha(0.8f);
                    break;
                case ERROR:
                    statusPill.setText("LỖI");
                    statusPill.setBackground(roundedRect("#DC2626", 10));
                    topMicBtn.setText("THỬ LẠI");
                    topMicBtn.setBackground(roundedRect("#DC2626", 10));
                    topMuteBtn.setEnabled(false);
                    topMuteBtn.setAlpha(0.4f);
                    break;
                case STOPPED:
                default:
                    statusPill.setText("OFF");
                    statusPill.setBackground(roundedRect("#334155", 10));
                    topMicBtn.setText("🎙️ BẬT");
                    topMicBtn.setBackground(roundedRect("#0284C7", 10));
                    topMuteBtn.setEnabled(false);
                    topMuteBtn.setAlpha(0.4f);
                    topMuteBtn.setText("🔊");
                    topMuteBtn.setBackground(roundedRect("#334155", 10));
                    vuMeter.setLevel(0f);
                    break;
            }
        });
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
        d.setCornerRadius(dp(12));
        try {
            d.setStroke(dp(1), Color.parseColor(strokeHex));
        } catch (Exception ignored) {}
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
                rect.set(left, 1.5f, left + segW, h - 1.5f);
                if (i < active) {
                    if (i < 16) segPaint.setColor(Color.parseColor("#22C55E"));
                    else if (i < 21) segPaint.setColor(Color.parseColor("#F59E0B"));
                    else segPaint.setColor(Color.parseColor("#EF4444"));
                } else {
                    segPaint.setColor(Color.parseColor("#334155"));
                }
                canvas.drawRoundRect(rect, 3f, 3f, segPaint);
            }
        }
    }
}
